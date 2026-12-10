"""
Shared access to the local Ollama model (see routers/assistant.py for the
chat agent built on it).

The CPU runs one generation at a time, so every caller in this process --
assistant chats and report summaries -- queues on the same `llm_slot`.
(rca-service and the cron scripts are separate processes; Ollama itself
serializes them, OLLAMA_NUM_PARALLEL=1.)
"""
import asyncio
import logging
import time
from collections import Counter
from typing import Optional

from config import settings

logger = logging.getLogger(__name__)

llm_slot = asyncio.Semaphore(1)


def chat_model(num_predict: int = 512, temperature: float = 0, model: str = ""):
    # Imported here so the rest of the portal still starts if the LLM
    # packages are missing/broken -- only the LLM features are affected.
    from langchain_ollama import ChatOllama
    # Same num_ctx/keep_alive for every caller: a different context size
    # makes Ollama reload the model.
    return ChatOllama(model=model or settings.LLM_MODEL, base_url=settings.OLLAMA_URL,
                      temperature=temperature, num_ctx=settings.LLM_NUM_CTX,
                      num_predict=num_predict, keep_alive="30m")


async def generate(system: str, prompt: str, timeout: float, num_predict: int = 300) -> Optional[str]:
    """One-shot completion. None (never an exception) when the LLM is
    disabled, busy past `timeout`, or failing -- callers just leave the
    AI text out."""
    if not settings.LLM_ENABLED:
        return None
    from langchain_core.messages import HumanMessage, SystemMessage

    async def _run() -> str:
        async with llm_slot:
            resp = await chat_model(num_predict=num_predict, temperature=0.2).ainvoke(
                [SystemMessage(content=system), HumanMessage(content=prompt)])
            return (resp.content or "").strip()

    try:
        return await asyncio.wait_for(_run(), timeout=timeout) or None
    except Exception as exc:
        logger.warning(f"LLM generation skipped: {type(exc).__name__}: {exc}")
        return None


REPORT_SUMMARY_SYSTEM = (
    "You write the executive summary of an IT infrastructure monitoring report for a "
    "customer's manager. Use ONLY the facts given -- never invent hosts, numbers, causes "
    "or dates. Plain English, 3 to 4 short sentences, no markdown, no bullet points, no "
    "greeting. Say how the period went overall, name the hosts or problems that need "
    "attention (if any), and mention ticket handling."
)

# (tenant id, period type, period) -> (expires_at, text). A customer
# re-downloading the same report shouldn't wait for the CPU model again.
_summary_cache: dict[tuple, tuple[float, str]] = {}
SUMMARY_CACHE_SECONDS = 1800


async def report_summary(cache_key: tuple, period_label: str, summary: dict,
                         sla_entries: list[dict], incidents: list[dict]) -> Optional[str]:
    if not settings.LLM_REPORT_SUMMARY:
        return None
    cached = _summary_cache.get(cache_key)
    if cached and cached[0] > time.time():
        return cached[1]

    weak = [e for e in sla_entries if e["uptime_pct"] < 100][:5]
    recurring = Counter((i["host"], i["problem"]) for i in incidents).most_common(3)
    ongoing = [i for i in incidents if i["duration"] == "Ongoing"][:3]
    lines = [
        f"Report period: {period_label}",
        f"Overall uptime: {summary['overall_uptime']}% across {len(sla_entries)} monitored hosts",
        f"Availability incidents: {summary['total_incidents']}, total downtime: "
        f"{summary['total_downtime_minutes']} minutes",
        f"Tickets: {summary['tickets_total']} raised, {summary['tickets_resolved']} resolved, "
        f"average resolution time {summary['avg_resolve']}, average acknowledge time {summary['avg_ack']}",
    ]
    if weak:
        lines.append("Hosts below 100% uptime: " + "; ".join(
            f"{e['host']} {e['uptime_pct']}% ({e['incidents']} incidents)" for e in weak))
    else:
        lines.append("Every host had 100% uptime.")
    if recurring:
        lines.append("Most frequent recent incidents: " + "; ".join(
            f"{host}: {problem} (x{n})" for (host, problem), n in recurring))
    if ongoing:
        lines.append("Still ongoing: " + "; ".join(f"{i['host']}: {i['problem']}" for i in ongoing))

    text = await generate(REPORT_SUMMARY_SYSTEM, "\n".join(lines),
                          timeout=settings.LLM_REPORT_TIMEOUT_SECONDS, num_predict=220)
    if text:
        _summary_cache[cache_key] = (time.time() + SUMMARY_CACHE_SECONDS, text)
    return text
