"""Conversation history storage tests, no model and no panel needed:
python3 tests/history_test.py   (exit code 1 on any failure)"""
import os, sqlite3, stat, subprocess, sys, tempfile, threading
import stubs  # noqa: F401  (hardware stand-ins, must come first)

import assistant
import history

fails = []
SOFTWARE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


def fresh(clock=None):
    d = tempfile.mkdtemp()
    path = os.path.join(d, "hist", "history.db")
    return (history.HistoryStore(path, clock=clock) if clock else history.HistoryStore(path)), path


# 1. Saving and ordered retrieval, IDs and timestamps
s, path = fresh()
cid = s.add_exchange(None, "How do I boil an egg?", "Put it in boiling water for 9 minutes.",
                     user_en="How do I boil an egg?", reply_en="Put it in boiling water for 9 minutes.")
cid2 = s.add_exchange(cid, "And soft boiled?", "About 6 minutes.", "Do you want it runny?",
                      user_en="And soft boiled?", reply_en="About 6 minutes.",
                      question_en="Do you want it runny?", sources=["IFRC", "WHO"])
msgs = s.messages(cid)
check("same-conversation-continues", cid2 == cid)
check("ordered-retrieval", [m.seq for m in msgs] == [0, 1, 2, 3]
      and [m.role for m in msgs] == ["user", "assistant", "user", "assistant"]
      and msgs[2].text == "And soft boiled?" and msgs[3].question == "Do you want it runny?")
check("unique-ids", len({m.id for m in msgs} | {cid}) == 5 and all(len(m.id) == 32 for m in msgs))
check("timestamps", all(abs(m.created_at - msgs[0].created_at) < 60 for m in msgs) and msgs[0].created_at > 1e9)
check("sources-kept", msgs[3].sources == ["IFRC", "WHO"])
info = s.get(cid)
check("message-count", info.message_count == 4)

# 2. Automatic title from the first user message only
check("auto-title", info.title == "How do I boil an egg?" and not info.title_custom)
long_q = "  Please   explain\nthe whole history of the Roman empire from the founding of Rome to the fall  "
cid_long = s.add_exchange(None, long_q, "...")
t = s.get(cid_long).title
check("auto-title-long-cut", len(t) <= history.TITLE_CHARS and t.endswith("…") and "\n" not in t
      and t.startswith("Please explain the whole history"), "(%r)" % t)
check("title-not-changed-by-later-messages", s.get(cid).title == "How do I boil an egg?")
check("title-control-chars", history.make_title("hi\x1b[2J\x00there") == "hi [2J there")
check("title-empty-message", history.make_title("   ") == "…")

# 3. Renaming
check("rename", s.rename(cid, "Eggs") and s.get(cid).title == "Eggs" and s.get(cid).title_custom)
check("rename-missing", s.rename("0" * 32, "x") is False)
try:
    s.rename(cid, "   ")
    check("rename-empty-rejected", False)
except ValueError:
    check("rename-empty-rejected", s.get(cid).title == "Eggs")
s.rename(cid, "x" * 300)
check("rename-long-cut", len(s.get(cid).title) <= history.MAX_TITLE_CHARS)
s.rename(cid, "Eggs")

# 4. Parameterized: text that looks like SQL is stored as text
evil = "Robert'); DROP TABLE messages;--"
cid_evil = s.add_exchange(None, evil, "ok")
check("sql-text-stored-literally", s.get(cid_evil).title == evil and s.messages(cid_evil)[0].text == evil
      and len(s.messages(cid)) == 4)

# 5. Recent list: most recently used first, by activity, not by the clock
times = iter([1000.0, 900.0, 800.0, 700.0])            # the clock runs BACKWARDS
s2, _ = fresh(clock=lambda: next(times))
a = s2.add_exchange(None, "first", "1")
b = s2.add_exchange(None, "second", "2")
c = s2.add_exchange(None, "third", "3")
s2.add_exchange(a, "back to first", "4")
check("recent-order-by-use", [x.id for x in s2.list_recent()] == [a, c, b])
check("recent-limit", [x.id for x in s2.list_recent(limit=2)] == [a, c])

# 6. Deleting
check("delete", s.delete(cid_evil) and s.get(cid_evil) is None and s.messages(cid_evil) == [])
check("delete-missing", s.delete(cid_evil) is False)
n_before = len(s.list_recent())
check("delete-all", s.delete_all() == n_before and s.list_recent() == [])
check("no-orphan-messages", sqlite3.connect(path).execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0)

# 7. Only the newest 50 conversations are kept; the one in use never goes
s3, path3 = fresh()
ids = [s3.add_exchange(None, "conversation %d" % i, "r") for i in range(55)]
kept = [x.id for x in s3.list_recent(limit=100)]
check("keeps-last-50", len(kept) == history.MAX_CONVERSATIONS and ids[0] not in kept
      and ids[4] not in kept and ids[5] in kept and ids[-1] == kept[0])
s3.add_exchange(ids[5], "still here", "yes")              # the oldest kept one, used again
s3.add_exchange(None, "one more", "r")
kept = [x.id for x in s3.list_recent(limit=100)]
check("used-conversation-not-pruned", ids[5] in kept and ids[6] not in kept)
check("pruned-messages-gone", sqlite3.connect(path3).execute(
    "SELECT COUNT(DISTINCT conversation_id) FROM messages").fetchone()[0] == history.MAX_CONVERSATIONS)

# 8. A failure inside an exchange leaves nothing behind (one transaction)
s4, path4 = fresh()
good = s4.add_exchange(None, "kept", "kept")
real_new_id = history._new_id
calls = [0]


def failing_id():
    calls[0] += 1
    if calls[0] == 3:                                     # after the conversation and the
        raise OSError("power cut")                        # user message, before the reply
    return real_new_id()


history._new_id = failing_id
try:
    s4.add_exchange(None, "half", "never")
    check("failed-exchange-raises", False)
except OSError:
    pass
history._new_id = real_new_id
db = sqlite3.connect(path4)
check("failed-exchange-rolled-back", db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
      and db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2)
check("store-usable-after-failure", s4.add_exchange(good, "again", "fine") == good)

# 9. A process killed in the middle of a write: the file stays consistent and
#    the unfinished exchange is simply absent
code = r"""
import sys, os
sys.path.insert(0, %r)
import history
s = history.HistoryStore(%r)
db = s._db
db.execute("BEGIN IMMEDIATE")
db.execute("INSERT INTO conversations (id, title, created_at, updated_at, activity) VALUES ('x', 'killed', 0, 0, 999)")
os._exit(9)                                       # dies before COMMIT
""" % (SOFTWARE, path4)
subprocess.run([sys.executable, "-c", code])
s4.close()
s4b = history.HistoryStore(path4)
titles = [x.title for x in s4b.list_recent()]
check("killed-write-absent", "killed" not in titles and titles == ["kept"], "(%r)" % titles)
check("killed-write-file-ok", sqlite3.connect(path4).execute("PRAGMA integrity_check").fetchone()[0] == "ok")

# 10. A damaged file is set aside, never deleted, and a new one is started
s5, path5 = fresh()
s5.add_exchange(None, "before the damage", "r")
s5.close()
with open(path5, "r+b") as f:                     # overwrite the header and first page
    f.write(b"\x00garbage" * 512)
for suffix in ("-wal", "-shm"):
    if os.path.exists(path5 + suffix):
        os.remove(path5 + suffix)
s5b = history.HistoryStore(path5)
check("corrupt-file-recovered", s5b.list_recent() == [] and s5b.add_exchange(None, "after", "r"))
check("corrupt-file-kept-aside", os.path.exists(path5 + ".corrupt-1"))
s5b.close()
open(path5, "wb").write(b"this is not a database at all")
s5c = history.HistoryStore(path5)
check("not-a-database-recovered", s5c.list_recent() == [] and os.path.exists(path5 + ".corrupt-2"))
s5c.close()
for i in range(4):                                 # more damage: only 3 copies kept
    open(path5, "wb").write(b"junk")
    history.HistoryStore(path5).close()
aside = sorted(n for n in os.listdir(os.path.dirname(path5)) if ".corrupt-" in n and not n.endswith(("-wal", "-shm")))
check("corrupt-copies-capped", len(aside) == history.KEEP_CORRUPT, "(%r)" % aside)

# 11. Damage found while running: replaced, the error reported, the store usable
s6, path6 = fresh()
s6.add_exchange(None, "x", "y")
real = s6._db
s6._db = type("Broken", (), {"execute": lambda *a: (_ for _ in ()).throw(
    sqlite3.DatabaseError("database disk image is malformed")), "close": lambda *a: None})()
try:
    s6.list_recent()
    check("runtime-corruption-reported", False)
except history.HistoryError:
    check("runtime-corruption-reported", True)
real.close()
check("runtime-corruption-recovered", s6.add_exchange(None, "after", "r") and len(s6.list_recent()) == 1)

# 12. File permissions: owner only
s7, path7 = fresh()
s7.add_exchange(None, "private", "r")
check("file-owner-only", stat.S_IMODE(os.stat(path7).st_mode) == 0o600)
check("dir-owner-only", stat.S_IMODE(os.stat(os.path.dirname(path7)).st_mode) == 0o700)

# 13. A file from a newer version is left alone (history off, not overwritten)
s8, path8 = fresh()
s8.add_exchange(None, "from the future", "r")
s8._db.execute("PRAGMA user_version = 99")
s8.close()
os.environ["NOAH_HISTORY_DB"] = path8
check("newer-version-left-alone", history.open_default() is None and
      sqlite3.connect(path8).execute("SELECT title FROM conversations").fetchone()[0] == "from the future")

# 14. Switches: on by default, NOAH_HISTORY=0 turns it off, NOAH_HISTORY_DB moves it
d = tempfile.mkdtemp()
os.environ["NOAH_HISTORY_DB"] = os.path.join(d, "h.db")
os.environ.pop("NOAH_HISTORY", None)
st = history.open_default()
check("on-by-default", st is not None and os.path.exists(os.path.join(d, "h.db")))
st.close()
os.environ["NOAH_HISTORY"] = "0"
check("switch-off", history.open_default() is None)
os.environ.pop("NOAH_HISTORY")
check("default-path", history.DEFAULT_PATH == "/home/aldo/noah-history/history.db")

# 15. Thread safety: the UI answers in a worker thread
s9, _ = fresh()
c9 = s9.add_exchange(None, "threads", "r")
errs = []


def worker(k):
    try:
        for j in range(10):
            s9.add_exchange(c9, "t%d-%d" % (k, j), "r")
    except Exception as e:
        errs.append(e)


ths = [threading.Thread(target=worker, args=(k,)) for k in range(4)]
[t.start() for t in ths]
[t.join() for t in ths]
m9 = s9.messages(c9)
check("threads-no-lost-writes", not errs and len(m9) == 2 + 80 and [m.seq for m in m9] == list(range(82)))

# 16. The assistant interface: saving is automatic once a store is attached
class Resp:
    def __init__(self, data):
        self._d = data
        self.status_code = 200

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def fake_post(url, *a, json=None, **k):
    if url.endswith("/api/generate"):                    # the router's classifier
        return Resp({"response": "GENERAL"})
    return Resp({"message": {"content": "Canberra is the capital of Australia."}})


real_post = assistant.requests.post
assistant.requests.post = fake_post
sa, _ = fresh()
conv = assistant.Conversation(history=sa)
r1 = assistant.converse("What is the capital of Australia?", conv)
first_id = conv.history_id
m = sa.messages(first_id)
check("assistant-saves-exchange", first_id is not None and len(m) == 2
      and m[0].text == "What is the capital of Australia?" and m[1].text == r1.body
      and m[0].text_en == "What is the capital of Australia?" and m[1].text_en == r1.body)
assistant.converse("ok thanks", conv)
m = sa.messages(first_id)
check("assistant-saves-thanks", len(m) == 4 and m[3].text.startswith("You're welcome") and m[3].text_en == "")
assistant.requests.post = lambda *a, **k: (_ for _ in ()).throw(assistant.requests.ConnectionError("down"))
try:
    assistant.converse("What is the capital of Peru?", conv)
except assistant.NoReply:
    pass
check("assistant-no-reply-not-saved", len(sa.messages(first_id)) == 4)
assistant.requests.post = fake_post
conv.reset()
assistant.converse("What is the capital of Australia?", conv)
check("reset-starts-new-conversation", conv.history_id not in (None, first_id)
      and [x.id for x in sa.list_recent()][:2] == [conv.history_id, first_id])

# restore: the context comes back, an open question too, unless it was closed
sb, _ = fresh()
cid_r = sb.add_exchange(None, "My friend collapsed", "Check his breathing.", "Is he breathing?",
                        user_en="My friend collapsed", reply_en="Check his breathing.",
                        question_en="Is he breathing?", medical=True)
c2 = assistant.Conversation(history=sb)
check("restore", c2.restore(cid_r) and c2.history_id == cid_r and len(c2.turns) == 1
      and c2.pending() == "Is he breathing?" and c2.turns[0]["medical"] is True)
sb.add_exchange(cid_r, "ok thanks", "You're welcome.")
c3 = assistant.Conversation(history=sb)
c3.restore(cid_r)
check("restore-closed-question", c3.pending() == "" and len(c3.turns) == 1)
for i in range(6):
    sb.add_exchange(cid_r, "q%d" % i, "a%d" % i, user_en="q%d" % i, reply_en="a%d" % i)
c4 = assistant.Conversation(history=sb)
c4.restore(cid_r)
check("restore-keeps-last-4", [t["user_en"] for t in c4.turns] == ["q2", "q3", "q4", "q5"])
check("restore-missing", assistant.Conversation(history=sb).restore("0" * 32) is False
      and assistant.Conversation().restore(cid_r) is False)

# a store that fails never costs an answer
class BrokenStore:
    def add_exchange(self, *a, **k):
        raise history.HistoryError("disk full")


c5 = assistant.Conversation(history=BrokenStore())
r5 = assistant.converse("What is the capital of Australia?", c5)
check("save-failure-keeps-answer", "Canberra" in r5.body and c5.history_id is None)
check("save-failure-reported", r5.saved is False)
c7 = assistant.Conversation(history=fresh()[0])
check("save-success-reported", assistant.converse("What is the capital of Australia?", c7).saved is True)

# without a store nothing is written (eval, tests, the one-shot answer())
c6 = assistant.Conversation()
r6 = assistant.converse("What is the capital of Australia?", c6)
check("no-store-no-saving", c6.history is None and c6.history_id is None and r6.saved is None)
assistant.requests.post = real_post


# a COMMIT that fails (disk full, I/O error, busy) must not block later saves
class FailCommitOnce:
    def __init__(self, db):
        self.db, self.armed = db, True

    def execute(self, sql, *a):
        if sql == "COMMIT" and self.armed:
            self.armed = False
            raise sqlite3.OperationalError("database or disk is full")
        return self.db.execute(sql, *a)

    def __getattr__(self, name):
        return getattr(self.db, name)


sc, path_c = fresh()
cid_c = sc.add_exchange(None, "first", "one")
sc._db = FailCommitOnce(sc._db)
try:
    sc.add_exchange(cid_c, "second", "two")
    check("failed-commit-reported", False)
except history.HistoryError:
    check("failed-commit-reported", True)
try:
    sc.add_exchange(cid_c, "third", "three")
    later_ok = True
except history.HistoryError as e:
    later_ok = False
    print("  later save failed: %s" % e)
check("failed-commit-later-saves-work", later_ok)
sc.close()
sc2 = history.HistoryStore(path_c)
texts = [m.text for m in sc2.messages(cid_c)]
check("failed-commit-nothing-half-saved", texts == ["first", "one", "third", "three"], "(%r)" % texts)
sc2.close()

# The History search (2026-12-11): every word, in the title or in what was said (messages,
# replies, Noah's questions), case and accents ignored; nothing typed: every conversation
ss, _ = fresh()
c_egg = ss.add_exchange(None, "How do I boil an egg?", "Put it in boiling water.", user_en="x", reply_en="y")
c_trip = ss.add_exchange(None, "Plan a trip to Durrës", "Take the train from Tirana.", "When do you leave?",
                         user_en="x", reply_en="y")
c_soup = ss.add_exchange(None, "Soup", "A bean soup for the trip.", user_en="x", reply_en="y")
ss.rename(c_soup, "Winter SOUP")
check("search-title", ss.search("durres") == {c_trip}, "(%r)" % ss.search("durres"))
check("search-accents-and-case", ss.search("DURRËS") == {c_trip} and ss.search("winter soup") == {c_soup})
check("search-in-replies-and-questions", ss.search("tirana") == {c_trip} and ss.search("leave") == {c_trip}
      and ss.search("bean") == {c_soup})
check("search-every-word", ss.search("trip") == {c_trip, c_soup} and ss.search("trip bean") == {c_soup}
      and ss.search("trip egg") == set())
check("search-part-of-a-word", ss.search("boil") == {c_egg} and ss.search("oup") == {c_soup})
check("search-empty-is-all", ss.search("") == {c_egg, c_trip, c_soup} and ss.search("   ") == {c_egg, c_trip, c_soup})
check("search-no-sql-wildcards", ss.search("%") == set() and ss.search("_") == set() and ss.search("'") == set())
check("fold", history.fold("Përshëndetje ÇAJ") == "pershendetje caj")
ss.close()

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
