"""Regression checks for what the reliability review (2026-11-03) fixed:
an import that fails leaves no file behind (a full disk while copying, or
the index refusing it), the search vector cache stays inside its budget and
search stays right, import vectors are packed, sources name only what the
answer used, and the PDF reader works under its lower memory cap.
Mocked: a fake embedding server on localhost, no model.
    python3 tests/review_test.py   (exit code 1 on any failure)"""
import errno, hashlib, json, math, os, re, shutil, sqlite3, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-review-")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
import stubs  # noqa: E402,F401
import assistant, library, models, retrieval  # noqa: E402
from testpdf import pdf_bytes  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


def vec(text, dims=64):
    v = [0.0] * dims
    for w in re.findall(r"[a-z]{3,}", text.lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % dims] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj):
        d = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)

    def do_GET(self):
        self._send({"models": [dict(name="nomic-embed-text:latest", details={"family": "nomic-bert"})]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/show":
            return self._send({"capabilities": ["embedding"]})
        return self._send({"embeddings": [vec(t) for t in body.get("input", [])]})


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
models.OLLAMA = retrieval.OLLAMA = "http://127.0.0.1:%d" % srv.server_address[1]
models.reset_for_tests()

TOPICS = ["pump valve primer intake", "bread flour starter oven", "radio channel antenna battery",
          "tent pole shelter stake", "lantern wick fuel glass", "compass needle magnet north"]


def make(name, topic, pages=3):
    p = os.path.join(WORK, name)
    with open(p, "wb") as f:
        f.write(pdf_bytes(["%s page %d. " % (topic, i + 1) + (topic + " details and notes. ") * 25
                           for i in range(pages)]))
    return p


# ---- an import that fails leaves nothing behind ----------------------------------
lib = library.Library(os.path.join(WORK, "lib"))
real_copy = shutil.copyfile


def full_disk(src, dst, *a, **k):
    with open(dst, "wb") as f:
        f.write(b"half")
    raise OSError(errno.ENOSPC, "No space left on device")


library.shutil.copyfile = full_disk
try:
    lib.import_pdf(make("a.pdf", TOPICS[0]))
    got = "ok"
except library.LibraryError as e:
    got = e.reason
library.shutil.copyfile = real_copy
check("full-disk-while-copying", got == "disk" and os.listdir(lib.files) == [], "(%s %r)" % (got, os.listdir(lib.files)))

real_run = lib._run


def refusing(fn, write=False):
    if write:
        raise sqlite3.OperationalError("database or disk is full")
    return real_run(fn, write)


lib._run = refusing
try:
    lib.import_pdf(make("b.pdf", TOPICS[1]))
    got = "ok"
except library.LibraryError as e:
    got = e.reason
lib._run = real_run
check("index-refuses-no-copy-left", got == "disk" and os.listdir(lib.files) == [], "(%s %r)" % (got, os.listdir(lib.files)))
doc = lib.import_pdf(make("b.pdf", TOPICS[1]))
check("import-after-failure-works", doc.chunks >= 1 and len(os.listdir(lib.files)) == 2)

# the index's size is checked once the pieces are known, before any search vector is made
real_usage = library.shutil.disk_usage
big_pdf = make("index-heavy.pdf", TOPICS[2], pages=40)
size = os.path.getsize(big_pdf)


class Usage:
    def __init__(self, free):
        self.free = free


library.shutil.disk_usage = lambda path: Usage(size * 2 + library.DISK_RESERVE + 1)   # passes the file check
embeds = []
real_embed = lib._embed_all
lib._embed_all = lambda *a, **k: (embeds.append(1), real_embed(*a, **k))[1]
try:
    lib.import_pdf(big_pdf)
    got = "ok"
except library.LibraryError as e:
    got = e.reason
library.shutil.disk_usage = real_usage
lib._embed_all = real_embed
check("index-size-checked", got == "disk" and not embeds and len(os.listdir(lib.files)) == 2,
      "(%s, %d embeds, %r)" % (got, len(embeds), os.listdir(lib.files)))

# ---- packed vectors; the search cache budget --------------------------------------------
packed = lib._embed_all(["one text", "two text"], "nomic-embed-text:latest")
check("import-vectors-packed", packed and all(isinstance(v, bytes) and len(v) == 64 * 4 for v in packed))
docs = [doc] + [lib.import_pdf(make("t%d.pdf" % i, TOPICS[i % len(TOPICS)], pages=4)) for i in range(2, 8)]
one = lib._load_vectors(docs[1].id)[2].nbytes
library.VECTOR_CACHE_BYTES = one * 3                     # room for three documents
lib._vectors.clear()
ids = {d.id for d in docs}
for topic in TOPICS:                                     # every document searched in turn
    lib.search([topic], ids)
check("cache-stays-in-budget", lib._cached_bytes() <= library.VECTOR_CACHE_BYTES and len(lib._vectors) <= 3,
      "(%d bytes, %d docs)" % (lib._cached_bytes(), len(lib._vectors)))
hits = lib.search(["compass needle magnet north"], ids)
check("search-right-beyond-cache", hits and "compass" in hits[0].text)
library.VECTOR_CACHE_BYTES = one // 2                    # one document larger than all of it
lib._vectors.clear()
hits = lib.search(["lantern wick fuel"], ids)
check("search-right-without-cache", hits and "lantern" in hits[0].text and not lib._cached_bytes())
library.VECTOR_CACHE_BYTES = 128 * 1024 ** 2
row = lib._load_vectors(docs[1].id)[2]
check("vectors-normalised", abs(float((row[0] ** 2).sum()) - 1.0) < 1e-4)

# ---- sources: only what the answer used ---------------------------------------------------
P = library.Passage
fact = P(1, "m.pdf", 7, 7, "The Varnek generator needs oil grade 15W-40, changed every season.")
filler = P(1, "m.pdf", 2, 2, "Chapter two describes the market roads and the river crossings in spring.")
other = P(2, "n.pdf", 4, 4, "The Varnek generator manual also lists the oil filter part number 77-A.")
check("cite-only-used", assistant.cited_passages([fact, filler],
                                                 "The Varnek generator needs oil grade 15W-40.") == [fact])
check("cite-both-when-both-used", assistant.cited_passages(
    [fact, other], "The Varnek generator needs oil grade 15W-40; its oil filter is part 77-A.") == [fact, other])
check("cite-nothing-when-not-used", assistant.cited_passages(
    [fact, filler], "My documents do not cover that. Paris is the capital of France.") == [])
check("cite-nothing-empty", assistant.cited_passages([fact], "") == [])

# ---- the PDF reader under its memory cap ----------------------------------------------------
big = os.path.join(WORK, "big.pdf")
with open(big, "wb") as f:
    f.write(pdf_bytes([("Long book page %d. " % i) + "river market valley " * 100 for i in range(300)]))
pages, total = library.extract_pages(big)
check("reader-works-under-cap", library.EXTRACT_MEMORY <= 1024 ** 3 and total == 300 and len(pages) == 300)

srv.shutdown()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
