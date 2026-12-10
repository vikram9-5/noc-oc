#!/usr/bin/env python3
"""
Web search through the internal SearXNG container, used by the RCA graph's
web_search node when RAG found no similar past incident.

This is the only part of the RCA that sends anything off the server, so the
query is just the trigger and poller error text with the host name, IPs,
MACs, URLs, e-mail addresses, FQDNs and site-style host names (SGT-SRV-ESX01)
stripped out. Results are short snippets: the 3B model has a 4096-token
context and they are hints, not evidence.
"""

import logging
import re
from typing import Dict, List

import requests

from config import SEARXNG_URL, WEB_SEARCH_SNIPPET_CHARS, WEB_SEARCH_TIMEOUT, WEB_SEARCH_TOP_K

logger = logging.getLogger(__name__)

_PATTERNS = [
    re.compile(r'https?://\S+'),
    re.compile(r'\S+@\S+\.\w+'),
    re.compile(r'\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b'),          # MAC
    re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?::\d+)?\b'),    # IPv4[/cidr][:port]
    re.compile(r'\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b'),       # IPv6
    re.compile(r'\b[\w-]+(?:\.[\w-]+)+\.(?:local|lan|com|net|org|in|io|corp|internal)\b', re.I),
    re.compile(r'\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+){2,}\b'),                # SGT-SRV-ESX01
]


def redact(text: str, host_name: str = '') -> str:
    # Patterns first: removing the host name first would split an FQDN
    # (core-sw1.sgt.local -> " .sgt.local") so the FQDN pattern misses it.
    for pattern in _PATTERNS:
        text = pattern.sub(' ', text)
    if host_name:
        text = re.sub(re.escape(host_name), ' ', text, flags=re.I)
    # Leftover punctuation from removed tokens ("on : ").
    text = re.sub(r'\s*([:,;])(\s*[:,;])+', r'\1', text)
    return re.sub(r'\s+', ' ', text).strip(' :,;-')


_STOPWORDS = {'the', 'and', 'for', 'with', 'from', 'how', 'what', 'why', 'does', 'not',
              'fix', 'error', 'issue', 'problem', 'meaning', 'kya', 'hai', 'kaise'}


def _keywords(text: str) -> set:
    return {w for w in re.findall(r'[a-z0-9]+', text.lower()) if len(w) >= 3 and w not in _STOPWORDS}


def _relevant(query_words: set, result: Dict[str, str]) -> bool:
    # Engines pad thin queries with generic pages ("Support - Hikvision
    # Global"); the 3B model then builds an answer on them. Keep a result only
    # if it shares at least half the query's keywords (and at least 2).
    if not query_words:
        return True
    words = _keywords(f"{result['title']} {result['snippet']} {result['url']}")
    need = min(len(query_words), max(2, (len(query_words) + 1) // 2))
    return len(query_words & words) >= need


def search(query: str) -> List[Dict[str, str]]:
    resp = requests.get(f"{SEARXNG_URL}/search",
                        params={'q': query, 'format': 'json', 'language': 'en'},
                        timeout=WEB_SEARCH_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    # Every engine blocked (CAPTCHA / rate limit) is an outage, not "the web
    # has nothing": raise so callers report it as unavailable.
    if not data.get('results') and data.get('unresponsive_engines'):
        raise RuntimeError(f"all search engines failed: {data['unresponsive_engines']}")
    query_words = _keywords(query)
    results = []
    for r in data.get('results', []):
        snippet = re.sub(r'\s+', ' ', r.get('content') or '').strip()
        if not snippet:
            continue
        result = {'title': (r.get('title') or '')[:120],
                  'url': r.get('url', ''),
                  'snippet': snippet[:WEB_SEARCH_SNIPPET_CHARS]}
        if not _relevant(query_words, result):
            continue
        results.append(result)
        if len(results) >= WEB_SEARCH_TOP_K:
            break
    return results
