"""Keyboard shortcuts and navigation through the real UI loop, with a
pseudo-terminal keyboard, the fake panel and a fake model (no hardware, no
ollama), plus restoring the session after a restart in separate processes.
    python3 tests/keyboard_test.py   (exit code 1 on any failure)"""
import json, os, pty, subprocess, sys, tempfile, threading, time, traceback, _thread

TESTS = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-kb-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


# The child script: the real noah_ui main loop on a pty, a fake model, and a
# driver that writes JSON results. Used for the restart checks below.
CHILD = r"""
import json, os, pty, sys, threading, time, _thread
sys.path.insert(0, __TESTS__)
master, slave = pty.openpty(); os.dup2(slave, 0)
import stubs, assistant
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
import noah_ui as ui
EPD = ui.EPD
def settle(q=0.6):
    n, last = len(EPD.log), time.time()
    while time.time() - last < q:
        time.sleep(0.05)
        if len(EPD.log) != n: n, last = len(EPD.log), time.time()
def typ(t):
    for ch in t: os.write(master, ch.encode()); time.sleep(0.01)
def drive():
    while not any(m == ui.MODE_GC16 for m, *_ in EPD.log): time.sleep(0.1)
    settle()
__BODY__
threading.Thread(target=drive, daemon=True).start()
ui.main()
"""


def child(body, env=None):
    lines = body.strip("\n").splitlines()
    code = CHILD.replace("__TESTS__", repr(TESTS)).replace(
        "__BODY__", "\n".join("    " + ln for ln in lines))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=180, env=dict(os.environ, **(env or {})))
    for ln in reversed(out.stdout.splitlines()):
        if ln.startswith("RESULT "):
            return json.loads(ln[7:])
    return {"error": out.stdout[-400:] + out.stderr[-800:]}


import assistant  # noqa: E402

master, slave = pty.openpty()
os.dup2(slave, 0)
LONG = "\n\n".join("Paragraph %d about rivers, which carry water from the hills down to the "
                   "sea over many years." % i for i in range(1, 25))


class Resp:
    status_code = 200

    def __init__(self, d):
        self._d = d

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


FAIL = [False]                                    # the model gives nothing back


def fake_post(url, *a, json=None, **k):
    if url.endswith("/api/chat"):
        q = json["messages"][-1]["content"]
        if FAIL[0]:
            return Resp({"message": {"content": ""}})
        return Resp({"message": {"content": LONG if "rivers" in q else "Answer about %s." % q.rstrip("?")}})
    return Resp({"response": "GENERAL"})


assistant.requests.post = fake_post
import noah_ui as ui  # noqa: E402

EPD = ui.EPD
replied = threading.Event()
_send = ui.send


def send(text):
    replied.clear()
    try:
        return _send(text)
    finally:
        replied.set()


ui.send = send


def settle(quiet=0.6, timeout=60):
    t0, n, last = time.time(), len(EPD.log), time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.05)
        if len(EPD.log) != n:
            n, last = len(EPD.log), time.time()
        elif time.time() - last >= quiet:
            return


def typ(t):
    for ch in t:
        os.write(master, ch.encode())
        time.sleep(0.01)
    time.sleep(0.9)                               # the idle flush draws the letters
    settle(0.4)


def key(seq, wait=0.5):
    os.write(master, seq.encode() if isinstance(seq, str) else seq)
    time.sleep(wait)
    settle()


def ask(q):
    typ(q)
    replied.clear()
    key("\r", 0.3)
    replied.wait(60)
    settle()


_shown = [""]                                     # the text last drawn in the box
_status = [None]                                  # and the status under it
_input_image = ui.input_image


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    return _input_image(buf, *a, **k)


ui.input_image = input_image


def box():
    return _shown[0]


def draft():
    try:
        return json.load(open(os.environ["NOAH_SESSION_FILE"])).get("draft")
    except (OSError, ValueError):
        return None


UP, DOWN, LEFT, HOME, END, DEL = "\x1b[A", "\x1b[B", "\x1b[D", "\x1b[H", "\x1b[F", "\x1b[3~"
PGUP, PGDN, ESC = "\x1b[5~", "\x1b[6~", "\x1b"
F1, F2, CTRL_H, CTRL_N, CTRL_U = "\x1b[[A", "\x1b[[B", "\x08", "\x0e", "\x15"
TAB, CTRL_R, RIGHT = "\t", "\x12", "\x1b[C"
KEYS_BOX = TAB + "7"                              # the menu's last entry: the keys of the screen

# 1. Key parsing: every terminal style of the new keys
cases = {"\x1b[[A": ["F1"], "\x1b[[B": ["F2"], "\x1bOP": ["F1"], "\x1bOQ": ["F2"],
         "\x1b[11~": ["F1"], "\x1b[12~": ["F2"], "\x08": ["HISTORY"], "\x7f": ["BACKSPACE"],
         "\x0e": ["NEW"], "\x15": ["CLEAR"], "\x1b": ["ESC"], "\x1b[3~": ["DEL"],
         "\x1b[A": ["UP"], "\x1b[B": ["DOWN"], "\x1b[5~": ["PGUP"], "\x1b[6~": ["PGDN"],
         "ab\x1b[[Acd": ["a", "b", "F1", "c", "d"], "\x1b[[C": ["F3"], "\x1bOR": ["F3"],
         "\x1b[13~": ["F3"], "\x1b[[D": ["F4"], "\x1bOS": ["F4"], "\x1b[14~": ["F4"],
         "\x1b[[E": ["F5"], "\x1b[15~": ["F5"], "\x03": [], "\t": ["MENU"], "\x12": ["RENAME"],
         "\x1b[C": ["RIGHT"], "\x1b[D": ["LEFT"], "\x1b[29~": ["WIN"]}   # (the ⊞ key, as CtrlWatch posts it)
bad = {k: (ui.keys(k), v) for k, v in cases.items() if ui.keys(k) != v}
check("key-parsing", not bad, "(%r)" % bad)


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        settle()
        # 2. typing and cursor movement are unchanged; Ctrl+U clears
        typ("helo wrld")
        key(LEFT * 3)                             # after the "w"
        typ("o")
        key(LEFT * 4)                             # after "hel"
        typ("l")
        check("typing-and-cursor", draft() == "hello world", "(%r)" % draft())
        key(HOME)
        key(DEL)                                  # Delete with text: the letter
        check("delete-key-in-text", draft() == "ello world", "(%r)" % draft())
        key(CTRL_U)
        check("ctrl-u-clears", draft() == "")
        # 3. an answer of several pages: Up/Down and PgUp/PgDn turn them
        ask("Tell me about rivers")
        n = len(ui.view.pages)
        check("long-answer-pages", isinstance(ui.view, ui.View) and n > 2, "(%d pages)" % n)
        key(DOWN)
        check("down-next-page", ui.view.page == 1)
        key(PGDN)
        check("pgdn-next-page", ui.view.page == 2)
        key(UP)
        key(PGUP)
        check("up-previous-pages", ui.view.page == 0)
        # 4. Tab then 7: the keys box (Help) under the answer; Esc closes it, Tab
        # puts the menu in its place (2026-12-10); the answer and its page stay
        chat = ui.view
        key(DOWN)
        key(KEYS_BOX)
        check("keys-box", ui._controls["open"] and ui.view is chat and chat.page == 1)
        key(ESC)
        check("esc-closes-controls", not ui._controls["open"] and ui.view is chat and chat.page == 1)
        key(KEYS_BOX)
        key(TAB)
        check("tab-puts-the-menu-in-its-place", not ui._controls["open"] and ui._menu["open"] and ui.view is chat)
        key(TAB)
        check("tab-again-closes-the-menu", not ui._controls["open"] and not ui._menu["open"] and ui.view is chat)
        key(UP)
        # 5. Ctrl+H sets the draft aside; Esc brings it back
        typ("a draft to keep")
        key(CTRL_H)
        check("ctrl-h-history", isinstance(ui.view, ui.HistoryList))
        check("draft-in-history-kept-for-restart", draft() == "a draft to keep", "(%r)" % draft())
        key(KEYS_BOX)
        check("keys-box-in-history", ui._controls["open"] and isinstance(ui.view, ui.HistoryList)
              and "ctl.open" in [c.label for c in ui.controls_for()])
        key(ESC)                                  # one Esc: box closed, back on the main page
        check("esc-back-restores-draft", ui.view is chat and draft() == "a draft to keep"
              and not ui._controls["open"], "(%r)" % draft())
        key(CTRL_U)
        # 6. more conversations, then the list with the arrows
        key(CTRL_N)
        check("ctrl-n-new", ui.view is None and ui.CONV.history_id is None)
        ask("What is a lake?")
        key(CTRL_N)
        ask("What is a sea?")
        sea_id = ui.CONV.history_id
        key(CTRL_H)
        rows = [r.title for r in ui.view.rows]
        check("list-newest-first", rows[:3] == ["What is a sea?", "What is a lake?", "Tell me about rivers"],
              "(%r)" % rows)
        n0 = len(EPD.log)
        check("first-row-selected", ui.view.sel == 0)
        key(DOWN)
        new = EPD.log[n0:]
        check("down-moves-highlight", ui.view.sel == 1)
        check("highlight-refresh-small", new and all(h <= 2 * ui.HIST_ROW_H + 20 for m, x, y, w, h in new),
              "(%r)" % [(y, h) for m, x, y, w, h in new])
        key(UP)
        check("up-moves-highlight", ui.view.sel == 0)
        key(DOWN)
        key("\r")                                 # ENTER opens the highlight
        check("enter-opens-highlight", isinstance(ui.view, ui.HistoryView)
              and ui.view.info.title == "What is a lake?")
        key("\x7f")                               # Backspace: one screen back, the highlight kept
        check("backspace-back-keeps-highlight", isinstance(ui.view, ui.HistoryList) and ui.view.sel == 1)
        # 7. Ctrl+R: the rename command with the current name, ready to edit
        key(CTRL_R)
        check("ctrl-r-prefills", box() == "/r 2 What is a lake?", "(%r)" % box())
        key(END)
        typ(" today")
        key("\r")
        check("ctrl-r-renames", ui.HISTORY.list_recent()[1].title == "What is a lake? today")
        # 8. Delete with an empty box: asks first; Esc keeps it, po deletes it
        key(DOWN)                                 # highlight row 3 (rivers)
        key(DEL)
        check("delete-asks", ui._hist["confirm"] is not None)
        key(ESC)
        check("esc-cancels-delete", ui._hist["confirm"] is None and len(ui.HISTORY.list_recent()) == 3)
        key(DEL)
        typ("po")
        key("\r")
        titles = [r.title for r in ui.HISTORY.list_recent()]
        check("delete-confirmed", titles == ["What is a sea?", "What is a lake? today"], "(%r)" % titles)
        # 9. Esc: from History home to the conversation that was open; there Ctrl+R
        # says where it works, in the status strip only
        key(ESC)
        check("esc-history-to-the-conversation", isinstance(ui.view, ui.View)
              and ui.view.user == "What is a sea?", "(%r)" % getattr(ui.view, "user", None))
        n0 = len(EPD.log)
        key(CTRL_R)
        check("ctrl-r-elsewhere-hint", all(y >= ui.INPUT_Y for m, x, y, w, h in EPD.log[n0:]))
        # 10. the left and right arrows turn list pages, and the selection goes along;
        # Space is only a space; Backspace on the empty box goes back
        for i in range(12):
            ui.HISTORY.add_exchange(None, "filler conversation %d" % i, "r")
        key(CTRL_H)
        key(RIGHT)
        check("right-next-list-page", ui.view.page == 1 and ui.view.sel == ui.view.per_page and box() == "")
        key(LEFT)
        check("left-previous-list-page", ui.view.page == 0 and ui.view.sel == 0)
        key(" ")
        check("space-is-typed", isinstance(ui.view, ui.HistoryList) and ui.view.page == 0 and box() == " ",
              "(%r)" % box())
        key("\x7f")
        check("backspace-erases-first", isinstance(ui.view, ui.HistoryList) and box() == "")
        key("\x7f")
        check("backspace-empty-box-goes-back", not isinstance(ui.view, (ui.HistoryList, ui.HistoryView)),
              "(%s)" % type(ui.view).__name__)
        # 11. the character count shows while typing, refreshes stay small
        n0 = len(EPD.log)
        for ch in "count these characters please":   # a typing burst
            os.write(master, ch.encode())
            time.sleep(0.05)
        burst = [(w * h) for m, x, y, w, h in EPD.log[n0:] if y >= ui.INPUT_Y]
        time.sleep(1.2)                           # the pause
        settle(0.4)
        after = [(w * h) for m, x, y, w, h in EPD.log[n0:] if y >= ui.INPUT_Y][len(burst):]
        zone = ui.W * ui.INPUT_H
        check("typing-refresh-small", burst and max(burst) < 0.12 * zone,
              "(%d refreshes while typing, largest %.1f%% of the input zone)"
              % (len(burst), 100.0 * max(burst or [0]) / zone))
        check("count-updates-at-pause", len(after) == 1 and ui._count_shown[0] == len("count these characters please"),
              "(%d refresh after the pause, count %d)" % (len(after), ui._count_shown[0]))
        key(CTRL_U)
        # 12. audit: with the controls box open over History, a number + ENTER
        # opens that conversation (it is not sent to the model as a message)
        key(CTRL_H)
        key(KEYS_BOX)
        sent = sum(r.message_count for r in ui.HISTORY.list_recent())
        typ("2")
        key("\r")
        check("controls-over-history-number-opens", isinstance(ui.view, ui.HistoryView)
              and sum(r.message_count for r in ui.HISTORY.list_recent()) == sent,
              "(%s)" % type(ui.view).__name__)
        check("controls-follow-the-screen", ui._controls["open"]
              and "ctl.continue" in [c.label for c in ui.controls_for()])
        key(TAB)
        # 13. audit: continuing a saved conversation that gets no reply leaves
        # the conversation in progress as it was (it used to switch silently)
        opened = getattr(ui.view, "id", None)
        FAIL[0] = True
        typ("continue this one")
        replied.clear()
        key("\r", 0.3)
        replied.wait(60)
        settle()
        FAIL[0] = False
        check("failed-continue-error-shown", isinstance(ui.view, ui.HistoryView)
              and box() == "continue this one", "(%s, %r)" % (type(ui.view).__name__, box()))
        check("failed-continue-saved-nothing", opened and len(ui.HISTORY.messages(opened)) == 2)
        key(CTRL_U)
        key(ESC)
        key(ESC)
        check("failed-continue-keeps-context", ui.CONV.history_id == sea_id
              and getattr(ui.view, "user", None) == "What is a sea?",
              "(%r)" % getattr(ui.view, "user", None))
        ask("And how deep is it?")                 # still the sea conversation
        check("failed-continue-next-message-same", len(ui.HISTORY.messages(sea_id)) == 4
              and len(ui.HISTORY.messages(opened)) == 2)
        # 14. audit: /h typed while the keys box is open; Esc comes back here
        key(KEYS_BOX)
        typ("/h")
        key("\r")
        check("controls-then-typed-h-list", isinstance(ui.view, ui.HistoryList) and ui._controls["open"])
        key(ESC)
        check("controls-then-typed-h-back", getattr(ui.view, "user", None) == "And how deep is it?"
              and not ui._controls["open"], "(%r)" % getattr(ui.view, "user", None))
        # 15. a failed save is said on the screen, not only in the log
        def broken(*a, **k):
            raise ui.history.HistoryError("database or disk is full")
        ui.HISTORY.add_exchange = broken
        ask("What is a delta?")
        del ui.HISTORY.add_exchange
        check("failed-save-shown", isinstance(ui.view, ui.View) and _status[0] == ui.NOT_SAVED,
              "(%r)" % _status[0])
        typ("x")
        check("failed-save-status-clears-on-typing", _status[0] != ui.NOT_SAVED)
        key(CTRL_U)
        ask("What is a bay?")
        check("save-works-again", _status[0] != ui.NOT_SAVED
              and ui.HISTORY.messages(ui.CONV.history_id)[-2].text == "What is a bay?")
        # 16. a draft set aside in History comes back after continuing another
        # conversation (it used to be dropped)
        typ("my parked draft")
        key(CTRL_H)
        key(DOWN)
        key(DOWN)                                 # the second row: another conversation
        key("\r")
        other = getattr(ui.view, "id", None)
        check("parked-opened-other", isinstance(ui.view, ui.HistoryView) and other != ui.CONV.history_id)
        ask("Tell me more please")
        check("parked-continued-other", ui.CONV.history_id == other and isinstance(ui.view, ui.View))
        check("parked-draft-back", box() == "my parked draft" and _status[0] == ui.DRAFT_BACK,
              "(%r, %r)" % (box(), _status[0]))
        check("parked-draft-kept-for-restart", draft() == "my parked draft", "(%r)" % draft())
        # 17. and after starting a new conversation from History (Ctrl+N)
        key(CTRL_H)
        check("parked-draft-set-aside-again", isinstance(ui.view, ui.HistoryList) and box() == "")
        key(CTRL_N)
        check("ctrl-n-from-history-gives-draft-back", ui.view is None and ui.CONV.history_id is None
              and box() == "my parked draft" and _status[0] == ui.DRAFT_BACK, "(%r)" % box())
        typ(" now")
        check("draft-back-editable", draft() == "my parked draft now", "(%r)" % draft())
        key(CTRL_U)
        key(CTRL_N)
        check("ctrl-n-empty-box-unchanged", box() == "" and _status[0] != ui.DRAFT_BACK)
    except Exception:
        traceback.print_exc()
        fails.append("driver crashed")
    finally:
        _thread.interrupt_main()


threading.Thread(target=driver, daemon=True).start()
ui.main()

# 12. The character count is drawn (and not when the box is empty)
strip_text = ui.input_image("hello", None, 5)
strip_empty = ui.input_image("", None, 0)
bottom = 8 + 2 * ui.BOX_PAD + ui.LINE
region = (slice(bottom - 16, bottom + 16), slice(ui.W - ui.M - 140, ui.W - ui.M - 30))
check("count-drawn", (strip_text[region] == 0).sum() > (strip_empty[region] == 0).sum() + 50)

# 13. After a crash: the conversation and the draft come back (same boot)
env = {"NOAH_HISTORY_DB": os.path.join(WORK, "restart.db"),
       "NOAH_SESSION_FILE": os.path.join(WORK, "restart-session.json")}
a = child(r"""
typ("How do rivers form?"); os.write(master, b"\r"); time.sleep(1.5); settle()
typ("my unsent draft"); time.sleep(1.5); settle()
print("RESULT " + json.dumps({"id": ui.CONV.history_id}), flush=True); os._exit(9)
""", env)
b = child(r"""
time.sleep(0.5)
st = json.load(open(ui.SESSION_FILE))
print("RESULT " + json.dumps({"id": ui.CONV.history_id, "screen": type(ui.view).__name__,
      "user": getattr(ui.view, "user", None), "draft": st["draft"], "turns": len(ui.CONV.turns)}), flush=True)
_thread.interrupt_main()
""", env)
check("restart-restores-conversation", b.get("id") == a.get("id") and b.get("id")
      and b.get("screen") == "View" and b.get("user") == "How do rivers form?" and b.get("turns") == 1, "(%r)" % b)
check("restart-restores-draft", b.get("draft") == "my unsent draft", "(%r)" % b.get("draft"))

# 13b. A crash while History is open: the draft that was set aside comes back
env_h = {"NOAH_HISTORY_DB": os.path.join(WORK, "restart-h.db"),
         "NOAH_SESSION_FILE": os.path.join(WORK, "restart-h-session.json")}
a = child(r"""
typ("How do lakes form?"); os.write(master, b"\r"); time.sleep(1.5); settle()
typ("draft before history"); time.sleep(1.5); settle()
os.write(master, b"\x08"); time.sleep(1.5); settle()
print("RESULT " + json.dumps({"id": ui.CONV.history_id, "screen": type(ui.view).__name__}), flush=True); os._exit(9)
""", env_h)
b = child(r"""
time.sleep(0.5)
st = json.load(open(ui.SESSION_FILE))
print("RESULT " + json.dumps({"id": ui.CONV.history_id, "draft": st["draft"],
      "screen": type(ui.view).__name__}), flush=True)
_thread.interrupt_main()
""", env_h)
check("restart-in-history-restores-draft", a.get("screen") == "HistoryList" and b.get("id") == a.get("id")
      and b.get("draft") == "draft before history" and b.get("screen") == "View", "(%r %r)" % (a, b))

# 14. Another boot (or power off): fresh, as chosen
sf = env["NOAH_SESSION_FILE"]
st = json.load(open(sf))
st["boot"] = "another-boot"
json.dump(st, open(sf, "w"))
c = child(r"""
time.sleep(0.5)
print("RESULT " + json.dumps({"id": ui.CONV.history_id, "screen": type(ui.view).__name__}), flush=True)
_thread.interrupt_main()
""", env)
check("reboot-starts-fresh", c.get("id") is None and c.get("screen") == "NoneType", "(%r)" % c)

# 15. A restore that crashed Noah is not tried again (no restart loop)
open(sf + ".loading", "w").write("{}")
d = child(r"""
time.sleep(0.5)
print("RESULT " + json.dumps({"id": ui.CONV.history_id, "loading": os.path.exists(ui.SESSION_FILE + ".loading")}), flush=True)
_thread.interrupt_main()
""", env)
check("crashed-restore-not-retried", d.get("id") is None and d.get("loading") is False, "(%r)" % d)

# 16. History off: no session is kept at all
e = child(r"""
typ("private draft"); time.sleep(1.5); settle()
print("RESULT " + json.dumps({"session": os.path.exists(ui.SESSION_FILE)}), flush=True)
_thread.interrupt_main()
""", dict(env, NOAH_HISTORY="0", NOAH_SESSION_FILE=os.path.join(WORK, "off-session.json")))
check("history-off-no-session", e.get("session") is False, "(%r)" % e)

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
