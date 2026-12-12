"""The Settings screen: the saved values (missing, damaged, wrong, unwritable),
what the device reports, the two languages, every text size, and the screens
through the real keyboard loop (drafts, refreshes, confirmations, History off,
automatic sleep), then restarts in separate processes. Fake panel and model,
no hardware, no ollama.
    python3 tests/settings_test.py   (exit code 1 on any failure)"""
import json, os, pty, re, subprocess, sys, tempfile, threading, time, traceback, _thread

TESTS = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-set-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "cfg", "settings.json")
os.environ["NOAH_SYSFS"], os.environ["NOAH_PROCFS"] = os.path.join(WORK, "sys"), os.path.join(WORK, "proc")
import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail if not ok else ""), flush=True)
    if not ok:
        fails.append(name)


import models, settings, sysinfo  # noqa: E402

CFG = os.environ["NOAH_SETTINGS"]


def restart():
    """As after a restart: nothing kept in memory."""
    models.reset_for_tests()
    settings._unsaved.clear()


def on_disk():
    try:
        return json.load(open(CFG))
    except (OSError, ValueError):
        return None


def write(text):
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    open(CFG, "w").write(text)
    restart()


DEFAULTS = {k: v[0] for k, v in settings.CHOICES.items()}
now = lambda: {k: settings.get(k) for k in settings.CHOICES}

# ---- 1. the values ------------------------------------------------------------
check("defaults-valid", all(settings._valid(k, d) for k, d in DEFAULTS.items()))
check("no-file-defaults", now() == DEFAULTS and on_disk() is None)
for name, text in (("empty", ""), ("not-json", "{\"language\": "), ("a-list", "[1, 2]"), ("null", "null"), ("binary", "\x00\x01")):
    write(text)
    check("damaged-file-defaults:%s" % name, now() == DEFAULTS)
bad = {"language": "klingon", "text_size": 40, "line_spacing": None, "bold_text": "yes", "startup": ["new"],
       "refresh": {"a": 1}, "sleep_after": -5, "save_history": 0, "unknown": "kept"}
write(json.dumps(bad))
check("wrong-values-defaults", now() == DEFAULTS, "(%r)" % now())
write(json.dumps({"sleep_after": False, "bold_text": 1}))
check("types-are-strict", settings.get("sleep_after") == 0 and settings.get("sleep_after") is not False
      and settings.get("bold_text") is False)
write(json.dumps({"model": "llama3.2:3b", "token_factor": {"llama3.2:3b": 1.0}, "language": "sq", "text_size": "huge"}))
check("good-value-next-to-a-bad-one", settings.get("language") == "sq" and settings.get("text_size") == "normal")
check("put-saves", settings.put("text_size", "large") is True and on_disk()["text_size"] == "large")
check("model-choice-untouched", on_disk()["model"] == "llama3.2:3b" and on_disk()["token_factor"] == {"llama3.2:3b": 1.0})
models.store(model="qwen2.5:0.5b")
restart()
check("after-a-restart", settings.get("text_size") == "large" and settings.get("language") == "sq"
      and models.saved_model() == "qwen2.5:0.5b")
check("owner-only", (os.stat(CFG).st_mode & 0o777) == 0o600)
for k, v in (("language", "xx"), ("sleep_after", 7), ("save_history", 1)):
    try:
        settings.put(k, v)
        check("put-refuses:%s" % k, False)
    except ValueError:
        check("put-refuses:%s" % k, settings.get(k) in settings.CHOICES[k][1])
for k, (d, allowed) in settings.CHOICES.items():
    seen = []
    for _ in allowed:
        seen.append(settings.step(k))
        settings.put(k, seen[-1])
    check("step-goes-round:%s" % k, len(set(seen)) == len(allowed))
real_store = models.store


def full(**kw):
    raise OSError(28, "No space left on device")


before = on_disk()
models.store = full
check("full-disk-still-used", settings.put("text_size", "small") is False and settings.get("text_size") == "small"
      and on_disk() == before)
models.store = real_store
restart()
check("full-disk-gone-after-restart", settings.get("text_size") != "small")
write(json.dumps({}))

# ---- 2. what the device reports ------------------------------------------------
check("nothing-reported-nothing-claimed", sysinfo.battery() is None and sysinfo.power_draw() is None
      and sysinfo.temperature() is None and sysinfo.can_suspend() is False and sysinfo.memory() is None
      and sysinfo.uptime() is None and sysinfo.keyboards() == [])


def put(path, text):
    p = os.path.join(WORK, path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


put("sys/power/state", "freeze mem\n")
H = "sys/bus/i2c/drivers/ina3221/1-0040/hwmon/hwmon1/"
for n, (lab, mv, ma) in enumerate((("VDD_IN", 5064, 1040), ("VDD_SOC", 5064, 288)), 1):
    put(H + "in%d_label" % n, lab + "\n"); put(H + "in%d_input" % n, "%d\n" % mv); put(H + "curr%d_input" % n, "%d\n" % ma)
put("sys/class/thermal/thermal_zone0/temp", "53312\n")
put("sys/class/thermal/thermal_zone1/temp", "-256000\n")
put("sys/class/thermal/thermal_zone2/temp", "")
put("sys/class/power_supply/hid-kb/type", "Battery\n")
put("sys/class/power_supply/hid-kb/scope", "Device\n")
put("sys/class/power_supply/hid-kb/capacity", "90\n")
put("proc/device-tree/model", "NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super\0")
put("proc/meminfo", "MemTotal:        7802880 kB\nMemAvailable:    2700000 kB\n")
put("proc/uptime", "93784.5 1.0\n")
put("proc/bus/input/devices", 'N: Name="gpio-keys"\nH: Handlers=kbd event0 \n\n'
    'N: Name="WirelessKeyboard"\nH: Handlers=sysrq kbd leds event5 \n\n')
check("power-draw", abs(sysinfo.power_draw() - 5.2666) < 0.01, "(%r)" % sysinfo.power_draw())
check("temperature-ignores-bad-sensors", sysinfo.temperature() == 53.312)
real_open = open
sysinfo.open = lambda p, *a, **k: (_ for _ in ()).throw(TypeError("can't concat NoneType to bytes"))     if str(p).endswith("zone1/temp") else real_open(p, *a, **k)      # as the Jetson's idle zones do
check("idle-jetson-sensor", sysinfo.temperature() == 53.312)
del sysinfo.open
check("keyboard-battery-is-not-noahs", sysinfo.battery() is None)
check("can-suspend", sysinfo.can_suspend())
check("hardware-name", sysinfo.hardware() == "Jetson Orin Nano Super", "(%r)" % sysinfo.hardware())
check("memory", sysinfo.memory() == (2700000 * 1024, 7802880 * 1024))
check("keyboards", sysinfo.keyboards() == ["WirelessKeyboard"], "(%r)" % sysinfo.keyboards())
check("durations", [sysinfo.duration(x) for x in (59, 360, 7500, 93784)] == ["0 min", "6 min", "2 h 5 min", "1 d 2 h"])
check("sizes", [sysinfo.size(x) for x in (None, 900, 2_500_000, 3_400_000_000)] == ["", "1 KB", "2 MB", "3.4 GB"],
      "(%r)" % [sysinfo.size(x) for x in (None, 900, 2_500_000, 3_400_000_000)])
put("sys/class/power_supply/ups/type", "Battery\n")
put("sys/class/power_supply/ups/capacity", "71\n")
put("sys/class/power_supply/ups/status", "Discharging\n")
check("a-real-battery-is-shown", sysinfo.battery() == {"percent": 71, "status": "Discharging"})
put("sys/class/power_supply/ups/capacity", "250\n")
check("impossible-battery-is-not", sysinfo.battery() is None)

# ---- 3. the screens, drawn ---------------------------------------------------------
master, slave = pty.openpty()
os.dup2(slave, 0)
import assistant  # noqa: E402

MI = models.ModelInfo
INSTALLED = [MI("llama3.2:3b", 2019393189, "llama", "3.2B", "Q4_K_M", 131072, ("completion",), True, loaded=True),
             MI("nomic-embed-text:latest", 274302450, "nomic-bert", "137M", "F16", 2048, ("embedding",), False,
                why_not="embedding")]
OFFLINE = [False]


def discover():
    if OFFLINE[0]:
        raise models.ModelError("offline")
    return list(INSTALLED)


models.discover = discover
LONG = "\n\n".join("Paragraph %d about rivers, which carry water from the hills down to the sea." % i for i in range(1, 30))


class Resp:
    status_code = 200

    def __init__(self, d):
        self._d = d

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def post(url, *a, **k):
    return Resp({"message": {"content": LONG}} if url.endswith("/api/chat") else {"response": "GENERAL"})


assistant.requests.post = post
models.requests.post = post
import noah_ui as ui  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

models._state.update(active="llama3.2:3b", resolved=True)
d = ImageDraw.Draw(Image.new("L", (8, 8)))
ROOM = ui.W - 2 * ui.M

# 3a. the languages (locales/*.json, i18n.py): every kept text, in each language
texts = {k: v for k, v in vars(ui).items() if isinstance(v, (ui.Msg, ui.Keys)) and k.isupper()}
check("interface-texts-found", len(texts) > 60, "(%d)" % len(texts))
ALB = re.compile(r"[ëç]|\b(dhe|ose|për|nuk|numrin|shkruaj|kthehu|faqja|bised|fshi)\b", re.IGNORECASE)
ENG = re.compile(r"\b(the|and|type|press|open|back|page|delete|number|your|not|can't|could)\b", re.IGNORECASE)
settings.put("language", "en")
left = {k: str(t) for k, t in texts.items() if " · " in str(t) or ALB.search(str(t))}
check("english-has-no-albanian", not left, "(%r)" % dict(list(left.items())[:5]))
settings.put("language", "sq")
left = {k: str(t) for k, t in texts.items() if " · " in str(t) or ENG.search(str(t))}
check("albanian-has-no-english", not left, "(%r)" % dict(list(left.items())[:5]))
check("every-text-stays", all(str(t).strip() for t in texts.values()))
for lang, got, want in (
        ("en", lambda: ui.t("chat.exchange_of", i=3, n=5), "Reply 3/5"),
        ("sq", lambda: ui.t("chat.exchange_of", i=3, n=5), "Përgjigjja 3/5"),
        ("both", lambda: ui.t("chat.exchange_of", i=3, n=5), "Përgjigjja · Reply 3/5"),
        ("en", lambda: ui.t("chat.title"), "Chat"), ("sq", lambda: ui.t("chat.title"), "Biseda"),
        ("en", ui.controls_hint, "⊞  Help    Tab  Menu"), ("sq", ui.controls_hint, "⊞  Ndihmë    Tab  Menyja"),
        ("both", ui.controls_hint, "⊞  Ndihmë    Tab  Menyja"),
        ("en", lambda: "%s  ·  %s" % (ui.t("lib.pages", n=3), ui.t("lib.parts", n=12)), "3 pages  ·  12 parts"),
        ("both", lambda: ui.t("lib.pages", n=1), "1 faqe · page"),
        ("sq", lambda: ui.t("chat.you"), "Ti"), ("en", lambda: ui.t("chat.you"), "You"),
        ("both", lambda: ui.t("chat.you"), "Ti · You"),
        ("sq", lambda: ui.t("chat.docs", n=1), "1 dokument"),
        ("en", lambda: "%s  %s 3/9" % (ui.lib_status("importing", "a.pdf"), ui.t("progress.page")), "Importing a.pdf  page 3/9"),
        ("sq", lambda: "%s  42s" % ui.THINKING, "Duke menduar…  42s"),
        ("en", lambda: ui.t("ctl.use"), "Use it in a new chat"), ("sq", lambda: ui.t("ctl.use"), "Përdor, bisedë e re")):
    settings.put("language", lang)
    check("words:%s:%s" % (lang, want[:22]), got() == want, "(%r)" % got())
settings.put("language", "en")
check("delete-names-it-in-english", str(ui.confirm_text("My trip")) == "Delete «My trip»? yes + ENTER")
check("tick-kept", ui.t("usb.checksum") == "✓ checksum")
settings.put("language", "both")
check("same-word-once", ui.t("diag.ollama") == "Ollama")
# statuses of every kind fit the line in every language
kinds = [(ui.model_status, k) for k in ("loading", "using", "same", "not-chat", "gone", "memory", "timeout", "error", "active",
                                        "needed", "remove", "removed", "not-removed", "resume-offer", "resume-none",
                                        "resume-offer-load", "startup-gone", "startup-fallback")]
kinds += [(ui.lib_status, k) for k in ("on", "via", "off", "assigned", "imported", "partial", "damaged", "encrypted", "no-text")]
kinds += [(ui.mi_status, k) for k in ("copy", "installed", "replace", "unchecked", "checksum", "removed", "disk")]
for lang in ("both", "sq", "en"):
    settings.put("language", lang)
    wide = [(fn.__name__, k) for fn, k in kinds
            if d.textlength("⚠ " + str(fn(k, "mistral-nemo:12b")), font=ui.F_LABEL) > ROOM]
    check("statuses-fit:%s" % lang, not wide, "(%r)" % wide)
    wide = [k for k, t in texts.items()
            if d.textlength(str(t), font=ui.F_FOOT) > ROOM + (40 if "CHOOSE" in k else 0)]
    check("texts-fit:%s" % lang, not wide, "(%r)" % wide)

# 3b. every page, language: rows fit, labels and values do not meet, all reachable
for lang in ("both", "sq", "en"):
    settings.put("language", lang)
    for name in ui.SETTINGS_PAGES:
        v = ui.view = ui.SettingsList(name)
        ui.screen_image()
        arrows = 2 * (d.textlength("▶", font=ui.F_ASK) + ui.VALUE_GAP)
        meet = [r.label for r in v.rows if d.textlength(r.text(), font=ui.F_SET_ROW if r.act else ui.F_BODY)
                + (d.textlength(ui._value(r.key), font=ui.F_ASK) + arrows if r.key
                   else d.textlength(ui._shown(r.value), font=ui.F_BODY))
                + (90 if r.act and not r.key else 40) + (108 if name == "main" else 20) > ROOM]
        check("page:%s:%s" % (lang, name), v.rows and len(v.pages) == 1 and not meet, "(%r, %d pages)" % (meet, len(v.pages)))
ui.view = None
settings.put("language", "both")
settings.put("language", "en")
check("seven-categories", [ui.t("settings.cat." + c) for c in ui.CATEGORIES] == [
    "General", "AI Models", "Knowledge Library", "Display", "Power", "Storage & Privacy", "About Noah"])
unnamed = []
for k, (_, allowed) in settings.CHOICES.items():
    was = settings.get(k)
    for a in allowed:
        settings.put(k, a)
        if ui._value(k).startswith("settings.") or not ui._value(k).strip():
            unnamed.append((k, a))
    settings.put(k, was)
check("every-value-has-a-name", not unnamed, "(%r)" % unnamed)
# the General page and the values, as asked for (2026-12-12)
for lang, main_, rows_, sizes, starts in (
        ("en", "Language, text size, start screen", ["Language", "Text size", "Start screen"],
         ["Small", "Normal", "Large", "Extra large"], ["New chat", "Last chat", "History"]),
        ("sq", "Gjuha, madhësia e tekstit, ekrani i nisjes", ["Gjuha", "Madhësia e tekstit", "Ekrani i nisjes"],
         ["I vogël", "Normal", "I madh", "Shumë i madh"], ["Bisedë e re", "Biseda e fundit", "Historia"])):
    settings.put("language", lang)
    general = ui.SETTINGS_PAGES["general"]()
    check("general-page:%s" % lang, ui.t("settings.cat_under.general") == main_ and [r.text() for r in general] == rows_
          and [r.under() for r in general] == [None] * 3, "(%r)" % [(r.text(), r.under()) for r in general])
    for k, want in (("text_size", sizes), ("startup", starts)):
        was, got = settings.get(k), []
        for a in settings.CHOICES[k][1]:
            settings.put(k, a)
            got.append(ui._value(k))
        settings.put(k, was)
        check("values:%s:%s" % (lang, k), got == want, "(%r)" % got)
    small = []                                   # every value of every setting starts with a capital
    for k, (_, allowed) in settings.CHOICES.items():
        if k == "language":
            continue
        was = settings.get(k)
        for a in allowed:
            settings.put(k, a)
            small += [(k, a)] if ui._value(k)[0] != ui._value(k)[0].upper() else []
        settings.put(k, was)
    check("values-capitalised:%s" % lang, not small, "(%r)" % small)
settings.put("language", "en")
from PIL import ImageDraw as _ID  # noqa: E402
_drawn, _real_text = [], _ID.ImageDraw.text
_ID.ImageDraw.text = lambda self, xy, s, *a, **k: (_drawn.append((xy, s)), _real_text(self, xy, s, *a, **k))[1]
try:
    for name in ui.SETTINGS_PAGES:
        ui.view = ui.SettingsList(name)
        del _drawn[:]
        ui.screen_image()
        said = [s for _, s in _drawn]
        for r in [r for r in ui.view.rows if r.key]:   # ◀ value ▶, on one line, in this order
            line = sorted((xy[0], s) for xy, s in _drawn if xy[1] == next(y for (_, y), s in _drawn if s == ui._value(r.key)
                          and [1 for (_, y2), s2 in _drawn if y2 == y and s2 == "◀"]))
            arrows = [s for _, s in line if s in ("◀", "▶", ui._value(r.key))]
            check("arrows-around-the-value:%s:%s" % (name, r.key), arrows == ["◀", ui._value(r.key), "▶"], "(%r)" % line)
        check("arrows-only-on-values:%s" % name, said.count("◀") == said.count("▶") == sum(1 for r in ui.view.rows if r.key))
        check("no-mark-and-no-keys:%s" % name, "Noah" not in said and not [s for s in said if re.search(r"ENTER|BACKSPACE|↑", s)]
              and said[-4:] == ["Help", "Tab", "Menu"][-4:] or said[-3:] == ["Help", "Tab", "Menu"], "(%r)" % said[-5:])
        f = ui.screen_image()
        check("no-rule-over-the-footer:%s" % name, not (f[ui.SET_RULE - 2:ui.SET_RULE + 4, ui.M:ui.W - ui.M] == 0).any())
finally:
    _ID.ImageDraw.text = _real_text
logo, ui.LOGO = ui.LOGO, ui.Image.new("L", (680, 125), 0)   # (the wordmark's file is only on the device)
for v in (ui.SettingsList("general"), ui.ModelList([], None), ui.ModelUsbList([], set()), ui.LibraryList([], [], set()),
          ui.ImportList([], set()), ui.InfoView("x", [("a", "b")])):
    ui.view = v
    f = ui.screen_image()
    check("no-mark-top-right:%s" % type(v).__name__, not (f[40:110, ui.W - ui.M - 330:ui.W - ui.M - 110] == 0).any())
    check("no-rule-over-the-footer:%s" % type(v).__name__, not (f[ui.SET_RULE - 2:ui.SET_RULE + 4, ui.M:ui.W - ui.M] == 0).any())
ui.LOGO = logo
del _drawn[:]
_ID.ImageDraw.text = lambda self, xy, s, *a, **k: (_drawn.append((xy, s)), _real_text(self, xy, s, *a, **k))[1]
ui.view = ui.ImportList([], set())
ui.screen_image()
_ID.ImageDraw.text = _real_text
check("empty-import-says-where", ui.t("import.where") in [s for _, s in _drawn], "(%r)" % [s for _, s in _drawn])
ui.view = None
settings.put("language", "both")
rows = [r for n in ui.SETTINGS_PAGES for r in ui.SETTINGS_PAGES[n]()]
check("every-numbered-row-does-something", all(callable(r.act) or r.key in settings.CHOICES for r in rows if r.act))
check("every-setting-has-a-row", {r.key for r in rows if r.key} == set(settings.CHOICES))
put("sys/power/state", "freeze\n")
check("no-suspend-no-sleep-row", not any(r.key == "sleep_after" for r in ui._page_power()) and not ui._sleep_due(1e9))
put("sys/power/state", "freeze mem\n")
lab = lambda page: [r.label for r in page()]
keep = ui.HISTORY, ui.LIBRARY
ui.HISTORY = None
check("history-off-in-service", not any("history" in x.lower() or "Save" in x for x in lab(ui._page_privacy)))
ui.LIBRARY = None
check("library-off-in-service", [bool(r.act) for r in ui._page_library()] == [False])
ui.HISTORY, ui.LIBRARY = keep
check("empty-library-only-import", lab(ui._page_library) == ["settings.row.pdf_documents", "settings.row.import_pdfs"])
OFFLINE[0] = True
check("offline-pages-still-open", ui._page_models() and ui._page_privacy() and ui._page_about() and
      not any(x == "settings.row.model_details" for x in lab(ui._page_models)))
bad_ = {a: ok for a, ok, _ in ui.diagnose()}
check("diagnostics-find-a-dead-ollama", bad_["Ollama"] is False and bad_["Modeli · Model"] is False
      and bad_["Historia · History"] is True, "(%r)" % bad_)
OFFLINE[0] = False
good = ui.diagnose()
check("diagnostics-list", len(good) == 12 and len(ui.InfoView("", good).pages) == 1)
settings.put("language", "en")
info = {}
real_show, ui.show_info = ui.show_info, lambda t, r: info.update(r)
ui.show_model_info(INSTALLED[0])
check("model-details", info.get("Name") == "llama3.2:3b" and info.get("Context in Noah") == "4096 tokens"
      and info.get("In use") == "yes" and info.get("Quantization") == "Q4_K_M", "(%r)" % info)
info.clear()
ui.show_model_info(INSTALLED[1])
check("search-model-details", info.get("For conversations") == "no, search only" and "Context in Noah" not in info)
ui.show_info = real_show
settings.put("language", "both")

# 3b2. the look: full page, the selected row black, what is typed in the footer
ui.view = ui.SettingsList("main")
f = ui.screen_image()
y = ui.SET_Y
check("first-category-selected", ui.view.sel == 0 and (f[y + 20:y + 120, ui.M:ui.W - ui.M] == 0).mean() > 0.8
      and (f[y + ui.view.row_h + 20:y + ui.view.row_h + 120, ui.M:ui.W - ui.M] == 0).mean() < 0.15)
check("seven-on-one-page", len(ui.view.pages) == 1 and ui.SET_Y + 7 * ui.view.row_h <= ui.SET_RULE)
check("every-category-has-icon-and-line", all(ui.icons.mask(n, 54).getextrema()[1] > 200
                                              and ui.i18n.has("settings.cat_under." + n) for n in ui.CATEGORIES))
check("every-choice-has-a-line", not [r.label for n in ui.SETTINGS_PAGES if n != "general"
                                     for r in ui.SETTINGS_PAGES[n]() if r.act and not r.under()])   # (General: none)
ink_x = (f[ui.SET_FOOT_Y:ui.SET_FOOT_Y + ui.SET_FOOT_H] == 0).any(axis=0).nonzero()[0]
check("keys-on-the-right", abs(ink_x[-1] - (ui.W - ui.M)) < 8 and ink_x[0] > ui.M + 100, "(%d..%d)" % (ink_x[0], ink_x[-1]))
g = ui.screen_image("12")
check("typing-only-in-footer", (f != g).any() and not (f[:ui.SET_FOOT_Y] != g[:ui.SET_FOOT_Y]).any()
      and ui._zone() == (ui.SET_FOOT_Y, ui.SET_FOOT_H) and ui.SET_FOOT_Y % 16 == 0 and ui.SET_FOOT_H % 16 == 0)
ui.sysinfo.battery, real_bat = (lambda: {"percent": 60, "status": "Discharging"}), ui.sysinfo.battery
check("battery-icon-only-with-a-battery", (ui.screen_image() != f).any())
ui.sysinfo.battery = real_bat
check("no-battery-no-icon", not (ui.screen_image() != f).any())
n0 = len(ui.EPD.log)
for _ in range(14):
    ui.redraw_band(ui.SET_Y, ui.SET_Y + 2 * ui.view.row_h)
check("black-row-ghosting-cleaned", [m for m, *_ in ui.EPD.log[n0:]].count(ui.MODE_GC16) == 1)
settings.put("language", "both")
ui.view = None

# 3c. every text size and spacing: nothing overlaps
body = " ".join("Sentence %d of a long answer that fills several pages." % i for i in range(80))
words = "Which of these places do you mean when you say there"
for size in ui.TEXT_SIZES:
    for space in ("normal", "relaxed"):
        settings.put("text_size", size), settings.put("line_spacing", space)
        ui.apply_display()
        ok = ui.BOX_LINES >= 2 and 8 + 2 * ui.BOX_PAD + ui.BOX_LINES * ui.BOX_PITCH + 8 + sum(ui.F_STATUS_B.getmetrics()) <= ui.INPUT_H
        for n in range(6):
            q = " ".join([words] * n)
            v = ui.View("q", body, q + "?" if q else "")
            end = ui.BODY_Y + v.per_page * ui.R_LINE
            band = ui.BAND_END - v.band_h           # (2026-12-10: the page row above the box, the box lower)
            ok = ok and end <= (band if v.qlines else ui.CHAT_ROW_Y + 2) and len(v.pages) > 1 \
                and ui.CHAT_ROW_Y + sum(ui.F_HINT.getmetrics()) <= ui.chat_zone()[0] + 8
            ui.view = v
            ui.screen_image("word " * 100, None, 300)
        check("layout:%s:%s" % (size, space), ok, "(%d box lines, %d per page)" % (ui.BOX_LINES, v.per_page))
ui.view = None
settings.put("text_size", "normal"), settings.put("line_spacing", "normal")
ui.apply_display()
check("normal-is-as-always", (ui.R_LINE, ui.BOX_PITCH, ui.BOX_LINES, ui.R_BODY.size, ui.F_IN.size) == (54, 54, 4, 40, 40))
check("balanced-is-as-always", (ui._partial_limit, ui.EPD.flush_every, ui._deep_pages) == (12, 8, False))
v = ui.view = ui.View("q", body, "")
v.page = len(v.pages) // 2
settings.put("text_size", "xlarge")
ui.apply_display(), ui.relayout()
check("relayout-keeps-the-place", 0 < v.page < len(v.pages) - 1 and len(v.pages) > 3)
settings.put("text_size", "normal")
ui.apply_display()
ui.view = None

# 3d. automatic sleep: only when due, refused politely
check("sleep-off-by-default", not ui._sleep_due(1e9))
settings.put("sleep_after", 5)
check("sleep-due", not ui._sleep_due(299) and ui._sleep_due(300))
ui._off_req[0] = "button"
check("no-sleep-while-powering-off", not ui._sleep_due(1e9))
ui._off_req[0] = None
real_run = ui.subprocess.run
asked = []
ui.subprocess.run = lambda cmd, **k: asked.append(cmd) or subprocess.CompletedProcess(cmd, 1, "", "denied")
check("sleep-refused", ui._auto_sleep() is None and asked[-1][1:] == ["suspend"])
ui.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "", "")
check("sleep-asked", isinstance(ui._auto_sleep(), float))
ui.subprocess.run = real_run
settings.put("sleep_after", 0)

# ---- 4. the keyboard loop ------------------------------------------------------------
EPD = ui.EPD
_status, _shown = [None], [""]
_input_image = ui.input_image


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    return _input_image(buf, *a, **k)


ui.input_image = input_image
UP, DOWN, LEFT, RIGHT, ESC, BS = "\x1b[A", "\x1b[B", "\x1b[D", "\x1b[C", "\x1b", "\x7f"   # (Backspace with the
# box empty: one screen back; Esc: home)
F1, F3, F4, F5, CTRL_H, CTRL_N, CTRL_U, DEL = "\x1b[[A", "\x1b[[C", "\x1b[[D", "\x1b[[E", "\x08", "\x0e", "\x15", "\x1b[3~"


def settle(quiet=0.5, limit=30):
    t0, n, last = time.time(), len(EPD.log), time.time()
    while time.time() - t0 < limit and time.time() - last < quiet:
        time.sleep(0.05)
        if len(EPD.log) != n:
            n, last = len(EPD.log), time.time()


def key(b, quiet=0.5):
    os.write(master, b.encode())
    settle(quiet)


def typ(t):
    for ch in t:
        os.write(master, ch.encode())
        time.sleep(0.01)
    settle(1.1)


def enter(t):
    typ(t)
    key("\r", 0.7)


def ask(t):
    n = ui.CONV.added
    enter(t)
    t0 = time.time()
    while ui.CONV.added == n and time.time() - t0 < 30:
        time.sleep(0.1)
    settle(0.8)


def draft():
    try:
        return json.load(open(os.environ["NOAH_SESSION_FILE"])).get("draft")
    except (OSError, ValueError):
        return None


page = lambda: ui.view.name if isinstance(ui.view, ui.SettingsList) else type(ui.view).__name__


def driver():
    try:
        while not ui.READY.is_set():
            time.sleep(0.1)
        settle()
        ask("Tell me about rivers")
        chat = ui.view
        typ("half a thought")
        key(F5)
        check("f5-opens-settings", page() == "main" and _shown[0] == "", "(%s)" % page())
        check("draft-kept-for-a-crash", draft() == "half a thought", "(%r)" % draft())
        n0 = len(EPD.log)
        key(DOWN)
        key(DOWN)
        new = EPD.log[n0:]
        check("arrows-refresh-only-rows", ui.view.sel == 2 and new and all(h <= 2 * ui.view.row_h + 4 for *_, h in new), "(%r)" % new)
        key(UP), key(UP)
        n0 = len(EPD.log)
        key("\r")
        check("enter-opens-a-category", page() == "general", "(%s)" % page())
        check("category-refresh-partial", all(y + h <= ui.SET_FOOT_Y or y >= ui.SET_FOOT_Y for m, x, y, w, h in EPD.log[n0:]), "(%r)" % EPD.log[n0:])
        key(DOWN)
        n0 = len(EPD.log)
        key(RIGHT)
        new = EPD.log[n0:]
        check("right-changes-value", settings.get("text_size") == "large" and on_disk()["text_size"] == "large"
              and _status[0] == ui.SETTINGS_SAVED, "(%r %r)" % (settings.get("text_size"), _status[0]))
        check("change-refreshes-row-and-footer-only", new and all(h <= ui.view.row_h + 4 for *_, h in new), "(%r)" % new)
        key(LEFT)
        check("left-changes-back", settings.get("text_size") == "normal")
        key("\r")
        check("enter-changes-value", settings.get("text_size") == "large" and ui.R_BODY.size == 48)
        was = ui.view.row_h                       # Extra large (2026-12-12): all of the screen, at once
        n0 = len(EPD.log)
        key(RIGHT)
        new = EPD.log[n0:]
        check("extra-large-makes-everything-bigger", settings.get("text_size") == "xlarge" and ui.UI == 1.2
              and ui.F_HINT.size == 36 and ui.R_BODY.size == 56 and _status[0] == ui.SETTINGS_SAVED and ui.view.row_h == was
              and new[0][2] < ui.SET_Y and any(y + h > ui.SET_FOOT_Y for m, x, y, w, h in new)
              and not any(m == ui.MODE_GC16 for m, *_ in new), "(%r)" % new)
        check("the-conversation-under-it-laid-out-again", chat.per_page < 12)
        key(LEFT)
        check("and-back", settings.get("text_size") == "large" and ui.UI == 1 and ui.F_HINT.size == 30)
        typ("1")
        n0 = len(EPD.log)
        key("\r", 0.7)
        new = EPD.log[n0:]
        check("number-changes-language", settings.get("language") == "sq" and _status[0] == ui.SETTINGS_SAVED)
        check("language-at-once-one-du-pass", not any(m == ui.MODE_GC16 for m, *_ in new)
              and sum(1 for m, x, y, w, h in new if y < ui.SET_FOOT_Y) == 1
              and ui.view.rows[0].text() == "Gjuha", "(%r)" % new)
        key(UP), key(LEFT)
        check("language-back", settings.get("language") == "both")
        enter("9")
        check("wrong-number", _status[0] == ui.SETTINGS_NO_NUMBER and page() == "general")
        n_added = ui.CONV.added
        enter("What is a lake?")
        check("text-never-sent-to-the-model", ui.CONV.added == n_added and page() == "general" and _status[0] == ui.SETTINGS_HINT)
        key(BS)
        check("backspace-back-to-categories", page() == "main" and ui.view.selected().label == "settings.cat.general")
        key(DOWN), key("\r")
        check("second-category", page() not in ("main", "general"), "(%s)" % page())
        key(ESC)
        check("esc-home-with-the-draft", ui.view is chat and _shown[0] == "half a thought", "(%s %r)" % (page(), _shown[0]))
        check("answer-laid-out-again", chat.per_page == (ui.CHAT_ROW_Y + 2 - ui.BODY_Y) // ui.R_LINE and ui.R_LINE == 64)
        # typed /s, with the models and the library opened from inside, and back
        key(CTRL_U)
        enter("/s")
        check("typed-s", page() == "main")
        enter("2")
        check("models-page", page() == "models" and "llama3.2:3b" in [r.value for r in ui.view.rows])
        enter("1")
        check("models-screen-from-settings", page() == "ModelList")
        enter("/i 1")
        check("model-details-from-list", page() == "InfoView")
        key(BS)
        check("details-back-to-list", page() == "ModelList")
        enter("/d 1")
        check("active-model-not-removed", "in use" in str(_status[0] or "") and ui._models["confirm"] is None, "(%r)" % _status[0])
        key(DOWN), key(DEL)
        check("search-model-not-removed", "needed for search" in str(_status[0] or ""), "(%r)" % _status[0])
        key(BS)
        check("models-back-to-settings", page() == "models", "(%s)" % page())
        enter("3")
        check("model-details-from-settings", page() == "InfoView" and ("Emri · Name", "llama3.2:3b") in ui.view.rows)
        key(F1)
        check("controls-over-info", page() == "InfoView" and ui._controls["open"])
        key(F1)
        key(BS)
        check("info-closes", page() == "models" and not ui._controls["open"])
        key(F4)
        check("library-over-settings", page() == "LibraryList")
        key(BS)
        check("library-back-to-settings", page() == "models", "(%s)" % page())
        key(CTRL_H)
        key(BS)
        check("history-back-to-settings", page() == "models", "(%s)" % page())
        key(BS)
        enter("3")
        check("library-page", page() == "library")
        enter("2")
        check("import-from-settings", page() == "ImportList")
        key(BS), key(BS)
        check("import-back-to-settings", page() == "library", "(%s)" % page())
        # display: the clean refresh drives every pixel
        key(BS)
        enter("4")
        n0 = len(EPD.log)
        cleaned = []
        EPD.deep_clean = lambda: cleaned.append(1)
        enter("5")
        check("clean-screen", cleaned and any(m == ui.MODE_GC16 and h >= 700 for m, x, y, w, h in EPD.log[n0:])
              and _status[0] == ui.SCREEN_CLEANED)
        enter("4")
        check("refresh-mode-used", settings.get("refresh") == "fast" and (ui._partial_limit, EPD.flush_every) == (24, 16))
        settings.put("refresh", "balanced"), ui.apply_display()
        # privacy: saving off, then clearing with a confirmation
        key(BS)
        enter("6")
        n_conv = len(ui.HISTORY.list_recent())
        enter("1")
        check("saving-off", settings.get("save_history") is False and not ui.CONV.saving
              and not os.path.exists(ui.SESSION_FILE), "(%r)" % os.path.exists(ui.SESSION_FILE))
        key(ESC)
        check("esc-from-a-page-to-the-conversation", isinstance(ui.view, ui.View), "(%s)" % page())
        ask("What is a private sea?")
        check("not-saved-when-off", len(ui.HISTORY.list_recent()) == n_conv
              and not any("private" in m.text for c in ui.HISTORY.list_recent() for m in ui.HISTORY.messages(c.id)))
        check("no-session-when-off", draft() is None)
        key(CTRL_H)
        check("history-says-saving-is-off", _status[0] == ui.HISTORY_PAUSED and len(ui.view.rows) == n_conv)
        key(ESC)
        key(F5)
        enter("6")
        enter("1")
        check("saving-on-again", ui.CONV.saving and settings.get("save_history") is True)
        enter("2")
        check("clear-asks", _status[0] == ui.CONFIRM_ALL and len(ui.HISTORY.list_recent()) == n_conv)
        key(ESC)
        check("clear-esc-keeps", _status[0] == ui.HISTORY_KEPT and page() == "privacy" and len(ui.HISTORY.list_recent()) == n_conv)
        enter("2")
        key("\r")
        check("clear-empty-enter-keeps", _status[0] == ui.HISTORY_KEPT and len(ui.HISTORY.list_recent()) == n_conv)
        enter("2")
        enter("jo")
        check("clear-no-keeps", len(ui.HISTORY.list_recent()) == n_conv)
        enter("2")
        enter("po")
        check("clear-yes-clears", ui.HISTORY.list_recent() == [] and _status[0] == ui.HISTORY_ALL_DELETED
              and ui.CONV.history_id is None and page() == "privacy", "(%r)" % _status[0])
        enter("2")
        check("nothing-to-clear", _status[0] == ui.NOTHING_TO_CLEAR and ui._set["confirm"] is None)
        # about and diagnostics
        key(BS)
        enter("7")
        check("about", page() == "about" and sysinfo.VERSION in [r.value for r in ui.view.rows])
        enter("1")
        settle(1.5)
        check("diagnostics", page() == "InfoView" and len(ui.view.rows) == 12)
        key(ESC)
        check("back-home-after-clearing", ui.view is None, "(%s)" % page())
        # drafts across every way out
        typ("keep me")
        key(F5), key(F3), key(CTRL_N)
        check("new-conversation-gives-text", ui.view is None and _shown[0] == "keep me", "(%r)" % _shown[0])
        key(F5), key(F3), key(F5)
        check("settings-again-from-models", page() == "main")
        key(ESC)
        check("text-back-after-hops", ui.view is None and _shown[0] == "keep me", "(%s %r)" % (page(), _shown[0]))
        key(F3), key(F5), key(CTRL_H), key(F4), key(ESC)
        hops = 0
        while ui.view is not None and hops < 6:
            key(ESC)
            hops += 1
        check("text-back-after-many-hops", ui.view is None and _shown[0] == "keep me", "(%s %r)" % (page(), _shown[0]))
        # an unwritable disk: the value is used, and the screen says so
        key(F5)
        enter("4")
        models.store = full
        enter("3")
        check("unsaved-said", _status[0] == ui.SETTINGS_UNSAVED and settings.get("bold_text") is True)
        models.store = real_store
        key(ESC), key(ESC)
        # automatic sleep in the loop: refused, then accepted but never asleep
        due = [True]
        ui._sleep_due = lambda idle: due[0] and not due.__setitem__(0, False)
        ui.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "denied")
        settle(1.5)
        check("loop-sleep-refused", _status[0] == ui.SLEEP_FAILED and ui.view is None and _shown[0] == "keep me", "(%r)" % _status[0])
        ui.subprocess.run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "", "")
        due[0] = True
        settle(1.5)
        n0 = len(EPD.log)
        typ("!")
        check("key-after-no-sleep-repaints", any(m == ui.MODE_GC16 for m, *_ in EPD.log[n0:]) and _shown[0] == "keep me!",
              "(%r)" % _shown[0])
        ui.subprocess.run = real_run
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

# ---- 5. restarts, in new processes -------------------------------------------------------
CHILD = r"""
import json, os, pty, sys, threading, time, _thread
sys.path.insert(0, %r)
master, slave = pty.openpty(); os.dup2(slave, 0)
import stubs, assistant, models
MI = models.ModelInfo
models.discover = lambda: [MI(n, 10, chat=True) for n in os.environ["MODELS"].split()]
class R:
    status_code = 200
    def json(s): return {"response": "ok", "message": {"content": "ok"}}
    def raise_for_status(s): pass
models.requests.post = assistant.requests.post = lambda *a, **k: R()
import noah_ui as ui
def drive():
    while not ui.READY.is_set(): time.sleep(0.1)
    time.sleep(0.6)
    big = [{ui.MODE_DU: "DU", ui.MODE_GC16: "GC16"}.get(m, m) for m, x, y, w, h in ui.EPD.log if w == ui.W and h > 600]
    shown, rows = type(ui.view).__name__, len(getattr(ui.view, "rows", ()))
    out = {"draws": big, "rows": rows}
    if shown == "HistoryList":
        at, back = ui.view, None
        os.write(master, b"\x7f"); time.sleep(1.5)
        out["after_back"], ui.view = type(ui.view).__name__, at
    print("RESULT " + json.dumps({**out, "view": type(ui.view).__name__, "user": getattr(ui.view, "user", None), "id": ui.CONV.history_id,
        "turns": len(ui.CONV.turns), "model": models.active(), "lang": ui.settings.get("language"), "px": ui.R_BODY.size,
        "notice": ui._startup_notice[0] and str(ui._startup_notice[0]), "saving": ui.CONV.saving}), flush=True)
    _thread.interrupt_main()
threading.Thread(target=drive, daemon=True).start()
ui.main()
""" % TESTS


def child(cfg, have="llama3.2:3b", session=None, db=None):
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    open(CFG, "w").write(cfg if isinstance(cfg, str) else json.dumps(cfg))
    sf = os.path.join(WORK, "child-session.json")
    for p in (sf, sf + ".loading"):
        if os.path.exists(p):
            os.remove(p)
    out = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True, timeout=180,
                         env=dict(os.environ, MODELS=have, NOAH_SESSION_FILE=sf, NOAH_MODEL="llama3.2:3b",
                                  NOAH_HISTORY_DB=db or os.environ["NOAH_HISTORY_DB"]))
    for ln in reversed(out.stdout.splitlines()):
        if ln.startswith("RESULT "):
            return json.loads(ln[7:])
    return {"error": out.stdout[-300:] + out.stderr[-900:]}


import history  # noqa: E402

store = history.HistoryStore(os.environ["NOAH_HISTORY_DB"])
cid = store.add_exchange(None, "What is an island?", "Land with water around it.", user_en="What is an island?",
                         reply_en="Land with water around it.", model="llama3.2:3b")
store.close()
r = child({"language": "en", "text_size": "xlarge", "model": "llama3.2:3b"})
check("restart-keeps-settings", r.get("lang") == "en" and r.get("px") == 56, "(%r)" % r)
check("new-conversation-is-the-default", r.get("view") == "NoneType" and r.get("id") is None, "(%r)" % r)
r = child({"startup": "resume", "model": "llama3.2:3b"})
check("resume-last", r.get("view") == "View" and r.get("user") == "What is an island?" and r.get("id") == cid
      and r.get("turns") == 1, "(%r)" % r)
r = child({"startup": "resume", "model": "qwen2.5:0.5b"}, "llama3.2:3b qwen2.5:0.5b")
check("resume-brings-its-model", r.get("id") == cid and r.get("model") == "llama3.2:3b", "(%r)" % r)
r = child({"startup": "resume", "model": "qwen2.5:0.5b"}, "qwen2.5:0.5b")
check("resume-without-its-model-starts-new", r.get("view") == "NoneType" and r.get("id") is None
      and "see History" in (r.get("notice") or ""), "(%r)" % r)
r = child({"startup": "resume", "save_history": False, "model": "llama3.2:3b"})
check("resume-off-when-not-saving", r.get("view") == "NoneType" and r.get("saving") is False, "(%r)" % r)
r = child({"startup": "history", "model": "llama3.2:3b"})   # the History list first (2026-12-12)
check("start-with-history", r.get("view") == "HistoryList" and r.get("rows") == 1 and r.get("id") is None
      and r.get("turns") == 0, "(%r)" % r)
check("start-with-history-drawn-once-deep", r.get("draws") == ["DU", "GC16", "GC16"], "(%r)" % r.get("draws"))
check("start-with-history-back-is-home", r.get("after_back") == "NoneType", "(%r)" % r)
r = child({"startup": "history", "text_size": "xlarge", "model": "llama3.2:3b"})
check("start-with-history-extra-large", r.get("view") == "HistoryList" and r.get("px") == 56, "(%r)" % r)
empty = os.path.join(WORK, "empty", "history.db")
r = child({"startup": "history", "model": "llama3.2:3b"}, db=empty)
check("start-with-history-nothing-saved-new-chat", r.get("view") == "NoneType" and r.get("id") is None, "(%r)" % r)
r = child("{ this is not json")
check("damaged-settings-still-start", r.get("view") == "NoneType" and r.get("lang") == "both" and r.get("px") == 40, "(%r)" % r)

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
os._exit(1 if fails else 0)
