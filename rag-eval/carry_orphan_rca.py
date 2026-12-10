"""One-off (2026-12-04): copy zabbix_rca docs whose trigger was deleted in Zabbix
from the old `rag` DB into the current RAG DB, re-embedded with the current model.
The indexer cannot rebuild them (RCA_QUERY joins the live trigger/item/host).
Run in rca-service with RAG_DB_NAME=<target>:  python carry_orphan_rca.py"""
import hashlib, json, sys
sys.path.insert(0, "/app")
import psycopg2, psycopg2.extras
import rag_store
from config import ZABBIX_DB_HOST, RAG_DB_USER, RAG_DB_PASSWORD, RAG_DB_NAME

assert RAG_DB_NAME != "rag", "target must not be the old DB"
src = psycopg2.connect(host=ZABBIX_DB_HOST, dbname="rag", user=RAG_DB_USER, password=RAG_DB_PASSWORD)
with rag_store.connect() as c, c.cursor() as cur:
    cur.execute("SELECT source_id FROM rag_documents WHERE source = 'zabbix_rca'")
    have = {r[0] for r in cur.fetchall()}
with src.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
    cur.execute("""SELECT source_id, host_id, host_name, hostgroups, trigger_id, trigger_name, severity,
                          extract(epoch FROM occurred_at)::bigint AS occurred_at, content, metadata
                   FROM rag_documents WHERE source = 'zabbix_rca'""")
    rows = [r for r in cur.fetchall() if r["source_id"] not in have]
print(f"{len(rows)} docs to carry over")
docs = []
for r in rows:
    analysis = r["content"].split("Analysis at the time:", 1)[-1].strip()
    groups = r["hostgroups"] or []
    et = (f"{r['trigger_name']} on {r['host_name']} ({', '.join(groups)}). "
          f"Item: {(r['metadata'] or {}).get('item', '')}. {analysis}")
    md = dict(r["metadata"] or {})
    md["ehash"] = hashlib.sha1((rag_store.RAG_EMBED_MODEL + "\n" + et).encode()).hexdigest()
    md["trigger_deleted"] = True
    docs.append({**r, "source": "zabbix_rca", "metadata": md, "embed_text": et})
for i in range(0, len(docs), 32):
    b = docs[i:i + 32]
    rag_store.upsert(b, rag_store.embed_documents([d["embed_text"] for d in b]))
    print(f"{i + len(b)}/{len(docs)}", flush=True)
