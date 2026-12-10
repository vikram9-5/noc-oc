#!/usr/bin/env python3
"""
Configuration for the RCA (Root Cause Analysis) service.
All settings can be overridden via environment variables (see docker-compose.yml
-> rca-service service). Mirrors zabbix-glpi-integration/config.py's style.
"""

import os

# =============================================================================
# Zabbix API
# =============================================================================
ZABBIX_URL = os.environ.get('ZABBIX_URL', 'http://zabbix-web:8080/api_jsonrpc.php')
ZABBIX_USER = os.environ.get('ZABBIX_USER', 'Admin')
ZABBIX_PASSWORD = os.environ.get('ZABBIX_PASSWORD', 'zabbix')

# =============================================================================
# Zabbix Postgres/TimescaleDB (read-only history/trends/past-problem context)
# =============================================================================
ZABBIX_DB_HOST = os.environ.get('ZABBIX_DB_HOST', 'postgres')
ZABBIX_DB_PORT = int(os.environ.get('ZABBIX_DB_PORT', '5432'))
ZABBIX_DB_NAME = os.environ.get('ZABBIX_DB_NAME', 'zabbix')
ZABBIX_DB_USER = os.environ.get('ZABBIX_DB_USER', 'zabbix')
ZABBIX_DB_PASSWORD = os.environ.get('ZABBIX_DB_PASSWORD', '')

# =============================================================================
# LLM (local Ollama container -- same model the portal AI Assistant uses,
# so Ollama keeps a single model loaded; nothing leaves the server)
# =============================================================================
OLLAMA_URL = os.environ.get('OLLAMA_URL', 'http://ollama:11434')
RCA_MODEL = os.environ.get('RCA_MODEL', 'qwen2.5:3b-instruct-q4_K_M')
# Must match the portal's LLM_NUM_CTX: Ollama reloads the model whenever a
# request asks for a different context size.
RCA_NUM_CTX = int(os.environ.get('RCA_NUM_CTX', '4096'))
# CPU-only generation: ~30-80s normally, longer while the portal assistant
# holds Ollama's single slot.
RCA_LLM_TIMEOUT = int(os.environ.get('RCA_LLM_TIMEOUT', '300'))
# glpi-webhook endpoint that copies each RCA onto the event's GLPI ticket as
# a private follow-up. Blank disables.
GLPI_RCA_URL = os.environ.get('GLPI_RCA_URL', 'http://glpi-webhook:5002/rca')
# Pending RCAs beyond this are dropped (logged) instead of piling up behind
# the CPU during an alert storm.
RCA_QUEUE_MAX = int(os.environ.get('RCA_QUEUE_MAX', '50'))

# =============================================================================
# RCA behaviour
# =============================================================================
# How far back to look for recent metric history on the triggering item.
RCA_HISTORY_LOOKBACK_HOURS = int(os.environ.get('RCA_HISTORY_LOOKBACK_HOURS', '2'))
# How far back to look for past occurrences of this same trigger on this host.
RCA_PAST_PROBLEMS_DAYS = int(os.environ.get('RCA_PAST_PROBLEMS_DAYS', '7'))
# If this same trigger already got an LLM RCA within this many hours, reuse
# that text instead of calling the LLM again. Flapping triggers (~80 of them
# opening/closing every few minutes) were producing ~15,000 events/day --
# far more than the CPU-only local model can analyze. 0 disables the cooldown.
RCA_TRIGGER_COOLDOWN_HOURS = int(os.environ.get('RCA_TRIGGER_COOLDOWN_HOURS', '24'))

# =============================================================================
# RAG (retrieval of similar past incidents, see rag_store.py / rag_indexer.py)
# =============================================================================
# Separate "rag" database + user on the same Postgres server as Zabbix, with
# the pgvector extension. RAG_ENABLED=false skips the retrieve_similar node,
# so the pipeline behaves exactly as it did before RAG.
RAG_ENABLED = os.environ.get('RAG_ENABLED', 'true').lower() == 'true'
RAG_DB_NAME = os.environ.get('RAG_DB_NAME', 'rag')
RAG_DB_USER = os.environ.get('RAG_DB_USER', 'rag_user')
RAG_DB_PASSWORD = os.environ.get('RAG_DB_PASSWORD', '')
# embeddinggemma: 768-dim vectors, ~0.6 GB, served by the same Ollama. Chosen
# 2026-12-04 on rag-eval/rag_eval.py (32 real Hinglish/English questions):
# MRR 0.97 vs nomic-embed-text 0.84, bge-m3 0.90, qwen3-embedding:0.6b 0.91.
# Changing it means a full re-index (indexer re-embeds when the model changes;
# build into a fresh RAG_DB_NAME so search keeps working meanwhile).
RAG_EMBED_MODEL = os.environ.get('RAG_EMBED_MODEL', 'embeddinggemma')
RAG_EMBED_NUM_CTX = int(os.environ.get('RAG_EMBED_NUM_CTX', '2048'))
RAG_EMBED_TIMEOUT = int(os.environ.get('RAG_EMBED_TIMEOUT', '60'))
# How many similar past incidents go into the RCA prompt, and how close they
# must be (cosine similarity, 0-1). Below the cut-off the node passes nothing.
RAG_TOP_K = int(os.environ.get('RAG_TOP_K', '4'))
# Cut-offs are per embedding model. embeddinggemma, measured 2026-12-04:
# off-topic questions ("pizza recipe", cricket) top out at 0.22, real portal
# questions 0.24-0.80 (median 0.58), so portal search gates at 0.3 (hybrid
# search also keeps 0.22+ hits that share keywords). For the RCA prompt, 0.62
# passes the same share of alerts as 0.75 did with nomic-embed-text.
RAG_MIN_SIMILARITY = float(os.environ.get('RAG_MIN_SIMILARITY', '0.3'))
RAG_RCA_MIN_SIMILARITY = float(os.environ.get('RAG_RCA_MIN_SIMILARITY', '0.62'))
# Indexer: how far back to look for RCA'd problems, and where runbooks live.
RAG_INDEX_DAYS = int(os.environ.get('RAG_INDEX_DAYS', '180'))
RAG_RUNBOOK_DIR = os.environ.get('RAG_RUNBOOK_DIR', '/app/runbooks')
# Customer portal's SOP library, mounted read-only from the portal_data volume.
PORTAL_DB_PATH = os.environ.get('PORTAL_DB_PATH', '/portal-data/portal.db')
PORTAL_SOP_DIR = os.environ.get('PORTAL_SOP_DIR', '/portal-data/sops')

# =============================================================================
# Web search (internal SearXNG, see web_search.py)
# =============================================================================
# Only runs when RAG found no similar incident. This is the one thing that
# sends data off the server (redacted trigger/error text), so it is off unless
# WEB_SEARCH_ENABLED=true.
WEB_SEARCH_ENABLED = os.environ.get('WEB_SEARCH_ENABLED', 'false').lower() == 'true'
SEARXNG_URL = os.environ.get('SEARXNG_URL', 'http://searxng:8080')
WEB_SEARCH_TOP_K = int(os.environ.get('WEB_SEARCH_TOP_K', '3'))
WEB_SEARCH_SNIPPET_CHARS = int(os.environ.get('WEB_SEARCH_SNIPPET_CHARS', '300'))
WEB_SEARCH_TIMEOUT = int(os.environ.get('WEB_SEARCH_TIMEOUT', '12'))
# Queries shorter than this after redaction (e.g. a trigger that was mostly
# the host name) are not worth searching.
WEB_SEARCH_MIN_QUERY_CHARS = int(os.environ.get('WEB_SEARCH_MIN_QUERY_CHARS', '12'))
# Web RAG for the portal's web_search tool (web_rag.py): the pages behind
# the top results are fetched, chunked like SOPs, embedded into rag_documents
# (source='web') and the chunks closest to the question are returned.
# Embedding runs ~0.36 s/chunk on this CPU, so pages are capped and a
# fetched page is reused for WEB_CACHE_DAYS (then pruned).
WEB_FETCH_PAGES = int(os.environ.get('WEB_FETCH_PAGES', '3'))
WEB_FETCH_TIMEOUT = int(os.environ.get('WEB_FETCH_TIMEOUT', '8'))
WEB_FETCH_MAX_BYTES = int(os.environ.get('WEB_FETCH_MAX_BYTES', str(3 * 1024 * 1024)))
WEB_PAGE_MAX_CHARS = int(os.environ.get('WEB_PAGE_MAX_CHARS', '12000'))
WEB_CHUNK_CHARS = int(os.environ.get('WEB_CHUNK_CHARS', '1000'))
WEB_CHUNK_OVERLAP = int(os.environ.get('WEB_CHUNK_OVERLAP', '150'))
WEB_CACHE_DAYS = int(os.environ.get('WEB_CACHE_DAYS', '30'))
WEB_RAG_TOP_K = int(os.environ.get('WEB_RAG_TOP_K', '3'))
WEB_RAG_MIN_SIMILARITY = float(os.environ.get('WEB_RAG_MIN_SIMILARITY', '0.55'))

# =============================================================================
# Webhook server
# =============================================================================
WEBHOOK_PORT = int(os.environ.get('WEBHOOK_PORT', '5003'))
WEBHOOK_HOST = os.environ.get('WEBHOOK_HOST', '0.0.0.0')

# =============================================================================
# Logging
# =============================================================================
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO')
LOG_FORMAT = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
