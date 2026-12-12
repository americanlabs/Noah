"""Measurements for the model, library and import review (2026-11-03), on
the real local ollama (no hardware needed). Writes one JSON with every
number to the path given.   python3 tests/perf/review_bench.py OUT.json [--quick]
Parts: PDF extraction (time, the reader's peak memory), embedding speed,
index size, search time and memory at scale, retrieval and citation
accuracy, model switching and persistence, USB model import throughput,
cancel and low storage, and an audit of every network lookup and connection."""
import hashlib, json, os, random, resource, shutil, socket, sys, tempfile, threading, time

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)
WORK = tempfile.mkdtemp(prefix="noah-bench-")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
os.environ["NOAH_IMPORT_DIR"] = os.path.join(WORK, "staging")
import stubs  # noqa: E402,F401

# every name lookup and connection, from here on
LOOKUPS, CONNECTS = [], []
_gai, _conn = socket.getaddrinfo, socket.socket.connect


def gai(host, *a, **k):
    LOOKUPS.append(str(host))
    return _gai(host, *a, **k)


def conn(self, address):
    if isinstance(address, tuple):
        CONNECTS.append(str(address[0]))
    return _conn(self, address)


socket.getaddrinfo, socket.socket.connect = gai, conn
import assistant, library, models, modelimport as mi  # noqa: E402
from testpdf import pdf_bytes  # noqa: E402

QUICK = "--quick" in sys.argv
OUT = sys.argv[1]
R = {}
random.seed(7)
WORDS = ("river valley market station engine valve harbour garden kitchen battery cable signal "
         "mountain forest bridge lantern compass shelter bottle blanket").split()


def rss_mb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024


def page_text(i):
    return " ".join(random.choice(WORDS) for _ in range(330)) + " Page marker %d." % i


def note(key, value):
    R[key] = value
    print("%-42s %s" % (key, value), flush=True)


# ---- 1. reading PDFs -------------------------------------------------------------------
for n in ((50, 300) if QUICK else (50, 300, 1500)):
    p = os.path.join(WORK, "book-%d.pdf" % n)
    with open(p, "wb") as f:
        f.write(pdf_bytes([page_text(i) for i in range(n)]))
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    t0 = time.time()
    pages, total = library.extract_pages(p, max_pages=n)
    dt = time.time() - t0
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024
    t1 = time.time()
    pieces = library.chunk_pages(pages)
    note("extract_%d_pages_s" % n, round(dt, 2))
    note("extract_%d_pages_per_s" % n, round(n / dt, 1))
    note("extract_%d_reader_peak_mb" % n, round(max(peak, before / 1024), 1))
    note("chunk_%d_pages_s" % n, round(time.time() - t1, 3))
    note("chunks_per_page", round(len(pieces) / n, 2))
    note("pdf_%d_size_mb" % n, round(os.path.getsize(p) / 1e6, 2))

# ---- 2. embedding speed, index size, import memory --------------------------------------
emb = models.embedding_model()
note("embedding_model", emb)
texts = [page_text(i)[:900] for i in range(64 if QUICK else 256)]
import retrieval  # noqa: E402
retrieval.embed_texts(texts[:2], emb)                      # load it
for batch in (16, 64):
    t0 = time.time()
    for i in range(0, len(texts), batch):
        retrieval.embed_texts(texts[i:i + batch], emb, (10, 600))
    note("embed_batch_%d_chunks_per_s" % batch, round(len(texts) / (time.time() - t0), 1))
lib = library.Library(os.path.join(WORK, "lib"))
p300 = os.path.join(WORK, "book-300.pdf")
rss0 = rss_mb()
peak = [rss0]
stop = threading.Event()


def watch():
    while not stop.wait(0.05):
        peak[0] = max(peak[0], rss_mb())


th = threading.Thread(target=watch, daemon=True)
th.start()
t0 = time.time()
doc = lib.import_pdf(p300)
stop.set()
th.join()
note("import_300_pages_total_s", round(time.time() - t0, 1))
note("import_300_pages_chunks", doc.chunks)
note("import_peak_extra_rss_mb", round(peak[0] - rss0, 1))
note("index_bytes_per_chunk", round(os.path.getsize(lib.path) / max(doc.chunks, 1)))

# ---- 3. search at scale ---------------------------------------------------------------------
import numpy as np  # noqa: E402
dim = len(retrieval.embed_texts(["x"], emb)[0])
note("vector_dims", dim)
scale = 6000 if QUICK else 30000
big = library.Library(os.path.join(WORK, "big"))
big._run(lambda db: db.execute(
    "INSERT INTO documents (sha256, filename, size, pages, indexed_pages, text_pages, chunks, partial, "
    "embed_model, added_at) VALUES ('x', 'big.pdf', 1, 1, 1, 1, ?, 0, ?, 0)", (scale, emb)), write=True)
rows = []
for i in range(scale):
    v = np.random.randn(dim).astype(np.float32)
    rows.append((1, i, i // 3 + 1, i // 3 + 1, page_text(i)[:900], v.tobytes()))
big._run(lambda db: db.executemany("INSERT INTO chunks (doc_id, seq, page_from, page_to, text, vec) "
                                   "VALUES (?, ?, ?, ?, ?, ?)", rows), write=True)
note("scale_chunks", scale)
note("scale_index_mb", round(os.path.getsize(big.path) / 1e6, 1))
rss0 = rss_mb()
t0 = time.time()
big.search(["river engine valve"], {1})
note("search_first_ms", round((time.time() - t0) * 1000))
note("search_vector_cache_mb", round(rss_mb() - rss0, 1))
times = []
for q in ("harbour lantern", "compass shelter blanket", "kitchen battery", "mountain bridge forest"):
    t0 = time.time()
    big.search([q], {1})
    times.append((time.time() - t0) * 1000)
note("search_warm_ms_avg", round(sum(times) / len(times)))
big.close()

# ---- 4. retrieval and citation accuracy ---------------------------------------------------------
FACTS = [("The Varnek generator needs oil grade 15W-40", "What oil grade does the Varnek generator need?"),
         ("Tent poles of the Orlis shelter are stored in the blue bag", "Where are the Orlis shelter tent poles stored?"),
         ("The Kestrel radio channel for the valley is 147.2", "Which radio channel does the Kestrel use for the valley?"),
         ("Filter cartridges of the Brava pump last ninety days", "How long do Brava pump filter cartridges last?"),
         ("The Tolmin stove runs on white gas only", "What fuel does the Tolmin stove run on?"),
         ("Charge the Pellow battery pack for six hours before the first use", "How long should the Pellow battery pack charge first?"),
         ("The Marden bridge is closed to vehicles over three tonnes", "Which vehicles may not cross the Marden bridge?"),
         ("Store the Quill rope dry and away from sunlight", "How should the Quill rope be stored?"),
         ("The Halvor lantern takes four AA batteries", "How many batteries does the Halvor lantern take?"),
         ("Refill the Sunny water tank every Tuesday morning", "When is the Sunny water tank refilled?"),
         ("The Ostra compass must be kept away from magnets", "What must the Ostra compass be kept away from?"),
         ("Seeds for the Lumen garden are planted in late April", "When are the Lumen garden seeds planted?")]
pages, truth = [], {}
for i, (fact, q) in enumerate(FACTS):
    pages.append(page_text(1000 + 2 * i))                  # filler page
    pages.append(page_text(1001 + 2 * i)[:900] + " " + fact + ". " + page_text(5000 + i)[:700])
    truth[q] = 2 * i + 2
facts_pdf = os.path.join(WORK, "facts.pdf")
with open(facts_pdf, "wb") as f:
    f.write(pdf_bytes(pages))
fdoc = lib.import_pdf(facts_pdf)
top1 = recall = 0
for q, page in truth.items():
    hits = lib.search([q], {fdoc.id})
    top1 += bool(hits) and hits[0].page_from <= page <= hits[0].page_to
    recall += any(h.page_from <= page <= h.page_to for h in hits)
note("retrieval_top1_page_accuracy", "%d/%d" % (top1, len(truth)))
note("retrieval_top4_page_recall", "%d/%d" % (recall, len(truth)))

models.startup(assistant._estimate)
chat_model = models.active()
note("chat_model", chat_model)
cited_ok = extra = answered = 0
sample = list(truth.items())[: (4 if QUICK else 8)]
answer_times = []
for q, page in sample:
    c = assistant.Conversation(library=lib)
    c.set_docs({fdoc.id})
    t0 = time.time()
    r = assistant.converse(q, c)
    answer_times.append(time.time() - t0)
    fact = next(f for f, qq in FACTS if qq == q)
    key = [w for w in fact.split() if w[:1].isupper() and w not in ("The", "Store", "Charge", "Refill", "Seeds",
                                                                    "Filter", "Tent")][0]
    answered += key.lower() in r.body.lower() or any(t in r.body for t in fact.split()[-2:])
    cited = [int(x) for x in __import__("re").findall(r"p\. ([\d, ]+)$", r.body.strip().splitlines()[-1])[0].replace(" ", "").split(",") if x] \
        if "Sources:" in r.body else []
    cited_ok += page in cited
    extra += len([x for x in cited if x != page])
    print("    %-55s cited %s (truth %d)" % (q[:55], cited, page), flush=True)
note("answers_with_fact", "%d/%d" % (answered, len(sample)))
note("citation_includes_right_page", "%d/%d" % (cited_ok, len(sample)))
note("citation_extra_pages_total", extra)
note("answer_with_documents_s_avg", round(sum(answer_times) / len(answer_times), 1))

# ---- 5. model switching and persistence ------------------------------------------------------------
chat = [m.name for m in models.discover() if m.chat]
note("chat_models_installed", chat)
if len(chat) >= 2:
    a, b = chat[0], chat[1]
    for name in (b, a, b, a):
        t0 = time.time()
        models.activate(name, assistant._estimate)
        R.setdefault("switch_s", []).append([name, round(time.time() - t0, 1)])
    print("switch_s", R["switch_s"], flush=True)
    ps = models._get("/api/ps").get("models", [])
    note("loaded_after_switch", [(m.get("name"), round((m.get("size") or 0) / 1e9, 2),
                                  round((m.get("size_vram") or 0) / 1e9, 2)) for m in ps])
    models.reset_for_tests()
    name, notice, wanted, ok = models.startup(assistant._estimate)
    note("restart_restores_model", name == a and ok)
    t0 = time.time()
    c = assistant.Conversation()
    assistant.converse("Say hello in three words.", c)
    note("first_answer_after_restart_s", round(time.time() - t0, 1))

# ---- 6. installing a model from a (simulated) USB stick ------------------------------------------
pkgs = [p for p in mi.scan([(mi.ollama_models_dir(), "TEST")]) if p.installable and not p.info.get("embedding")]
small = min(pkgs, key=lambda p: p.size) if pkgs else None
if small is not None:
    usb = os.path.join(WORK, "usb")
    os.makedirs(usb)
    dst = os.path.join(usb, "bench-model.gguf")
    shutil.copyfile(small.model_file, dst)
    with open(dst, "r+b") as f:                            # new weights bytes: a new blob,
        f.seek(small.size - 4096)                          # so the upload really happens
        f.write(os.urandom(4096))
    h = hashlib.sha256(open(dst, "rb").read()).hexdigest()
    with open(dst + ".sha256", "w") as f:
        f.write(h)
    pkg = [p for p in mi.scan([(usb, "USB")]) if p.kind == "gguf"][0]
    stages = {}

    def progress(stage, n, t):
        stages.setdefault(stage, [time.time(), 0])[1] = time.time()
    t0 = time.time()
    name = mi.install(pkg, "noah-bench-import:latest", progress)
    total = time.time() - t0
    note("import_model_mb", round(small.size / 1e6))
    note("import_total_s", round(total, 1))
    for st, (a_, b_) in stages.items():
        note("import_stage_%s_s" % st, round(b_ - a_, 1))
    if "copy" in stages:
        note("import_copy_hash_mb_per_s", round(small.size / 1e6 / max(stages["copy"][1] - stages["copy"][0], 0.01)))
    note("import_staging_empty", not os.listdir(mi.STAGING_DIR))
    mi._delete_model(name)
    # a cancel in the middle
    cancel = threading.Event()
    t0 = time.time()
    try:
        mi.install(pkg, "noah-bench-cancel:latest",
                   lambda st, n, t: cancel.set() if st == "copy" and n > small.size // 3 else None, cancel)
        got = "ok"
    except mi.ImportError_ as e:
        got = e.reason
    note("import_cancel_result", got)
    note("import_cancel_s", round(time.time() - t0, 1))
    note("import_cancel_staging_empty", not os.listdir(mi.STAGING_DIR))
    note("import_cancel_not_installed", "noah-bench-cancel:latest" not in mi.installed_names())

# ---- 7. what touched the network -----------------------------------------------------------------
local = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}
note("network_lookups_not_local", sorted({h for h in LOOKUPS if h not in local}))
note("network_connects_not_local", sorted({h for h in CONNECTS if h not in local}))
with open(OUT, "w") as f:
    json.dump(R, f, indent=1)
print("BENCH DONE", flush=True)
