"""The conversation timeline (noah_ui: the timeline section, View, HistoryView).
Through the real UI loop on a pseudo-terminal, with a stand-in model, panel
and history file:
- several exchanges stay on the screen, in order, each with its own pages;
- the pages go on into the next exchange and back into the previous one's
  last page; at the ends of the conversation only the status changes;
- Ctrl+End or /end and Ctrl+Home or /top go to the latest reply and to the
  start; Home and End still move the cursor in the text; on the device's
  console Ctrl is read from the key events (CtrlWatch);
- the header says exchange i/n · page j/m, in every language, and fits;
- typed text stays while browsing and can be sent from an earlier reply, and
  the new answer then shows itself;
- browsing changes neither the model's context nor the history file, and a
  continued saved conversation brings back only its own context;
- a restart (a new process) brings back the whole conversation where it was
  being read, and a power on with "start with the last conversation" opens
  it on the latest reply; History opens a conversation where it was last
  read, else on its latest exchange;
- a long conversation is read an exchange at a time, never whole;
- exchanges that were not saved (saving off) still show, from RAM only.
No hardware, no ollama.
    python3 tests/timeline_test.py   (exit code 1 on any failure)"""
import copy, json, os, pty, subprocess, sys, tempfile, threading, time, traceback, _thread  # noqa: F401

TESTS = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-tl-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)
import requests  # noqa: E402
import assistant, history, models, settings  # noqa: E402,F401
from PIL import Image, ImageDraw  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail if not ok else ""), flush=True)
    if not ok:
        fails.append(name)


master, slave = pty.openpty()
os.dup2(slave, 0)

# ---- the stand-in model ---------------------------------------------------------------
LONG = "\n\n".join("Paragraph %d about rivers, which carry water from the hills down to the "
                   "sea over many years." % i for i in range(1, 25))
REQS = []                                        # the chat messages of every model call


def answer(q):
    if "rivers" in q.lower():
        return LONG
    if "boat" in q.lower():
        return "Boats float on water. Which boat do you mean?"
    return "Answer about %s." % q.rstrip("?")


class Resp:
    status_code = 200

    def __init__(self, d):
        self._d = d

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def fake_post(url, *a, json=None, **k):
    if url.endswith("/api/chat"):
        msgs = [m["content"] for m in json["messages"]]
        REQS.append(msgs)
        return Resp({"message": {"content": answer(msgs[-1])}})
    return Resp({"response": "GENERAL"})


def no_network(*a, **k):
    raise requests.ConnectionError("no ollama in this test")


requests.post, requests.get, requests.delete = fake_post, no_network, no_network
MI = models.ModelInfo
INSTALLED = [MI("llama3.2:3b", 2019393189, "llama", "3.2B", "Q4_K_M", 131072, ("completion",), True, loaded=True)]
models.discover = lambda: list(INSTALLED)
models.may_not_fit = lambda m, rows=(): False

import noah_ui as ui  # noqa: E402

models._state.update(active="llama3.2:3b", resolved=True)
settings.put("language", "en")
EPD = ui.EPD
probe = ImageDraw.Draw(Image.new("L", (8, 8)))

# saved before Noah starts: a short trip (3 exchanges) and a long one (150)
LONG_ID = None
for i in range(150):
    LONG_ID = ui.HISTORY.add_exchange(LONG_ID, "Long question %d" % i, "Long answer %d." % i, "",
                                      user_en="Long question %d" % i, reply_en="Long answer %d." % i)
OLD_ID = None
for i in range(3):
    q = "Which town?" if i == 2 else ""
    OLD_ID = ui.HISTORY.add_exchange(OLD_ID, "Old trip question %d" % i, "Old trip answer %d. %s" % (i, q), q,
                                     user_en="Old trip question %d" % i, reply_en="Old trip answer %d." % i,
                                     question_en=q, model="llama3.2:3b")

# ---- 1. the parts ---------------------------------------------------------------------
# keys: Ctrl with Home and End as terminals send it; the plain keys stay
for seq, want in (("\x1b[1;5H", ["CTRL_HOME"]), ("\x1b[1;5F", ["CTRL_END"]), ("\x1b[1;5~", ["CTRL_HOME"]),
                  ("\x1b[4;5~", ["CTRL_END"]), ("\x1b[7^", ["CTRL_HOME"]), ("\x1b[8^", ["CTRL_END"]),
                  ("\x1b[H", ["HOME"]), ("\x1b[F", ["END"]), ("\x1b[1~", ["HOME"]), ("\x1b[4~", ["END"]),
                  ("\x1b[1;2H", ["HOME"]), ("\x1b[1;3F", ["END"]), ("\x1b[1;5A", ["UP"]), ("\x1b[5^", []),
                  ("a\x1b[1;5Hb", ["a", "CTRL_HOME", "b"])):
    check("keys:%r" % seq, ui.keys(seq) == want, "(%r)" % ui.keys(seq))

# the history file: one exchange at a time
st = history.HistoryStore(os.path.join(WORK, "h2.db"))
c = st.add_exchange(None, "q0", "r0", "", model="m1")
st.add_exchange(c, "q1", "r1", "Which?", model="m2")
st.add_exchange(c, "q2", "r2", model="m1")
sqls = []
st._db.set_trace_callback(sqls.append)
pair = st.exchange(c, 1)
st._db.set_trace_callback(None)
check("store-exchange-count", st.exchange_count(c) == 3 and st.exchange_count("nope") == 0)
check("store-exchange-pair", pair is not None and (pair[0].text, pair[1].text, pair[1].question, pair[0].seq)
      == ("q1", "r1", "Which?", 2), "(%r)" % (pair,))
check("store-exchange-reads-two-rows", len(sqls) == 1 and "seq IN" in sqls[0], "(%r)" % sqls)
check("store-exchange-outside", st.exchange(c, 3) is None and st.exchange(c, -1) is None and st.exchange("x", 0) is None)
check("store-models-in-order", st.models(c) == ["m1", "m2"], "(%r)" % st.models(c))
st.close()

# the console's Ctrl: noted from the key events, taken by the Home or End that follows
w = ui.CtrlWatch()
check("ctrl-off-says-no", w.held("END") is False)
w.active = True
for ev in ((29, 1), (107, 1), (29, 0), (107, 1)):
    w.note("kbd", *ev)
check("ctrl-end-with-ctrl", w.held("END") is True)
check("ctrl-end-without-ctrl", w.held("END") is False)
check("ctrl-nothing-noted", w.held("HOME") is False)
w.note("kbd", 97, 1)
w.note("kbd", 102, 2)                            # right Ctrl, a Home key repeat
check("ctrl-right-ctrl-and-repeat", w.held("HOME") is True)
w.note("kbd", 97, 0)
w.note("kbd", 102, 1)
w.clear()
check("ctrl-cleared-with-the-keys", w.held("HOME") is False)
w._notes.append(("HOME", True, time.monotonic() - 60))
check("ctrl-old-note-ignored", w.held("HOME") is False)
LISTING = ('I: Bus=0019\nN: Name="gpio-keys"\nH: Handlers=kbd event0 \nB: EV=3\n\n'
           'N: Name="NVIDIA HDMI/DP,pcm=3"\nH: Handlers=event1 \nB: EV=21\n\n'
           'N: Name="WirelessKeyboard 1"\nH: Handlers=sysrq kbd leds event5 \nB: EV=120013\n')
check("ctrl-finds-keyboards", w.keyboards(LISTING) == ["/dev/input/event0", "/dev/input/event5"])
check("ctrl-only-on-the-console", ui.CTRL.start() is False and not ui.CTRL.active)   # (a pty here)

# a timeline on its own
v = ui.View.timeline([ui.Exchange("a", LONG), ui.Exchange("b", "Short.", "Which one?"), ui.Exchange("c", LONG, "Why?")])
P = len(v.pages)
check("opens-on-the-latest", (v.n, v.ex, v.page) == (3, 2, 0) and P > 2)
check("back-into-previous-last-page", v.step(-1) and (v.ex, v.page) == (1, 0))
check("back-onto-a-long-reply's-last-page", v.step(-1) and v.ex == 0 and v.page == len(v.pages) - 1 > 0)
v.go(0, 0)
check("start-stops", not v.step(-1) and (v.ex, v.page) == (0, 0))
v.go(2, -1)
check("end-stops", not v.step(+1) and (v.ex, v.page) == (2, P - 1))
v.go(99, 99)
check("place-clamped", (v.ex, v.page) == (2, P - 1))
for i in range(3):
    v.go(i, 0)
check("few-laid-out", len(v._laid) <= ui.TIMELINE_KEEP)
v.go(2)
check("latest-question-asks", v.asks() and v.qlines)
v.go(1)
check("earlier-question-asked", not v.asks() and v.qlines and v.question == "Which one?")
v2 = ui.View.timeline([ui.Exchange("a", "A.", "Q1?"), ui.Exchange("b", "B.", "Q2?")], pending=False)
check("answered-latest-question-hidden", not v2.qlines and (v2.go(0) or v2.qlines))
check("only-in-ram-no-place-number", v.cid is None and ui.View.timeline(ui._saved("abc", 2)).cid == "abc")
gone = ui.View.timeline([("db", "no-such-conversation", 0)])
check("unreadable-exchange-said", gone.body == str(ui.UNREADABLE) and gone.pages)


def drawn_texts(fn):
    out = []
    real = ImageDraw.ImageDraw.text

    def text(self, xy, s, *a, **k):
        out.append(str(s))
        return real(self, xy, s, *a, **k)
    ImageDraw.ImageDraw.text = text
    try:
        fn()
    finally:
        ImageDraw.ImageDraw.text = real
    return out


# where you are, in every language (2026-12-10): ◀ Reply 1/3 ▶ at the top right, Page 2/4 above the
# box; side by side when it fits, else the first language
WANT = {"en": ("Reply 1/3", "Page 2/%d"), "sq": ("Përgjigjja 1/3", "Faqja 2/%d"),
        "both": ("Përgjigjja · Reply 1/3", "Faqja · Page 2/%d")}
for lang in ("en", "sq", "both"):
    settings.put("language", lang)
    ui.relayout()
    v.layout()
    v.go(0, 1)
    P = len(v.pages)
    a, pg = WANT[lang]
    check("reply-words:%s" % lang, ui.t("chat.exchange_of", i=1, n=3) == a, "(%r)" % ui.t("chat.exchange_of", i=1, n=3))
    check("page-words:%s" % lang, ui.t("chat.page_of", p=2, pages=P) == pg % P)
    narrow = ui._fits(probe, "chat.exchange_of", 200, i=1, n=3)
    check("reply-narrow-first-language:%s" % lang, narrow == ui.t("chat.exchange_of", first=True, i=1, n=3), "(%r)" % narrow)
    ui.view = v
    v.go(0, 1)
    texts = drawn_texts(lambda: ui.screen_image("draft"))
    # the conversation screen (2026-12-10): the reply at the top (◀ Reply 1/3 ▶), the page above the box
    check("chat-header-drawn:%s" % lang, any(ui.t("chat.exchange_of", first=f, i=1, n=3) in texts for f in (False, True))
          and "◁" in texts and "▶" in texts, "(%r)" % texts[:5])
    check("chat-page-drawn:%s" % lang, any(ui.t("chat.page_of", first=f, p=2, pages=P) in texts for f in (False, True)),
          "(%r)" % texts[:8])
    check("chat-last-page-says-back:%s" % lang, (v.go(0, -1) or True) and any(
          s.startswith("▲") and "▼" not in s for s in drawn_texts(lambda: ui.screen_image(""))))
    v.go(1, 0)
    check("chat-earlier-question-asked:%s" % lang, ui.t("chat.noah_asked") in drawn_texts(lambda: ui.screen_image("")))
    check("chat-earlier-prompt:%s" % lang, ui.prompt_status().key == "prompt.earlier")
    hv = ui.HistoryView(ui.HISTORY.get(OLD_ID))
    ui.view = hv
    texts = drawn_texts(lambda: ui.screen_image(""))
    check("read-header-drawn:%s" % lang, any(ui.t("chat.exchange_of", first=f, i=hv.ex + 1, n=hv.n) in texts
          for f in (False, True)) and hv.info.title in texts, "(%r)" % texts[:5])
    check("read-no-keys-at-the-bottom:%s" % lang, not any(s.startswith(("↑", "Ctrl+R", "BACKSPACE")) or "ENTER" in s
          for s in texts), "(%r)" % texts[-6:])
settings.put("language", "en")
ui.relayout()
ui.view = None
ui._positions.clear()

# ---- 2. the real loop -----------------------------------------------------------------
_shown, _status = [None], [None]
_input_image = ui.input_image


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    return _input_image(buf, *a, **k)


ui.input_image = input_image
idle = threading.Event()
_read_bytes = ui.read_bytes


def read_bytes(timeout):
    data = _read_bytes(timeout)
    if data:
        idle.clear()
    elif timeout >= 0.3:                         # the loop waited for keys and none came
        idle.set()
    return data


ui.read_bytes = read_bytes
import tty  # noqa: E402
tty.setcbreak(0)                                 # as main() sets it: keys arrive one by one
SEQ = {"ENTER": "\r", "ESC": "\x1b", "BS": "\x7f", "UP": "\x1b[A", "DOWN": "\x1b[B", "LEFT": "\x1b[D", "RIGHT": "\x1b[C",
       "HOME": "\x1b[H", "END": "\x1b[F", "PGUP": "\x1b[5~", "PGDN": "\x1b[6~", "CTRL_HOME": "\x1b[1;5H",
       "CTRL_END": "\x1b[1;5F", "HISTORY": "\x08", "NEW": "\x0e", "CLEAR": "\x15"}


def write(s):
    idle.clear()
    os.write(master, s.encode())
    sync()


def sync(timeout=30):
    time.sleep(0.05)
    idle.clear()
    idle.wait(timeout)


def until(pred, timeout=4.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(0.05)
    return False


def ask(q, n):
    write(q + "\r")
    ok = until(lambda: isinstance(ui.view, ui.View) and ui.view.n == n and ui.view.user == q, 20)
    sync()
    return ok


def redraws(n0):
    """Whole-screen drawings since n0 (status strips are smaller)."""
    return [e for e in EPD.log[n0:] if e[4] > ui.INPUT_H]


def at(v, ex, page):
    return (v.ex, v.page) == (ex, page)


def said(key):
    return getattr(_status[0], "key", None) == key


def restart(state=None, resume=False):
    """A new Noah process: the session of this boot brought back (or, after a
    power on, the last conversation). Returns what its screen shows."""
    env = dict(os.environ, NOAH_SETTINGS=os.path.join(tempfile.mkdtemp(), "settings.json"))
    if state is not None:
        env["NOAH_SESSION_FILE"] = os.path.join(tempfile.mkdtemp(), "session.json")
        json.dump(state, open(env["NOAH_SESSION_FILE"], "w"))
    script = r"""
import json, sys
sys.path.insert(0, %r)
import stubs
import models, settings
import noah_ui as ui
models.discover = lambda: [models.ModelInfo("llama3.2:3b", 2019393189, "llama", "3.2B", "Q4_K_M", 131072,
                                            ("completion",), True, loaded=True)]
models._state.update(active="llama3.2:3b", resolved=True)
if %r:
    settings.put("startup", "resume")
    r = ui.resume_last()
else:
    r = ui.restore_session()
    ui.session_restored_ok()
v = ui.view
print(json.dumps({"restored": r is not None, "screen": type(v).__name__, "n": getattr(v, "n", None),
                  "at": [getattr(v, "ex", None), getattr(v, "page", None)], "cid": getattr(v, "cid", None),
                  "hid": ui.CONV.history_id, "turns": len(ui.CONV.turns), "user": getattr(v, "user", None)}))
""" % (TESTS, resume)
    out = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120)
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(out.stdout[-800:], out.stderr[-1500:], flush=True)
        return {}


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        sync()
        # 2a. three exchanges, the first of several pages, stay on one screen in order
        check("first-answer", ask("Tell me about rivers", 1))
        v = ui.view
        P = len(v.pages)
        check("first-answer-several-pages", P > 2, "(%d)" % P)
        check("second-answer-same-screen", ask("What about a boat", 2) and ui.view is v and at(v, 1, 0))
        check("open-question-asks", v.asks() and ui.prompt_status().key == "prompt.reply")
        check("third-answer", ask("And the sea", 3) and ui.view is v and at(v, 2, 0))
        hid = ui.CONV.history_id
        check("one-saved-conversation", hid and ui.HISTORY.exchange_count(hid) == 3 and v.cid == hid
              and all(isinstance(it, tuple) for it in v.items))
        check("in-order", [ui._read_exchange(it).user for it in v.items]
              == ["Tell me about rivers", "What about a boat", "And the sea"])
        check("controls-show-ends", {"ctl.pages", "ctl.ends"} <= {c.label for c in ui.controls_for()})
        # 2b. paging through the whole conversation; at its ends only the status changes
        n0 = len(EPD.log)
        write(SEQ["ENTER"])                      # empty box at the end of the latest reply
        check("end-status-only", said("chat.at_latest") and not redraws(n0) and at(v, 2, 0), "(%r)" % EPD.log[n0:])
        n0 = len(EPD.log)
        write(SEQ["BS"])
        check("backspace-into-previous-exchange", at(v, 1, 0) and len(redraws(n0)) == 1, "(%r)" % EPD.log[n0:])
        write(SEQ["BS"])
        check("back-onto-last-page-of-long-reply", at(v, 0, P - 1), "(%d %d)" % (v.ex, v.page))
        write(SEQ["PGUP"])
        check("pgup-within-reply", at(v, 0, P - 2))
        write(SEQ["CTRL_HOME"])
        check("ctrl-home-start", at(v, 0, 0))
        n0 = len(EPD.log)
        write(SEQ["CTRL_HOME"])
        check("ctrl-home-again-status-only", said("chat.at_first") and not redraws(n0))
        n0 = len(EPD.log)
        write(SEQ["UP"])
        check("start-status-only", said("chat.at_first") and not redraws(n0) and at(v, 0, 0))
        for _ in range(P - 1):
            write(SEQ["PGDN"])
        check("pgdn-through-long-reply", at(v, 0, P - 1))
        n0 = len(EPD.log)
        write(SEQ["PGDN"])
        check("pgdn-into-next-exchange", at(v, 1, 0) and len(redraws(n0)) == 1)
        write(SEQ["ENTER"])
        check("enter-into-next-exchange", at(v, 2, 0))
        write(SEQ["BS"])
        write(SEQ["DOWN"])
        check("up-down-cross-too", at(v, 2, 0))
        # 2c. Home and End edit the text; typed text stays while browsing
        write("abc")
        until(lambda: _shown[0] == "abc")
        write(SEQ["HOME"])
        write("X")
        until(lambda: _shown[0] == "Xabc")
        write(SEQ["END"])
        write("Y")
        check("home-end-edit-the-text", until(lambda: _shown[0] == "XabcY") and at(v, 2, 0), "(%r)" % _shown[0])
        write(SEQ["PGUP"])
        check("draft-stays-page", at(v, 1, 0) and _shown[0] == "XabcY")
        write(SEQ["CTRL_HOME"])
        check("draft-stays-ctrl-home", at(v, 0, 0) and _shown[0] == "XabcY")
        write(SEQ["CTRL_END"])
        check("draft-stays-ctrl-end", at(v, 2, 0) and _shown[0] == "XabcY")
        write(SEQ["LEFT"])
        write("Z")
        check("cursor-stays", until(lambda: _shown[0] == "XabcZY"), "(%r)" % _shown[0])
        write(SEQ["CLEAR"])
        write("/top\r")
        check("typed-top", at(v, 0, 0) and _shown[0] == "")
        write("/end\r")
        check("typed-end", at(v, 2, 0) and _shown[0] == "")
        # the keyboard without F keys (2026-12-06): with the box empty ← → go a
        # reply back and on, Home and End (Fn+← →) to the start and the latest
        n0 = len(EPD.log)
        write(SEQ["RIGHT"])
        check("right-at-latest-status-only", said("chat.at_latest") and not redraws(n0) and at(v, 2, 0))
        write(SEQ["LEFT"])
        check("left-previous-reply", at(v, 1, 0) and len(redraws(n0)) == 1, "(%r)" % EPD.log[n0:])
        write(SEQ["LEFT"])
        check("left-previous-reply-first-page", at(v, 0, 0))
        write(SEQ["PGDN"])
        write(SEQ["LEFT"])
        check("left-at-first-reply-goes-to-its-start", at(v, 0, 0))
        n0 = len(EPD.log)
        write(SEQ["LEFT"])
        check("left-at-start-status-only", said("chat.at_first") and not redraws(n0))
        write(SEQ["RIGHT"])
        check("right-next-reply", at(v, 1, 0))
        write(SEQ["END"])
        check("end-empty-box-latest", at(v, 2, 0) and _shown[0] == "")
        write(SEQ["HOME"])
        check("home-empty-box-start", at(v, 0, 0) and _shown[0] == "")
        write("ab")
        until(lambda: _shown[0] == "ab")
        write(SEQ["LEFT"])
        write(SEQ["END"])
        write("c")
        check("with-text-arrows-and-end-edit", until(lambda: _shown[0] == "abc") and at(v, 0, 0), "(%r)" % _shown[0])
        write(SEQ["CLEAR"])
        write(SEQ["END"])
        # 2d. browsing changes nothing but the screen; a message sent from an
        # earlier reply continues from the latest one, and its answer shows
        write(SEQ["CTRL_HOME"])
        turns, pend = copy.deepcopy(ui.CONV.turns), ui.CONV.pending()
        saved = [(m.seq, m.text) for m in ui.HISTORY.messages(hid)]
        for k in ("PGDN", "PGDN", "BS", "CTRL_END", "CTRL_HOME"):
            write(SEQ[k])
        check("browsing-keeps-context", ui.CONV.turns == turns and ui.CONV.history_id == hid
              and ui.CONV.pending() == pend)
        check("browsing-keeps-history", [(m.seq, m.text) for m in ui.HISTORY.messages(hid)] == saved)
        check("earlier-reply-says-so", at(v, 0, 0) and ui.prompt_status().key == "prompt.earlier")
        r0 = len(REQS)
        check("sent-from-earlier-reply", ask("Is the sea salty", 4))
        req = REQS[r0] if len(REQS) > r0 else []
        idx = [next((i for i, s in enumerate(req) if s == t_["user_en"]), -1) for t_ in turns]
        check("context-is-the-latest", -1 not in idx and idx == sorted(idx) and req[-1] == "Is the sea salty"
              and req[idx[-1] + 1] == turns[-1]["reply_en"], "(%r %r)" % (idx, req[-3:]))
        check("new-answer-shows-itself", ui.view is v and at(v, 3, 0) and v.n == 4)
        # 2e. a restart brings the whole conversation back where it was read
        write(SEQ["CTRL_HOME"])
        write(SEQ["PGDN"])
        check("place-reading", at(v, 0, 1))
        state = {}
        until(lambda: state.update(json.load(open(ui.SESSION_FILE))) or state.get("page") == 1)
        check("session-keeps-place", state.get("conversation") == hid and state.get("exchange") == 0
              and state.get("page") == 1, "(%r)" % state)
        got = restart(state)
        check("restart-whole-conversation", got.get("restored") and got.get("screen") == "View" and got.get("n") == 4
              and got.get("cid") == hid and got.get("hid") == hid, "(%r)" % got)
        check("restart-where-it-was", got.get("at") == [0, 1], "(%r)" % got)
        got = restart(dict(state, exchange=99))
        check("restart-unknown-place-latest", got.get("at") == [3, 0] and got.get("user") == "Is the sea salty", "(%r)" % got)
        got = restart(resume=True)
        check("power-on-resume-latest", got.get("restored") and got.get("n") == 4 and got.get("at") == [3, 0]
              and got.get("cid") == hid, "(%r)" % got)
        # 2f. History opens a conversation where it was last read, else on its latest exchange
        write(SEQ["HISTORY"])
        until(lambda: isinstance(ui.view, ui.HistoryList))
        write("1\r")
        hv = ui.view
        check("read-opens-where-left", isinstance(hv, ui.HistoryView) and hv.id == hid and hv.n == 4 and at(hv, 0, 1),
              "(%s %r)" % (type(hv).__name__, getattr(hv, "ex", None)))
        check("read-header", ui.t("chat.exchange_of", i=hv.ex + 1, n=hv.n) == "Reply 1/4" and hv.page == 1)
        write(SEQ["CTRL_END"])
        check("read-ctrl-end", at(hv, 3, 0))
        write(SEQ["UP"])
        check("read-up-into-previous", at(hv, 2, 0))
        write(SEQ["ENTER"])
        check("read-enter-into-next", at(hv, 3, 0))
        write(SEQ["LEFT"])
        check("read-left-previous-reply", at(hv, 2, 0))
        write(SEQ["RIGHT"])
        check("read-right-next-reply", at(hv, 3, 0))
        write(SEQ["BS"])                         # Backspace, the box empty: back to the list
        check("read-backspace-back-to-list", isinstance(ui.view, ui.HistoryList), "(%s)" % type(ui.view).__name__)
        write("1\r")
        check("read-reopens-where-left", isinstance(ui.view, ui.HistoryView) and at(ui.view, 3, 0))
        rows = [r.id for r in ui.HISTORY.list_recent()]
        write(SEQ["BS"])                         # (Esc would go home, past the list)
        write("%d\r" % (rows.index(OLD_ID) + 1))
        hv = ui.view
        check("read-new-one-opens-latest", isinstance(hv, ui.HistoryView) and hv.id == OLD_ID and hv.n == 3
              and at(hv, 2, 0))
        # 2g. continued from an earlier exchange: the whole conversation, its own context
        write(SEQ["CTRL_HOME"])
        r0 = len(REQS)
        check("continued", ask("One more trip question", 4))
        v2 = ui.view
        req = REQS[r0] if len(REQS) > r0 else []
        check("continued-whole-conversation", v2.cid == OLD_ID and at(v2, 3, 0)
              and [ui._read_exchange(it).user for it in v2.items][:3] == ["Old trip question %d" % i for i in range(3)])
        others = ("Tell me about rivers", "What about a boat", "And the sea", "Is the sea salty")
        check("continued-own-context", "Old trip question 2" in req and not any(s in others for s in req),
              "(%r)" % req)
        # 2h. a long conversation is read an exchange at a time
        reads, whole = [], []
        real_x, real_m = ui.HISTORY.exchange, ui.HISTORY.messages
        ui.HISTORY.exchange = lambda c, i: (reads.append(i), real_x(c, i))[1]
        ui.HISTORY.messages = lambda c: (whole.append(c), real_m(c))[1]
        try:
            write(SEQ["HISTORY"])
            rows = [r.id for r in ui.HISTORY.list_recent()]
            write("%d\r" % (rows.index(LONG_ID) + 1))
            hv = ui.view
            check("long-opens-on-latest-one-read", isinstance(hv, ui.HistoryView) and hv.n == 150 and at(hv, 149, 0)
                  and reads == [149] and not whole, "(%r %r)" % (reads[:6], whole))
            write(SEQ["CTRL_HOME"])
            for _ in range(3):
                write(SEQ["ENTER"])
            check("long-reads-what-is-shown", at(hv, 3, 0) and reads == [149, 0, 1, 2, 3] and not whole
                  and len(hv._laid) <= ui.TIMELINE_KEEP, "(%r)" % reads)
        finally:
            ui.HISTORY.exchange, ui.HISTORY.messages = real_x, real_m
        write(SEQ["ESC"])                        # History: Esc goes back to the conversation
        check("esc-history-to-the-conversation", ui.view is v2, "(%s)" % type(ui.view).__name__)
        # 2i. saving off: the exchanges still show, from RAM, and nothing is written
        settings.put("save_history", False)
        ui.apply_saving()
        write(SEQ["NEW"])
        count = len(ui.HISTORY.list_recent())
        ask("First unsaved question", 1)
        ask("Second unsaved question", 2)
        v3 = ui.view
        check("unsaved-shown", isinstance(v3, ui.View) and v3.n == 2 and all(isinstance(it, ui.Exchange) for it in v3.items)
              and v3.cid is None and len(ui.HISTORY.list_recent()) == count)
        write(SEQ["BS"])
        check("unsaved-browse", at(v3, 0, 0) and v3.user == "First unsaved question")
        # 2j. the device's console: Ctrl comes from the key events
        ui.CTRL.active = True
        try:
            for ev in ((29, 1), (107, 1), (29, 0)):
                ui.CTRL.note("kbd", *ev)
            write("\x1b[4~")                     # the bytes of End, Ctrl held
            check("console-ctrl-end", at(v3, 1, 0))
            write("hi")
            until(lambda: _shown[0] == "hi")
            ui.CTRL.note("kbd", 102, 1)          # Home, without Ctrl
            write("\x1b[1~")
            write("X")
            check("console-home-moves-cursor", until(lambda: _shown[0] == "Xhi") and at(v3, 1, 0), "(%r)" % _shown[0])
        finally:
            ui.CTRL.active = False
        settings.put("save_history", True)
        ui.apply_saving()
    except Exception:
        traceback.print_exc()
        check("driver", False)
    finally:
        _thread.interrupt_main()


threading.Thread(target=driver, daemon=True).start()
try:
    ui.main()
except KeyboardInterrupt:
    pass
print("\n%s" % ("ALL PASS" if not fails else "%d FAILED: %s" % (len(fails), ", ".join(fails[:20]))), flush=True)
sys.exit(1 if fails else 0)
