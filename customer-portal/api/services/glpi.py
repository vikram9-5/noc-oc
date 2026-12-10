import httpx
from typing import Optional
from config import settings


class GLPIClient:
    def __init__(self):
        self.url = settings.GLPI_URL
        # One GLPI session per entity. GLPI's /Ticket listing ignores an
        # entities_id query parameter and returns every ticket the session can
        # see, so a tenant's listing must run in a session whose active entity
        # is that tenant's (changeActiveEntities). Entity 0 = the plain
        # session, which sees everything (admin view).
        self._sessions: dict[int, str] = {}
        self._user_names: dict[int, str] = {}

    async def _init_session(self, entity_id: int = 0) -> str:
        if entity_id in self._sessions:
            return self._sessions[entity_id]
        headers = {"Content-Type": "application/json", "App-Token": settings.GLPI_APP_TOKEN}
        if settings.GLPI_USER_TOKEN:
            headers["Authorization"] = f"user_token {settings.GLPI_USER_TOKEN}"
        else:
            import base64
            creds = base64.b64encode(f"{settings.GLPI_USER}:{settings.GLPI_PASSWORD}".encode()).decode()
            headers["Authorization"] = f"Basic {creds}"

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(f"{self.url}/initSession", headers=headers)
            if resp.status_code != 200:
                raise Exception(f"GLPI auth failed: {resp.status_code} {resp.text}")
            token = resp.json().get("session_token")
            if entity_id > 0:
                # Fail closed: without the entity switch this session would
                # show the tenant every customer's tickets.
                resp = await client.post(
                    f"{self.url}/changeActiveEntities",
                    headers={"Content-Type": "application/json", "App-Token": settings.GLPI_APP_TOKEN,
                             "Session-Token": token},
                    json={"entities_id": entity_id, "is_recursive": False},
                )
                if resp.status_code != 200:
                    raise Exception(f"GLPI entity switch to {entity_id} failed: {resp.status_code} {resp.text}")
            self._sessions[entity_id] = token
            return token

    async def _headers(self, entity_id: int = 0) -> dict:
        token = await self._init_session(entity_id)
        return {
            "Content-Type": "application/json",
            "App-Token": settings.GLPI_APP_TOKEN,
            "Session-Token": token,
        }

    async def _get(self, endpoint: str, params: dict = None, entity_id: int = 0) -> dict:
        headers = await self._headers(entity_id)
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(f"{self.url}/{endpoint}", headers=headers, params=params or {})
            if resp.status_code == 401:
                # Session expired, reset
                self._sessions.pop(entity_id, None)
                headers = await self._headers(entity_id)
                resp = await client.get(f"{self.url}/{endpoint}", headers=headers, params=params or {})
            # GLPI returns 206 (not 200) for a ranged/paginated listing whenever
            # more results exist beyond the requested range -- e.g. every
            # get_tickets() call with the default limit=50 on an entity that has
            # more than 50 tickets. Treating only 200 as success silently threw
            # that data away and made the tickets list/page look empty.
            return resp.json() if resp.status_code in (200, 206) else {}

    async def get_tickets(self, entity_id: int, limit: int = 100, offset: int = 0) -> list[dict]:
        params = {
            "range": f"{offset}-{offset + limit - 1}",
            "sort": "date_creation",
            "order": "DESC",
            "expand_dropdowns": 1,
            "with_infocoms": 0,
        }
        result = await self._get("Ticket", params, entity_id=entity_id)
        if isinstance(result, list):
            return result
        return []

    async def get_tickets_since(self, entity_id: int, since_ts: int,
                                 max_tickets: int = 20000, page_size: int = 500) -> tuple[list[dict], bool]:
        """
        Page backward through Ticket (newest first, same sort as
        get_tickets()) until date_creation drops below `since_ts`, instead of
        a flat limit=N that silently caps the window to "whichever N tickets
        are newest overall" regardless of how far back that actually reaches.

        Found 2026-09-16: on this environment's ticket volume, get_tickets()'s
        old flat limit=500 covered barely 5 days -- a "monthly" report
        requesting the 1st-of-the-month onward was missing over half its
        tickets (everything before day ~11), with nothing indicating the
        Executive Summary's ticket counts/avg resolve/ack times were built
        from an incomplete window.

        Returns (tickets, truncated) -- every returned ticket has
        date_creation >= since_ts (an upper bound like a report's period_end
        is still the caller's job, same as before this existed); `truncated`
        is True if max_tickets was hit before reaching since_ts, meaning
        there may be more tickets between since_ts and the oldest one returned.
        """
        from datetime import datetime
        all_tickets: list[dict] = []
        offset = 0
        while len(all_tickets) < max_tickets:
            page = await self.get_tickets(entity_id, limit=page_size, offset=offset)
            if not page:
                return all_tickets, False
            for t in page:
                dc = t.get("date_creation")
                if not dc:
                    continue
                try:
                    ts = int(datetime.fromisoformat(str(dc).replace(" ", "T")).timestamp())
                except ValueError:
                    continue
                if ts < since_ts:
                    return all_tickets, False  # crossed the period boundary -- everything after this (older) is out of range
                all_tickets.append(t)
            if len(page) < page_size:
                return all_tickets, False  # reached the very oldest ticket that exists
            offset += page_size
        return all_tickets, True

    async def get_ticket_assignees(self, entity_id: int, since: str,
                                   page_size: int = 1000, max_tickets: int = 20000) -> dict[int, tuple[str, str]]:
        """
        {ticket_id: (technicians, groups)} for tickets opened at/after `since`
        ("YYYY-MM-DD HH:MM:SS"), via one paged search/Ticket instead of a
        Ticket_User + Group_Ticket call per ticket. Search options: 2 = ID,
        5 = assigned technician, 8 = assigned group, 15 = opening date,
        80 = entity. Several assignees come back as a list, and the API gives
        user / group IDs (e.g. 7), not names -- those are looked up (cached).
        """
        async def names(v, lookup) -> str:
            out = []
            for x in (v if isinstance(v, list) else [v]):
                x = str(x).strip() if x is not None else ""
                if x and x != "0":
                    out.append(await lookup(int(x)) if x.isdigit() else x)
            return ", ".join(out)

        params = {
            "criteria[0][field]": 15, "criteria[0][searchtype]": "morethan", "criteria[0][value]": since,
            "forcedisplay[0]": 2, "forcedisplay[1]": 5, "forcedisplay[2]": 8,
        }
        if entity_id > 0:
            params.update({"criteria[1][link]": "AND", "criteria[1][field]": 80,
                           "criteria[1][searchtype]": "equals", "criteria[1][value]": entity_id})
        out: dict[int, tuple[str, str]] = {}
        offset = 0
        while offset < max_tickets:
            result = await self._get("search/Ticket", {**params, "range": f"{offset}-{offset + page_size - 1}"})
            rows = (result.get("data") or []) if isinstance(result, dict) else []
            for row in rows:
                try:
                    out[int(row.get("2"))] = (await names(row.get("5"), self.get_user_name),
                                              await names(row.get("8"), self.get_group_name))
                except (TypeError, ValueError):
                    continue
            if len(rows) < page_size:
                break
            offset += page_size
        return out

    async def get_user_name(self, user_id: int) -> str:
        """Display name for a GLPI user id ("Firstname Lastname", else login), cached."""
        if user_id not in self._user_names:
            u = await self._get(f"User/{user_id}")
            full = " ".join(p for p in (u.get("firstname"), u.get("realname")) if p) if isinstance(u, dict) else ""
            self._user_names[user_id] = full or (u.get("name") if isinstance(u, dict) else "") or f"User {user_id}"
        return self._user_names[user_id]

    async def get_group_name(self, group_id: int) -> str:
        """Display name for a GLPI group id (its full path, e.g. "NOC > L2"), cached."""
        cache = self.__dict__.setdefault("_group_names", {})
        if group_id not in cache:
            g = await self._get(f"Group/{group_id}")
            cache[group_id] = (g.get("completename") or g.get("name") if isinstance(g, dict) else "") or f"Group {group_id}"
        return cache[group_id]

    async def get_sla_start(self) -> Optional[str]:
        """When ticket SLAs were set up here: the earliest date_creation of the
        "Sev ..." SLAs (zabbix-glpi-integration/setup_glpi_sla.py), "YYYY-MM-DD
        HH:MM:SS". Differs per deployment, so it is read, not hardcoded.
        Cached once found; None while no SLA exists yet."""
        if not getattr(self, "_sla_start", None):
            result = await self._get("SLA", {"range": "0-200"})
            dates = [s.get("date_creation") for s in result if str(s.get("name", "")).startswith("Sev ")
                     and s.get("date_creation")] if isinstance(result, list) else []
            self._sla_start = min(dates) if dates else None
        return self._sla_start

    async def get_ticket_solutions(self, ticket_ids: set[int], oldest: str,
                                   page_size: int = 1000, max_pages: int = 60) -> dict[int, dict]:
        """
        {ticket_id: latest solution} for the given tickets -- {"users_id",
        "content", "date_creation"} -- paging ITILSolution newest first and
        stopping once solutions are older than `oldest` ("YYYY-MM-DD
        HH:MM:SS", the earliest ticket asked about: a ticket can't be solved
        before it was opened). One listing instead of a call per ticket.
        Refused solutions (status 4 -- the ticket was reopened) are skipped.
        """
        out: dict[int, dict] = {}
        offset = 0
        for _ in range(max_pages):
            page = await self._get("ITILSolution", {
                "range": f"{offset}-{offset + page_size - 1}", "sort": "id", "order": "DESC",
            })
            if not isinstance(page, list) or not page:
                break
            for sol in page:
                if str(sol.get("date_creation") or "") < oldest:
                    return out
                if sol.get("itemtype") != "Ticket" or sol.get("status") == 4:
                    continue
                tid = sol.get("items_id")
                if tid in ticket_ids and tid not in out:
                    out[tid] = sol
            if len(page) < page_size or len(out) == len(ticket_ids):
                break
            offset += page_size
        return out

    async def get_ticket_count(self, entity_id: int) -> dict:
        """Get open vs closed ticket counts."""
        tickets = await self.get_tickets(entity_id, limit=500)
        open_count = sum(1 for t in tickets if t.get("status", 6) not in [5, 6])
        closed_count = sum(1 for t in tickets if t.get("status", 6) in [5, 6])
        return {"open": open_count, "closed": closed_count, "total": len(tickets)}

    async def get_ticket_breakdown(self, entity_id: int) -> dict:
        """
        Breakdown matching GLPI's actual status codes (Setup > Dictionary
        > Ticket status): 1=New, 2=Processing(assigned), 3=Processing
        (planned), 4=Pending, 5=Solved, 6=Closed.

        "Overdue" = still open (not Solved/Closed) AND past its
        time_to_resolve SLA deadline, if GLPI has one set for it.
        """
        tickets = await self.get_tickets(entity_id, limit=500)
        from datetime import datetime
        # Local (server/IST) time, not UTC -- GLPI's date_creation/
        # time_to_resolve fields are already local wall-clock (confirmed
        # live: a ticket created at this instant reads e.g. "2026-08-29
        # 16:23:15" against a real IST clock of 16:23). Forcing UTC on the
        # deadline while comparing against a genuinely UTC-aware `now` made
        # every deadline look ~5.5h (IST offset) later than it really is,
        # so tickets only started showing as "Overdue" 5.5h after they
        # actually breached SLA.
        now = datetime.now()

        open_count = pending_count = resolved_count = overdue_count = 0
        for t in tickets:
            status = t.get("status", 1)
            if status == 4:
                pending_count += 1
            elif status in (5, 6):
                resolved_count += 1
            else:
                open_count += 1

            ttr = t.get("time_to_resolve")
            if status not in (5, 6) and ttr:
                try:
                    deadline = datetime.fromisoformat(ttr.replace(" ", "T"))
                    if deadline < now:
                        overdue_count += 1
                except (ValueError, TypeError):
                    pass

        return {
            "open": open_count,
            "pending": pending_count,
            "resolved": resolved_count,
            "overdue": overdue_count,
            "total": len(tickets),
        }

    async def get_ticket_detail(self, ticket_id: int, entity_id: int = 0) -> dict:
        # entity_id > 0 runs in that tenant's session, so GLPI itself refuses
        # (-> {}) a ticket of another customer's entity.
        result = await self._get(f"Ticket/{ticket_id}", {"expand_dropdowns": 1}, entity_id=entity_id)
        return result if isinstance(result, dict) else {}

    async def get_ticket_sub(self, ticket_id: int, itemtype: str, entity_id: int = 0) -> list[dict]:
        """A ticket's sub-items (ITILFollowup, ITILSolution, Ticket_User,
        Group_Ticket). Ids are left numeric: get_user_name/get_group_name
        give display names (expand_dropdowns would give only the login)."""
        result = await self._get(f"Ticket/{ticket_id}/{itemtype}", entity_id=entity_id)
        return result if isinstance(result, list) else []

    def _status_label(self, status_id: int) -> str:
        return {1: "New", 2: "Processing (assigned)", 3: "Processing (planned)",
                4: "Pending", 5: "Solved", 6: "Closed"}.get(status_id, "Unknown")

    def _priority_label(self, priority_id: int) -> str:
        return {1: "Very Low", 2: "Low", 3: "Medium", 4: "High",
                5: "Very High", 6: "Major"}.get(priority_id, "Medium")


glpi = GLPIClient()
