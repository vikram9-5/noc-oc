"""Offline RAG eval: embedding models x retrieval mode x SOP chunking.
Runs inside rca-service (reads rag DB + portal SOP PDFs, calls Ollama)."""
import json, math, re, sqlite3, sys, time, urllib.request
from collections import Counter
sys.path.insert(0, "/app"); sys.path.insert(0, "/tmp")
import rag_store, sop_chunker
from pypdf import PdfReader

OLLAMA = "http://ollama:11434/api/embed"
PREFIX = {  # (doc, query)
    "nomic-embed-text": ("search_document: ", "search_query: "),
    "bge-m3": ("", ""),
    "qwen3-embedding:0.6b": ("", "Instruct: Given an IT operations question (English or Hinglish), retrieve the SOP section, host profile or past incident that answers it\nQuery: "),
    "embeddinggemma": ("title: none | text: ", "task: search result | query: "),
    "granite-embedding:278m": ("", ""),
}

def embed(model, texts, prefix):
    out = []
    for i in range(0, len(texts), 16):
        body = json.dumps({"model": model, "input": [prefix + t for t in texts[i:i+16]], "truncate": True,
                           "keep_alive": "5m"}).encode()
        r = urllib.request.urlopen(urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"}), timeout=600)
        out += json.loads(r.read())["embeddings"]
    return out

def norm(v):
    n = math.sqrt(sum(x*x for x in v)) or 1
    return [x/n for x in v]

# ---------------- corpus ----------------
def sop_new():
    c = sqlite3.connect("file:/portal-data/portal.db?mode=ro", uri=True)
    docs = []
    for sid, title, stored in c.execute("select id,title,stored_name from sops order by id"):
        pages = [p.extract_text() or "" for p in PdfReader("/portal-data/sops/" + stored).pages]
        for ch in sop_chunker.chunk_sop(title, pages):
            docs.append({"kind": "sop", "sop": sid, "section": ch["section"] or ch["section_title"],
                         "text": ch["text"], "embed": ch["embed_text"]})
    return docs

def db_rows(sql):
    with rag_store.connect() as conn, conn.cursor() as cur:
        cur.execute(sql); return cur.fetchall()

def sop_old():
    return [{"kind": "sop", "sop": int(m["sop_id"]), "section": "?", "text": c,
             "embed": f'{m["title"]}. {c.split(chr(10),1)[1]}'}
            for c, m in db_rows("SELECT content, metadata FROM rag_documents WHERE source='sop'")]

def others():
    hosts = [{"kind": "host", "host": h, "text": c, "embed": c}
             for h, c in db_rows("SELECT host_name, content FROM rag_documents WHERE source='host_inventory'")]
    rca = [{"kind": "rca", "host": h, "trigger": t, "text": c, "embed": c} for h, t, c in db_rows(
        "SELECT DISTINCT ON (trigger_id) host_name, trigger_name, content FROM rag_documents "
        "WHERE source='zabbix_rca' ORDER BY trigger_id, occurred_at DESC")]
    return hosts + rca

# ---------------- queries ----------------
S = lambda sop, sec, ph: {"kind": "sop", "sop": sop, "section": sec, "ph": ph}
H = lambda h: {"kind": "host", "host": h}
R = lambda h, t: {"kind": "rca", "host": h, "trigger": t}
QUERIES = [
 ("linux server pe zabbix agent kaise install kare", S({2}, "3.2", ["apt install zabbix-agent", "systemctl enable zabbix-agent"])),
 ("install zabbix agent on ubuntu server", S({2}, "3.2", ["apt install zabbix-agent", "systemctl enable zabbix-agent"])),
 ("windows server me zabbix agent kaise daale", S({1}, "3.2", ["download_agents", "Click Finish"])),
 ("zabbix agent windows install hone ke baad verify kaise kare", S({1}, "3.3", ["services.msc"])),
 ("linux zabbix agent hatana hai rollback", S({2}, "4", ["apt remove zabbix-agent"])),
 ("aws vpc peering inter region steps", S({6}, "3.3", ["Accept request", "Add Route"])),
 ("aws peering pending acceptance me atka hai", S({6}, "3.5", ["Not accepted in Region B"])),
 ("aws route table me blackhole dikh raha hai", S({6}, "3.5", ["Blackhole"])),
 ("oci vcn remote peering kaise kare", S({5}, "3.3", ["Establish Connection"])),
 ("oci rpc pending me atka hua hai", S({5}, "3.5", ["RPC stuck at Pending"])),
 ("oci console me nayi vm instance kaise create kare", S({7}, "3.3", ["Create instance"])),
 ("switch pe snmp community kaise configure kare", S({3}, "3.2", ["community string"])),
 ("zabbix me naya host kaise add kare", S({4}, "3.3", ["Create host"])),
 ("nvr ko zabbix me kaunsa template lagta hai", S({4}, "3.2", ["Generic by SNMP NVR"])),
 ("zabbix agent ke liye kaunse port allow karne hai", S({1, 2}, "3.1", ["10050"])),
 ("snmp configure karne ke baad snmpwalk se verify", S({3}, "3.3", ["snmpwalk"])),
 ("oci vm ka ssh security best practice", S({7}, "3.5", ["Restrict SSH"])),
 ("DB01 server ka IP kya hai", H("DB01")),
 ("whitefield cctv ki details", H("BENGALURU_WHITEFIELD CCTV")),
 ("UAT-BOT_MIS ka technical naam", H("UAT-BOT_MIS")),
 ("indore branch camera ip", H("INDORE_BRANCH  CCTV")),
 ("HPW server kaunse group me hai", H("HPW")),
 ("SGT-DBSRV01 memory high pehle bhi hua tha kya", R("SGT-DBSRV01", "Memory")),
 ("ESXI hypervisor down kyu hua tha", R("ESXI 1", "Hypervisor is down")),
 ("sophos firewall ping unavailable root cause", R("Sophos Firewall", "ICMP")),
 ("DB01 G drive backup disk full", R("DB01", "DB_Backup(G:)")),
 ("DIST-CAM-WIFI-2 port link down baar baar kyu", R("DIST-CAM-WIFI-2", "Link down")),
 ("balasore nvr not reachable", R("BALASORE", "Not reachable")),
 ("tally server memory issue", R("Tally", "Memory")),
 ("CET-SF-DIST1 interface gi20 link down", R("CET-SF-DIST1", "gi20")),
 ("EOD new server ki memory kyu high rehti hai", R("EOD new", "Memory")),
 ("DB02 cpu high", R("DB02", "CPU")),
]

def is_hit(d, g):
    if d["kind"] != g["kind"]: return False
    if g["kind"] == "sop": return d["sop"] in g["sop"] and (d["section"] in ("?", g["section"]))
    if g["kind"] == "host": return d["host"] == g["host"]
    return g["host"] in (d["host"] or "") and g["trigger"].lower() in (d["trigger"] or "").lower()

def phrase_ok(top, g):
    blob = " ".join(re.sub(r"\s+", " ", d["text"]) for d in top if d["kind"] == "sop")
    return all(p in blob for p in g["ph"])

# ---------------- BM25 ----------------
STOP = rag_store._STOPWORDS
tok = lambda s: [w for w in re.findall(r"[a-z0-9]+", s.lower().replace("_", " ")) if w not in STOP and len(w) > 1]
def bm25_rank(corpus, q):
    docs = [tok(d["embed"]) for d in corpus]; N = len(docs); avg = sum(map(len, docs)) / N
    df = Counter(w for d in docs for w in set(d)); qs = tok(q); sc = []
    for i, d in enumerate(docs):
        tf = Counter(d); s = 0
        for w in qs:
            if tf[w]:
                idf = math.log(1 + (N - df[w] + .5) / (df[w] + .5))
                s += idf * tf[w] * 2.2 / (tf[w] + 1.2 * (.25 + .75 * len(d) / avg))
        sc.append(s)
    return sorted(range(N), key=lambda i: -sc[i])

def evaluate(model, corpus, label):
    dp, qp = PREFIX[model]
    t = time.time(); dv = [norm(v) for v in embed(model, [d["embed"] for d in corpus], dp)]
    dt = time.time() - t
    t = time.time(); qv = [norm(v) for v in embed(model, [q for q, _ in QUERIES], qp)]
    qt = (time.time() - t) / len(QUERIES)
    res = {}
    for mode in ("vector", "hybrid", "hyb.5", "hyb.3"):
        h1 = h3 = mrr = ph = 0; fails = []; byk = Counter(); nk = Counter()
        for (q, g), v in zip(QUERIES, qv):
            vr = sorted(range(len(corpus)), key=lambda i: -sum(a*b for a, b in zip(v, dv[i])))
            if mode.startswith("hyb"):
                bw = {"hybrid": 1.0, "hyb.5": 0.5, "hyb.3": 0.3}[mode]
                br = bm25_rank(corpus, q); rrf = Counter()
                for r, i in enumerate(vr[:50]): rrf[i] += 1 / (60 + r)
                for r, i in enumerate(br[:50]): rrf[i] += bw / (60 + r)
                order = [i for i, _ in rrf.most_common()]
            else:
                order = vr
            ranks = [r for r, i in enumerate(order[:10]) if is_hit(corpus[i], g)]
            nk[g["kind"]] += 1
            if ranks:
                mrr += 1 / (ranks[0] + 1); h1 += ranks[0] == 0; h3 += ranks[0] < 3; byk[g["kind"]] += ranks[0] < 3
            else:
                fails.append(q)
            if g["kind"] == "sop": ph += phrase_ok([corpus[i] for i in order[:3]], g)
        n = len(QUERIES)
        res[mode] = (h1, h3, mrr / n, ph, dict(byk), fails)
        print(f"{label:38} {mode:6} hit@1 {h1:2}/{n}  hit@3 {h3:2}/{n}  MRR {mrr/n:.3f}  sop-answer-complete@3 {ph:2}/17  "
              f"by-kind@3 {dict(byk)}  | embed {len(corpus)} docs {dt:5.0f}s, query {qt*1000:4.0f}ms", flush=True)
        if fails: print("      miss@10:", fails, flush=True)
    return res

if __name__ == "__main__":
    base = others(); new = sop_new()
    which = sys.argv[1:]
    for m in which:
        if m.startswith("old:"):
            evaluate(m[4:], sop_old() + base, f"{m[4:]} + OLD-SOP-chunks")
        else:
            evaluate(m, new + base, f"{m} + new-SOP-chunks")
