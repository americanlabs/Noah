"""Noah's PDF library (2026-11-03): your own documents as reference for answers.

PDFs are imported from the device's inbox folder or a USB stick, copied into
the library, and their text is read locally, page by page, in a separate
process with memory and time limits (a damaged or hostile PDF can crash or
stall that process, never Noah). The text is cut into page-referenced pieces
(ingest.chunk_text, the first aid index's chunker) and indexed in one SQLite
file: full-text search (FTS5) for words, and, when an embedding model is
installed in ollama, a search vector per piece (retrieval.embed_texts). A
question searches only the documents turned on for the conversation, fuses
both rankings (retrieval.rrf) and returns the best pieces with their file
name and pages. This is retrieval (RAG): no model is trained or changed.

Documents can be grouped in collections and assigned to a model: a new
conversation starts with the documents assigned to the active model, and any
document can be turned on or off for one conversation. Nothing leaves the
device: the only network use is the local ollama (localhost) for vectors.

The text of a document is untrusted: it is only ever passed to the model as
quoted reference material (assistant.py frames and cleans it).

    open_default()          the device's library, or None (NOAH_LIBRARY=0)
    Library.import_pdf(path, progress)     -> Document, or LibraryError
    Library.search(texts, doc_ids, k)       -> [Passage]
    Library.delete_document(id), rebuild(progress), collections, assignments
    scan_sources(), mount_usb(), unmount_usb()
"""
import hashlib, json, os, re, select, shutil, sqlite3, subprocess, sys, threading, time
from dataclasses import dataclass

DEFAULT_DIR = "/home/aldo/noah-library"
MAX_FILE_BYTES = 200 * 1024 * 1024   # a larger PDF is refused ("too large")
MAX_PAGES = 1500                     # pages read from one PDF; the rest is left out
                                     # and the document is marked "partial"
MAX_PAGE_CHARS = 20000               # text kept from one page (a table dump can be huge)
MAX_CHUNKS = 6000                    # pieces from one document
MAX_DOCUMENTS = 300
MIN_PAGE_CHARS = 25                  # a page with less text has none (a scan)
MIN_CHUNK = 40                       # shorter pieces carry nothing to search for
EXTRACT_TIMEOUT = 300                # s, reading one PDF in the child process
EXTRACT_MEMORY = 1024 ** 3           # bytes of address space the child may use: a
                                     # 1,500 page PDF reads in about 250 MB, and the
                                     # Jetson had about 530 MB free under load
                                     # (review 2026-11-03; it was 2 GB)
EMBED_BATCH = 32                     # pieces per embedding call. Jetson, 300 pages:
                                     # 16 took 48.4 s, 32 took 36.5 s, 64 took 33.8 s,
                                     # same vectors and results (HIL test 2026-11-06).
                                     # 32 keeps cancel and progress near 1 s a step
VECTOR_CACHE_BYTES = 128 * 1024 ** 2   # search vectors kept in memory, least recently
                                       # used documents dropped first: about 40,000
                                       # pieces (30,000 measured 94 MB). Before the
                                       # review: no limit, on a Jetson that had about
                                       # 530 MB free under load
MIN_SIMILARITY = 0.55                # a vector match below this is not a match:
                                     # unrelated text still scores 0.3 to 0.5
MIN_SIMILARITY_TASK = 0.65           # the same with task prefixes (nomic), where every
                                     # score is higher: right pages 0.64 to 0.95,
                                     # unrelated questions up to 0.69 (manuals test,
                                     # tests/perf/rank_eval.py, 2026-11-09)
DISK_RESERVE = 300 * 1024 * 1024     # free space an import must leave
INDEX_BYTES_PER_PIECE = 6000         # measured 4,355 bytes a piece, plus the journal
USB_ROOT = "/run/noah-usb"           # read-only mounts of USB sticks (RAM)
USB_FS = ("vfat", "exfat", "ntfs", "ntfs3", "ext4", "ext3", "ext2", "hfsplus", "iso9660")
SCAN_DEPTH = 4
SCAN_LIMIT = 500
SCHEMA_VERSION = 1
EXTRACT_CMD = [sys.executable, os.path.abspath(__file__), "--extract"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY,
    sha256        TEXT NOT NULL UNIQUE,
    filename      TEXT NOT NULL,
    size          INTEGER NOT NULL,
    pages         INTEGER NOT NULL,
    indexed_pages INTEGER NOT NULL,
    text_pages    INTEGER NOT NULL,
    chunks        INTEGER NOT NULL,
    partial       INTEGER NOT NULL DEFAULT 0,
    embed_model   TEXT,
    added_at      REAL NOT NULL,
    embed_prefix  TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
    id        INTEGER PRIMARY KEY,
    doc_id    INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    seq       INTEGER NOT NULL,
    page_from INTEGER NOT NULL,
    page_to   INTEGER NOT NULL,
    text      TEXT NOT NULL,
    vec       BLOB
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TABLE IF NOT EXISTS collections (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_docs (
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    doc_id        INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    PRIMARY KEY (collection_id, doc_id)
);
CREATE TABLE IF NOT EXISTS assignments (
    kind   TEXT NOT NULL CHECK (kind IN ('doc', 'collection')),
    target INTEGER NOT NULL,
    model  TEXT NOT NULL,
    PRIMARY KEY (kind, target, model)
);
CREATE TABLE IF NOT EXISTS conversation_choice (
    conversation_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS conversation_docs (
    conversation_id TEXT NOT NULL REFERENCES conversation_choice(conversation_id) ON DELETE CASCADE,
    doc_id          INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    PRIMARY KEY (conversation_id, doc_id)
);
CREATE TABLE IF NOT EXISTS conversation_collections (
    conversation_id TEXT NOT NULL REFERENCES conversation_choice(conversation_id) ON DELETE CASCADE,
    collection_id   INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    PRIMARY KEY (conversation_id, collection_id)
);
"""
# conversation_collections (2026-11-03): a conversation can have whole
# collections on, so a document added to the collection later is on for it
# too. An older file gets the table added (CREATE IF NOT EXISTS), and an older
# Noah simply does not read it.
# documents.embed_prefix (2026-11-09): the task prefix the pieces were embedded
# with ("search_document: " for nomic), NULL for documents indexed before. An
# older file gets the column added; its documents keep being searched the way
# they were indexed until a rebuild.


def _task_prefixes(model):
    """(query prefix, document prefix) the embedding model was trained with.
    nomic-embed-text ranks much better with them (manuals test, 2026-11-09:
    the right page first for 35 of 42 questions instead of 33, alone)."""
    if "nomic-embed" in (model or "").lower():
        return "search_query: ", "search_document: "
    return "", ""


class LibraryError(Exception):
    """An import or library operation failed. reason is one of:
    damaged, encrypted, too-large, no-text, duplicate, timeout, full, disk,
    not-pdf, missing, error."""

    def __init__(self, reason, detail=""):
        super().__init__("%s: %s" % (reason, detail) if detail else reason)
        self.reason, self.detail = reason, detail


@dataclass
class Document:
    id: int
    filename: str
    size: int
    pages: int
    indexed_pages: int
    text_pages: int
    chunks: int
    partial: bool
    embed_model: str
    added_at: float
    collections: tuple = ()
    models: tuple = ()


@dataclass
class Collection:
    id: int
    name: str
    doc_ids: tuple = ()
    models: tuple = ()


@dataclass
class Passage:
    doc_id: int
    filename: str
    page_from: int
    page_to: int
    text: str

    @property
    def pages(self):
        return str(self.page_from) if self.page_from == self.page_to else \
            "%d-%d" % (self.page_from, self.page_to)


@dataclass
class Found:
    path: str
    size: int
    where: str                       # "Inbox", "USB NAME", or the folder


# ---- reading a PDF, in a child process ---------------------------------------
def _extract_child(path, max_pages):
    """Runs in the child: one JSON line per page, then a summary line. Any
    failure is reported as a reason, never as a traceback the parent reads."""
    _limits()                                        # memory and CPU caps, first thing
    out = sys.stdout

    def say(obj):
        out.write(json.dumps(obj) + "\n")
        out.flush()

    try:
        from pypdf import PdfReader
        try:
            reader = PdfReader(path, strict=False)
        except Exception as e:
            say({"error": "damaged", "detail": type(e).__name__})
            return
        if reader.is_encrypted:
            try:                                     # an owner password only (printing
                ok = reader.decrypt("")              # or copying locked) opens with an
            except Exception:                        # empty user password
                ok = 0
            if not ok:
                say({"error": "encrypted"})
                return
        try:
            total = len(reader.pages)
        except Exception as e:
            say({"error": "damaged", "detail": type(e).__name__})
            return
        for i in range(min(total, max_pages)):
            try:
                text = reader.pages[i].extract_text() or ""
            except Exception:                        # one bad page: no text, go on
                text = ""
            say({"page": i + 1, "total": total, "text": text[:MAX_PAGE_CHARS]})
        say({"done": True, "total": total})
    except MemoryError:
        say({"error": "too-large", "detail": "memory"})
    except Exception as e:
        say({"error": "damaged", "detail": type(e).__name__})


def _limits():                                       # in the child, before reading
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (EXTRACT_MEMORY, EXTRACT_MEMORY))
        resource.setrlimit(resource.RLIMIT_CPU, (EXTRACT_TIMEOUT, EXTRACT_TIMEOUT + 5))
    except Exception:
        pass


def extract_pages(path, progress=None, max_pages=None):
    """[(page number, text)] for the first max_pages pages, and the total
    page count. Raises LibraryError (damaged, encrypted, too-large, timeout).
    The PDF is read by a child process with memory and CPU limits."""
    max_pages = max_pages or MAX_PAGES
    proc = subprocess.Popen(EXTRACT_CMD + [path, str(max_pages)], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    pages, total, deadline, buf = [], 0, time.monotonic() + EXTRACT_TIMEOUT, b""
    result = None
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise LibraryError("timeout")
            ready, _, _ = select.select([proc.stdout], [], [], min(left, 1.0))
            if not ready:
                continue
            data = os.read(proc.stdout.fileno(), 65536)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if "error" in obj:
                    raise LibraryError(obj["error"], obj.get("detail", ""))
                if "page" in obj:
                    pages.append((int(obj["page"]), str(obj.get("text") or "")))
                    total = int(obj.get("total") or total)
                    if progress:
                        progress("read", obj["page"], min(total, max_pages))
                elif obj.get("done"):
                    result, total = True, int(obj.get("total") or total)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    if result is None:                                # the child died: memory limit,
        raise LibraryError("too-large" if proc.returncode and proc.returncode < 0   # a crash
                           else "damaged", "reader stopped (%s)" % proc.returncode)
    return pages, total


def chunk_pages(pages):
    """Page-referenced pieces: [(page_from, page_to, text)]. Each page is cut
    with the first aid index's chunker; very short pages join the next one
    so a heading page is not lost."""
    from ingest import chunk_text
    out, carry, carry_from = [], "", None
    for num, text in pages:
        text = _clean_text(text)
        if not text:
            continue
        if carry:
            text = carry + "\n" + text
        start = carry_from if carry else num
        carry, carry_from = "", None
        if len(text) <= MIN_CHUNK * 3:                # a short page: keep it for the next
            carry, carry_from = text, start
            continue
        for piece in chunk_text(text, min_len=MIN_CHUNK):
            out.append((start, num, piece))
            start = num
    if carry and len(carry) > MIN_CHUNK:
        out.append((carry_from, pages[-1][0] if pages else carry_from, carry))
    return out[:MAX_CHUNKS]


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏  ﻿]")


def _clean_text(text):
    text = _CTRL.sub(" ", text or "")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


# ---- finding PDFs: the inbox and USB sticks ----------------------------------
def _run(cmd, timeout=20):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _lsblk():
    r = _run(["lsblk", "-J", "-b", "-o", "NAME,PATH,FSTYPE,MOUNTPOINT,RM,TRAN,HOTPLUG,LABEL"])
    return json.loads(r.stdout or "{}")


def usb_partitions():
    """Removable partitions with a filesystem Noah can read:
    [(device path, label, mountpoint or None)]."""
    try:
        tree = _lsblk()
    except Exception as e:
        print("[library] lsblk failed: %s" % type(e).__name__)
        return []
    out = []

    def walk(dev, removable):
        removable = removable or bool(dev.get("rm")) or bool(dev.get("hotplug")) \
            or dev.get("tran") == "usb"
        if removable and dev.get("fstype") in USB_FS:
            out.append((dev.get("path") or "/dev/" + dev.get("name", ""),
                        dev.get("label") or dev.get("name", "USB"), dev.get("mountpoint")))
        for child in dev.get("children") or []:
            walk(child, removable)

    for dev in tree.get("blockdevices", []):
        walk(dev, False)
    return out


def mount_usb():
    """Mount every removable partition that is not mounted yet, read-only
    and without running anything from it, under USB_ROOT. Returns
    [(mountpoint, label, mounted_by_noah)] for every readable stick."""
    points = []
    for path, label, mountpoint in usb_partitions():
        if mountpoint:
            points.append((mountpoint, label, False))
            continue
        target = os.path.join(USB_ROOT, re.sub(r"[^\w.-]", "_", os.path.basename(path)))
        try:
            os.makedirs(target, mode=0o700, exist_ok=True)
            r = _run(["mount", "-o", "ro,nosuid,nodev,noexec", path, target])
            if r.returncode == 0:
                points.append((target, label, True))
            else:
                print("[library] could not mount %s: %s" % (path, (r.stderr or "").strip()[:120]))
                os.rmdir(target)
        except Exception as e:
            print("[library] could not mount %s: %s" % (path, type(e).__name__))
    return points


def unmount_usb(points):
    """Unmount what mount_usb mounted (sticks that were already mounted stay)."""
    for target, _label, ours in points:
        if not ours:
            continue
        try:
            _run(["umount", target])
            os.rmdir(target)
        except Exception as e:
            print("[library] could not unmount %s: %s" % (target, type(e).__name__))


def scan_sources(folders):
    """PDFs in [(folder, where)], a few levels deep, hidden folders and
    links skipped. [Found], by name."""
    found, seen = [], set()
    for folder, where in folders:
        if not os.path.isdir(folder):
            continue
        base = folder.rstrip(os.sep).count(os.sep)
        for root, dirs, files in os.walk(folder, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            if root.count(os.sep) - base >= SCAN_DEPTH:
                dirs[:] = []
            for name in sorted(files):
                if name.startswith(".") or not name.lower().endswith(".pdf"):
                    continue
                path = os.path.join(root, name)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if not os.path.isfile(path) or os.path.islink(path) or path in seen:
                    continue
                seen.add(path)
                found.append(Found(path, st.st_size, where))
                if len(found) >= SCAN_LIMIT:
                    return sorted(found, key=lambda f: os.path.basename(f.path).lower())
    return sorted(found, key=lambda f: os.path.basename(f.path).lower())


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---- the library itself ---------------------------------------------------------
class Library:
    """The library folder: library.db (the index), files/ (the imported PDFs,
    owner only), inbox/ (drop PDFs here to import them). Thread safe."""

    def __init__(self, folder):
        self.folder = folder
        self.files = os.path.join(folder, "files")
        self.inbox = os.path.join(folder, "inbox")
        self.path = os.path.join(folder, "library.db")
        self._lock = threading.RLock()
        from collections import OrderedDict
        self._vectors = OrderedDict()         # doc_id -> (embed_model, ids, matrix, prefix),
                                              # rows normalised, least recently used first
        self._db = None
        old = os.umask(0o077)
        try:
            for d in (folder, self.files, self.inbox):
                os.makedirs(d, mode=0o700, exist_ok=True)
        finally:
            os.umask(old)
        self._open()

    # ---- the file -----------------------------------------------------------------
    def _connect(self):
        old = os.umask(0o077)
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False,
                                 isolation_level=None)
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("PRAGMA secure_delete = ON")      # a deleted document is overwritten
            ok = db.execute("PRAGMA quick_check").fetchone()[0]
            if ok != "ok":
                raise sqlite3.DatabaseError("database disk image is malformed: %s" % ok)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise LibraryError("error", "library file is from a newer version")
            db.executescript(_SCHEMA)
            if "embed_prefix" not in [r[1] for r in db.execute("PRAGMA table_info(documents)")]:
                db.execute("ALTER TABLE documents ADD COLUMN embed_prefix TEXT")
            db.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        except BaseException:
            if db is not None:
                db.close()
            raise
        finally:
            os.umask(old)
        return db

    def _open(self):
        try:
            self._db = self._connect()
        except sqlite3.DatabaseError as e:
            print("[library] index unusable (%s), rebuilding it from the files" % e)
            self._set_aside()
            self._db = self._connect()
            self.rebuild()

    def _set_aside(self):
        n = 1
        while os.path.exists("%s.corrupt-%d" % (self.path, n)):
            n += 1
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.replace(self.path + suffix, "%s.corrupt-%d%s" % (self.path, n, suffix))

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _run(self, fn, write=False):
        with self._lock:
            if self._db is None:
                raise LibraryError("error", "library is closed")
            if not write:
                return fn(self._db)
            self._db.execute("BEGIN IMMEDIATE")
            try:
                out = fn(self._db)
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    try:
                        self._db.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            return out

    # ---- reading ----------------------------------------------------------------------
    def documents(self):
        def read(db):
            colls, assigned = {}, {}
            for doc_id, name in db.execute("SELECT cd.doc_id, c.name FROM collection_docs cd "
                                           "JOIN collections c ON c.id = cd.collection_id ORDER BY c.name"):
                colls.setdefault(doc_id, []).append(name)
            for target, model in db.execute("SELECT target, model FROM assignments "
                                            "WHERE kind = 'doc' ORDER BY model"):
                assigned.setdefault(target, []).append(model)
            return [Document(r[0], r[1], r[2], r[3], r[4], r[5], r[6], bool(r[7]), r[8] or "", r[9],
                             tuple(colls.get(r[0], ())), tuple(assigned.get(r[0], ())))
                    for r in db.execute("SELECT id, filename, size, pages, indexed_pages, text_pages, "
                                        "chunks, partial, embed_model, added_at FROM documents "
                                        "ORDER BY filename COLLATE NOCASE, id")]
        return self._run(read)

    def document(self, doc_id):
        return next((d for d in self.documents() if d.id == doc_id), None)

    def collections(self):
        def read(db):
            out = []
            for cid, name in db.execute("SELECT id, name FROM collections ORDER BY name COLLATE NOCASE"):
                docs = tuple(r[0] for r in db.execute(
                    "SELECT doc_id FROM collection_docs WHERE collection_id = ? ORDER BY doc_id", (cid,)))
                models = tuple(r[0] for r in db.execute(
                    "SELECT model FROM assignments WHERE kind = 'collection' AND target = ? "
                    "ORDER BY model", (cid,)))
                out.append(Collection(cid, name, docs, models))
            return out
        return self._run(read)

    def default_doc_ids(self, model):
        """The documents assigned to `model` directly."""
        if not model:
            return set()
        return self._run(lambda db: {r[0] for r in db.execute(
            "SELECT a.target FROM assignments a JOIN documents d ON d.id = a.target "
            "WHERE a.kind = 'doc' AND a.model = ?", (model,))})

    def default_collections(self, model):
        """The collections assigned to `model`: its default knowledge."""
        if not model:
            return set()
        return self._run(lambda db: {r[0] for r in db.execute(
            "SELECT a.target FROM assignments a JOIN collections c ON c.id = a.target "
            "WHERE a.kind = 'collection' AND a.model = ?", (model,))})

    def docs_in(self, collection_ids):
        """The documents in these collections (a document in two of them is
        one document: collections only point at it)."""
        ids = sorted(set(collection_ids or ()))
        if not ids:
            return set()
        return self._run(lambda db: {r[0] for r in db.execute(
            "SELECT DISTINCT doc_id FROM collection_docs WHERE collection_id IN (%s)"
            % ",".join("?" * len(ids)), ids)})

    def default_docs(self, model):
        """The documents a new conversation with `model` starts with: those
        assigned to it, directly or through a collection."""
        if not model:
            return set()

        def read(db):
            ids = {r[0] for r in db.execute(
                "SELECT target FROM assignments WHERE kind = 'doc' AND model = ?", (model,))}
            ids |= {r[0] for r in db.execute(
                "SELECT cd.doc_id FROM assignments a JOIN collection_docs cd "
                "ON a.kind = 'collection' AND cd.collection_id = a.target WHERE a.model = ?", (model,))}
            have = {r[0] for r in db.execute("SELECT id FROM documents")}
            return ids & have
        return self._run(read)

    def conversation_choice(self, conversation_id):
        """(documents, collections) chosen for a saved conversation, or None
        when it never had a choice of its own (it then uses the defaults)."""
        if not conversation_id:
            return None

        def read(db):
            if db.execute("SELECT 1 FROM conversation_choice WHERE conversation_id = ?",
                          (conversation_id,)).fetchone() is None:
                return None
            docs = {r[0] for r in db.execute("SELECT doc_id FROM conversation_docs "
                                             "WHERE conversation_id = ?", (conversation_id,))}
            colls = {r[0] for r in db.execute("SELECT collection_id FROM conversation_collections "
                                              "WHERE conversation_id = ?", (conversation_id,))}
            return docs, colls
        return self._run(read)

    def set_conversation_choice(self, conversation_id, doc_ids, collection_ids):
        """Keep a conversation's documents and collections (gone ones left out)."""
        def write(db):
            db.execute("DELETE FROM conversation_choice WHERE conversation_id = ?", (conversation_id,))
            db.execute("INSERT INTO conversation_choice VALUES (?)", (conversation_id,))
            have = {r[0] for r in db.execute("SELECT id FROM documents")}
            colls = {r[0] for r in db.execute("SELECT id FROM collections")}
            db.executemany("INSERT INTO conversation_docs VALUES (?, ?)",
                           [(conversation_id, d) for d in sorted(set(doc_ids) & have)])
            db.executemany("INSERT INTO conversation_collections VALUES (?, ?)",
                           [(conversation_id, c) for c in sorted(set(collection_ids) & colls)])
        self._run(write, write=True)

    def conversation_docs(self, conversation_id):
        """The documents chosen one by one for a saved conversation, or None
        when it never had a choice of its own (it then uses the defaults)."""
        if not conversation_id:
            return None

        def read(db):
            if db.execute("SELECT 1 FROM conversation_choice WHERE conversation_id = ?",
                          (conversation_id,)).fetchone() is None:
                return None
            return {r[0] for r in db.execute("SELECT doc_id FROM conversation_docs "
                                             "WHERE conversation_id = ?", (conversation_id,))}
        return self._run(read)

    # ---- choices --------------------------------------------------------------------
    def set_conversation_docs(self, conversation_id, doc_ids):
        """Only these documents, no collections (the older, documents-only choice)."""
        self.set_conversation_choice(conversation_id, doc_ids, ())

    def forget_conversations(self, keep_ids):
        """Drop the choices of conversations that are no longer in History."""
        keep = set(keep_ids)

        def write(db):
            gone = [r[0] for r in db.execute("SELECT conversation_id FROM conversation_choice")
                    if r[0] not in keep]
            db.executemany("DELETE FROM conversation_choice WHERE conversation_id = ?",
                           [(g,) for g in gone])
            return len(gone)
        return self._run(write, write=True)

    def set_assigned(self, kind, target, model, on):
        def write(db):
            if on:
                db.execute("INSERT OR IGNORE INTO assignments VALUES (?, ?, ?)", (kind, target, model))
            else:
                db.execute("DELETE FROM assignments WHERE kind = ? AND target = ? AND model = ?",
                           (kind, target, model))
        self._run(write, write=True)

    def toggle_collection_member(self, doc_id, name):
        """Put the document in the collection `name` (made if new), or take it
        out when it is already in. Returns True when it is in afterwards."""
        name = re.sub(r"\s+", " ", _CTRL.sub(" ", name or "")).strip()[:60]
        if not name:
            raise ValueError("a collection needs a name")

        def write(db):
            row = db.execute("SELECT id FROM collections WHERE name = ?", (name,)).fetchone()
            if row is None:
                cid = db.execute("INSERT INTO collections (name, created_at) VALUES (?, ?)",
                                 (name, time.time())).lastrowid
            else:
                cid = row[0]
            if db.execute("SELECT 1 FROM collection_docs WHERE collection_id = ? AND doc_id = ?",
                          (cid, doc_id)).fetchone():
                db.execute("DELETE FROM collection_docs WHERE collection_id = ? AND doc_id = ?",
                           (cid, doc_id))
                if db.execute("SELECT 1 FROM collection_docs WHERE collection_id = ?",
                              (cid,)).fetchone() is None:
                    db.execute("DELETE FROM assignments WHERE kind = 'collection' AND target = ?", (cid,))
                    db.execute("DELETE FROM collections WHERE id = ?", (cid,))
                return False
            db.execute("INSERT INTO collection_docs VALUES (?, ?)", (cid, doc_id))
            return True
        return self._run(write, write=True)

    def delete_collection(self, cid):
        """The collection goes; its documents stay."""
        def write(db):
            db.execute("DELETE FROM assignments WHERE kind = 'collection' AND target = ?", (cid,))
            return db.execute("DELETE FROM collections WHERE id = ?", (cid,)).rowcount == 1
        return self._run(write, write=True)

    # ---- importing ------------------------------------------------------------------
    def import_pdf(self, path, progress=None, embed_model=None, _sha=None, _filename=None,
                   _added_at=None):
        """Copy the PDF in, read it, cut it, index it. Returns the Document.
        Raises LibraryError. progress(stage, done, total) is called with
        stage "read" (pages) and "index" (pieces)."""
        filename = _filename or os.path.basename(path)
        try:
            st = os.stat(path)
        except OSError as e:
            raise LibraryError("missing", type(e).__name__)
        if not filename.lower().endswith(".pdf"):
            raise LibraryError("not-pdf")
        if st.st_size > MAX_FILE_BYTES:
            raise LibraryError("too-large", "%d bytes" % st.st_size)
        try:
            with open(path, "rb") as f:
                if b"%PDF" not in f.read(1024):
                    raise LibraryError("damaged", "not a PDF file")
        except OSError as e:
            raise LibraryError("missing", type(e).__name__)
        sha = _sha or _sha256(path)
        if _sha is None:
            if self._run(lambda db: db.execute("SELECT 1 FROM documents WHERE sha256 = ?",
                                               (sha,)).fetchone()):
                raise LibraryError("duplicate")
            if self._run(lambda db: db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]) \
                    >= MAX_DOCUMENTS:
                raise LibraryError("full")
            if shutil.disk_usage(self.folder).free < st.st_size * 2 + DISK_RESERVE:
                raise LibraryError("disk")
        pages, total = extract_pages(path, progress)
        text_pages = sum(1 for _, t in pages if len(_clean_text(t)) >= MIN_PAGE_CHARS)
        if not text_pages:
            raise LibraryError("no-text")
        pieces = chunk_pages(pages)
        if not pieces:
            raise LibraryError("no-text")
        # The index, not the PDF, is the big part: about 4.4 KB a piece (its
        # vector, its text and the word index), some 7 times a text PDF's size.
        # The check before reading only knew the file's size (review 2026-11-03).
        need = len(pieces) * INDEX_BYTES_PER_PIECE + (0 if _sha else st.st_size) + DISK_RESERVE
        if shutil.disk_usage(self.folder).free < need:
            raise LibraryError("disk", "%.0f MB needed" % (need / 1e6))
        if embed_model is None:
            import models
            try:
                embed_model = models.embedding_model()
            except models.ModelError:
                embed_model = None
        prefix = _task_prefixes(embed_model)[1]
        vectors = self._embed_all([prefix + p[2] for p in pieces], embed_model, progress)
        if vectors is None:
            embed_model = prefix = None                  # keyword search only, until a rebuild
        stored = os.path.join(self.files, sha + ".pdf")
        tmp, meta = stored + ".tmp", os.path.join(self.files, sha + ".json")
        partial = total > len(pages) or len(pieces) >= MAX_CHUNKS
        if _sha is None:
            try:
                shutil.copyfile(path, tmp)
                with open(tmp, "rb") as f:
                    os.fsync(f.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, stored)
                with open(meta, "w", encoding="utf-8") as f:
                    json.dump({"filename": filename, "added_at": time.time()}, f)
            except OSError as e:                 # a full disk, or the stick pulled: nothing
                self._remove(tmp, stored, meta)  # half copied stays behind (found in the
                raise LibraryError("disk" if getattr(e, "errno", 0) == 28 else "missing",   # review)
                                   type(e).__name__)

        def write(db):
            cur = db.execute(
                "INSERT INTO documents (sha256, filename, size, pages, indexed_pages, text_pages, "
                "chunks, partial, embed_model, added_at, embed_prefix) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sha, filename, st.st_size, total, len(pages), text_pages, len(pieces),
                 int(partial), embed_model, _added_at or time.time(), prefix))
            doc_id = cur.lastrowid
            db.executemany("INSERT INTO chunks (doc_id, seq, page_from, page_to, text, vec) "
                           "VALUES (?, ?, ?, ?, ?, ?)",
                           [(doc_id, i, a, b, t, vectors[i] if vectors else None)
                            for i, (a, b, t) in enumerate(pieces)])
            return doc_id
        try:
            doc_id = self._run(write, write=True)
        except (sqlite3.IntegrityError, sqlite3.OperationalError) as e:
            if _sha is None:                     # the index did not take it: its copy goes
                self._remove(stored, meta)       # too (it stayed behind before the review)
            if isinstance(e, sqlite3.IntegrityError):
                raise LibraryError("duplicate")
            raise LibraryError("disk", str(e)[:120])
        return self.document(doc_id)

    @staticmethod
    def _remove(*paths):
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass

    def _embed_all(self, texts, model, progress=None):
        """Vectors for every piece, or None when there is no embedding model
        or it fails (the document is then found by its words only)."""
        if not model:
            return None
        import retrieval
        out = []
        try:
            for i in range(0, len(texts), EMBED_BATCH):
                batch = retrieval.embed_texts(texts[i:i + EMBED_BATCH], model, (10, 300))
                out.extend(_pack(v) for v in batch)  # packed at once: 3 KB a piece, where
                if progress:                         # Python lists took about 25 KB
                    progress("index", min(i + EMBED_BATCH, len(texts)), len(texts))
        except Exception as e:
            print("[library] no search vectors (%s), keyword search only" % type(e).__name__)
            return None
        return out if len(out) == len(texts) else None

    def delete_document(self, doc_id):
        """The document, its pieces, its vectors, its file and every choice
        that names it. False when it did not exist."""
        def write(db):
            row = db.execute("SELECT sha256 FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            db.execute("DELETE FROM assignments WHERE kind = 'doc' AND target = ?", (doc_id,))
            db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            return row[0]
        sha = self._run(write, write=True)
        self._vectors.pop(doc_id, None)
        if sha is None:
            return False
        for ext in (".pdf", ".json"):
            try:
                os.remove(os.path.join(self.files, sha + ext))
            except OSError:
                pass
        self._checkpoint()
        return True

    def _checkpoint(self):
        try:                                     # deleted text out of the journal too
            self._run(lambda db: db.execute("PRAGMA wal_checkpoint(TRUNCATE)"))
        except Exception:
            pass

    def rebuild(self, progress=None):
        """Read every stored PDF again and index it with the current
        embedding model (after a new search model, or a damaged index).
        Collections, assignments and conversation choices are kept for the
        documents that come back. Returns (rebuilt, [(filename, reason)])."""
        with self._lock:
            keep = self._run(lambda db: {r[0]: (r[1], r[2]) for r in db.execute(
                "SELECT sha256, id, filename FROM documents")})
            saved = self._run(lambda db: dict(
                colls=list(db.execute("SELECT c.name, d.sha256 FROM collection_docs cd JOIN "
                                      "collections c ON c.id = cd.collection_id JOIN documents d "
                                      "ON d.id = cd.doc_id")),
                assigns=list(db.execute("SELECT a.model, d.sha256 FROM assignments a JOIN documents d "
                                        "ON a.kind = 'doc' AND d.id = a.target")),
                convs=list(db.execute("SELECT cd.conversation_id, d.sha256 FROM conversation_docs cd "
                                      "JOIN documents d ON d.id = cd.doc_id"))))
            files = sorted(f[:-4] for f in os.listdir(self.files) if f.endswith(".pdf"))
            try:
                import models
                model = models.embedding_model()
            except Exception:
                model = None
            done, failed = 0, []
            for n, sha in enumerate(files):
                meta = {}
                try:
                    with open(os.path.join(self.files, sha + ".json"), encoding="utf-8") as f:
                        meta = json.load(f)
                except (OSError, ValueError):
                    pass
                name = keep.get(sha, (None, meta.get("filename") or sha[:12] + ".pdf"))[1]
                if progress:
                    progress("rebuild", n + 1, len(files))
                old = keep.get(sha, (None,))[0]
                try:
                    self._run(lambda db: (db.execute("DELETE FROM chunks WHERE doc_id = ?", (old,)),
                                          db.execute("DELETE FROM documents WHERE id = ?", (old,))),
                              write=True) if old else None
                    self._vectors.pop(old, None)
                    self.import_pdf(os.path.join(self.files, sha + ".pdf"), embed_model=model or "",
                                    _sha=sha, _filename=name, _added_at=meta.get("added_at"))
                    done += 1
                except LibraryError as e:
                    failed.append((name, e.reason))
            ids = self._run(lambda db: {r[0]: r[1] for r in db.execute("SELECT sha256, id FROM documents")})

            def restore(db):
                for cname, sha in saved["colls"]:
                    if sha in ids:
                        db.execute("INSERT OR IGNORE INTO collections (name, created_at) VALUES (?, ?)",
                                   (cname, time.time()))
                        cid = db.execute("SELECT id FROM collections WHERE name = ?", (cname,)).fetchone()[0]
                        db.execute("INSERT OR IGNORE INTO collection_docs VALUES (?, ?)", (cid, ids[sha]))
                for model_, sha in saved["assigns"]:
                    if sha in ids:
                        db.execute("INSERT OR IGNORE INTO assignments VALUES ('doc', ?, ?)", (ids[sha], model_))
                for conv, sha in saved["convs"]:
                    if sha in ids:
                        db.execute("INSERT OR IGNORE INTO conversation_choice VALUES (?)", (conv,))
                        db.execute("INSERT OR IGNORE INTO conversation_docs VALUES (?, ?)", (conv, ids[sha]))
            self._run(restore, write=True)
            self._vectors.clear()
            self._checkpoint()
            return done, failed

    # ---- searching --------------------------------------------------------------------
    def search(self, texts, doc_ids, k=4, pool=12):
        """The best k pieces for the question (texts: the question as typed
        and in English) among doc_ids. Pieces close in meaning (cosine, where
        the documents have vectors) come first, then pieces that only match
        words (FTS5), which carry codes like "FW-O4" and documents without
        vectors. A piece must match a word or be close in meaning, so an
        unrelated question gets nothing. Until 2026-11-09 the two were fused
        by rank, and a page repeating the question's words beat the page that
        answered it (manuals test: right page first 30 of 42, now 36)."""
        ids = sorted(set(doc_ids or ()))
        if not ids:
            return []
        words = _query_words(texts)
        marks = ",".join("?" * len(ids))
        kw = []
        if words:
            match = " OR ".join('"%s"' % w for w in words)
            try:
                kw = [r[0] for r in self._run(lambda db: db.execute(
                    "SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                    "WHERE chunks_fts MATCH ? AND c.doc_id IN (%s) "
                    "ORDER BY bm25(chunks_fts) LIMIT ?" % marks, [match] + ids + [pool]))]
            except sqlite3.Error as e:
                print("[library] word search failed: %s" % e)
        vec = self._vector_ranking([t for t in texts if t][:1], ids, pool)
        ranked = (vec + [c for c in kw if c not in vec])[:k]
        if not ranked:
            return []
        rows = self._run(lambda db: {r[0]: r for r in db.execute(
            "SELECT c.id, c.doc_id, d.filename, c.page_from, c.page_to, c.text FROM chunks c "
            "JOIN documents d ON d.id = c.doc_id WHERE c.id IN (%s)" % ",".join("?" * len(ranked)),
            ranked)})
        return [Passage(rows[c][1], rows[c][2], rows[c][3], rows[c][4], rows[c][5])
                for c in ranked if c in rows]

    def _vector_ranking(self, texts, ids, pool):
        if not texts:
            return []
        try:
            import numpy as np
        except ImportError:
            return []
        by_model = {}
        for d in ids:
            entry = self._vectors.get(d)
            if entry is None:
                entry = self._load_vectors(d)
            else:
                self._vectors.move_to_end(d)         # recently used: kept longest
            if entry and entry[0]:
                by_model.setdefault((entry[0], entry[3]), []).append(entry)
        if not by_model:
            return []
        import retrieval
        scored = []
        for (model, prefix), entries in by_model.items():
            ask = _task_prefixes(model)[0] if prefix else ""     # as the pieces were embedded
            floor = MIN_SIMILARITY_TASK if prefix else MIN_SIMILARITY
            try:
                q = np.asarray(retrieval.embed_texts([ask + t for t in texts], model, (10, 60))[0],
                               dtype=np.float32)
            except Exception as e:
                print("[library] vector search skipped (%s)" % type(e).__name__)
                continue
            q /= (np.linalg.norm(q) or 1.0)
            for _model, cids, mat, _prefix in entries:
                sims = mat @ q                       # rows are normalised when loaded
                for i in np.argpartition(-sims, min(pool, len(sims) - 1))[:pool]:
                    if sims[i] >= floor:
                        scored.append((float(sims[i]), cids[i]))
        return [c for _, c in sorted(scored, reverse=True)[:pool]]

    def _load_vectors(self, doc_id):
        import numpy as np
        rows = self._run(lambda db: list(db.execute(
            "SELECT c.id, c.vec, d.embed_model, d.embed_prefix FROM chunks c JOIN documents d "
            "ON d.id = c.doc_id WHERE c.doc_id = ? AND c.vec IS NOT NULL ORDER BY c.seq", (doc_id,))))
        if not rows or not rows[0][2]:
            entry = (None, [], None, "")
        else:
            mat = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
            mat /= (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
            entry = (rows[0][2], [r[0] for r in rows], mat, rows[0][3] or "")
        size = entry[2].nbytes if entry[2] is not None else 0
        if size > VECTOR_CACHE_BYTES:                # larger than the whole budget: used
            return entry                             # for this search, not kept
        while self._vectors and self._cached_bytes() + size > VECTOR_CACHE_BYTES:
            self._vectors.popitem(last=False)        # the least recently used goes
        self._vectors[doc_id] = entry
        return entry

    def _cached_bytes(self):
        return sum(e[2].nbytes for e in self._vectors.values() if e[2] is not None)


def _pack(vec):
    import numpy as np
    return np.asarray(vec, dtype=np.float32).tobytes()


_STOP = set("""a an the and or but if of to in on at by for with from into onto about as is are was
were be been being am do does did done have has had having it its this that these those there here
what which who whom whose when where why how i you he she we they me him her us them my your his
our their not no yes can could would should will shall may might must just also very really please
tell show give explain say said does doesn some any all each more most such than then so too only
dhe ose por nese nëse se që qe të te në ne me mbi për per nga si ku kur pse cili cila cilat cilët
është eshte jam je jemi jeni janë jane kam ka kemi keni kanë kane një nje kjo ky këto keto ato ai
ajo""".split())


_CODE = re.compile(r"[^\W_]+(?:[-./][^\W_]+)+|[^\W_]*\d[^\W_]*")


def _query_words(texts):
    """The words to look for: codes with a digit first ("FW-O4" becomes the
    phrase "fw o4", "E3", "12V": their parts are too short to be words, so
    they were not searched for before 2026-11-09), then words of three
    letters or more, common words left out. At most 24, letters and digits
    only (no search syntax from the question)."""
    out = []
    for t in texts:
        for code in _CODE.findall((t or "").lower()):
            if re.search(r"\d", code):
                phrase = " ".join(p for p in re.split(r"[-./]", code) if p)
                if phrase and phrase not in out:
                    out.append(phrase)
        for w in re.findall(r"[^\W_]{3,}", (t or "").lower()):
            if w not in _STOP and w not in out:
                out.append(w)
    return out[:24]


def open_default():
    """The device's library, or None when it is switched off (NOAH_LIBRARY=0)
    or cannot be opened. Never raises: Noah answers without it."""
    if os.environ.get("NOAH_LIBRARY") == "0":
        return None
    try:
        return Library(os.environ.get("NOAH_LIBRARY_DIR") or DEFAULT_DIR)
    except Exception as e:
        print("[library] off, could not open the library: %s" % e)
        return None


if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == "--extract":
    _extract_child(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else MAX_PAGES)
