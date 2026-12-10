#!/usr/bin/env python3
"""
Structure-aware chunking of the portal's SOP PDFs (rag_indexer._sop_docs).

The SOPs share one layout (SYSNET template): a cover page, then pages with a
running header ("<Title>  |  SYS-SOP-IT-NNN") and footer ("SYSNET GLOBAL
TECHNOLOGIES | V1.0 For Internal Use Only Page x of y"), a document history
table, a table of contents with dot leaders, numbered sections ("3.2  Installation
Steps") and numbered steps ("Step 4:  ...").

The old page-wise 1000-char split cut steps in half, embedded the header/footer
and TOC on every chunk, and a 4-chunk answer could skip a step. Here:
  - boilerplate (cover, header, footer, TOC, history) is dropped from the text;
    the cover facts (document id, version, date, author) go into one
    "overview" chunk together with Purpose and Scope;
  - one chunk per numbered section, prefixed with its path
    ('SOP "..." > 3.2 Installation Steps');
  - a section longer than MAX_CHARS is split only between "Step N:" blocks
    (or paragraphs/lines when it has no steps), never inside a step, unless a
    single step is itself longer than MAX_CHARS;
  - every chunk records its pages, section number/title and step range, so the
    search can hand back the whole section (rag_store: section expansion).

PDFs with a different layout (no numbered sections found) fall back to
paragraph chunks of up to MAX_CHARS, still with the boilerplate removed.
"""

import re
from typing import Dict, List, Tuple

MAX_CHARS = 1400        # one chunk; ~350 tokens, well inside nomic/bge context
MIN_CHARS = 200         # smaller trailing pieces are merged into the previous one

_HEADING_RE = re.compile(r'^(\d{1,2}(?:\.\d{1,2})?)\.?\s{2,}(\S.{0,80})$')
_STEP_RE = re.compile(r'^Step\s+(\d{1,2})\s*:', re.I)
_TOC_RE = re.compile(r'\.{5,}\s*\d*\s*$')
_FOOTER_RE = re.compile(r'For Internal Use Only|Page \d+ of \d+', re.I)
_DOCID_RE = re.compile(r'\b(SYS-SOP-[A-Z]+-\d+)\b')


def _clean_pages(pages: List[str]) -> Tuple[List[Tuple[int, str]], Dict[str, str]]:
    """-> ([(page, line)], cover facts). Drops cover page, running headers,
    footers, TOC and the document-history table."""
    facts: Dict[str, str] = {}
    lines: List[Tuple[int, str]] = []
    header = None
    for pno, text in enumerate(pages, 1):
        raw = [ln.rstrip() for ln in (text or '').splitlines()]
        if pno == 1 and any('O P E R A T I N G' in ln or 'OPERATING PROCEDURE' in ln.upper() for ln in raw[:3]):
            for ln in raw:
                m = _DOCID_RE.search(ln)
                if m:
                    facts['document_id'] = m.group(1)
                elif re.fullmatch(r'V\d+(\.\d+)*', ln.strip()):
                    facts['version'] = ln.strip()
                elif re.fullmatch(r'[A-Z][a-z]{2} \d{1,2}, \d{4}', ln.strip()):
                    facts['date'] = ln.strip()
            continue
        skip_history = False
        for i, ln in enumerate(raw):
            s = ln.strip()
            if not s:
                continue
            if i == 0 and '|' in s and _DOCID_RE.search(s):
                header = header or s
                continue
            if _FOOTER_RE.search(s) or _TOC_RE.search(s) or s == 'Table of Contents':
                continue
            if s == 'Document History':
                skip_history = True
                continue
            if skip_history:
                # "Version Description Author ..." then one row per version
                if s.startswith('Version ') or re.match(r'^\d+\.\d+\s', s):
                    m = re.match(r'^(\d+\.\d+)\s+(.*?)\s+(\w+)\s+(Mr\.|Ms\.|Mrs\.)', s)
                    if m:
                        facts['author'] = m.group(3)
                    continue
                skip_history = False
            if s.startswith('Figure ') and re.match(r'Figure \d+:', s):
                continue
            lines.append((pno, s))
    return lines, facts


def _sections(lines: List[Tuple[int, str]]) -> List[Dict]:
    secs: List[Dict] = []
    cur = {'num': '', 'title': '', 'lines': []}
    for pno, s in lines:
        m = _HEADING_RE.match(s)
        if m and not _STEP_RE.match(s):
            if cur['lines'] or cur['num']:
                secs.append(cur)
            cur = {'num': m.group(1), 'title': m.group(2).strip(), 'lines': []}
            continue
        cur['lines'].append((pno, s))
    if cur['lines'] or cur['num']:
        secs.append(cur)
    return secs


def _blocks(sec_lines: List[Tuple[int, str]]) -> List[Dict]:
    """Split a section body into steps ("Step N:" up to the next one) or, with
    no steps, into the intro + following text. Each block keeps its pages."""
    blocks: List[Dict] = []
    cur = {'step': None, 'lines': []}
    for pno, s in sec_lines:
        m = _STEP_RE.match(s)
        if m:
            if cur['lines']:
                blocks.append(cur)
            cur = {'step': int(m.group(1)), 'lines': []}
        cur['lines'].append((pno, s))
    if cur['lines']:
        blocks.append(cur)
    return blocks


def _hard_split(text: str, limit: int) -> List[str]:
    out, buf = [], ''
    for ln in text.split('\n'):
        if buf and len(buf) + len(ln) + 1 > limit:
            out.append(buf)
            buf = ''
        buf = f'{buf}\n{ln}' if buf else ln
        while len(buf) > limit:
            out.append(buf[:limit])
            buf = buf[limit:]
    if buf:
        out.append(buf)
    return out


def chunk_sop(title: str, pages: List[str]) -> List[Dict]:
    """-> [{'text', 'embed_text', 'section', 'section_title', 'pages', 'steps', 'kind'}]
    in document order. `text` is what is shown; `embed_text` adds the SOP
    title and section path so a chunk alone says what it is about."""
    lines, facts = _clean_pages(pages)
    if not lines:
        return []
    doc_id = facts.get('document_id', '')
    label = f'SOP "{title}"' + (f' ({doc_id})' if doc_id else '')
    secs = _sections(lines)
    numbered = [s for s in secs if s['num']]
    chunks: List[Dict] = []

    def emit(sec_num, sec_title, parts: List[Tuple[int, str]], steps, kind):
        body = '\n'.join(s for _, s in parts).strip()
        if not body:
            return
        pages_ = sorted({p for p, _ in parts})
        path = f'{sec_num} {sec_title}'.strip()
        for piece in (_hard_split(body, MAX_CHARS) if len(body) > MAX_CHARS + 300 else [body]):
            head = f'{label} > {path}' if path else label
            chunks.append({'text': f'{head}\n{piece}', 'embed_text': f'{title}. {path}. {piece}',
                           'section': sec_num, 'section_title': sec_title, 'pages': pages_,
                           'steps': steps, 'kind': kind})

    if not numbered:
        # Unknown layout: paragraph-ish pieces with boilerplate removed.
        buf: List[Tuple[int, str]] = []
        for item in lines:
            buf.append(item)
            if sum(len(s) + 1 for _, s in buf) >= MAX_CHARS:
                emit('', '', buf, [], 'text')
                buf = []
        if buf:
            emit('', '', buf, [], 'text')
        return chunks

    # Overview: cover facts + Purpose + Scope (+ any intro text before section 1)
    ov_lines: List[Tuple[int, str]] = []
    fact_line = ', '.join(f'{k.replace("_", " ")}: {v}' for k, v in facts.items())
    rest = []
    for s in secs:
        if (not s['num']) or s['title'].lower() in ('purpose', 'scope'):
            ov_lines += ([(s['lines'][0][0] if s['lines'] else 1, f"{s['num']}. {s['title']}")] if s['num'] else [])
            ov_lines += s['lines']
        else:
            rest.append(s)
    if ov_lines or fact_line:
        if fact_line:
            ov_lines = [(ov_lines[0][0] if ov_lines else 1, fact_line)] + ov_lines
        emit('', 'Overview', ov_lines, [], 'overview')

    for s in rest:
        if not s['lines']:
            continue   # a parent heading ("3. Implementation") with only sub-sections
        body_len = sum(len(t) + 1 for _, t in s['lines'])
        if body_len <= MAX_CHARS:
            steps = [b['step'] for b in _blocks(s['lines']) if b['step'] is not None]
            emit(s['num'], s['title'], s['lines'], steps, 'section')
            continue
        # Long section: group whole steps / blocks up to MAX_CHARS
        group: List[Tuple[int, str]] = []
        gsteps: List[int] = []
        for b in _blocks(s['lines']):
            blen = sum(len(t) + 1 for _, t in b['lines'])
            glen = sum(len(t) + 1 for _, t in group)
            if group and glen + blen > MAX_CHARS and glen >= MIN_CHARS:
                emit(s['num'], s['title'], group, gsteps, 'steps' if gsteps else 'section')
                group, gsteps = [], []
            group += b['lines']
            if b['step'] is not None:
                gsteps.append(b['step'])
        if group:
            emit(s['num'], s['title'], group, gsteps, 'steps' if gsteps else 'section')
    return chunks
