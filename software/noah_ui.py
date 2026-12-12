#!/usr/bin/env python3
"""Noah device UI. Standalone e-ink + Bluetooth keyboard interface.

Runs on the console TTY at boot (noah-ui.service) or manually via
`sudo python3 noah_ui.py`. Noah holds a conversation: every screen has a
text box at the bottom, and a follow-up question from Noah stays pinned
right above it. Keys: type + ENTER = send. With the box empty, ENTER = next
page and BACKSPACE = previous page of a long answer (arrow and PgUp/PgDn
keys work too, if the keyboard has them). "/re" + ENTER (or Ctrl+N) = new
conversation. F5 or /s = Settings. F1 = the keyboard controls for the screen
in use (CONTROLS). ESC = clear the box. Ctrl+C does nothing on the device (the
keyboard's signal keys are switched off, so a stray Ctrl+C cannot end Noah).
"""
import sys, os, re, json, time, select, termios, tty, signal, struct, threading, subprocess, codecs
import collections, contextlib, datetime

sys.path.insert(0, "/home/aldo/.local/lib/python3.10/site-packages")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # its own folder first: /home/aldo on
                                         # Noah; the copy under test when a test imports it
os.chdir("/home/aldo")

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import models                        # which local model answers (the Models screen)


def _prewarm():
    try:
        models.prewarm()
    except Exception as e:               # only a head start: warm_model() reports
        print("[noah-ui] prewarm skipped: %s" % type(e).__name__, flush=True)


if __name__ == "__main__":               # the model loads while the imports below run
    threading.Thread(target=_prewarm, daemon=True).start()
print("[noah-ui] loading pipeline (chroma + BM25 + panel)...", flush=True)
import assistant                     # REPL is __main__-guarded; import wires everything
import history
import library                       # your PDF documents (the Library screen)
import modelimport                   # installing a model from a USB stick
import i18n                          # the words on the screens, in the chosen language
import icons                         # the Settings screen's line icons
import settings                      # what was chosen on the Settings screen
import sysinfo                       # the device: memory, storage, power
import workspace                     # a conversation's model and knowledge, on resuming
from eink import W, H, MODE_DU, MODE_A2, MODE_GC16
from i18n import t, Msg

EPD = assistant.EPD
if EPD is None:
    # No exit here: exiting killed the power-button watcher (logind ignores the
    # key), so a dead panel left no way to power off but pulling the plug, and
    # systemd restarted the whole pipeline forever. main() waits for the panel.
    print("[noah-ui] e-ink panel unavailable, check wiring/pinmux; the power "
          "button still works and the panel is retried every 30 s", flush=True)

FD = "/usr/share/fonts/truetype/dejavu/"
_font_cache: dict = {}


def _font(px, bold=False):
    if (px, bold) not in _font_cache:
        _font_cache[px, bold] = ImageFont.truetype(FD + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), px)
    return _font_cache[px, bold]


F_TITLE = _font(120, True)
F_SUB = _font(40)
F_IN = _font(40)
F_HINT = _font(30)
F_HEAD = _font(44, True)
F_BODY = _font(40)
F_ASK = _font(40, True)
F_LABEL = _font(30, True)
F_YOU = _font(32)
F_YOU_B = _font(32, True)
F_FOOT = _font(28)
F_SET_ROW = _font(42, True)        # a row of Settings and the lists, and the line under it
F_SET_SUB = _font(31)
F_CAP = _font(26, True)            # on a key cap
# The status line under the box carries the errors ("No reply, text kept"),
# so it uses the 32 px size of the "You" line instead of the 30 px hint size
# (7.7 pt instead of 7.2 pt on this 300 dpi panel); errors are bold with a
# warning sign, so they never read like the everyday hints.
F_STATUS, F_STATUS_B = F_YOU, F_YOU_B
# The text size "Extra large" makes everything bigger, not only the answers
# (2026-12-12, for people who cannot read small text easily): every font above
# but the wordmark's, and the places measured from them, are UI times as large.
# With the other text sizes UI is 1 and every screen is as it always was.
UI_SCALE = {"xlarge": 1.2}
UI = 1.0                           # see apply_display()
UI_FONTS = {n: (f.size, f.getname()[1] == "Bold") for n, f in list(globals().items())
            if n.startswith("F_") and n not in ("F_TITLE", "F_IN")}    # (F_IN: the text box's own size)


def z(px):
    """px as everything is drawn now: itself, or more with Extra large."""
    return round(px * UI)


def _on_line(y, px):
    """Where a text of px (its usual size) starts so that it keeps to the
    middle of its line at y when it is drawn bigger."""
    return y - round((UI - 1) * px * 0.58)

# ---- the language of the screens (2026-12-05) ---------------------------------
# Every text the screens show is in locales/<code>.json (i18n.py), in the
# language chosen in Settings. The language is asked again at every text, so a
# change shows on the next screen drawn and nothing restarts. A text that is
# kept (a status, a footer) is a Msg, put into words only when it is drawn.
# Only the interface: the answers are in the language of the question
# (assistant.py), and saved conversations, documents and model names are shown
# as they are.
i18n.follow(lambda: settings.get("language"))


def E(key, **values):
    """A status that is an error: drawn bold, with the warning sign."""
    return Msg(key, error=True, **values)


def K(key):
    """Keys with a word in them ("Numri + ENTER"): side by side, only the
    first language, as the keys are the same in both."""
    return Msg(key, first=True)


class _Errors:
    """status in ERRORS: whether it is drawn as an error (its Msg says so)."""

    def __contains__(self, status):
        return bool(getattr(status, "error", False))


ERRORS = _Errors()


class Keys:
    """A line of keys and what they do, put into words when it is drawn.
    Items are (keys, what): keys is text, a Msg, a function giving text, or
    None; what is a text key, or None."""

    def __init__(self, *items, gap="      "):
        self.items, self.gap = items, gap

    def __str__(self):
        return self.text()

    def text(self, first=False):
        """first = side by side, only the first language (a narrow place)."""
        out = []
        for k, what in self.items:
            k = k() if callable(k) else k
            out.append("  ".join(str(x) for x in (k, t(what, first=first) if what else None) if x))
        return self.gap.join(out)


def _shown(x):
    """A value for the screen: text, a Msg, or a function giving text."""
    return x() if callable(x) else str(x)


def _pair(d, key, font, y, y2, **values):
    """A text on a centred line; side by side, the second language under it."""
    for text, at in zip(i18n.each(key, **values), (y, y2)):
        _center(d, text, font, at)


# ---- conversation screen layout (2026-10-20) -----------------------------
#   header      "Noah" + page counter, rule at y=116
#   you line    what the user last sent, one line
#   reply       Noah's answer, paginated
#   asks band   Noah's follow-up question, pinned on every page
#   input zone  text box (grows 1..BOX_LINES lines, then scrolls) + status
#   footer      the controls
# Only the input zone changes while typing, so it is the one region that
# gets partial refreshes. It is a fixed, reserved band (y and height are
# multiples of 16 for the sliver updates), so a growing box never moves or
# overlaps the reply above it.
M = 118                            # side margin, 1cm @ 300dpi as everywhere else
INPUT_Y, INPUT_H = 880, 320        # the input zone
BOX_LINES = 4                      # visible box lines; longer text scrolls
BOX_PAD = 18
LINE = 54                          # line pitch for reply and box text (as eink.py)
MAX_INPUT = 600                    # characters
BODY_Y = 196                       # first reply line
# Text size, spacing and weight of what is read and typed (answers, saved
# conversations, the text box). Extra large makes the rest bigger too (UI_SCALE).
# size: (font px, line pitch); normal is what Noah always used
TEXT_SIZES = {"small": (34, 46), "normal": (40, LINE), "large": (48, 64), "xlarge": (56, 74)}
R_BODY, R_ASK, R_LINE, BOX_PITCH = F_BODY, F_ASK, LINE, LINE      # see apply_display()
# How often ghosting is cleaned: after how many partial refreshes the text box
# gets a GC16 pass, every how many page refreshes a white flush comes first,
# and whether a page turn is a full GC16 repaint. balanced = as always.
REFRESH = {"clean": (6, 4, True), "balanced": (12, 8, False), "fast": (24, 16, False)}
_partial_limit, _deep_pages = 12, False
FOOT_Y = 1222
NEW_CMDS = ("/re", "/new")         # typed + ENTER: start a new conversation
# Conversation history (history.py): on by default, NOAH_HISTORY=0 turns it
# off. Every answered exchange is saved; after a reboot Noah starts fresh and
# the old conversations are on the History screen (/h).
HISTORY = history.open_default()
LIBRARY = library.open_default()     # PDF documents (library.py); None = off
CONV = assistant.Conversation(history=HISTORY, library=LIBRARY)
CONV.saving = settings.get("save_history")
view = None                        # the reply on screen (View), None = home screen
HOME_SLOT = 1                      # static home screen parked in controller RAM.
                                   # RAM MAP (2026-08-29, probed): the IT8951 stores
                                   # every frame 8bpp = 0x281AC0 bytes, so its 8MB
                                   # SDRAM fits exactly TWO frames above imgbuf:
                                   # slot 0 = imgbuf (working frame), slot 1 = home.
                                   # There are NO other slots. Ever.
_partials = 0
_prev_strip = None                 # last input strip, for diff-region updates
_sent: list = [None]               # the whole screen as the panel's memory holds it, None when
                                   # that is not sure (see _put and _draw_page)
_home_loaded = False
_controls = {"open": False}        # the keys box (Tab, 7; F1): see CONTROLS
_menu = {"open": False, "sel": 0}  # the menu (Tab): see MENU
_hush = [False]                    # True: screens change on the way to one drawing


def apply_display():
    """Put the display settings into use. The screens that were laid out with
    the old ones are laid out again by the caller (relayout()). True when
    everything on the screens is bigger or smaller now, not only the answers
    and the text box (UI)."""
    global R_BODY, R_ASK, R_LINE, F_IN, BOX_PITCH, BOX_LINES, _partial_limit, _deep_pages, UI, _home_loaded
    was, UI = UI, UI_SCALE.get(settings.get("text_size"), 1.0)
    if UI != was:
        globals().update({n: _font(z(px), bold) for n, (px, bold) in UI_FONTS.items()})
        _hist_layout()
        _home_loaded = False                     # (the one parked in the controller is the old size)
    px, pitch = TEXT_SIZES[settings.get("text_size")]
    R_BODY, R_ASK = _font(px, settings.get("bold_text")), _font(px, True)
    R_LINE = pitch + (pitch // 6 if settings.get("line_spacing") == "relaxed" else 0)
    F_IN, BOX_PITCH = _font(px), pitch
    BOX_LINES = min(4, (INPUT_H - 8 - 2 * BOX_PAD - 60) // pitch)    # the status line stays in the zone
    _partial_limit, flush, _deep_pages = REFRESH[settings.get("refresh")]
    if EPD is not None:
        EPD.flush_every = flush
    return UI != was


def relayout():
    """Lay out again every screen that holds wrapped text, also those under
    the one on the screen, keeping the place in it."""
    for v in (view, _set["back"], _hist["back"], _models["back"], _lib["back"], _info["back"]):
        if isinstance(v, (View, HistoryView)):
            part = v.page / max(1, len(v.pages))
            v.layout()
            v.page = min(len(v.pages) - 1, int(part * len(v.pages) + 0.5))


def _np(im):
    a = np.frombuffer(im.tobytes(), dtype=np.uint8).reshape(im.size[1], im.size[0])
    return np.where(a > 160, 255, 0).astype(np.uint8)


def _center(d, text, font, y, im_w=W):
    d.text(((im_w - d.textlength(text, font=font)) // 2, y), text, font=font, fill=0)


LOGO = None
try:
    LOGO = (Image.open("/home/aldo/noah_logo.png").convert("L")
            .resize((680, 125), Image.LANCZOS))
except Exception as _e:
    print("[noah-ui] logo unavailable, text fallback: %s" % _e, flush=True)


LOGO_Y = 160                      # the wordmark's top on the sleep, boot and off screens


def _logo(d, im, y=LOGO_Y):
    """The Noah wordmark, its top at y. The home screen has it lower, in the
    middle of the space above the text box (2026-12-10); the screens that
    change to and from it are repainted deep, so no ghost of it stays."""
    if LOGO is not None:
        im.paste(LOGO, ((W - LOGO.width) // 2, y))
    else:
        _center(d, "Noah", F_TITLE, y + 10)


def _brand(d, im):
    """The wordmark + byline + site, on the sleep, boot and off screens (the
    home screen has the wordmark and the tagline only, since 2026-12-10)."""
    _logo(d, im)
    _center(d, "by American Labs", F_SUB, 315)
    t = "american.al"
    d.text((W - d.textlength(t, font=F_HINT) - 118, H - 150), t, font=F_HINT, fill=0)


def _fit(d, text, font, maxw):
    """text, cut with an ellipsis to fit maxw."""
    if d.textlength(text, font=font) <= maxw:
        return text
    while text and d.textlength(text + "…", font=font) > maxw:
        text = text[:-1]
    return text + "…"


FIRST_CMDS = ("/top", "/first", "/fillimi")       # the start of the conversation (Ctrl+Home)
LATEST_CMDS = ("/end", "/latest", "/fundi")       # its latest reply (Ctrl+End); see the timeline


def prompt_status():
    """The status line under the box when nothing else is going on: it says
    what the box is for right now."""
    if view is None:
        return Msg("prompt.home")
    if isinstance(view, HistoryList):                # (a search that found nothing: the
        return HISTORY_LIST_HINT if view.all else HISTORY_BACK_HINT   # list says so)
    if isinstance(view, HistoryView):
        return HISTORY_READ_HINT
    if isinstance(view, ModelList):
        return MODELS_HINT if view.rows else HISTORY_BACK_HINT
    if isinstance(view, ModelUsbList):
        return USB_HINT if view.rows else HISTORY_BACK_HINT
    if isinstance(view, LibraryList):
        return LIB_HINT if view.rows else LIB_EMPTY_HINT
    if isinstance(view, ImportList):
        return IMPORT_HINT if view.rows else HISTORY_BACK_HINT
    if not view.at_latest():                     # an earlier reply: what is typed
        return Msg("prompt.earlier")             # continues from the latest one
    if view.asks():
        return Msg("prompt.reply")
    return Msg("prompt.continue")


TAGLINE_GAP = 315 + 24 - LOGO_Y   # the wordmark's top to the tagline's: as far as the byline is
                                  # on the other screens, 24 px more (2026-12-10: 8, then 16 more)
HOME_DROP = 64                    # the home screen's text box: this much lower than INPUT_Y
CHAT_DROP = 128                   # the conversation screens' (Chat, a saved one): the room the keys
                                  # at the bottom used, given to the reply (2026-12-10); 16 px steps


def _dropped_zone(drop):
    """(y, height) of an input zone drop lower than INPUT_Y, and as tall, so
    the box still grows to BOX_LINES lines. While Help or the menu is open it
    ends above them, and the box holds fewer lines meanwhile (the text
    scrolls in it). With Extra large they are taller: the zone moves up as
    far as a box of one line needs (over the last lines of the reply)."""
    y, h = INPUT_Y + drop, INPUT_H
    if _controls["open"] or _menu["open"]:
        h = ((controls_box() if _controls["open"] else menu_box())[0] - 4 - y) // 16 * 16
        while h < 8 + 2 * BOX_PAD + BOX_PITCH + 60:
            y, h = y - 16, h + 16
    return y, h


def home_zone():
    """The home screen's input zone."""
    return _dropped_zone(HOME_DROP)


def chat_zone():
    """The input zone of the conversation screens: Chat and a saved conversation."""
    return _dropped_zone(CHAT_DROP)


def home_logo_y():
    """The wordmark's top on the home screen: as far below the top of the
    screen as the tagline's bottom is above the text box."""
    box_top = INPUT_Y + HOME_DROP + 8
    return (box_top - TAGLINE_GAP - F_SUB.getbbox("Ay")[3]) // 2


def home_image(buf="", status=None, cur=None):
    """The home screen (2026-12-10): the wordmark and the tagline under it,
    in the middle of the space above the text box, and the box, lower than
    in a conversation; the keys are in Help (⊞), the places in the menu
    (Tab), and the model in Models."""
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    y = home_logo_y()
    _logo(d, im, y)
    _center(d, t("home.tagline"), F_SUB, y + TAGLINE_GAP)
    zy, zh = home_zone()
    im.paste(Image.fromarray(input_image(buf, status, cur, zh=zh)), (0, zy))
    return _np(im)


def _wrap_spans(d, text, font, maxw):
    """Greedy word wrap that keeps character offsets: [(start, end)] spans of
    text, one per line, so the cursor can be placed. A word too long for a
    line is broken inside the word."""
    spans, start, n = [], 0, len(text)
    while True:
        end, brk = start, -1
        while end < n and d.textlength(text[start:end + 1], font=font) <= maxw:
            end += 1
            if text[end - 1] == " ":
                brk = end
        if end >= n:
            spans.append((start, n))
            return spans
        if brk <= start:
            brk = max(end, start + 1)
        spans.append((start, brk))
        start = brk


def status_font(d, status):
    """Bold for an error: 32 px, or the 30 px label size when the message is
    too wide for 32 (side by side, mostly), so it is never cut off. With
    Extra large, the biggest of the bigger and the usual sizes that fits."""
    fonts = (F_STATUS_B, F_LABEL) if UI == 1 else (F_STATUS_B, F_LABEL, _font(32, True), _font(30, True))
    return next((f for f in fonts if d.textlength("⚠ " + status, font=f) <= W - 2 * M), fonts[-1])


def _status_text(d, status):
    """A status as it is drawn: (text, font). Side by side when it fits, else
    in the first language only, so no word of it is cut (a long name can leave
    no room for two)."""
    error = status in ERRORS
    for first in (False, True):
        text = t(status.key, first=True, **status.values) if first else str(status)
        font = status_font(d, text) if error else F_STATUS
        shown = "⚠ " + text if error else text
        fits = d.textlength(shown, font=font) <= W - 2 * M
        if first or not isinstance(status, Msg) or fits:
            return shown, font if fits or error else _font(32)   # (Extra large: rather smaller than cut)
    return "", F_STATUS                          # (never: the loop returns)


SET_FOOT_Y, SET_FOOT_H = 1296, 96  # Settings and the lists have no text box: what is
                                   # typed, and the messages, show in their footer


def _full_page():
    """Whether this screen is a page without the text box: Settings, its facts,
    and the lists (Models, Models from USB, Library, Import). Not History:
    since 2026-12-11 what is typed there goes into its search box."""
    return isinstance(view, (SettingsList, InfoView, ModelList, ModelUsbList, LibraryList, ImportList))


def _zone():
    """(y, height) of the part of this screen that typing and messages refresh."""
    if _full_page():
        return SET_FOOT_Y, SET_FOOT_H
    if isinstance(view, HistoryList):
        return HIST_TOP, HIST_ZONE_H
    return home_zone() if view is None else chat_zone()


_count_shown = [0]                 # the character count last drawn


def input_image(buf, status=None, cur=None, cursor=True, count=None, zh=None):
    """The input zone (zh tall, default: this screen's): a bordered text box
    with a cursor bar, 1..BOX_LINES lines tall as the text wraps (fewer when
    the zone is shorter); past that it scrolls to keep the cursor line in
    view (arrows mark hidden lines). The status line sits right under the
    box."""
    if _full_page():
        return _page_footer(buf, status, cur, cursor)
    if isinstance(view, HistoryList):
        return search_image(buf, status, cur, cursor)
    cur = len(buf) if cur is None else max(0, min(cur, len(buf)))
    zh = _zone()[1] if zh is None else zh
    box_lines = max(1, min(BOX_LINES, (zh - 8 - 2 * BOX_PAD - 60) // BOX_PITCH))
    im = Image.new("L", (W, zh), 255)
    d = ImageDraw.Draw(im)
    tx = M + 26
    spans = _wrap_spans(d, buf, F_IN, W - 2 * M - 52 - 40)   # room for cursor + arrows
    ci = max(i for i, (s, _) in enumerate(spans) if s <= cur)
    first = max(0, ci - box_lines + 1)
    shown = spans[first:first + box_lines]
    top = 8
    bottom = top + 2 * BOX_PAD + len(shown) * BOX_PITCH
    d.rectangle((M, top, W - M, bottom), outline=0, width=4)
    y = top + BOX_PAD
    for i, (s, e) in enumerate(shown):
        d.text((tx, y + 2), buf[s:e], font=F_IN, fill=0)
        if cursor and first + i == ci:
            cx = tx + int(d.textlength(buf[s:cur], font=F_IN)) + 3
            d.rectangle((cx, y + 2, cx + 4, y + BOX_PITCH - 8), fill=0)
        y += BOX_PITCH
    if first > 0:                                         # text hidden above
        d.text((W - M - 46, top + BOX_PAD), "▲", font=F_HINT, fill=0)
    if first + box_lines < len(spans):                    # ...or below the cursor
        d.text((W - M - 46, bottom - BOX_PAD - z(34)), "▼", font=F_HINT, fill=0)
    n = len(buf) if count is None else count     # (while typing fast the last
    _count_shown[0] = n if buf else 0            # drawn number stays: see main;
    if buf and n:                                # 0 = not shown yet)
        # character count, on the bottom
        count = "%d/%d" % (n, MAX_INPUT)          # border next to the line being
        cf = F_LABEL if n >= MAX_INPUT else F_HINT   # typed, so a typing
        cw = d.textlength(count, font=cf)        # refresh grows by a few rows only
        cx = W - M - 36 - cw
        d.rectangle((cx - 10, bottom - z(18), cx + cw + 10, bottom + z(18)), fill=255)
        d.text((cx, bottom - z(17)), count, font=cf, fill=0)
    status = prompt_status() if status is None else status
    if status:
        shown, font = _status_text(d, status)
        d.text((M, bottom + 8), _fit(d, shown, font, W - 2 * M), font=font, fill=0)
    return _np(im)


# Pictographs and their joiners: DejaVu has no glyphs for them, so the model's
# emoji showed as empty boxes. (DejaVu does draw the U+2600 symbols, ☀ ✓.)
_NO_GLYPH = re.compile("[\U0001F000-\U0001FAFF️‍]")


def _plain(text):
    """Drop markdown the panel can't render: bold/italic markers, heading
    hashes ("**Step 1:**", "## Ingredients"), inline `backticks` and the ```
    fence lines of a code block, and emoji. Inside a code block the text is
    kept exactly ("# comment", "**kwargs" and the indentation are code)."""
    out, in_code = [], False
    for ln in _NO_GLYPH.sub("", text or "").split("\n"):
        if ln.strip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            ln = re.sub(r"\*\*\s*(.*?)\s*\*\*", r"\1", ln)
            ln = ln.replace("**", "").replace("__", "").replace("`", "")
            ln = re.sub(r"^#{1,6}\s+", "", ln)
        out.append(ln)
    return "\n".join(out)


# ---- the conversation timeline (2026-12-05) -------------------------------
# A conversation on the screen is every exchange in it (a message and Noah's
# reply), in order, shown one at a time with its own pages. Turning the page
# past the last page of a reply goes on to the next exchange, and back from
# the first page to the previous one's last page; Ctrl+Home (or /top) and
# Ctrl+End (or /end) go to the start and to the latest reply. A new answer
# always shows itself. The header says where you are: exchange 3/8 · page 2/4.
#
# The source is the history file: the screen keeps only references (exchange
# i of conversation c) and reads an exchange when it is shown, through
# HistoryStore.exchange, which reads its two rows. Only the exchange on the
# screen and the last ones shown (TIMELINE_KEEP) are kept laid out, so a long
# conversation is never read or laid out whole. An exchange that was not saved
# (saving off in Settings, or a save that failed) is kept in the timeline
# itself, in RAM, for this session only: it has no other place to be read from.
#
# Looking at an earlier exchange changes nothing but the screen: the context
# the model sees is the conversation's (assistant.Conversation), always up to
# the latest exchange, and what is typed continues the conversation from there.
TIMELINE_KEEP = 3                  # exchanges kept laid out: the one shown and its neighbours
AT_LATEST = Msg("chat.at_latest")
AT_FIRST = Msg("chat.at_first")
UNREADABLE = Msg("chat.unreadable")


class Exchange:
    """One exchange as it is shown: the message, Noah's reply, Noah's question.
    unread: it could not be read from the history file."""
    __slots__ = ("user", "body", "question", "unread")

    def __init__(self, user, body, question="", unread=False):
        self.user, self.body, self.question, self.unread = user or "", body or "", question or "", unread


def _saved(cid, n):
    """The references to the first n exchanges of saved conversation cid."""
    return [("db", cid, i) for i in range(n)]


def _exchange_count(cid):
    if HISTORY is None or not cid:
        return 0
    try:
        return HISTORY.exchange_count(cid)
    except Exception as e:
        print("[noah-ui] history count failed: %s" % type(e).__name__, flush=True)
        return 0


def _read_exchange(item):
    """An exchange of a timeline, read from the history file if it is a
    reference. One that cannot be read is shown as such, never a crash."""
    if isinstance(item, Exchange):
        return item
    _, cid, i = item
    try:
        pair = HISTORY.exchange(cid, i) if HISTORY is not None else None
    except Exception as e:
        print("[noah-ui] history exchange not read: %s" % type(e).__name__, flush=True)
        pair = None
    if pair is None:
        return Exchange("", "", unread=True)
    user, reply = pair
    return Exchange(user.text, reply.text, reply.question)


def _exchanges(messages):
    """Messages (in saved order) paired into exchanges."""
    out, user = [], None
    for m in messages:
        if m.role == "user":
            if user is not None:
                out.append(Exchange(user.text, ""))
            user = m
        else:
            out.append(Exchange(user.text if user else "", m.text, m.question))
            user = None
    if user is not None:
        out.append(Exchange(user.text, ""))
    return out


class _Timeline:
    """What the conversation screen (View) and a saved conversation
    (HistoryView) share: the exchanges as references (items), the one shown
    (ex) and its page, read and laid out only when shown (see above)."""

    def _start(self, items, at=None):
        self.items = list(items) or [Exchange("", "")]
        self._laid: collections.OrderedDict = collections.OrderedDict()
        self.ex = self.n - 1 if at is None else max(0, min(int(at), self.n - 1))
        self.page = 0

    @property
    def n(self):
        return len(self.items)

    def shown(self):
        """The exchange on the screen, laid out."""
        lay = self._laid.get(self.ex)
        if lay is None:
            lay = self._lay(self.ex, _read_exchange(self.items[self.ex]))
            self._laid[self.ex] = lay
            while len(self._laid) > TIMELINE_KEEP:
                self._laid.popitem(last=False)
        else:
            self._laid.move_to_end(self.ex)
        return lay

    @property
    def pages(self):
        return self.shown().pages

    def layout(self):
        """Lay out again (new text size or language): the exchange shown
        stays, on its first page (relayout() then keeps the place)."""
        self._laid.clear()
        self.page = 0

    def at_latest(self):
        return self.ex == self.n - 1

    def step(self, delta):
        """One page on (+1) or back (-1); past the end of a reply into the
        next exchange, before its start into the previous one's last page.
        False at the ends of the conversation (nothing changes)."""
        if 0 <= self.page + delta < len(self.pages):
            self.page += delta
            return True
        if not 0 <= self.ex + delta < self.n:
            return False
        self.ex += delta
        self.page = 0 if delta > 0 else len(self.pages) - 1
        return True

    def go(self, ex, page=0):
        """Show exchange ex (clamped) on page page (clamped; -1 = its last)."""
        self.ex = max(0, min(int(ex), self.n - 1))
        last = len(self.pages) - 1
        self.page = last if page < 0 else max(0, min(int(page), last))

    @property
    def cid(self):
        """The saved conversation, when every exchange shown is one of its
        exchanges in order (then a place in it can be remembered by number)."""
        first = self.items[0]
        cid = first[1] if isinstance(first, tuple) else None
        if cid is None or any(not isinstance(it, tuple) or it[1] != cid or it[2] != i
                              for i, it in enumerate(self.items)):
            return None
        return cid

    def position(self):
        """(exchange, exchanges, page, pages), counted from 1."""
        return self.ex + 1, self.n, self.page + 1, len(self.pages)


class _ChatPages:
    """One exchange laid out for the conversation screen: the user's message
    (one line), the reply split into pages, and Noah's question, pinned on
    every page directly above the text box."""

    def __init__(self, ex, question):
        self.user = " ".join(ex.user.split())
        self.body = str(UNREADABLE) if ex.unread else _plain(ex.body)
        self.question = _plain(question)
        d = ImageDraw.Draw(Image.new("L", (8, 8)))
        body, question = self.body, self.question
        qmax = W - 2 * M - 36
        self.qlines = EPD._wrap(d, question, R_ASK, qmax) if question else []
        if len(self.qlines) > 5:                 # the band holds 5 lines: say that
            self.qlines = self.qlines[:5]        # the question goes on, instead of
            self.qlines[4] = _fit(d, self.qlines[4] + " …", R_ASK, qmax)   # cutting it silently
        self.band_h = (44 + len(self.qlines) * R_LINE) if self.qlines else 0
        bottom = BAND_END - self.band_h - 24 if self.qlines else CHAT_ROW_Y + 2   # (as many lines
                                                 # as before the page row, at every text size)
        per_page = max(1, (bottom - BODY_Y) // R_LINE)
        self.per_page = per_page
        lines = EPD._wrap(d, body, R_BODY, W - 2 * M) if body.strip() else []
        self.pages, cur = [], []
        for ln in lines:
            if not cur and not ln.strip():               # no page starts blank
                continue
            cur.append(ln)
            if len(cur) == per_page:
                self.pages.append(cur)
                cur = []
        if cur or not self.pages:
            self.pages.append(cur)


class View(_Timeline):
    """The conversation on the screen: every exchange of it, one at a time
    (see above). View(user, body, question) is a conversation of one
    exchange; View.timeline(items) one of many. pending: Noah's question in
    the latest exchange still waits for an answer (it is shown as "Noah
    asks"; the questions of earlier exchanges as "Noah asked"). turns is the
    context this screen belongs to (assistant.Conversation.turns), so a new
    answer is added to this screen only while it is still that conversation."""

    def __init__(self, user, body, question=""):
        self.pending, self.turns = bool(question), CONV.turns
        self._start([Exchange(user, body, question)])

    @classmethod
    def timeline(cls, items, at=None, page=0, pending=True):
        v = cls.__new__(cls)
        v.pending, v.turns = pending, CONV.turns
        v._start(items, at)
        v.go(v.ex, page)
        return v

    def _lay(self, i, ex):
        latest = i == self.n - 1                 # its question, if still open; the
        return _ChatPages(ex, ex.question if not latest or self.pending else "")   # earlier ones: asked

    def add(self, item, pending):
        """A new exchange, shown on its first page."""
        self.items.append(item)
        self._laid.clear()                       # the latest one before it changes
        self.pending = pending                   # how its question is shown
        self.ex, self.page = self.n - 1, 0

    def asks(self):
        """Noah's question on the screen waits for an answer."""
        return self.at_latest() and self.pending and bool(self.qlines)

    user = property(lambda self: self.shown().user)
    body = property(lambda self: self.shown().body)
    question = property(lambda self: self.shown().question)
    qlines = property(lambda self: self.shown().qlines)
    band_h = property(lambda self: self.shown().band_h)
    per_page = property(lambda self: self.shown().per_page)


_positions: dict = {}              # conversation id -> (exchange, page) last shown, this session


def remember_place(v):
    """Where in a saved conversation the screen is, to come back to it."""
    if isinstance(v, (View, HistoryView)) and v.cid:
        _positions[v.cid] = (v.ex, v.page)


def after_reply(q, reply):
    """The conversation after a new answer: every exchange so far and the new
    one, which is shown, on its first page. The new exchange is a reference
    to the history file when it was saved, else it is kept as it is."""
    cid = CONV.history_id
    n = _exchange_count(cid) if reply.saved else 0
    new = ("db", cid, n - 1) if reply.saved and n else Exchange(q, reply.body, reply.question)
    if isinstance(view, View) and view.turns is CONV.turns:   # this conversation, on its screen
        v = view
        v.add(new, bool(reply.question))
    else:                                        # a new one, or continued from History
        before = _saved(cid, n - 1 if isinstance(new, tuple) else _exchange_count(cid)) if cid else []
        v = View.timeline(before + [new], pending=bool(reply.question))
    remember_place(v)
    return v


# The conversation screens since 2026-12-10 (Chat, and a saved conversation
# read the same way): the name at the top left, the reply bar (◀ Reply 3/5 ▶)
# at the top right, and right above the box the page row: Page 2/4 in the
# middle, what ↑ ↓ do on the right. The keys are in Help; the box is lower.
CHAT_ROW_Y = INPUT_Y + CHAT_DROP - 38   # the page row, right above the text box
BAND_END = CHAT_ROW_Y - 10         # Noah's question ends above it
ARROW_GAP = 22                     # between an arrow of the reply bar and its text


def _fits(d, key, room, font=None, **values):
    """key's text side by side when it fits in room px (in F_HINT, or font),
    else the first language."""
    text = t(key, **values)
    return text if d.textlength(text, font=font or F_HINT) <= room else t(key, first=True, **values)


def _reply_bar(d, v, room, y=64):
    """◀ Reply 3/5 ▶ at the top right, in room px (nothing with one reply).
    Returns its left edge (the margin when there is no bar)."""
    return _arrow_bar(d, "chat.exchange_of", v.ex + 1, v.n, room, y, i=v.ex + 1, n=v.n)


def _arrow_bar(d, key, at, count, room, y=64, right=W - M, **values):
    """key's text (item at of count, from 1) between two arrows at the top
    right (ending at right), in room px; nothing when there is only one. An
    arrow is filled where ← or → leads on, hollow (◁ ▷) at the first and the
    last, so the bar keeps its place and shape. Returns its left edge (right
    when there is no bar)."""
    if count < 2:
        return right
    aw = d.textlength("▶", font=F_HINT)
    text = _fits(d, key, room - 2 * (aw + ARROW_GAP), **values)
    y = _on_line(y, 30)
    d.text((right - aw, y), "▶" if at < count else "▷", font=F_HINT, fill=0)
    right -= aw + ARROW_GAP
    tw = d.textlength(text, font=F_HINT)
    d.text((right - tw, y), text, font=F_HINT, fill=0)
    d.text((right - tw - ARROW_GAP - aw, y), "◀" if at > 1 else "◁", font=F_HINT, fill=0)
    return right - tw - ARROW_GAP - aw


def _page_cues(d, v, y=CHAT_ROW_Y):
    """Page 2/4 in the middle of the row above the box, and on its right what
    ↑ ↓ do: ▼ More on the first page, ▲ Back  ▼ More between, ▲ Back on the
    last. Nothing for a reply of one page."""
    p, pages = v.page, len(v.pages)
    if pages < 2:
        return
    for first in (False, True):
        cues = ([("▲  " + t("chat.back", first=first))] if p > 0 else []) + \
               ([("▼  " + t("chat.more", first=first))] if p < pages - 1 else [])
        cue = "      ".join(cues)
        page = t("chat.page_of", first=first, p=p + 1, pages=pages)
        cw, pw = d.textlength(cue, font=F_HINT), d.textlength(page, font=F_HINT)
        if (W + pw) / 2 + 40 <= W - M - cw:
            break
    y = _on_line(y, 30)
    _center(d, page, F_HINT, y)
    d.text((W - M - cw, y), cue, font=F_HINT, fill=0)


def chat_image(buf="", status=None, cur=None):
    """The conversation screen for the current view."""
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    title = t("chat.title")
    zy, zh = chat_zone()                         # (Help open with Extra large: higher up)
    d.text((M, _on_line(52, 44)), title, font=F_HEAD, fill=0)
    docs = len(CONV.active_docs()) if CONV.library is not None else 0
    left = M + max(150, d.textlength(title, font=F_HEAD) + 30)
    if docs:                                     # documents this conversation searches
        text = "·  " + t("chat.docs", n=docs)
        d.text((left, _on_line(64, 30)), text, font=F_HINT, fill=0)
        left += d.textlength(text, font=F_HINT)
    _reply_bar(d, view, W - M - left - 40)       # ◀ Reply 3/5 ▶
    d.line((M, 116, W - M, 116), fill=0, width=3)
    lab = t("chat.you") + ":  "
    y = _on_line(136, 32)
    d.text((M, y), lab, font=F_YOU_B, fill=0)
    lw = d.textlength(lab, font=F_YOU_B)
    d.text((M + lw, y), _fit(d, view.user, F_YOU, W - 2 * M - lw), font=F_YOU, fill=0)
    y = BODY_Y
    for ln in view.pages[view.page]:
        if y + R_LINE > zy:                      # no line half under the box
            break
        d.text((M, y), ln, font=R_BODY, fill=0)
        y += R_LINE
    if zy > CHAT_ROW_Y:
        _page_cues(d, view)                      # Page 2/4    ▲ Back  ▼ More
    if view.qlines:
        by = BAND_END - view.band_h
        n = max(0, min(len(view.qlines), (zy - by - 44) // R_LINE))   # (all of them, see zy)
        if n:
            d.rectangle((M, by, M + 8, by + 44 + n * R_LINE), fill=0)     # accent bar
            d.text((M + 36, by), t("chat.noah_asks" if view.asks() else "chat.noah_asked"), font=F_LABEL, fill=0)
        y = by + 44
        for ln in view.qlines[:n]:
            d.text((M + 36, y), ln, font=R_ASK, fill=0)
            y += R_LINE
    im.paste(Image.fromarray(input_image(buf, status, cur, zh=zh)), (0, zy))
    return _np(im)


def screen_image(buf="", status=None, cur=None):
    """The whole screen as it is now: with the menu or the keys box while one is
    open, else (on the screens with a text box) the hint that Tab opens the menu."""
    _fit_pages()
    return _with_controls(_screen(buf, status, cur))


def _screen(buf, status, cur):
    if view is None:
        return home_image(buf, status, cur)
    if isinstance(view, HistoryList):
        return history_list_image(buf, status, cur)
    if isinstance(view, HistoryView):
        return history_view_image(buf, status, cur)
    if isinstance(view, SettingsList):
        return settings_image(buf, status, cur)
    if isinstance(view, InfoView):
        return info_image(buf, status, cur)
    if isinstance(view, ModelList):
        return models_list_image(buf, status, cur)
    if isinstance(view, ModelUsbList):
        return model_usb_image(buf, status, cur)
    if isinstance(view, LibraryList):
        return library_list_image(buf, status, cur)
    if isinstance(view, ImportList):
        return import_list_image(buf, status, cur)
    return chat_image(buf, status, cur)


def _screen_name():
    return {type(None): "home", View: "chat"}.get(type(view), type(view).__name__)


def redraw(buf="", status=None, cur=None, deep=True):
    """Repaint the whole screen (home or the conversation) with the current
    text box. deep = GC16 halves, crisp and deghosting: for new content (a
    reply, a new conversation, wake). Page turns use one DU pass."""
    global _partials, _prev_strip
    if _hush[0]:                                 # screens changing on the way to one drawing
        return
    frame = screen_image(buf, status, cur)
    t = time.time()
    with EPD.lock:                               # (no ticker in between: _sent is this frame)
        _sent[0] = None
        if deep:
            EPD._load(frame)
            h1 = (H // 2 + 3) // 4 * 4           # 4-row aligned halves (704/700)
            EPD._display(MODE_GC16, 0, 0, W, h1)
            EPD._display(MODE_GC16, 0, h1, W, H - h1)
            EPD.refreshes = 0
        else:
            EPD.show(frame, MODE_DU)
        _sent[0] = frame
    print("[noah-ui] redraw %s %s (%.1fs)" % (_screen_name(),
          "GC16" if deep else "DU", time.time() - t), flush=True)
    _partials = 0
    zy, zh = _zone()
    _prev_strip = frame[zy:zy + zh].copy()


def _put(mode, img, x, y):
    """Load one part of the screen and show it, and keep _sent true. While it
    runs _sent is None, so also after a transfer that failed: the next page is
    then drawn whole."""
    h, w = img.shape
    with EPD.lock:
        sent, _sent[0] = _sent[0], None
        EPD._load(img, x, y)
        EPD._display(mode, x, y, w, h)
        if sent is not None:
            sent[y:y + h, x:x + w] = img
        _sent[0] = sent


def _runs(on, gap):
    """Where on is True, as (start, end) runs; runs gap apart or less are one."""
    at = np.nonzero(on)[0]
    cuts = np.nonzero(np.diff(at) > gap + 1)[0] + 1
    return [(int(p[0]), int(p[-1]) + 1) for p in np.split(at, cuts) if p.size]


def _changed_parts(before, after):
    """The parts of the screen that differ, as (y0, y1, x0, x1): the lines of
    text, split where there is nothing between them (4 rows and 16 columns at
    a time, what the panel takes; 8 rows and 96 columns apart or more)."""
    on = (before != after).reshape(H // 4, 4, W // 16, 16).any(axis=(1, 3))
    return [((a + c) * 4, (a + e) * 4, x0 * 16, x1 * 16)
            for a, b in _runs(on.any(axis=1), 1)
            for x0, x1 in _runs(on[a:b].any(axis=0), 5)
            for c, e in _runs(on[a:b, x0:x1].any(axis=1), 1)]


def _draw_page(buf, cur, deep=False, status=None, say=True):
    """The same screen with other contents (2026-12-12): another page of a
    conversation, a list or facts, or what a search found. Only what differs
    from what the panel holds is sent, then one DU pass, about 2 s instead of
    5 (a row costs 2.3 ms to send). Whole, with a word first (say), when deep,
    when what the panel holds is not sure, and every time EPD.show() would
    flush the ghosts (EPD.flush_every)."""
    global _partials, _prev_strip
    if _hush[0]:
        return
    if deep or _sent[0] is None or (EPD.refreshes and EPD.refreshes % EPD.flush_every == 0):
        if say:
            update_input(buf, OPENING_PAGE, cur=cur)   # instant sign the key was taken
        redraw(buf, status, cur, deep=deep)
        return
    frame = screen_image(buf, status, cur)
    t = time.time()
    with EPD.lock:
        parts, _sent[0] = _changed_parts(_sent[0], frame), None
        for y0, y1, x0, x1 in parts:
            EPD._load(frame[y0:y1, x0:x1], x0, y0)
        if parts:
            y0, y1 = min(p[0] for p in parts), max(p[1] for p in parts)
            EPD._display(MODE_DU, 0, y0, W, y1 - y0)
            EPD.refreshes += 1
            _partials += 1
        _sent[0] = frame
    zy, zh = _zone()
    _prev_strip = frame[zy:zy + zh].copy()
    print("[noah-ui] page of %s: %.0f%% of the screen sent in %d parts, one DU pass (%.1fs)" % (
        _screen_name(), 100.0 * sum((b - a) * (f - e) for a, b, e, f in parts) / (W * H), len(parts),
        time.time() - t), flush=True)


def show_home(buf="", status=None):
    global view
    view = None
    redraw(buf, status, deep=False)


# ---- boot / loading screen (2026-09-11) ----------------------------------
# The pipeline (chroma + BM25 import ~2.5s) and the LLM warm-up (~6s cold)
# finish before the main loop starts, so if we painted the normal typing
# screen at boot the input box would sit there unresponsive for several
# seconds. Instead we show a calm loading screen with NO input box until the
# assistant is actually live, then flash_home() reveals the typing screen.
# A small ring indicator animates so the device never looks frozen.
BOOT_BAND_Y, BOOT_BAND_H = 780, 120       # full-width strip for the animated dots
_boot_model = [None]               # the model expected at boot, for the early home screen
STARTING = Msg("boot.loading_model")


def _boot_band_im(k):
    """3 rings, k of them filled (k = 0..3): a calm 'working' indicator."""
    im = Image.new("L", (W, BOOT_BAND_H), 255)
    d = ImageDraw.Draw(im)
    r, gap = 16, 90
    cx0 = (W - gap * 2) // 2
    cy = BOOT_BAND_H // 2
    for i in range(3):
        x = cx0 + i * gap
        box = (x - r, cy - r, x + r, cy + r)
        if i < k:
            d.ellipse(box, fill=0)
        else:
            d.ellipse(box, outline=0, width=3)
    return im


def boot_image(k=0):
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _brand(d, im)
    d.line((150, 440, W - 150, 440), fill=0, width=4)
    _center(d, t("boot.starting", sep="  ·  "), F_SUB, 500)     # the same as noah_splash.py
    _center(d, t("boot.moment", sep="  ·  "), F_SUB, 600)
    im.paste(_boot_band_im(k), (0, BOOT_BAND_Y))
    return _np(im)


SPLASH_FLAG = "/run/noah-splash-drawn"   # written by noah_splash.py after it paints


def show_boot():
    """Paint the loading screen, unless the early splash already painted the
    same image this boot: that second full-screen DU pass (a full frame load,
    1.3 MB over SPI, about 4 s like a page turn) changed nothing on the glass.
    The flag is used once, so a later restart of Noah paints it again."""
    try:
        os.remove(SPLASH_FLAG)
        print("[noah-ui] loading screen already painted by the splash", flush=True)
        return
    except OSError:
        pass
    _sent[0] = None
    EPD.show(boot_image(0), MODE_DU)


def _draw_early_home(drawn):
    """The home screen while the model still loads. drawn[0] says it is up;
    if it fails, main() draws the home screen the usual way."""
    try:
        os.remove(SPLASH_FLAG)                   # used once, like in show_boot()
    except OSError:
        pass
    try:
        flash_home(STARTING)
        drawn[0] = True
    except Exception as e:
        print("[noah-ui] early home screen failed: %s" % e, flush=True)


def _boot_ticker(done):
    """Animate the ring band via cheap full-width partial DU until done is set."""
    k = 0
    while not done.wait(0.7):
        k = k % 3 + 1
        try:
            strip = _np(_boot_band_im(k))
            _put(MODE_DU, strip, 0, BOOT_BAND_Y)   # (load and display under one lock, so the
                                                 # main thread cannot interleave)
        except Exception:
            return


_home_np = None
_sleep_req = False
SLEEP_FLAG = "/run/noah-sleep-drawn"


def _on_sleep_signal(signum, frame):
    global _sleep_req
    _sleep_req = True


signal.signal(signal.SIGUSR1, _on_sleep_signal)


# ---- power-off screen (2026-09-02, fresh design) -------------------------
# Noah watches the power-button input events itself (logind is set to ignore
# the key): short press = suspend exactly as before; holding ~3s draws the
# FIKUR screen and does a clean poweroff. E-ink keeps the image unpowered,
# so the off screen stays visible the whole time the device is off. A TERM
# handler covers other clean shutdowns (sudo poweroff); restarts/reboots
# deliberately draw nothing.
_off_req = [None]                      # None | "button" | "term"
# By full path: Noah runs as root, so it must not run whatever "systemctl"
# comes first on PATH. (/usr/bin on Ubuntu; /bin is the same directory there.)
SYSTEMCTL = next((p for p in ("/usr/bin/systemctl", "/bin/systemctl") if os.path.exists(p)),
                 "systemctl")


def draw_off_screen():
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _brand(d, im)
    d.line((150, 440, W - 150, 440), fill=0, width=4)
    _center(d, t("power.off_title", sep="  ·  "), F_SUB, 480)
    _pair(d, "power.off_press", F_SUB, 620, 680)
    _show_deep(_np(im))                          # crisp: image persists for days on the dead panel
    print("[noah-ui] off screen drawn", flush=True)


def _show_deep(frame):
    """The whole panel, deep (GC16), in 4-row aligned halves (704/700): one
    full-screen GC16 pass power-aborts on the thin 5V feed."""
    _sent[0] = None
    EPD._load(frame)
    h1 = (H // 2 + 3) // 4 * 4
    EPD._display(MODE_GC16, 0, 0, W, h1)
    EPD._display(MODE_GC16, 0, h1, W, H - h1)


def _handle_off_request(source):
    """Draw the off screen and power off. Does not return, unless the
    power-off itself was refused: then the request is cleared and False is
    returned, so the caller repaints and Noah keeps running."""
    try:
        draw_off_screen()
    except Exception as e:                       # the off screen is nice to have,
        print("[noah-ui] off screen failed: %s" % e, flush=True)   # the power-off is not
    if source == "button":
        try:
            r = subprocess.run([SYSTEMCTL, "poweroff"], capture_output=True,
                               text=True, timeout=15)
            ok, err = r.returncode == 0, (r.stderr or "").strip()
        except Exception as e:
            ok, err = False, str(e)
        if not ok:                               # e.g. an inhibitor: exiting now
            print("[noah-ui] power-off failed, staying on: %s" % err, flush=True)
            _off_req[0] = None                   # would leave the FIKUR screen up
            return False                         # over a dead UI and a dead button
    time.sleep(1)
    os._exit(0)


def _run_watching_power(fn, before_off=None, on_tick=None):
    """Run fn() in a worker thread and wait for it, while still acting on a
    power-off request (a long press, or a system shutdown). Without this a
    long press, or `poweroff`, waited for a slow model call to finish, and a
    shutdown killed Noah before the off screen was drawn. before_off stops
    whatever is drawing (a ticker) before the off screen goes up. on_tick
    runs every 0.2 s while waiting (a key watch). Returns fn's result, or
    raises its exception."""
    box = {}

    def work():
        try:
            box["value"] = fn()
        except BaseException as e:               # handed to the waiting thread
            box["error"] = e

    t = threading.Thread(target=work, daemon=True)
    t.start()
    while t.is_alive():
        t.join(0.2)
        if on_tick:
            on_tick()
        if _off_req[0]:
            if before_off:
                before_off()
            _handle_off_request(_off_req[0])     # returns only if it was refused
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _wait_for_panel(retry_s=30.0):
    """No panel at start: keep the power button working, and retry the panel
    until it answers. A dead panel (2026-09-16: HRDY stuck low) needs a power
    cycle, which the long press now still gives."""
    global EPD
    next_try = time.monotonic() + retry_s
    while EPD is None:
        if _off_req[0]:
            _handle_off_request(_off_req[0])     # no screen to draw, powers off
        if time.monotonic() >= next_try:
            try:
                EPD = assistant.EPD = assistant.EInk()
                apply_display()
                print("[noah-ui] e-ink panel is up", flush=True)
            except Exception as e:
                print("[noah-ui] panel still unavailable: %s" % e, flush=True)
                next_try = time.monotonic() + retry_s
        time.sleep(0.5)


def _on_term(signum, frame):
    try:
        jobs = subprocess.run([SYSTEMCTL, "list-jobs", "--no-legend"],
                              capture_output=True, text=True, timeout=2).stdout
        if re.search(r"(poweroff|halt)\.target\s+\S*\s*start", jobs):
            _off_req[0] = "term"       # main loop draws, then exits
            return
    except Exception:
        pass
    os._exit(0)


signal.signal(signal.SIGTERM, _on_term)


def _since_boot():
    """Seconds since boot, counting time spent asleep. Wake checks use this,
    not the wall clock: on the device the first internet time sync moved the
    wall clock and was taken for a wake (extra full redraw, the keys of that
    moment dropped, the power button ignored for 5 s; HIL test 2026-11-06)."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):          # not Linux: no sleep to detect
        return time.monotonic()


def _find_power_devices():
    devs, name = [], ""
    try:
        for ln in open("/proc/bus/input/devices"):
            if ln.startswith("N: "):
                name = ln
            elif ln.startswith("H: ") and ("Power" in name or "gpio-keys" in name):
                m = re.search(r"event(\d+)", ln)
                if m:
                    devs.append("/dev/input/event" + m.group(1))
    except Exception:
        pass
    return devs


HOLD_OFF_S = 3.0                   # the power button held this long powers off; shorter: sleep


def _power_button_thread():
    devs = _find_power_devices()
    if not devs:
        print("[noah-ui] power watcher: NO BUTTON DEVICE FOUND", flush=True)
        return
    fds = [os.open(d, os.O_RDONLY) for d in devs]
    print("[noah-ui] power watcher on %s" % ",".join(devs), flush=True)
    pressed_at = None
    guard_until = 0.0                  # ignore the wake press after resume
    last_tick = _since_boot()
    while True:
        try:
            r, _, _ = select.select(fds, [], [], 0.25)
            now = _since_boot()
            if now - last_tick > 5.0:      # we slept through a suspend: the next
                guard_until = now + 5.0    # events are the wake press - ignore
                pressed_at = None
            last_tick = now
            for fd in r:
                try:
                    data = os.read(fd, 24 * 16)
                except OSError:
                    continue
                for off in range(0, len(data) - 23, 24):
                    _, _, etype, code, value = struct.unpack_from("llHHi", data, off)
                    if etype != 1 or code != 116:        # EV_KEY, KEY_POWER
                        continue
                    if value == 1:
                        pressed_at = now
                    elif value == 0 and pressed_at is not None:
                        held = now - pressed_at
                        pressed_at = None
                        if now < guard_until:
                            continue
                        if held < HOLD_OFF_S:    # any release before HOLD_OFF_S
                            print("[noah-ui] button: suspend", flush=True)   # power-off = short press
                            subprocess.Popen([SYSTEMCTL, "suspend"])
            if pressed_at is not None and _since_boot() - pressed_at >= HOLD_OFF_S:
                pressed_at = None
                if _since_boot() >= guard_until:
                    print("[noah-ui] button held: powering off", flush=True)
                    _off_req[0] = "button"
        except Exception as e:             # an unhandled error must not kill the
            print("[noah-ui] power watcher error (continuing): %s" % e, flush=True)
            time.sleep(2.0)                # watcher: that silently disables sleep/off


def draw_sleep_screen():
    """Painted just before suspend so a sleeping device is unmistakable."""
    global _partials, _prev_strip
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    # The wordmark is no longer where the home screen has it (2026-12-10),
    # so its heavy pixels flip both ways: deep (GC16) here, so no ghost of
    # the home screen stays for the hours Noah sleeps; the wake redraw is
    # deep too.
    _brand(d, im)
    d.line((150, 440, W - 150, 440), fill=0, width=4)
    _center(d, t("power.sleep_title", sep="  ·  "), F_SUB, 480)
    _pair(d, "power.sleep_press", F_SUB, 620, 680)
    _show_deep(_np(im))
    _partials = 0
    _prev_strip = None
    try:
        open(SLEEP_FLAG, "w").write("1")
    except Exception:
        pass
    print("[noah-ui] sleep screen drawn", flush=True)


def ensure_home_slot():
    """Park the home screen in controller RAM once; reuse forever."""
    global _home_loaded, _home_np
    if not _home_loaded:
        _home_np = home_image("", Msg("status.ready"))
        EPD.load_page(_home_np, HOME_SLOT)
        _home_loaded = True


def flash_home(status=None):
    """-> home: FULL-SCREEN deep repaint - fresh home image loaded into the
    main buffer, then GC16 over each half (full screen in one GC16 pass
    power-aborts on the thin 5V feed; halves complete). GC16 drives every
    pixel regardless of the controller's frame belief, so each return home
    self-heals whatever the fast A2 typing mode or a glitched command left
    behind (user-chosen 2026-08-29: dumb full repaints beat smart diffs on
    this hardware). The old stitched-frame bug blamed on these halves was
    actually the slot-overlap RAM bug, since fixed; halves run from the
    MAIN buffer only - area ops from imgbuf are the weeks-proven class.
    The conversation screen gets the same deep repaint through redraw()."""
    global view
    view = None
    redraw("", status, deep=True)


def _align16(a, b, limit):
    a = max(0, (a // 16) * 16)
    b = min(limit, ((b + 15) // 16) * 16)
    return a, b


def update_input(buf, status=None, mode=MODE_DU, cur=None, cursor=True, count=None):
    """Refresh just the input zone, sending only the changed sliver."""
    global _partials, _prev_strip
    if _hush[0]:
        return
    strip = input_image(buf, status, cur, cursor, count)
    zy, zh = _zone()
    if _partials >= _partial_limit:           # ghost management: the zone is the only
        _put(MODE_GC16, strip, 0, zy)         # area that takes partials, so a GC16
                                              # pass over it is enough
        _partials, _prev_strip = 0, strip
        return
    prev, _prev_strip = _prev_strip, strip
    if prev is not None and prev.shape == strip.shape:
        diff = np.any(prev != strip, axis=0)
        cols = np.nonzero(diff)[0]
        if cols.size == 0:
            return
        x0, x1 = _align16(int(cols[0]), int(cols[-1]) + 1, W)
        rows = np.nonzero(np.any(prev[:, x0:x1] != strip[:, x0:x1], axis=1))[0]
        y0, y1 = _align16(int(rows[0]), int(rows[-1]) + 1, zh)
        if (x1 - x0) * (y1 - y0) < 0.6 * W * zh:   # small change: send sliver
            _put(mode, strip[y0:y1, x0:x1], x0, zy + y0)
            _partials += 1
            return
    _put(mode, strip, 0, zy)
    _partials += 1


class KeyboardGone(Exception):
    """The keyboard's terminal was closed or hung up."""


_eof_reads = [0]


def read_bytes(timeout):
    """The keyboard's bytes: the terminal's, and before them the ones only the
    key events show (CtrlWatch posts a tap of the ⊞ key as ESC [ 29 ~)."""
    r, _, _ = select.select([sys.stdin, CTRL.posted], [], [], timeout)
    if not r:
        return b""
    posted = CTRL.take() if CTRL.posted in r else b""
    if sys.stdin not in r:
        return posted
    try:
        data = os.read(sys.stdin.fileno(), 64)
    except OSError:
        data = b""
    if data or posted:
        _eof_reads[0] = 0 if data else _eof_reads[0]
        return posted + data                     # (an escape sequence cut at the end stays last)
    # Readable but empty: in cbreak mode a live terminal always gives at least
    # one byte, so this is end of file (the tty was hung up). select keeps
    # saying "readable", which spun the loop at 100% CPU with no keys working.
    # A few in a row: give up, so systemd restarts Noah on a fresh terminal.
    _eof_reads[0] += 1
    if _eof_reads[0] >= 20:
        raise KeyboardGone("the keyboard terminal closed")
    time.sleep(0.1)
    return b""


def drain():
    while read_bytes(0):
        pass
    CTRL.clear()                                 # the notes of the keys dropped (Ctrl, Esc)


_startup_notice = [None]           # a model notice for the first screen
READY = threading.Event()          # set once Noah takes questions


def warm_model():
    """Pick the model (models.py: the saved choice, else the default, else
    the first chat model) and load it with the context size every call uses,
    so the first question does not reload it. A saved model that is gone or
    does not load is replaced by another one, and the first screen says so."""
    print("[noah-ui] warming LLM...", flush=True)
    try:
        name, notice, wanted, ok = models.startup(assistant._estimate)
    except Exception as e:
        print("[noah-ui] warmup failed: %s" % e, flush=True)
        return False
    print("[noah-ui] model %s, %s" % (name, notice or "as chosen"), flush=True)
    if notice == "none":
        _startup_notice[0] = MODELS_NONE
    elif ok and notice == "gone" and wanted and name:
        _startup_notice[0] = model_status("startup-gone", name, wanted)
    elif ok and notice == "fallback" and wanted and name:
        _startup_notice[0] = model_status("startup-fallback", name, wanted)
    return ok


# What people ask Noah (often about their health) must not pile up in the
# system journal on disk: the log records only sizes, unless a developer turns
# the text on for debugging with NOAH_LOG_TEXT=1 in the service environment.
LOG_TEXT = os.environ.get("NOAH_LOG_TEXT") == "1"


def _private(text):
    return repr(text) if LOG_TEXT else "<%d chars>" % len(text or "")


THINKING = Msg("status.thinking")
FAILED = E("status.failed")
PARTIAL = E("status.partial")
OFF_FAILED = E("power.off_failed")
NOT_CAUGHT = E("status.not_caught")
TOO_LONG = E("status.too_long")
MODEL_FAILED = E("status.model_failed")
# shown at once (a small strip refresh) while a slow full repaint runs: a whole
# page takes about 4 s on the panel and a new conversation about 5.5 s, and
# until now the screen did not change at all in that time
OPENING_PAGE = Msg("status.opening_page")
STARTING_NEW = Msg("status.starting_new")


def send(text):
    """Send one message in the conversation. The box keeps showing the text
    (no cursor) with a live elapsed-seconds status. Returns the Reply, or
    None when Noah gave no reply."""
    update_input(text, THINKING, cursor=False)
    print("[noah-ui] Q: %s" % _private(text), flush=True)
    t0 = time.time()
    done = threading.Event()
    busy = {"until": 0.0, "now": False}          # a key pressed meanwhile: BUSY_KEYS a while

    def ticker():                                # live elapsed-seconds status (every 6 s), the
        drawn, noted = time.monotonic(), False   # note at once, the seconds again after it
        while not done.wait(0.2):
            now = time.monotonic()
            note = now < busy["until"]
            if not (busy["now"] or noted != note or (not note and now - drawn >= 6.0)):
                continue
            busy["now"], noted, drawn = False, note, now
            try:
                with EPD.lock:                   # hold across load+display so the
                    update_input(text, BUSY_KEYS if note else "%s  %ds" % (THINKING, time.time() - t0),
                                 cursor=False)   # main thread cannot interleave
            except Exception:
                return

    def watch_keys():                            # every 0.2 s: keys pressed while thinking are
        if _busy_keys() and time.monotonic() >= busy["until"]:   # dropped, and the status
            busy.update(until=time.monotonic() + BUSY_NOTE_S, now=True)   # line says so

    def stop_ticker():
        done.set()
        th.join(timeout=25)                      # a refresh can poll for up to 20s

    th = threading.Thread(target=ticker, daemon=True)
    th.start()
    try:                                         # the answer runs in a worker, so a
        reply = _run_watching_power(             # long press still powers off now
            lambda: assistant.converse(text, CONV), before_off=stop_ticker, on_tick=watch_keys)
    except Exception as e:                       # NoReply, or anything unexpected
        print("[noah-ui] answer error: %s" % e, flush=True)
        return None
    finally:
        stop_ticker()
    print("[noah-ui] answered in %.1fs, %d chars, follow-up %s%s: %s" % (
        time.time() - t0, len(reply.body), _private(reply.question),
        " (FAILED)" if reply.failed else "", _private(reply.body[:120])), flush=True)
    return reply


def turn_page(delta, buf, cur):
    """Show the next (+1) or previous (-1) page of the reply. SINGLE-BUFFER
    paging: controller RAM holds exactly two frames (8bpp footprints - see
    HOME_SLOT note), so pages go through the main buffer. A page turn costs
    ~2s (_draw_page(); the whole screen ~4s); the old dual-slot preload
    SILENTLY CORRUPTED overlapping frames and must never come back at this
    RAM size.
    In a conversation the pages go on into the next exchange and back into
    the previous one (see the timeline); at its ends only the status
    changes."""
    if isinstance(view, (View, HistoryView)):
        if view.n < 2 and len(view.pages) < 2:
            return False
        if not view.step(delta):
            end = (AT_LATEST if delta > 0 else AT_FIRST) if view.n > 1 else \
                Msg("status.last_page") if delta > 0 else Msg("status.first_page")
            update_input(buf, end, cur=cur)
            return False
        return _show_place(buf, cur)
    if view is None or len(view.pages) < 2:
        return False
    idx = view.page + delta
    if not 0 <= idx < len(view.pages):
        update_input(buf, Msg("status.last_page") if delta > 0 else Msg("status.first_page"), cur=cur)
        return False
    view.page = idx
    if getattr(view, "sel", None) is not None and getattr(view, "rows", None):
        view.sel = idx * view.per_page           # never a selected row that is not shown
    _draw_page(buf, cur, deep=_deep_pages)
    drain()                                      # a held key must not skip pages
    return True


def _show_place(buf, cur):
    """Draw the conversation where it now is (a page turn: one DU pass, or
    GC16 with the cleaner refresh), and remember the place."""
    remember_place(view)
    _draw_page(buf, cur, deep=_deep_pages)
    drain()                                      # a held key must not skip pages
    return True


def jump(latest, buf, cur):
    """Ctrl+End or /end: the latest reply, on its first page; Ctrl+Home or
    /top: the start of the conversation. Already there, only the status says
    so (nothing is redrawn). Elsewhere there is no conversation to move in."""
    if not isinstance(view, (View, HistoryView)):
        update_input(buf, Msg("chat.nothing_yet"), cur=cur)
        return False
    ex = view.n - 1 if latest else 0
    if (view.ex, view.page) == (ex, 0):
        update_input(buf, AT_LATEST if latest else AT_FIRST, cur=cur)
        return False
    view.go(ex, 0)
    return _show_place(buf, cur)


def new_conversation(keep=""):
    """Start a new conversation. Returns the text for the box: a draft set
    aside in History comes back in the new conversation, then keep (the text
    that was in the box; else "")."""
    global view
    update_input("", STARTING_NEW, cursor=False)   # instant sign, the repaint is slow
    CONV.reset()
    if isinstance(view, (ModelList, ModelUsbList)):   # its set-aside text comes back too
        _hist["parked"] = " ".join(t for t in (_hist["parked"], leave_models()) if t)[:MAX_INPUT]
    if isinstance(view, (LibraryList, ImportList)):
        _hist["parked"] = " ".join(t for t in (_hist["parked"], leave_library()) if t)[:MAX_INPUT]
    park_draft()
    draft = _join(take_parked(), keep)
    _hist.update(back=None, confirm=None, sel=None)
    view = None
    print("[noah-ui] new conversation", flush=True)
    redraw(draft, DRAFT_BACK if draft else Msg("status.new_conversation"), len(draft), deep=True)
    return draft


# ---- conversation history screens (2026-11-02) ---------------------------
# Keyboard only, the same conventions as everywhere else: commands are typed
# into the box and sent with ENTER, an empty box turns pages with ENTER and
# BACKSPACE, ESC (if the keyboard has one) goes back on an empty box.
#
#   /h + ENTER          the History list, newest first (from any screen)
#   N + ENTER           open conversation N to read it
#   /r N name + ENTER   rename N (in a conversation: /r name)
#   /d N + ENTER        delete N, after a "po / yes" confirmation (in a
#                       conversation: /d); /d all deletes everything, also
#                       after a confirmation
#   /b + ENTER or ESC   back: conversation -> list -> where you were
#   typing in an open conversation continues it (its context comes back)
#   /re + ENTER         a new conversation, as always
#
# Refreshes: the list and its pages use one DU pass like answer pages; opening
# a conversation gets the deep GC16 repaint like a new reply; messages,
# confirmations and wrong numbers touch only the status strip; a rename
# refreshes only the changed band.
HISTORY_CMDS = ("/h", "/history", "/historia")
BACK_CMDS = ("/b", "/back", "/kthehu")
YES = ("po", "p", "yes", "y")
# The pages without a text box (the user's drawing, 2026-12-02): a title and the
# small Noah mark, a rule, rows with a title and a line under it, the selected
# one in black, a rule, and the keys at the bottom right.
SET_Y, SET_RULE = 156, 1276        # the first row, and the rule over the footer
LIST_Y = SET_Y                     # first row of a list
# The History list since 2026-12-11: the header (History, ◀ Page 1/3 ▶), the
# search box under it (what is typed goes there; the box and its status line
# are the zone that typing refreshes), then 10 conversations a page.
HIST_TOP, HIST_ZONE_H = 128, 144   # the search zone (16 px steps, for the sliver updates)
HIST_ROW_H, HIST_ROWS = 104, 10    # a conversation: its name and the date, the replies under
HIST_LIST_Y = HIST_TOP + HIST_ZONE_H + 8


def _hist_layout():
    """The places of the History list: with Extra large its rows and the
    search zone are taller, so a page holds 8 conversations, not 10."""
    global HIST_ZONE_H, HIST_ROW_H, HIST_ROWS, HIST_LIST_Y
    HIST_ZONE_H, HIST_ROW_H, HIST_ROWS = (144, 104, 10) if UI == 1 else (160, 128, 8)
    HIST_LIST_Y = HIST_TOP + HIST_ZONE_H + 8


SEARCH_S = 0.6                     # typing paused this long: the list narrows to what is typed
LABEL_H = 44                       # a "You" / "Noah" label line in a conversation
OLD_CLOCK = 1_700_000_000          # before Nov 2023: the clock was never set

HISTORY_OPENING = Msg("history.opening")
CONV_OPENING = Msg("history.opening_conv")
HISTORY_LIST_HINT = Msg("history.list_hint")
HISTORY_BACK_HINT = Msg("common.back_hint")
HISTORY_READ_HINT = Msg("history.read_hint")
HISTORY_RENAMED = Msg("history.renamed")
HISTORY_DELETED = Msg("common.deleted")
HISTORY_KEPT = Msg("common.not_deleted")
HISTORY_NO_NUMBER = E("history.no_number")
HISTORY_NEED_TITLE = E("history.need_title")
HISTORY_NEED_NAME = E("history.need_name")
HISTORY_GONE = E("history.gone")
HISTORY_ERROR = E("history.error")
HISTORY_PAUSED = Msg("history.paused")
HISTORY_OFF_ERR = E("history.off")
NOT_SAVED = E("history.not_saved")
DRAFT_BACK = Msg("status.draft_back")
ALL = object()                     # "/d all" waiting for its confirmation
ALL_WORDS = ("all", "gjitha", "të gjitha", "te gjitha")
CONFIRM_ALL = E("history.confirm_all")
HISTORY_ALL_DELETED = Msg("history.all_deleted")
_hist = {"sel": None,              # the highlighted row, kept while reading it
         "draft": "",              # the box's text when History was opened
         "back": None,             # the screen to return to from the list
         "confirm": None,          # conversation id waiting for "po / yes"
         "parked": ""}             # that draft, after leaving History another way


def _join(*texts):
    return " ".join(t for t in texts if t)[:MAX_INPUT]


def park_draft():
    """History was left without Back (another conversation continued, or a
    new one started): the draft set aside when it opened is kept, to come
    back the next time the box is empty, instead of being dropped."""
    _hist["parked"] = _join(_hist["parked"], _set["draft"], _hist["draft"])
    _hist["draft"] = _set["draft"] = ""


def take_parked():
    text, _hist["parked"] = _hist["parked"], ""
    return text


def _when(ts):
    """A date for the list, or "" when the clock was clearly never set."""
    if not ts or ts < OLD_CLOCK:
        return ""
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def confirm_text(title):
    """Asks before a delete, naming what goes (the name as it is, never
    translated); drawn bold with the warning sign."""
    d = ImageDraw.Draw(Image.new("L", (8, 8)))
    return E("common.confirm_delete", title=_fit(d, title, F_STATUS_B, 520))


class HistoryList:
    """The saved conversations, newest first, HIST_ROWS per page and
    numbered across pages (the number is what the user types). all: every
    one; rows: those the search (query) found, all of them without one."""
    qlines = ()
    top = property(lambda self: HIST_LIST_Y)
    bottom = property(lambda self: HIST_LIST_Y + HIST_ROWS * HIST_ROW_H)
    row_h = property(lambda self: HIST_ROW_H)

    def __init__(self, rows, current_id=None, off=False):
        self.per_page = HIST_ROWS
        self.all, self.current_id, self.off = list(rows), current_id, off
        self.query = ""
        self.show(self.all)

    def show(self, rows):
        """These rows, from the first page, the first one highlighted."""
        self.rows, n = list(rows), self.per_page
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = 0
        self.sel = 0 if self.rows else None      # the selected row: the first one, then
                                     # where the arrows (or SPACE, a page on) put it

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None


class HistoryView(_Timeline):
    """One saved conversation to read, an exchange at a time like the
    conversation screen (see the timeline): a label line before the message
    and before the reply, the reply as it was shown, Noah's question in
    bold, paginated to the body area. Read from the history file exchange by
    exchange (messages, when given, are used instead: the tests). Opens where
    it was last read in this session, else on the latest exchange."""
    qlines = ()

    def __init__(self, info, messages=None):
        self.info, self.id = info, info.id
        if messages is not None:
            self.models = list(dict.fromkeys(m.model for m in messages
                                             if m.role == "assistant" and m.model))
            items = _exchanges(messages)
        else:
            try:
                self.models = HISTORY.models(info.id)
            except Exception as e:
                print("[noah-ui] models not read: %s" % type(e).__name__, flush=True)
                self.models = []
            items = _saved(info.id, info.message_count // 2)
        self._knows = ([], 0)                    # its collections, and how many documents
        if LIBRARY is not None:
            try:
                choice = LIBRARY.conversation_choice(info.id)
                if choice:
                    names = {c.id: c.name for c in LIBRARY.collections()}
                    self._knows = (["▣ " + names[c] for c in sorted(choice[1]) if c in names],
                                   len(choice[0]))
            except Exception as e:
                print("[noah-ui] knowledge not read: %s" % type(e).__name__, flush=True)
        self._start(items)
        if self.id in _positions:                # read before (this session): there again
            self.go(*_positions[self.id])

    @property
    def knowledge(self):
        """What it searched, in the words of the moment."""
        names, docs = self._knows
        return "  ".join(names + ([t("history.docs_short", n=docs)] if docs else []))

    def _lay(self, i, ex):
        return _ReadPages(ex)


class _ReadPages:
    """One exchange laid out for reading: [(text, font, height)] per page."""

    def __init__(self, ex):
        d = ImageDraw.Draw(Image.new("L", (8, 8)))
        items = [(Msg("chat.you"), F_YOU_B, z(LABEL_H))]         # in words when drawn
        lines = lambda text, font: [(ln, font, R_LINE) for ln in EPD._wrap(d, text, font, W - 2 * M)]   # noqa: E731
        if ex.user.strip():
            items += lines(_plain(ex.user), R_BODY)
        items.append(("Noah", F_YOU_B, z(LABEL_H)))
        body = UNREADABLE if ex.unread else _plain(ex.body)
        if str(body).strip():
            items += lines(str(body), R_BODY)
        if ex.question:
            items += lines(_plain(ex.question), R_ASK)
        room = CHAT_ROW_Y + 2 - BODY_Y           # down to the page row, as on the conversation screen
        self.pages, cur, used = [], [], 0
        for i, it in enumerate(items):
            need = it[2]
            if it[1] is F_YOU_B and i + 1 < len(items):
                need += items[i + 1][2]          # never a label alone at a page end
            if cur and used + need > room:
                self.pages.append(cur)
                cur, used = [], 0
            cur.append(it)
            used += it[2]
        if cur or not self.pages:
            self.pages.append(cur)




def history_list_image(buf="", status=None, cur=None):
    """The History list (2026-12-11): History at the top left, ◀ Page 1/3 ▶ at
    the top right, the search box under the rule, and the conversations, ten
    a page: the name with when it was last added to on its right, and how
    many replies under it. The keys are in Help."""
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    title = t("history.title")
    d.text((M, _on_line(52, 44)), title, font=F_HEAD, fill=0)
    left = M + d.textlength(title, font=F_HEAD) + 40
    _arrow_bar(d, "chat.page_of", v.page + 1, len(v.pages), W - M - left, p=v.page + 1, pages=len(v.pages))
    d.line((M, 116, W - M, 116), fill=0, width=3)
    mid = (v.top + v.bottom) // 2
    if v.off:
        _pair(d, "history.off", F_SUB, mid - 120, mid - 60)
    elif not v.all:
        _pair(d, "history.empty", F_SUB, mid - 120, mid - 60)
        _center(d, t("history.saved_auto") if CONV.saving else str(HISTORY_PAUSED), F_HINT, mid + 40)
    elif not v.rows:
        _center(d, _fit(d, t("history.no_match", q=v.query), F_SUB, W - 2 * M), F_SUB, mid - 80)
    else:
        now = time.time()
        first = v.page * v.per_page
        for i, row in enumerate(v.pages[v.page]):
            current = row.id == v.current_id     # the conversation still in progress
            _page_row(im, d, v, first + i, ("● " if current else "") + row.title,
                      t("history.replies", n=row.message_count // 2),
                      right=_when_label(row.updated_at, now), right_dy=-38)
    zy, zh = _zone()
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, zy))
    return _np(im)


def _when_label(ts, now=None):
    """When a conversation was last added to, for the History list
    (2026-12-11): Today, Yesterday, This week (2 to 6 days ago), else the
    day (Dec 1), with the year when it is not this year (Dec 1, 2025); in
    the first language only, as the row has room for one. "" when the clock
    was clearly never set."""
    if not ts or ts < OLD_CLOCK:
        return ""
    day = datetime.date.fromtimestamp(ts)
    today = datetime.date.fromtimestamp(time.time() if now is None else now)
    ago = (today - day).days
    if ago < 7:
        return t("history.today" if ago <= 0 else "history.yesterday" if ago == 1 else "history.this_week",
                 first=True)
    month = t("history.months", first=True).split()[day.month - 1]
    return t("history.date" if day.year == today.year else "history.date_year", first=True,
             d=day.day, m=month, y=day.year)


def search_image(buf, status=None, cur=None, cursor=True):
    """The History search zone: a one line box with a magnifier and what is
    typed (or, empty, what it is for), the status line under it. A long text
    scrolls to keep the cursor in view."""
    im = Image.new("L", (W, HIST_ZONE_H), 255)
    d = ImageDraw.Draw(im)
    _count_shown[0] = len(buf)                   # no count here: nothing to catch up on
    top, bottom = 8, 8 + 86
    d.rectangle((M, top, W - M, bottom), outline=0, width=4)
    cy = (top + bottom) // 2                     # the magnifier: a ring and its handle
    d.ellipse((M + 24, cy - 17, M + 50, cy + 9), outline=0, width=4)
    d.line((M + 46, cy + 5, M + 58, cy + 17), fill=0, width=5)
    x = M + 80
    if buf:
        cur = len(buf) if cur is None else max(0, min(cur, len(buf)))
        room, start = W - M - 30 - x, 0
        while d.textlength(buf[start:cur], font=F_SUB) > room:
            start += 1                           # the part around the cursor
        end = len(buf)
        while end > cur and d.textlength(buf[start:end], font=F_SUB) > room:
            end -= 1
        d.text((x, _on_line(top + 20, 40)), buf[start:end], font=F_SUB, fill=0)
        cx = x + int(d.textlength(buf[start:cur], font=F_SUB)) + 3
    else:
        d.text((x + 16, _on_line(top + 26, 30)), _fit(d, t("history.search"), F_HINT, W - M - 30 - x - 16),
               font=F_HINT, fill=0)
        cx = x
    if cursor:
        d.rectangle((cx, top + 20, cx + 4, bottom - 20), fill=0)
    status = prompt_status() if status is None else status
    if status:
        shown, font = _status_text(d, status)
        d.text((M, bottom + 8), _fit(d, shown, font, W - 2 * M), font=font, fill=0)
    return _np(im)


def history_view_image(buf="", status=None, cur=None):
    """A saved conversation, read the way the conversation screen shows one
    (2026-12-10): its name at the top left, ◀ Reply 3/8 ▶ at the top right,
    when and how long under the rule, the exchange, and right above the box
    the page row (Page 2/4, ▲ Back ▼ More). The keys are in Help."""
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    zy, zh = chat_zone()
    left = _reply_bar(d, v, (W - 2 * M) // 2)
    d.text((M, _on_line(52, 44)), _fit(d, v.info.title, F_HEAD, left - M - 40), font=F_HEAD, fill=0)
    d.line((M, 116, W - M, 116), fill=0, width=3)
    asked = v.info.message_count // 2
    meta = "%s%s" % (_when(v.info.updated_at) + "   " if _when(v.info.updated_at) else "",
                     t("history.questions", n=asked))
    if v.models:                                 # which model answered (v2 files on)
        meta += "   ·   " + ", ".join(v.models)
    if v.knowledge:                              # what it searched (2026-11-03)
        meta += "   ·   " + v.knowledge
    d.text((M, _on_line(136, 32)), _fit(d, meta, F_YOU, W - 2 * M), font=F_YOU, fill=0)
    y = BODY_Y
    for text, font, h in v.pages[v.page]:
        if y + h > zy:                           # no line half under the box (see chat_image)
            break
        if font is not None:
            d.text((M, y + (4 if font is F_YOU_B else 0)), str(text), font=font, fill=0)
        y += h
    if zy > CHAT_ROW_Y:
        _page_cues(d, v)                         # Page 2/4    ▲ Back  ▼ More
    im.paste(Image.fromarray(input_image(buf, status, cur, zh=zh)), (0, zy))
    return _np(im)


_row_moves = 0


def redraw_band(y0, y1):
    """Refresh only rows y0..y1 of the current screen (one DU pass): for a
    change confined to one place, like a renamed title."""
    global _row_moves
    if _hush[0]:
        return
    frame = screen_image("", None, None)
    y0, y1 = max(0, y0 // 4 * 4), min(H, (y1 + 3) // 4 * 4)
    mode = MODE_DU
    if (_full_page() or isinstance(view, HistoryList)) and y1 - y0 <= 400:   # the solid black row ghosts:
        _row_moves += 1                          # now and then the same rows with GC16
        if _row_moves >= _partial_limit:
            mode, _row_moves = MODE_GC16, 0
    _put(mode, frame[y0:y1], 0, y0)


def show_history(status=None, keep_sel=False, draft=None):
    """The History list, newest first, on the first page (or, coming back
    from a conversation, on the highlighted row). draft = the text in the box
    when History was opened: set aside, and back in the box on the way out."""
    global view
    if not isinstance(view, (HistoryList, HistoryView, InfoView)):
        _hist["back"] = view                     # where /b returns to
        _hist["draft"] = draft or ""
        keep_sel = False
    update_input("", HISTORY_OPENING, cursor=False)
    rows, off = [], HISTORY is None
    if not off:
        try:
            rows = HISTORY.list_recent()
        except Exception as e:
            print("[noah-ui] history list failed: %s" % e, flush=True)
            status = status or HISTORY_ERROR
    if not off and not CONV.saving:
        status = status or HISTORY_PAUSED
    view = HistoryList(rows, CONV.history_id, off=off)
    ids = [r.id for r in rows]
    if keep_sel and rows and (_hist.get("open_id") in ids or _hist.get("sel") is not None):
        view.sel = ids.index(_hist["open_id"]) if _hist.get("open_id") in ids else min(_hist["sel"], len(rows) - 1)
        view.page = view.sel // view.per_page   # (by its id: it may have been found by a search)
    else:
        _hist["sel"] = None
    redraw("", status, deep=False)
    return status


def open_conversation(row):
    """Show a saved conversation to read. Returns an error status, or None."""
    global view
    try:
        info = HISTORY.get(row.id)
    except Exception as e:
        print("[noah-ui] history read failed: %s" % e, flush=True)
        return HISTORY_ERROR
    if info is None:
        return HISTORY_GONE
    update_input("", CONV_OPENING, cursor=False)
    _hist["offer"] = None
    _hist["open_id"] = info.id                   # its row, highlighted on the way back
    view = HistoryView(info)                     # read an exchange at a time, where it was left
    redraw("", None, deep=True)                  # new content: the crisp repaint
    return None


def history_back():
    """Back one step: a conversation -> the list -> the screen before. Returns
    the draft that was in the box when History opened ("" if none)."""
    global view
    _hist["offer"] = None
    if isinstance(view, HistoryView):
        show_history(keep_sel=True)
    elif isinstance(view, HistoryList):
        view, _hist["back"] = _hist["back"], None
        draft, _hist["draft"] = _hist.get("draft", ""), ""
        draft = _join(draft, _settings_underneath())
        redraw(draft, None, len(draft), deep=False)
        return draft
    return ""


def _delete(cid):
    try:
        gone = HISTORY.delete(cid)
    except Exception as e:
        print("[noah-ui] history delete failed: %s" % e, flush=True)
        return HISTORY_ERROR
    if cid == CONV.history_id:                   # the conversation in progress:
        CONV.reset()                             # the next message starts a new one
        _hist["back"] = None                     # and its screen is not returned to
    _forget_library_choices()
    return HISTORY_DELETED if gone else HISTORY_GONE


def _forget_library_choices():
    """Document choices of conversations no longer in History go too."""
    if LIBRARY is None or HISTORY is None:
        return
    try:
        LIBRARY.forget_conversations([c.id for c in HISTORY.list_recent()])
    except Exception as e:
        print("[noah-ui] library choices not tidied: %s" % type(e).__name__, flush=True)


def _delete_all():
    try:
        HISTORY.delete_all()
    except Exception as e:
        print("[noah-ui] history delete all failed: %s" % e, flush=True)
        return HISTORY_ERROR
    CONV.reset()                                 # nothing of the old context stays
    _hist["back"] = None
    _forget_library_choices()
    return HISTORY_ALL_DELETED


def _status_only(status):
    update_input("", status, cursor=True)
    return True, status


def history_enter(q):
    """ENTER with text q. Handles the History commands (and the numbers and
    commands on the History screens). Returns (handled, status); handled
    False means q is a message to send, which in an open conversation first
    brings that conversation back as the context."""
    low = q.lower().strip()
    if _hist["confirm"]:                         # answering "delete it?"
        cid, _hist["confirm"] = _hist["confirm"], None
        if low not in YES:
            return _status_only(HISTORY_KEPT)
        status = _delete_all() if cid is ALL else _delete(cid)
        if status == HISTORY_ERROR:
            return _status_only(status)
        return True, show_history(status)
    if low in HISTORY_CMDS:
        return True, show_history()
    if not isinstance(view, (HistoryList, HistoryView)):
        return False, None
    if HISTORY is None and not low.startswith("/"):
        return _status_only(HISTORY_OFF_ERR)
    if low in BACK_CMDS:
        _hist["give_back"] = history_back()     # the draft, back into the box
        return True, None
    m = re.match(r"^/([rd])(?:\s+(.*))?$", q.strip(), re.IGNORECASE | re.DOTALL)
    if isinstance(view, HistoryList):
        if low.isdigit():
            row = view.number(int(low))
            if row is None:
                return _status_only(HISTORY_NO_NUMBER)
            status = open_conversation(row)
            return _status_only(status) if status else (True, None)
        if m:
            parts = (m.group(2) or "").split(None, 1)
            if m.group(1).lower() == "d" and (m.group(2) or "").strip().lower() in ALL_WORDS                     and view.rows:
                _hist["confirm"] = ALL                # "/d all": everything, after a yes
                return _status_only(CONFIRM_ALL)
            row = view.number(int(parts[0])) if parts and parts[0].isdigit() else None
            if row is None:
                return _status_only(HISTORY_NO_NUMBER)
            if m.group(1).lower() == "d":
                _hist["confirm"] = row.id
                return _status_only(confirm_text(row.title))
            if len(parts) < 2 or not parts[1].strip():
                return _status_only(HISTORY_NEED_TITLE)
            return _rename(row.id, parts[1], view.rows.index(row) % view.per_page
                           if view.rows.index(row) // view.per_page == view.page else None)
        if search_text(q) is not None:           # words: open the highlighted one of
            changed = history_search(q)          # those found (at once, if Enter came
            row = view.selected()                # before the pause)
            if row is None:                      # nothing found: the words stay
                _hist["give_back"] = q
                if changed:
                    _draw_page(q, len(q), say=False)
                return True, None
            status = open_conversation(row)
            return _status_only(status) if status else (True, None)
        return _status_only(HISTORY_LIST_HINT if view.rows else HISTORY_BACK_HINT)
    # an open conversation
    if m and m.group(1).lower() == "d":
        _hist["confirm"] = view.id
        return _status_only(confirm_text(view.info.title))
    if m:
        if not (m.group(2) or "").strip():
            return _status_only(HISTORY_NEED_NAME)
        return _rename(view.id, m.group(2), None)
    undo = (CONV.turns, CONV.history_id, _hist["back"], CONV.docs, CONV.collections)
    if HISTORY is None or not CONV.restore(view.id):
        return _status_only(HISTORY_GONE)
    offer = _hist.get("offer")
    st = _resume_model(view.id, offer if offer and offer.get("cid") == view.id else None)
    if st:                                       # not now: an alternative is offered,
        undo_continue(undo)                      # or loading failed; the text stays
        _hist["give_back"] = q
        update_input(q, st, cur=len(q))
        return True, st
    _hist["undo"] = undo                         # if no reply comes: see undo_continue
    _hist["back"] = None
    return False, None                           # send it, in this conversation


def undo_continue(undo):
    """A message meant to continue a saved conversation got no reply (or was
    rejected): the conversation in progress before it is the context again,
    and its screen is where Back returns. Before this (found 2026-11-02) the
    context had silently switched, so after going back the next message went
    into the conversation that had only been read."""
    if undo is not None:
        CONV.turns, CONV.history_id, _hist["back"], CONV.docs, CONV.collections = undo


def _rename(cid, name, row_on_page):
    """Rename and refresh only what changed: the row in the list, the
    header in an open conversation."""
    global view
    try:
        ok = HISTORY.rename(cid, name)
    except ValueError:
        return _status_only(HISTORY_NEED_NAME)
    except Exception as e:
        print("[noah-ui] history rename failed: %s" % e, flush=True)
        return _status_only(HISTORY_ERROR)
    if not ok:
        return _status_only(HISTORY_GONE)
    if isinstance(view, HistoryList):
        new = HISTORY.get(cid)
        view.all = [new or r if r.id == cid else r for r in view.all]
        view.rows = [new or r if r.id == cid else r for r in view.rows]
        page = view.page
        n = view.per_page
        view.pages = [view.rows[i:i + n] for i in range(0, len(view.rows), n)] or [[]]
        view.page = page
        if row_on_page is not None:
            y = view.top + row_on_page * view.row_h
            redraw_band(y, y + view.row_h)
    else:
        view.info = HISTORY.get(cid) or view.info
        redraw_band(24, 124)
    return _status_only(HISTORY_RENAMED)


# ---- keyboard shortcuts (2026-11-02; the controls box 2026-12-05) -----------
# Every shortcut has a typed equivalent, because the pocket keyboard may have
# no arrows, F-keys or Ctrl. Which key does what on which screen is written
# once, in CONTROLS (next to the key decoding below): F1 shows the part of it
# for the screen in use, and tests/controls_test.py drives every row through
# the real loop, so what is shown is what the keys do.
F2_WHERE = Msg("help.f2_where")
CHOOSE_FIRST = Msg("history.choose_first")
SESSION_RESTORED = Msg("status.session_restored")
_info = {"back": None}             # the screen under a page of facts (InfoView)


def close_info(buf="", cur=None):
    """Esc or /b on a page of facts: the screen under it again."""
    global view
    view, _info["back"] = _info["back"], None
    _settings_reload()
    redraw(buf, None, cur, deep=False)
    return None


def list_move(delta, buf="", cur=None):
    """Up/Down on the History or Models list: move the highlight. On the same
    page only the rows that changed are refreshed; crossing a page redraws
    the page."""
    v = view
    if not v.rows:
        return
    first = v.page * v.per_page
    on_page = len(v.pages[v.page])
    old = v.sel if v.sel is not None and first <= v.sel < first + on_page else None
    can = [i for i, r in enumerate(v.rows) if getattr(r, "act", True)]   # (Settings has rows
    here = [i for i in can if first <= i < first + on_page]              # that only inform)
    if not here:
        return
    if old is None:                             # first press: start on this page
        new = here[0] if delta > 0 else here[-1]
    else:
        new = can[max(0, min(len(can) - 1, can.index(old) + delta))]
        if new == old:
            return
    list_select(new, buf, cur)


def list_select(new, buf="", cur=None):
    """The highlight onto row new (an index into the rows): on the same page
    only the rows that changed are refreshed, on another page that page is
    drawn."""
    v = view
    first = v.page * v.per_page
    on_page = len(v.pages[v.page])
    old = v.sel if v.sel is not None and first <= v.sel < first + on_page else None
    v.sel = new
    if isinstance(v, HistoryList):
        _hist["sel"] = new
    if new // v.per_page != v.page:
        v.page = new // v.per_page
        _draw_page(buf, cur)
        return
    if new == old:
        return
    rows = [i - first for i in (old, new) if i is not None]
    top = getattr(v, "top", LIST_Y)
    redraw_band(top + min(rows) * v.row_h, top + (max(rows) + 1) * v.row_h)


HIST_DIGIT_S = 0.8                 # a number typed on the History list: its row is highlighted
                                   # once typing pauses this long (a second digit may follow)


def search_text(buf):
    """What the History list should be narrowed to for the text in the box: the
    words, "" (every conversation) for an empty box, None to leave it as it is
    (a number or a command, which count the rows shown, or the answer to
    "delete it?")."""
    q = buf.strip()
    if _hist["confirm"] or q.startswith("/") or q.isdigit():
        return None
    return q


def history_search(q):
    """The History list narrowed to the conversations that hold every word of
    q (all of them for ""), from its first page. False when nothing changed."""
    v = view
    q = (q or "").strip()
    if not isinstance(v, HistoryList) or q == v.query:
        return False
    ids = None
    if q and HISTORY is not None:
        try:
            ids = HISTORY.search(q)
        except Exception as e:
            print("[noah-ui] history search failed: %s" % type(e).__name__, flush=True)
            ids = set()
    v.query = q
    v.show([r for r in v.all if ids is None or r.id in ids])
    _fit_pages()
    _hist["sel"] = v.sel
    return True


def history_number_due(buf, idle):
    """A number typed on the History list, ready to highlight its row (2026-12-10):
    the box holds only digits, nothing is being asked, and typing paused for
    HIST_DIGIT_S, or no longer number has a row (3 of 22 conversations: at
    once). Enter before that opens the number typed, as always."""
    return isinstance(view, HistoryList) and buf.isdigit() and not _hist["confirm"] \
        and (idle > HIST_DIGIT_S or int(buf) * 10 > len(view.rows))


def history_jump(k):
    """Row k of the History list highlighted, on its page, for Enter to open.
    Returns a status (no such number) or None."""
    if not 1 <= k <= len(view.rows):
        return HISTORY_NO_NUMBER
    list_select(k - 1)
    return None


def ask_delete_selected():
    """Delete key in History with an empty box: ask about the highlighted (or
    open) conversation. Returns a status, or None when there is nothing."""
    if isinstance(view, HistoryView):
        _hist["confirm"] = view.id
        return confirm_text(view.info.title)
    row = view.selected() if isinstance(view, HistoryList) else None
    if row is None:
        return CHOOSE_FIRST if isinstance(view, HistoryList) and view.rows else None
    _hist["confirm"] = row.id
    return confirm_text(row.title)


def rename_prefill():
    """F2: the rename command with the current name, ready to edit, or a
    status when there is nothing to rename here. Returns (text, status)."""
    if isinstance(view, HistoryView):
        return "/r " + view.info.title, None
    if isinstance(view, HistoryList):
        row = view.selected()
        if row is None:
            return "", CHOOSE_FIRST if view.rows else HISTORY_BACK_HINT
        return "/r %d %s" % (view.sel + 1, row.title), None
    return "", F2_WHERE


# ---- the Models screen (2026-11-03) ---------------------------------------
# Which local model answers (models.py). Keyboard only, like History:
#   /m + ENTER or F3        the Models screen (from any screen)
#   N + ENTER               use model N (Up/Down, then ENTER on an empty box)
#   /b + ENTER or ESC       back; the text that was in the box comes back
# A switch unloads the old model, loads the new one and checks it answers.
# When it does not, the old one is loaded again and stays, and the screen
# says why. A switch starts a new conversation (the old one stays in
# History), so one conversation is never quietly answered by two models;
# continuing a saved one later brings its own model back (workspace.py), or
# offers the closest installed one when it is gone.
# Refreshes: the list is one DU pass like History, a switch ends with the
# deep repaint of the home screen, messages touch only the status strip.
MODEL_CMDS = ("/m", "/model", "/models", "/modelet")
MODEL_ROW_H = 136                  # a model's name, then its details under it
MODEL_ROWS = (SET_RULE - LIST_Y) // MODEL_ROW_H
MODEL_NAME_CHARS = 18              # a name inside a status line
MODEL_REMOVING = Msg("models.removing")
MODELS_OPENING = Msg("models.opening")
MODELS_HINT = Msg("models.hint")
MODELS_NONE = E("models.none")
MODELS_OFFLINE = E("models.offline")
MODEL_NO_NUMBER = E("models.no_number")
_models: dict = {"draft": "", "back": None, "confirm": None}   # confirm: a model to remove


def _short(name, n=MODEL_NAME_CHARS):
    name = name or ""
    return name if len(name) <= n else name[:n - 1] + "…"


def model_status(kind, name="", other=""):
    """The status line for a model event. name is the model it is about
    (at start: the one now in use; other, the saved one, shows on the
    Models screen, two names did not fit the line)."""
    if kind == "offline":
        return MODELS_OFFLINE
    short = kind.startswith(("resume-", "startup-"))   # a longer notice: shorter names
    return Msg("model." + kind, error=kind not in ("loading", "using", "same", "removed"),
               name=_short(name, 14) if short else _short(name), other=_short(other, 14))


RESUME_CANCELLED = Msg("history.resume_cancelled")


def _load_model(name):
    """Load a conversation's model before continuing it (no new conversation:
    that is only for switching on the Models screen). None, or a status."""
    try:
        _run_with_progress(model_status("loading", name),
                           lambda progress: models.activate(name, assistant._estimate))
    except models.ModelError as e:
        print("[noah-ui] resume load failed: %s" % e.reason, flush=True)
        return e.reason
    except Exception as e:
        print("[noah-ui] resume load failed: %r" % e, flush=True)
        return "error"
    print("[noah-ui] resumed with %s" % name, flush=True)
    return None


def _resume_model(cid, accepted=None):
    """Before a saved conversation goes on: its own model. Returns None when
    it can go on now, else a status: an alternative offered (ENTER again
    accepts, ESC cancels), or why not. accepted = an offer just taken."""
    if accepted:
        _hist["offer"] = None
        name = accepted["alt"]
        if models.active() != name:
            err = _load_model(name)
            if err:
                return model_status(err if err in ("memory", "timeout", "offline", "gone") else "error", name)
        return None
    try:
        installed = models.discover()
    except models.ModelError:
        installed = None                         # ollama not answering: nothing to switch
    plan = workspace.resume_plan(HISTORY, cid, installed, models.active())
    if plan.action == "same":
        return None
    if plan.action == "switch":
        if _load_model(plan.wanted) is None:
            return None
        info = HISTORY.get(cid)                  # it did not load: offer another one
        plan.alternative = workspace.compatible_alternative(
            plan.wanted, info.model_family if info else "", info.model_params if info else "",
            [m for m in installed if m.name != plan.wanted], models.active()) or ""
    if not plan.alternative:
        return model_status("resume-none", plan.wanted)
    _hist["offer"] = {"cid": cid, "alt": plan.alternative}
    return model_status("resume-offer-load" if plan.action == "switch" else "resume-offer",
                        plan.wanted, plan.alternative)


def _gb(n):
    if not n:
        return ""
    if n >= 1e8:
        return "%.1f GB" % (n / 1e9)
    return ("%d MB" % round(n / 1e6)) if n >= 1e6 else ("%d KB" % max(1, round(n / 1e3)))


def model_details(m, first=False):
    """The line under a model's name: what ollama says about it (first: only
    the first of two languages side by side)."""
    parts = [x for x in (m.family, m.parameter_size, m.quantization) if x]
    if m.chat is not False:
        parts.append(t("models.tokens", first=first, n=m.num_ctx))
    if m.chat is False:
        parts.append(t("models.search_only" if m.why_not == "embedding" else "models.cant_chat", first=first))
    elif m.extra.get("tight"):
        parts.append(t("models.may_not_fit", first=first))
    if m.loaded:
        parts.append(t("models.loaded", first=first))
    return "  ·  ".join(parts)


class ModelList:
    """The installed models, chat models first, MODEL_ROWS per page and
    numbered across pages (the number is what the user types)."""
    qlines = ()
    row_h, per_page = MODEL_ROW_H, MODEL_ROWS

    def __init__(self, rows, active, offline=False):
        self.rows, self.active, self.offline = list(rows), active, offline
        n = self.per_page
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = 0
        names = [m.name for m in self.rows]      # the one in use, which ENTER leaves as it is
        self.sel = names.index(active) if active in names else 0 if self.rows else None
        self.page = (self.sel or 0) // self.per_page

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None


def models_list_image(buf="", status=None, cur=None):
    v = view
    im, d = _list_frame("models.title", v)
    if v.offline:
        _pair(d, "models.offline", F_SUB, 520, 580)
    elif not v.rows:
        _pair(d, "models.empty", F_SUB, 520, 580)
    else:
        first = v.page * v.per_page
        for i, m in enumerate(v.pages[v.page]):
            _page_row(im, d, v, first + i, ("● " if m.name == v.active else "") + m.name,
                      lambda one, m=m: model_details(m, one), _gb(m.size), bold=m.chat is not False)
    return _list_done(im, buf, status, cur)


def show_models(status=None, draft=None, select=None):
    """The Models list (again after a failed switch). draft = the text that
    was in the box: set aside, and back in the box on the way out. select =
    a model to highlight (just installed: ENTER then uses it)."""
    global view
    if not isinstance(view, (ModelList, ModelUsbList)):
        _models["back"] = view
        _models["draft"] = draft or ""
    _models["confirm"] = None
    update_input("", MODELS_OPENING, cursor=False)
    rows, offline = [], False
    try:
        rows = models.discover()
    except models.ModelError:
        offline = True
        status = status or MODELS_OFFLINE
    for m in rows:
        m.extra["tight"] = models.may_not_fit(m, rows)
    view = ModelList(rows, models.active(), offline)
    names = [m.name for m in rows]
    if select in names:
        view.sel = names.index(select)
        view.page = view.sel // view.per_page
    _models["list"] = view
    redraw("", status, deep=False)
    return status


def leave_models():
    """Close the Models screen without drawing (another screen follows).
    Returns the text set aside when it opened."""
    global view
    if not isinstance(view, (ModelList, ModelUsbList)):
        return ""
    if isinstance(view, ModelUsbList):
        leave_model_usb()
    view, _models["back"] = _models["back"], None
    draft, _models["draft"] = _models["draft"], ""
    _models["confirm"] = None
    return draft


def models_back():
    """ESC or /b: back to where the Models screen was opened, with the text."""
    global view
    view, _models["back"] = _models["back"], None
    draft, _models["draft"] = _models["draft"], ""
    _models["confirm"] = None
    draft = _join(draft, _settings_underneath())
    redraw(draft, None, len(draft), deep=False)
    return draft


def open_models(stash=""):
    """/m or F3, from any screen. History and a page of facts close underneath; a draft
    set aside by History goes along with the Models screen's own."""
    global view
    _hist["confirm"] = None
    if isinstance(view, InfoView):
        view, _info["back"] = _info["back"], None
    if isinstance(view, (HistoryList, HistoryView)):
        stash = " ".join(t for t in (_hist.get("draft") or "", stash) if t)[:MAX_INPUT]
        view, _hist["back"], _hist["draft"] = _hist["back"], None, ""
    if isinstance(view, (LibraryList, ImportList)):
        stash = " ".join(t for t in (leave_library(), stash) if t)[:MAX_INPUT]
    if isinstance(view, ModelUsbList):           # from the USB screen: the list
        leave_model_usb()
        view = _models.get("list") or view
    if isinstance(view, ModelList):              # already open: look again
        return show_models()
    return show_models(draft=stash)


def switch_model(row):
    """Use the model in row. Returns (status, box text). On success the
    home screen comes with a new conversation; on failure the list again,
    with the old model still in use."""
    global view
    if row.chat is False:
        st = model_status("not-chat", row.name)
        update_input("", st)
        return st, ""
    if row.name == models.active():
        st = model_status("same", row.name)
        update_input("", st)
        return st, ""
    loading = model_status("loading", row.name)
    update_input("", loading, cursor=False)
    print("[noah-ui] switching model to %s" % row.name, flush=True)
    t0 = time.time()
    done = threading.Event()

    def ticker():                                # loading a large model takes a while
        while not done.wait(6.0):
            try:
                with EPD.lock:
                    update_input("", "%s  %ds" % (loading, time.time() - t0), cursor=False)
            except Exception:
                return

    def stop_ticker():
        done.set()
        th.join(timeout=25)

    th = threading.Thread(target=ticker, daemon=True)
    th.start()
    assistant.blinking = True                    # the LED shows Noah is busy
    try:
        _run_watching_power(lambda: models.activate(row.name, assistant._estimate),
                            before_off=stop_ticker)
    except models.ModelError as e:
        print("[noah-ui] switch failed: %s" % e, flush=True)
        kind = e.reason if e.reason in ("gone", "not-chat", "memory", "timeout", "offline") else "error"
        return show_models(model_status(kind, row.name)), ""
    except Exception as e:                       # anything unexpected: the old one stays
        print("[noah-ui] switch failed: %r" % e, flush=True)
        return show_models(model_status("error", row.name)), ""
    finally:
        assistant.blinking = False
        stop_ticker()
    print("[noah-ui] now using %s (%.1fs)" % (row.name, time.time() - t0), flush=True)
    CONV.reset()                                 # a new conversation for the new model;
    _hist.update(back=None, confirm=None, sel=None)   # the old one stays in History
    draft = _join(leave_models(), _set["draft"], take_parked())
    _set["draft"] = ""
    view = None
    status = model_status("using", row.name)
    redraw(draft, status, len(draft), deep=True)
    return status, draft


def ask_remove_model(row):
    """Asks first; the model in use and the search model are refused at once."""
    kind = "active" if row.name == models.active() else "needed" if row.chat is False else "remove"
    _models["confirm"] = row.name if kind == "remove" else None
    st = model_status(kind, row.name)
    update_input("", st)
    return st


def _remove_model(yes):
    name, _models["confirm"] = _models["confirm"], None
    if not yes:
        update_input("", LIB_KEPT)
        return LIB_KEPT
    try:
        _run_with_progress(MODEL_REMOVING, lambda progress: models.remove(name))
    except models.ModelError as e:
        print("[noah-ui] model not removed: %s" % e.reason, flush=True)
        return show_models(model_status(e.reason if e.reason in ("active", "needed", "gone", "offline")
                                        else "not-removed", name))
    except Exception as e:
        print("[noah-ui] model not removed: %r" % e, flush=True)
        return show_models(model_status("not-removed", name))
    print("[noah-ui] model removed", flush=True)
    return show_models(model_status("removed", name))


def models_enter(q):
    """ENTER with text q on the Models screen. Returns (status, box text)."""
    low = q.lower().strip()
    if isinstance(view, ModelUsbList):
        return model_usb_enter(q)
    if _models["confirm"]:
        return _remove_model(low in YES), ""
    if low in BACK_CMDS:
        return None, models_back()
    m = re.match(r"^/([di])\s+(\d+)$", low)
    if m:
        row = view.number(int(m.group(2)))
        if row is None:
            update_input("", MODEL_NO_NUMBER)
            return MODEL_NO_NUMBER, ""
        return (ask_remove_model(row) if m.group(1) == "d" else show_model_info(row)), ""
    if low in USB_CMDS:
        return show_model_usb(), ""
    if low.isdigit():
        row = view.number(int(low))
        if row is None:
            update_input("", MODEL_NO_NUMBER)
            return MODEL_NO_NUMBER, ""
        return switch_model(row)
    hint = MODELS_HINT if view.rows else HISTORY_BACK_HINT
    update_input("", hint)
    return hint, ""



# ---- the Library: your PDF documents (2026-11-03) ---------------------------
# library.py keeps the documents; these screens choose which ones answers may
# use. Keyboard only, like History and Models:
#   /l + ENTER or F4        the Library (from any screen)
#   N + ENTER               turn document or collection N on or off for this
#                           conversation (Up/Down, then ENTER, works too)
#   /i + ENTER              Import: the PDFs in the inbox folder and on a USB
#                           stick (mounted read-only); N + ENTER imports N,
#                           /all imports every new one
#   /a N                    N turns on by itself with the active model
#   /c N name               put document N in collection "name" (again: out)
#   /d N (or Delete)        delete document or collection N, after a yes
#   /rebuild                read every PDF again and rebuild the index
#   /b + ENTER or ESC       back; the text in the box comes back
# An answer that used documents ends with their file names and pages.
LIBRARY_CMDS = ("/l", "/lib", "/library", "/biblioteka")
IMPORT_CMDS = ("/i", "/import", "/importo")
ALL_IMPORT = ("/all", "/gjitha", "/te gjitha", "/të gjitha")
REBUILD_CMDS = ("/rebuild", "/rindërto", "/rindeto", "/rindërto indeksin")
LIB_ROW_H = MODEL_ROW_H
LIB_ROWS = (SET_RULE - LIST_Y) // LIB_ROW_H
LIB_OPENING = Msg("lib.opening")
LIB_HINT = Msg("lib.hint")
LIB_EMPTY_HINT = Msg("lib.empty_hint")
LIB_OFF = E("lib.off")
LIB_NO_NUMBER = E("lib.no_number")
LIB_NEED_NAME = E("lib.need_name")
LIB_ONLY_DOCS = E("lib.only_docs")
LIB_KEPT = Msg("common.nothing_changed")
LIB_ERROR = E("lib.error")
LIB_CONFIRM_REBUILD = E("lib.confirm_rebuild")
LIB_REBUILDING = Msg("lib.rebuilding")
LIB_STOP_ASK = Msg("lib.stop_ask")             # importing several files: the first Esc,
LIB_STOPPING = Msg("lib.stopping")             # the second, and any other key
LIB_ESC_STOPS = Msg("lib.esc_stops")
IMPORT_OPENING = Msg("import.opening")
IMPORT_HINT = Msg("import.hint")
IMPORT_NONE = E("import.none")
_lib: dict = {"draft": "", "back": None, "confirm": None, "usb": []}


def lib_status(kind, name="", n=0, m=0):
    """The status line for a library event; name is a file or model name
    (shown as it is)."""
    error = kind in ("damaged", "encrypted", "too-large", "no-text", "duplicate", "timeout", "full",
                     "disk", "missing", "error", "not-pdf") or (kind in ("all", "rebuilt-some") and bool(m))
    key = "lib.status." + kind if i18n.has("lib.status." + kind) else "lib.status.error"
    values = dict(name=_short(name), n=n, m=m)
    if kind == "assigned":
        values["model"] = _short(models.current() or "", 14)
    return Msg(key, error=error, **values)


class LibraryList:
    """Collections first, then documents, numbered across pages; each marked
    on or off for the conversation in progress."""
    qlines = ()
    row_h, per_page = LIB_ROW_H, LIB_ROWS

    def __init__(self, collections, documents, on, off=False, on_collections=None):
        self.rows = [("collection", c) for c in collections] + [("doc", d) for d in documents]
        self.on, self.off = set(on), off
        self.on_collections = None if on_collections is None else set(on_collections)
        n = self.per_page
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = 0
        self.sel = 0 if self.rows else None

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None

    def is_on(self, row):
        kind, item = row
        if kind == "doc":
            return item.id in self.on
        if self.on_collections is not None:      # the conversation's own collections
            return item.id in self.on_collections
        return bool(item.doc_ids) and set(item.doc_ids) <= self.on


class ImportList:
    """PDFs found in the inbox and on USB sticks, numbered across pages."""
    qlines = ()
    row_h, per_page = LIB_ROW_H, LIB_ROWS

    def __init__(self, found, have):
        self.rows, self.have = list(found), have    # have: {(filename, size)} in the library
        n = self.per_page
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = 0
        self.sel = None

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None

    def known(self, f):
        return (os.path.basename(f.path), f.size) in self.have


def _doc_details(d, first=False):
    """The line under a document: its size and state, then its collections
    and models (names last: when the line is too long, they are what is cut)."""
    parts = [t("lib.pages", first=first, n=d.pages), t("lib.parts", first=first, n=d.chunks)]
    if d.partial:
        parts.append(t("lib.partly", first=first, n=d.indexed_pages, total=d.pages))
    if not d.embed_model:
        parts.append(t("lib.word_search", first=first))
    parts += ["▣ " + c for c in d.collections]
    parts += ["✓ " + m for m in d.models]
    return "  ·  ".join(parts)


def library_list_image(buf="", status=None, cur=None):
    v = view
    im, d = _list_frame("lib.title", v)
    if v.off:
        _pair(d, "lib.off", F_SUB, 520, 580)
    elif not v.rows:
        _pair(d, "lib.empty", F_SUB, 480, 540)
        _center(d, _fits(d, "lib.import_hint", W - 2 * M), F_HINT, 640)
    else:
        first = v.page * v.per_page
        for i, r in enumerate(v.pages[v.page]):
            kind, item = r
            if kind == "collection":
                info = (lambda one, item=item: t("lib.documents", first=one, n=len(item.doc_ids))
                        + "".join("  ·  ✓ " + m for m in item.models))
                title, size = "▣ " + item.name, ""
            else:
                title, info, size = item.filename, (lambda one, item=item: _doc_details(item, one)), _gb(item.size)
            _page_row(im, d, v, first + i, title, info, size, box=v.is_on(r))
    return _list_done(im, buf, status, cur)


def import_list_image(buf="", status=None, cur=None):
    v = view
    im, d = _list_frame("import.title", v)
    if not v.rows:
        _pair(d, "import.empty", F_SUB, 480, 540)
        _center(d, _fits(d, "import.where", W - 2 * M), F_HINT, 640)
    else:
        first = v.page * v.per_page
        for i, f in enumerate(v.pages[v.page]):
            known = v.known(f)
            info = (lambda one, f=f, known=known: f.where + ("  ·  " + t("import.known", first=one) if known else ""))
            _page_row(im, d, v, first + i, os.path.basename(f.path), info, _gb(f.size), bold=not known)
    return _list_done(im, buf, status, cur)


def show_library(status=None, draft=None, keep_page=False):
    """The Library list (again after a change, on the same page)."""
    global view
    if not isinstance(view, (LibraryList, ImportList)):
        _lib["back"] = view
        _lib["draft"] = draft or ""
    if isinstance(view, ImportList):                 # leaving Import: the stick goes
        library.unmount_usb(_lib["usb"])
        _lib["usb"] = []
    page, sel = (view.page, view.sel) if keep_page and isinstance(view, LibraryList) else (0, None)
    if not keep_page:
        update_input("", LIB_OPENING, cursor=False)
    if LIBRARY is None:
        view = LibraryList([], [], set(), off=True)
        status = status or LIB_OFF
    else:
        try:
            view = LibraryList(LIBRARY.collections(), LIBRARY.documents(), CONV.active_docs(),
                               on_collections=CONV.own_collections())
        except Exception as e:
            print("[noah-ui] library read failed: %s" % e, flush=True)
            view = LibraryList([], [], set())
            status = status or LIB_ERROR
        view.page = min(page, len(view.pages) - 1)
        if view.rows:
            view.sel = min(sel if sel is not None else view.page * view.per_page, len(view.rows) - 1)
            view.page = view.sel // view.per_page
    redraw("", status, deep=False)
    return status


def show_import(status=None):
    """Import: mount any USB stick read-only, then list the PDFs found."""
    global view
    update_input("", IMPORT_OPENING, cursor=False)
    if not isinstance(view, ImportList):
        _lib["usb"] = library.mount_usb()
    folders = [(LIBRARY.inbox, "Inbox")] + [(pt, "USB " + label) for pt, label, _ in _lib["usb"]]
    folders += [(p, "Media") for p in ("/media",) if os.path.isdir(p)]
    found = library.scan_sources(folders)
    try:
        have = {(d.filename, d.size) for d in LIBRARY.documents()}
    except Exception:
        have = set()
    view = ImportList(found, have)
    redraw("", status or (None if found else IMPORT_NONE), deep=False)
    return status or (None if found else IMPORT_NONE)


def leave_library():
    """Close the Library screens without drawing (another screen follows).
    Returns the text set aside when they opened."""
    global view
    if not isinstance(view, (LibraryList, ImportList)):
        return ""
    if _lib["usb"]:
        library.unmount_usb(_lib["usb"])
        _lib["usb"] = []
    view, _lib["back"] = _lib["back"], None
    draft, _lib["draft"] = _lib["draft"], ""
    _lib["confirm"] = None
    return draft


def library_back():
    """ESC or /b: Import -> the Library -> where it was opened, with the text."""
    global view
    _lib["confirm"] = None
    if isinstance(view, ImportList):
        show_library()
        return ""
    draft = leave_library()
    draft = _join(draft, _settings_underneath())
    redraw(draft, None, len(draft), deep=False)
    return draft


def open_library(stash=""):
    """/l or F4, from any screen: History, Models and a page of facts close underneath;
    the text they set aside goes along."""
    global view
    _hist["confirm"] = None
    if isinstance(view, InfoView):
        view, _info["back"] = _info["back"], None
    if isinstance(view, (HistoryList, HistoryView)):
        stash = " ".join(t for t in (_hist.get("draft") or "", stash) if t)[:MAX_INPUT]
        view, _hist["back"], _hist["draft"] = _hist["back"], None, ""
    if isinstance(view, (ModelList, ModelUsbList)):
        stash = " ".join(t for t in (leave_models(), stash) if t)[:MAX_INPUT]
    if isinstance(view, ImportList):
        return show_library()
    if isinstance(view, LibraryList):
        return show_library(keep_page=True)
    return show_library(draft=stash)


def _toggle(row):
    """A collection turns on or off as a whole (a document added to it later
    comes with it); a document on its own. A document that is on only
    through a collection says so, instead of seeming to do nothing."""
    kind, item = row
    if kind == "collection":
        return lib_status("on" if CONV.toggle_collection(item.id) else "off", item.name)
    if item.id not in CONV.own_docs() and item.id in CONV.active_docs():
        return lib_status("via", item.filename)
    return lib_status("on" if CONV.toggle_doc(item.id) else "off", item.filename)


STOP_ASK_S = 10.0                  # Esc again within this, during work that can stop: it stops
BUSY_NOTE_S = 4.0                  # a key pressed while Noah works: why nothing happens, this long
BUSY_KEYS = Msg("busy.keys")


class Stop(threading.Event):
    """Work Esc can stop (2026-12-07): set, the work stops where it safely
    can (an install leaves nothing behind, an import of several files stops
    after the file in progress). The first Esc asks (ask), a second within
    STOP_ASK_S stops it (stopping), any other key says how (hint). One Stop
    can span several runs of _run_with_progress (the files of one import):
    the question asked stays asked from one to the next."""

    def __init__(self, ask, stopping, hint):
        super().__init__()
        self.ask, self.stopping, self.hint = ask, stopping, hint
        self.asked = self.esc = 0.0


def _busy_keys():
    """The keys pressed while Noah is busy, read and dropped with their notes
    (Esc or the menu must not act later, on whatever screen the work leaves).
    F1, the arrows and Delete begin with ESC too: only the Esc key itself is
    ESC, and not ⊞ or Alt with a letter (ESC first, see CtrlWatch)."""
    try:
        data = _whole_keys(read_bytes(0))
    except KeyboardGone:                         # (the main loop meets it again, after the work)
        return []
    if not data:
        return []
    got = [k for k in keys(data.decode("utf-8", "ignore")) if k != "ESC" or not CTRL.esc_prefix()]
    CTRL.clear()
    return got


def _run_with_progress(label, work, stages=None, cancel=None):
    """Run work(progress) in a worker, the power button still working, with
    the status line counting pages and parts (or, with stages, whatever each
    stage says). Keys pressed meanwhile are dropped (_busy_keys), as while
    Noah answers, and the status line says so for BUSY_NOTE_S: work that
    cannot stop (a PDF, a model loading) just goes on. With cancel (a Stop:
    the USB install, an import of several files) Esc asks first and a second
    Esc within STOP_ASK_S sets it (2026-12-07). Returns work's result."""
    state = {"progress": label, "note": None, "until": 0.0, "now": False}
    done = threading.Event()

    def progress(stage, n, total):
        if stages and stage in stages:
            state["progress"] = stages[stage](n, total)
            return
        word = t("progress." + {"read": "page", "index": "part", "rebuild": "document"}[stage])
        state["progress"] = "%s  %s %d/%d" % (label, word, n, total)

    def say(note, until):                        # a note over the progress, drawn at once
        state.update(note=note, until=until, now=True)

    def line():                                  # the note while it lasts, else the progress
        return state["note"] if time.monotonic() < state["until"] else state["progress"]

    def watch_keys():                            # every 0.2 s
        pressed = _busy_keys()
        if not pressed:
            return
        now = time.monotonic()
        if cancel is not None and "ESC" in pressed:
            if cancel.is_set():                  # (stopping already)
                return
            held, cancel.esc = now - cancel.esc < HELD_S, now    # its repeats: the same press
            if held:
                return
            if now - cancel.asked < STOP_ASK_S:  # asked, and Esc again: it stops
                cancel.set()
                say(cancel.stopping, float("inf"))
            else:                                # the first Esc asks; the work goes on
                cancel.asked = now
                say(cancel.ask, now + STOP_ASK_S)
        elif now >= state["until"]:              # any other key: why it does nothing (or how
            say(cancel.hint if cancel is not None else BUSY_KEYS, now + BUSY_NOTE_S)   # to stop)

    if cancel is not None and cancel.is_set():   # (a Stop from the run before: still so)
        say(cancel.stopping, float("inf"))
    elif cancel is not None and time.monotonic() - cancel.asked < STOP_ASK_S:
        say(cancel.ask, cancel.asked + STOP_ASK_S)
    first = line()

    def ticker():                                # the status line: the progress at most every
        shown, drawn = first, time.monotonic()   # 3 s, a note at once, the progress again
        while not done.wait(0.2):                # when it ends
            text = line()
            if text != shown and (state["now"] or time.monotonic() - drawn >= 3.0):
                shown, state["now"], drawn = text, False, time.monotonic()
                try:
                    with EPD.lock:
                        update_input("", shown, cursor=False)
                except Exception:
                    return

    def stop_ticker():
        done.set()
        th.join(timeout=25)

    update_input("", first, cursor=False)
    th = threading.Thread(target=ticker, daemon=True)
    th.start()
    assistant.blinking = True
    try:
        return _run_watching_power(lambda: work(progress), before_off=stop_ticker, on_tick=watch_keys)
    finally:
        assistant.blinking = False
        stop_ticker()


def import_files(files):
    """Import the files (Found), one after another. Returns the status. Of
    several, Esc twice stops after the file in progress (2026-12-07): that
    one is finished, never left half in the library, and the rest wait."""
    ok, failed, status = 0, 0, None
    stop = Stop(LIB_STOP_ASK, LIB_STOPPING, LIB_ESC_STOPS) if len(files) > 1 else None
    for i, f in enumerate(files):
        if stop is not None and stop.is_set():
            print("[noah-ui] import stopped, %d of %d files not imported" % (len(files) - i, len(files)), flush=True)
            return lib_status("stopped", n=ok, m=len(files) - ok)
        name = os.path.basename(f.path)
        print("[noah-ui] importing a PDF (%d bytes)" % f.size, flush=True)
        try:
            doc = _run_with_progress(lib_status("importing", name),
                                     lambda progress: LIBRARY.import_pdf(f.path, progress), cancel=stop)
        except library.LibraryError as e:
            print("[noah-ui] import failed: %s" % e.reason, flush=True)
            failed += 1
            status = lib_status(e.reason, name)
            continue
        except Exception as e:
            print("[noah-ui] import failed: %r" % e, flush=True)
            failed += 1
            status = lib_status("error", name)
            continue
        ok += 1
        if doc.id not in CONV.own_docs():            # on for the conversation in progress
            CONV.toggle_doc(doc.id)
        status = lib_status("partial" if doc.partial else "imported" if doc.embed_model
                            else "words", name)
    if len(files) > 1:
        status = lib_status("all", n=ok, m=failed)
    return status


def _confirm_yes(q):
    kind, target = _lib["confirm"]
    _lib["confirm"] = None
    if q.lower().strip() not in YES:
        update_input("", LIB_KEPT)
        return LIB_KEPT
    if kind == "rebuild":
        try:
            done, failed = _run_with_progress(LIB_REBUILDING, lambda progress: LIBRARY.rebuild(progress))
        except Exception as e:
            print("[noah-ui] rebuild failed: %r" % e, flush=True)
            return show_library(LIB_ERROR, keep_page=True)
        return show_library(lib_status("rebuilt-some" if failed else "rebuilt", n=done, m=len(failed)),
                            keep_page=True)
    try:
        if kind == "doc":
            LIBRARY.delete_document(target)
            if CONV.docs is not None and target in CONV.docs:
                CONV.set_choice(CONV.docs - {target}, CONV.own_collections())
        else:
            LIBRARY.delete_collection(target)
            if CONV.collections is not None and target in CONV.collections:
                CONV.set_choice(CONV.own_docs(), CONV.collections - {target})
    except Exception as e:
        print("[noah-ui] library delete failed: %r" % e, flush=True)
        return show_library(LIB_ERROR, keep_page=True)
    return show_library(HISTORY_DELETED, keep_page=True)


def ask_delete_library_row(row):
    kind, item = row
    _lib["confirm"] = (kind, item.id)
    st = confirm_text(item.filename if kind == "doc" else item.name)
    update_input("", st)
    return st


def library_enter(q):
    """ENTER with text q on a Library screen. Returns (status, box text)."""
    low = q.lower().strip()
    if _lib["confirm"]:
        return _confirm_yes(q), ""
    if low in BACK_CMDS:
        return None, library_back()
    if LIBRARY is None:
        update_input("", LIB_OFF)
        return LIB_OFF, ""
    if isinstance(view, ImportList):
        if low in ALL_IMPORT:
            todo = [f for f in view.rows if not view.known(f)]
            st = import_files(todo) if todo else lib_status("duplicate", "PDF")
            return show_import(st), ""
        if low.isdigit():
            f = view.number(int(low))
            if f is None:
                update_input("", LIB_NO_NUMBER)
                return LIB_NO_NUMBER, ""
            return show_import(import_files([f])), ""
        hint = IMPORT_HINT if view.rows else HISTORY_BACK_HINT
        update_input("", hint)
        return hint, ""
    if low in IMPORT_CMDS:
        return show_import(), ""
    if low in REBUILD_CMDS:
        _lib["confirm"] = ("rebuild", None)
        update_input("", LIB_CONFIRM_REBUILD)
        return LIB_CONFIRM_REBUILD, ""
    if low.isdigit():
        row = view.number(int(low))
        if row is None:
            update_input("", LIB_NO_NUMBER)
            return LIB_NO_NUMBER, ""
        st = _toggle(row)
        return show_library(st, keep_page=True), ""
    m = re.match(r"^/([acd])\s+(\d+)(?:\s+(.*))?$", q.strip(), re.IGNORECASE | re.DOTALL)
    if m:
        row = view.number(int(m.group(2)))
        if row is None:
            update_input("", LIB_NO_NUMBER)
            return LIB_NO_NUMBER, ""
        kind, item = row
        name = item.filename if kind == "doc" else item.name
        cmd = m.group(1).lower()
        try:
            if cmd == "d":
                return ask_delete_library_row(row), ""
            if cmd == "a":
                model = models.active()
                on = model not in item.models
                LIBRARY.set_assigned(kind, item.id, model, on)
                return show_library(lib_status("assigned" if on else "unassigned", name), keep_page=True), ""
            if kind != "doc":
                update_input("", LIB_ONLY_DOCS)
                return LIB_ONLY_DOCS, ""
            if not (m.group(3) or "").strip():
                update_input("", LIB_NEED_NAME)
                return LIB_NEED_NAME, ""
            inside = LIBRARY.toggle_collection_member(item.id, m.group(3))
            return show_library(lib_status("in" if inside else "out", name), keep_page=True), ""
        except Exception as e:
            print("[noah-ui] library change failed: %r" % e, flush=True)
            return show_library(LIB_ERROR, keep_page=True), ""
    hint = LIB_HINT if view.rows else LIB_EMPTY_HINT
    update_input("", hint)
    return hint, ""



# ---- installing a model from a USB stick (2026-11-03) ------------------------
# From the Models screen: /u + ENTER. The stick is mounted read-only with
# nothing allowed to run (library.mount_usb), modelimport.py lists the GGUF
# files and copied ollama folders on it with what their headers say, and
# installs one through ollama's own API, never running anything from the stick.
#   N + ENTER            install N under its suggested name (Up/Down + ENTER too)
#   /n N name + ENTER    install N as "name"
#   ESC (or /b)          back to Models; during an install: stop it
# Replacing an installed model, or installing one that came without a
# checksum, asks for a "po / yes" first. Afterwards the Models list opens on
# the new model, so ENTER uses it.
USB_CMDS = ("/u", "/usb")
USB_OPENING = Msg("usb.opening")
USB_NONE = E("usb.none")
USB_HINT = Msg("usb.hint")
USB_NOT_THIS = E("usb.not_this")
USB_STOPPING = Msg("usb.stopping")
USB_STOP_ASK = Msg("usb.stop_ask")             # the first Esc during an install
USB_ESC_STOPS = Msg("usb.esc_stops")           # another key during an install
MODEL_INBOX = os.path.join(os.path.dirname(modelimport.STAGING_DIR), "noah-models-inbox")
_mimp: dict = {"confirm": None, "usb": []}


def mi_status(kind, name="", pct=None):
    """The status line for a model install; name is shown as it is."""
    if kind == "offline":
        return MODELS_OFFLINE
    key = "mi." + kind if i18n.has("mi." + kind) else "mi.error"
    return Msg(key, error=kind not in ("copy", "verify", "upload", "create", "installed"),
               name=_short(name), pct="" if pct is None else " %d%%" % pct)


class ModelUsbList:
    """The model packages found on USB sticks and in the models inbox."""
    qlines = ()
    row_h, per_page = MODEL_ROW_H, MODEL_ROWS

    def __init__(self, packages, installed):
        self.rows, self.installed = list(packages), set(installed)
        n = self.per_page
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = 0
        self.sel = None

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None


def _problem(pb, first=False):
    """What is wrong with a package, in words (an unknown reason as it is)."""
    return t("usb.problem." + pb, first=first) if i18n.has("usb.problem." + pb) else pb


def package_details(pkg, installed=(), first=False):
    info = pkg.info or {}
    parts = [pkg.where]
    parts += [x for x in (info.get("architecture"), modelimport.params_label(info),
                          info.get("quantization")) if x]
    if info.get("context_length"):
        parts.append(t("models.tokens", first=first, n=info["context_length"]))
    if pkg.problems:
        parts += [_problem(pb, first) for pb in dict.fromkeys(pkg.problems)]
        return "  ·  ".join(parts)
    parts.append(t("usb.checksum" if pkg.sha256 else "usb.no_checksum", first=first))
    if "embedding" in pkg.notes:
        parts.append(t("models.search_only", first=first))
    if "no-template" in pkg.notes:
        parts.append(t("usb.no_template", first=first))
    if models.may_not_fit(models.ModelInfo(pkg.name, size=pkg.size)):
        parts.append(t("models.may_not_fit", first=first))
    if pkg.name in installed:
        parts.append(t("usb.installed", first=first))
    return "  ·  ".join(parts)


def model_usb_image(buf="", status=None, cur=None):
    v = view
    im, d = _list_frame("usb.title", v)
    if not v.rows:
        _pair(d, "usb.empty", F_SUB, 480, 540)
        _center(d, t("usb.what"), F_HINT, 640)
    else:
        first = v.page * v.per_page
        for i, pkg in enumerate(v.pages[v.page]):
            _page_row(im, d, v, first + i, pkg.name or os.path.basename(pkg.path),
                      lambda one, pkg=pkg: package_details(pkg, v.installed, one), _gb(pkg.size),
                      bold=pkg.installable)
    return _list_done(im, buf, status, cur)


def show_model_usb(status=None):
    """Mount any stick read-only and list the model packages on it (and in
    the models inbox folder)."""
    global view
    update_input("", USB_OPENING, cursor=False)
    if not isinstance(view, ModelUsbList):
        _mimp["usb"] = library.mount_usb()
    folders = [(MODEL_INBOX, "Inbox")] + [(pt, "USB " + label) for pt, label, _ in _mimp["usb"]]
    folders += [(p_, "Media") for p_ in ("/media",) if os.path.isdir(p_)]
    try:
        packages = modelimport.scan(folders)
    except Exception as e:
        print("[noah-ui] model scan failed: %r" % e, flush=True)
        packages = []
    try:
        installed = modelimport.installed_names()
    except modelimport.ImportError_:
        installed = set()
    view = ModelUsbList(packages, installed)
    _mimp["confirm"] = None
    st = status or (None if packages else USB_NONE)
    redraw("", st, deep=False)
    return st


def leave_model_usb():
    """Unmount what the USB screen mounted (any way it is left)."""
    _mimp["confirm"] = None
    if _mimp["usb"]:
        library.unmount_usb(_mimp["usb"])
        _mimp["usb"] = []


def _install(pkg, name, overwrite):
    """Install with progress, Esc twice stopping it. Returns (status, box text)."""
    global view
    cancel = Stop(USB_STOP_ASK, USB_STOPPING, USB_ESC_STOPS)
    label = mi_status("copy", name, 0)
    stages = {"copy": lambda n, total: mi_status("copy", name, 100 * n // max(total, 1)),
              "verify": lambda n, total: mi_status("verify", name),
              "upload": lambda n, total: mi_status("upload", name, 100 * n // max(total, 1)),
              "create": lambda n, total: mi_status("create", name)}
    print("[noah-ui] installing a model from USB (%d bytes)" % pkg.size, flush=True)
    try:
        _run_with_progress(label, lambda progress: modelimport.install(
            pkg, name, progress, cancel, overwrite), stages=stages, cancel=cancel)
    except modelimport.ImportError_ as e:
        print("[noah-ui] model install failed: %s" % e.reason, flush=True)
        kind = "verify-failed" if e.reason == "verify" else e.reason   # (not the progress step)
        return show_model_usb(mi_status(kind, name)), ""
    except Exception as e:
        print("[noah-ui] model install failed: %r" % e, flush=True)
        return show_model_usb(mi_status("error", name)), ""
    print("[noah-ui] model installed", flush=True)
    leave_model_usb()
    view = _models.get("list") or view               # back to the Models list,
    return show_models(mi_status("installed", name), select=name), ""   # on the new model


def _start_install(pkg, name=None, overwrite=False, unchecked=False):
    """Ask what must be asked (replace, no checksum), then install."""
    name = (name or pkg.name).strip().lower()
    if not pkg.installable:
        st = mi_status(pkg.problems[0] if pkg.problems else "unsupported", pkg.name or pkg.path)
        update_input("", st)
        return st, ""
    if not modelimport.valid_name(name):
        st = mi_status("name")
        update_input("", st)
        return st, ""
    if not overwrite and (name in view.installed or name + ":latest" in view.installed):
        _mimp["confirm"] = (pkg, name, True, unchecked)
        st = mi_status("replace", name)
        update_input("", st)
        return st, ""
    if not pkg.sha256 and not unchecked:
        _mimp["confirm"] = (pkg, name, overwrite, True)
        st = mi_status("unchecked", name)
        update_input("", st)
        return st, ""
    return _install(pkg, name, overwrite)


def model_usb_enter(q):
    """ENTER with text q on the USB screen. Returns (status, box text)."""
    low = q.lower().strip()
    if _mimp["confirm"]:
        pkg, name, overwrite, unchecked = _mimp["confirm"]
        _mimp["confirm"] = None
        if low not in YES:
            update_input("", LIB_KEPT)
            return LIB_KEPT, ""
        return _start_install(pkg, name, overwrite, unchecked)
    if low in BACK_CMDS:
        return model_usb_back(), ""
    if low.isdigit():
        pkg = view.number(int(low))
        if pkg is None:
            update_input("", MODEL_NO_NUMBER)
            return MODEL_NO_NUMBER, ""
        return _start_install(pkg)
    m = re.match(r"^/n\s+(\d+)\s+(\S+)\s*$", q.strip(), re.IGNORECASE)
    if m:
        pkg = view.number(int(m.group(1)))
        if pkg is None:
            update_input("", MODEL_NO_NUMBER)
            return MODEL_NO_NUMBER, ""
        return _start_install(pkg, m.group(2))
    hint = USB_HINT if view.rows else HISTORY_BACK_HINT
    update_input("", hint)
    return hint, ""


def model_usb_back():
    """Back to the Models list; the stick is unmounted."""
    global view
    leave_model_usb()
    view = _models.get("list") or view
    return show_models()



# ---- Settings (2026-12-01) ---------------------------------------------------
# One place for everything that can be chosen. Keyboard only, like the rest:
#   /s + ENTER or F5        Settings (from any screen)
#   N + ENTER               row N: open it, or change it to its next value
#   ↑ ↓, then ENTER         the same; ← → change a value both ways
#   /b + ENTER or ESC       back: a category -> the list -> where you were
# The Models and Library screens are the ones they always were, opened from
# here too. A row is there only when it does something on this device; a line
# that only informs is never selected. A changed value repaints its own row and
# the footer; a new language repaints the rows whose words changed, in one DU
# pass, with no restart (2026-12-05).
# The look (2026-12-02) is the user's own drawing: the whole page, icons, a title
# and a line under it, the selected row in black, and no text box: what is typed
# (a number, /b) shows in the footer.
SETTINGS_CMDS = ("/s", "/settings", "/cilesimet", "/cilësimet")
SETTINGS_OPENING = Msg("settings.opening")
SETTINGS_HINT = Msg("settings.hint")
SETTINGS_NO_NUMBER = E("settings.no_number")
SETTINGS_SAVED = Msg("settings.saved")
SETTINGS_UNSAVED = E("settings.unsaved")
SCREEN_CLEANING = Msg("display.cleaning")
SCREEN_CLEANED = Msg("display.cleaned")
NOTHING_TO_CLEAR = Msg("history.nothing_to_clear")
DIAG_RUNNING = Msg("diag.running")
SLEEP_FAILED = E("power.sleep_failed")
RESUMED = Msg("status.resumed")
RESUME_NO_MODEL = E("status.resume_no_model")
SET_ROW, SET_ROW_MAIN = 136, 158   # 8 rows on a page, 7 categories on the first one
_set: dict = {"draft": "",         # the box's text when Settings was opened
              "back": None,        # the screen under Settings
              "confirm": None}     # "clear": clearing the history waits for a yes

# the categories, in order (their words: settings.cat.<name>, and the line
# under each: settings.cat_under.<name>; their icons: icons.py)
CATEGORIES = ("general", "models", "library", "display", "power", "privacy", "about")


def _value(key, first=False):
    """What a setting's value is called (first: side by side, only in the
    first language). A language by its own name, always."""
    v = settings.get(key)
    if key == "language":
        return i18n.name(v)
    if isinstance(v, bool):
        return t("settings.value.yes" if v else "settings.value.no", first=first)
    if key == "sleep_after":
        return t("settings.value.sleep_after", first=first, n=v) if v else t("settings.value.sleep_never", first=first)
    return t("settings.value.%s.%s" % (key, v), first=first)


class Row:
    """One line of Settings. label = its text key (settings.row.<id>, or
    settings.cat.<name>); key = a value that ENTER and ← → change; act = what
    ENTER does; neither = it only informs (and has no number). plain = no
    line under it (the General page)."""

    def __init__(self, label, value="", act=None, key=None, plain=False):
        self.label, self.key, self.act = label, key, act or key
        self.value, self.plain = value, plain

    def text(self, first=False):
        return t(self.label, first=first)

    def under(self, first=False):
        """The line under a row that does something (settings.under.<id>)."""
        for a, b in ((".row.", ".under."), (".cat.", ".cat_under.")):
            if a in self.label and not self.plain:
                k = self.label.replace(a, b)
                return t(k, first=first) if self.act and i18n.has(k) else None
        return None


class SettingsList:
    """One page of Settings: the categories ("main") or the rows of one. A row
    that does something is always selected, as in the drawing."""
    qlines = ()
    def __init__(self, name, sel=None):
        self.name, self.page, self.sel = name, 0, sel
        self.row_h = SET_ROW_MAIN if name == "main" else SET_ROW
        self.per_page = (SET_RULE - SET_Y) // self.row_h
        self.reload()

    def reload(self):
        self.rows = SETTINGS_PAGES[self.name]()
        n = self.per_page
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = min(self.page, len(self.pages) - 1)
        if self.sel is None or self.sel >= len(self.rows) or not self.rows[self.sel].act:
            self.sel = next((i for i, r in enumerate(self.rows) if r.act), None)

    def number(self, k):
        can = [r for r in self.rows if r.act]
        return can[k - 1] if 1 <= k <= len(can) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None else None


INFO_ROW_H = 92
INFO_ROWS = (SET_RULE - SET_Y) // INFO_ROW_H


class InfoView:
    """A page of facts (a model's details, the diagnostics) over the screen
    it was opened from; Esc or /b closes it."""
    qlines = ()

    def __init__(self, title, rows):
        self.title, self.rows = title, rows
        n = self.per_page = INFO_ROWS
        self.pages = [rows[i:i + n] for i in range(0, len(rows), n)] or [[]]
        self.page = 0


# ---- what the pages hold ---------------------------------------------------------
def _page_main():
    return [Row("settings.cat." + n, act=lambda n=n: show_settings(n)) for n in CATEGORIES]


def _choice(key, plain=False):
    return Row("settings.row." + key, key=key, plain=plain)


def _page_general():
    return [_choice(key, plain=True) for key in ("language", "text_size", "startup")]


def _installed():
    try:
        return models.discover()
    except models.ModelError:
        return None


def _page_models():
    rows, act = _installed(), models.active()
    n = ("%d,  %s" % (len(rows), sysinfo.size(sum(m.size for m in rows)))) if rows is not None \
        else t("models.offline")
    out = [Row("settings.row.active_model", _short(act or t("common.none"), 34), lambda: show_models()),
           Row("settings.row.installed_models", n, lambda: show_models())]
    mine = next((m for m in rows or [] if m.name == act), None)
    if mine is not None:
        out.append(Row("settings.row.model_details", act=lambda: show_model_info(mine)))
    out.append(Row("settings.row.import_usb", act=_open_usb))
    if rows:
        out.append(Row("settings.row.remove_model", act=lambda: show_models(MODELS_REMOVE_HINT)))
    disk = sysinfo.storage(modelimport.ollama_models_dir() or None)
    if disk:
        out.append(Row("settings.row.free_models", sysinfo.size(disk[0])))
    return out


MODELS_REMOVE_HINT = Msg("models.remove_hint")
LIB_ASSIGN_HINT = Msg("lib.assign_hint")
LIB_REMOVE_HINT = Msg("lib.remove_hint")


def _open_usb():
    _models.update(back=view, draft="", list=None)   # Back goes through Models to here
    return show_model_usb()


def _open_import():
    _lib.update(back=view, draft="")
    return show_import()


def _ask_rebuild():
    st = show_library()
    if LIBRARY is None:
        return st
    _lib["confirm"] = ("rebuild", None)
    update_input("", LIB_CONFIRM_REBUILD)
    return LIB_CONFIRM_REBUILD


def _page_library():
    if LIBRARY is None:
        return [Row("lib.off")]
    try:
        docs, colls = LIBRARY.documents(), LIBRARY.collections()
    except Exception as e:
        print("[noah-ui] library read failed: %s" % type(e).__name__, flush=True)
        return [Row("lib.error")]
    out = [Row("settings.row.pdf_documents", "%d,  %s" % (len(docs), sysinfo.size(sum(d.size for d in docs))),
               lambda: show_library()),
           Row("settings.row.import_pdfs", act=_open_import)]
    if docs or colls:
        out += [Row("settings.row.collections", "%d" % len(colls), lambda: show_library(LIB_HINT)),
                Row("settings.row.assign", _short(models.current() or "", 30),
                    lambda: show_library(LIB_ASSIGN_HINT)),
                Row("settings.row.remove_doc", act=lambda: show_library(LIB_REMOVE_HINT)),
                Row("settings.row.rebuild", act=_ask_rebuild)]
    return out


def _page_display():
    return [_choice("text_size"), _choice("line_spacing"), _choice("bold_text"), _choice("refresh"),
            Row("settings.row.clean_now", act=_clean_screen)]


def _of(pair):
    return "%s / %s" % (sysinfo.size(pair[0]), sysinfo.size(pair[1]))


# what the battery says it is doing -> its words (power.battery.<word>)
BATTERY = {"Charging": "charging", "Discharging": "discharging", "Full": "full", "Not charging": "not_charging"}


def _duration(seconds):
    """2 d 3 h, 4 h 5 min, 6 min, in the words of the screens."""
    m = int(seconds // 60)
    d, h, m = m // 1440, m // 60 % 24, m % 60
    return (t("units.duration_d", d=d, h=h) if d else t("units.duration_h", h=h, m=m) if h
            else t("units.duration_m", m=m))


def _page_power():
    out = []
    if sysinfo.can_suspend():
        out.append(_choice("sleep_after"))
    bat = sysinfo.battery()
    word = BATTERY.get(bat["status"]) if bat else None
    out.append(Row("settings.row.battery", "%d%%  %s" % (bat["percent"], t("power.battery." + word) if word else "")
                   if bat else t("power.no_gauge")))
    for label, val, fmt in (("power_draw", sysinfo.power_draw(), "%.1f W"),
                            ("temperature", sysinfo.temperature(), "%.0f °C")):
        if val is not None:
            out.append(Row("settings.row." + label, fmt % val))
    up = sysinfo.uptime()
    if up is not None:
        out.append(Row("settings.row.uptime", _duration(up)))
    return out


def _page_privacy():
    out = []
    disk = sysinfo.storage()
    if disk:
        out.append(Row("settings.row.free_storage", _of(disk)))
    rows = _installed()
    if rows is not None:
        out.append(Row("settings.row.models_size", sysinfo.size(sum(m.size for m in rows))))
    if LIBRARY is not None:
        out.append(Row("settings.row.library_size", sysinfo.size(sysinfo.folder_size(LIBRARY.folder))))
    if HISTORY is not None:
        try:
            n = len(HISTORY.list_recent())
        except Exception:
            n = None
        used = sum(sysinfo.folder_size(HISTORY.path + x) for x in ("", "-wal") if os.path.exists(HISTORY.path + x))
        out += [Row("settings.row.history_size", sysinfo.size(used)),
                _choice("save_history"),
                Row("settings.row.clear_history", "" if n is None else "%d" % n, _ask_clear)]
    return out


def _page_about():
    out = [Row("settings.row.version", sysinfo.VERSION)]
    for label, val in (("hardware", sysinfo.hardware()), ("system", sysinfo.system())):
        if val:
            out.append(Row("settings.row." + label, val))
    out.append(Row("settings.row.display", "e-ink  %d × %d" % (W, H)))
    out.append(Row("settings.row.about_model", _short(models.current() or t("common.none"), 34)))
    mem, disk = sysinfo.memory(), sysinfo.storage()
    for label, pair in (("memory", mem), ("storage", disk)):
        if pair:
            out.append(Row("settings.row." + label, _of(pair)))
    out.append(Row("settings.row.diagnostics", act=show_diagnostics))
    return out


SETTINGS_PAGES = {"main": _page_main, "general": _page_general, "models": _page_models, "library": _page_library,
                  "display": _page_display, "power": _page_power, "privacy": _page_privacy, "about": _page_about}


# ---- drawing -----------------------------------------------------------------------
PAGE_BAR_W = 460                   # the most the page count in a header takes


def _settings_frame(title, page, pages, arrows=True):
    """A page with its header: the title, which page it is, and a battery only
    when the device has one that reports its level (no Noah mark and no rule
    over the footer since 2026-12-12). arrows: ◀ Page 1/2 ▶, as in History,
    where ← and → turn the pages; in Settings they change a value."""
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    right = W - M
    bat = sysinfo.battery()
    if bat:
        icons.battery(im, right - 56, 44, 56, bat["percent"])
        right -= 106
    at = {"p": page + 1, "pages": pages}
    if arrows:
        right = _arrow_bar(d, "chat.page_of", page + 1, pages, PAGE_BAR_W, 56, right, **at)
    elif pages > 1:
        pg = _fits(d, "chat.page_of", PAGE_BAR_W, **at)
        right -= d.textlength(pg, font=F_HINT)
        d.text((right, _on_line(56, 30)), pg, font=F_HINT, fill=0)
    px = next((p for p in (z(56), z(48), z(42), z(36)) if d.textlength(title, font=_font(p, True)) <= right - M - 40), 36)
    d.text((M, 34 + (56 - px) // 2), _fit(d, title, _font(px, True), right - M - 40), font=_font(px, True), fill=0)
    d.line((M, 128, W - M, 128), fill=0, width=3)
    return im, d


def _page_footer(buf="", status=None, cur=None, cursor=True):
    """The footer of a page: what is being typed, or a message, on its first
    line; the hint (⊞ Help, Tab Menu) on the right. The keys of the page are
    in Help, as on the other screens (2026-12-12)."""
    im = Image.new("L", (W, SET_FOOT_H), 255)
    d = ImageDraw.Draw(im)
    _count_shown[0] = len(buf)                   # nothing more to catch up on (see main)
    if not _controls["open"]:
        draw_hint(d, 52)
    if buf:
        cur = len(buf) if cur is None else max(0, min(cur, len(buf)))
        f, room, start = _font(z(36)), W - 2 * M - 70, 0
        while d.textlength(buf[start:cur], font=f) > room:
            start += 1                           # the part around the cursor
        end = len(buf)
        while end > cur and d.textlength(buf[start:end], font=f) > room:
            end -= 1
        d.text((M, _on_line(6, 32)), "▸", font=F_STATUS, fill=0)
        d.text((M + 44, 0), buf[start:end], font=f, fill=0)
        if cursor:
            x = M + 46 + d.textlength(buf[start:cur], font=f)
            d.rectangle((x, 2, x + 3, z(44)), fill=0)
    elif status:
        shown, font = _status_text(d, status)
        d.text((M, _on_line(4, 32)), _fit(d, shown, font, W - 2 * M), font=font, fill=0)
    return _np(im)


def _page_row(im, d, v, k, title, under="", right="", bold=True, box=None, ink=0, right_dy=-22):
    """Row k of the list (counted over its pages): its number, a title, a line
    under it, something on the right (right_dy from the row's middle: -38 is
    on the title's line), and for the Library whether it is on."""
    y = getattr(v, "top", LIST_Y) + (k - v.page * v.per_page) * v.row_h
    mid = y + v.row_h // 2
    if v.sel == k:
        d.rounded_rectangle((M - 14, y + 4, W - M + 14, y + v.row_h - 6), radius=12, fill=0)
        ink = 255
    n = "%d" % (k + 1)
    d.text((M + z(72) - d.textlength(n, font=F_SET_ROW), mid - z(30)), n, font=F_SET_ROW, fill=ink)
    x = M + z(108)
    if box is not None:
        icons.draw(im, "on" if box else "off", x - 4, mid - z(27), z(54), ink)
        x += z(72)
    end = W - M - 20
    if right:
        rw = d.textlength(right, font=F_YOU)
        d.text((end - rw, mid + z(right_dy)), right, font=F_YOU, fill=ink)
        end -= rw + 40
    font = F_SET_ROW if bold else F_BODY
    up = 50 if v.row_h > 120 else 47
    d.text((x, mid - z(up)), _fit(d, title, font, end - x), font=font, fill=ink)
    if under:
        if callable(under):                      # words(first): side by side when they fit,
            text = under(False)                  # else the first language, so names, not
            under = text if d.textlength(text, font=F_SET_SUB) <= end - x else under(True)   # words, are cut
        d.text((x, mid + z(6)), _fit(d, under, F_SET_SUB, end - x), font=F_SET_SUB, fill=ink)


def _list_frame(title, v):
    """A list's page; title is its text key."""
    im, d = _settings_frame(t(title), v.page, len(v.pages))
    return im, d


def _list_done(im, buf, status, cur):
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, SET_FOOT_Y))
    return _np(im)


VALUE_GAP = 22                     # between a value and the arrows around it


def settings_image(buf="", status=None, cur=None):
    """A page of Settings (2026-12-12: no Noah mark, no keys at the bottom,
    they are in Help). A value that changes here is between two arrows,
    ◀ English ▶: ← and → go through them round and round, so both always
    lead on."""
    v = view
    main_ = v.name == "main"
    title = t("settings.title") if main_ else t("settings.cat." + v.name)
    im, d = _settings_frame(title, v.page, len(v.pages), arrows=False)
    first = v.page * v.per_page
    for i, r in enumerate(v.pages[v.page]):
        y = SET_Y + i * v.row_h
        mid = y + v.row_h // 2
        ink = 0
        if v.sel == first + i:                   # the selected row: white on black
            d.rounded_rectangle((M - 14, y + 4, W - M + 14, y + v.row_h - 6), radius=12, fill=0)
            ink = 255
        x = M + 20
        if main_:
            icons.draw(im, CATEGORIES[first + i], M + 16, mid - z(27), z(54), ink)
            x = M + z(108)
        right = W - M - 20
        if r.act and not r.key:                  # it opens or does something
            icons.draw(im, "open", right - z(44), mid - z(23), z(46), ink)
            right -= z(64)
        font = F_SET_ROW if r.act else F_BODY
        vf = F_ASK if r.key else F_BODY          # bold = it is changed here
        aw = d.textlength("▶", font=vf) + VALUE_GAP if r.key else 0
        for one, two in ((False, False), (False, True), (True, True)):   # side by side when both fit,
            label = r.text(one)                  # else the value, then the label too, in the
            value = _value(r.key, two) if r.key else _shown(r.value)     # first language
            lw, vw = d.textlength(label, font=font), d.textlength(value, font=vf) + 2 * aw
            if lw + vw + 50 <= right - x:
                break
        if value:
            value = _fit(d, value, vf, right - x - min(lw, 900) - 50 - 2 * aw)
            vw = d.textlength(value, font=vf)
            y = mid - z(26)
            if r.key:
                d.text((right - aw + VALUE_GAP, y), "▶", font=vf, fill=ink)
                d.text((right - 2 * aw - vw, y), "◀", font=vf, fill=ink)
            d.text((right - aw - vw, y), value, font=vf, fill=ink)
            right -= vw + 2 * aw + 40
        label = _fit(d, label, font, right - x)
        under = r.under()
        if under and d.textlength(under, font=F_SET_SUB) > right - x:
            under = r.under(first=True)
        if under:
            d.text((x, mid - z(50)), label, font=font, fill=ink)
            d.text((x, mid + z(8)), _fit(d, under, F_SET_SUB, right - x), font=F_SET_SUB, fill=ink)
        else:
            d.text((x, mid - z(26)), label, font=font, fill=ink)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, SET_FOOT_Y))
    return _np(im)


def info_image(buf="", status=None, cur=None):
    v = view
    im, d = _settings_frame(str(v.title), v.page, len(v.pages))
    for i, (label, value) in enumerate(v.pages[v.page]):
        y = SET_Y + i * INFO_ROW_H + (INFO_ROW_H - z(52)) // 2
        label = str(label)
        d.text((M + 20, y), label, font=F_BODY, fill=0)
        room = W - 2 * M - d.textlength(label, font=F_BODY) - 100
        vf = F_ASK if d.textlength(str(value), font=F_ASK) <= room else _font(40, True)   # (smaller than cut)
        value = _fit(d, str(value), vf, room)
        d.text((W - M - 20 - d.textlength(value, font=vf), y), value, font=vf, fill=0)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, SET_FOOT_Y))
    return _np(im)


def show_info(title, rows):
    """Open a page of facts over the current screen."""
    global view
    _info["back"] = view
    view = InfoView(title, rows)
    redraw("", None, deep=False)
    return None


# ---- opening, closing ----------------------------------------------------------------
def show_settings(name="main", status=None, draft=None, sel=None):
    """A page of Settings. Between its pages the footer is refreshed on its own."""
    global view
    entering = not isinstance(view, SettingsList)
    if entering:
        _set["back"] = view
        _set["draft"] = _join(_set["draft"], draft)
    _set["confirm"] = None
    update_input("", SETTINGS_OPENING, cursor=False)
    view = SettingsList(name, sel)
    if entering or _deep_pages:
        redraw("", status, deep=_deep_pages and not entering)
    else:
        redraw_band(0, SET_FOOT_Y)
        update_input("", status)
    return status


def open_settings(stash="", page="main"):
    """/s or F5, from any screen (the menu's Device: its About page): the
    others close underneath, and the text they set aside goes along."""
    global view
    _hist["confirm"] = None
    if isinstance(view, InfoView):
        view, _info["back"] = _info["back"], None
    if isinstance(view, (HistoryList, HistoryView)):
        stash = _join(_hist.get("draft") or "", stash)
        view, _hist["back"], _hist["draft"] = _hist["back"], None, ""
    if isinstance(view, (ModelList, ModelUsbList)):
        stash = _join(leave_models(), stash)
    if isinstance(view, (LibraryList, ImportList)):
        stash = _join(leave_library(), stash)
    if isinstance(view, SettingsList) and stash:
        _set["draft"], stash = _join(_set["draft"], stash), ""
    return show_settings(page, draft=stash)


def settings_back():
    """ESC or /b: a category -> the categories -> the screen before, with its text."""
    global view
    _set["confirm"] = None
    if view.name != "main":
        show_settings(sel=CATEGORIES.index(view.name))
        return ""
    view, _set["back"] = _set["back"], None
    draft, _set["draft"] = _set["draft"], ""
    redraw(draft, None, len(draft), deep=False)
    return draft


def _settings_reload():
    """Settings is on the screen again: its values may have changed meanwhile."""
    if isinstance(view, SettingsList):
        view.reload()


def _settings_underneath():
    """A screen closed. Settings under it is brought up to date; when it is not
    there any more, the text it set aside goes back to the box."""
    if isinstance(view, SettingsList):
        _settings_reload()
        return ""
    draft, _set["draft"] = _set["draft"], ""
    return draft


# ---- changing things -----------------------------------------------------------------
def settings_enter(q):
    """ENTER with text q ("" = the highlighted row). Returns (status, box text)."""
    low = q.lower().strip()
    if _set["confirm"]:
        _set["confirm"] = None
        if low not in YES:
            update_input("", HISTORY_KEPT)
            return HISTORY_KEPT, ""
        return _clear_history(), ""
    if low in BACK_CMDS:
        return None, settings_back()
    if low.isdigit():
        row = view.number(int(low))
        if row is None:
            update_input("", SETTINGS_NO_NUMBER)
            return SETTINGS_NO_NUMBER, ""
        return _use(row), ""
    if not low and view.selected() is not None:
        return _use(view.selected()), ""
    update_input("", SETTINGS_HINT)
    return SETTINGS_HINT, ""


def _use(row):
    return _change(row, 1) if row.key else row.act()


def settings_change(delta):
    """← or →: the highlighted value, back or on."""
    row = view.selected()
    if row is None or not row.key:
        return None
    return _change(row, delta)


def _change(row, delta):
    """Set the row to its next (or previous) value and put that into use."""
    global _home_loaded
    key = row.key
    before = screen_image("", None) if key in ("language", "text_size") else None   # what it shows now
    everything = key == "language"               # (the words, or with Extra large the size of it all)
    kept = settings.put(key, settings.step(key, delta))
    print("[noah-ui] setting %s = %s" % (key, settings.get(key)), flush=True)
    status = SETTINGS_SAVED if kept else SETTINGS_UNSAVED
    if key == "save_history":
        apply_saving()
        if not CONV.saving:
            status = HISTORY_PAUSED
    elif key in ("text_size", "line_spacing", "bold_text", "refresh"):
        everything = apply_display()
        relayout()
    if everything:                               # the words change at once, nothing restarts:
        _home_loaded = False                     # the home screen parked in the controller is redrawn
        relayout()                               # when it is next used, and this page shows the new
        view.reload()                            # words in place of the old
        if _deep_pages:                          # (the user chose the cleaner refresh)
            redraw("", status, deep=True)
        else:
            _refresh_changed(before, screen_image("", status))
        return status
    i = view.rows.index(row) - view.page * view.per_page
    redraw_band(SET_Y + i * view.row_h, SET_Y + (i + 1) * view.row_h)
    update_input("", status)
    return status


def _refresh_changed(before, after, mode=MODE_DU, what="new words"):
    """Show after where before is on the screen, in one pass (DU, or the mode
    given): only the rows that differ are sent (4-row aligned), the footer
    always. A new language leaves the icons, the rules and the Noah mark as
    they are, and the controls box only its own rows; nothing is sent again
    and there is no white flush (EPD.show is not used)."""
    global _partials, _prev_strip
    zy, zh = _zone()
    diff = np.any(before != after, axis=1)
    diff[zy:zy + zh] = True
    runs = []
    rows = np.nonzero(diff)[0]
    for r in rows:                               # changed rows -> 4-aligned runs, near ones merged
        a, b = int(r) // 4 * 4, min(H, (int(r) + 4) // 4 * 4)
        if runs and a <= runs[-1][1] + 32:
            runs[-1][1] = max(runs[-1][1], b)
        else:
            runs.append([a, b])
    sent, _sent[0] = _sent[0], None
    for a, b in runs:
        EPD._load(after[a:b], 0, a)
        if sent is not None:
            sent[a:b] = after[a:b]
    y0, y1 = runs[0][0], runs[-1][1]
    EPD._display(mode, 0, y0, W, y1 - y0)
    _sent[0] = sent
    _partials += 1
    _prev_strip = after[zy:zy + zh].copy()
    print("[noah-ui] %s: %d of %d rows sent, one %s pass" % (what, sum(b - a for a, b in runs), H,
          "GC16" if mode == MODE_GC16 else "DU"), flush=True)


def apply_saving():
    """Saving conversations, on or off. Off: nothing new is kept, not even the
    conversation in progress across a restart; what was saved stays until it is
    deleted."""
    CONV.saving = settings.get("save_history")
    if not CONV.saving:
        _session_last[0] = None
        for p in (SESSION_FILE, SESSION_FILE + ".tmp"):
            try:
                os.remove(p)
            except OSError:
                pass


def _ask_clear():
    try:
        empty = not HISTORY.list_recent(1)
    except Exception:
        empty = False                            # a file that cannot be read: try anyway
    if empty:
        update_input("", NOTHING_TO_CLEAR)
        return NOTHING_TO_CLEAR
    _set["confirm"] = "clear"
    update_input("", CONFIRM_ALL)
    return CONFIRM_ALL


def _clear_history():
    status = _delete_all()
    if status != HISTORY_ERROR:
        _set["back"] = None                      # its conversation is gone: Back goes home
    return show_settings("privacy", status, sel=view.sel)


def _clean_screen():
    """Every pixel driven to white, then the screen again, both with GC16."""
    update_input("", SCREEN_CLEANING, cursor=False)
    _sent[0] = None
    EPD.deep_clean()
    redraw("", SCREEN_CLEANED, deep=True)
    return SCREEN_CLEANED


def show_model_info(m):
    """What ollama and Noah know about one model."""
    yes, no = t("common.yes"), t("common.no")
    rows = [(t("info.name"), m.name), (t("info.family"), m.family),
            (t("info.parameters"), m.parameter_size), (t("info.quantization"), m.quantization),
            (t("info.on_disk"), sysinfo.size(m.size) if m.size else ""),
            (t("info.model_context"), t("models.tokens", n=m.context_length) if m.context_length else ""),
            (t("info.noah_context"), t("models.tokens", n=m.num_ctx) if m.chat is not False else ""),
            (t("info.for_chat"), yes if m.chat else t("info.search_only_no") if m.why_not == "embedding"
             else no if m.chat is False else t("info.not_reported")),
            (t("info.in_memory"), yes if m.loaded else no),
            (t("info.in_use"), yes if m.name == models.active() else no)]
    if m.chat is not False and models.may_not_fit(m, [m]):
        rows.append((t("info.memory"), t("models.may_not_fit")))
    return show_info(t("settings.row.model_details"), [(a, b) for a, b in rows if b])


# ---- diagnostics -----------------------------------------------------------------------
def diagnose(progress=None):
    """What works and what does not: [(label, ok, detail)]. Reads only; nothing
    is changed, and no question or document is looked at."""
    out = []

    def add(what, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, type(e).__name__
        out.append((t("diag." + what), ok, detail))
        if progress:
            progress("check", len(out), 10)

    rows = []

    def engine():
        rows.extend(models.discover())           # raises when ollama does not answer
        return True, t("diag.n_models", n=len(rows))

    def chosen():
        m = next((x for x in rows if x.name == models.active()), None)
        return m is not None, _short(models.active() or t("common.none"), 24)

    def search():
        names = [m.name for m in rows if m.why_not == "embedding"]
        return bool(names), _short(names[0], 24) if names else t("diag.missing")

    def translator():
        import translator as tl
        return tl.available(), (tl.engine or "") if tl.loaded() else ""

    def store(s):
        if s is None:
            return True, t("diag.off")
        word = s._run(lambda db: db.execute("PRAGMA quick_check").fetchone()[0])
        return word == "ok", "" if word == "ok" else t("diag.damaged")

    def disk():
        free, total = sysinfo.storage()
        return free > 2e9, t("diag.free", size=sysinfo.size(free))

    def memory():
        free, total = sysinfo.memory()
        return free > 300e6, t("diag.free", size=sysinfo.size(free))

    def heat():
        c = sysinfo.temperature()
        return (c is None or c < 85), "" if c is None else "%.0f °C" % c

    def panel():
        if EPD is None:
            return False, ""
        ready = getattr(EPD, "_ready", None)
        if ready:
            with EPD.lock:
                ready(2.0)                       # raises when it does not answer
        return True, "%d × %d" % (W, H)

    def keyboard():
        names = sysinfo.keyboards()
        return bool(names), names[0] if names else t("common.none")

    add("ollama", engine)
    add("model", chosen)
    add("search_model", search)
    add("first_aid", lambda: (assistant.retriever is not None, ""))
    add("translator", translator)
    add("history", lambda: store(HISTORY))
    add("library", lambda: store(LIBRARY))
    add("storage", disk)
    add("memory", memory)
    add("temperature", heat)
    add("display", panel)
    add("keyboard", keyboard)
    return out


def show_diagnostics():
    found = _run_with_progress(DIAG_RUNNING, diagnose,
                               stages={"check": lambda n, total: DIAG_RUNNING})
    bad = sum(1 for _, ok, _ in found if not ok)
    print("[noah-ui] diagnostics: %d of %d need attention" % (bad, len(found)), flush=True)
    rows = [(label, ("%s   " % detail if detail else "") + ("✓" if ok else "⚠")) for label, ok, detail in found]
    show_info(t("settings.row.diagnostics"), rows)
    st = E("diag.attention", bad=bad, total=len(found)) if bad else Msg("diag.all_ok")
    update_input("", st)
    return st


# ---- automatic sleep, and starting with the last conversation ------------------------------
def _sleep_due(idle):
    """Whether Noah has been unused for as long as the setting says."""
    minutes = settings.get("sleep_after")
    return bool(minutes) and idle >= minutes * 60 and sysinfo.can_suspend() \
        and not _off_req[0] and not _sleep_req


def _auto_sleep():
    """The sleep screen, then the same suspend as a short press of the button.
    Returns when it was asked for, or None when it was refused."""
    print("[noah-ui] unused: automatic sleep", flush=True)
    draw_sleep_screen()
    try:
        r = subprocess.run([SYSTEMCTL, "suspend"], capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return _since_boot()
        print("[noah-ui] automatic sleep refused: %s" % (r.stderr or "").strip()[:120], flush=True)
    except Exception as e:
        print("[noah-ui] automatic sleep failed: %s" % type(e).__name__, flush=True)
    return None


def _resume_wanted():
    """Start with the last conversation (Settings), and there is one."""
    return CONV.saving and settings.get("startup") == "resume" and _something_saved()


def _history_wanted():
    """Start with the History list (Settings, 2026-12-12), and it has something
    to show (else Noah starts with a new chat, as with no last chat)."""
    return settings.get("startup") == "history" and _something_saved()


def _something_saved():
    if HISTORY is None:
        return False
    try:
        return bool(HISTORY.list_recent(1))
    except Exception:
        return False


def resume_last():
    """After a power on: the newest saved conversation, with its own model and
    documents, as if it had been continued from History. Returns the status,
    or None to start with a new conversation as usual."""
    global view
    if not _resume_wanted():
        return None
    try:
        cid = HISTORY.list_recent(1)[0].id
        try:
            installed = models.discover()
        except models.ModelError:
            installed = None
        plan = workspace.resume_plan(HISTORY, cid, installed, models.active())
        if plan.action == "switch":              # it was written with another model
            _run_watching_power(lambda: models.activate(plan.wanted, assistant._estimate))
        elif plan.action != "same":
            raise models.ModelError("gone", plan.wanted)
        n = _exchange_count(cid)
        if not n or not CONV.restore(cid):
            return None
        view = View.timeline(_saved(cid, n), pending=bool(CONV.pending()))   # all of it, on the latest
        remember_place(view)
        return RESUMED
    except Exception as e:                       # never a reason not to start
        print("[noah-ui] last conversation not opened: %s" % e, flush=True)
        CONV.reset()
        view = None
        _startup_notice[0] = _startup_notice[0] or RESUME_NO_MODEL
        return None



# ---- the session across a restart -----------------------------------------
# A crash or a service restart (not a reboot) brings back the conversation
# and the unsent draft. The state lives in /run, which is RAM and is emptied
# at every boot, so after a reboot or power off Noah starts fresh as chosen
# (2026-11-02), and nothing extra is written to the SSD. Only with history on.
SESSION_FILE = os.environ.get("NOAH_SESSION_FILE", "/run/noah-session.json")
_session_last = [None]


def _boot_id():
    try:
        return open("/proc/sys/kernel/random/boot_id").read().strip()
    except OSError:
        return ""


def save_session(buf, cur):
    """Keep the conversation id and the draft in RAM, when they changed."""
    if HISTORY is None or not CONV.saving:
        return
    under = _info["back"] if isinstance(view, InfoView) else view
    chat = next((v for v in (view, _set["back"], _hist["back"], _models["back"], _lib["back"], _info["back"])
                 if isinstance(v, View)), None)  # the conversation, on the screen or under it
    if isinstance(under, (HistoryList, HistoryView)):   # History open: the box holds
        buf = _hist.get("draft") or ""           # commands, the draft is set aside
        cur = len(buf)                           # (it was lost in a crash there)
    elif isinstance(under, (ModelList, ModelUsbList)):   # the same on the Models screens
        buf = _models.get("draft") or ""
        cur = len(buf)
    elif isinstance(under, (LibraryList, ImportList)):   # and on the Library screens
        buf = _lib.get("draft") or ""
        cur = len(buf)
    elif isinstance(under, SettingsList):        # and in Settings
        buf, cur = "", 0
    if _set["draft"]:                            # set aside by Settings, which may be
        buf = _join(_set["draft"], buf)          # open under any of them
        cur = len(buf)
    if _hist.get("parked"):                      # a draft waiting to come back
        buf = " ".join(t for t in (buf, _hist["parked"]) if t)[:MAX_INPUT]
        cur = len(buf)
    state = {"conversation": CONV.history_id, "draft": buf, "cur": cur}
    if chat is not None and chat.cid and chat.cid == CONV.history_id:   # where it was being read
        state.update(exchange=chat.ex, page=chat.page)
    if state == _session_last[0]:
        return
    _session_last[0] = state
    try:
        tmp = SESSION_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(dict(state, boot=_boot_id()), f)
        os.replace(tmp, SESSION_FILE)
    except OSError as e:
        print("[noah-ui] session not kept: %s" % e, flush=True)


def restore_session():
    """At start: the previous session of this boot, if any. Returns
    (draft, cursor) and sets the conversation and its screen, or None. A
    restore that crashed Noah is not tried again (no restart loop)."""
    global view
    loading = SESSION_FILE + ".loading"
    if os.path.exists(loading):                  # the last restore did not finish
        print("[noah-ui] previous session restore failed, starting fresh", flush=True)
        for p in (loading, SESSION_FILE):
            try:
                os.remove(p)
            except OSError:
                pass
        return None
    if HISTORY is None or not CONV.saving:
        return None
    try:
        state = json.load(open(SESSION_FILE))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or state.get("boot") != _boot_id():
        return None                              # another boot: start fresh
    try:                                         # (a failure here, before the guard
        os.replace(SESSION_FILE, loading)        # exists, would repeat every start)
    except OSError:
        return None
    draft = str(state.get("draft") or "")[:MAX_INPUT]
    cid = state.get("conversation")
    if cid and CONV.restore(cid):
        n = _exchange_count(cid)
        if n:                                    # every exchange, where it was being read
            ex, page = state.get("exchange"), state.get("page")   # (else on the latest)
            ok = isinstance(ex, int) and isinstance(page, int) and 0 <= ex < n
            view = View.timeline(_saved(cid, n), at=ex if ok else None, page=page if ok else 0,
                                 pending=bool(CONV.pending()))
            remember_place(view)
    cur = state.get("cur")
    cur = len(draft) if not isinstance(cur, int) or not 0 <= cur <= len(draft) else cur
    return draft, cur


def session_restored_ok():
    try:
        os.replace(SESSION_FILE + ".loading", SESSION_FILE)
    except OSError:
        pass


# ---- the controls: which key does what, on which screen (2026-12-05) --------
# The one table of the keyboard. The keyboard Noah ships with (2026-12-06) has
# no F keys; Esc is Fn+Space, Home and End are Fn+← →, PgUp and PgDn Fn+↑ ↓
# and Delete Fn+=. So the keys that matter are single ones: the ⊞ key opens
# this table for the screen in use, Help (2026-12-10; the home screen lists no
# keys of its own since then), Tab opens the menu (the places), Esc goes
# home to the main screen (see escape()), Enter goes forward (sends, opens,
# chooses; in a conversation, the next page), the arrows move (↑ ↓ pages and
# the highlight, ← → the cursor, or with the box empty the previous and next
# reply, a list's pages, a setting's value), Backspace goes back (with the
# box empty: one screen back, in the conversation the previous page). Home
# and End, PgUp and PgDn, Delete still do what they did, and the F keys of
# another keyboard too (F1 this box, F2 rename, F3 Models, F4 Library, F5
# Settings), but the screen never asks for them. Ctrl+U clears the box (Esc
# did until 2026-12-07; it never clears typed text now).
# The box shows the rows for the screen in use near the bottom: under the
# text box where there is one, so the conversation and what is being typed
# stay in sight; on the pages just over the footer, the list moving its last
# rows to the next page so none is covered. ⊞, Tab or Esc closes it, and Esc
# also goes home to the main screen. Opening and closing send only the rows that
# change, in one pass, and change nothing else: a draft, the conversation and
# a running answer are not touched (keys pressed while Noah answers are
# dropped, as always). The tests press every row's keys, or type its command,
# through the real loop and check that it does what the row says, and that
# every key the loop acts on is in here (tests/controls_test.py). A key is
# named as keys() gives it.
# A key held down repeats (on the device: after 250 ms, then every 33 ms), and
# a drawing on the panel takes a second or two, so a press held a little too
# long queues a dozen more. For the keys that open, close or leave something
# that would undo or overshoot what the press did: Tab and F1 (the menu and the
# box would open and close in turn, 2026-12-07), Esc, and Backspace with
# nothing to erase (one screen back each). Such a key coming again in the same
# batch, or less than HELD_S after the batch where it acted was drawn, is the
# key still held: it waits for a new press. A key pressed again after the
# screen has changed acts as always. Letters, the arrows and Enter repeat as
# before, and a held Backspace erases letter after letter, then stops at the
# empty box. The ⊞ key comes as one WIN per tap (CtrlWatch sees it go down
# and up), never as a repeat, so every tap counts.
CONTROLS_KEY = "F1"                # the box, on a keyboard with F keys: the same as ⊞
MENU_KEY = "MENU"                  # Tab: the menu (open, the box gives way to it)
WIN_KEY = "WIN"                    # the ⊞ key: the box, Help (2026-12-10; before, the menu)
HELD_S = 0.3                       # these keys again this soon after acting (drawn): held, not pressed
HELD_KEYS = ("MENU", "F1", "ESC")  # and BACKSPACE with nothing to erase (see above)
CONTROLS_CLOSE = ("WIN", "ESC")    # what the box says closes it
MENU_CLOSE = ("MENU", "ESC")       # and the menu
ALIASES = {"F1": "the box", "F2": "RENAME", "F3": "Models", "F4": "Library", "F5": "Settings"}   # never shown
CAPS = {"ENTER": "Enter", "ESC": "Esc", "BACKSPACE": "Backspace", "DEL": "Del", " ": "Space",
        "UP": "↑", "DOWN": "↓", "LEFT": "←", "RIGHT": "→", "PGUP": "PgUp", "PGDN": "PgDn",
        "HOME": "Home", "END": "End", "MENU": "Tab", "WIN": "⊞", "RENAME": "Ctrl+R",
        "HISTORY": "Ctrl+H", "NEW": "Ctrl+N", "CLEAR": "Ctrl+U", "WORD_BACK": "Ctrl+W",
        "CTRL_HOME": "Ctrl+Home", "CTRL_END": "Ctrl+End"}
_PAIRS = {("UP", "DOWN"), ("LEFT", "RIGHT"), ("PGUP", "PGDN"), ("HOME", "END"),
          ("CTRL_HOME", "CTRL_END")}                     # one cap each
_PAIR_CAP = {("CTRL_HOME", "CTRL_END"): ""}   # Home End again, with text in the box: not drawn (no room)


def _pages():
    """More than one page to turn (in a conversation, also into another exchange)."""
    return len(getattr(view, "pages", ())) > 1 or _several()


def _several():
    """A conversation of more than one exchange on the screen."""
    return isinstance(view, (View, HistoryView)) and view.n > 1


def _has_values():
    return isinstance(view, SettingsList) and any(r.key for r in view.rows)


class OnDevice(Msg):
    """A control on Noah itself, not on the keyboard (the power button): in
    Help it is drawn as a key cap too, so it stands apart from what it does
    (2026-12-10)."""
    __slots__ = ()


class Control:
    """One row of the box: keys (as keys() names them), alt (what is typed
    instead, or another way, like the power button), the text key of what it
    does, the screens it is on, act (the name the tests check it by), when
    (shown only while it gives True) and values (for the text's {fields})."""
    __slots__ = ("keys", "alt", "label", "where", "act", "when", "values")

    def __init__(self, keys, alt, label, where, act, when=None, values=None):
        self.keys, self.alt, self.label, self.where = keys, alt, label, where
        self.act, self.when, self.values = act, when, values

    def __repr__(self):
        return "Control(%s %s %s)" % ("+".join(self.keys) or "-", str(self.alt or ""), self.label)


TYPING_SCREENS = ("home", "chat", "read")        # with the text box: 3 rows of 3
PAGE_SCREENS = ("history", "settings", "info", "models", "usb", "library", "import")   # 4 rows of 3
LIST_SCREENS = ("history", "info", "models", "usb", "library", "import")   # ← → turn their pages
_NUM = "1 2 3…"                                  # a row's number, then ENTER
CONTROLS = (
    Control(("ENTER",), None, "ctl.send", ("home", "chat"), "send"),
    Control(("ENTER",), None, "ctl.continue", ("read",), "continue"),
    Control(("ENTER",), _NUM, "ctl.open", ("history",), "open"),
    Control((), "abc", "ctl.search", ("history",), "search"),
    Control(("ENTER",), _NUM, "ctl.select", ("settings",), "select"),
    Control(("ENTER",), _NUM, "ctl.use", ("models",), "use"),
    Control(("ENTER",), _NUM, "ctl.install", ("usb",), "install"),
    Control(("ENTER",), _NUM, "ctl.on_off", ("library",), "on_off"),
    Control(("ENTER",), _NUM, "ctl.import_it", ("import",), "import_one"),
    Control(("UP", "DOWN", "PGUP", "PGDN"), None, "ctl.pages", ("chat", "read"), "page", when=_pages),
    Control(("LEFT", "RIGHT"), None, "ctl.replies", ("chat", "read"), "reply", when=_several),
    Control(("HOME", "END", "CTRL_HOME", "CTRL_END"), None, "ctl.ends", ("chat", "read"), "ends", when=_several),
    Control(("UP", "DOWN"), None, "ctl.choose_conversation", ("history",), "choose"),
    Control(("UP", "DOWN"), None, "ctl.move", ("settings",), "choose"),
    Control(("UP", "DOWN"), None, "ctl.choose_model", ("models", "usb"), "choose"),
    Control(("UP", "DOWN"), None, "ctl.choose_document", ("library",), "choose"),
    Control(("UP", "DOWN"), None, "ctl.choose_file", ("import",), "choose"),
    Control(("LEFT", "RIGHT"), None, "ctl.change", ("settings",), "change", when=_has_values),
    Control(("LEFT", "RIGHT", "PGUP", "PGDN"), None, "ctl.next_prev", LIST_SCREENS, "page", when=_pages),
    Control(("PGUP", "PGDN"), None, "ctl.next_prev", ("settings",), "page", when=_pages),
    Control(("RENAME",), K("keys.r_n_name"), "ctl.rename", ("history",), "rename"),
    Control(("RENAME",), K("keys.r_name"), "ctl.rename", ("read",), "rename"),
    Control(("DEL",), "/d N", "ctl.delete", ("history", "library"), "delete"),
    Control(("DEL",), "/d", "ctl.delete", ("read",), "delete"),
    Control(("DEL",), "/d N", "ctl.remove", ("models",), "remove"),
    Control((), "/d all", "ctl.delete_all", ("history",), "delete_all"),
    Control((), "/i N", "ctl.details", ("models",), "details"),
    Control((), USB_CMDS[0], "ctl.from_usb", ("models",), "from_usb"),
    Control((), K("keys.n_n_name"), "ctl.other_name", ("usb",), "other_name"),
    Control((), IMPORT_CMDS[0], "ctl.import", ("library",), "import"),
    Control((), "/a N", "ctl.with_model", ("library",), "with_model"),
    Control((), K("keys.c_n_name"), "ctl.collection", ("library",), "collection"),
    Control((), REBUILD_CMDS[0], "ctl.rebuild", ("library",), "rebuild"),
    Control((), ALL_IMPORT[0], "ctl.import_all", ("import",), "import_all"),
    Control(("BACKSPACE",), BACK_CMDS[0], "ctl.back", ("read", "history", "settings", "info", "models",
                                                       "usb", "library", "import"), "back"),
    Control(("ESC",), None, "ctl.main", ("read", "history", "settings", "info", "models", "usb", "library",
                                         "import"), "main"),
    Control(("NEW",), NEW_CMDS[0], "ctl.new", ("chat", "history", "models", "usb", "import"), "new"),
    Control(("HISTORY",), HISTORY_CMDS[0], "ctl.history", ("home", "chat", "settings", "info", "models", "usb",
                                                           "library", "import"), "history"),
    Control(("CLEAR",), None, "ctl.clear", ("home", "chat"), "clear"),
    Control(("LEFT", "RIGHT", "HOME", "END"), None, "ctl.cursor", ("home",), "cursor"),
    Control(("DEL", "WORD_BACK"), None, "ctl.delete_char", ("home",), "delete_char"),
    Control((), OnDevice("ctl.button", first=True), "ctl.power", ("home",), "power",
            values=lambda: {"s": "%g" % HOLD_OFF_S}),
)
_SCREENS = ((type(None), "home"), (View, "chat"), (HistoryView, "read"), (HistoryList, "history"),
            (SettingsList, "settings"), (InfoView, "info"), (ModelList, "models"), (ModelUsbList, "usb"),
            (LibraryList, "library"), (ImportList, "import"))


def controls_screen(v=False):
    """Which screen's rows the box shows: home, chat, read (a saved
    conversation), history, settings, info, models, usb, library, import."""
    v = view if v is False else v
    return next((name for kind, name in _SCREENS if isinstance(v, kind)), "chat")


def controls_for(screen=None):
    """The rows of the box on that screen (default: the one in use), now."""
    screen = screen or controls_screen()
    return [c for c in CONTROLS if screen in c.where and (c.when is None or c.when())]


HINT_KEYS = ((WIN_KEY, "ctl.title"), (MENU_KEY, "ctl.hint"))   # ⊞ Help, Tab Menu


def controls_hint():
    """The hint bottom right on the screens with a text box, in the footer on
    the pages, as text (draw_hint() draws it)."""
    return Keys(*((CAPS[k], what) for k, what in HINT_KEYS), gap="    ").text(first=True)


def hint_parts(d):
    """The hint laid out from x 0: ([(kind, text, x)], width). Each key is a
    cap, as in Help, its word after it (2026-12-10), so the key stands apart
    from what it does. Side by side, only the first language: it shares the
    pages' last footer line."""
    x, parts = 0, []
    for i, (k, what) in enumerate(HINT_KEYS):
        x += z(36) if i else 0
        parts.append(("cap", CAPS[k], x))
        x += cap_w(d, CAPS[k]) + 10
        word = t(what, first=True)
        parts.append(("label", word, x))
        x += int(d.textlength(word, font=F_FOOT))
    return parts, x


def draw_hint(d, y, end=None):
    """The hint, ending at end (else at the margin), its words at y.
    Returns its width."""
    parts, w = hint_parts(d)
    x0 = (W - M if end is None else end) - w
    for kind, text, x in parts:
        if kind == "cap":
            _cap(d, x0 + x, y - 2, text)
        else:
            d.text((x0 + x, y), text, font=F_FOOT, fill=0)
    return w


CTL_COLS, CTL_ROW, CTL_TOP = 3, 44, 54           # columns, row pitch, the title's height


def _ctl_grid():
    """(columns, rows) of Help: 3 columns, 4 rows on the pages and History (its
    keys and the search fill more than three), 3 on the others. With Extra
    large 2 columns, and as many rows as the keys of this screen need."""
    if UI != 1:
        return 2, max(3, -(-len(controls_for()) // 2))
    return CTL_COLS, 4 if _full_page() or isinstance(view, HistoryList) else 3


def _box_at_bottom(rows):
    """(top, bottom) of a box of so many rows: at the bottom of the screens
    with a text box, over the footer on the pages."""
    page = _full_page()
    bottom = SET_RULE - 10 if page else SET_FOOT_Y + SET_FOOT_H
    return bottom - z(CTL_TOP) - rows * z(CTL_ROW) - (8 if page else 2), bottom


def controls_box():
    """(top, bottom, rows) of the box: under the text box on the screens that
    have one, over the footer on the pages."""
    rows = _ctl_grid()[1]
    return (*_box_at_bottom(rows), rows)


def _caps(keys):
    out, i = [], 0
    while i < len(keys):
        if tuple(keys[i:i + 2]) in _PAIRS:
            pair = tuple(keys[i:i + 2])
            cap = _PAIR_CAP[pair] if pair in _PAIR_CAP else CAPS[keys[i]] + " " + CAPS[keys[i + 1]]
            if cap:
                out.append(cap)
            i += 2
        else:
            out.append(CAPS[keys[i]])
            i += 1
    return out


def control_parts(d, c, room):
    """How row c is laid out in room px: ([(kind, text, x)], fits), kind cap,
    alt or label. Side by side, a label too wide for both languages is shown
    in the first one."""
    for first in (False, True):
        x, parts = 0, []
        for cap in _caps(c.keys):
            parts.append(("cap", cap, x))
            x += cap_w(d, cap) + 8
        if isinstance(c.alt, OnDevice):          # the power button: a cap, as a key
            alt = _shown(c.alt)
            parts.append(("cap", alt, x))
            x += cap_w(d, alt) + 8
        elif c.alt:
            alt = _shown(c.alt)
            parts.append(("alt", alt, x))
            x += int(d.textlength(alt, font=F_CAP)) + 14
        label = t(c.label, first=first, **(c.values() if c.values else {}))
        parts.append(("label", label, x))
        x += int(d.textlength(label, font=F_FOOT))
        if x <= room or first:
            return parts, x <= room
    return [], False                             # (never: the loop returns)


def cap_w(d, text):
    """How wide a key cap is: its text and 10 px each side (the ⊞ key's:
    its four squares, 27 px, and 12 px each side)."""
    if text == CAPS[WIN_KEY]:
        return 2 * z(12) + 3 + 24
    return int(d.textlength(text, font=F_CAP)) + 20


def _cap(d, x, y, text, ink=0):
    """A key, drawn as a key cap (ink 255: white, on a black highlight). The
    ⊞ key's cap shows the logo printed on the key, four squares (2026-12-10:
    the ⊞ sign was not understood)."""
    w = cap_w(d, text)
    d.rounded_rectangle((x, y, x + w, y + z(36)), radius=6, outline=ink, width=2)
    if text == CAPS[WIN_KEY]:
        cx, cy, s = x + w // 2, y + z(18), z(12)
        for sx in (-1 - s, 2):                   # 12 px squares, 3 px apart
            for sy in (-1 - s, 2):
                d.rectangle((cx + sx, cy + sy, cx + sx + s - 1, cy + sy + s - 1), fill=ink)
    else:
        d.text((x + 10, y + z(3)), text, font=F_CAP, fill=ink)
    return w


def controls_draw(d):
    """The box, over what is drawn under it."""
    top, bottom, rows = controls_box()
    cols = _ctl_grid()[0]
    d.rectangle((M - 14, top, W - M + 14, bottom), fill=255, outline=0, width=3)
    d.text((M + 6, top + z(10)), t("ctl.title"), font=F_LABEL, fill=0)
    close = t("ctl.close")
    x = W - M - 6 - int(d.textlength(close, font=F_FOOT))
    d.text((x, top + z(12)), close, font=F_FOOT, fill=0)
    for cap in reversed(_caps(CONTROLS_CLOSE)):
        x -= cap_w(d, cap) + 10
        _cap(d, x, top + z(8), cap)
    colw = (W - 2 * M) // cols
    for i, c in enumerate(controls_for()[:rows * cols]):
        r, col = divmod(i, cols)
        x0, y = M + 6 + col * colw, top + z(CTL_TOP) + r * z(CTL_ROW)
        for kind, text, x in control_parts(d, c, colw - 24)[0]:
            if kind == "cap":
                _cap(d, x0 + x, y, text)
            elif kind == "alt":
                d.text((x0 + x, y + z(3)), text, font=F_CAP, fill=0)
            else:
                d.text((x0 + x, y + z(2)), _fit(d, text, F_FOOT, colw - 24 - x), font=F_FOOT, fill=0)


def _with_controls(frame):
    """The menu or the box over the frame while one is open. Closed, the
    screens with a text box get the hint at the bottom right (the pages draw
    it in their footer, which typing redraws)."""
    if not _controls["open"] and not _menu["open"] and _full_page():
        return frame
    im = Image.fromarray(frame)
    d = ImageDraw.Draw(im)
    if _menu["open"]:
        menu_draw(d)
    elif _controls["open"]:
        controls_draw(d)
    else:
        draw_hint(d, SET_FOOT_Y + 52)
    return _np(im)


def _fit_pages():
    """Open, the box (or the menu) takes the bottom of a page, so a page holds
    fewer rows and none is under it; closed, the full count again. The
    highlighted row (else the first one shown) stays on the page."""
    v = view
    if not isinstance(v, (HistoryList, ModelList, ModelUsbList, LibraryList, ImportList, SettingsList, InfoView)):
        return
    row_h = INFO_ROW_H if isinstance(v, InfoView) else v.row_h
    bottom = controls_box()[0] - 8 if _controls["open"] else menu_box()[0] - 8 if _menu["open"] else \
        getattr(v, "bottom", SET_RULE)
    n = max(1, (bottom - getattr(v, "top", SET_Y)) // row_h)
    if v.per_page == n:
        return
    sel = getattr(v, "sel", None)
    keep = sel if sel is not None else v.page * v.per_page
    v.per_page = n
    v.pages = [v.rows[i:i + n] for i in range(0, len(v.rows), n)] or [[]]
    v.page = min(keep // n, len(v.pages) - 1)


def toggle_controls(buf="", status=None, cur=None):
    """F1: the box for this screen, or away again. Only the rows that change
    are sent, in one pass (DU; GC16 with the cleaner refresh)."""
    before = screen_image(buf, status, cur)
    _controls["open"] = not _controls["open"]
    after = screen_image(buf, status, cur)
    _refresh_changed(before, after, MODE_GC16 if _deep_pages else MODE_DU,
                     "controls %s" % ("open" if _controls["open"] else "closed"))


@contextlib.contextmanager
def _quiet():
    """Screens change without being drawn: one drawing follows."""
    _hush[0] = True
    try:
        yield
    finally:
        _hush[0] = False


def _back_one():
    """One step back from the screen in use, as its own Back does. Returns the
    text it gives back to the box."""
    if isinstance(view, InfoView):
        close_info()
        return ""
    if isinstance(view, SettingsList):
        return settings_back() or ""
    if isinstance(view, ModelUsbList):
        model_usb_back()
        return ""
    if isinstance(view, ModelList):
        return models_back()
    if isinstance(view, (LibraryList, ImportList)):
        return library_back()
    if isinstance(view, (HistoryList, HistoryView)):
        return history_back()
    return ""


# ---- Esc: home, from anywhere (2026-12-07) -----------------------------------
# Esc goes home to the main screen: from Settings (any of its pages), Models
# and its USB list, the Library and its import list, a page of facts, History
# or a conversation read in it, to the conversation that was on the main
# screen (where it was being read), or the home screen. The menu or the keys
# box open over a screen closes with it, in the same one drawing; over the
# main screen it only closes (one partial pass). A question waiting for yes
# ("delete it?", "continue with another model?") is answered no and closes,
# and the screen stays: the next Esc goes home. On the main screen with
# nothing open or asked, Esc does nothing. Esc never clears the box (Ctrl+U
# does), never deletes, never stops an answer (keys pressed while Noah
# answers are dropped) and never stops an install without asking
# (_run_with_progress). The text set aside when a screen opened comes back;
# the text typed on the screen left comes along after it, unless it is one of
# that screen's commands (a number, or /...), which would mean something else
# on the main screen. One function for the main loop, the menu and the keys
# box, so Esc means the same everywhere.
def _on_main():
    return view is None or isinstance(view, View)


def _answer_no():
    """A question waiting for yes, answered no: the status that says so, or
    None when nothing was asked. Nothing is drawn."""
    if _hist.get("offer"):                       # "continue with another model?"
        _hist["offer"] = None
        return RESUME_CANCELLED
    if _hist["confirm"] or _set["confirm"]:      # "delete it?", "clear History?"
        _hist["confirm"] = _set["confirm"] = None
        return HISTORY_KEPT
    if _models["confirm"] or _lib["confirm"] or _mimp["confirm"]:   # remove, delete, replace
        _models["confirm"] = _lib["confirm"] = _mimp["confirm"] = None
        return LIB_KEPT
    return None


def _close_boxes():
    _menu["open"] = _controls["open"] = False


def escape(buf, cur, status):
    """Esc, from anywhere (see above). Returns (status, box text, cursor), or
    None when it does nothing."""
    no = _answer_no()
    if _menu["open"] or _controls["open"]:
        if _on_main():                           # it closes, the rest stays as it is
            st = no or status
            _menu_change(_close_boxes, buf, st, cur, "%s closed" % ("menu" if _menu["open"] else "controls"))
            return st, buf, cur
        _close_boxes()                           # (drawn with the main screen)
    elif no is not None:                         # the question closes; the screen and the text stay
        update_input(buf, no, cur=cur)
        return no, buf, cur
    elif _on_main():
        return None
    return _back_to_main(no, _own_text(buf))


def _back_to_main(status, keep=""):
    """Screen by screen back to the main screen, drawn once; the text the
    screens set aside comes back, then keep. Returns (status, box text,
    cursor)."""
    draft = ""
    with _quiet():
        for _ in range(8):                       # (each step goes one screen back)
            if _on_main():
                break
            draft = _join(draft, _back_one())
    draft = _join(draft, keep)
    redraw(draft, status, len(draft), deep=False)
    return status, draft, len(draft)


def back_from_screen(status):
    """Backspace with the box empty, on a screen that is not the main page: a
    question waiting for yes is answered no, else one screen back (with the
    text that was set aside). Returns (status, box text)."""
    if _hist["confirm"]:                         # "delete it?": no
        _hist["confirm"] = None
        update_input("", HISTORY_KEPT)
        return HISTORY_KEPT, ""
    v = view
    if isinstance(v, InfoView):                  # a page of facts closes
        return close_info("", 0), ""
    if isinstance(v, (LibraryList, ImportList)):
        return (_confirm_yes(""), "") if _lib["confirm"] else (None, library_back() or "")
    if isinstance(v, ModelUsbList):              # "replace it?": no
        return model_usb_enter("") if _mimp["confirm"] else (model_usb_back(), "")
    if isinstance(v, SettingsList):              # "clear it?": no
        return settings_enter("") if _set["confirm"] else (None, settings_back() or "")
    if isinstance(v, ModelList):                 # "remove it?": no
        return (_remove_model(False), "") if _models["confirm"] else (None, models_back() or "")
    return None, history_back() or ""            # History, a saved conversation


# ---- the menu: Tab (2026-12-06, these places 2026-12-07; ⊞ Help 2026-12-10) -
# Every place one key away, on a keyboard without F keys: Tab
# opens a box where Help opens, with the places numbered, in three
# rows: 1 New conversation (the home screen), 2 History, 3 Models, 4 Library,
# 5 Settings, 6 Device (Settings' About page: what the device is, its
# memory and storage, and its checks), 7 Help, the keys of the screen in use
# (CONTROLS, the box ⊞ opens, F1 too). The numbers run
# down the columns, so ↑ and ↓ go one place at a time and ← → a column. The
# place in use has a frame, the one chosen is black (it starts on the place
# in use; in a conversation, which is no place in the menu, none is chosen
# until an arrow is pressed, so Enter right away starts nothing). A number
# chooses at once, Enter chooses the black one; Tab or Backspace close it,
# ⊞ puts Help in its place (and Tab, in Help, the menu in its place), Esc
# closes it and goes home (escape()). While it is open Ctrl+H and
# Ctrl+N still go where they go, a letter closes it and is typed, other keys
# wait. Opening, moving and closing send only the rows that change; a place
# chosen is drawn once, with the menu gone. The screen under it, the text
# typed and the conversation stay as they were.
MENU = (("new", "ctl.new"), ("history", "ctl.history"), ("models", "ctl.models"), ("library", "ctl.library"),
        ("settings", "ctl.settings"), ("device", "menu.device"), ("keys", "menu.keys"))
MENU_ROWS = 3
_HERE = {"home": "new", "read": "history", "history": "history", "models": "models", "usb": "models",
         "library": "library", "import": "library", "settings": "settings"}   # (chat: none)


def menu_here():
    """The entry of the place in use (a page of facts: the place under it), or
    None (a conversation)."""
    v = _info.get("back") if isinstance(view, InfoView) else view
    place = "device" if isinstance(v, SettingsList) and v.name == "about" else _HERE.get(controls_screen(v))
    return next((i for i, (what, _) in enumerate(MENU) if what == place), None)


def _menu_cell(i):
    """(row, column) of entry i: the numbers run down the columns."""
    return i % MENU_ROWS, i // MENU_ROWS


def menu_box():
    """(top, bottom) of the menu: where the keys box opens, three rows high."""
    return _box_at_bottom(MENU_ROWS)


def menu_draw(d):
    """The menu, over what is drawn under it."""
    top, bottom = menu_box()
    d.rectangle((M - 14, top, W - M + 14, bottom), fill=255, outline=0, width=3)
    d.text((M + 6, top + z(10)), t("menu.title"), font=F_LABEL, fill=0)
    close = t("ctl.close")
    x = W - M - 6 - int(d.textlength(close, font=F_FOOT))
    d.text((x, top + z(12)), close, font=F_FOOT, fill=0)
    for cap in reversed(_caps(MENU_CLOSE)):
        x -= cap_w(d, cap) + 10
        _cap(d, x, top + z(8), cap)
    colw = (W - 2 * M) // CTL_COLS
    here = menu_here()
    for i, (_, label) in enumerate(MENU):
        r, col = _menu_cell(i)
        x0, y = M + 6 + col * colw, top + z(CTL_TOP) + r * z(CTL_ROW)
        ink = 0
        if i == _menu["sel"]:                    # chosen: black
            d.rounded_rectangle((x0 - 8, y - 3, x0 + colw - 22, y + z(39)), radius=8, fill=0)
            ink = 255
        elif i == here:                          # the place in use: a frame
            d.rounded_rectangle((x0 - 8, y - 3, x0 + colw - 22, y + z(39)), radius=8, outline=0, width=3)
        x = x0 + _cap(d, x0 + 2, y, str(i + 1), ink) + 16
        room = x0 + colw - 34 - x
        text = t(label)
        if d.textlength(text, font=F_LABEL) > room:
            text = t(label, first=True)
        d.text((x, y + 1), _fit(d, text, F_LABEL, room), font=F_LABEL, fill=ink)
    r, col = _menu_cell(len(MENU))               # how to choose, in the cells left: two
    if col < CTL_COLS:                           # lines when one is too narrow
        x0, y = M + 6 + col * colw, top + z(CTL_TOP) + r * z(CTL_ROW)
        room = W - M - x0
        how = t("menu.how")
        if len(_wrap_spans(d, how, F_FOOT, room)) > MENU_ROWS - r:
            how = t("menu.how", first=True)
        for a, b in _wrap_spans(d, how, F_FOOT, room)[:MENU_ROWS - r]:
            d.text((x0, y + z(4)), _fit(d, how[a:b].strip(), F_FOOT, room), font=F_FOOT, fill=0)
            y += z(CTL_ROW)


def _menu_change(change, buf, status, cur, what):
    """Change the menu (or open the box from it) and send only the rows that
    change, in one pass."""
    before = screen_image(buf, status, cur)
    change()
    after = screen_image(buf, status, cur)
    _refresh_changed(before, after, MODE_GC16 if _deep_pages else MODE_DU, what)


def open_menu(buf="", status=None, cur=None):
    """Tab: the menu; Help, if it is open, gives way to it."""
    _menu_change(lambda: (_controls.update(open=False), _menu.update(open=True, sel=menu_here())),
                 buf, status, cur, "menu open")


def close_menu(buf="", status=None, cur=None):
    _menu_change(lambda: _menu.update(open=False), buf, status, cur, "menu closed")


def menu_key(k, buf, cur, status):
    """A key while the menu is open. Returns (status, box text, cursor)."""
    if k in (MENU_KEY, "BACKSPACE"):
        close_menu(buf, status, cur)
    elif k in (WIN_KEY, CONTROLS_KEY):           # ⊞: Help, in its place
        return menu_choose(len(MENU) - 1, buf, cur, status)
    elif k == "ESC":                             # closes it, and home
        return escape(buf, cur, status) or (status, buf, cur)
    elif k in ("UP", "DOWN", "LEFT", "RIGHT"):
        step = {"UP": -1, "DOWN": 1, "LEFT": -MENU_ROWS, "RIGHT": MENU_ROWS}[k]
        old = _menu["sel"]
        if old is None:                          # none chosen yet: ↓ → the first, ↑ ← the last
            sel = 0 if k in ("DOWN", "RIGHT") else len(MENU) - 1
        else:
            sel = old + step if 0 <= old + step < len(MENU) else old
        if sel != old:
            _menu_change(lambda: _menu.update(sel=sel), buf, status, cur, "menu moved")
    elif k == "ENTER":
        if _menu["sel"] is not None:
            return menu_choose(_menu["sel"], buf, cur, status)
    elif len(k) == 1 and "1" <= k <= str(len(MENU)):
        return menu_choose(int(k) - 1, buf, cur, status)
    return status, buf, cur


def _own_text(buf):
    """The text typed in the box, unless it is a command of the screen it was
    typed on (a number, or /...), which would mean something else elsewhere,
    or what History was searched for (not carried to another screen)."""
    typed = buf.strip()
    return "" if typed.startswith("/") or typed.isdigit() or isinstance(view, HistoryList) else buf


def menu_choose(i, buf, cur, status):
    """Go where entry i says. Returns (status, box text, cursor)."""
    global view
    what = MENU[i][0]
    if what == "keys":                           # the keys box, in the menu's place
        _menu_change(lambda: (_menu.update(open=False), _controls.update(open=True)), buf, status, cur,
                     "controls open")
        return status, buf, cur
    _menu["open"] = False                        # the place is drawn whole, without it
    if what == "new":                            # the home screen: a new conversation,
        if isinstance(view, InfoView):           # the text typed stays in the box
            view, _info["back"] = _info["back"], None
        buf = new_conversation(_own_text(buf))
        return (DRAFT_BACK if buf else None), buf, len(buf)
    if what == "history":
        return go_history(buf), "", 0
    opener = {"library": open_library, "models": open_models, "settings": open_settings,
              "device": lambda stash: open_settings(stash, page="about")}[what]
    return go_place(opener, buf), "", 0


def go_history(buf):
    """Ctrl+H, or the menu: the History list. The text in the box is set
    aside (a list's own commands are not). Returns the status."""
    global view
    _hist["confirm"] = None
    if isinstance(view, InfoView):               # a page of facts closes underneath
        view, _info["back"] = _info["back"], None
    if isinstance(view, (ModelList, ModelUsbList)):   # so does Models; the text it set
        buf = leave_models()                     # aside goes along (its box holds
    elif isinstance(view, (LibraryList, ImportList)):   # commands, like History's)
        buf = leave_library()                    # and the Library
    stash = buf if not isinstance(view, (HistoryList, HistoryView, SettingsList)) else ""
    return show_history(draft=stash)             # the draft is set aside


def go_place(opener, buf):
    """The Library, Models or Settings, from the menu (or F4, F3, F5): the
    text in the box is set aside, unless it is a list's own command."""
    lists = (HistoryList, HistoryView, ModelList, ModelUsbList, LibraryList, ImportList, SettingsList)
    under = _info["back"] if isinstance(view, InfoView) else view
    return opener(stash="" if isinstance(under, lists) else buf)


def step_reply(delta, buf, cur):
    """← or → with the box empty, in a conversation: the previous or next reply,
    on its first page (before the first: the first page of this one). At the
    ends only the status says so."""
    v = view
    ex = v.ex + delta
    if not 0 <= ex < v.n:
        if delta < 0 and v.page > 0:
            v.go(v.ex, 0)
            return _show_place(buf, cur)
        update_input(buf, AT_LATEST if delta > 0 else AT_FIRST, cur=cur)
        return False
    v.go(ex, 0)
    return _show_place(buf, cur)


# Keys arrive as text from the TTY. Special keys are control characters or
# escape sequences; the pocket keyboard may have none of the optional ones
# (arrows, PgUp/PgDn, Esc, Ctrl), so every action also works with just
# ENTER, BACKSPACE and typed text.
# Ctrl+H (0x08) used to be a second Backspace. The device's console sends 0x7f
# for the Backspace key, so 0x08 is free for History; a keyboard whose
# Backspace sends 0x08 would open History instead (none does on the device).
# Tab (0x09) opens the menu; Ctrl+R (0x12) renames (the keyboard has no F keys).
_CTRL = {"\r": "ENTER", "\n": "ENTER", "\x7f": "BACKSPACE", "\x08": "HISTORY",
         "\x0e": "NEW", "\x17": "WORD_BACK", "\x15": "CLEAR", "\t": "MENU", "\x12": "RENAME"}
_CSI = {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT", "H": "HOME", "F": "END",
        "1~": "HOME", "7~": "HOME", "4~": "END", "8~": "END", "3~": "DEL",
        "5~": "PGUP", "6~": "PGDN",
        # function keys, xterm (ESC O P) and VT220 (ESC [ 11 ~) styles
        "P": "F1", "Q": "F2", "R": "F3", "S": "F4", "11~": "F1", "12~": "F2", "13~": "F3",
        "14~": "F4", "15~": "F5",
        # the ⊞ key, as CtrlWatch posts a tap of it; a PC terminal sends the
        # same for its Menu key (xterm)
        "29~": "WIN"}
_ESC_SEQ = re.compile(r"\x1b[\[O]([0-9;]*)([A-Za-z~^])")
# With Ctrl, a terminal over SSH (xterm) sends Home and End as ESC [ 1 ; 5 H
# and F, or ESC [ 1 ; 5 ~ and ESC [ 4 ; 5 ~ (5 = 1 + Ctrl), and rxvt as ESC [ 7 ^
# and ESC [ 8 ^. The device's own console sends the bytes of Home and End
# alone: there Ctrl is read from the keyboard itself (CtrlWatch, below).
# the Linux console sends F1..F5 as ESC [ [ A..E; before this they were read
# as ESC (clearing the box) followed by the letters "[[A" typed into it
_LINUX_FKEY = re.compile(r"\x1b\[\[([A-E])")
_LINUX_FKEYS = {"A": "F1", "B": "F2", "C": "F3", "D": "F4", "E": "F5"}


def keys(text):
    out, i = [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\x1b":
            m = _LINUX_FKEY.match(text, i)
            if m:
                if m.group(1) in _LINUX_FKEYS:
                    out.append(_LINUX_FKEYS[m.group(1)])
                i = m.end()
                continue
            m = _ESC_SEQ.match(text, i)
            if m:
                params, final = m.group(1).split(";"), m.group(2)
                code = (params[0] + "~") if final in "~^" else final
                mod = int(params[1]) - 1 if len(params) > 1 and params[1].isdigit() and params[1] != "0" else 0
                name = _CSI.get(code)
                if name in ("HOME", "END") and (mod & 4 or final == "^"):   # with Ctrl
                    name = "CTRL_" + name
                if name is not None and (final != "^" or name.startswith("CTRL_")):
                    out.append(name)
                i = m.end()
                continue
            out.append("ESC")
        elif ch in _CTRL:
            out.append(_CTRL[ch])
        elif ch.isprintable():
            out.append(ch)
        i += 1
    return out


class CtrlWatch:
    """Whether Ctrl was held when Home or End was pressed, read from the
    keyboard's own key events. The device's console keymap gives Ctrl+Home
    the same bytes as Home (it has no Ctrl entries for them), so Noah reads
    the key events beside the terminal, the way the power button is read:
    read only, the keyboard types exactly as before, and nothing in the system
    is changed. Each Home or End press is noted with whether Ctrl was down;
    the main loop takes the oldest note when the terminal's Home or End
    arrives. Only on the device's console (a terminal over SSH, and the
    tests, say Ctrl themselves); keyboards that come and go (Bluetooth) are
    looked for again every half second (RESCAN_S; it was 3 s, and a ⊞ tap
    right after the keyboard woke was missed, ⊞ with a letter read as Esc).
    The ⊞ key (2026-12-07). The console's keymap makes both ⊞ keys (125, 126)
    Alt, like the two Alt keys, so pressing one alone sends the terminal
    nothing. Here a tap of one alone (down, then up within TAP_S, with no
    other key held or pressed meanwhile) posts ESC [ 29 ~, which read_bytes
    gives the loop before the terminal's bytes and keys() reads as WIN (the
    menu). ⊞ held with another key is a combination, never a tap. The Menu
    key (127, VoidSymbol on the console) is taken the same way.
    Alt, or ⊞, held with a typing key makes the console send ESC and then the
    key (Meta): ⊞+A comes as ESC A. So each Esc press is noted too, and each
    typing key pressed with Alt held: the loop takes the oldest note when an
    ESC arrives, and an ESC noted as Alt's is not the Esc key (esc_prefix).
    With nothing watched, or no note, an ESC is the Esc key, as before."""
    CTRL_CODES = (29, 97)            # KEY_LEFTCTRL, KEY_RIGHTCTRL
    KEYS = {102: "HOME", 107: "END"}
    MENU_CODES = (125, 126, 127)     # KEY_LEFTMETA, KEY_RIGHTMETA (⊞), KEY_COMPOSE (the Menu key)
    ALT_CODES = (56, 100, 125, 126)  # Alt on the console: LEFTALT, RIGHTALT and the two ⊞
    TYPING = frozenset(range(1, 58)) - {29, 42, 54, 55, 56}   # Esc to Space, no modifiers: the keys
    MENU_SEQ = b"\x1b[29~"           # whose Alt form is Meta (ESC first); arrows, Home... are not
    TAP_S = 1.0                      # a ⊞ held longer is not a tap
    RESCAN_S = 0.5                   # a keyboard that woke (Bluetooth) is watched this soon
    WAIT_S = 0.08                    # how long a Home waits for its event to be read
    OLD_S = 30.0                     # a note older than this belongs to no key now

    def __init__(self):
        self.active = False
        self._lock = threading.Lock()
        self._notes: collections.deque = collections.deque(maxlen=64)
        self._down: set = set()          # (device, code) held down now
        self._tap = None                 # (device, code, when): a ⊞ down alone, not yet up
        self.posted, self._post_w = os.pipe()   # the bytes only the key events give
        os.set_blocking(self.posted, False)
        os.set_blocking(self._post_w, False)

    def note(self, dev, code, value):
        """One key event (EV_KEY): code, value 1 down, 2 repeat, 0 up."""
        tapped = False
        with self._lock:
            now = time.monotonic()
            if value == 1:
                alone = not self._down
                self._down.add((dev, code))
                self._tap = (dev, code, now) if code in self.MENU_CODES and alone else None
            elif value == 0:
                self._down.discard((dev, code))
                if self._tap is not None and self._tap[:2] == (dev, code):
                    tapped, self._tap = now - self._tap[2] <= self.TAP_S, None
            if value in (1, 2):
                held = {c for _, c in self._down}
                if code in self.KEYS:
                    self._notes.append((self.KEYS[code], bool(held & set(self.CTRL_CODES)), now))
                if code in self.TYPING and held & set(self.ALT_CODES):
                    self._notes.append(("ALT", False, now))      # its ESC comes first
                if code == 1:
                    self._notes.append(("ESC", False, now))
        if tapped:
            self._post(self.MENU_SEQ)
            print("[noah-ui] menu key tapped (key code %d)" % code, flush=True)

    def _take(self, names):
        """The oldest note of one of names, taken (waiting up to WAIT_S for its
        event to be read); None when none comes."""
        until = time.monotonic() + self.WAIT_S
        while True:
            with self._lock:
                now = time.monotonic()
                while self._notes and now - self._notes[0][2] > self.OLD_S:
                    self._notes.popleft()
                for i, note in enumerate(self._notes):
                    if note[0] in names:
                        del self._notes[i]
                        return note
            if time.monotonic() >= until:
                return None
            time.sleep(0.01)

    def held(self, name):
        """For a Home or End from the terminal: True when Ctrl was down as it
        was pressed. False when nothing is watched (or no note comes)."""
        if not self.active:
            return False
        note = self._take((name,))
        return bool(note and note[1])

    def esc_prefix(self):
        """For an ESC from the terminal: True when it is the one Alt or ⊞ held
        with a typing key sends first, not the Esc key. False when nothing is
        watched, or no note says so."""
        if not self.active:
            return False
        note = self._take(("ESC", "ALT"))
        return note is not None and note[0] == "ALT"

    def _post(self, seq):
        try:
            os.write(self._post_w, seq)
        except OSError:                  # (full: nobody reads them; the watcher never waits)
            pass

    def take(self):
        """The bytes posted (for read_bytes), all of them."""
        out = b""
        while True:
            try:
                chunk = os.read(self.posted, 64)
            except OSError:              # (none left: BlockingIOError)
                return out
            if not chunk:
                return out
            out += chunk

    def clear(self):
        """The keys waiting in the terminal were dropped: so are their notes."""
        with self._lock:
            self._notes.clear()

    @staticmethod
    def keyboards(listing=None):
        """The event devices of the keyboards (those the console reads), from
        /proc/bus/input/devices (or the listing given)."""
        out = []
        try:
            blocks = (listing if listing is not None else open("/proc/bus/input/devices").read()).split("\n\n")
        except OSError:
            return out
        for b in blocks:
            m = re.search(r"^H: Handlers=(.*)$", b, re.M)
            ev = re.search(r"\bevent(\d+)\b", m.group(1)) if m else None
            if ev and re.search(r"\bkbd\b", m.group(1)):
                out.append("/dev/input/event" + ev.group(1))
        return out

    def run(self):
        """The watching thread: never ends, never stops Noah."""
        fds: dict = {}
        scanned = 0.0
        while True:
            try:
                if time.monotonic() - scanned > self.RESCAN_S:
                    scanned = time.monotonic()
                    found = set(self.keyboards())
                    for path in [p for p in fds if p not in found]:
                        os.close(fds.pop(path))
                    for path in found - set(fds):
                        try:
                            fds[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                        except OSError:
                            pass
                    self.active = bool(fds)
                if not fds:
                    time.sleep(self.RESCAN_S)
                    continue
                r, _, _ = select.select(list(fds.values()), [], [], self.RESCAN_S)
                for path, fd in list(fds.items()):
                    if fd not in r:
                        continue
                    try:
                        data = os.read(fd, 24 * 64)
                    except OSError:              # the keyboard went away
                        os.close(fds.pop(path))
                        with self._lock:
                            self._down = {k for k in self._down if k[0] != path}
                            if self._tap is not None and self._tap[0] == path:
                                self._tap = None
                        self.active = bool(fds)
                        continue
                    for off in range(0, len(data) - 23, 24):
                        _, _, etype, code, value = struct.unpack_from("llHHi", data, off)
                        if etype == 1:           # EV_KEY
                            self.note(path, code, value)
            except Exception as e:
                print("[noah-ui] ctrl watcher error (continuing): %s" % type(e).__name__, flush=True)
                time.sleep(2.0)

    def start(self):
        """Watch, when Noah reads the device's own console."""
        try:
            on_console = re.fullmatch(r"/dev/tty\d+", os.ttyname(sys.stdin.fileno())) is not None
        except OSError:
            on_console = False
        if on_console:
            threading.Thread(target=self.run, daemon=True).start()
        return on_console


CTRL = CtrlWatch()


def read_text(decoder):
    """Keyboard text so far. The UTF-8 decoder is incremental, so an ë or ç
    split across two reads still arrives whole; an escape sequence split
    across reads is completed with a short extra read."""
    data = _whole_keys(read_bytes(0.3))
    return decoder.decode(data) if data else ""


def _whole_keys(data):
    """An escape sequence split across reads, completed with a short extra
    read (half of F1 must not count as Esc)."""
    if data and re.search(rb"\x1b(?:\[\[?|O)?[0-9;]*$", data):   # incl. "ESC [ [" (F-keys)
        data += read_bytes(0.05)
    return data


def _garbage(q, pending):
    """Mashed or held keys, not worth an LLM call. Any reply to Noah's
    question counts, even a single character ("5", "y")."""
    chars = q.lower().replace(" ", "")
    if len(chars) >= 3 and len(set(chars)) == 1:          # "jjjjjj"
        return True
    return not pending and len(chars) < 2


def main():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    attrs = termios.tcgetattr(fd)              # Ctrl+C / Ctrl+Z / Ctrl+\ arrive as
    attrs[3] &= ~termios.ISIG                  # plain keys (ignored), so a stray
    termios.tcsetattr(fd, termios.TCSANOW, attrs)   # Ctrl+C can no longer end Noah
    buf, cur = "", 0                           # the text box and its cursor
    try:
        threading.Thread(target=_power_button_thread, daemon=True).start()
        if CTRL.start():                       # Ctrl+Home / Ctrl+End on the console
            print("[noah-ui] key watcher on (Ctrl+Home, Ctrl+End, the ⊞ key, Esc)", flush=True)
        if EPD is None:                        # dead panel: the button still works
            _wait_for_panel()
        # After a power on there is no session to bring back, so the home screen
        # is drawn (about 5 s on this panel) while the model loads, with a status
        # that says so. Letters typed meanwhile wait in the terminal and appear
        # when Noah is ready. A restart in the same boot keeps the loading screen.
        early = not os.path.exists(SESSION_FILE) and not os.path.exists(SESSION_FILE + ".loading") \
            and not _resume_wanted() and not _history_wanted()   # (that is drawn instead)
        fresh = not os.path.exists(SESSION_FILE) and not os.path.exists(SESSION_FILE + ".loading")
        boot_done = threading.Event()
        early_drawn = [False]
        if early:
            _boot_model[0] = models.saved_model() or os.environ.get("NOAH_MODEL")
            bt = threading.Thread(target=_draw_early_home, args=(early_drawn,), daemon=True)
        else:
            show_boot()                        # calm loading screen (no input box)
            bt = threading.Thread(target=_boot_ticker, args=(boot_done,), daemon=True)
        bt.start()

        def stop_boot_ticker():
            boot_done.set()
            bt.join(timeout=25)                # a refresh can poll for up to 20s

        ok = _run_watching_power(warm_model,   # ~6s cold: input box must NOT be up
                                 before_off=stop_boot_ticker)   # yet; a long press
        stop_boot_ticker()                     # during warm-up still powers off
        _forget_library_choices()              # conversations pruned from History
        modelimport.cleanup_staging()          # an install cut off by a power loss
        restored = restore_session()           # after a crash/restart in this boot
        resumed = resume_last() if ok and fresh and restored is None else None
        failed_status = _startup_notice[0] or MODEL_FAILED
        if restored is not None:
            buf, cur = restored
            start_status = (_startup_notice[0] or SESSION_RESTORED) if ok else failed_status
            redraw(buf, start_status, cur)     # the conversation and the draft, crisp
            session_restored_ok()
        elif resumed is not None:              # Settings: start with the last conversation
            start_status = _startup_notice[0] or resumed
            redraw("", start_status, 0)
        elif ok and fresh and _history_wanted():   # Settings: start with the History list
            with _quiet():                     # (drawn once, crisp over the loading screen)
                start_status = show_history(_startup_notice[0])
            redraw("", start_status, 0)
        elif ok and early_drawn[0] and not _startup_notice[0] and models.current() == _boot_model[0]:
            start_status = None                # the home screen is up: only the status changes
            update_input("", None)
        elif ok:
            start_status = _startup_notice[0]
            flash_home(start_status)           # reveal the typing screen, crisp over the loader
        else:
            start_status = failed_status
            show_home("", failed_status)
        _boot_model[0] = None
        print("[noah-ui] READY", flush=True)
        READY.set()
        dirty, unshown = False, False          # unshown = letters typed but not drawn
        status = start_status                  # None = the screen's default prompt
        last_key = 0.0
        no_row = None                          # a number typed on the History list that has no row
        held_at: dict = {}                     # a key of HELD_KEYS (or BACKSPACE) -> when the batch where it
                                               # acted, or waited, was done (drawn)
        panel_errs = []                        # recent loop exceptions, for escalation
        fast_until = 0.0                       # typing burst: A2 + tighter cadence
        last_iter = _since_boot()
        last_used = last_iter                  # the last key or finished work, for sleep
        slept_at = None                        # an automatic sleep was asked for then
        decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        global _sleep_req, view
        while True:
          try:
            text = read_text(decoder)
            now = time.time()
            if _off_req[0]:
                _handle_off_request(_off_req[0])        # returns only if refused:
                status = OFF_FAILED                     # repaint over the off screen
                redraw(buf, status, cur)
                last_iter = _since_boot()
                continue
            if _sleep_req:
                _sleep_req = False
                draw_sleep_screen()            # the typed text and conversation stay
                last_iter = _since_boot()
                continue
            if _since_boot() - last_iter > 8.0:   # time jump = we just woke up
                print("[noah-ui] wake detected, redrawing the screen", flush=True)
                drain()
                redraw(buf, status, cur)       # deep GC16 rewrite: no sleep-screen ghosts
                text, dirty, unshown = "", False, False
                last_used, slept_at = _since_boot(), None
            elif slept_at is not None and (text or _since_boot() - slept_at > 30):
                print("[noah-ui] automatic sleep did not happen", flush=True)
                slept_at, status = None, SLEEP_FAILED    # the sleep screen must not stay up
                redraw(buf, status, cur)
                last_used = _since_boot()
                last_iter = last_used
            elif slept_at is None and _sleep_due(_since_boot() - last_used):
                dirty = unshown = False        # letters not drawn yet: they are on wake
                slept_at = _auto_sleep()       # None: refused, try again later
                if slept_at is None:
                    status = SLEEP_FAILED
                    redraw(buf, status, cur)
                last_used = last_iter = _since_boot()
                continue
            if text:
                fast_until = now + 60.0
                last_key = now
            box_was_empty = not buf                  # before this batch of keys
            held = set()                             # keys that acted, or waited (see HELD_S)
            for k in keys(text):
                if k in ("HOME", "END") and CTRL.held(k):   # the console's bytes do not say Ctrl
                    k = "CTRL_" + k
                if k == "ESC" and CTRL.esc_prefix():     # ⊞ or Alt held with a letter: its ESC
                    continue                             # is not the Esc key (the letter follows)
                before = buf                             # (the ⊞ key: one tap is one press, it
                if k in HELD_KEYS or (k == "BACKSPACE" and not buf):   # never repeats)
                    if k in held or now - held_at.get(k, 0.0) < HELD_S or (k == "BACKSPACE"
                                                                          and not box_was_empty):
                        held.add(k)                      # the key still held down: its
                        continue                         # repeats wait for a new press
                    held.add(k)
                if _menu["open"]:                        # the menu takes its keys; Ctrl+H and
                    if k in ("HISTORY", "NEW"):          # Ctrl+N go on (their place is drawn
                        _menu["open"] = False            # whole), a letter closes it and is
                    elif len(k) == 1 and not "1" <= k <= str(len(MENU)):   # typed
                        close_menu(buf, status, cur)
                    else:
                        status, buf, cur = menu_key(k, buf, cur, status)
                        before = buf
                        dirty = unshown = False
                        continue
                if k == "ENTER":
                    q = buf.strip()
                    if not q:                            # empty box:
                        if _hist["confirm"]:             # "delete it?" answered with
                            _hist["confirm"] = None      # nothing: keep it
                            status = HISTORY_KEPT
                            update_input("", status)
                        elif isinstance(view, SettingsList):
                            status, buf = settings_enter("")
                            cur = len(buf)
                        elif isinstance(view, HistoryList) and view.selected() is not None:
                            st = open_conversation(view.selected())   # open the highlight
                            if st:
                                status = st
                                update_input("", status)
                        elif isinstance(view, ModelList) and _models["confirm"]:
                            status = _remove_model(False)   # "remove it?" with nothing: keep
                        elif isinstance(view, ModelList) and view.selected() is not None:
                            status, buf = switch_model(view.selected())   # use the highlight
                            cur = len(buf)
                        elif isinstance(view, ModelUsbList) and _mimp["confirm"]:
                            status, buf = model_usb_enter("")   # nothing typed: no
                            cur = len(buf)
                        elif isinstance(view, ModelUsbList) and view.selected() is not None:
                            status, buf = _start_install(view.selected())
                            cur = len(buf)
                        elif isinstance(view, LibraryList) and _lib["confirm"]:
                            status = _confirm_yes("")    # "delete it?" with nothing: keep
                        elif isinstance(view, LibraryList) and view.selected() is not None:
                            status = show_library(_toggle(view.selected()), keep_page=True)
                        elif isinstance(view, ImportList) and view.selected() is not None:
                            status = show_import(import_files([view.selected()]))
                        else:
                            turn_page(+1, buf, cur)      # ENTER pages on
                        continue
                    if q.lower() in NEW_CMDS:
                        buf = new_conversation()
                        cur, status = len(buf), (DRAFT_BACK if buf else None)
                        dirty = unshown = False
                        continue
                    if isinstance(view, InfoView) and q.lower() in BACK_CMDS:   # /b: only the
                        status = close_info("", 0)       # page of facts closes, as with ESC
                        buf, cur = "", 0
                        dirty = unshown = False
                        continue
                    if isinstance(view, InfoView):       # ENTER acts on the screen
                        if q.lower() in HISTORY_CMDS + MODEL_CMDS + LIBRARY_CMDS + SETTINGS_CMDS:   # under it (a number
                            view, _info["back"] = _info["back"], None   # used to go to the
                        else:                            # model); the list is drawn next anyway
                            close_info(buf, cur)
                    if q.lower() in MODEL_CMDS:          # /m: the Models screen
                        status = open_models()
                        buf, cur = "", 0
                        dirty = unshown = False
                        continue
                    if q.lower() in LIBRARY_CMDS:        # /l: the Library
                        status = open_library()
                        buf, cur = "", 0
                        dirty = unshown = False
                        continue
                    if q.lower() in SETTINGS_CMDS:       # /s: Settings
                        status = open_settings()
                        buf, cur = "", 0
                        dirty = unshown = False
                        continue
                    if isinstance(view, SettingsList):   # its numbers and commands; nothing
                        if q.lower() in HISTORY_CMDS:    # typed here goes to the model
                            status, buf = show_history(), ""
                        else:
                            status, buf = settings_enter(q)
                        cur = len(buf)
                        dirty = unshown = False
                        continue
                    if isinstance(view, (LibraryList, ImportList)):   # its commands; nothing
                        if q.lower() in HISTORY_CMDS:    # typed here goes to the model
                            status = show_history(draft=leave_library())
                            buf = ""
                        else:
                            status, buf = library_enter(q)
                        cur = len(buf)
                        dirty = unshown = False
                        continue
                    if isinstance(view, (ModelList, ModelUsbList)):   # numbers, /b, /h, /u;
                        if q.lower() in HISTORY_CMDS:    # nothing typed here goes to the model
                            status = show_history(draft=leave_models())
                            buf = ""
                        else:
                            status, buf = models_enter(q)
                        cur = len(buf)
                        dirty = unshown = False
                        continue
                    if q.lower() in FIRST_CMDS + LATEST_CMDS and \
                            (view is None or isinstance(view, (View, HistoryView))):   # /top, /end: the start of the
                        jump(q.lower() in LATEST_CMDS, "", 0)   # conversation, the latest reply
                        buf, cur, status = "", 0, None
                        dirty = unshown = False
                        continue
                    handled, hstatus = history_enter(q)  # /h, numbers, /r, /d, /b
                    if handled:
                        buf = _hist.pop("give_back", "") or ""
                        cur, status = len(buf), hstatus
                        dirty = unshown = False
                        continue
                    undo = _hist.pop("undo", None)       # set when q continues a saved one
                    if _garbage(q, bool(CONV.pending())):
                        # mashed/held keys: don't burn an LLM call on garbage
                        undo_continue(undo)
                        print("[noah-ui] rejected garbage input: %s" % _private(q[:40]), flush=True)
                        buf, cur, dirty = "", 0, True
                        status = NOT_CAUGHT
                        continue
                    drain()
                    reply = send(q)
                    drain()                              # keys pressed while thinking
                    if reply is None:                    # nothing came back: keep the
                        undo_continue(undo)              # context as it was, and the
                        status, cur = FAILED, len(buf)   # text for a resend
                        update_input(buf, status, cur=cur)
                    else:
                        view = after_reply(q, reply)     # the whole conversation, on the new answer
                        if undo is not None:             # continued from History: the
                            park_draft()                 # draft set aside waits
                        if reply.failed:                 # only the safety warnings came
                            status = PARTIAL             # back: show them, keep the text
                        else:                            # the box empties, or gets the
                            buf = take_parked()          # parked draft back
                            cur, status = len(buf), (DRAFT_BACK if buf else None)
                        if reply.saved is False and not reply.failed:
                            status = NOT_SAVED           # shown, not only logged
                        redraw(buf, status, cur)         # one GC16 transition, deghosts too
                    dirty = unshown = False
                    break                                # the rest was typed blind
                elif k == "BACKSPACE":
                    if cur > 0:                          # the letter before the cursor
                        buf, cur = buf[:cur - 1] + buf[cur:], cur - 1
                        held.add(k)                      # (its repeats stop at the empty box)
                    elif buf:                            # (the cursor at the start)
                        pass
                    elif view is None or isinstance(view, View):
                        turn_page(-1, buf, cur)          # the conversation: the previous page
                    else:                                # anywhere else: one screen back
                        status, buf = back_from_screen(status)
                        cur = len(buf)
                elif k == "WORD_BACK":                   # Ctrl+W: delete the word
                    left = re.sub(r"(\w+\W*|\W+)$", "", buf[:cur])   # before the cursor
                    buf, cur = left + buf[cur:], len(left)
                elif k == "ESC":                         # home, from anywhere; a question is
                    done = escape(buf, cur, status)      # answered no; the text stays (escape())
                    if done is not None:
                        status, buf, cur = done
                        before = buf
                        dirty = unshown = False
                elif k == "CLEAR":                       # Ctrl+U: clear the box
                    buf, cur = "", 0
                elif k == "NEW":                         # Ctrl+N: the text typed stays
                    buf = new_conversation(_own_text(buf))
                    cur, status = len(buf), (DRAFT_BACK if buf else None)
                    before = buf
                    dirty = unshown = False
                elif k == "HISTORY":                     # Ctrl+H
                    status = go_history(buf)
                    buf, cur = "", 0
                    before = buf
                    dirty = unshown = False
                elif k == MENU_KEY:                      # Tab: the menu (with Help open: in
                    open_menu(buf, status, cur)          # its place)
                    dirty = unshown = False
                elif k in (WIN_KEY, CONTROLS_KEY):       # ⊞ (F1): Help; again: away
                    toggle_controls(buf, status, cur)
                    dirty = unshown = False
                elif k in ("F3", "F4", "F5"):            # another keyboard's F keys: Models,
                    status = go_place({"F3": open_models, "F4": open_library,   # the Library,
                                       "F5": open_settings}[k], buf)            # Settings
                    buf, cur = "", 0
                    before = buf
                    dirty = unshown = False
                elif k in ("RENAME", "F2"):              # Ctrl+R: rename, in History
                    text_, st = rename_prefill()
                    if text_:
                        buf, cur, status = text_, len(text_), None
                    else:
                        status = st
                        update_input(buf, status, cur=cur)
                elif k == "UP":                          # a list: the highlight;
                    if isinstance(view, (HistoryList, ModelList, ModelUsbList, LibraryList, ImportList, SettingsList)):
                        list_move(-1, buf, cur)
                    else:
                        turn_page(-1, buf, cur)
                elif k == "DOWN":
                    if isinstance(view, (HistoryList, ModelList, ModelUsbList, LibraryList, ImportList, SettingsList)):
                        list_move(+1, buf, cur)
                    else:
                        turn_page(+1, buf, cur)
                elif k == "PGUP":
                    turn_page(-1, buf, cur)
                elif k == "PGDN":
                    turn_page(+1, buf, cur)
                elif k in ("LEFT", "RIGHT") and not buf and isinstance(view, SettingsList):
                    status = settings_change(-1 if k == "LEFT" else 1)
                elif k in ("LEFT", "RIGHT") and not buf and isinstance(view, (View, HistoryView)):
                    step_reply(-1 if k == "LEFT" else 1, buf, cur)   # the previous, the next reply
                elif k in ("LEFT", "RIGHT") and not buf and (_full_page() or isinstance(view, HistoryList)):
                    turn_page(-1 if k == "LEFT" else 1, buf, cur)    # a list's pages
                elif k == "LEFT":
                    cur, dirty = max(0, cur - 1), True
                elif k == "RIGHT":
                    cur, dirty = min(len(buf), cur + 1), True
                elif k in ("CTRL_HOME", "CTRL_END") and isinstance(view, (View, HistoryView)):
                    jump(k == "CTRL_END", buf, cur)      # the start, the latest reply; the
                    status = None                        # text in the box stays as it is
                elif k in ("HOME", "END") and not buf and isinstance(view, (View, HistoryView)):
                    jump(k == "END", buf, cur)           # an empty box: the same (Home and
                    status = None                        # End move the cursor in a text)
                elif k in ("HOME", "CTRL_HOME"):         # (elsewhere Ctrl+Home is Home)
                    cur, dirty = 0, True
                elif k in ("END", "CTRL_END"):
                    cur, dirty = len(buf), True
                elif k == "DEL" and not buf and box_was_empty and isinstance(view, LibraryList) \
                        and view.selected() is not None and LIBRARY is not None:
                    status = ask_delete_library_row(view.selected())   # asks first
                elif k == "DEL" and not buf and box_was_empty and isinstance(view, ModelList) \
                        and view.selected() is not None:
                    status = ask_remove_model(view.selected())   # asks first
                elif k == "DEL":                         # History, empty box: delete
                    if not buf and box_was_empty and HISTORY is not None and \
                            isinstance(view, (HistoryList, HistoryView)):
                        st = ask_delete_selected()       # the conversation (asks first)
                        if st:
                            status = st
                            update_input("", status)
                    else:                                # else: the letter after the
                        buf = buf[:cur] + buf[cur + 1:]  # cursor, as always
                elif len(k) == 1:                        # printable incl. ç, ë
                    if len(buf) >= MAX_INPUT:
                        status, dirty = TOO_LONG, True
                        continue
                    buf, cur = buf[:cur] + k + buf[cur:], cur + 1
                    if k.isalnum():                      # word-at-a-time refresh:
                        unshown = True                   # letters buffer silently;
                        status = None                    # space, comma, dot, ?, ! or
                        continue                         # any punctuation draws
                if buf != before:                        # any edit draws, and clears
                    dirty, status = True, None           # an old error message
            if text:
                last_used = _since_boot()                # after the work a key started, too
            if not buf:
                no_row = None
            if buf != no_row and history_number_due(buf, now - last_key):   # a number on the
                st = history_jump(int(buf))              # History list: its row highlighted,
                if st is None:                           # the box empty again (digits never
                    dirty = dirty or not unshown         # drawn: nothing to wipe)
                    buf, cur, unshown = "", 0, False
                else:                                    # no such row: the number stays, with
                    status, no_row, dirty = st, buf, True   # the error (an Enter right after
                    unshown = False                      # must not open the highlighted one)
            if isinstance(view, HistoryList) and now - last_key > SEARCH_S:   # History: typing
                q = search_text(buf)                     # paused, the list narrows to the words
                if q is not None and history_search(q):  # (or opens up again, the box empty)
                    _draw_page(buf, cur, status=status, say=False)
                    dirty = unshown = False
            if unshown and not dirty and now - last_key > 0.8:
                dirty = True                             # typing paused: show the letters
            paused = now - last_key > 0.8
            if buf and not dirty and paused and _count_shown[0] != len(buf):
                dirty = True                             # paused: the count catches up
            fast = now < fast_until
            if dirty:                                   # draw immediately on trigger
                # While keys are coming the character count keeps its last value,
                # so a typing refresh stays a small sliver around the new word;
                # the count (far right) is updated in the refresh at the pause.
                update_input(buf, status, mode=(MODE_A2 if fast else MODE_DU), cur=cur,
                             count=None if paused else _count_shown[0])
                dirty = unshown = False
                assistant.prefetch(buf)                 # load what this message will
                                                        # need while it is still typed
            save_session(buf, cur)                      # RAM only, when it changed
            if held:                                    # timed from when its drawing is done:
                held_at.update(dict.fromkeys(held, time.time()))   # repeats queued meanwhile wait
            last_iter = _since_boot()                   # long draws/answers aren't a wake
          except (KeyboardInterrupt, KeyboardGone):
            raise
          except Exception as e:                        # a one-off panel glitch (HRDY
            if _off_req[0]:                             # timeout, SPI desync) must not
                _handle_off_request(_off_req[0])        # crash the UI; while shutting
            now = time.time()                           # down, finish the power-off instead
            panel_errs = [t for t in panel_errs if now - t < 120.0] + [now]
            if len(panel_errs) >= 3:                    # wedged panel: exit so systemd
                print("[noah-ui] repeated panel errors, exiting for a hard reset: %s" % e, flush=True)
                raise                                   # restarts us and EInk() re-inits with RST
            print("[noah-ui] loop error, recovering (%d/3): %s" % (len(panel_errs), e), flush=True)
            try:
                drain(); redraw(buf, status, cur)       # repaint the screen, keep going
                last_iter = _since_boot()               # repaint worked: not a wake
            except Exception:
                pass                                    # leave last_iter stale so the
            dirty = unshown = False                     # wake path retries the repaint
            time.sleep(0.5)                             # (and counts toward escalation)
    except KeyboardInterrupt:
        pass
    finally:
        try:                                         # a closed terminal cannot be
            termios.tcsetattr(fd, termios.TCSADRAIN, old)   # reset, and must not hide
        except termios.error:                        # the real exit reason
            pass
        print("[noah-ui] exit", flush=True)


apply_display()                      # the saved text size, spacing and refresh


if __name__ == "__main__":
    main()
