"""The interface language (i18n.py, locales/*.json): the catalogs, English
filling in for a missing or broken translation, plurals, switching from
Settings at once with one DU pass, the choice kept across a restart, ë and ç
drawn with real glyphs, every screen and message inside the panel in every
language, and the answers left to the language of the question. Fake panel and
model, no hardware, no ollama.
    python3 tests/i18n_test.py   (exit code 1 on any failure)"""
import contextlib, io, json, os, re, subprocess, sys, tempfile

import stubs  # noqa: F401  (hardware stand-ins, must come first)
import i18n

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail if not ok else ""), flush=True)
    if not ok:
        fails.append(name)


HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALB = re.compile(r"[ëçËÇ]|\b(dhe|ose|për|nuk|numrin|shkruaj|kthehu|faqja|faqet|bised\w*|fshi\w*|hap|po|jo)\b", re.I)
ENG = re.compile(r"\b(the|and|type|press|open|back|page|pages|delete|number|your|not|can't|could|send|help|"
                 r"history|settings|close|yes|no)\b", re.I)

# ---- 1. the catalogs ------------------------------------------------------------
codes = i18n.codes()
check("languages", codes[:3] == ("both", "sq", "en") and i18n.DEFAULT == "both", "(%r %r)" % (codes, i18n.DEFAULT))
check("names", [i18n.name(c) for c in codes[:3]] == ["Shqip + English", "Shqip", "English"])
en, sq = set(i18n.keys("en")), set(i18n.keys("sq"))
check("albanian-complete", sq == en, "(missing %r, extra %r)" % (sorted(en - sq)[:8], sorted(sq - en)[:8]))
check("pair-file-only-known-keys", set(i18n.keys("both")) <= en, "(%r)" % sorted(set(i18n.keys("both")) - en))
bad = [(c, k) for c in codes for k in i18n.keys(c)
       if i18n.fields(i18n.raw(c, k)) != i18n.fields(i18n.raw("en", k))]
check("same-fields-everywhere", not bad, "(%r)" % bad[:8])
bad = [(c, k) for c in codes for k in i18n.keys(c)
       if isinstance(i18n.raw(c, k), dict) and set(i18n.raw(c, k)) != {"one", "other"}]
check("counted-texts-have-both-forms", not bad, "(%r)" % bad)
bad = [(c, k) for c in codes for k in i18n.keys(c)
       if any(not s.strip() or s != s.strip() for s in (i18n.raw(c, k).values() if isinstance(i18n.raw(c, k), dict)
                                                         else [i18n.raw(c, k)]))]
check("no-blank-or-padded-texts", not bad, "(%r)" % bad[:8])
for c in ("en", "sq", "both"):                     # valid UTF-8 JSON, no byte order mark
    raw = open(os.path.join(HERE, "locales", c + ".json"), "rb").read()
    check("utf8-file:%s" % c, not raw.startswith(b"\xef\xbb\xbf") and bool(json.loads(raw.decode("utf-8"))))

# ---- 2. English fills in --------------------------------------------------------
tmp = tempfile.mkdtemp(prefix="noah-i18n-")
def put(name, text):
    with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
        f.write(text)


put("en.json", json.dumps({"@name": "English", "a": "Hello {name}", "b": "Bread",
                           "c": {"one": "{n} file", "other": "{n} files"}}))
put("xx.json", json.dumps({"@name": "Xx", "a": "Hallo {nam}", "c": {"one": "{n} Datei", "other": "{n} Dateien"}}))
put("yy.json", "{ not json")
put("zz.json", json.dumps(["a list"]))
put("pp.json", json.dumps({"@name": "Pair", "@pair": ["xx", "qq"]}))
out = io.StringIO()
with contextlib.redirect_stdout(out):
    i18n.load(tmp)
    i18n.use("xx")
    got = (i18n.t("a", name="Ann"), i18n.t("b"), i18n.t("b"), i18n.t("c", n=1), i18n.t("c", n=4), i18n.t("nothing"))
said = out.getvalue()
check("loaded-what-is-whole", i18n.codes() == ("en", "xx"), "(%r)" % (i18n.codes(),))
check("damaged-files-said", "yy.json left out" in said and "zz.json left out" in said and "pp left out" in said, said)
check("broken-field-english", got[0] == "Hello Ann", "(%r)" % got[0])
check("missing-text-english", got[1] == got[2] == "Bread")
check("missing-said-once", said.count("xx has no text for b") == 1, said)
check("own-plurals", got[3:5] == ("1 Datei", "4 Dateien"), "(%r)" % (got[3:5],))
check("missing-everywhere-shows-key", got[5] == "nothing")
i18n.use("klingon")
check("unknown-language-default", i18n.current() == i18n.DEFAULT == "en")
i18n.follow(lambda: 1 / 0)
check("broken-source-still-words", i18n.t("b") == "Bread")
put("en.json", "{")                                # no English at all: the keys, never a crash
with contextlib.redirect_stdout(io.StringIO()):
    i18n.load(tmp)
    i18n.use("xx")
    check("no-english-no-crash", i18n.t("b") == "b" and i18n.t("c", n=2) == "2 Dateien")
    i18n.load(os.path.join(tmp, "missing-folder"))
    check("no-files-no-crash", i18n.codes() == () and i18n.t("home.ask") == "home.ask")
i18n.load()

# ---- 3. the files load whatever the locale ---------------------------------------
code = ("import sys; sys.path.insert(0, %r); import i18n; i18n.use('sq'); "
        "print(ascii([i18n.t('prompt.continue'), i18n.t('settings.cat.general'), i18n.t('ctl.choose_conversation')]))" % HERE)
env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "LANG", "PYTHONIOENCODING", "PYTHONUTF8"))}
r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                   env=dict(env, LANG="C", LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0"))
i18n.use("sq")
check("utf8-under-lang-c", r.returncode == 0 and r.stdout.strip() == ascii(
    [i18n.t("prompt.continue"), i18n.t("settings.cat.general"), i18n.t("ctl.choose_conversation")]),
    "(%r %r)" % (r.stdout, r.stderr[-300:]))

# ---- 4. the screens ----------------------------------------------------------------
import models, settings  # noqa: E402

MI = models.ModelInfo
INSTALLED = [MI("llama3.2:3b", 2019393189, "llama", "3.2B", "Q4_K_M", 131072, ("completion",), True, loaded=True),
             MI("nomic-embed-text:latest", 274302450, "nomic-bert", "137M", "F16", 2048, ("embedding",), False,
                why_not="embedding")]
models.discover = lambda: list(INSTALLED)
import noah_ui as ui  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
import numpy as np  # noqa: E402

models._state.update(active="llama3.2:3b", resolved=True)
check("ui-follows-settings", i18n.current() == settings.get("language") == "both")
check("settings-lists-the-files", settings.CHOICES["language"] == (i18n.DEFAULT, i18n.codes()))

# 4a. plurals and the side by side wording
for lang, key, n, want in (("en", "history.questions", 1, "1 question"), ("en", "history.questions", 0, "0 questions"),
                           ("en", "history.questions", 2, "2 questions"), ("sq", "history.questions", 1, "1 pyetje"),
                           ("sq", "chat.docs", 2, "2 dokumente"), ("both", "history.questions", 3, "3 pyetje · 3 questions"),
                           ("both", "lib.pages", 1, "1 faqe · page"), ("both", "diag.n_models", 1, "1 model")):
    settings.put("language", lang)
    check("plural:%s:%s:%d" % (lang, key, n), ui.t(key, n=n) == want, "(%r)" % ui.t(key, n=n))
settings.put("language", "both")
check("keys-not-doubled", str(ui.K("keys.r_name")) == "/r emri")
check("same-word-once", ui.t("models.tokens", n=4096) == "4096 tokens" and ui.t("ctl.title") == "Ndihmë · Help")

# 4b. every screen, recorded: what is drawn, and whether anything was cut
drawn, cut = [], []
_text, _fit = ImageDraw.ImageDraw.text, ui._fit


def text(self, xy, s, *a, **k):
    font = k.get("font") or (a[1] if len(a) > 1 else None)
    drawn.append((xy[0], xy[1], s, font, self.im.size))
    return _text(self, xy, s, *a, **k)


def fit(d, s, font, room):
    out = _fit(d, s, font, room)
    if out != s:
        cut.append((s, out))
    return out


ImageDraw.ImageDraw.text = text
ui._fit = fit
import history  # noqa: E402

store = history.HistoryStore(os.path.join(tempfile.mkdtemp(), "h.db"))
cid = None
for i in range(3):
    cid = store.add_exchange(cid, "Rhine %d?" % i, "Danube, Elbe, Rhône.", "Which one?" if i == 1 else "",
                             model="llama3.2:3b")
cid2 = store.add_exchange(None, "Ëndrra e çiftit", "Ok.", model="llama3.2:3b")
rows = store.list_recent()
L, MP = ui.library, ui.modelimport.Package
docs = [L.Document(1, "pump.pdf", 3_400_000, 12, 12, 11, 30, True, "nomic-embed-text", 0, ("Workshop",), ("llama3.2:3b",)),
        L.Document(2, "bread.pdf", 40_000, 1, 1, 1, 1, False, "", 0)]
colls = [L.Collection(7, "Workshop", (1,), ("llama3.2:3b",)), L.Collection(8, "Kitchen", (2,), ())]
found = [L.Found("/run/noah-usb/sda1/pump.pdf", 3_400_000, "USB STICK"), L.Found("/inbox/x.pdf", 9_000, "Inbox")]
pk = [MP("gguf", "/run/noah-usb/sda1/pocket.gguf", "USB STICK", "pocket:q4", 2_019_000_000, sha256="a" * 64,
         info={"architecture": "llama", "size_label": "3B", "quantization": "Q4_K_M", "context_length": 8192}),
      MP("gguf", "/run/noah-usb/sda1/x.gguf", "USB STICK", "x:q4", 900_000, notes=["no-checksum", "no-template"]),
      MP("ollama", "/run/noah-usb/sda1/m/x", "USB STICK", "nomic:latest", 274_000_000, sha256="b" * 64,
         notes=["embedding"]),
      MP("gguf", "/run/noah-usb/sda1/b.gguf", "USB STICK", "broken:usb", 900_000, problems=["malformed", "split"]),
      MP("unsupported", "/run/noah-usb/sda1/hf", "USB STICK", "hf", 0, problems=["safetensors"])]


def screens():
    """(name, frame) for every screen Noah draws, in the language set now."""
    out = []

    def add(name, view, buf="", status=None):
        ui.view = view
        out.append((name, ui.screen_image(buf, status)))
    add("home", None)
    add("home-typing", None, "Où est le Rhin?")
    add("chat", ui.View("Rhine?", "\n\n".join("Danube %d, Elbe, Rhône." % i for i in range(40)), "Which one?"))
    v = ui.View("Rhine?", "Danube, Elbe.")
    add("chat-short", v)
    for name, lv in (("history", ui.HistoryList(rows, rows[0].id)), ("history-empty", ui.HistoryList([], None)),
                     ("history-off", ui.HistoryList([], None, off=True)),
                     ("history-read", ui.HistoryView(store.get(cid), store.messages(cid))),
                     ("models", ui.ModelList(INSTALLED, "llama3.2:3b")), ("models-empty", ui.ModelList([], None)),
                     ("models-offline", ui.ModelList([], None, offline=True)),
                     ("library", ui.LibraryList(colls, docs, {1})), ("library-empty", ui.LibraryList([], [], set())),
                     ("import", ui.ImportList(found, {("pump.pdf", 3_400_000)})), ("import-empty", ui.ImportList([], set())),
                     ("usb", ui.ModelUsbList(pk, {"pocket:q4"})), ("usb-empty", ui.ModelUsbList([], set()))):
        add(name, lv)
    ui._controls["open"] = True                  # the F1 box over each kind of screen
    for name, lv, buf in (("home", None, "Où est le Rhin?"),
                          ("chat", ui.View("Rhine?", "\n\n".join("Danube %d, Elbe." % i for i in range(40)), ""), ""),
                          ("read", ui.HistoryView(store.get(cid), store.messages(cid)), ""),
                          ("history", ui.HistoryList(rows, rows[0].id), ""),
                          ("settings", ui.SettingsList("general"), ""),
                          ("models", ui.ModelList(INSTALLED, "llama3.2:3b"), ""),
                          ("usb", ui.ModelUsbList(pk, set()), ""),
                          ("library", ui.LibraryList(colls, docs, {1}), ""),
                          ("import", ui.ImportList(found, set()), "")):
        add("controls-" + name, lv, buf)
    ui.view = ui.InfoView("Info", [("a", "b")] * 40)
    out.append(("controls-info", ui.screen_image()))
    ui._controls["open"] = False
    lib_off = ui.LibraryList([], [], set())
    lib_off.off = True
    add("library-off", lib_off)
    for name in ui.SETTINGS_PAGES:
        add("settings-" + name, ui.SettingsList(name))
    real_show = ui.show_info
    ui.show_info = lambda title, r: out.append(("info-" + str(title)[:12], (setattr(ui, "view", ui.InfoView(title, r)),
                                                                         ui.screen_image())[1]))
    ui.show_model_info(INSTALLED[0])
    ui.show_model_info(INSTALLED[1])
    ui.show_info(ui.t("settings.row.diagnostics"), [(lab, "x   ✓") for lab, _, _ in ui.diagnose()])
    ui.show_info = real_show
    ui.view = None
    out.append(("boot", ui.boot_image(2)))
    ui.draw_off_screen()
    out.append(("off", ui.EPD.buf.copy()))
    return out


# every status Noah can show, with the longest names a status shows
far = "x" * 60
def statuses():
    out = [v for k, v in vars(ui).items() if isinstance(v, ui.Msg) and k.isupper()]
    out += [ui.model_status(k, far, far) for k in ("loading", "using", "same", "not-chat", "gone", "memory", "timeout",
                                                   "error", "offline", "active", "needed", "remove", "removed",
                                                   "not-removed", "resume-offer", "resume-none", "resume-offer-load",
                                                   "startup-gone", "startup-fallback")]
    out += [ui.lib_status(k, far + ".pdf", n=1200, m=330) for k in (
        "on", "via", "off", "assigned", "unassigned", "in", "out", "importing", "imported", "partial", "words", "all",
        "rebuilt", "rebuilt-some", "damaged", "encrypted", "too-large", "no-text", "duplicate", "timeout", "full",
        "disk", "missing", "error", "not-pdf")]
    out += [ui.mi_status(k, far, 100) for k in (
        "copy", "verify", "upload", "create", "installed", "replace", "unchecked", "malformed", "unsupported", "split",
        "safetensors", "checksum", "removed", "disk", "cancelled", "ollama", "offline", "too-large", "name",
        "verify-failed", "error", "something-new")]
    out += [ui.confirm_text("A conversation title that goes on and on and on " * 3),
            ui.E("diag.attention", bad=12, total=12), ui.Msg("diag.all_ok"), ui.prompt_status(),
            "%s  %s 4800/6000" % (ui.lib_status("importing", far), ui.t("progress.part")), "%s  180s" % ui.THINKING]
    return out


M, W = ui.M, ui.W
SHOTS = os.path.join(stubs.TEST_DIR, "shots")
os.makedirs(SHOTS, exist_ok=True)
GROUPS = {k.split(".")[0] for k in i18n.keys("en")}
KEYS_ON_THE_KEYBOARD = re.compile(r"\b(Delete|Home|End|PgUp|PgDn)\b")   # printed on the keys
sizes = {}
for lang in i18n.codes():
    settings.put("language", lang)
    drawn.clear(), cut.clear()
    shot = screens()
    for s in statuses():
        ui.input_image("", s)                    # the text box's status line
        ui.view = ui.SettingsList("main")
        ui.input_image("", s)                    # a page's footer
        ui.view = None
    sizes[lang] = len(shot)
    full = [x for x in drawn if x[4][0] == W]
    outside = [(round(x), s) for x, y, s, f, size in full
               if s.strip() and (x < M - 2 or x + ImageDraw.Draw(Image.new("L", (8, 8))).textlength(s, font=f) > W - M + 2)]
    check("inside-the-margins:%s" % lang, not outside, "(%r)" % outside[:6])
    # nothing the catalogs say is cut: only names longer than a status allows, which _short already ended with "…"
    words_cut = [(s, o) for s, o in cut if "x" * 20 not in s and "A conversation title" not in s]
    check("no-words-cut:%s" % lang, not words_cut, "(%r)" % words_cut[:5])
    raw_keys = [s for *_, s, f, z in drawn if re.fullmatch(r"[a-z_]+\.[a-z0-9_.\-]+", s.strip())
                and s.split(".")[0] in GROUPS]
    check("no-raw-keys:%s" % lang, not raw_keys, "(%r)" % raw_keys[:5])
    texts = [s for *_, s, f, z in drawn]
    if lang == "en":
        alb = [s for s in texts if ALB.search(s) and not any(n in s for n in ("Rhône", "Ëndrra", "Où"))]
        check("english-screens-have-no-albanian", not alb, "(%r)" % alb[:6])
    if lang == "sq":
        eng = [s for s in texts if ENG.search(KEYS_ON_THE_KEYBOARD.sub("", s)) and "Which one?" not in s]
        check("albanian-screens-have-no-english", not eng, "(%r)" % eng[:6])
    for name, frame in shot:
        Image.fromarray(frame).save(os.path.join(SHOTS, "i18n_%s_%s.png" % (lang, name)))
check("every-screen-drawn", len(set(sizes.values())) == 1 and min(sizes.values()) > 30, "(%r)" % sizes)

# 4c. names and titles are shown as they are, in every language
for lang in i18n.codes():
    settings.put("language", lang)
    drawn.clear()
    ui.view = ui.HistoryList(rows, None)
    ui.screen_image()
    ui.view = ui.ModelList(INSTALLED, "llama3.2:3b")
    ui.screen_image()
    shown = " ".join(s for *_, s, f, z in drawn)
    check("names-as-they-are:%s" % lang, "Ëndrra e çiftit" in shown and "nomic-embed-text:latest" in shown
          and "Ëndrra e çiftit" in str(ui.confirm_text("Ëndrra e çiftit"))
          and "qwen2.5:0.5b" in str(ui.model_status("loading", "qwen2.5:0.5b")))
hv = ui.HistoryView(store.get(cid), store.messages(cid))
settings.put("language", "en")
drawn.clear()
ui.view = hv
ui.screen_image()
check("saved-conversation-not-translated", "Danube, Elbe, Rhône." in [s for *_, s, f, z in drawn]
      and "Rhine 0?" in [s for *_, s, f, z in drawn])
ImageDraw.ImageDraw.text, ui._fit = _text, _fit

# ---- 5. ë and ç: real glyphs in every font the screens use ---------------------------
fonts = {k: v for k, v in vars(ui).items() if isinstance(v, ImageFont.FreeTypeFont)}
chars = sorted({ch for c in i18n.codes() for k in i18n.keys(c)
                for s in (i18n.raw(c, k).values() if isinstance(i18n.raw(c, k), dict) else [i18n.raw(c, k)])
                for ch in s if not ch.isspace()})


def mask(font, ch):
    m = font.getmask(ch)
    return m.size, bytes(m)


missing = []
for fname, font in fonts.items():
    box = mask(font, "󰀀")               # no glyph there: the empty box
    for ch in chars:
        if mask(font, ch) == box:
            missing.append((fname, ch))
check("every-character-has-a-glyph", not missing and len(fonts) > 8, "(%r)" % missing[:10])
check("e-and-c-marks-drawn", all(mask(f, a) != mask(f, b) for f in fonts.values()
                                 for a, b in (("ë", "e"), ("ç", "c"), ("Ë", "E"), ("Ç", "C"))))
def panel(ch, font):
    """A character as the panel shows it: black or white (noah_ui._np)."""
    im = Image.new("L", (120, 120), 255)
    ImageDraw.Draw(im).text((10, 10), ch, font=font, fill=0)
    return ui._np(im) == 0


for a, b in (("ë", "e"), ("ç", "c")):
    marks = min(int((panel(a, f) & ~panel(b, f)).sum()) for f in (ui.F_SUB, ui.F_HINT, ui.F_FOOT, ui.F_SET_SUB))
    check("marks-survive-the-panel:%s" % a, marks >= 8, "(%d px)" % marks)

# ---- 6. the boot splash says what noah_ui says, pixel for pixel ------------------------
import noah_splash  # noqa: E402

for lang in i18n.codes():
    settings.put("language", lang)
    for size in ("normal", "xlarge", "large"):   # (Extra large: bigger there too)
        settings.put("text_size", size)
        ui.apply_display()
        check("splash-same-as-ui:%s:%s" % (lang, size), noah_splash._language() == lang
              and np.array_equal(noah_splash.boot_image(1), ui.boot_image(1)) and i18n.current() == lang)
    settings.put("text_size", "normal")
    ui.apply_display()
with open(settings.models.SETTINGS_PATH) as f:
    keep = f.read()
for text_ in ("{ broken", json.dumps({"language": ["sq"]}), json.dumps({"language": "klingon"})):
    with open(settings.models.SETTINGS_PATH, "w") as f:
        f.write(text_)
    check("splash-damaged-settings-default:%s" % text_[:10], noah_splash._language() == i18n.DEFAULT)
with open(settings.models.SETTINGS_PATH, "w") as f:
    f.write(keep)
models._state["settings"] = None

# ---- 7. changing it in Settings: at once, one DU pass, kept across a restart ----------------
settings.put("language", "both")
EPD = ui.EPD
ui.view = ui.SettingsList("general")
ui.redraw("", None, deep=False)
before = EPD.screen.copy()
loads = []
_load = EPD._load
EPD._load = lambda img, x=0, y=0, addr=None: (loads.append((y, img.shape[0])), _load(img, x, y, addr))[1]
n0 = len(EPD.log)
row = ui.view.rows[0]
status = ui._change(row, +1)
EPD._load = _load
new = EPD.log[n0:]
check("change-applies-at-once", settings.get("language") == "sq" and i18n.current() == "sq"
      and ui.view.rows[0].text() == "Gjuha" and ui._value("language") == "Shqip",
      "(%r %r %r %r %r)" % (settings.get("language"), i18n.current(), ui.view.rows[0].text(), ui._value("language"),
                            str(status)))
check("change-one-du-pass", len(new) == 1 and new[0][0] == ui.MODE_DU, "(%r)" % new)
check("change-screen-is-the-new-page", np.array_equal(EPD.screen, ui.screen_image("", status)))
check("change-sends-only-what-changed", 0 < sum(h for _, h in loads) < ui.H and (before != EPD.screen).any(),
      "(%r)" % loads)
check("change-says-saved-in-the-new-language", str(status) == "U ruajt", "(%r %r)" % (str(status), settings._unsaved))
check("home-slot-redrawn-later", ui._home_loaded is False)
check("change-kept-on-disk", json.load(open(settings.models.SETTINGS_PATH))["language"] == "sq")
models._state["settings"] = None                    # as after a restart: read from the file again
check("kept-across-restart", settings.get("language") == "sq" and ui.t("prompt.continue") == "Bëj një pyetje pasuese",
      "(%r %r)" % (settings.get("language"), ui.t("prompt.continue")))
code = ("import sys; sys.path.insert(0, %r); import i18n, settings; i18n.follow(lambda: settings.get('language')); "
        "print(i18n.current(), ascii(i18n.t('chat.title')))" % HERE)
r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=dict(os.environ))
last = (r.stdout.strip().splitlines() or [""])[-1]
check("kept-in-a-new-process", last.split() == ["sq", ascii("Biseda")], "(%r %r)" % (r.stdout, r.stderr[-300:]))
ui._change(ui.view.rows[0], +1)
check("round-to-english", settings.get("language") == "en" and ui.t("prompt.continue") == "Ask a follow-up")
settings.put("refresh", "clean"), ui.apply_display()   # the user's cleaner refresh: GC16 halves, as for a page
n0 = len(EPD.log)
ui._change(ui.view.rows[0], +1)
check("clean-refresh-respected", [m for m, *_ in EPD.log[n0:]] == [ui.MODE_GC16, ui.MODE_GC16])
settings.put("refresh", "balanced"), ui.apply_display()
ui.view = None

# ---- 8. the interface language is not the answer's ------------------------------------------
import assistant, translator  # noqa: E402

for name in ("assistant.py", "translator.py", "retrieval.py", "safety.py"):
    src = open(os.path.join(HERE, name), encoding="utf-8").read()
    check("no-ui-language-in:%s" % name, "i18n" not in src and 'get("language")' not in src
          and "import settings" not in src and "noah_ui" not in src)
sent, mt = [], []


class Resp:
    status_code = 200

    def __init__(self, d):
        self._d = d

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def post(url, *a, **k):
    sent.append(json.dumps([k.get("json"), k.get("data")], sort_keys=True, default=str))
    return Resp({"message": {"content": "Madrid is the capital of Spain."}} if url.endswith("/api/chat")
                else {"response": "GENERAL"})


assistant.requests.post = models.requests.post = post
real_mt = translator.sq_to_en, translator.en_to_sq, translator.loaded
translator.loaded = lambda: True                    # (never load the real translator here)
translator.sq_to_en = lambda s, *a, **k: mt.append(("sq>en", s)) or "What is the capital of Spain?"
translator.en_to_sq = lambda s, *a, **k: mt.append(("en>sq", s)) or "Madridi është kryeqyteti i Spanjës."
seen = {}
for lang in ("sq", "en", "both"):
    settings.put("language", lang)
    for q in ("What is the capital of Spain?", "Cili është kryeqyteti i Spanjës?"):
        del sent[:], mt[:]
        r_ = assistant.converse(q, assistant.Conversation())
        seen[lang, q] = (r_.body, list(sent), list(mt))
check("english-question-english-answer-in-albanian-ui",
      seen["sq", "What is the capital of Spain?"][0] == "Madrid is the capital of Spain."
      and not seen["sq", "What is the capital of Spain?"][2], "(%r)" % (seen["sq", "What is the capital of Spain?"],))
check("question-in-the-model-request-as-typed", any("What is the capital of Spain?" in s
                                                    for s in seen["sq", "What is the capital of Spain?"][1]))
check("answers-same-in-every-ui-language", all(seen[lang, q] == seen["en", q] for lang in ("sq", "both")
                                               for q in ("What is the capital of Spain?", "Cili është kryeqyteti i Spanjës?")))
translator.sq_to_en, translator.en_to_sq, translator.loaded = real_mt
settings.put("language", "both")

store.close()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
os._exit(1 if fails else 0)
