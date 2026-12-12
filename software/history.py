#!/usr/bin/env python3
"""Noah conversation history: a small SQLite file on the device.

Everything stays local: one file, owner-only permissions, no network, no new
package (sqlite3 ships with Python; the first aid index already uses SQLite).

    store = history.open_default()           # None when history is switched off
    cid = store.add_exchange(None, "hi", "Hello, I'm Noah.")   # new conversation
    store.add_exchange(cid, "and you?", "...")                 # same conversation
    store.list_recent()                       # newest first
    store.messages(cid)                       # in order
    store.exchange(cid, 0)                    # one exchange: (message, reply)
    store.rename(cid, "Greetings"); store.delete(cid)

Design notes
- IDs are random 128-bit hex strings, unique across rebuilds of the file.
- Order never depends on the clock: the device has no reliable time while
  offline (no RTC battery, no network), so "recent" uses an activity counter
  and messages a per-conversation sequence. Timestamps are stored for display.
- One exchange (the user's message and Noah's reply) is one transaction: it is
  saved whole or not at all. WAL journal with synchronous=FULL, so a power cut
  never leaves a half-written file and a finished answer survives it.
- A damaged file is moved aside (history.db.corrupt-N, the 3 newest kept) and
  a fresh one is started, so Noah never stops answering because of it.
- Only the newest MAX_CONVERSATIONS conversations are kept.
"""
import os, re, sqlite3, threading, time, uuid
import unicodedata
from dataclasses import dataclass

DEFAULT_PATH = "/home/aldo/noah-history/history.db"
MAX_CONVERSATIONS = 50          # the user's choice (2026-11-02): keep the last 50
TITLE_CHARS = 60
MAX_TITLE_CHARS = 80            # a renamed title
KEEP_CORRUPT = 3                # damaged files kept aside for inspection
SCHEMA_VERSION = 2              # 2 (2026-11-03): which model answered, per message
                                # and the latest per conversation (added to a
                                # version 1 file in place, nothing is lost)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    title_custom  INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    activity      INTEGER NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0,
    model         TEXT,
    model_family  TEXT,
    model_params  TEXT
);
CREATE INDEX IF NOT EXISTS conversations_activity ON conversations(activity);
CREATE TABLE IF NOT EXISTS messages (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    created_at      REAL NOT NULL,
    text            TEXT NOT NULL,
    text_en         TEXT,
    question        TEXT,
    question_en     TEXT,
    medical         INTEGER NOT NULL DEFAULT 0,
    is_sq           INTEGER NOT NULL DEFAULT 0,
    failed          INTEGER NOT NULL DEFAULT 0,
    sources         TEXT,
    model           TEXT,
    UNIQUE (conversation_id, seq)
);
"""


class HistoryError(Exception):
    """A history operation could not be completed (disk full, file unusable)."""


@dataclass
class ConversationInfo:
    id: str
    title: str
    title_custom: bool
    created_at: float
    updated_at: float
    message_count: int
    model: str = ""                 # the model of its latest answer ("" before v2)
    model_family: str = ""          # that model's family and size, to find a close
    model_params: str = ""          # one if it is removed (2026-11-03, "" before)


@dataclass
class Message:
    id: str
    conversation_id: str
    seq: int
    role: str
    created_at: float
    text: str
    text_en: str
    question: str
    question_en: str
    medical: bool
    is_sq: bool
    failed: bool
    sources: list
    model: str = ""                 # the model that wrote it (replies, v2 on)


_SPACES = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def make_title(text, limit=TITLE_CHARS):
    """A one-line title from a message: control characters dropped, spaces
    collapsed, cut at a word boundary with an ellipsis when too long."""
    t = _SPACES.sub(" ", _CONTROL.sub(" ", text or "")).strip()
    if not t:
        return "…"
    if len(t) <= limit:
        return t
    cut = t[:limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,.;:!?") + "…"


def fold(text):
    """Text as the History search compares it: lower case and without accents,
    so "shtepi" finds "shtëpi" and "Cafe" finds "café"."""
    return "".join(c for c in unicodedata.normalize("NFKD", (text or "").casefold())
                   if not unicodedata.combining(c))


def _new_id():
    return uuid.uuid4().hex


def _is_corruption(err):
    msg = str(err).lower()
    return ("malformed" in msg or "not a database" in msg or "file is encrypted" in msg
            or "corrupt" in msg)


def _migrate(db):
    """Bring an older file up to date in one transaction: a column is only
    ever added, so every saved conversation stays as it was. The model's
    family and size (2026-11-03) are added without a version change, so an
    older Noah still opens the file (it does not read them)."""
    adds = [(table, "model", "TEXT") for table in ("conversations", "messages")]
    adds += [("conversations", "model_family", "TEXT"), ("conversations", "model_params", "TEXT")]
    missing = [(t, c, kind) for t, c, kind in adds
               if c not in {r[1] for r in db.execute("PRAGMA table_info(%s)" % t)}]
    if not missing:
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        for t, c, kind in missing:
            db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (t, c, kind))
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


class HistoryStore:
    """The history file. Thread safe: the UI answers in a worker thread."""

    def __init__(self, path, clock=time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._db = None
        self._erased = False             # a delete in this transaction
        self._open()

    # ---- opening, checking and recovering the file -------------------------
    def _connect(self):
        os.makedirs(os.path.dirname(self.path) or ".", mode=0o700, exist_ok=True)
        old = os.umask(0o077)                    # the file, its WAL and SHM: owner only
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False,
                                 isolation_level=None)   # transactions are explicit
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("PRAGMA secure_delete = ON")   # deleted text is overwritten
            db.create_function("noah_fold", 1, fold, deterministic=True)   # for search()
            ok = db.execute("PRAGMA quick_check").fetchone()[0]
            if ok != "ok":
                raise sqlite3.DatabaseError("database disk image is malformed: %s" % ok)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:         # written by a newer Noah: do not touch
                raise HistoryError("history file is from a newer version (%d)" % version)
            db.executescript(_SCHEMA)
            _migrate(db)
            db.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        except BaseException:
            if db is not None:
                db.close()
            raise
        finally:
            os.umask(old)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return db

    def _open(self):
        try:
            self._db = self._connect()
        except sqlite3.DatabaseError as e:
            print("[history] file unusable (%s), starting a new one" % e)
            self._set_aside()
            try:
                self._db = self._connect()
            except sqlite3.Error as e2:
                raise HistoryError("cannot open history: %s" % e2) from e2

    def _set_aside(self):
        """Move a damaged file (and its WAL/SHM) aside instead of deleting it."""
        n = 1
        while os.path.exists("%s.corrupt-%d" % (self.path, n)):
            n += 1
        for suffix in ("", "-wal", "-shm"):
            src = self.path + suffix
            if os.path.exists(src):
                try:
                    os.replace(src, "%s.corrupt-%d%s" % (self.path, n, suffix))
                except OSError:
                    try:
                        os.remove(src)
                    except OSError:
                        pass
        # keep only the newest KEEP_CORRUPT damaged copies
        found = []
        for name in os.listdir(os.path.dirname(self.path) or "."):
            m = re.match(re.escape(os.path.basename(self.path)) + r"\.corrupt-(\d+)$", name)
            if m:
                found.append(int(m.group(1)))
        for k in sorted(found)[:-KEEP_CORRUPT]:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove("%s.corrupt-%d%s" % (self.path, k, suffix))
                except OSError:
                    pass

    def _run(self, fn, write=False):
        """Run fn(db) under the lock, in a transaction when writing. A file
        found damaged mid-session is set aside and replaced; the operation
        is then reported as failed (its data went with the damaged file)."""
        with self._lock:
            if self._db is None:
                raise HistoryError("history is closed")
            try:
                if not write:
                    return fn(self._db)
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    out = fn(self._db)
                    self._db.execute("COMMIT")
                except BaseException:
                    # A failed COMMIT (disk full, I/O error, busy) can leave the
                    # transaction open, and then every later write failed with
                    # "cannot start a transaction within a transaction" until a
                    # restart (found 2026-11-02). Roll back whatever is left open,
                    # quietly, so the original error is the one reported.
                    self._erased = False
                    if self._db.in_transaction:
                        try:
                            self._db.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                    raise
                if self._erased:                 # something was deleted: push it out
                    self._erased = False         # of the journal too (see _erase)
                    self._erase()
                return out
            except sqlite3.DatabaseError as e:
                if _is_corruption(e):
                    print("[history] file damaged during use (%s), starting a new one" % e)
                    try:
                        self._db.close()
                    except sqlite3.Error:
                        pass
                    self._db = None
                    self._set_aside()
                    self._open()
                raise HistoryError(str(e)) from e

    def _erase(self):
        """After a delete: copy the journal into the file and empty it. With
        WAL, the pages holding the deleted text otherwise stay in the -wal
        file (found 2026-11-02) until a checkpoint, which on a device that
        runs for days can be a long time; secure_delete then zeroes the freed
        space in the main file. A delete means the text is gone from disk."""
        try:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as e:              # busy: it happens on the next one
            print("[history] journal not emptied yet: %s" % e)

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    # ---- writing --------------------------------------------------------
    def add_exchange(self, conversation_id, user_text, reply_text, question="", *,
                     user_en=None, reply_en=None, question_en=None, medical=False,
                     is_sq=False, failed=False, sources=(), model=None, model_family=None,
                     model_params=None):
        """Save one exchange: the user's message and Noah's reply, as shown on
        the screen, plus the English the model saw (for resuming). With
        conversation_id None (or one that no longer exists) a new
        conversation is started, titled from user_text. model is the model
        that answered. Returns the conversation id. All or nothing: one
        transaction."""
        now = self._clock()

        def write(db):
            cid = conversation_id
            row = None
            if cid is not None:
                row = db.execute("SELECT message_count FROM conversations WHERE id = ?",
                                 (cid,)).fetchone()
            activity = db.execute("SELECT COALESCE(MAX(activity), 0) + 1 FROM conversations"
                                  ).fetchone()[0]
            if row is None:                      # a new conversation
                cid = _new_id()
                db.execute("INSERT INTO conversations (id, title, created_at, updated_at, "
                           "activity, message_count) VALUES (?, ?, ?, ?, ?, 0)",
                           (cid, make_title(user_text), now, now, activity))
                seq = 0
            else:
                seq = row[0]
            db.execute("INSERT INTO messages (id, conversation_id, seq, role, created_at, "
                       "text, text_en, medical, is_sq) VALUES (?, ?, ?, 'user', ?, ?, ?, ?, ?)",
                       (_new_id(), cid, seq, now, user_text or "", user_en,
                        int(bool(medical)), int(bool(is_sq))))
            db.execute("INSERT INTO messages (id, conversation_id, seq, role, created_at, "
                       "text, text_en, question, question_en, medical, is_sq, failed, sources, "
                       "model) VALUES (?, ?, ?, 'assistant', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (_new_id(), cid, seq + 1, now, reply_text or "", reply_en,
                        question or "", question_en, int(bool(medical)), int(bool(is_sq)),
                        int(bool(failed)), "\n".join(sources or ()), model))
            db.execute("UPDATE conversations SET updated_at = ?, activity = ?, "
                       "message_count = message_count + 2, model = COALESCE(?, model), "
                       "model_family = CASE WHEN ? IS NULL THEN model_family ELSE ? END, "
                       "model_params = CASE WHEN ? IS NULL THEN model_params ELSE ? END "
                       "WHERE id = ?", (now, activity, model, model, model_family, model,
                                        model_params, cid))
            if self._prune(db, keep=MAX_CONVERSATIONS):
                self._erased = True
            return cid

        return self._run(write, write=True)

    def rename(self, conversation_id, title):
        """Give a conversation a title of its own. Returns False when it does
        not exist; raises ValueError for an empty title."""
        t = make_title(title, MAX_TITLE_CHARS)
        if t == "…":
            raise ValueError("a title needs some text")

        def write(db):
            cur = db.execute("UPDATE conversations SET title = ?, title_custom = 1 WHERE id = ?",
                             (t, conversation_id))
            return cur.rowcount == 1

        return self._run(write, write=True)

    def delete(self, conversation_id):
        """Delete a conversation and its messages. False when it did not exist."""
        def write(db):
            cur = db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            self._erased = cur.rowcount > 0
            return cur.rowcount == 1

        return self._run(write, write=True)

    def delete_all(self):
        """Delete every conversation, and the damaged copies set aside earlier
        (they hold old conversations too). Returns how many there were."""
        def write(db):
            self._erased = True
            return db.execute("DELETE FROM conversations").rowcount

        n = self._run(write, write=True)
        self._remove_damaged_copies()
        return n

    def _remove_damaged_copies(self):
        folder = os.path.dirname(self.path) or "."
        prefix = os.path.basename(self.path) + ".corrupt-"
        for name in os.listdir(folder):
            if name.startswith(prefix):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass

    @staticmethod
    def _prune(db, keep):
        """Delete all but the newest `keep` conversations; returns how many."""
        return db.execute("DELETE FROM conversations WHERE id IN (SELECT id FROM conversations "
                          "ORDER BY activity DESC LIMIT -1 OFFSET ?)", (keep,)).rowcount

    def prune(self, keep=MAX_CONVERSATIONS):
        def write(db):
            n = self._prune(db, keep)
            self._erased = n > 0
            return n

        return self._run(write, write=True)

    # ---- reading --------------------------------------------------------
    @staticmethod
    def _info(row):
        return ConversationInfo(row[0], row[1], bool(row[2]), row[3], row[4], row[5],
                                row[6] or "", row[7] or "", row[8] or "")

    def list_recent(self, limit=MAX_CONVERSATIONS):
        """Conversations, most recently used first."""
        return self._run(lambda db: [self._info(r) for r in db.execute(
            "SELECT id, title, title_custom, created_at, updated_at, message_count, model, "
            "model_family, model_params FROM conversations ORDER BY activity DESC LIMIT ?",
            (int(limit),))])

    def search(self, text):
        """The ids of the conversations that hold every word of text, in their
        title or in what was said (as it was shown: the messages, the replies
        and Noah's questions), case and accents ignored (2026-12-11, the
        History search). An empty text matches every conversation."""
        words = fold(text).split()

        def read(db):
            found = None
            for w in words:
                ids = {r[0] for r in db.execute(
                    "SELECT id FROM conversations WHERE instr(noah_fold(title), ?) > 0", (w,))}
                ids |= {r[0] for r in db.execute(
                    "SELECT DISTINCT conversation_id FROM messages WHERE instr(noah_fold(text), ?) > 0 "
                    "OR instr(noah_fold(COALESCE(question, '')), ?) > 0", (w, w))}
                found = ids if found is None else found & ids
                if not found:
                    break
            return found if found is not None else {
                r[0] for r in db.execute("SELECT id FROM conversations")}

        return self._run(read)

    def get(self, conversation_id):
        """One conversation's summary, or None."""
        def read(db):
            r = db.execute("SELECT id, title, title_custom, created_at, updated_at, "
                           "message_count, model, model_family, model_params FROM conversations "
                           "WHERE id = ?",
                           (conversation_id,)).fetchone()
            return self._info(r) if r else None

        return self._run(read)

    _COLUMNS = ("SELECT id, conversation_id, seq, role, created_at, text, text_en, question, "
                "question_en, medical, is_sq, failed, sources, model FROM messages ")

    @staticmethod
    def _message(r):
        return Message(r[0], r[1], r[2], r[3], r[4], r[5], r[6] or "", r[7] or "",
                       r[8] or "", bool(r[9]), bool(r[10]), bool(r[11]),
                       [s for s in (r[12] or "").split("\n") if s], r[13] or "")

    def messages(self, conversation_id):
        """A conversation's messages in order (user, assistant, user, ...)."""
        return self._run(lambda db: [self._message(r) for r in db.execute(
            self._COLUMNS + "WHERE conversation_id = ? ORDER BY seq", (conversation_id,))])

    def exchange_count(self, conversation_id):
        """How many exchanges (a message and its reply) a conversation has;
        0 when there is no such conversation."""
        info = self.get(conversation_id)
        return info.message_count // 2 if info else 0

    def exchange(self, conversation_id, index):
        """Exchange `index` of a conversation (0 = the first): (message,
        reply), or None when it is not there. Only those two rows are read
        (an exchange is saved whole, at seq 2i and 2i+1), so showing one part
        of a long conversation never reads all of it."""
        def read(db):
            return [self._message(r) for r in db.execute(
                self._COLUMNS + "WHERE conversation_id = ? AND seq IN (?, ?) ORDER BY seq",
                (conversation_id, 2 * int(index), 2 * int(index) + 1))]

        pair = self._run(read) if index >= 0 else []
        if len(pair) != 2 or pair[0].role != "user" or pair[1].role != "assistant":
            return None
        return pair[0], pair[1]

    def models(self, conversation_id):
        """The models that answered in a conversation, in the order they first
        did (none recorded before version 2)."""
        return self._run(lambda db: [r[0] for r in db.execute(
            "SELECT model FROM messages WHERE conversation_id = ? AND role = 'assistant' "
            "AND model IS NOT NULL AND model != '' GROUP BY model ORDER BY MIN(seq)",
            (conversation_id,))])


def open_default():
    """The device's history store, or None when it is switched off
    (NOAH_HISTORY=0) or cannot be opened at all. Never raises: a broken
    history must not stop Noah from answering. NOAH_HISTORY_DB picks
    another file (tests)."""
    if os.environ.get("NOAH_HISTORY", "1") == "0":
        return None
    try:
        return HistoryStore(os.environ.get("NOAH_HISTORY_DB") or DEFAULT_PATH)
    except Exception as e:
        print("[history] off, could not open the history file: %s" % e)
        return None
