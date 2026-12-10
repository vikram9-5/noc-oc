#!/usr/bin/env python3
"""
RCA Service Webhook Server

Receives PROBLEM events from Zabbix (via the "RCA Analysis" webhook Media
Type, see zabbix_mediatype_rca.js), runs the LangGraph RCA pipeline
(graph.py), and writes the result back onto the event as a message so it
shows up in Zabbix's own GUI (Monitoring -> Problems -> Messages).

The LLM is a CPU-only local Ollama model (30-80s per answer), well past the
media type's 30s timeout, so the webhook only queues the event and answers
202 at once; a single background worker runs the pipeline one event at a
time. This needs exactly one gunicorn worker process (see Dockerfile) --
each process would otherwise get its own queue and run in parallel.
"""

import logging
import queue
import threading

from flask import Flask, jsonify, request

import rag_store
import web_rag
import web_search
from config import (LOG_FORMAT, LOG_LEVEL, RAG_ENABLED, RCA_QUEUE_MAX, WEB_SEARCH_ENABLED,
                    WEB_SEARCH_MIN_QUERY_CHARS, WEBHOOK_HOST, WEBHOOK_PORT)
from graph import run_rca

logging.basicConfig(level=getattr(logging, LOG_LEVEL), format=LOG_FORMAT)
logger = logging.getLogger(__name__)

app = Flask(__name__)

_pending: queue.Queue = queue.Queue(maxsize=RCA_QUEUE_MAX)


def _worker():
    while True:
        data = _pending.get()
        try:
            result = run_rca(data)
            if result.get('error') and not result.get('rca_text'):
                logger.warning(f"RCA for event {data['event_id']} produced nothing: {result['error']}")
        except Exception:
            logger.exception(f"RCA pipeline failed for event {data['event_id']}")
        finally:
            _pending.task_done()


threading.Thread(target=_worker, name='rca-worker', daemon=True).start()


@app.route('/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok', 'queued': _pending.qsize()})


@app.route('/rag/search', methods=['POST'])
def rag_search():
    """Semantic search over the RAG store for the portal assistant's
    search_knowledge tool. `hostgroup` is the caller's tenant scope ("" = all
    hosts, admin). Read-only; monitoring-net only, like /webhook."""
    if not RAG_ENABLED:
        return jsonify({'status': 'disabled', 'results': []}), 503
    data = request.get_json(force=True, silent=True) or {}
    query = str(data.get('query') or '').strip()[:500]
    if not query:
        return jsonify({'status': 'error', 'message': 'query is required'}), 400
    try:
        k = max(1, min(int(data.get('k') or 4), 8))
    except (TypeError, ValueError):
        k = 4
    try:
        # Optional source filter, e.g. ["nvr_status"] for the assistant's nvr_search
        sources = [s for s in (data.get('sources') or []) if s in rag_store.SOURCES] or None
        results = rag_store.search(query, hostgroup=str(data.get('hostgroup') or ''), k=k, match_tickets=True,
                                         include_reference=True, sources=sources)
    except Exception as e:
        logger.warning(f"RAG search failed: {e}")
        return jsonify({'status': 'error', 'message': 'knowledge store unavailable'}), 503
    keep = ('source', 'host_name', 'trigger_name', 'severity', 'occurred_at', 'content', 'similarity', 'match')
    meta_keep = ('title', 'section', 'section_title', 'pages', 'steps', 'kind', 'count')
    return jsonify({'status': 'ok', 'results': [
        dict({f: r.get(f) for f in keep},
             meta={f: (r.get('metadata') or {}).get(f) for f in meta_keep if (r.get('metadata') or {}).get(f) is not None})
        for r in results]})


@app.route('/web/search', methods=['POST'])
def web_search_route():
    """Redacted web search through the internal SearXNG plus RAG over the
    result pages (web_rag.py), for the portal assistant's admin-only
    web_search tool. Same redaction as the RCA node; monitoring-net only,
    like /rag/search."""
    if not WEB_SEARCH_ENABLED:
        return jsonify({'status': 'disabled', 'results': []}), 503
    data = request.get_json(force=True, silent=True) or {}
    query = web_search.redact(str(data.get('query') or '')[:300])
    if len(query) < WEB_SEARCH_MIN_QUERY_CHARS:
        return jsonify({'status': 'error', 'message': 'query too short after removing host names/IPs'}), 400
    try:
        found = web_rag.search(query)
    except Exception as e:
        logger.warning(f"Web search failed: {e}")
        return jsonify({'status': 'error', 'message': 'web search unavailable'}), 503
    logger.info(f"Portal web search {query!r} -> {len(found['results'])} result(s), "
                f"{len(found['passages'])} passage(s)")
    return jsonify({'status': 'ok', 'query': query, **found})


@app.route('/rag/stats', methods=['GET'])
def rag_stats():
    try:
        return jsonify({'status': 'ok', 'enabled': RAG_ENABLED, 'sources': rag_store.stats()})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 503


@app.route('/webhook', methods=['POST'])
def webhook():
    data = request.get_json(force=True, silent=True) or {}

    required = ('event_id', 'trigger_id', 'host_id')
    missing = [f for f in required if not data.get(f)]
    if missing:
        logger.warning(f"Webhook payload missing fields {missing}: {data}")
        return jsonify({'status': 'error', 'message': f'missing fields: {missing}'}), 400

    logger.info(f"RCA requested for event {data['event_id']} "
                f"(host={data.get('host_name')}, trigger={data.get('trigger_name')})")

    try:
        _pending.put_nowait(data)
    except queue.Full:
        # Not an error for Zabbix: retrying would just hit the same full queue.
        logger.warning(f"RCA queue full ({RCA_QUEUE_MAX}) -- skipping event {data['event_id']}")
        return jsonify({'status': 'skipped', 'message': 'RCA queue full'}), 200

    return jsonify({'status': 'queued', 'queued': _pending.qsize()}), 202


if __name__ == '__main__':
    app.run(host=WEBHOOK_HOST, port=WEBHOOK_PORT)
