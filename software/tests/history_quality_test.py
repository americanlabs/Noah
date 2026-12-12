"""Quality checks for conversation history, no model and no panel needed:
restarts, crashes, deletion that leaves no trace, history switched off, no
network, long conversations, speed, and how many panel refreshes each History
action costs.   python3 tests/history_quality_test.py   (exit 1 on any failure)"""
import json, os, socket, subprocess, sys, tempfile, time
import stubs  # noqa: F401  (hardware stand-ins, must come first)

import assistant
import history

fails, notes = [], {}
SOFTWARE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(SOFTWARE, "tests")


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


def run_py(code, env=None):
    """Run code in a fresh Python process (a restart), return its JSON output."""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ, **(env or {})), cwd=SOFTWARE, timeout=120)
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith("{")]
    return json.loads(lines[-1]) if lines else {"error": out.stderr[-500:]}


FAKE = r"""
import sys, json
sys.path.insert(0, %r)
import stubs, assistant, history
class R:
    status_code = 200
    def __init__(s, d): s.d = d
    def json(s): return s.d
    def raise_for_status(s): pass
def post(url, *a, json=None, **k):
    if url.endswith("/api/chat"):
        return R({"message": {"content": "Answer about " + json["messages"][-1]["content"].rstrip("?") + "."}})
    return R({"response": "GENERAL"})
assistant.requests.post = post
""" % TESTS

# 1. Persistence across a restart: process A talks, process B (Noah after a
#    reboot) starts fresh, finds the conversation, resumes it with context
d = tempfile.mkdtemp()
db = os.path.join(d, "hist", "history.db")
env = {"NOAH_HISTORY_DB": db}
a = run_py(FAKE + r"""
c = assistant.Conversation(history=history.open_default())
assistant.converse("How do I bake bread?", c)
assistant.converse("How long should it rise?", c)
print(json.dumps({"id": c.history_id}))
""", env)
b = run_py(FAKE + r"""
st = history.open_default()
fresh = assistant.Conversation(history=st)
rows = st.list_recent()
ok = fresh.restore(rows[0].id)
seen = []
orig = assistant.requests.post
def spy(url, *a, json=None, **k):
    if url.endswith("/api/chat"): seen.append([m["content"] for m in json["messages"][1:]])
    return orig(url, *a, json=json, **k)
assistant.requests.post = spy
assistant.converse("And for rye bread?", fresh)
print(json.dumps({"fresh_turns": 0, "rows": [r.title for r in rows], "restored": ok,
                  "id": fresh.history_id, "context": seen[-1], "count": st.get(rows[0].id).message_count}))
""", env)
check("restart-keeps-history", b.get("rows") == ["How do I bake bread?"], "(%r)" % b)
check("restart-starts-fresh", a.get("id") and b.get("restored") is True)
check("restart-resume-context", b.get("id") == a.get("id") and b.get("context", [None])[:2]
      == ["How do I bake bread?", "Answer about How do I bake bread."]
      and b["context"][-1] == "And for rye bread?" and b.get("count") == 6, "(%r)" % b.get("context"))

# 2. A crash right after an answer was saved (power cut, no clean close):
#    the answer is there after the restart
c = run_py(FAKE + r"""
import os
c = assistant.Conversation(history=history.open_default())
assistant.converse("Remember this answer?", c)
os._exit(0)
""", env)
st = history.HistoryStore(db)
check("crash-after-save-kept", any(r.title == "Remember this answer?" for r in st.list_recent()))
st.close()

# 3. A crash in the middle of a delete or a rename changes nothing
for what, sql in (("delete", "DELETE FROM conversations"),
                  ("rename", "UPDATE conversations SET title = 'half renamed'")):
    run_py(r"""
import sys, os
sys.path.insert(0, %r)
import history
s = history.HistoryStore(%r)
s._db.execute("BEGIN IMMEDIATE")
s._db.execute(%r)
os._exit(9)
""" % (SOFTWARE, db, sql))
    st = history.HistoryStore(db)
    titles = [r.title for r in st.list_recent()]
    check("crash-during-%s-changes-nothing" % what, len(titles) == 2 and "half renamed" not in titles,
          "(%r)" % titles)
    st.close()

# 4. Deleting really removes the text from the disk (file and journal),
#    including conversations dropped by the 50 limit and "delete all"
d2 = tempfile.mkdtemp()
p2 = os.path.join(d2, "history.db")
s2 = history.HistoryStore(p2)


def on_disk(marker):
    hits = []
    for name in os.listdir(d2):
        with open(os.path.join(d2, name), "rb") as f:
            if marker.encode() in f.read():
                hits.append(name)
    return hits


keep = s2.add_exchange(None, "keep me", "fine")
gone = s2.add_exchange(None, "MARKER-DELETE-1 private question", "MARKER-DELETE-1 private answer")
check("text-on-disk-before", bool(on_disk("MARKER-DELETE-1")))
s2.delete(gone)
check("delete-erases-from-disk", on_disk("MARKER-DELETE-1") == [] and s2.get(keep), "(%r)" % on_disk("MARKER-DELETE-1"))
oldest = s2.add_exchange(None, "MARKER-PRUNE-2 oldest", "r")
for i in range(history.MAX_CONVERSATIONS):
    s2.add_exchange(None, "filler %d" % i, "r")
check("pruned-conversation-erased", s2.get(oldest) is None and on_disk("MARKER-PRUNE-2") == [])
s2.add_exchange(None, "MARKER-ALL-3 last words", "r")
s2.close()
with open(p2 + ".corrupt-1", "wb") as f:
    f.write(b"old damaged copy MARKER-ALL-3")
s2 = history.HistoryStore(p2)
n = s2.delete_all()
check("delete-all-erases-everything", n == history.MAX_CONVERSATIONS and s2.list_recent() == []
      and on_disk("MARKER-ALL-3") == [] and not any(".corrupt-" in x for x in os.listdir(d2)),
      "(%d deleted, left: %r)" % (n, os.listdir(d2)))
s2.close()

# 5. History switched off: Noah answers, nothing is written anywhere, the
#    History screen says it is off
d3 = tempfile.mkdtemp()
off = run_py(FAKE + r"""
import os
import noah_ui as ui
c = ui.CONV
r = assistant.converse("Is history off?", c)
ui.history_enter("/h")
print(json.dumps({"store": ui.HISTORY is None, "answer": r.body, "files": os.listdir(%r),
                  "screen": type(ui.view).__name__, "off": getattr(ui.view, "off", None)}))
""" % d3, {"NOAH_HISTORY": "0", "NOAH_HISTORY_DB": os.path.join(d3, "h.db")})
check("off-no-store", off.get("store") is True and off.get("answer", "").startswith("Answer about"), "(%r)" % off)
check("off-nothing-written", off.get("files") == [])
check("off-screen-says-so", off.get("screen") == "HistoryList" and off.get("off") is True)

# 6. Local only: the history module never opens a network connection
real_socket = socket.socket


class NoNetwork(real_socket):
    def connect(self, *a):
        raise AssertionError("network used")


socket.socket = NoNetwork
try:
    s4 = history.HistoryStore(os.path.join(tempfile.mkdtemp(), "h.db"))
    cid = s4.add_exchange(None, "offline?", "yes")
    s4.rename(cid, "Offline")
    s4.messages(cid)
    s4.list_recent()
    s4.delete(cid)
    s4.close()
    check("no-network", True)
except AssertionError as e:
    check("no-network", False, str(e))
finally:
    socket.socket = real_socket
src = open(os.path.join(SOFTWARE, "history.py"), encoding="utf-8").read()
check("no-network-imports", not any(w in src for w in ("import socket", "import requests", "urllib", "http.")))

# 7. A long conversation: 200 exchanges save, load, lay out and resume fast,
#    in order, with a bounded context
s5 = history.HistoryStore(os.path.join(tempfile.mkdtemp(), "h.db"))
t0 = time.perf_counter()
cid = None
for i in range(200):
    cid = s5.add_exchange(cid, "question %d about the mountains" % i,
                          "Answer %d. " % i + "The weather changes fast up there, so carry layers. " * 4,
                          user_en="question %d" % i, reply_en="answer %d" % i)
save_ms = (time.perf_counter() - t0) * 1000 / 200
t0 = time.perf_counter()
msgs = s5.messages(cid)
load_ms = (time.perf_counter() - t0) * 1000
check("long-saved-in-order", len(msgs) == 400 and [m.seq for m in msgs] == list(range(400)))
conv = assistant.Conversation(history=s5)
t0 = time.perf_counter()
conv.restore(cid)
restore_ms = (time.perf_counter() - t0) * 1000
check("long-restore-bounded", [t["user_en"] for t in conv.turns] == ["question %d" % i for i in range(196, 200)])
import noah_ui as ui  # noqa: E402
_home_store = ui.HISTORY
ui.HISTORY = s5                                  # the screens read exchanges from it
reads = []
_exchange = s5.exchange
s5.exchange = lambda c, i: (reads.append(i), _exchange(c, i))[1]
_messages = s5.messages
whole = []
s5.messages = lambda c: (whole.append(c), _messages(c))[1]
t0 = time.perf_counter()
hv = ui.HistoryView(s5.get(cid))                 # as History opens it: lazily
first = hv.pages
layout_ms = (time.perf_counter() - t0) * 1000
check("long-conversation-opens-on-latest", hv.n == 200 and hv.ex == 199 and reads == [199] and not whole
      and len(first) >= 1, "(%d exchanges, read %r)" % (hv.n, reads[:5]))
total = 0
for i in range(hv.n):
    hv.go(i, 0)
    total += len(hv.pages)
check("long-conversation-lays-out", total >= 200 and len(hv._laid) <= ui.TIMELINE_KEEP and not whole
      and sorted(set(reads)) == list(range(200)), "(%d pages, %d kept laid out)" % (total, len(hv._laid)))
s5.exchange, s5.messages = _exchange, _messages
ui.HISTORY = _home_store
notes.update(save_ms=round(save_ms, 2), load_400_messages_ms=round(load_ms, 1),
             restore_ms=round(restore_ms, 1), layout_400_messages_ms=round(layout_ms))
check("long-conversation-fast", save_ms < 50 and load_ms < 200 and restore_ms < 200,
      "(save %.1f ms, load %.1f ms, restore %.1f ms, layout %d ms)" % (save_ms, load_ms, restore_ms, layout_ms))

# 8. Panel refreshes per History action (the e-ink cost), and the CPU time
#    the keyboard loop waits for each (the panel's own time is not included)
ui.HISTORY = s5
ui.CONV = assistant.Conversation(history=s5)
for i in range(49):
    s5.add_exchange(None, "conversation %d" % i, "r")


def cost(action):
    n0 = len(ui.EPD.log)
    t0 = time.perf_counter()
    action()
    ms = (time.perf_counter() - t0) * 1000
    new = ui.EPD.log[n0:]
    full = sum(1 for m, x, y, w, h in new if h > ui.INPUT_H)
    strip = sum(1 for m, x, y, w, h in new if h <= ui.INPUT_H)
    return full, strip, ms


ui.view = None
c_list = cost(lambda: ui.history_enter("/h"))
c_page = cost(lambda: ui.turn_page(+1, "", 0))
c_bad = cost(lambda: ui.history_enter("99"))
c_open = cost(lambda: ui.history_enter("50"))   # the 400 message one
opened = getattr(ui.view, "id", None)
c_ren = cost(lambda: ui.history_enter("/r Mountains"))
c_back = cost(lambda: ui.history_enter("/b"))
notes["refreshes(full,strip,ms)"] = dict(list=c_list, page=c_page, wrong_number=c_bad,
                                         open=c_open, rename=c_ren, back=c_back)
check("refresh-list", c_list[0] == 1 and c_list[1] == 1, "(%r)" % (c_list,))
check("refresh-page", c_page[0] == 1 and c_page[1] == 0, "(%r) only what differs, no word first" % (c_page,))
check("refresh-wrong-number", c_bad[0] == 0 and c_bad[1] == 1, "(%r)" % (c_bad,))
check("refresh-open", c_open[0] == 2 and c_open[1] == 1 and opened == cid, "(%r) two GC16 halves" % (c_open,))
check("refresh-rename", c_ren[0] == 0 and c_ren[1] == 2, "(%r) title band + status" % (c_ren,))
check("keyboard-waits-little", max(x[2] for x in (c_list, c_page, c_bad, c_ren, c_back)) < 500
      and c_open[2] < 3000, "(list %d ms, open a 400 message conversation %d ms)" % (c_list[2], c_open[2]))

# 9. A damaged file while Noah is running: the History screen shows an
#    error, nothing crashes, the next answer is still saved
ui.view = None


class Broken:
    def list_recent(self, *a):
        raise history.HistoryError("database disk image is malformed")


ui.HISTORY = Broken()
ok, status = ui.history_enter("/h")
check("damaged-during-use-error-shown", ok and isinstance(ui.view, ui.HistoryList) and status == ui.HISTORY_ERROR)
ui.HISTORY = s5

# 10. Albanian with the real offline translator (skipped where the model is
#     not installed): the screen's Albanian is saved, the model's English is
#     what a resumed conversation gets back
if assistant.MT_OK:
    sq = run_py(FAKE + r"""
c = assistant.Conversation(history=history.open_default())
r = assistant.converse("Si ta bëj bukën në shtëpi?", c)
st = c.history
m = st.messages(c.history_id)
c2 = assistant.Conversation(history=st)
c2.restore(c.history_id)
print(json.dumps({"user": m[0].text, "user_en": m[0].text_en, "reply": m[1].text, "reply_en": m[1].text_en,
                  "shown": r.body, "is_sq": m[1].is_sq, "turn": c2.turns[0]}))
""", {"NOAH_HISTORY_DB": os.path.join(tempfile.mkdtemp(), "h.db")})
    check("albanian-saved-as-shown", sq.get("user") == "Si ta bëj bukën në shtëpi?" and sq.get("reply") == sq.get("shown")
          and sq.get("is_sq") is True, "(%r)" % {k: sq.get(k) for k in ("reply", "user_en")})
    check("albanian-model-sees-english", sq.get("user_en", "").lower().startswith(("how", "what"))
          and sq.get("reply_en", "").startswith("Answer about") and sq.get("turn", {}).get("is_sq") is True,
          "(%r)" % sq.get("user_en"))
else:
    print("SKIP albanian (no translation model here)")

print("NOTES " + json.dumps(notes), flush=True)
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
