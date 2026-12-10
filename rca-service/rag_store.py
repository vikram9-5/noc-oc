#!/usr/bin/env python3
"""
RAG knowledge store: pgvector table rag_documents in the separate "rag"
database (same Postgres server as Zabbix, own user, never the zabbix DB).

Embeddings come from the local Ollama (RAG_EMBED_MODEL, default embeddinggemma)
through LangChain's OllamaEmbeddings, with the task prefixes each model was
trained with (EMBED_PREFIXES: document text vs search query).

Web pages fetched for the portal's web_search tool (web_rag.py) are stored
here too, as source='web'. They are never returned by search() -- public
text must not show up as a past incident or SOP -- only by web_search().

Used by:
  - graph.py  (retrieve_similar node: similar past incidents for an RCA)
  - app.py    (/rag/search, called by the portal assistant's search_knowledge tool;
               the only caller that also gets host_inventory profiles and
               portal SOPs)
  - rag_indexer.py (nightly fill)
"""

import json
import os
import logging
import math
import re
import threading
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional

import psycopg2
import psycopg2.extras
from langchain_ollama import OllamaEmbeddings

from config import (
    OLLAMA_URL, ZABBIX_DB_HOST, ZABBIX_DB_PORT,
    RAG_DB_NAME, RAG_DB_USER, RAG_DB_PASSWORD,
    RAG_EMBED_MODEL, RAG_EMBED_NUM_CTX, RAG_EMBED_TIMEOUT,
    RAG_TOP_K, RAG_MIN_SIMILARITY,
)

logger = logging.getLogger(__name__)

_embedder: Optional[OllamaEmbeddings] = None

SOURCES = ('zabbix_rca', 'runbook', 'host_inventory', 'sop', 'nvr_status', 'incident_history', 'alert_kb')
# Reference sources: shown to the portal assistant (include_reference=True),
# never used as "similar past incidents" by the RCA graph.
REFERENCE_SOURCES = ('host_inventory', 'sop', 'nvr_status', 'incident_history', 'alert_kb')
# Shared by every tenant (generic text, no host group)
SHARED_SOURCES = ('runbook', 'alert_kb')

# Task prefixes each embedding model was trained with: (document, query).
EMBED_PREFIXES = {
    'nomic-embed-text': ('search_document: ', 'search_query: '),
    'embeddinggemma': ('title: none | text: ', 'task: search result | query: '),
    'qwen3-embedding': ('', 'Instruct: Given an IT operations question (English or Hinglish), retrieve '
                            'the SOP section, host profile or past incident that answers it\nQuery: '),
}

# "ticket 10", "ticket no. 4245", "#10": any length after "ticket"/"#";
# a bare number ("4245 ke bare mai") only at 3-7 digits. Never part of an
# IP/decimal.
_TICKET_RE = re.compile(r'(?:ticket\s*(?:no\.?|number|id)?\s*#?\s*|#)(\d{1,7})(?![\d.])'
                        r'|(?<![\d.#])(\d{3,7})(?![\d.])', re.I)
_IP_RE = re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])')
# Keyword side of the portal search. nomic-embed-text is English-only, so a
# Hinglish question ("linux server pe agent kaise daalte hai") scores ~0.59
# against the right SOP -- no better than unrelated text. Its English words
# still match the SOP text. Fillers (Hindi and English) don't count.
_STOPWORDS = set('''
    hai hain kaise kaisa kya kyu kyon kab kahan kaun kaunsa kare karna karne karo karte kar pe par
    mai mein main me ka ki ke ko se ho hota hoti raha rahi rahe abhi aaj batao bata chahiye wala wali
    nahi nhi aur bhi toh tha thi the jo yeh ye woh wo kuch sab daale dale daalte dalte lagaye
    the and for how what with from this that into are can does should please
    sop sops procedure procedures standard operating step steps document
'''.split())
KEYWORD_MIN_TERMS = 2
# Question words -> the nvr_status fleet document (rag_indexer._nvr_docs)
# that answers it for every NVR at once; embeddings alone rank single NVRs
# above it.
_NVR_FLEET_TOPICS = {
    'offline': 'fleet-offline', 'online': 'fleet-offline', 'down': 'fleet-nodata',
    'recording': 'fleet-recording', 'record': 'fleet-recording', 'recordings': 'fleet-recording',
    'hdd': 'fleet-hdd', 'disk': 'fleet-hdd', 'harddisk': 'fleet-hdd', 'storage': 'fleet-hdd',
    'reachable': 'fleet-nodata', 'unreachable': 'fleet-nodata', 'nodata': 'fleet-nodata',
    'overall': 'fleet-summary', 'summary': 'fleet-summary', 'attention': 'fleet-summary',
    'health': 'fleet-summary', 'healthy': 'fleet-summary',
}
NVR_FLEET_BOOST = 0.15
# Words in every nvr_status chunk: they can't tell one NVR from another, so
# only the rest (site / NVR / camera names) count as keywords there.
_NVR_GENERIC = set('''
    nvr nvrs cctv camera cameras cam status online offline recording record not hdd disk uptime
    healthy attention data channel site branch show list which all any total
'''.split())


def _keywords(query: str) -> List[str]:
    words = re.findall(r'[a-z0-9]+', query.lower())
    return list(dict.fromkeys(w for w in words if len(w) >= 3 and w not in _STOPWORDS))[:8]


def connect():
    return psycopg2.connect(
        host=ZABBIX_DB_HOST,
        port=ZABBIX_DB_PORT,
        dbname=RAG_DB_NAME,
        user=RAG_DB_USER,
        password=RAG_DB_PASSWORD,
        connect_timeout=5,
    )


def embedder() -> OllamaEmbeddings:
    global _embedder
    if _embedder is None:
        # keep_alive (seconds here, unlike ChatOllama's '30m') matches the
        # chat model so Ollama keeps both loaded (OLLAMA_MAX_LOADED_MODELS=2).
        _embedder = OllamaEmbeddings(model=RAG_EMBED_MODEL, base_url=OLLAMA_URL,
                                     num_ctx=RAG_EMBED_NUM_CTX, keep_alive=1800,
                                     client_kwargs={'timeout': RAG_EMBED_TIMEOUT})
    return _embedder


def _vector_literal(vec: List[float]) -> str:
    return '[' + ','.join(f'{x:.6f}' for x in vec) + ']'


def _prefixes() -> tuple:
    return EMBED_PREFIXES.get(RAG_EMBED_MODEL.split(':')[0], ('', ''))


def embed_documents(texts: List[str]) -> List[List[float]]:
    return embedder().embed_documents([f'{_prefixes()[0]}{t}' for t in texts])


def embed_query(text: str) -> List[float]:
    return embedder().embed_query(f'{_prefixes()[1]}{text}')


def existing_source_ids(source: str) -> Dict[str, str]:
    """source_id -> metadata.hash for one source, so the indexer can skip
    what is already stored and unchanged."""
    with connect() as conn, conn.cursor() as cur:
        # A row embedded by another model counts as changed: the builders then
        # re-emit it and it is re-embedded with the current model.
        cur.execute("""SELECT source_id, CASE WHEN metadata->>'embed_model' = %s
                                            THEN coalesce(metadata->>'hash', '') ELSE '' END
                       FROM rag_documents WHERE source = %s""", (RAG_EMBED_MODEL, source))
        return dict(cur.fetchall())


def _meta(d: Dict[str, Any]) -> str:
    """Stored metadata, stamped with the model the row's vector came from."""
    return json.dumps(dict(d.get('metadata') or {}, embed_model=RAG_EMBED_MODEL))


def existing_embed_hashes(source: str) -> Dict[str, str]:
    """source_id -> metadata.ehash (hash of the text that was embedded)."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT source_id, coalesce(metadata->>'ehash', '') FROM rag_documents WHERE source = %s",
                    (source,))
        return dict(cur.fetchall())


def update_text(docs: List[Dict[str, Any]]) -> None:
    """Shown text/metadata changed but the embedded text did not: keep the vector."""
    with connect() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, """
            UPDATE rag_documents SET content = %s, metadata = %s::jsonb, severity = %s,
                   occurred_at = to_timestamp(%s), hostgroups = %s, indexed_at = now()
            WHERE source = %s AND source_id = %s
        """, [(d['content'], _meta(d), d.get('severity'), d.get('occurred_at'),
               d.get('hostgroups') or [], d['source'], d['source_id']) for d in docs])


def upsert(docs: List[Dict[str, Any]], vectors: List[List[float]]) -> None:
    rows = [(
        d['source'], d['source_id'], d.get('host_id'), d.get('host_name'), d.get('hostgroups') or [],
        d.get('trigger_id'), d.get('trigger_name'), d.get('severity'), d.get('occurred_at'),
        d['content'], _meta(d), _vector_literal(v),
    ) for d, v in zip(docs, vectors)]
    with connect() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, """
            INSERT INTO rag_documents (source, source_id, host_id, host_name, hostgroups, trigger_id,
                                       trigger_name, severity, occurred_at, content, metadata, embedding)
            VALUES %s
            ON CONFLICT (source, source_id) DO UPDATE SET
                host_id = EXCLUDED.host_id, host_name = EXCLUDED.host_name,
                hostgroups = EXCLUDED.hostgroups, trigger_id = EXCLUDED.trigger_id,
                trigger_name = EXCLUDED.trigger_name, severity = EXCLUDED.severity,
                occurred_at = EXCLUDED.occurred_at, content = EXCLUDED.content,
                metadata = EXCLUDED.metadata, embedding = EXCLUDED.embedding, indexed_at = now()
        """, rows, template='(%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s),%s,%s::jsonb,%s::vector)')


def delete(source: str, source_ids: Iterable[str]) -> int:
    ids = list(source_ids)
    if not ids:
        return 0
    with connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM rag_documents WHERE source = %s AND source_id = ANY(%s)", (source, ids))
        return cur.rowcount


def search(query: str, hostgroup: Optional[str] = None, exclude_trigger_id: Optional[str] = None,
           k: int = RAG_TOP_K, min_similarity: float = RAG_MIN_SIMILARITY,
           match_tickets: bool = False, include_reference: bool = False,
           sources: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Top-k stored passages closest in meaning to `query`.

    hostgroup: tenant scope -- only documents of hosts in that Zabbix host
      group (runbooks and SOPs shared with all customers are always
      included). None/"" = all hosts.
    exclude_trigger_id: the RCA already gets this trigger's own recurrence
      count, so its past events would only crowd out other hosts' cases.
    One row per trigger (the closest occurrence), so a flapping alert with
    hundreds of stored analyses can't fill every slot.
    include_reference: also search the host_inventory profiles (host name,
      IPs, groups, templates, tags) and the portal's SOP PDFs. Off for the
      RCA's similar-incident lookup: neither is a past incident. Also turns
      on the keyword match: an SOP/runbook chunk containing at least
      KEYWORD_MIN_TERMS of the query's words is returned even below
      min_similarity (match='keyword'). nvr_status chunks are reference
      too (a status snapshot, not a past incident).
    sources: only these sources (e.g. ['nvr_status']); skips the exact
      ticket/IP matches.
    """
    # A ticket number ("ticket 4245", "#4245") is matched exactly on
    # metadata.ticket_ids first -- embeddings don't carry numbers. The hit then
    # stands in for the query, so the similar cases below are about that
    # incident rather than the words "ticket 4245".
    exact: List[Dict[str, Any]] = []
    # Off for graph.py's RCA retrieval: numbers in alert text (ports, event
    # ids) must not be read as ticket numbers there.
    ticket_ids = list(dict.fromkeys(a or b for a, b in _TICKET_RE.findall(query)))[:3] \
        if match_tickets and not sources else []
    if ticket_ids:
        with connect() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT source, source_id, host_id, host_name, trigger_id, trigger_name, severity,
                       extract(epoch FROM occurred_at)::bigint AS occurred_at, content, metadata,
                       1.0 AS similarity
                FROM rag_documents
                WHERE metadata->'ticket_ids' ?| %(tickets)s
                  AND (%(hostgroup)s::text IS NULL OR %(hostgroup)s = ANY(hostgroups))
                ORDER BY occurred_at DESC
                LIMIT 3
            """, {'tickets': ticket_ids, 'hostgroup': hostgroup or None})
            exact = [dict(r, match='ticket') for r in cur.fetchall()]
        if exact:
            query = f"{exact[0]['trigger_name']} on {exact[0]['host_name']}"
            exclude_trigger_id = exclude_trigger_id or exact[0]['trigger_id']

    # An IP ("10.20.31.6 kaunsa host hai") is matched exactly on
    # metadata.ips, for the same reason as ticket numbers.
    ips = list(dict.fromkeys(_IP_RE.findall(query)))[:3] if include_reference and not sources else []
    if ips:
        with connect() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT source, source_id, host_id, host_name, trigger_id, trigger_name, severity,
                       NULL::bigint AS occurred_at, content, metadata, 1.0 AS similarity
                FROM rag_documents
                WHERE source = 'host_inventory' AND metadata->'ips' ?| %(ips)s
                  AND (%(hostgroup)s::text IS NULL OR %(hostgroup)s = ANY(hostgroups))
                ORDER BY host_name, source_id
                LIMIT 6
            """, {'ips': ips, 'hostgroup': hostgroup or None})
            exact += [dict(r, match='ip') for r in cur.fetchall()]

    if include_reference and not sources:
        rows = _hybrid(query, hostgroup or None, exclude_trigger_id, k, min_similarity)
        seen = {(r['source'], r['source_id']) for r in exact}
        rows = [r for r in rows if (r['source'], r['source_id']) not in seen]
        return (exact + rows)[:max(k, len(exact))]

    vec = _vector_literal(embed_query(query))
    sql = """
        SELECT * FROM (
            SELECT DISTINCT ON (coalesce(trigger_id, source_id))
                   source, source_id, host_id, host_name, trigger_id, trigger_name, severity,
                   extract(epoch FROM occurred_at)::bigint AS occurred_at, content, metadata,
                   1 - (embedding <=> %(vec)s::vector) AS similarity,
                   CASE WHEN source IN ('sop', 'runbook') THEN
                       (SELECT count(*) FROM unnest(%(terms)s::text[]) t WHERE content ~* ('\\m' || t || '\\M'))
                   WHEN source = 'nvr_status' THEN
                       (SELECT count(*) FROM unnest(%(nvr_terms)s::text[]) t
                        WHERE replace(content, '_', ' ') ~* ('\\m' || t || '\\M'))
                   ELSE 0 END AS kw
            FROM rag_documents
            WHERE (%(hostgroup)s::text IS NULL OR source = 'runbook'
                   OR (source = 'sop' AND hostgroups = '{}') OR %(hostgroup)s = ANY(hostgroups))
              AND (%(trigger)s::text IS NULL OR trigger_id IS DISTINCT FROM %(trigger)s)
              AND (%(reference)s OR source <> ALL(%(refsrc)s))
              AND (%(sources)s::text[] IS NULL OR source = ANY(%(sources)s))
              AND source <> 'web'
            ORDER BY coalesce(trigger_id, source_id), embedding <=> %(vec)s::vector
        ) best
        -- One site/NVR name word is enough for an NVR snapshot ("bikaner")
        WHERE similarity >= %(min_sim)s OR kw >= CASE WHEN source = 'nvr_status' THEN 1 ELSE %(min_terms)s END
        ORDER BY similarity + CASE WHEN source = 'nvr_status' THEN 0.1 ELSE 0.03 END * least(kw, 4)
                 + CASE WHEN source = 'nvr_status' AND split_part(source_id, '#', 1) = ANY(%(fleet)s)
                        THEN %(fleet_boost)s ELSE 0 END DESC
        LIMIT %(k)s
    """
    params = {'vec': vec, 'hostgroup': hostgroup or None, 'trigger': exclude_trigger_id,
              'min_sim': min_similarity, 'k': k, 'reference': include_reference,
              'terms': _keywords(query) if include_reference else [], 'min_terms': KEYWORD_MIN_TERMS,
              'nvr_terms': [t for t in _keywords(query) if t not in _NVR_GENERIC] if include_reference else [],
              'sources': sources or None, 'refsrc': list(REFERENCE_SOURCES),
              'fleet': list({_NVR_FLEET_TOPICS[w] for w in re.findall(r'[a-z]+', query.lower())
                             if w in _NVR_FLEET_TOPICS}) if include_reference else [],
              'fleet_boost': NVR_FLEET_BOOST}
    with connect() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r['match'] = 'similar' if r['similarity'] >= min_similarity else 'keyword'
        r['similarity'] = round(float(r['similarity']), 3)
        r.pop('kw', None)
    for r in exact:
        r['similarity'] = 1.0
    seen = {(r['source'], r['source_id']) for r in exact}
    rows = [r for r in rows if (r['source'], r['source_id']) not in seen]
    return (exact + rows)[:max(k, len(exact))]


# ---------------------------------------------------------------------------
# Hybrid search for the portal (2026-12-03): vector + BM25, fused with
# reciprocal rank fusion. Measured on 32 real questions (English + Hinglish,
# SOP / host / incident): hybrid found the right document in the top 3 for
# 30/32 against 26/32 for vector only -- nomic-embed-text is English-only,
# while host names, ticket ids, error words ("blackhole", "gi20") are exact
# terms that BM25 ranks well. Live NVR status (nvr_status) and web pages are
# not part of it.
# ---------------------------------------------------------------------------
HYBRID_CANDIDATES = 40
RRF_K = 60
# BM25 share in the fusion; 0.3 tuned on rag-eval with embeddinggemma (2026-12-04)
BM25_WEIGHT = float(os.getenv('RAG_BM25_WEIGHT', '0.3'))
BM25_K1, BM25_B = 1.2, 0.75
# Hinglish -> the English words the documents use (BM25 side only)
_QUERY_SYNONYMS = {
    'band': ['down', 'offline'], 'atka': ['stuck', 'pending'], 'atki': ['stuck', 'pending'],
    'hatana': ['remove', 'uninstall', 'rollback'], 'hatao': ['remove', 'uninstall'],
    'banaye': ['create'], 'banana': ['create'], 'banao': ['create'], 'naya': ['new', 'create'],
    'nayi': ['new', 'create'], 'daale': ['install'], 'dale': ['install'], 'daalna': ['install'],
    'lagaye': ['install', 'add'], 'lagana': ['install', 'add'], 'jodna': ['add'], 'jode': ['add'],
    'bhara': ['full', 'space'], 'full': ['space', 'low'], 'bandh': ['down'], 'chalu': ['enable', 'start'],
    'baar': ['times'], 'pehle': ['history', 'before'], 'matlab': ['means'], 'dikkat': ['problem'],
    'slow': ['high', 'utilization'], 'bangalore': ['bengaluru'], 'gurgaon': ['gurugram'],
}
_BM25_EXCLUDE = ('web', 'nvr_status')


def _tok(text: str) -> List[str]:
    return [w for w in re.findall(r'[a-z0-9]+', text.lower().replace('_', ' '))
            if len(w) > 1 and w not in _STOPWORDS]


def _qtok(query: str) -> List[str]:
    out = []
    for w in _tok(query):
        out.append(w)
        out += _QUERY_SYNONYMS.get(w, [])
    return list(dict.fromkeys(out))


class _Bm25:
    """In-memory BM25 over the store, rebuilt when the table changes."""

    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.docs: List[Dict[str, Any]] = []
        self.post: Dict[str, List[tuple]] = {}
        self.dl: List[int] = []
        self.avg = 1.0

    def _refresh(self, cur) -> None:
        cur = cur.connection.cursor()   # plain tuples: callers pass a RealDictCursor
        cur.execute("SELECT count(*), max(indexed_at) FROM rag_documents WHERE source <> ALL(%s)",
                    (list(_BM25_EXCLUDE),))
        key = tuple(cur.fetchone())
        if key == self.key:
            return
        cur.execute("""SELECT id, source, source_id, trigger_id, hostgroups, content FROM rag_documents
                       WHERE source <> ALL(%s)""", (list(_BM25_EXCLUDE),))
        docs, post, dl = [], {}, []
        for i, (did, src, sid, tid, groups, content) in enumerate(cur.fetchall()):
            docs.append({'id': did, 'source': src, 'source_id': sid, 'trigger_id': tid, 'hostgroups': groups or []})
            tf = Counter(_tok(content))
            dl.append(sum(tf.values()))
            for w, n in tf.items():
                post.setdefault(w, []).append((i, n))
        self.docs, self.post, self.dl = docs, post, dl
        self.avg = (sum(dl) / len(dl)) if dl else 1.0
        self.key = key
        logger.info(f'BM25 index rebuilt: {len(docs)} documents, {len(post)} terms')

    def search(self, cur, terms: List[str], allow) -> List[tuple]:
        """-> [(doc dict, score, matched terms)] best first, filtered by allow(doc)."""
        with self.lock:
            self._refresh(cur)
            n = len(self.docs)
            score: Dict[int, float] = {}
            matched: Dict[int, int] = {}
            for w in terms:
                plist = self.post.get(w)
                if not plist:
                    continue
                idf = math.log(1 + (n - len(plist) + 0.5) / (len(plist) + 0.5))
                for i, tf in plist:
                    norm = tf * (BM25_K1 + 1) / (tf + BM25_K1 * (1 - BM25_B + BM25_B * self.dl[i] / self.avg))
                    score[i] = score.get(i, 0.0) + idf * norm
                    matched[i] = matched.get(i, 0) + 1
            ranked = sorted(score, key=lambda i: -score[i])
            return [(self.docs[i], score[i], matched[i]) for i in ranked if allow(self.docs[i])]


_bm25 = _Bm25()
_ROW_COLS = """id, source, source_id, host_id, host_name, trigger_id, trigger_name, severity,
               extract(epoch FROM occurred_at)::bigint AS occurred_at, content, metadata,
               1 - (embedding <=> %(vec)s::vector) AS similarity"""


def _dedup_key(r: Dict[str, Any]) -> tuple:
    # One row per trigger and source: a flapping alert has hundreds of RCA docs.
    return (r['source'], r.get('trigger_id') or r['source_id'])


def _hybrid(query: str, hostgroup: Optional[str], exclude_trigger_id: Optional[str],
            k: int, min_similarity: float) -> List[Dict[str, Any]]:
    def allow(d) -> bool:
        if d['source'] in _BM25_EXCLUDE:
            return False
        if exclude_trigger_id and d.get('trigger_id') == exclude_trigger_id:
            return False
        if not hostgroup or d['source'] in SHARED_SOURCES:
            return True
        groups = d.get('hostgroups') or []
        return (d['source'] == 'sop' and not groups) or hostgroup in groups

    vec = _vector_literal(embed_query(query))
    terms = _qtok(query)
    with connect() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        # Enough neighbours to survive the per-trigger dedup (pgvector >= 0.8)
        cur.execute("SET LOCAL hnsw.ef_search = 1000")  # ~10k rows: near-exact recall, ~200 ms (ef 200 gave recall@10 0.85, 2026-12-04)
        cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        cur.execute(f"""SELECT {_ROW_COLS}, hostgroups FROM rag_documents
                        WHERE source <> ALL(%(excl)s)
                        ORDER BY embedding <=> %(vec)s::vector LIMIT 400""",
                    {'vec': vec, 'excl': list(_BM25_EXCLUDE)})
        vrows, seen = [], set()
        for r in sorted(cur.fetchall(), key=lambda r: -r['similarity']):
            r = dict(r)
            if not allow(r) or _dedup_key(r) in seen:
                continue
            seen.add(_dedup_key(r))
            vrows.append(r)
            if len(vrows) >= HYBRID_CANDIDATES:
                break

        bhits, bseen = [], set()
        for d, sc, m in _bm25.search(cur, terms, allow):
            if _dedup_key(d) in bseen:
                continue
            bseen.add(_dedup_key(d))
            bhits.append((d['id'], sc, m))
            if len(bhits) >= HYBRID_CANDIDATES:
                break
        rows = {r['id']: r for r in vrows}
        missing = [i for i, _, _ in bhits if i not in rows]
        if missing:
            cur.execute(f"SELECT {_ROW_COLS}, hostgroups FROM rag_documents WHERE id = ANY(%(ids)s)",
                        {'vec': vec, 'ids': missing})
            for r in cur.fetchall():
                rows[r['id']] = dict(r)

        fused: Dict[int, float] = Counter()
        for rank, r in enumerate(vrows):
            fused[r['id']] += 1 / (RRF_K + rank)
        kw = {}
        for rank, (i, _, m) in enumerate(bhits):
            fused[i] += BM25_WEIGHT / (RRF_K + rank)
            kw[i] = m
        out, taken = [], set()
        for i, _ in sorted(fused.items(), key=lambda x: -x[1]):
            r = rows.get(i)
            if not r:
                continue
            sim, m = float(r['similarity']), kw.get(i, 0)
            # Relevance gate: close in meaning, or sharing real words with the question
            if not (sim >= min_similarity or m >= KEYWORD_MIN_TERMS or (m >= 1 and sim >= min_similarity - 0.08)):
                continue
            if _dedup_key(r) in taken:
                continue
            taken.add(_dedup_key(r))
            r['match'] = 'similar' if sim >= min_similarity else 'keyword'
            r['similarity'] = round(sim, 3)
            out.append(r)
        # A trigger's history document already carries its last root cause
        hist = {r.get('trigger_id') for r in out if r['source'] == 'incident_history'}
        out = [r for r in out if not (r['source'] == 'zabbix_rca' and r.get('trigger_id') in hist)]
        out = _expand_sop_sections(cur, out)[:k]
    for r in out:
        r.pop('id', None)
        r.pop('hostgroups', None)
    return out


def _expand_sop_sections(cur, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """An SOP hit becomes its whole section (every step, in order), once."""
    want = {(r['metadata'].get('sop_id'), r['metadata'].get('section'))
            for r in rows if r['source'] == 'sop' and r['metadata'].get('section') is not None}
    if not want:
        return rows
    cur = cur.connection.cursor()   # plain tuples: callers pass a RealDictCursor
    cur.execute("""SELECT metadata, content FROM rag_documents WHERE source = 'sop'
                   AND metadata->>'sop_id' = ANY(%s)""", ([str(s) for s, _ in want],))
    parts: Dict[tuple, List[tuple]] = {}
    for meta, content in cur.fetchall():
        key = (meta.get('sop_id'), meta.get('section'))
        if key in want:
            parts.setdefault(key, []).append((meta.get('part') or 0, content, meta))
    out, done = [], set()
    for r in rows:
        meta = r['metadata']
        key = (meta.get('sop_id'), meta.get('section'))
        if r['source'] != 'sop' or key not in parts:
            out.append(r)
            continue
        if key in done:
            continue
        done.add(key)
        chunks = sorted(parts[key], key=lambda x: x[0])
        head = chunks[0][1].split('\n', 1)[0]
        body = '\n'.join(c.split('\n', 1)[1] if '\n' in c else '' for _, c, _ in chunks)
        pages = sorted({p for _, _, m in chunks for p in (m.get('pages') or [])})
        r = dict(r, content=f'{head}\n{body}',
                 metadata=dict(meta, pages=pages, steps=[s for _, _, m in chunks for s in (m.get('steps') or [])]))
        out.append(r)
    return out


def web_indexed(url_keys: List[str], days: int) -> set:
    """url_keys of web pages already stored and younger than `days`."""
    if not url_keys:
        return set()
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT metadata->>'url_key' FROM rag_documents
                       WHERE source = 'web' AND metadata->>'url_key' = ANY(%s)
                         AND indexed_at > now() - make_interval(days => %s)""", (url_keys, days))
        return {r[0] for r in cur.fetchall()}


def web_replace(url_key: str, docs: List[Dict[str, Any]], vectors: List[List[float]]) -> None:
    """Store one page's chunks, dropping what an older fetch of it left."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM rag_documents WHERE source = 'web' AND metadata->>'url_key' = %s", (url_key,))
    if docs:
        upsert(docs, vectors)


def web_prune(days: int) -> int:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM rag_documents WHERE source = 'web' AND indexed_at < now() - make_interval(days => %s)",
                    (days,))
        return cur.rowcount


def web_search(query: str, url_keys: List[str], k: int, min_similarity: float,
               per_page: int = 2) -> List[Dict[str, Any]]:
    """Chunks of these web pages closest to `query`; at most `per_page` from
    one page so a single long page can't fill every slot. Same keyword
    rescue as SOPs: KEYWORD_MIN_TERMS of the query's words also qualify."""
    if not url_keys:
        return []
    with connect() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("""
            SELECT * FROM (
                SELECT content, metadata, 1 - (embedding <=> %(vec)s::vector) AS similarity,
                       (SELECT count(*) FROM unnest(%(terms)s::text[]) t
                        WHERE content ~* ('\\m' || t || '\\M')) AS kw
                FROM rag_documents
                WHERE source = 'web' AND metadata->>'url_key' = ANY(%(keys)s)
            ) c
            WHERE similarity >= %(min_sim)s OR kw >= %(min_terms)s
            ORDER BY similarity + 0.03 * least(kw, 4) DESC
            LIMIT %(limit)s
        """, {'vec': _vector_literal(embed_query(query)), 'terms': _keywords(query), 'keys': url_keys,
              'min_sim': min_similarity, 'min_terms': KEYWORD_MIN_TERMS, 'limit': k * 4})
        rows = [dict(r) for r in cur.fetchall()]
    picked, per = [], {}
    for r in rows:
        key = r['metadata'].get('url_key')
        if per.get(key, 0) >= per_page:
            continue
        per[key] = per.get(key, 0) + 1
        r['similarity'] = round(float(r['similarity']), 3)
        r.pop('kw', None)
        picked.append(r)
        if len(picked) >= k:
            break
    return picked


def stats() -> Dict[str, Any]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT source, count(*), max(indexed_at) FROM rag_documents GROUP BY source")
        return {s: {'documents': n, 'last_indexed': str(t)} for s, n, t in cur.fetchall()}
