#!/usr/bin/env python3
"""
Web RAG for the portal assistant's web_search tool.

web_search.search() only returns the engines' ~300-char snippets, and the
3B model filled the gaps with made-up steps. Here the pages behind the top
results are fetched, their main text extracted (trafilatura for HTML, pypdf
for PDFs), chunked like the SOPs (RecursiveCharacterTextSplitter, 1000/150),
embedded with RAG_EMBED_MODEL and stored in rag_documents as source='web'.
The chunks closest to the question are returned as the answer.

A page stays stored for WEB_CACHE_DAYS, so asking again (or a similar
question hitting the same page) skips the fetch and the embedding.

Fetching search-result URLs from inside the stack is an SSRF risk: only
http(s) URLs whose host resolves to public addresses are fetched, every
redirect hop is checked again, and the body is capped at WEB_FETCH_MAX_BYTES.
"""

import hashlib
import io
import ipaddress
import logging
import socket
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Tuple
from urllib.parse import urljoin, urlparse

import requests
import trafilatura
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

import rag_store
import web_search
from config import (WEB_CACHE_DAYS, WEB_CHUNK_CHARS, WEB_CHUNK_OVERLAP, WEB_FETCH_MAX_BYTES,
                    WEB_FETCH_PAGES, WEB_FETCH_TIMEOUT, WEB_PAGE_MAX_CHARS, WEB_RAG_MIN_SIMILARITY,
                    WEB_RAG_TOP_K)

logger = logging.getLogger(__name__)

USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'
MAX_REDIRECTS = 4
PDF_MAX_PAGES = 15
# Less text than this is a cookie wall, login page or JS-only site.
MIN_PAGE_CHARS = 200

_splitter = RecursiveCharacterTextSplitter(chunk_size=WEB_CHUNK_CHARS, chunk_overlap=WEB_CHUNK_OVERLAP)


def url_key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def _public_url(url: str) -> bool:
    p = urlparse(url)
    if p.scheme not in ('http', 'https') or not p.hostname:
        return False
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == 'https' else 80),
                                   proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def _download(url: str) -> Tuple[str, bytes]:
    for _ in range(MAX_REDIRECTS + 1):
        if not _public_url(url):
            raise ValueError(f'not a public URL: {url}')
        resp = requests.get(url, timeout=WEB_FETCH_TIMEOUT, stream=True, allow_redirects=False,
                            headers={'User-Agent': USER_AGENT, 'Accept-Language': 'en'})
        if resp.is_redirect:
            url = urljoin(url, resp.headers.get('Location', ''))
            resp.close()
            continue
        resp.raise_for_status()
        body = b''
        for part in resp.iter_content(65536):
            body += part
            if len(body) > WEB_FETCH_MAX_BYTES:
                resp.close()
                raise ValueError(f'page larger than {WEB_FETCH_MAX_BYTES} bytes')
        return resp.headers.get('Content-Type', '').lower(), body
    raise ValueError('too many redirects')


def _page_text(url: str) -> str:
    ctype, body = _download(url)
    if 'pdf' in ctype or body[:5] == b'%PDF-':
        pages = PdfReader(io.BytesIO(body)).pages[:PDF_MAX_PAGES]
        text = '\n'.join((p.extract_text() or '') for p in pages)
    else:
        text = trafilatura.extract(body, include_comments=False, include_tables=True) or ''
    return text.strip()[:WEB_PAGE_MAX_CHARS]


def _fetch(result: Dict[str, str]) -> Tuple[Dict[str, str], str]:
    try:
        return result, _page_text(result['url'])
    except Exception as e:
        logger.info(f"Web page not fetched ({result['url']}): {e}")
        return result, ''


def _index(result: Dict[str, str], text: str) -> int:
    key, title = url_key(result['url']), result['title']
    chunks = _splitter.split_text(text)
    docs = [{'source': 'web', 'source_id': f'{key}#{n}',
             'content': f'{title} (part {n + 1}/{len(chunks)}):\n{chunk}',
             'metadata': {'url_key': key, 'url': result['url'], 'title': title, 'part': n + 1}}
            for n, chunk in enumerate(chunks)]
    vectors = rag_store.embed_documents([f'{title}. {c}' for c in chunks])
    rag_store.web_replace(key, docs, vectors)
    return len(docs)


def search(query: str) -> Dict[str, Any]:
    """Web search + RAG over the result pages. `query` must already be
    redacted. passages are the chunks that answer it (may be empty: then
    only the snippets in results are left to show)."""
    results = web_search.search(query)
    if not results:
        return {'results': [], 'passages': []}
    try:
        rag_store.web_prune(WEB_CACHE_DAYS)
        top = results[:WEB_FETCH_PAGES]
        keys = [url_key(r['url']) for r in top]
        cached = rag_store.web_indexed(keys, WEB_CACHE_DAYS)
        todo = [r for r, k in zip(top, keys) if k not in cached]
        indexed = 0
        if todo:
            # Downloads in parallel; embedding stays sequential (Ollama runs
            # one request at a time anyway).
            with ThreadPoolExecutor(max_workers=len(todo)) as pool:
                pages = list(pool.map(_fetch, todo))
            for result, text in pages:
                if len(text) >= MIN_PAGE_CHARS:
                    indexed += _index(result, text)
        passages = rag_store.web_search(query, keys, WEB_RAG_TOP_K, WEB_RAG_MIN_SIMILARITY)
        logger.info(f"Web RAG {query!r}: {len(cached)} page(s) cached, {len(todo)} fetched, "
                    f"{indexed} chunk(s) embedded, {len(passages)} passage(s) returned")
    except Exception as e:
        # The snippets are still an answer; a fetch/embed/DB failure must not lose them.
        logger.warning(f"Web RAG failed for {query!r}, returning snippets only: {e}")
        passages = []
    return {'results': results, 'passages': [{
        'title': p['metadata'].get('title', ''), 'url': p['metadata'].get('url', ''),
        'text': p['content'].split('\n', 1)[-1], 'similarity': p['similarity'],
    } for p in passages]}
