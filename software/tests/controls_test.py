"""The menu (Tab), Esc, and Help, the keys box (the ⊞ key; noah_ui.CONTROLS:
the one list the box draws and the keys follow), on a keyboard without F keys.
The list matches the keys the loop acts on and no text asks for an F key;
every screen shows only its own rows; the box and the menu fit in English,
Albanian and both side by side, without overlapping or being cut, and cover
neither the conversation nor the text box. The ⊞ key from its key events: a
tap alone is Help, ⊞ with another key never is, and the ESC that ⊞ or
Alt with a letter sends is not taken for the Esc key. The USB install asks
before Esc stops it; work that cannot stop drops the keys. Through the real
UI loop on a pseudo-terminal: Tab opens and closes the menu and ⊞ Help with
one partial pass, each in the other's place, the arrows move the menu's
highlight one place at a time, a number or
Enter goes there, and none of it touches the typed text, the conversation or
an answer being written; Esc goes home to the main screen from every screen,
in one drawing, with the text set aside and the text typed, answers a
question no, and does nothing on the main screen; a held Esc, Tab or
Backspace acts once; and every row does what it says on the screen it is
shown on.
Fake panel, model, models, library and USB; no hardware, no ollama.
    python3 tests/controls_test.py   (exit code 1 on any failure)"""
import copy, inspect, os, pty, re, tty, tempfile, threading, time, traceback, types, _thread

TESTS =os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-ctl-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
import stubs  # noqa: E402  (hardware stand-ins, must come first)
import requests  # noqa: E402
import assistant, library, models, modelimport, settings, i18n  # noqa: E402,F401
from PIL import Image, ImageDraw  # noqa: E402
import numpy as np  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail if not ok else ""), flush=True)
    if not ok:
        fails.append(name)


master, slave = pty.openpty()
os.dup2(slave, 0)

# ---- stand-ins: the model, the models, the library, the USB stick -------------------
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


GATE = [None]                                    # an Event: the answer waits for it


def fake_post(url, *a, json=None, **k):
    if url.endswith("/api/chat"):
        if GATE[0] is not None:
            ENTERED.set()
            GATE[0].wait(15)
        q = json["messages"][-1]["content"]
        return Resp({"message": {"content": LONG if "rivers" in q else "Answer about %s." % q.rstrip("?")}})
    return Resp({"response": "GENERAL"})


def no_network(*a, **k):
    raise requests.ConnectionError("no ollama in this test")


ENTERED = threading.Event()
requests.post, requests.get, requests.delete = fake_post, no_network, no_network
MI = models.ModelInfo
INSTALLED = [MI("llama3.2:3b", 2019393189, "llama", "3.2B", "Q4_K_M", 131072, ("completion",), True, loaded=True),
             MI("qwen2.5:0.5b", 397821319, "qwen2", "494M", "Q4_K_M", 32768, ("completion",), True),
             MI("nomic-embed-text:latest", 274302450, "nomic-bert", "137M", "F16", 2048, ("embedding",), False,
                why_not="embedding")]
models.discover = lambda: list(INSTALLED)
models.may_not_fit = lambda m, rows=(): False
L, MP = library, modelimport.Package
DOCS = [L.Document(1, "pump.pdf", 3_400_000, 12, 12, 11, 30, True, "nomic-embed-text", 0, (), ("llama3.2:3b",)),
        L.Document(2, "bread.pdf", 40_000, 1, 1, 1, 1, False, "", 0)]
FOUND = [L.Found(os.path.join(WORK, "a.pdf"), 3_400_000, "USB STICK"), L.Found(os.path.join(WORK, "b.pdf"), 9_000, "Inbox")]
PK = [MP("gguf", "/run/noah-usb/sda1/pocket.gguf", "USB STICK", "pocket:q4", 2_019_000_000, sha256="a" * 64,
         info={"architecture": "llama", "size_label": "3B", "quantization": "Q4_K_M", "context_length": 8192}),
      MP("gguf", "/run/noah-usb/sda1/x.gguf", "USB STICK", "x:q4", 900_000, notes=["no-checksum"])]


class FakeLibrary:
    """Lists two documents; every change is written down and nothing is done."""
    inbox = folder = WORK

    def __init__(self):
        self.calls = []

    def collections(self):
        return []

    def documents(self):
        return list(DOCS)

    def conversation_choice(self, cid):
        return None

    def __getattr__(self, name):
        def change(*a, **k):
            self.calls.append((name, a))
            return True
        return change


library.mount_usb = lambda: []                   # nothing is mounted
library.unmount_usb = lambda points: None
library.scan_sources = lambda folders: list(FOUND)
modelimport.scan = lambda folders: list(PK)
modelimport.installed_names = lambda: set()

import noah_ui as ui  # noqa: E402

FAKE = ui.LIBRARY = FakeLibrary()
models._state.update(active="llama3.2:3b", resolved=True)
settings.put("language", "en")
EPD = ui.EPD
STATE = {n: copy.copy(getattr(ui, n)) for n in ("_hist", "_models", "_lib", "_mimp", "_set", "_info", "_controls",
                                                 "_menu")}

# the calls the rows should lead to; the ones that would install, import or
# change a setting only write themselves down
calls = []
STUB_SETTINGS = [False]


def spy(name, stub=None, when=lambda *a: True):
    real = getattr(ui, name)

    def f(*a, **k):
        calls.append((name, a, type(ui.view).__name__, getattr(ui.CONV, "history_id", None)))
        if stub is not None and when(*a):
            return stub(*a, **k)
        return real(*a, **k)
    setattr(ui, name, f)


_real_import_files = ui.import_files            # (section 3 runs the real one)
for _n in ("send", "turn_page", "list_move", "new_conversation", "rename_prefill", "ask_remove_model",
           "show_model_info", "show_model_usb", "show_import", "show_history", "open_settings", "open_models",
           "open_library", "ask_delete_library_row"):
    spy(_n)
spy("switch_model", lambda row: (None, ""))
spy("_start_install", lambda pkg, name=None, overwrite=False, unchecked=False: (None, ""))
spy("import_files", lambda files: None)
spy("_toggle", lambda row: None)
spy("settings_change", lambda delta: None)
spy("settings_enter", lambda q: (None, ""), when=lambda q: STUB_SETTINGS[0])


def called(name):
    return [c for c in calls if c[0] == name]


for i in range(22):                              # two pages of History
    ui.HISTORY.add_exchange(None, "River question %d" % i, LONG, "", model="llama3.2:3b")
FIRST_IDS = {r.id for r in ui.HISTORY.list_recent()}


def kept():
    """No saved conversation was deleted (sending adds new ones)."""
    return FIRST_IDS <= {r.id for r in ui.HISTORY.list_recent()}

SEQ = {"ENTER": "\r", "ESC": "\x1b", "BACKSPACE": "\x7f", "DEL": "\x1b[3~", " ": " ",
       "UP": "\x1b[A", "DOWN": "\x1b[B", "RIGHT": "\x1b[C", "LEFT": "\x1b[D", "HOME": "\x1b[H", "END": "\x1b[F",
       "PGUP": "\x1b[5~", "PGDN": "\x1b[6~", "F1": "\x1b[[A", "F2": "\x1b[[B", "F3": "\x1b[[C", "F4": "\x1b[[D",
       "F5": "\x1b[[E", "HISTORY": "\x08", "NEW": "\x0e", "CLEAR": "\x15", "WORD_BACK": "\x17",
       "CTRL_HOME": "\x1b[1;5H", "CTRL_END": "\x1b[1;5F", "MENU": "\t", "RENAME": "\x12", "WIN": "\x1b[29~"}
F1, ESC, CTRL_U, TAB, WIN = SEQ["F1"], SEQ["ESC"], SEQ["CLEAR"], SEQ["MENU"], SEQ["WIN"]
KEYS_BOX = TAB + "7"                             # the menu's last entry: the keys box
SCREENS = ui.TYPING_SCREENS + ui.PAGE_SCREENS
CAP = {s: 3 * ui.CTL_COLS for s in ui.TYPING_SCREENS}
CAP.update({s: 4 * ui.CTL_COLS for s in ui.PAGE_SCREENS})

# ---- 1. the list itself ------------------------------------------------------------
src = inspect.getsource(ui.main)
loop_keys = set(re.findall(r'\bk == "([^"]+)"', src))
for group in re.findall(r"\bk in \(([^)]*)\)", src):
    loop_keys |= set(re.findall(r'"([^"]+)"', group))
loop_keys |= {" "} if 'k == " "' in src else set()
listed = {k for c in ui.CONTROLS for k in c.keys} | {ui.CONTROLS_KEY, ui.MENU_KEY, ui.WIN_KEY}
check("every-key-the-loop-acts-on-is-listed", loop_keys <= listed | set(ui.ALIASES),
      "(%r)" % sorted(loop_keys - listed - set(ui.ALIASES)))
check("loop-keys-found", {"ENTER", "ESC", "RENAME", "DEL", "NEW", "HISTORY", "UP", "BACKSPACE", "LEFT", "HOME"}
      <= loop_keys, "(%r)" % loop_keys)
check("tab-is-the-menu-key", ui.MENU_KEY == "MENU" and ui.keys("\t") == ["MENU"] and ui.CAPS["MENU"] == "Tab"
      and "elif k == MENU_KEY:" in src)
check("win-is-the-help-key", ui.WIN_KEY == "WIN" and ui.keys(WIN) == ["WIN"] and ui.CAPS["WIN"] == "⊞"
      and "elif k in (WIN_KEY, CONTROLS_KEY):" in src and ui.WIN_KEY not in ui.HELD_KEYS
      and "elif k in (WIN_KEY, CONTROLS_KEY):" in inspect.getsource(ui.menu_key))
check("esc-one-function", src.count('k == "ESC"') == 2 and "escape(buf, cur, status)" in src
      and "escape(buf, cur, status)" in inspect.getsource(ui.menu_key), "(%d)" % src.count('k == "ESC"'))
check("ctrl-u-clears-esc-does-not", 'elif k == "CLEAR":' in src and '("ESC", "CLEAR")' not in src)
check("f1-still-the-box", ui.CONTROLS_KEY == "F1" and 'k == "F1"' not in src)
# the keyboard has no F keys: no row, footer, hint or message asks for one
check("no-row-names-an-f-key", not [c for c in ui.CONTROLS for k in c.keys if k in ui.ALIASES or k == ui.MENU_KEY])
check("no-space-paging", 'k == " "' not in src)
_power = [c for c in ui.CONTROLS if c.act == "power"]
_pd = ImageDraw.Draw(Image.new("L", (8, 8)))
check("power-button-drawn-as-a-cap", len(_power) == 1 and [k for k, _, _ in ui.control_parts(_pd, _power[0], 10 ** 4)[0]]
      == ["cap", "label"] and isinstance(_power[0].alt, ui.OnDevice))
_im = Image.new("L", (80, 40), 255)              # the ⊞ key's cap: the logo on the key, four squares
_w = ui._cap(ImageDraw.Draw(_im), 2, 2, ui.CAPS["WIN"])
_a, _cx, _cy = np.array(_im), 2 + _w // 2, 2 + 18
check("win-cap-is-the-four-squares", all(_a[_cy + dy, _cx + dx] == 0 for dx in (-6, 5) for dy in (-6, 5))
      and _a[_cy, _cx] == 255 and _a[_cy - 6, _cx] == 255 and _a[_cy, _cx - 6] == 255)
for lang in ("en", "sq", "both"):
    settings.put("language", lang)
    words = {n: str(x) for n, x in vars(ui).items() if n.isupper() and isinstance(x, (ui.Msg, ui.Keys))}
    words.update({c.label: ui.t(c.label, **(c.values() if c.values else {})) for c in ui.CONTROLS})
    words.update({m[1]: ui.t(m[1]) for m in ui.MENU})
    words["hint"] = ui.controls_hint()
    fkeys = {n: s for n, s in words.items() if re.search(r"\bF[1-9]\b|SPACE /|Space /", s)}
    check("no-f-key-on-screen:%s" % lang, not fkeys, "(%r)" % fkeys)
settings.put("language", "en")
for k in sorted(listed):
    if k not in ui.ALIASES:                      # (F1: another keyboard's, never drawn)
        check("key-has-a-cap:%s" % k, k in ui.CAPS)
    check("key-is-read-as-itself:%s" % k, ui.keys(SEQ[k]) == [k], "(%r)" % ui.keys(SEQ[k]))
for k, cap in ui.CAPS.items():
    if re.fullmatch(r"Ctrl\+[A-Z]", cap):         # Ctrl+H is 0x08, Ctrl+N 0x0e ...
        ch = chr(ord(cap[-1].upper()) - 64)
        check("ctrl-cap-matches-the-byte:%s" % cap, ui.keys(ch) == [k], "(%r)" % ui.keys(ch))
check("screens-named", set(SCREENS) == {n for _, n in ui._SCREENS}, "(%r)" % (ui._SCREENS,))
for c in ui.CONTROLS:
    check("row-on-known-screens:%r" % c, set(c.where) <= set(SCREENS))
    for lang in ("en", "sq"):
        check("row-text-in-%s:%s" % (lang, c.label), i18n.raw(lang, c.label) is not None)
for s in SCREENS:
    n = sum(s in c.where for c in ui.CONTROLS)
    check("all-rows-fit-the-box:%s" % s, 1 <= n <= CAP[s], "(%d rows, room for %d)" % (n, CAP[s]))
check("power-row-says-the-real-hold", "HOLD_OFF_S" in inspect.getsource(ui._power_button_thread)
      and ("%g" % ui.HOLD_OFF_S) in ui.t("ctl.power", s="%g" % ui.HOLD_OFF_S))

# ---- 1b. the ⊞ key, from the key events (CtrlWatch; the console sends nothing for it) ---
w = ui.CtrlWatch()
LMETA, RMETA, COMPOSE, LALT, LSHIFT, KEY_A, KEY_ESC, KEY_LEFT = 125, 126, 127, 56, 42, 30, 1, 105


def events(*evs, dev="kbd"):
    for code, value in evs:
        w.note(dev, code, value)


for name, code in (("left", LMETA), ("right", RMETA), ("menu-key", COMPOSE)):
    events((code, 1), (code, 2), (code, 2), (code, 0))     # (with the key's own repeats)
    got = w.take()
    check("tap-alone-posts:%s" % name, got == ui.CtrlWatch.MENU_SEQ and ui.keys(got.decode()) == ["WIN"])
events((LMETA, 1), (KEY_A, 1), (KEY_A, 0), (LMETA, 0))
check("win-with-a-key-is-no-tap", w.take() == b"")
events((LSHIFT, 1), (LMETA, 1), (LMETA, 0), (LSHIFT, 0))
check("win-with-a-key-held-is-no-tap", w.take() == b"")
events((LMETA, 1))
w._tap = (w._tap[0], w._tap[1], time.monotonic() - 2 * ui.CtrlWatch.TAP_S)
events((LMETA, 0))
check("win-held-long-is-no-tap", w.take() == b"")
events((LMETA, 1), (LMETA, 0), (LMETA, 1), (LMETA, 0))
check("two-taps-two-posts", w.take() == 2 * ui.CtrlWatch.MENU_SEQ)
events((LALT, 1), (LALT, 0))
check("alt-alone-is-no-menu", w.take() == b"")
# the ESC before a letter typed with ⊞ or Alt held is not the Esc key
check("esc-unwatched-is-the-esc-key", w.esc_prefix() is False)
w.clear()                                                # (the ⊞+A above left its note)
w.active = True
events((KEY_ESC, 1), (KEY_ESC, 0))
check("esc-key-is-the-esc-key", w.esc_prefix() is False)
events((LMETA, 1), (KEY_A, 1), (KEY_A, 0), (LMETA, 0))
check("win-a-esc-is-a-prefix", w.esc_prefix() is True and w.take() == b"")
events((LALT, 1), (KEY_A, 1), (KEY_A, 2), (KEY_A, 0), (LALT, 0))   # held: ESC a ESC a
check("alt-a-held-two-prefixes", w.esc_prefix() is True and w.esc_prefix() is True)
events((LALT, 1), (KEY_ESC, 1), (KEY_ESC, 0), (LALT, 0))   # Alt+Esc: ESC ESC, the second the key
check("alt-esc-prefix-then-esc", w.esc_prefix() is True and w.esc_prefix() is False)
events((LALT, 1), (KEY_LEFT, 1), (KEY_LEFT, 0), (LALT, 0))   # (the console's, no ESC): no note
events((KEY_ESC, 1), (KEY_ESC, 0))
check("alt-arrow-leaves-esc-alone", w.esc_prefix() is False)
t0 = time.monotonic()
check("no-note-is-the-esc-key", w.esc_prefix() is False and time.monotonic() - t0 < 0.5)
events((KEY_ESC, 1))
w.clear()
check("dropped-keys-notes-go", w.esc_prefix() is False)
w.active = False
events((LMETA, 1))
w._down.clear(), setattr(w, "_tap", None)                # (the keyboard went away while held)
events((LMETA, 1), (LMETA, 0))
check("tap-after-the-keyboard-came-back", w.take() == ui.CtrlWatch.MENU_SEQ)
check("a-woken-keyboard-watched-soon", ui.CtrlWatch.RESCAN_S <= 0.5
      and "self.RESCAN_S" in inspect.getsource(ui.CtrlWatch.run).split("if not fds:")[1][:200])
t0 = time.monotonic()
for _ in range(20000):                                   # nobody reads: the pipe fills, and the
    w._post(ui.CtrlWatch.MENU_SEQ)                       # watcher never waits for it
check("full-pipe-never-blocks", time.monotonic() - t0 < 5 and w.take().startswith(ui.CtrlWatch.MENU_SEQ))

# ---- 2. every screen, every language: what the box shows and where -------------------
drawn, cutting, cut = [], [False], []
_real_draw, _real_fit = ui.controls_draw, ui._fit


def controls_draw(d):
    real_text = ImageDraw.ImageDraw.text

    def text(self, xy, s, *a, **k):
        drawn.append((xy, s, k.get("font") or (a[1] if len(a) > 1 else None)))
        return real_text(self, xy, s, *a, **k)
    ImageDraw.ImageDraw.text, cutting[0] = text, True
    try:
        return _real_draw(d)
    finally:
        ImageDraw.ImageDraw.text, cutting[0] = real_text, False


def fit(d, s, font, room):
    out = _real_fit(d, s, font, room)
    if cutting[0] and out != s:
        cut.append((s, out))
    return out


ui.controls_draw, ui._fit = controls_draw, fit
hist_rows = ui.HISTORY.list_recent()
cid = hist_rows[0].id


def views():
    return {"home": None,
            "chat": ui.View.timeline([ui.Exchange("Where is the Danube?", "Mostly in Europe."),
                                      ui.Exchange("Tell me about rivers", LONG, "Which river?")]),
            "read": ui.HistoryView(ui.HISTORY.get(cid), ui.HISTORY.messages(cid)),
            "history": ui.HistoryList(hist_rows, cid),
            "settings": ui.SettingsList("general"),
            "info": ui.InfoView("Facts", [("Row %d" % i, "value") for i in range(11)]),
            "models": ui.ModelList(INSTALLED, "llama3.2:3b"),
            "usb": ui.ModelUsbList(PK, set()),
            "library": ui.LibraryList([], DOCS, {1}),
            "import": ui.ImportList(FOUND, set())}


def closed_rows(v):
    if isinstance(v, ui.SettingsList):
        return (ui.SET_RULE - ui.SET_Y) // v.row_h
    if isinstance(v, ui.HistoryList):
        return ui.HIST_ROWS                      # (fewer with Extra large)
    return ui.INFO_ROWS if isinstance(v, ui.InfoView) else type(v).per_page


SHOTS = os.path.join(stubs.TEST_DIR, "shots")
os.makedirs(SHOTS, exist_ok=True)
probe = ImageDraw.Draw(Image.new("L", (8, 8)))
for lang in ("en", "sq", "both"):
    settings.put("language", lang)
    for name, v in views().items():
        ui.view, ui._controls["open"] = v, False
        check("screen-detected:%s:%s" % (lang, name), ui.controls_screen() == name, "(%s)" % ui.controls_screen())
        closed = ui.screen_image("where is the Rhine")
        ui._controls["open"] = True
        drawn.clear(), cut.clear()
        shown = ui.controls_for()
        frame = ui.screen_image("where is the Rhine")
        top, bottom, nrows = ui.controls_box()
        tag = "%s:%s" % (lang, name)
        check("box-small:" + tag, bottom - top <= 0.25 * ui.H, "(%d px)" % (bottom - top))
        check("box-at-the-bottom:" + tag, bottom <= ui.H - 8 and top >= ui.H // 2, "(%d..%d)" % (top, bottom))
        check("every-row-shown:" + tag, len(shown) <= nrows * ui.CTL_COLS, "(%d rows)" % len(shown))
        check("only-this-screens-rows:" + tag, all(name in c.where for c in shown) and len(shown) >= 2)
        if name in ui.TYPING_SCREENS:
            check("conversation-and-box-untouched:" + tag, top >= ui.INPUT_Y + ui.INPUT_H
                  and np.array_equal(frame[:top], closed[:top]))
        else:
            check("list-rows-above-the-box:" + tag, ui.SET_Y + v.per_page * (getattr(v, "row_h", 0) or ui.INFO_ROW_H)
                  <= top, "(%d rows)" % v.per_page)
        texts = [s for _, s, _ in drawn]
        check("no-text-cut:" + tag, not cut, "(%r)" % cut[:3])
        boxes = [probe.textbbox(xy, s, font=f) for xy, s, f in drawn if s.strip()]
        inside = all(ui.M - 14 < b[0] and b[2] < ui.W - ui.M + 14 and top < b[1] and b[3] < bottom for b in boxes)
        check("text-inside-the-box:" + tag, inside)
        over = [(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:]
                if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]]
        check("no-overlapping-text:" + tag, not over, "(%r)" % over[:2])
        check("title-and-close-said:" + tag, ui.t("ctl.title") in texts and ui.t("ctl.close") in texts)
        for c in shown:
            vals = c.values() if c.values else {}
            ok = ui.t(c.label, **vals) in texts or (lang == "both" and ui.t(c.label, first=True, **vals) in texts)
            check("row-said:%s:%s" % (tag, c.label), ok)
            check("row-fits:%s:%s" % (tag, c.label), ui.control_parts(probe, c, (ui.W - 2 * ui.M) // ui.CTL_COLS - 24)[1])
        if lang == "sq":                           # (the keys' own names are printed on them)
            eng = [s for s in texts if s not in ui.CAPS.values() and re.search(r"\b(the|it|this|asks|first|page|back|send|open|install|"
                                                  r"import|delete|rename|choose|move|change|close)\b", s, re.I)]
            check("albanian-box-has-no-english:" + name, not eng, "(%r)" % eng[:4])
        hint = ui.controls_hint()
        drawn_closed = []
        real_text = ImageDraw.ImageDraw.text
        ImageDraw.ImageDraw.text = lambda self, xy, s, *a, **k: (drawn_closed.append(s), real_text(self, xy, s, *a, **k))[1]
        try:
            ui._controls["open"] = False
            ui.screen_image("where is the Rhine")
            ui._controls["open"] = True
            ui.screen_image("where is the Rhine")
        finally:
            ImageDraw.ImageDraw.text = real_text
        menu_word = ui.t("ctl.hint", first=True)
        check("hint-when-closed-only:" + tag, drawn_closed.count(menu_word) == 1 and hint not in drawn_closed,
              "(%r)" % hint)
        parts = ui.hint_parts(probe)[0]
        check("hint-keys-are-caps:" + tag, [(k, s) for k, s, _ in parts] == [
              ("cap", "⊞"), ("label", ui.t("ctl.title", first=True)), ("cap", "Tab"), ("label", menu_word)])
        Image.fromarray(frame).save(os.path.join(SHOTS, "controls_%s_%s.png" % (lang, name)))
        ui._controls["open"] = False
        ui.screen_image("")
        if name not in ui.TYPING_SCREENS:
            check("full-page-again-when-closed:" + tag, v.per_page == closed_rows(v), "(%d)" % v.per_page)
check("hint-localized", [(settings.put("language", c), ui.controls_hint())[1] for c in ("en", "sq", "both")]
      == ["⊞  Help    Tab  Menu", "⊞  Ndihmë    Tab  Menyja", "⊞  Ndihmë    Tab  Menyja"])

# 2b. the menu (Tab), every screen, every language: where it is, what it says
_real_menu_draw = ui.menu_draw


def menu_draw(d):
    real_text = ImageDraw.ImageDraw.text

    def text(self, xy, s, *a, **k):
        drawn.append((xy, s, k.get("font") or (a[1] if len(a) > 1 else None)))
        return real_text(self, xy, s, *a, **k)
    ImageDraw.ImageDraw.text, cutting[0] = text, True
    try:
        return _real_menu_draw(d)
    finally:
        ImageDraw.ImageDraw.text, cutting[0] = real_text, False


ui.menu_draw = menu_draw
HERE = {"home": "new", "chat": None, "read": "history", "history": "history",
        "settings": "settings", "info": "new", "models": "models", "usb": "models",
        "library": "library", "import": "library"}   # (info: over the home screen here)


def cell_rect(i, top):
    """The highlight's rectangle of entry i, as menu_draw draws it."""
    colw = (ui.W - 2 * ui.M) // ui.CTL_COLS
    r, col = ui._menu_cell(i)
    x0, y = ui.M + 6 + col * colw, top + ui.CTL_TOP + r * ui.CTL_ROW
    return x0 - 8, y - 3, x0 + colw - 22, y + 39


check("menu-places-in-order", [m[0] for m in ui.MENU] == ["new", "history", "models", "library", "settings",
                                                           "device", "keys"])
check("menu-numbers-down-the-columns", [ui._menu_cell(i) for i in range(4)] == [(0, 0), (1, 0), (2, 0), (0, 1)])
for lang in ("en", "sq", "both"):
    settings.put("language", lang)
    for name, v in views().items():
        ui.view, ui._controls["open"], ui._menu["open"] = v, False, False
        closed = ui.screen_image("where is the Rhine")
        ui._menu.update(open=True, sel=ui.menu_here())
        drawn.clear(), cut.clear()
        frame = ui.screen_image("where is the Rhine")
        top, bottom = ui.menu_box()
        tag = "%s:%s" % (lang, name)
        shown = list(drawn)                      # (this frame's texts, not the redraw's below)
        texts = [s for _, s, _ in shown]
        check("menu-small:" + tag, bottom - top <= 0.25 * ui.H, "(%d px)" % (bottom - top))
        check("menu-at-the-bottom:" + tag, bottom <= ui.H - 8 and top >= ui.H // 2, "(%d..%d)" % (top, bottom))
        sel = ui._menu["sel"]
        check("menu-starts-here:" + tag, (ui.MENU[sel][0] if sel is not None else None) == HERE[name], "(%r)" % sel)
        if sel is not None:                      # the place in use: chosen (black); moved off
            x0, y0, x1, y1 = cell_rect(sel, top)  # it, a frame stays on it
            black = frame[y0 + 20, x1 - 20] == 0
            ui._menu["sel"] = (sel + 1) % len(ui.MENU)
            moved = ui.screen_image("where is the Rhine")
            check("menu-marks-the-place-in-use:" + tag, black and moved[y0 + 20, x0 + 1] == 0
                  and moved[y0 + 20, x1 - 20] == 255)
            ui._menu["sel"] = sel
        else:                                    # a conversation: nothing chosen, nothing framed
            check("menu-nothing-chosen-in-a-conversation:" + tag,
                  all(frame[cell_rect(i, top)[1] + 20, cell_rect(i, top)[0] + 1] == 255 for i in range(len(ui.MENU))))
        if name in ui.TYPING_SCREENS:
            check("menu-leaves-the-rest:" + tag, top >= ui.INPUT_Y + ui.INPUT_H
                  and np.array_equal(frame[:top], closed[:top]))
        else:                                    # the list holds fewer rows, none under it
            check("menu-list-rows-above-it:" + tag, ui.SET_Y + v.per_page * (getattr(v, "row_h", 0) or ui.INFO_ROW_H)
                  <= top, "(%d rows)" % v.per_page)
        check("menu-says-every-place:" + tag, all(ui.t(lbl) in texts or ui.t(lbl, first=True) in texts
                                                  for _, lbl in ui.MENU), "(%r)" % texts)
        check("menu-numbers:" + tag, all(str(i + 1) in texts for i in range(len(ui.MENU))))
        joined = " ".join(texts)                 # (how to choose: on two lines when one is too narrow)
        check("menu-title-close-how:" + tag, ui.t("menu.title") in texts and ui.t("ctl.close") in texts
              and (ui.t("menu.how") in joined or ui.t("menu.how", first=True) in joined), "(%r)" % texts)
        check("menu-no-text-cut:" + tag, not cut, "(%r)" % cut[:3])
        boxes = [probe.textbbox(xy, s, font=f) for xy, s, f in shown if s.strip()]
        check("menu-text-inside:" + tag, all(ui.M - 14 < b[0] and b[2] < ui.W - ui.M + 14 and top < b[1]
                                             and b[3] < bottom for b in boxes))
        over = [(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:]
                if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]]
        check("menu-no-overlapping-text:" + tag, not over, "(%r)" % over[:2])
        Image.fromarray(frame).save(os.path.join(SHOTS, "menu_%s_%s.png" % (lang, name)))
        ui._menu["open"] = False
        ui.screen_image("")
        if name not in ui.TYPING_SCREENS:
            check("menu-full-page-again-when-closed:" + tag, v.per_page == closed_rows(v), "(%d)" % v.per_page)
settings.put("language", "en")
ui.view = ui.InfoView("Facts", [("Row", "value")])
ui._info["back"] = ui.SettingsList("main")
check("menu-here-under-facts", ui.MENU[ui.menu_here()][0] == "settings")
ui._info["back"] = ui.SettingsList("about")             # the checks, over the About page
check("menu-here-device-under-checks", ui.MENU[ui.menu_here()][0] == "device")
ui._info["back"] = None
ui.view = ui.SettingsList("about")
check("menu-here-device", ui.MENU[ui.menu_here()][0] == "device")
# context: rows that depend on the screen's state
ui.view = ui.View("hi", "Hello.", "")
check("short-answer-no-page-row", "ctl.pages" not in [c.label for c in ui.controls_for()])
ui.view = ui.View("rivers", LONG, "")
check("long-answer-page-row", "ctl.pages" in [c.label for c in ui.controls_for()])
check("one-exchange-no-ends-row", not {"ctl.ends", "ctl.replies"} & {c.label for c in ui.controls_for()})
ui.view = ui.View.timeline([ui.Exchange("hi", "Hello."), ui.Exchange("and you?", "Fine.")])
check("two-short-exchanges-page-replies-ends-rows",
      {"ctl.pages", "ctl.replies", "ctl.ends"} <= {c.label for c in ui.controls_for()})
check("ends-row-shows-home-end-only", ui._caps(next(c for c in ui.CONTROLS if c.act == "ends").keys) == ["Home End"])
ui.view = ui.SettingsList("main")
check("settings-main-no-change-row", "ctl.change" not in [c.label for c in ui.controls_for()])
ui.view = ui.ModelList(INSTALLED, "llama3.2:3b")
check("one-page-no-next-row", "ctl.next_prev" not in [c.label for c in ui.controls_for()])
ui.view = None
check("home-rows", [c.act for c in ui.controls_for()][:2] == ["send", "history"]
      and "new" not in [c.act for c in ui.controls_for()])

# ---- 3. the USB install: Esc asks, Esc again stops it; nothing else does --------------
tty.setcbreak(0)                                 # as main() sets it: keys arrive one by one
_said = []
_real_update_input = ui.update_input


def update_input(buf, status=None, *a, **k):
    _said.append(status)
    return _real_update_input(buf, status, *a, **k)


ui.update_input = update_input


def usb_stop():
    return ui.Stop(ui.USB_STOP_ASK, ui.USB_STOPPING, ui.USB_ESC_STOPS)


def progress_with(*presses, gap=0.5, cancel=True, repeat=0, stop=None):
    """Work of 1 s after the keys: each press gap s after the last (repeat:
    the press held, its repeats every 33 ms for that many seconds). stop: a
    Stop of an earlier run (the files of one import)."""
    ev = stop if stop is not None else usb_stop() if cancel else None
    _said.clear()

    def work(progress):
        for seq in presses:
            os.write(master, seq.encode())
            t0 = time.time()
            while time.time() - t0 < repeat:
                time.sleep(0.033)
                os.write(master, seq.encode())
            time.sleep(gap)
        time.sleep(1.0)
        return "done"
    out = ui._run_with_progress("copying", work, cancel=ev)
    left = ui.read_bytes(0.05)
    while ui.read_bytes(0.05):
        pass
    return out, ev is not None and ev.is_set(), left


for name, seq in (("tab", TAB), ("win", WIN), ("up", SEQ["UP"]), ("delete", SEQ["DEL"]),
                  ("backspace", SEQ["BACKSPACE"]), ("f1", F1)):
    out, stopped, _ = progress_with(seq)
    check("install-goes-on-with-%s" % name, out == "done" and not stopped)
    check("install-says-how-to-stop:%s" % name, ui.USB_ESC_STOPS in _said and ui.BUSY_KEYS not in _said,
          "(%r)" % _said)
check("progress-drawn-once-at-the-start", _said[:2] == ["copying", ui.USB_ESC_STOPS], "(%r)" % _said[:3])
out, stopped, _ = progress_with(ESC)
check("install-one-esc-asks", out == "done" and not stopped and ui.USB_STOP_ASK in _said, "(%r)" % _said)
out, stopped, _ = progress_with(ESC, ESC)
check("install-esc-again-stops", out == "done" and stopped and ui.USB_STOPPING in _said, "(%r)" % _said)
out, stopped, _ = progress_with(ESC, repeat=1.0, gap=0.1)
check("install-held-esc-only-asks", out == "done" and not stopped and ui.USB_STOP_ASK in _said, "(%r)" % _said)
out, stopped, _ = progress_with(ESC, "x", gap=0.3)
check("install-asked-a-letter-leaves-the-question", not stopped and _said[-1] == ui.USB_STOP_ASK
      and ui.USB_ESC_STOPS not in _said, "(%r)" % _said)
st = usb_stop()                                  # one Stop over two runs (the files of an import):
progress_with(ESC, stop=st)                      # asked in the first, the second starts asking
out, stopped, _ = progress_with(ESC, stop=st)    # and its Esc stops
check("stop-asked-carries-to-the-next-run", stopped and _said[0] == ui.USB_STOP_ASK
      and ui.USB_STOPPING in _said, "(%r)" % _said)
for name, seqs in (("esc", (ESC,)), ("win", (WIN,)), ("tab", (TAB,)), ("letters", ("abc",))):
    out, _, left = progress_with(*seqs, cancel=False)    # work that cannot stop: keys dropped
    check("busy-drops-%s" % name, out == "done" and left == b"" and ui.USB_STOP_ASK not in _said, "(%r)" % left)
    check("busy-says-why:%s" % name, _said.count(ui.BUSY_KEYS) == 1, "(%r)" % _said)
out, _, _ = progress_with("a", "b", "c", "d", gap=0.4, cancel=False)
check("busy-said-once-while-keys-come", _said.count(ui.BUSY_KEYS) == 1 and _said[-1] == ui.BUSY_KEYS,
      "(%r)" % _said)
out, _, _ = progress_with("a", gap=ui.BUSY_NOTE_S + 0.6, cancel=False)
check("busy-note-ends-progress-again", _said.count(ui.BUSY_KEYS) == 1 and _said[-1] == "copying", "(%r)" % _said)
# several PDFs: Esc twice stops after the file in progress; one PDF cannot stop
done_files = []


class _Lib:
    def __init__(self, presses):
        self.presses = list(presses)

    def import_pdf(self, path, progress):
        if self.presses:
            os.write(master, self.presses.pop(0).encode())
        time.sleep(0.8)
        done_files.append(os.path.basename(path))
        return types.SimpleNamespace(id=len(done_files), partial=False, embed_model="e")


_real_lib, _real_conv = ui.LIBRARY, ui.CONV
ui.CONV = types.SimpleNamespace(own_docs=lambda: set(), toggle_doc=lambda i: True)
FILES = [types.SimpleNamespace(path="/stick/%s.pdf" % c, size=1) for c in "abc"]
try:
    ui.LIBRARY = _Lib([ESC, ESC])
    _said.clear()
    got = _real_import_files(FILES)
    while ui.read_bytes(0.05):
        pass
    check("import-esc-twice-stops-after-the-file", done_files == ["a.pdf", "b.pdf"]
          and str(got) == str(ui.lib_status("stopped", n=2, m=1)) and ui.LIB_STOP_ASK in _said
          and ui.LIB_STOPPING in _said, "(%r %r %r)" % (done_files, str(got), _said))
    done_files.clear()
    ui.LIBRARY = _Lib(["x", ESC])
    _said.clear()
    got = _real_import_files(FILES)
    check("import-one-esc-goes-on", done_files == ["a.pdf", "b.pdf", "c.pdf"] and ui.LIB_ESC_STOPS in _said
          and ui.LIB_STOP_ASK in _said and ui.LIB_STOPPING not in _said, "(%r %r)" % (done_files, _said))
    done_files.clear()
    ui.LIBRARY = _Lib([ESC])
    _said.clear()
    got = _real_import_files(FILES[:1])
    check("import-one-file-never-stops", done_files == ["a.pdf"] and ui.BUSY_KEYS in _said
          and ui.LIB_STOP_ASK not in _said, "(%r %r)" % (done_files, _said))
finally:
    ui.LIBRARY, ui.CONV = _real_lib, _real_conv
    while ui.read_bytes(0.05):
        pass
ui.update_input = _real_update_input

# ---- 4. the real loop ---------------------------------------------------------------
_shown, _status, _statuses = [None], [None], []
_input_image = ui.input_image


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    _statuses.append(_status[0])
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


def settle(quiet=1.2, timeout=8.0):
    """Until the panel has had no draw for quiet seconds (letters typed are
    drawn late, once typing pauses)."""
    t0 = time.time()
    n, since = len(EPD.log), time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.05)
        if len(EPD.log) != n:
            n, since = len(EPD.log), time.time()
        elif time.time() - since >= quiet:
            return True
    return False


def home():
    """Back on the home screen with an empty box and nothing waiting."""
    sync()
    for n, st in STATE.items():
        getattr(ui, n).clear()
        getattr(ui, n).update(copy.copy(st))
    ui.view = None
    write(CTRL_U)


GO = {"home": "", "history": SEQ["HISTORY"], "read": SEQ["HISTORY"] + "1\r", "settings": TAB + "5" + "1\r",
      "info": TAB + "3" + "/i 1\r", "models": TAB + "3", "usb": TAB + "3" + "/u\r", "library": TAB + "4",
      "import": TAB + "4" + "/i\r"}             # the places through the menu, as on the device


def go(screen):
    home()
    if screen == "chat":                         # a conversation of two exchanges, the first
        ui.view = ui.View.timeline([ui.Exchange("Tell me about rivers", LONG),   # of several pages
                                    ui.Exchange("Where is the Danube?", "Mostly in Europe.")], at=0, page=1)
        write(CTRL_U)
    else:
        write(GO[screen])
    ok = until(lambda: ui.controls_screen() == screen)
    if screen == "settings":
        ok = ok and ui.view.name == "general"
    return ok


def typed(alt):
    """What a row's other way is, typed: N is 1, a name is a new one."""
    s = str(alt)
    if s == ui._NUM:
        return "1"
    if s == "abc":                               # History's search: some words
        return "rivers"
    if not s.startswith("/"):
        return None
    word = "renamed%d" % len(calls)
    return " ".join("1" if w == "N" else word if w in ("name", "emri") else w for w in s.split())


BACK_TO = {"read": "history", "history": "home", "settings": "settings", "info": "models", "models": "home",
           "usb": "models", "library": "home", "import": "library"}
DELTA = {"UP": -1, "PGUP": -1, "BACKSPACE": -1, "DOWN": 1, "PGDN": 1, " ": 1, "LEFT": -1, "RIGHT": 1}


def run_row(screen, c, way, how, alt):
    """Do it (way: the key, or alt: what is typed), then say whether it did
    what the row says."""
    n0 = len(calls)
    new = lambda name: [x for x in calls[n0:] if x[0] == name]    # noqa: E731
    act = c.act
    if act in ("send", "continue"):
        hid = ui.view.id if screen == "read" else None
        write("where are the rivers" + "\r")
        until(lambda: new("send"), 10)
        sync()
        got = new("send")
        if act == "continue":
            return bool(got) and got[0][2] == "HistoryView" and got[0][3] == hid
        return bool(got) and got[0][1][0] == "where are the rivers"
    if act in ("clear", "cursor", "delete_char"):
        text, keys_, want = {
            ("clear", "CLEAR"): ("some words", CTRL_U, ""),
            ("cursor", "LEFT"): ("abc", SEQ["LEFT"] + "X", "abXc"),
            ("cursor", "RIGHT"): ("abc", SEQ["HOME"] + SEQ["RIGHT"] + "X", "aXbc"),
            ("cursor", "HOME"): ("abc", SEQ["HOME"] + "X", "Xabc"),
            ("cursor", "END"): ("abc", SEQ["HOME"] + SEQ["END"] + "X", "abcX"),
            ("delete_char", "DEL"): ("abc", SEQ["HOME"] + SEQ["DEL"], "bc"),
            ("delete_char", "WORD_BACK"): ("ab cd", SEQ["WORD_BACK"], "ab ")}[(act, way)]
        write(text)
        if not until(lambda: _shown[0] == text):
            return False
        write(keys_)                             # (shown when typing pauses)
        return until(lambda: _shown[0] == want)
    if how == "key" and way == "ENTER" and getattr(ui.view, "selected", None) and ui.view.selected() is None:
        write(SEQ["DOWN"])                       # ENTER acts on the highlighted row
    if act == "select":
        STUB_SETTINGS[0] = True
    at = (getattr(ui.view, "ex", 0), getattr(ui.view, "page", 0))   # where a conversation was
    try:
        write(SEQ[way] if how == "key" else alt + "\r")
    finally:
        STUB_SETTINGS[0] = False
    v, scr = ui.view, ui.controls_screen()
    if act == "ends":
        want = (v.n - 1, 0) if way in ("END", "CTRL_END") else (0, 0)
        return until(lambda: ui.view is v and (v.ex, v.page) == want)
    if act == "reply":                           # the next (or previous) reply, its first page;
        ex = at[0] + (1 if way == "RIGHT" else -1)   # before the first: its own first page
        want = (min(ex, v.n - 1), 0) if ex >= 0 else (0, 0)
        return until(lambda: ui.view is v and (v.ex, v.page) == want)
    if act in ("page", "choose", "change"):
        fn = {"page": "turn_page", "choose": "list_move", "change": "settings_change"}[act]
        return [x[1][0] for x in new(fn)] == [DELTA[way]]
    checks = {
        "open": lambda: isinstance(v, ui.HistoryView),
        "search": lambda: isinstance(ui.view, ui.HistoryView) or (isinstance(ui.view, ui.HistoryList)
                                                                  and ui.view.query == alt),
        "select": lambda: [x[1][0] for x in new("settings_enter")] == ["" if how == "key" else "1"],
        "use": lambda: len(new("switch_model")) == 1,
        "install": lambda: len(new("_start_install")) == 1,
        "on_off": lambda: len(new("_toggle")) == 1,
        "import_one": lambda: [len(x[1][0]) for x in new("import_files")] == [1],
        "import_all": lambda: [len(x[1][0]) for x in new("import_files")] == [len(FOUND)],
        "rename": lambda: (_shown[0] or "").startswith("/r ") if how == "key" else
        any(r.title == alt.split()[-1] for r in ui.HISTORY.list_recent()),
        "delete": lambda: bool(ui._hist["confirm"] or ui._lib["confirm"]),
        "remove": lambda: len(new("ask_remove_model")) == 1,
        "delete_all": lambda: ui._hist["confirm"] is not None and isinstance(v, ui.HistoryList),
        "details": lambda: isinstance(v, ui.InfoView),
        "from_usb": lambda: scr == "usb",
        "other_name": lambda: [x[1][1:2] for x in new("_start_install")] == [(alt.split()[-1],)],
        "import": lambda: scr == "import",
        "with_model": lambda: FAKE.calls and FAKE.calls[-1][0] == "set_assigned",
        "collection": lambda: FAKE.calls and FAKE.calls[-1][0] == "toggle_collection_member"
        and FAKE.calls[-1][1][1].startswith("renamed"),
        "rebuild": lambda: ui._lib["confirm"] == ("rebuild", None),
        "back": lambda: scr == BACK_TO[screen] and (screen != "settings" or v.name == "main"),
        "main": lambda: scr == "home",          # (every screen here was opened from home)
        "new": lambda: len(new("new_conversation")) == 1,
        "history": lambda: scr == "history",
        "settings": lambda: scr == "settings",
        "models": lambda: scr == "models",
        "library": lambda: scr == "library",
    }
    return until(checks[act], 3.0)


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        sync()
        settings.put("language", "en")
        acts = {c.act for c in ui.CONTROLS} - {"power"}
        tried = set()
        # 4a. every row, every way it gives, on every screen it is shown on
        for screen in SCREENS:
            for c in [c for c in ui.CONTROLS if screen in c.where]:
                ways = [("key", k) for k in c.keys] + ([("typed", None)] if c.alt and typed(c.alt) else [])
                for how, way in ways:
                    alt = typed(c.alt) if how == "typed" else None
                    name = "row:%s:%s:%s" % (screen, c.label, way if how == "key" else alt)
                    if not go(screen):
                        check(name, False, "(could not open %s: %s)" % (screen, type(ui.view).__name__))
                        continue
                    if c.when is not None and not c.when():
                        check(name + ":not-shown", c not in ui.controls_for())
                        continue
                    ok = run_row(screen, c, way, how, alt)
                    check(name, ok, "(%s, %s)" % (type(ui.view).__name__, calls[-3:]))
                    tried.add(c.act)
        check("every-kind-of-row-tried", acts <= tried, "(%r)" % sorted(acts - tried))
        check("nothing-deleted", kept() and not [x for x in FAKE.calls if x[0].startswith("delete")])

        # 4b. Tab over the home screen: the menu, one partial pass each way, the text stays
        home()
        write("a draft")
        until(lambda: _shown[0] == "a draft")
        n = len(EPD.log)
        write(TAB)
        opened = EPD.log[n:]
        top, bottom = ui.menu_box()
        check("tab-opens-the-menu", ui._menu["open"] and ui._menu["sel"] == 0 and ui.view is None
              and not ui._controls["open"])
        check("tab-one-partial-pass", len(opened) == 1 and opened[0][0] == ui.MODE_DU and opened[0][4] < ui.H // 2,
              "(%r)" % opened)
        want = ui.screen_image("a draft", _status[0], len("a draft"))
        check("menu-on-the-panel", np.array_equal(EPD.screen[top:bottom], want[top:bottom]))
        time.sleep(2.5)
        check("no-redraws-while-the-menu-is-open", len(EPD.log) == n + 1, "(%d)" % (len(EPD.log) - n))
        # the highlight: ↑ ↓ one place, ← → a column (the numbers run down the columns),
        # one partial pass a step, and it stops at the ends
        for key, sel, passes in (("DOWN", 1, 1), ("RIGHT", 4, 1), ("DOWN", 5, 1), ("DOWN", 6, 1), ("DOWN", 6, 0),
                                 ("RIGHT", 6, 0), ("LEFT", 3, 1), ("UP", 2, 1), ("LEFT", 2, 0), ("UP", 1, 1),
                                 ("UP", 0, 1), ("UP", 0, 0)):
            n = len(EPD.log)
            write(SEQ[key])
            moved = EPD.log[n:]
            check("menu-%s-to-%d" % (key.lower(), sel), ui._menu["open"] and ui._menu["sel"] == sel
                  and len(moved) == passes and all(m[0] == ui.MODE_DU for m in moved), "(%d %r)" % (ui._menu["sel"], moved))
        check("menu-arrows-leave-the-text", _shown[0] == "a draft" and ui.view is None)
        n = len(EPD.log)
        write(TAB)
        closed = EPD.log[n:]
        check("tab-again-closes", not ui._menu["open"])
        check("tab-close-one-partial-pass", len(closed) == 1 and closed[0][0] == ui.MODE_DU, "(%r)" % closed)
        want = ui.screen_image("a draft", _status[0], len("a draft"))
        check("menu-gone-from-the-panel", np.array_equal(EPD.screen[top:bottom], want[top:bottom]))
        write("!")
        check("typed-text-kept", until(lambda: _shown[0] == "a draft!"), "(%r)" % _shown[0])
        for key in ("ESC", "BACKSPACE"):         # close it too, and leave the text alone
            write(TAB)
            write(SEQ[key])
            check("%s-closes-the-menu" % key.lower(), not ui._menu["open"] and ui.view is None
                  and until(lambda: _shown[0] == "a draft!"), "(%r)" % _shown[0])
        # letters typed and not yet shown are shown with the menu; a letter closes it and is typed
        write(CTRL_U)
        os.write(master, b"words" + TAB.encode())
        sync()
        check("unshown-letters-shown-with-the-menu", until(lambda: _shown[0] == "words") and ui._menu["open"])
        write("s")
        check("a-letter-closes-the-menu-and-is-typed", not ui._menu["open"]
              and until(lambda: _shown[0] == "wordss"), "(%r)" % _shown[0])
        write(TAB)
        n0 = len(calls)
        write("1")
        check("menu-1-new-conversation-keeps-the-text", not ui._menu["open"] and ui.view is None
              and len([x for x in calls[n0:] if x[0] == "new_conversation"]) == 1
              and until(lambda: _shown[0] == "wordss"), "(%r)" % _shown[0])
        # the ⊞ key: Help; a tap is one press, so two in one batch open and close
        n = len(EPD.log)
        write(WIN)
        check("win-opens-help", ui._controls["open"] and not ui._menu["open"] and len(EPD.log) - n == 1
              and _shown[0] == "wordss", "(%r)" % EPD.log[n:])
        write(WIN)
        check("win-again-closes", not ui._controls["open"] and len(EPD.log) - n == 2)
        n = len(EPD.log)
        write(WIN + WIN)
        check("two-win-taps-in-one-batch-both-count", not ui._controls["open"] and len(EPD.log) - n == 2,
              "(%r)" % EPD.log[n:])
        time.sleep(0.4)
        n = len(EPD.log)
        write(TAB + TAB)                         # Tab's bytes cannot tell a press from a repeat
        check("two-tabs-in-one-batch-act-once", ui._menu["open"] and len(EPD.log) - n == 1)
        time.sleep(0.4)
        write(WIN)                               # each in the other's place
        check("win-in-the-menu-opens-help", ui._controls["open"] and not ui._menu["open"])
        time.sleep(0.4)
        write(TAB)
        check("tab-in-help-opens-the-menu", ui._menu["open"] and not ui._controls["open"])
        time.sleep(0.4)
        write(TAB)
        check("tab-closes-what-win-led-to", not ui._menu["open"] and not ui._controls["open"]
              and until(lambda: _shown[0] == "wordss"))
        # from its key events, as on the device: a tap posts it, ⊞ with a letter does not, and
        # the ESC that ⊞ with a letter sends is not the Esc key
        ui.CTRL.active = True
        try:
            for code, value in ((125, 1), (125, 0)):
                ui.CTRL.note("kbd", code, value)
            sync()
            check("win-tap-from-the-key-events", until(lambda: ui._controls["open"]))
            write(WIN)
            go("history")
            ui.CTRL.active = True
            for code, value in ((125, 1), (30, 1), (30, 0), (125, 0)):
                ui.CTRL.note("kbd", code, value)
            write("\x1ba")                       # what the console sends for ⊞+A
            check("win-a-is-no-esc-and-no-box", ui.controls_screen() == "history" and not ui._menu["open"]
                  and not ui._controls["open"]
                  and until(lambda: _shown[0] == "a"), "(%s %r)" % (ui.controls_screen(), _shown[0]))
            ui.CTRL.note("kbd", 1, 1)
            ui.CTRL.note("kbd", 1, 0)
            write(ESC)                           # the Esc key itself: home, without
            check("then-esc-goes-home-not-the-search", until(   # what History was searched for
                lambda: ui.controls_screen() == "home" and _shown[0] == ""), "(%r)" % _shown[0])
        finally:
            ui.CTRL.active = False
        home()
        write("wordss")
        until(lambda: _shown[0] == "wordss")
        settle()
        # Help, from the menu: in the menu's place; Tab the menu again in its place; F1 is ⊞
        n = len(EPD.log)
        write(KEYS_BOX)
        opened = EPD.log[n:]
        btop, bbottom, _ = ui.controls_box()
        check("menu-7-opens-the-keys-box", ui._controls["open"] and not ui._menu["open"] and ui.view is None)
        check("keys-box-two-partial-passes", len(opened) == 2 and all(m[0] == ui.MODE_DU for m in opened),
              "(%r)" % opened)
        want = ui.screen_image("wordss", _status[0], len("wordss"))
        check("keys-box-on-the-panel", np.array_equal(EPD.screen[btop:bbottom], want[btop:bbottom]))
        write(TAB)
        check("tab-puts-the-menu-in-its-place", not ui._controls["open"] and ui._menu["open"])
        write(TAB)
        write(F1)
        check("f1-still-opens-the-keys-box", ui._controls["open"])
        write(F1)
        check("f1-again-closes-it", not ui._controls["open"])
        write(KEYS_BOX)
        write(ESC)
        check("esc-on-home-keeps-text", not ui._controls["open"] and ui.view is None
              and until(lambda: _shown[0] == "wordss"))
        # 4c. over an answer: its page and the conversation stay, the arrows turn no page
        home()
        write("tell me about rivers\r")
        until(lambda: isinstance(ui.view, ui.View) and len(ui.view.pages) > 2, 15)
        sync()
        chat, hid = ui.view, ui.CONV.history_id
        msgs = len(ui.HISTORY.messages(hid)) if hid else None
        write(SEQ["DOWN"])
        write(TAB)
        check("answer-stays-under-the-menu", ui.view is chat and chat.page == 1 and ui._menu["open"])
        n0 = len(calls)
        write("\r")                              # nothing chosen over a conversation: Enter waits
        check("menu-over-a-conversation-chooses-nothing", ui._menu["sel"] is None and ui._menu["open"]
              and ui.view is chat and not [x for x in calls[n0:] if x[0] == "new_conversation"])
        write(SEQ["RIGHT"] + SEQ["DOWN"] + SEQ["LEFT"])
        check("menu-arrows-turn-no-page", ui.view is chat and chat.page == 1 and ui._menu["open"])
        write(TAB)
        write(KEYS_BOX)
        check("answer-stays-under-the-keys-box", ui.view is chat and chat.page == 1 and ui._controls["open"])
        write(WIN)
        check("conversation-unchanged", ui.view is chat and chat.page == 1 and ui.CONV.history_id == hid
              and not ui._controls["open"] and not ui._menu["open"]
              and (msgs is None or len(ui.HISTORY.messages(hid)) == msgs))
        # 4d. Esc: home to the main screen from every other screen, in one drawing, the
        # draft back: on its own, in the keys box, or in the menu
        for way, keys_, last in (("esc", "", ESC), ("keys-box-esc", KEYS_BOX, ESC), ("menu-esc", TAB, ESC), ("help-esc", WIN, ESC)):
            for start in ("home", "chat"):
                for screen in ("read", "history", "settings", "info", "models", "usb", "library", "import"):
                    name = "%s-to-main:%s:%s" % (way, start, screen)
                    home()
                    if start == "chat":
                        ui.view = chat
                    write("my draft")
                    until(lambda: _shown[0] == "my draft")
                    write(GO[screen])
                    if not until(lambda: ui.controls_screen() == screen):
                        check(name, False, "(not opened)")
                        continue
                    write(keys_)
                    n = len(EPD.log)
                    write(last)
                    main_page = ui.view is None if start == "home" else ui.view is chat
                    check(name, main_page and not ui._controls["open"] and not ui._menu["open"]
                          and until(lambda: _shown[0] == "my draft"), "(%s %r)" % (type(ui.view).__name__, _shown[0]))
                    check(name.replace("-to-main", "-one-drawing"), len(EPD.log) - n == 1, "(%r)" % EPD.log[n:])
        # the text typed on the screen left comes along, after the draft; a command of that
        # screen does not (it would mean something else on the main screen)
        for typed_, want in (("and this", "my draft and this"), ("/d 1", "my draft"), ("3", "my draft")):
            home()
            write("my draft")
            until(lambda: _shown[0] == "my draft")
            write(GO["library"])
            until(lambda: ui.controls_screen() == "library")
            write(typed_)
            until(lambda: _shown[0] == typed_)
            write(ESC)
            check("esc-brings-the-text-typed:%s" % typed_, ui.view is None and until(lambda: _shown[0] == want),
                  "(%r)" % _shown[0])
        # on the main screen Esc does nothing: not a drawing, the text stays (Ctrl+U clears it)
        home()
        write("keep me")
        until(lambda: _shown[0] == "keep me")
        time.sleep(1.0)
        sync()
        n = len(EPD.log)
        write(ESC)
        check("esc-on-the-main-screen-does-nothing", ui.view is None and _shown[0] == "keep me"
              and len(EPD.log) == n, "(%r)" % EPD.log[n:])
        ui.view = chat
        write(CTRL_U)
        n = len(EPD.log)
        write(ESC)
        check("esc-in-a-conversation-does-nothing", ui.view is chat and len(EPD.log) == n)
        # a question waiting for yes is answered no: with the keys box or the menu open it goes
        # home too; on its own Esc closes the question, the screen stays, and the next goes home
        for way, keys_, last in (("keys-box-esc", KEYS_BOX, ESC), ("menu-esc", TAB, ESC), ("esc", "", ESC)):
            home()
            write(SEQ["HISTORY"])
            write(SEQ["DEL"])
            asked = ui._hist["confirm"]
            write(keys_)
            write(last)
            stays = way == "esc"
            check("%s-answers-no" % way, asked and ui._hist["confirm"] is None and kept()
                  and (isinstance(ui.view, ui.HistoryList) if stays else ui.view is None)
                  and _status[0] == ui.HISTORY_KEPT, "(%r %s)" % (_status[0], type(ui.view).__name__))
            if stays:
                time.sleep(0.4)
                write(ESC)
                check("esc-again-goes-home", ui.view is None and kept())
        home()                                   # "continue with another model?": no, the text stays
        ui._hist["offer"] = {"cid": cid, "alt": "qwen2.5:0.5b"}
        ui.view = ui.HistoryView(ui.HISTORY.get(cid), ui.HISTORY.messages(cid))
        write("go on")
        until(lambda: _shown[0] == "go on")
        write(ESC)
        check("esc-answers-the-offer-no", ui._hist.get("offer") is None and isinstance(ui.view, ui.HistoryView)
              and _shown[0] == "go on" and _status[0] == ui.RESUME_CANCELLED, "(%r)" % _status[0])
        # 4e. the places through the menu: a number, or the arrows and Enter
        D, R = SEQ["DOWN"], SEQ["RIGHT"]
        for keys_, screen in (("2", "history"), ("3", "models"), ("4", "library"), ("5", "settings"),
                              ("6", "device"), (D + "\r", "history"), (D + D + "\r", "models"),
                              (R + "\r", "library"), (R + D + "\r", "settings"), (R + D + D + "\r", "device")):
            home()
            write(TAB)
            mt, mb = ui.menu_box()
            n = len(EPD.log)
            write(keys_)

            def where():
                about = ui.controls_screen() == "settings" and ui.view.name == "about"
                return "device" if about else ui.controls_screen()
            check("menu-%r-goes-to-%s" % (keys_, screen), until(lambda: where() == screen)
                  and (screen != "settings" or ui.view.name == "main") and not ui._menu["open"], "(%s)" % where())
            whole = [m for m in EPD.log[n:] if tuple(m[3:5]) == (ui.W, ui.H)]   # (before it: "opening...")
            check("menu-%r-drawn-once-whole" % keys_, len(whole) == 1 and EPD.log[-1] is whole[0], "(%r)" % EPD.log[n:])
            want = ui.screen_image(_shown[0] or "", _status[0], len(_shown[0] or ""))
            check("menu-%r-gone-from-the-panel" % keys_, np.array_equal(EPD.screen[mt:mb], want[mt:mb]))
        home()
        write("half a question")
        until(lambda: _shown[0] == "half a question")
        write(TAB + "2")
        check("menu-sets-the-draft-aside", ui.controls_screen() == "history" and not _shown[0])
        write(ESC)
        check("and-back-it-comes", ui.view is None and until(lambda: _shown[0] == "half a question"))
        home()
        write(TAB + "6")                         # Device, then Esc: home
        write(ESC)
        check("device-then-esc-home", ui.view is None and not ui._set.get("back"))
        home()
        write(TAB)
        write(SEQ["HISTORY"])
        check("ctrl-h-over-the-menu", ui.controls_screen() == "history" and not ui._menu["open"])
        for screen, sel in (("library", 3), ("import", 3), ("models", 2), ("usb", 2), ("settings", 4),
                            ("history", 1), ("read", 1), ("info", 2)):
            go(screen)
            write(TAB)
            check("menu-starts-on-%s" % screen, ui._menu["open"] and ui._menu["sel"] == sel, "(%r)" % ui._menu["sel"])
            time.sleep(0.4)
            write(TAB)
            check("menu-tab-again-stays-on-%s" % screen, not ui._menu["open"] and ui.controls_screen() == screen)
        # open and closed again and again: every press one partial pass, nothing else changes
        go("library")
        n = len(EPD.log)
        for key in (TAB, WIN):
            n = len(EPD.log)
            for i in range(6):
                write(key)
                time.sleep(0.35)
            check("%s-open-close-six-times" % ("menu" if key == TAB else "help"), not ui._menu["open"]
                  and not ui._controls["open"] and ui.controls_screen() == "library" and len(EPD.log) - n == 6
                  and all(m[0] == ui.MODE_DU and m[4] < ui.H for m in EPD.log[n:]), "(%r)" % EPD.log[n:])
        # 4f. a held Backspace: its repeats empty the box and stop there; a press after it goes back
        go("history")
        write("ab")
        until(lambda: _shown[0] == "ab")
        os.write(master, b"\x7f\x7f\x7f")    # one batch: erase, erase, a repeat
        sync()
        check("held-backspace-one-batch-stays", ui.controls_screen() == "history" and not _shown[0], "(%r)" % _shown[0])
        write("ab")
        until(lambda: _shown[0] == "ab")
        os.write(master, b"\x7f\x7f")
        time.sleep(0.1)
        os.write(master, b"\x7f")              # a repeat right after
        sync()
        check("held-backspace-repeat-stays", ui.controls_screen() == "history" and not _shown[0], "(%r)" % _shown[0])
        time.sleep(0.4)
        write(SEQ["BACKSPACE"])
        check("backspace-after-a-pause-goes-back", until(lambda: ui.controls_screen() == "home"),
              "(%s)" % ui.controls_screen())
        # a held Tab (2026-12-07, on the device: one press held 0.8 s gave 17 Tabs, and the
        # menu opened and closed for 30 s): its repeats, queued or right after the drawing,
        # wait for a new press
        home()
        n = len(EPD.log)
        os.write(master, (TAB * 17).encode())    # all queued in one batch
        sync()
        check("held-tab-one-batch-opens-once", ui._menu["open"] and len(EPD.log) - n == 1, "(%r)" % EPD.log[n:])
        time.sleep(0.4)
        write(TAB)                               # a new press closes it
        check("tab-after-a-pause-closes", not ui._menu["open"])
        time.sleep(0.4)
        def hold(seq, s):
            """A key held s seconds, as the device's keyboard sends it: the press,
            then after 250 ms a repeat every 33 ms, while the screen is drawn and after."""
            os.write(master, seq.encode())
            t0 = time.time()
            time.sleep(0.25)
            while time.time() - t0 < s:
                os.write(master, seq.encode())
                time.sleep(0.033)
            sync()
        n = len(EPD.log)
        hold(TAB, 1.2)                           # held well past its drawing
        check("held-tab-opens-once", ui._menu["open"] and len(EPD.log) - n == 1, "(%r)" % EPD.log[n:])
        time.sleep(0.4)
        n = len(EPD.log)
        hold(TAB, 0.8)                           # held to close: closes once
        check("held-tab-closes-once", not ui._menu["open"] and not ui._controls["open"] and len(EPD.log) - n == 1,
              "(%r)" % EPD.log[n:])
        time.sleep(0.4)
        write(KEYS_BOX)
        time.sleep(0.4)
        hold(TAB, 0.8)                           # Help: a held Tab puts the menu in its place, once
        check("held-tab-over-help-opens-the-menu-once", not ui._controls["open"] and ui._menu["open"])
        write(TAB)
        # a held Backspace with nothing to erase: one screen back, not three
        go("import")                             # (the Library's import list)
        time.sleep(0.4)
        os.write(master, (SEQ["BACKSPACE"] * 6).encode())
        sync()
        check("held-backspace-one-screen-back", ui.controls_screen() == "library", "(%s)" % ui.controls_screen())
        time.sleep(0.4)
        write(SEQ["BACKSPACE"])
        check("backspace-after-a-pause-goes-on", until(lambda: ui.controls_screen() == "home"),
              "(%s)" % ui.controls_screen())
        # a held Esc: home in one drawing, the repeats wait (on the main screen they do nothing)
        go("import")
        time.sleep(0.4)
        n = len(EPD.log)
        hold(ESC, 1.0)
        check("held-esc-home-once", ui.controls_screen() == "home" and len(EPD.log) - n == 1, "(%s %r)"
              % (ui.controls_screen(), EPD.log[n:]))
        go("library")
        write("abc")
        until(lambda: _shown[0] == "abc")
        time.sleep(0.4)
        os.write(master, (ESC * 4).encode())     # Esc held over text: home, the text along
        sync()
        check("held-esc-keeps-the-text", ui.controls_screen() == "home" and until(lambda: _shown[0] == "abc"),
              "(%s %r)" % (ui.controls_screen(), _shown[0]))
        write(CTRL_U)
        write("abc")
        until(lambda: _shown[0] == "abc")
        os.write(master, b"\x1b[3~" * 2 + b"\x1b[H" + b"\x1b[3~" * 2)   # Del held in text: still deletes on
        sync()
        check("held-del-in-text-deletes-on", until(lambda: _shown[0] == "c"), "(%r)" % _shown[0])
        # 4h. a number typed on the History list highlights its row (22 conversations here)
        go("history")
        hl = ui.view
        os.write(master, b"2")                   # 2, 20, 21, 22: a second digit may follow
        time.sleep(0.4)
        waited = hl.sel == 0
        t0 = time.time()
        moved = until(lambda: hl.sel == 1, 3)
        check("history-digit-waits-for-a-second", waited and moved and time.time() - t0 >= 0.25,
              "(%r %.2f)" % (hl.sel, time.time() - t0))
        check("history-digit-box-empty-again", ui.view is hl and _shown[0] == "", "(%r)" % _shown[0])
        os.write(master, b"2")
        time.sleep(0.15)
        os.write(master, b"1")                   # two digits in a row: 21, on the second page
        check("history-two-digits", until(lambda: hl.sel == 20 and hl.page == 20 // hl.per_page, 3),
              "(%r %r)" % (hl.sel, hl.page))
        t0 = time.time()
        os.write(master, b"3")                   # no 30 to 39: at once
        check("history-digit-at-once-when-nothing-longer", until(lambda: hl.sel == 2 and hl.page == 0, 3)
              and time.time() - t0 < 0.75, "(%r %.2f)" % (hl.sel, time.time() - t0))
        os.write(master, b"0")
        check("history-no-such-number", until(lambda: _status[0] == ui.HISTORY_NO_NUMBER, 3) and hl.sel == 2
              and _shown[0] == "0", "(%r)" % _shown[0])
        write("\r")                              # Enter on it: the error again, nothing opens
        check("history-no-such-number-enter-opens-nothing", ui.view is hl and _status[0] == ui.HISTORY_NO_NUMBER)
        write("\x15")                            # (Ctrl+U)
        os.write(master, b"\r")                  # Enter, the box empty: the highlighted one opens
        check("history-enter-opens-the-highlight", until(lambda: isinstance(ui.view, ui.HistoryView)
                                                         and ui.view.id == hl.rows[2].id, 5))
        go("history")
        hl = ui.view
        write("12\r")                            # typed quickly with Enter: opens 12 at once
        check("history-number-enter-still-opens", isinstance(ui.view, ui.HistoryView)
              and ui.view.id == hl.rows[11].id)
        # 4g. ⊞, Tab or Esc while an answer is being written: dropped, the answer comes whole
        for name, seq in (("tab", TAB), ("win", WIN), ("esc", ESC)):
            go("read")                           # (continuing a saved conversation: Esc would leave it)
            rid = ui.view.id
            GATE[0] = threading.Event()
            ENTERED.clear()
            os.write(master, b"more about rivers\r")
            ENTERED.wait(10)
            _statuses.clear()
            os.write(master, seq.encode())
            busy_said = until(lambda: ui.BUSY_KEYS in _statuses, 2.0)   # the status line says why
            GATE[0].set()
            until(lambda: getattr(ui.view, "user", None) == "more about rivers", 15)
            GATE[0] = None
            sync()
            check("%s-during-answer-dropped" % name, not ui._menu["open"] and isinstance(ui.view, ui.View)
                  and ui.view.user == "more about rivers" and ui.CONV.history_id == rid
                  and ui.HISTORY.messages(rid)[-2].text == "more about rivers", "(%s)" % type(ui.view).__name__)
            check("%s-during-answer-says-busy" % name, busy_said, "(%r)" % _statuses[:4])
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
os._exit(1 if fails else 0)
