import json, os, re, sys, hashlib, uuid, urllib.request, urllib.error, http.cookiejar
from datetime import datetime, timezone

BASE = "https://edgeever.599516462gcj.workers.dev"
PW = os.environ["ADMIN_PASSWORD"]
CF = os.environ["CF_TOKEN"]
ACCT = os.environ["CF_ACCOUNT"]
DRY = os.environ.get("DRY_RUN", "true") == "true"

cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.addheaders = [("User-Agent", "edgeever-migration/1.0")]

def req(method, url, body=None, headers=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers: h.update(headers)
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with op.open(r, timeout=timeout) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try: return e.code, json.loads(raw)
        except: return e.code, {"raw": raw[:300]}

def d1(db, sql):
    code, d = req("POST", f"https://api.cloudflare.com/client/v4/accounts/{ACCT}/d1/database/{db}/query", {"sql": sql},
                  {"Authorization": f"Bearer {CF}"})
    if code != 200 or not d.get("success"):
        raise RuntimeError(f"D1 query failed: {code} {str(d)[:200]}")
    return d["result"][0]["results"]

def d1_all(db, base_sql):
    out, off = [], 0
    while True:
        rows = d1(db, f"{base_sql} LIMIT 20 OFFSET {off}")
        if not rows: break
        out.extend(rows); off += len(rows)
        if len(rows) < 20: break
    return out

def norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip()

def ck(title, content):
    return hashlib.sha256((norm(title) + "\x00" + norm(content)).encode()).hexdigest()

def iso(ms):
    if not ms: return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except: return None

# ---------- login ----------
code, d = req("POST", f"{BASE}/api/v1/auth/login", {"username": "admin", "password": PW})
if code != 200 or not d.get("authenticated"):
    print("LOGIN_FAILED", code, str(d)[:200]); sys.exit(1)
print("LOGIN_OK user=", d.get("user", {}).get("username"))

# ---------- notebooks ----------
code, d = req("GET", f"{BASE}/api/v1/notebooks")
if code != 200:
    print("LIST_NOTEBOOKS_FAILED", code, str(d)[:200]); sys.exit(1)
nbs = d.get("notebooks") or d.get("items") or []
print("EXISTING_NOTEBOOKS", len(nbs), [n.get("name") for n in nbs][:10])
byname = {n.get("name"): n for n in nbs}

def ensure_nb(name):
    if name in byname: return byname[name]["id"]
    if DRY:
        print(f"[dry] would create notebook {name}")
        return None
    code, d = req("POST", f"{BASE}/api/v1/notebooks", {"name": name})
    if code not in (200, 201):
        print("CREATE_NB_FAILED", name, code, str(d)[:200]); return None
    nid = (d.get("notebook") or d).get("id")
    byname[name] = {"id": nid, "name": name}
    print("CREATED_NOTEBOOK", name, nid)
    return nid

# ---------- extract ----------
def load_inkstone():
    rows = d1_all("698f9136-b082-4396-8da5-1b35e4ec3d05",
        """SELECT n.id, n.title, n.content, n.created_at, n.updated_at,
                  (SELECT group_concat(t.name, ',') FROM note_tags nt JOIN tags t ON t.id = nt.tag_id WHERE nt.note_id = n.id) AS tags
           FROM notes n WHERE n.deleted_at IS NULL ORDER BY n.updated_at DESC""")
    out = []
    for r in rows:
        tg = [t.strip() for t in (r.get("tags") or "").split(",") if t.strip()]
        out.append({"id": r["id"], "title": (r.get("title") or "").strip()[:160],
                    "content": r.get("content") or "", "tags": tg,
                    "createdAt": iso(r.get("created_at")), "updatedAt": iso(r.get("updated_at"))})
    return out

def load_kb():
    rows = d1_all("748cd8f2-39bd-4792-b996-560c928063af",
        "SELECT id, title, content, tags, created_at, updated_at FROM notes ORDER BY updated_at DESC")
    out = []
    for r in rows:
        raw = r.get("tags") or ""
        tg = []
        if raw:
            if raw.startswith("["):
                try: tg = [str(x) for x in json.loads(raw)]
                except: tg = [raw]
            else:
                tg = [t.strip() for t in re.split(r"[,，]", raw) if t.strip()]
        out.append({"id": r["id"], "title": (r.get("title") or "").strip()[:160],
                    "content": r.get("content") or "", "tags": tg,
                    "createdAt": iso(r.get("created_at")), "updatedAt": iso(r.get("updated_at"))})
    return out

def load_memos():
    rows = d1_all("28a4db97-7789-4728-82e7-fc4c8a634325",
        """SELECT n.id, n.content, n.created_at, n.updated_at,
                  (SELECT group_concat(t.name, ',') FROM note_tags nt JOIN tags t ON t.id = nt.tag_id WHERE nt.note_id = n.id) AS tags
           FROM notes n ORDER BY n.updated_at DESC""")
    out = []
    for r in rows:
        c = r.get("content") or ""
        first = next((l.strip() for l in c.splitlines() if l.strip()), "")
        title = re.sub(r"^#+\s*", "", first)[:160] or "无标题"
        tg = [t.strip() for t in (r.get("tags") or "").split(",") if t.strip()]
        out.append({"id": str(r["id"]), "title": title, "content": c, "tags": tg,
                    "createdAt": iso(r.get("created_at")), "updatedAt": iso(r.get("updated_at"))})
    return out

srcs = []
try:
    a = load_inkstone(); print("SOURCE inkstone", len(a)); srcs.append(("inkstone", "Inkstone 笔记", a))
except Exception as e: print("SKIP inkstone", str(e)[:120])
try:
    b = load_kb(); print("SOURCE ink", len(b)); srcs.append(("ink", "Ink 知识库", b))
except Exception as e: print("SKIP ink", str(e)[:120])
try:
    c = load_memos(); print("SOURCE memos", len(c)); srcs.append(("memos", "Memos 速记", c))
except Exception as e: print("SKIP memos", str(e)[:120])

# ---------- dedupe ----------
seen = {}
total_raw = 0
for key, nbname, items in srcs:
    total_raw += len(items)
plan = []
dup_cross = 0
dup_inner = 0
for key, nbname, items in srcs:   # later sources lose to earlier ones
    local = set()
    for it in items:
        h = ck(it["title"], it["content"])
        if h in seen:
            dup_cross += 1; continue
        if h in local:
            dup_inner += 1; continue
        local.add(h); seen[h] = key
        plan.append((key, nbname, it))
print(f"DEDUPE raw={total_raw} keep={len(plan)} cross_dup={dup_cross} inner_dup={dup_inner}")

# ---------- import ----------
imported = skipped = failed = 0
for key, nbname, items in srcs:
    nb_items = [p for p in plan if p[0] == key]
    if not nb_items: continue
    nid = ensure_nb(nbname)
    if not nid: continue
    for i in range(0, len(nb_items), 25):
        chunk = nb_items[i:i+25]
        payload = {
            "importId": str(uuid.uuid4()),
            "format": "markdown",
            "notebookId": nid,
            "dryRun": DRY,
            "items": [{
                "externalId": f"{key}-{it['id']}",
                "title": it["title"] or None,
                "contentMarkdown": it["content"],
                "tags": it["tags"][:100],
                "createdAt": it["createdAt"],
                "updatedAt": it["updatedAt"],
            } for _, _, it in chunk],
        }
        code, d = req("POST", f"{BASE}/api/v1/imports/memos", payload)
        if code != 200:
            print(f"IMPORT_FAIL {key} batch{i//25} http={code} {str(d)[:200]}")
            failed += len(chunk); continue
        for r in d.get("results", []):
            st = r.get("status")
            if st in ("created", "would_create"): imported += 1
            elif st == "skipped": skipped += 1
            else: failed += 1
        print(f"BATCH {key} {i//25} n={len(chunk)} -> {[(r.get('status')) for r in d.get('results',[])].count('created')} created")

print(f"RESULT dry={DRY} imported={imported} skipped={skipped} failed={failed}")
