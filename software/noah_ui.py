#!/usr/bin/env python3
"""Noah device UI. Standalone e-ink + Bluetooth keyboard interface.

Runs on the console TTY at boot (noah-ui.service) or manually via
`sudo python3 noah_ui.py`. Noah holds a conversation: every screen has a
text box at the bottom, and a follow-up question from Noah stays pinned
right above it. Keys: type + ENTER = send. With the box empty, ENTER = next
page and BACKSPACE = previous page of a long answer (arrow and PgUp/PgDn
keys work too, if the keyboard has them). "/re" + ENTER (or Ctrl+N) = new
conversation. ESC = clear the box. Ctrl+C does nothing on the device (the
keyboard's signal keys are switched off, so a stray Ctrl+C cannot end Noah).
"""
import sys, os, re, json, time, select, termios, tty, signal, struct, threading, subprocess, codecs

sys.path.insert(0, "/home/aldo/.local/lib/python3.10/site-packages")
sys.path.insert(0, "/home/aldo")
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
import workspace                     # a conversation's model and knowledge, on resuming
from eink import W, H, MODE_DU, MODE_A2, MODE_GC16

EPD = assistant.EPD
if EPD is None:
    # No exit here: exiting killed the power-button watcher (logind ignores the
    # key), so a dead panel left no way to power off but pulling the plug, and
    # systemd restarted the whole pipeline forever. main() waits for the panel.
    print("[noah-ui] e-ink panel unavailable, check wiring/pinmux; the power "
          "button still works and the panel is retried every 30 s", flush=True)

FD = "/usr/share/fonts/truetype/dejavu/"
F_TITLE = ImageFont.truetype(FD + "DejaVuSans-Bold.ttf", 120)
F_SUB = ImageFont.truetype(FD + "DejaVuSans.ttf", 40)
F_IN = ImageFont.truetype(FD + "DejaVuSans.ttf", 40)
F_HINT = ImageFont.truetype(FD + "DejaVuSans.ttf", 30)
F_HEAD = ImageFont.truetype(FD + "DejaVuSans-Bold.ttf", 44)
F_BODY = ImageFont.truetype(FD + "DejaVuSans.ttf", 40)
F_ASK = ImageFont.truetype(FD + "DejaVuSans-Bold.ttf", 40)
F_LABEL = ImageFont.truetype(FD + "DejaVuSans-Bold.ttf", 30)
F_YOU = ImageFont.truetype(FD + "DejaVuSans.ttf", 32)
F_YOU_B = ImageFont.truetype(FD + "DejaVuSans-Bold.ttf", 32)
F_FOOT = ImageFont.truetype(FD + "DejaVuSans.ttf", 28)
# The status line under the box carries the errors ("No reply, text kept"),
# so it uses the 32 px size of the "You" line instead of the 30 px hint size
# (7.7 pt instead of 7.2 pt on this 300 dpi panel); errors are bold with a
# warning sign, so they never read like the everyday hints.
F_STATUS, F_STATUS_B = F_YOU, F_YOU_B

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
FOOT_Y = 1222
NEW_CMDS = ("/re", "/new")         # typed + ENTER: start a new conversation
# Conversation history (history.py): on by default, NOAH_HISTORY=0 turns it
# off. Every answered exchange is saved; after a reboot Noah starts fresh and
# the old conversations are on the History screen (/h).
HISTORY = history.open_default()
LIBRARY = library.open_default()     # PDF documents (library.py); None = off
CONV = assistant.Conversation(history=HISTORY, library=LIBRARY)
view = None                        # the reply on screen (View), None = home screen
HOME_SLOT = 1                      # static home screen parked in controller RAM.
                                   # RAM MAP (2026-08-29, probed): the IT8951 stores
                                   # every frame 8bpp = 0x281AC0 bytes, so its 8MB
                                   # SDRAM fits exactly TWO frames above imgbuf:
                                   # slot 0 = imgbuf (working frame), slot 1 = home.
                                   # There are NO other slots. Ever.
_partials = 0
_prev_strip = None                 # last input strip, for diff-region updates
_home_loaded = False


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


def _brand(d, im):
    """Noah wordmark + byline + site. Drawn identically on the home and
    sleep screens so wake transitions never repaint the heavy logo pixels."""
    if LOGO is not None:
        im.paste(LOGO, ((W - LOGO.width) // 2, 160))
    else:
        _center(d, "Noah", F_TITLE, 170)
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


HOME_FOOT = "ENTER  dërgo · send      Ctrl+H  /h  historia · history      F1  ndihma · help"
CHAT_FOOT = ("ENTER  dërgo · send      Ctrl+N  /re  bisedë e re · new      "
             "Ctrl+H  /h  historia · history      F1  ndihma · help")


def prompt_status():
    """The status line under the box when nothing else is going on: it says
    what the box is for right now."""
    if view is None:
        return "Shkruaj pyetjen dhe shtyp ENTER · Type your question and press ENTER"
    if isinstance(view, HistoryList):
        return HISTORY_LIST_HINT if view.rows else HISTORY_BACK_HINT
    if isinstance(view, HistoryView):
        return HISTORY_READ_HINT
    if view.qlines:
        return "Përgjigju pyetjes së Noah-ut · Reply to Noah's question"
    return "Vazhdo bisedën ose pyet diçka tjetër · Continue, or ask something else"


def home_image(buf="", status=None, cur=None):
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _brand(d, im)
    d.line((150, 440, W - 150, 440), fill=0, width=4)
    _center(d, "Asistent AI pa internet · Offline AI assistant", F_SUB, 480)
    _center(d, "Pyetmë çfarëdo dhe shtyp ENTER", F_SUB, 620)
    _center(d, "Ask me anything and press ENTER", F_SUB, 680)
    name = models.current() or _boot_model[0]    # never waits for ollama while drawing
    _center(d, "Modeli · Model:  %s          F3  /m  ndrysho · change"
            % (_short(name, 40) if name else "asnjë · none"), F_HINT, 770)
    strip = input_image(buf, status, cur)
    im.paste(Image.fromarray(strip), (0, INPUT_Y))
    d.text((M, H - 150), HOME_FOOT,
           font=F_HINT, fill=0)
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
    """Bold for an error: 32 px, or the 30 px label size when the bilingual
    message is too wide for 32, so it is never cut off."""
    if d.textlength("⚠ " + status, font=F_STATUS_B) <= W - 2 * M:
        return F_STATUS_B
    return F_LABEL


_count_shown = [0]                 # the character count last drawn


def input_image(buf, status=None, cur=None, cursor=True, count=None):
    """The input zone: a bordered text box with a cursor bar, 1..BOX_LINES
    lines tall as the text wraps; past that it scrolls to keep the cursor
    line in view (arrows mark hidden lines). The status line sits right
    under the box."""
    cur = len(buf) if cur is None else max(0, min(cur, len(buf)))
    im = Image.new("L", (W, INPUT_H), 255)
    d = ImageDraw.Draw(im)
    tx = M + 26
    spans = _wrap_spans(d, buf, F_IN, W - 2 * M - 52 - 40)   # room for cursor + arrows
    ci = max(i for i, (s, _) in enumerate(spans) if s <= cur)
    first = max(0, ci - BOX_LINES + 1)
    shown = spans[first:first + BOX_LINES]
    top = 8
    bottom = top + 2 * BOX_PAD + len(shown) * LINE
    d.rectangle((M, top, W - M, bottom), outline=0, width=4)
    y = top + BOX_PAD
    for i, (s, e) in enumerate(shown):
        d.text((tx, y + 2), buf[s:e], font=F_IN, fill=0)
        if cursor and first + i == ci:
            cx = tx + int(d.textlength(buf[s:cur], font=F_IN)) + 3
            d.rectangle((cx, y + 2, cx + 4, y + LINE - 8), fill=0)
        y += LINE
    if first > 0:                                         # text hidden above
        d.text((W - M - 46, top + BOX_PAD), "▲", font=F_HINT, fill=0)
    if first + BOX_LINES < len(spans):                    # ...or below the cursor
        d.text((W - M - 46, bottom - BOX_PAD - 34), "▼", font=F_HINT, fill=0)
    n = len(buf) if count is None else count     # (while typing fast the last
    _count_shown[0] = n if buf else 0            # drawn number stays: see main;
    if buf and n:                                # 0 = not shown yet)
        # character count, on the bottom
        count = "%d/%d" % (n, MAX_INPUT)          # border next to the line being
        cf = F_LABEL if n >= MAX_INPUT else F_HINT   # typed, so a typing
        cw = d.textlength(count, font=cf)        # refresh grows by a few rows only
        cx = W - M - 36 - cw
        d.rectangle((cx - 10, bottom - 18, cx + cw + 10, bottom + 18), fill=255)
        d.text((cx, bottom - 17), count, font=cf, fill=0)
    status = prompt_status() if status is None else status
    if status in ERRORS:
        font = status_font(d, status)
        d.text((M, bottom + 8), _fit(d, "⚠ " + status, font, W - 2 * M), font=font, fill=0)
    elif status:
        d.text((M, bottom + 8), _fit(d, status, F_STATUS, W - 2 * M), font=F_STATUS, fill=0)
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


class View:
    """A reply laid out for the screen: the user's message, the reply body
    split into pages, and Noah's follow-up question, pinned on every page
    directly above the text box."""

    def __init__(self, user, body, question=""):
        d = ImageDraw.Draw(Image.new("L", (8, 8)))
        body, question = _plain(body), _plain(question)
        self.user = " ".join(user.split())
        qmax = W - 2 * M - 36
        self.qlines = EPD._wrap(d, question, F_ASK, qmax) if question else []
        if len(self.qlines) > 5:                 # the band holds 5 lines: say that
            self.qlines = self.qlines[:5]        # the question goes on, instead of
            self.qlines[4] = _fit(d, self.qlines[4] + " …", F_ASK, qmax)   # cutting it silently
        self.band_h = (44 + len(self.qlines) * LINE) if self.qlines else 0
        bottom = INPUT_Y - 24 - (self.band_h + 24 if self.qlines else 0)
        per_page = max(1, (bottom - BODY_Y) // LINE)
        self.per_page = per_page
        lines = EPD._wrap(d, body, F_BODY, W - 2 * M) if body.strip() else []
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
        self.page = 0


def chat_image(buf="", status=None, cur=None):
    """The conversation screen for the current view."""
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    d.text((M, 52), "Noah", font=F_HEAD, fill=0)
    docs = len(CONV.active_docs()) if CONV.library is not None else 0
    if docs:                                     # documents this conversation searches
        d.text((M + 150, 64), ("·  1 dokument · document (F4)" if docs == 1 else
                               "·  %d dokumente · documents (F4)" % docs), font=F_HINT, fill=0)
    n = len(view.pages)
    if n > 1:
        pg = "faqja %d/%d · page %d/%d" % (view.page + 1, n, view.page + 1, n)
        d.text((W - M - d.textlength(pg, font=F_HINT), 64), pg, font=F_HINT, fill=0)
    d.line((M, 116, W - M, 116), fill=0, width=3)
    lab = "Ti · You:  "
    d.text((M, 136), lab, font=F_YOU_B, fill=0)
    lw = d.textlength(lab, font=F_YOU_B)
    d.text((M + lw, 136), _fit(d, view.user, F_YOU, W - 2 * M - lw), font=F_YOU, fill=0)
    y = BODY_Y
    for ln in view.pages[view.page]:
        d.text((M, y), ln, font=F_BODY, fill=0)
        y += LINE
    if view.page < n - 1:                        # the answer goes on: say so where
        cue = "vazhdon · continues  ▼  %d/%d" % (view.page + 1, n)   # reading stops
        d.text((W - M - d.textlength(cue, font=F_HINT),   # the header counter
                BODY_Y + view.per_page * LINE + 2), cue, font=F_HINT, fill=0)
    if view.qlines:
        by = INPUT_Y - 24 - view.band_h
        d.rectangle((M, by, M + 8, by + view.band_h), fill=0)     # accent bar
        d.text((M + 36, by), "Noah pyet · Noah asks", font=F_LABEL, fill=0)
        y = by + 44
        for ln in view.qlines:
            d.text((M + 36, y), ln, font=F_ASK, fill=0)
            y += LINE
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    d.text((M, FOOT_Y), CHAT_FOOT, font=F_FOOT, fill=0)
    if n > 1:
        d.text((M, FOOT_Y + 40), "Kutia bosh · Empty box:   ENTER  faqja tjetër · "
               "next page      BACKSPACE  faqja para · previous page", font=F_FOOT, fill=0)
    return _np(im)


def screen_image(buf="", status=None, cur=None):
    if view is None:
        return home_image(buf, status, cur)
    if isinstance(view, HistoryList):
        return history_list_image(buf, status, cur)
    if isinstance(view, HistoryView):
        return history_view_image(buf, status, cur)
    if isinstance(view, HelpView):
        return help_image(buf, status, cur)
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
    frame = screen_image(buf, status, cur)
    t = time.time()
    if deep:
        EPD._load(frame)
        h1 = (H // 2 + 3) // 4 * 4               # 4-row aligned halves (704/700)
        EPD._display(MODE_GC16, 0, 0, W, h1)
        EPD._display(MODE_GC16, 0, h1, W, H - h1)
        EPD.refreshes = 0
    else:
        EPD.show(frame, MODE_DU)
    print("[noah-ui] redraw %s %s (%.1fs)" % (_screen_name(),
          "GC16" if deep else "DU", time.time() - t), flush=True)
    _partials = 0
    _prev_strip = frame[INPUT_Y:INPUT_Y + INPUT_H].copy()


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
STARTING = "Po ngarkoj modelin… · Loading the model…"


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
    _center(d, "Po nis Noah…  ·  Starting Noah…", F_SUB, 500)
    _center(d, "Një çast…  ·  One moment…", F_SUB, 600)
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
            with EPD.lock:                       # hold across load+display so the
                EPD._load(strip, 0, BOOT_BAND_Y) # main thread cannot interleave
                EPD._display(MODE_DU, 0, BOOT_BAND_Y, W, BOOT_BAND_H)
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
    _center(d, "FIKUR  ·  POWERED OFF", F_SUB, 480)
    _center(d, "Shtyp butonin për ta ndezur", F_SUB, 620)
    _center(d, "Press the button to power on", F_SUB, 680)
    EPD._load(_np(im))
    h1 = (H // 2 + 3) // 4 * 4                   # 4-row aligned halves (704/700)
    EPD._display(MODE_GC16, 0, 0, W, h1)         # crisp: image persists for
    EPD._display(MODE_GC16, 0, h1, W, H - h1)    # days on the dead panel
    print("[noah-ui] off screen drawn", flush=True)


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
                        if held < 3.0:           # any release before the 3.0s
                            print("[noah-ui] button: suspend", flush=True)   # power-off = short press
                            subprocess.Popen([SYSTEMCTL, "suspend"])
            if pressed_at is not None and _since_boot() - pressed_at >= 3.0:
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
    # Brand block at the SAME position as the home screen: the heavy logo
    # pixels then never flip on wake, so the wake redraw has no saturated
    # ink to erase (kills the eroded-subtitle/ghost class).
    _brand(d, im)
    d.line((150, 440, W - 150, 440), fill=0, width=4)
    _center(d, "DUKE FJETUR  ·  SLEEPING", F_SUB, 480)
    _center(d, "Shtyp butonin për ta zgjuar", F_SUB, 620)
    _center(d, "Press the button to wake", F_SUB, 680)
    EPD.show(_np(im), MODE_DU)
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
        _home_np = home_image("", "gati · ready")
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
    strip = input_image(buf, status, cur, cursor, count)
    if _partials >= 12:                       # ghost management: the zone is the only
        EPD._load(strip, 0, INPUT_Y)          # area that takes partials, so a GC16
        EPD._display(MODE_GC16, 0, INPUT_Y, W, INPUT_H)   # pass over it is enough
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
        y0, y1 = _align16(int(rows[0]), int(rows[-1]) + 1, INPUT_H)
        if (x1 - x0) * (y1 - y0) < 0.6 * W * INPUT_H:   # small change: send sliver
            EPD._load(strip[y0:y1, x0:x1], x0, INPUT_Y + y0)
            EPD._display(mode, x0, INPUT_Y + y0, x1 - x0, y1 - y0)
            _partials += 1
            return
    EPD._load(strip, 0, INPUT_Y)
    EPD._display(mode, 0, INPUT_Y, W, INPUT_H)
    _partials += 1


class KeyboardGone(Exception):
    """The keyboard's terminal was closed or hung up."""


_eof_reads = [0]


def read_bytes(timeout):
    r, _, _ = select.select([sys.stdin], [], [], timeout)
    if not r:
        return b""
    try:
        data = os.read(sys.stdin.fileno(), 64)
    except OSError:
        data = b""
    if data:
        _eof_reads[0] = 0
        return data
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


THINKING = "Duke menduar… · Thinking…"
FAILED = "S'erdhi përgjigje, teksti u ruajt: ENTER = provo sërish · No reply, text kept: ENTER = retry"
PARTIAL = "Përgjigje e paplotë, teksti u ruajt: ENTER = provo · Incomplete, text kept: ENTER = retry"
OFF_FAILED = "Fikja dështoi, provo sërish · Power off failed, try again"
NOT_CAUGHT = "Nuk e kuptova, provo përsëri · I didn't catch that, try again"
TOO_LONG = "Teksti është shumë i gjatë · The text is too long"
MODEL_FAILED = "Modeli s'u ngarkua · The model didn't load"
ERRORS = {FAILED, PARTIAL, OFF_FAILED, NOT_CAUGHT, TOO_LONG, MODEL_FAILED}
# shown at once (a small strip refresh) while a slow full repaint runs: a page
# turn takes about 4 s on the panel and a new conversation about 5.5 s, and
# until now the screen did not change at all in that time
OPENING_PAGE = "Po hap faqen… · Opening the page…"
STARTING_NEW = "Po nis bisedë të re… · Starting a new conversation…"


def send(text):
    """Send one message in the conversation. The box keeps showing the text
    (no cursor) with a live elapsed-seconds status. Returns the Reply, or
    None when Noah gave no reply."""
    update_input(text, THINKING, cursor=False)
    print("[noah-ui] Q: %s" % _private(text), flush=True)
    t0 = time.time()
    done = threading.Event()

    def ticker():                                # live elapsed-seconds status
        while not done.wait(6.0):
            try:
                with EPD.lock:                   # hold across load+display so the
                    update_input(text, "%s  %ds" % (THINKING, time.time() - t0),
                                 cursor=False)   # main thread cannot interleave
            except Exception:
                return

    def stop_ticker():
        done.set()
        th.join(timeout=25)                      # a refresh can poll for up to 20s

    th = threading.Thread(target=ticker, daemon=True)
    th.start()
    try:                                         # the answer runs in a worker, so a
        reply = _run_watching_power(             # long press still powers off now
            lambda: assistant.converse(text, CONV), before_off=stop_ticker)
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
    ~4s (load + display); the old dual-slot preload SILENTLY CORRUPTED
    overlapping frames and must never come back at this RAM size."""
    if view is None or len(view.pages) < 2:
        return False
    idx = view.page + delta
    if not 0 <= idx < len(view.pages):
        update_input(buf, "Kjo është faqja e fundit · This is the last page" if delta > 0
                     else "Kjo është faqja e parë · This is the first page", cur=cur)
        return False
    view.page = idx
    update_input(buf, OPENING_PAGE, cur=cur)    # instant sign the key was taken
    redraw(buf, None, cur, deep=False)
    drain()                                      # a held key must not skip pages
    return True


def new_conversation():
    """Start a new conversation. Returns the text for the box: a draft set
    aside in History comes back in the new conversation (else "")."""
    global view
    update_input("", STARTING_NEW, cursor=False)   # instant sign, the repaint is slow
    CONV.reset()
    if isinstance(view, (ModelList, ModelUsbList)):   # its set-aside text comes back too
        _hist["parked"] = " ".join(t for t in (_hist["parked"], leave_models()) if t)[:MAX_INPUT]
    if isinstance(view, (LibraryList, ImportList)):
        _hist["parked"] = " ".join(t for t in (_hist["parked"], leave_library()) if t)[:MAX_INPUT]
    park_draft()
    draft = take_parked()
    _hist.update(back=None, confirm=None, sel=None)
    view = None
    print("[noah-ui] new conversation", flush=True)
    redraw(draft, DRAFT_BACK if draft else "Bisedë e re · New conversation", len(draft), deep=True)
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
LIST_Y = 140                       # first row of the list
ROW_H = 62                         # one conversation per row
ROWS_PER_PAGE = (INPUT_Y - 24 - LIST_Y) // ROW_H
LABEL_H = 44                       # a "Ti · You" / "Noah" label line in a conversation
GAP_H = 24                         # space between two exchanges
OLD_CLOCK = 1_700_000_000          # before Nov 2023: the clock was never set

HISTORY_OPENING = "Po hap historinë… · Opening history…"
CONV_OPENING = "Po hap bisedën… · Opening the conversation…"
HISTORY_LIST_HINT = "Shkruaj numrin dhe ENTER për ta hapur · Type a number and ENTER to open it"
HISTORY_BACK_HINT = "ESC ose /b + ENTER për t'u kthyer · ESC or /b + ENTER to go back"
HISTORY_READ_HINT = "Shkruaj për ta vazhduar këtë bisedë · Type to continue this conversation"
HISTORY_RENAMED = "U riemërtua · Renamed"
HISTORY_DELETED = "U fshi · Deleted"
HISTORY_KEPT = "Nuk u fshi · Not deleted"
HISTORY_NO_NUMBER = "Nuk ka bisedë me këtë numër · No conversation with that number"
HISTORY_NEED_TITLE = "Shkruaj emrin pas numrit · Type the new name after the number"
HISTORY_NEED_NAME = "Shkruaj emrin pas /r · Type the new name after /r"
HISTORY_GONE = "Kjo bisedë nuk ekziston më · This conversation no longer exists"
HISTORY_ERROR = "Historia nuk u lexua · History could not be read"
HISTORY_OFF_ERR = "Historia është e fikur · History is switched off"
NOT_SAVED = "Nuk u ruajt në histori · Not saved to history"
DRAFT_BACK = "Teksti i padërguar u rikthye · Your unsent text is back"
ERRORS.update({HISTORY_NO_NUMBER, HISTORY_NEED_TITLE, HISTORY_NEED_NAME, HISTORY_GONE,
               HISTORY_ERROR, HISTORY_OFF_ERR, NOT_SAVED})
ALL = object()                     # "/d all" waiting for its confirmation
ALL_WORDS = ("all", "gjitha", "të gjitha", "te gjitha")
CONFIRM_ALL = "Ta fshij krejt historinë? po + ENTER · Delete ALL history? yes + ENTER"
HISTORY_ALL_DELETED = "Historia u fshi e gjitha · All history deleted"
ERRORS.add(CONFIRM_ALL)
_hist = {"sel": None,              # the highlighted row, kept while reading it
         "draft": "",              # the box's text when History was opened
         "back": None,             # the screen to return to from the list
         "confirm": None,          # conversation id waiting for "po / yes"
         "parked": ""}             # that draft, after leaving History another way


def park_draft():
    """History was left without Back (another conversation continued, or a
    new one started): the draft set aside when it opened is kept, to come
    back the next time the box is empty, instead of being dropped."""
    _hist["parked"] = " ".join(t for t in (_hist["parked"], _hist["draft"]) if t)[:MAX_INPUT]
    _hist["draft"] = ""


def take_parked():
    text, _hist["parked"] = _hist["parked"], ""
    return text


def _when(ts):
    """A date for the list, or "" when the clock was clearly never set."""
    if not ts or ts < OLD_CLOCK:
        return ""
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def confirm_text(title):
    d = ImageDraw.Draw(Image.new("L", (8, 8)))
    t = _fit(d, title, F_STATUS_B, 520)
    text = "Ta fshij «%s»? po + ENTER · Delete it? yes + ENTER" % t
    ERRORS.add(text)                     # drawn bold with the warning sign
    return text


class HistoryList:
    """The saved conversations, newest first, ROWS_PER_PAGE per page and
    numbered across pages (the number is what the user types)."""
    qlines = ()
    row_h, per_page = ROW_H, ROWS_PER_PAGE

    def __init__(self, rows, current_id=None, off=False):
        self.rows, self.current_id, self.off = list(rows), current_id, off
        n = ROWS_PER_PAGE
        self.pages = [self.rows[i:i + n] for i in range(0, len(self.rows), n)] or [[]]
        self.page = 0
        self.sel = None              # highlighted row (index into rows), set by the
                                     # arrow keys; None until then, so ENTER on an
                                     # empty box keeps turning pages without arrows

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None


class HistoryView:
    """One saved conversation laid out for reading: a label line before each
    message, the replies as they were shown, Noah's questions in bold,
    paginated to the body area."""
    qlines = ()

    def __init__(self, info, messages):
        self.info, self.id = info, info.id
        self.models = list(dict.fromkeys(m.model for m in messages
                                         if m.role == "assistant" and m.model))
        self.knowledge = ""                      # its collections and documents
        if LIBRARY is not None:
            try:
                choice = LIBRARY.conversation_choice(info.id)
                if choice:
                    names = {c.id: c.name for c in LIBRARY.collections()}
                    parts = ["▣ " + names[c] for c in sorted(choice[1]) if c in names]
                    if choice[0]:
                        parts.append("%d dok. · docs" % len(choice[0]))
                    self.knowledge = "  ".join(parts)
            except Exception as e:
                print("[noah-ui] knowledge not read: %s" % type(e).__name__, flush=True)
        d = ImageDraw.Draw(Image.new("L", (8, 8)))
        items = []                       # (text, font, height); font None = gap
        for m in messages:
            if m.role == "user":
                if items:
                    items.append(("", None, GAP_H))
                items.append(("Ti · You", F_YOU_B, LABEL_H))
                body, font = _plain(m.text), F_BODY
            else:
                items.append(("Noah", F_YOU_B, LABEL_H))
                body, font = _plain(m.text), F_BODY
            for ln in EPD._wrap(d, body, font, W - 2 * M) if body.strip() else []:
                items.append((ln, font, LINE))
            if m.role == "assistant" and m.question:
                for ln in EPD._wrap(d, _plain(m.question), F_ASK, W - 2 * M):
                    items.append((ln, F_ASK, LINE))
        room = INPUT_Y - 24 - BODY_Y
        self.pages, cur, used = [], [], 0
        for i, it in enumerate(items):
            need = it[2]
            if it[1] is F_YOU_B and i + 1 < len(items):
                need += items[i + 1][2]          # never a label alone at a page end
            if cur and used + need > room:
                self.pages.append(cur)
                cur, used = [], 0
            if not cur and it[1] is None:        # no page starts with a gap
                continue
            cur.append(it)
            used += it[2]
        if cur or not self.pages:
            self.pages.append(cur)
        self.page = 0


def _history_header(d, title, n, page):
    if n > 1:
        pg = "faqja %d/%d · page %d/%d" % (page + 1, n, page + 1, n)
        pw = d.textlength(pg, font=F_HINT)
        d.text((W - M - pw, 64), pg, font=F_HINT, fill=0)
    else:
        pw = 0
    d.text((M, 52), _fit(d, title, F_HEAD, W - 2 * M - pw - 40), font=F_HEAD, fill=0)
    d.line((M, 116, W - M, 116), fill=0, width=3)


HISTORY_FOOT_LIST = ("Numri + ENTER  hap · open      /r N emri  riemërto · rename      "
                     "/d N  fshi · delete      /d all  të gjitha · all")
HISTORY_FOOT_READ = ("Shkruaj + ENTER  vazhdo · continue          /r emri  riemërto · rename"
                     "          /d  fshi · delete")
HISTORY_FOOT_2 = ("/re  bisedë e re · new      ESC ose /b  kthehu · back      "
                  "Kutia bosh · Empty box:  ENTER / BACKSPACE  faqet · pages")


def _history_footer(d, first):
    d.text((M, FOOT_Y), first, font=F_FOOT, fill=0)
    d.text((M, FOOT_Y + 40), HISTORY_FOOT_2, font=F_FOOT, fill=0)


def history_list_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, "Historia · History", len(v.pages), v.page)
    if v.off:
        _center(d, "Historia është e fikur", F_SUB, 400)
        _center(d, "History is switched off", F_SUB, 460)
    elif not v.rows:
        _center(d, "Ende s'ka biseda të ruajtura", F_SUB, 380)
        _center(d, "No saved conversations yet", F_SUB, 440)
        _center(d, "Bisedat ruhen vetë · Conversations are saved on their own", F_HINT, 540)
    else:
        first = v.page * ROWS_PER_PAGE
        for i, row in enumerate(v.pages[v.page]):
            y = LIST_Y + i * ROW_H
            num = "%d" % (first + i + 1)
            d.text((M + 70 - d.textlength(num, font=F_ASK), y), num, font=F_ASK, fill=0)
            when = _when(row.updated_at)
            ww = d.textlength(when, font=F_HINT)
            if when:
                d.text((W - M - ww, y + 8), when, font=F_HINT, fill=0)
            if v.sel == first + i:               # the highlight: a thick outline and
                d.rectangle((M - 14, y - 8, W - M + 14, y + ROW_H - 10), outline=0, width=4)
                d.text((M - 62, y), "▶", font=F_ASK, fill=0)  # pointer in the margin
            current = row.id == v.current_id     # the conversation still in progress
            font = F_ASK if current else F_BODY
            title = ("● " if current else "") + row.title
            d.text((M + 100, y), _fit(d, title, font, W - M - ww - 40 - (M + 100)),
                   font=font, fill=0)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    _history_footer(d, HISTORY_FOOT_LIST)
    return _np(im)


def history_view_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, v.info.title, len(v.pages), v.page)
    asked = v.info.message_count // 2
    meta = "%s%d pyetje · %s" % (_when(v.info.updated_at) + "   " if _when(v.info.updated_at) else "",
                                 asked, "1 question" if asked == 1 else "%d questions" % asked)
    if v.models:                                 # which model answered (v2 files on)
        meta += "   ·   " + ", ".join(v.models)
    if v.knowledge:                              # what it searched (2026-11-03)
        meta += "   ·   " + v.knowledge
    d.text((M, 136), _fit(d, meta, F_YOU, W - 2 * M), font=F_YOU, fill=0)
    y = BODY_Y
    for text, font, h in v.pages[v.page]:
        if font is not None:
            d.text((M, y + (4 if font is F_YOU_B else 0)), text, font=font, fill=0)
        y += h
    if v.page < len(v.pages) - 1:
        cue = "vazhdon · continues  ▼  %d/%d" % (v.page + 1, len(v.pages))
        d.text((W - M - d.textlength(cue, font=F_HINT), INPUT_Y - 24 - 36), cue,
               font=F_HINT, fill=0)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    _history_footer(d, HISTORY_FOOT_READ)
    return _np(im)


def redraw_band(y0, y1):
    """Refresh only rows y0..y1 of the current screen (one DU pass): for a
    change confined to one place, like a renamed title."""
    frame = screen_image("", None, None)
    y0, y1 = max(0, y0 // 4 * 4), min(H, (y1 + 3) // 4 * 4)
    EPD._load(frame[y0:y1], 0, y0)
    EPD._display(MODE_DU, 0, y0, W, y1 - y0)


def show_history(status=None, keep_sel=False, draft=None):
    """The History list, newest first, on the first page (or, coming back
    from a conversation, on the highlighted row). draft = the text in the box
    when History was opened: set aside, and back in the box on the way out."""
    global view
    if not isinstance(view, (HistoryList, HistoryView, HelpView)):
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
    view = HistoryList(rows, CONV.history_id, off=off)
    if keep_sel and _hist.get("sel") is not None and rows:
        view.sel = min(_hist["sel"], len(rows) - 1)
        view.page = view.sel // ROWS_PER_PAGE
    else:
        _hist["sel"] = None
    redraw("", status, deep=False)
    return status


def open_conversation(row):
    """Show a saved conversation to read. Returns an error status, or None."""
    global view
    try:
        info = HISTORY.get(row.id)
        msgs = HISTORY.messages(row.id) if info else []
    except Exception as e:
        print("[noah-ui] history read failed: %s" % e, flush=True)
        return HISTORY_ERROR
    if info is None:
        return HISTORY_GONE
    update_input("", CONV_OPENING, cursor=False)
    _hist["offer"] = None
    view = HistoryView(info, msgs)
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
            return _rename(row.id, parts[1], view.rows.index(row) % ROWS_PER_PAGE
                           if view.rows.index(row) // ROWS_PER_PAGE == view.page else None)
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
        view.rows = [HISTORY.get(r.id) or r if r.id == cid else r for r in view.rows]
        page = view.page
        n = ROWS_PER_PAGE
        view.pages = [view.rows[i:i + n] for i in range(0, len(view.rows), n)] or [[]]
        view.page = page
        if row_on_page is not None:
            y = LIST_Y + row_on_page * ROW_H
            redraw_band(y, y + ROW_H)
    else:
        view.info = HISTORY.get(cid) or view.info
        redraw_band(40, 120)
    return _status_only(HISTORY_RENAMED)


# ---- keyboard shortcuts (2026-11-02) ---------------------------------------
# Every shortcut has a typed equivalent, because the pocket keyboard may have
# no arrows, F-keys or Ctrl. They are context sensitive:
#   Ctrl+H  History (anywhere)              F1  Help (anywhere, again = close)
#   Up/Down list: move the highlight, else: answer pages
#   ENTER   list with a highlight, empty box: open it; otherwise as before
#   Delete  History with an empty box: delete (asks first); else the letter
#   F2      History: put "/r ..." with the current name in the box to edit
#   Esc     cancel a pending delete > close Help > clear the box > back
HELP_ROWS = [
    ("Kudo · Everywhere", [
        ("ENTER", "Dërgo · Send"),
        ("↑ ↓   PgUp PgDn", "Faqet · Answer pages (also ENTER / BACKSPACE, empty box)"),
        ("← →   Home End", "Lëviz kursorin · Move the cursor"),
        ("Delete   Ctrl+W", "Fshi shkronjën / fjalën · Delete the letter / the word"),
        ("Esc   Ctrl+U", "Pastro kutinë · Clear the box"),
        ("Ctrl+N   /re", "Bisedë e re · New conversation"),
        ("Ctrl+H   /h", "Historia · History"),
        ("F3   /m", "Modelet · Models: which AI model answers (/u: from USB)"),
        ("F4   /l", "Biblioteka · Library: your PDF documents"),
        ("F1", "Ndihma · This help (F1 or Esc closes it)"),
    ]),
    ("Në Histori · In History", [
        ("↑ ↓", "Zgjidh një bisedë · Choose a conversation"),
        ("ENTER   N + ENTER", "Hape · Open it"),
        ("F2   /r N emri", "Riemërtoje · Rename it"),
        ("Delete   /d N", "Fshije, pyet më parë · Delete it, asks first"),
        ("/d all", "Fshi të gjitha · Delete all"),
        ("Esc   /b", "Kthehu · Back"),
        ("Shkruaj · Type", "Në një bisedë të hapur: vazhdoje · In an open one: continue it"),
    ]),
    ("Butoni · Power button", [
        ("Shtyp · Press", "Fle · Sleep"),
        ("Mbaj 3 s · Hold 3 s", "Fik · Power off"),
    ]),
]
HELP_KEY_W = 420                   # the key column
HELP_ROW_H = 46


class HelpView:
    """The controls, two pages: everywhere, then History and the power
    button. Opens on the page for the screen it was called from."""
    qlines = ()

    def __init__(self, in_history=False):
        self.pages = [HELP_ROWS[:1], HELP_ROWS[1:]]
        self.page = 1 if in_history else 0


def help_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, "Ndihma · Help", len(v.pages), v.page)
    y = LIST_Y
    for title, rows in v.pages[v.page]:
        d.text((M, y), title, font=F_LABEL, fill=0)
        y += 50
        for k, desc in rows:
            d.text((M, y), k, font=F_YOU_B, fill=0)
            d.text((M + HELP_KEY_W, y), _fit(d, desc, F_YOU, W - 2 * M - HELP_KEY_W), font=F_YOU, fill=0)
            y += HELP_ROW_H
        y += 22
    if v.page < len(v.pages) - 1:
        cue = "vazhdon · continues  ▼  %d/%d" % (v.page + 1, len(v.pages))
        d.text((W - M - d.textlength(cue, font=F_HINT), INPUT_Y - 24 - 36), cue, font=F_HINT, fill=0)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    d.text((M, FOOT_Y), "F1 ose Esc  mbyll · close          Kutia bosh · Empty box:  ENTER / BACKSPACE  "
           "faqet · pages", font=F_FOOT, fill=0)
    return _np(im)


HELP_STATUS = "Esc ose F1 mbyll ndihmën · Esc or F1 closes help"
F2_WHERE = "F2 riemërton në Histori (Ctrl+H) · F2 renames in History (Ctrl+H)"
CHOOSE_FIRST = "Zgjidh me ↑ ↓ ose shkruaj /r N emri · Choose with ↑ ↓, or type /r N name"
SESSION_RESTORED = "Biseda u rikthye · Conversation restored"
_help = {"back": None}             # the screen under Help


def show_help(buf="", cur=None):
    """F1: the controls, on the page for where you are. Again: close."""
    global view
    if isinstance(view, HelpView):
        return close_help(buf, cur)
    _help["back"] = view
    view = HelpView(in_history=isinstance(view, (HistoryList, HistoryView)))
    redraw(buf, HELP_STATUS, cur, deep=False)
    return HELP_STATUS


def close_help(buf="", cur=None):
    global view
    view, _help["back"] = _help["back"], None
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
    if old is None:                             # first press: start on this page
        new = first if delta > 0 else first + on_page - 1
    else:
        new = max(0, min(len(v.rows) - 1, old + delta))
        if new == old:
            return
    v.sel = new
    if isinstance(v, HistoryList):
        _hist["sel"] = new
    if new // v.per_page != v.page:
        v.page = new // v.per_page
        update_input(buf, OPENING_PAGE, cur=cur)
        redraw(buf, None, cur, deep=False)
        return
    rows = [i - first for i in (old, new) if i is not None]
    y0 = LIST_Y + min(rows) * v.row_h - 12
    y1 = LIST_Y + (max(rows) + 1) * v.row_h
    redraw_band(y0, y1)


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
MODEL_ROW_H = 96                   # a model's name, then its details under it
MODEL_ROWS = (INPUT_Y - 24 - LIST_Y) // MODEL_ROW_H
MODEL_NAME_CHARS = 18              # a name inside a status line
MODELS_OPENING = "Po hap modelet… · Opening models…"
MODELS_HINT = "Shkruaj numrin dhe ENTER për ta përdorur · Type a number and ENTER to use it"
MODELS_NONE = "Asnjë model për bisedë · No chat model installed"
MODELS_OFFLINE = "Ollama nuk përgjigjet · Ollama is not answering"
MODEL_NO_NUMBER = "Nuk ka model me këtë numër · No model with that number"
ERRORS.update({MODELS_NONE, MODELS_OFFLINE, MODEL_NO_NUMBER})
MODELS_FOOT = ("Numri + ENTER  përdore · use      ↑ ↓ + ENTER  zgjidh · choose      "
               "/u  nga USB · from USB")
MODELS_FOOT_2 = ("ESC ose /b  kthehu · back      "
                 "Ndërrimi nis bisedë të re · A switch starts a new conversation")
_models = {"draft": "", "back": None}


def _short(name, n=MODEL_NAME_CHARS):
    name = name or ""
    return name if len(name) <= n else name[:n - 1] + "…"


def model_status(kind, name="", other=""):
    """The status line for a model event. name is the model it is about
    (at start: the one now in use; other, the saved one, shows on the
    Models screen, two names did not fit the line)."""
    a, c = _short(name), _short(name, 14)         # a startup notice is longer: shorter names
    text = {
        "loading": "Po ngarkoj %s… · Loading %s…" % (a, a),
        "using": "Tani po përdor %s · Now using %s" % (a, a),
        "same": "%s është në përdorim · %s is already in use" % (a, a),
        "not-chat": "%s s'bën për bisedë · %s can't chat" % (a, a),
        "gone": "%s nuk është më i instaluar · %s is no longer installed" % (a, a),
        "memory": "S'ka memorie për %s · Not enough memory for %s" % (a, a),
        "timeout": "%s s'u ngarkua në kohë · %s took too long to load" % (a, a),
        "error": "%s s'u ngarkua · %s didn't load" % (a, a),
        "offline": MODELS_OFFLINE,
        "resume-offer": "%s mungon · is missing.  ENTER: %s  ·  ESC: jo · no" % (c, _short(other, 14)),
        "resume-none": "%s mungon, s'ka tjetër · is missing, no other model" % c,
        "resume-offer-load": "%s s'u ngarkua · didn't load.  ENTER: %s  ·  ESC: jo · no"
                             % (c, _short(other, 14)),
        "startup-gone": "Modeli i ruajtur mungon, tani %s · Saved model is gone, now %s" % (c, c),
        "startup-fallback": "Modeli s'u ngarkua, tani %s · Saved model didn't load, now %s" % (c, c),
    }[kind]
    if kind not in ("loading", "using", "same"):
        ERRORS.add(text)                         # drawn bold with the warning sign
    return text


RESUME_CANCELLED = "Nuk u vazhdua · Not continued"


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


def model_details(m):
    """The line under a model's name: what ollama says about it."""
    parts = [x for x in (m.family, m.parameter_size, m.quantization) if x]
    if m.chat is not False:
        parts.append("%d tokens" % m.num_ctx)
    if m.chat is False:
        parts.append("vetëm kërkim · search only" if m.why_not == "embedding"
                     else "s'bën për bisedë · can't chat")
    elif m.extra.get("tight"):
        parts.append("mund të mos nxërë · may not fit")
    if m.loaded:
        parts.append("në memorie · loaded")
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
        self.sel = None

    def number(self, k):
        return self.rows[k - 1] if 1 <= k <= len(self.rows) else None

    def selected(self):
        return self.rows[self.sel] if self.sel is not None and self.sel < len(self.rows) else None


def models_list_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, "Modelet · Models", len(v.pages), v.page)
    if v.offline:
        _center(d, "Ollama nuk përgjigjet", F_SUB, 380)
        _center(d, "Ollama is not answering", F_SUB, 440)
    elif not v.rows:
        _center(d, "Asnjë model i instaluar", F_SUB, 380)
        _center(d, "No models installed", F_SUB, 440)
    else:
        first = v.page * v.per_page
        for i, m in enumerate(v.pages[v.page]):
            y = LIST_Y + i * v.row_h
            ink = 0 if m.chat is not False else 110          # a search model is grey
            num = "%d" % (first + i + 1)
            d.text((M + 70 - d.textlength(num, font=F_ASK), y), num, font=F_ASK, fill=ink)
            size = _gb(m.size)
            sw = d.textlength(size, font=F_HINT)
            if size:
                d.text((W - M - sw, y + 8), size, font=F_HINT, fill=ink)
            if v.sel == first + i:
                d.rectangle((M - 14, y - 8, W - M + 14, y + v.row_h - 2), outline=0, width=4)
                d.text((M - 62, y), "▶", font=F_ASK, fill=0)
            active = m.name == v.active
            font = F_ASK if active else F_BODY
            title = ("● " if active else "") + m.name
            d.text((M + 100, y), _fit(d, title, font, W - M - sw - 40 - (M + 100)),
                   font=font, fill=ink)
            d.text((M + 100, y + 50), _fit(d, model_details(m), F_HINT, W - 2 * M - 100),
                   font=F_HINT, fill=ink)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    d.text((M, FOOT_Y), MODELS_FOOT, font=F_FOOT, fill=0)
    d.text((M, FOOT_Y + 40), MODELS_FOOT_2, font=F_FOOT, fill=0)
    return _np(im)


def show_models(status=None, draft=None, select=None):
    """The Models list (again after a failed switch). draft = the text that
    was in the box: set aside, and back in the box on the way out. select =
    a model to highlight (just installed: ENTER then uses it)."""
    global view
    if not isinstance(view, (ModelList, ModelUsbList)):
        _models["back"] = view
        _models["draft"] = draft or ""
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
    return draft


def models_back():
    """ESC or /b: back to where the Models screen was opened, with the text."""
    global view
    view, _models["back"] = _models["back"], None
    draft, _models["draft"] = _models["draft"], ""
    redraw(draft, None, len(draft), deep=False)
    return draft


def open_models(stash=""):
    """/m or F3, from any screen. History and Help close underneath; a draft
    set aside by History goes along with the Models screen's own."""
    global view
    _hist["confirm"] = None
    if isinstance(view, HelpView):
        view, _help["back"] = _help["back"], None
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
    draft = " ".join(t for t in (leave_models(), take_parked()) if t)[:MAX_INPUT]
    view = None
    status = model_status("using", row.name)
    redraw(draft, status, len(draft), deep=True)
    return status, draft


def models_enter(q):
    """ENTER with text q on the Models screen. Returns (status, box text)."""
    low = q.lower().strip()
    if isinstance(view, ModelUsbList):
        return model_usb_enter(q)
    if low in BACK_CMDS:
        return None, models_back()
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
LIB_ROWS = (INPUT_Y - 24 - LIST_Y) // LIB_ROW_H
LIB_OPENING = "Po hap bibliotekën… · Opening the library…"
LIB_HINT = "Numri + ENTER e ndez ose e fik · Number + ENTER turns it on or off"
LIB_EMPTY_HINT = "/i + ENTER për të importuar PDF · /i + ENTER to import PDFs"
LIB_OFF = "Biblioteka është e fikur · The library is off"
LIB_NO_NUMBER = "Nuk ka dokument me këtë numër · No document with that number"
LIB_NEED_NAME = "Shkruaj emrin e koleksionit pas numrit · Type the collection name after the number"
LIB_ONLY_DOCS = "Vetëm një dokument futet në koleksion · Only a document goes into a collection"
LIB_KEPT = "Nuk u bë asgjë · Nothing changed"
LIB_ERROR = "Biblioteka nuk u lexua · The library could not be read"
LIB_CONFIRM_REBUILD = "Ta rindërtoj indeksin? po + ENTER · Rebuild the index? yes + ENTER"
LIB_REBUILDING = "Po rindërtoj indeksin… · Rebuilding the index…"
IMPORT_OPENING = "Po kërkoj PDF… · Looking for PDFs…"
IMPORT_HINT = "Numri + ENTER e importon, /all të gjitha · Number + ENTER imports it, /all imports all"
IMPORT_NONE = "Asnjë PDF në inbox ose në USB · No PDFs in the inbox or on USB"
ERRORS.update({LIB_OFF, LIB_NO_NUMBER, LIB_NEED_NAME, LIB_ONLY_DOCS, LIB_ERROR,
               LIB_CONFIRM_REBUILD, IMPORT_NONE})
LIB_FOOT = ("Numri + ENTER  ndiz/fik · on/off      /i  importo · import      "
            "/a N  me modelin · with the model")
LIB_FOOT_2 = ("/c N emri  koleksion · collection      /d N  fshi · delete      "
              "/rebuild      ESC  kthehu · back")
IMPORT_FOOT = ("Numri + ENTER  importo · import      /all  të gjitha · all      "
               "ESC ose /b  kthehu · back")
IMPORT_FOOT_2 = "Vendos PDF te noah-library/inbox ose fut një USB · Put PDFs in noah-library/inbox or plug in a USB"
_lib: dict = {"draft": "", "back": None, "confirm": None, "usb": []}


def lib_status(kind, name="", n=0, m=0):
    """The status line for a library event; name is a file or model name."""
    a = _short(name)
    text = {
        "on": "Ndezur për këtë bisedë: %s · On for this conversation: %s" % (a, a),
        "via": "%s është nga koleksioni · %s is on via its collection" % (a, a),
        "off": "Fikur për këtë bisedë: %s · Off for this conversation: %s" % (a, a),
        "assigned": "%s ndizet vetë me %s · %s turns on with %s"
                    % (a, _short(models.current() or "", 14), a, _short(models.current() or "", 14)),
        "unassigned": "%s nuk ndizet më vetë · %s no longer turns on by itself" % (a, a),
        "in": "%s u fut në koleksion · %s is in the collection" % (a, a),
        "out": "%s u hoq nga koleksioni · %s left the collection" % (a, a),
        "importing": "Po importoj %s · Importing %s" % (a, a),
        "imported": "U importua %s · Imported %s" % (a, a),
        "partial": "U importua pjesërisht %s · Imported part of %s" % (a, a),
        "words": "U importua %s, kërkim me fjalë · Imported %s, word search" % (a, a),
        "all": "U importuan %d, %d jo · Imported %d, %d failed" % (n, m, n, m),
        "rebuilt": "Indeksi u rindërtua: %d · Index rebuilt: %d" % (n, n),
        "rebuilt-some": "U rindërtuan %d, %d jo · Rebuilt %d, %d failed" % (n, m, n, m),
        "damaged": "%s është i dëmtuar · %s is damaged" % (a, a),
        "encrypted": "%s ka fjalëkalim · %s is password protected" % (a, a),
        "too-large": "%s është shumë i madh · %s is too large" % (a, a),
        "no-text": "%s s'ka tekst, vetëm figura · %s has no text, only images" % (a, a),
        "duplicate": "%s është në bibliotekë · %s is already in the library" % (a, a),
        "timeout": "%s zgjati shumë · %s took too long" % (a, a),
        "full": "Biblioteka është plot · The library is full",
        "disk": "S'ka vend në disk · Not enough disk space",
        "missing": "%s nuk u gjet · %s was not found" % (a, a),
        "error": "%s s'u importua · %s could not be imported" % (a, a),
    }.get(kind) or "%s s'u importua · %s could not be imported" % (a, a)
    if kind in ("damaged", "encrypted", "too-large", "no-text", "duplicate", "timeout", "full",
                "disk", "missing", "error", "not-pdf") or (kind in ("all", "rebuilt-some") and m):
        ERRORS.add(text)
    return text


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
        self.sel = None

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


def _doc_details(d):
    parts = ["%d faqe · pages" % d.pages, "%d pjesë · parts" % d.chunks]
    parts += ["▣ " + c for c in d.collections]
    parts += ["✓ " + m for m in d.models]
    if d.partial:
        parts.append("pjesërisht · partly (%d of %d)" % (d.indexed_pages, d.pages))
    if not d.embed_model:
        parts.append("kërkim me fjalë · word search")
    return "  ·  ".join(parts)


def _list_rows(d, v, draw_row):
    first = v.page * v.per_page
    for i, row in enumerate(v.pages[v.page]):
        y = LIST_Y + i * v.row_h
        num = "%d" % (first + i + 1)
        d.text((M + 70 - d.textlength(num, font=F_ASK), y), num, font=F_ASK, fill=0)
        if v.sel == first + i:
            d.rectangle((M - 14, y - 8, W - M + 14, y + v.row_h - 2), outline=0, width=4)
            d.text((M - 62, y), "▶", font=F_ASK, fill=0)
        draw_row(y, row)


def library_list_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, "Biblioteka · Library", len(v.pages), v.page)
    if v.off:
        _center(d, "Biblioteka është e fikur", F_SUB, 380)
        _center(d, "The library is off", F_SUB, 440)
    elif not v.rows:
        _center(d, "Ende s'ka dokumente", F_SUB, 360)
        _center(d, "No documents yet", F_SUB, 420)
        _center(d, "/i + ENTER: importo PDF nga inbox ose USB · import PDFs from the inbox or USB",
                F_HINT, 520)
    else:
        def row(y, r):
            kind, item = r
            on = v.is_on(r)
            mark = "[x] " if on else "[  ] "
            if kind == "collection":
                title = mark + "▣ " + item.name
                info = ("1 dokument · document" if len(item.doc_ids) == 1
                        else "%d dokumente · documents" % len(item.doc_ids))
                info += "".join("  ·  ✓ " + m for m in item.models)
            else:
                title, info = mark + item.filename, _doc_details(item)
                size = _gb(item.size)
                d.text((W - M - d.textlength(size, font=F_HINT), y + 8), size, font=F_HINT, fill=0)
            font = F_ASK if on else F_BODY
            d.text((M + 100, y), _fit(d, title, font, W - 2 * M - 100 - 160), font=font, fill=0)
            d.text((M + 100, y + 50), _fit(d, info, F_HINT, W - 2 * M - 100), font=F_HINT, fill=0)
        _list_rows(d, v, row)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    d.text((M, FOOT_Y), LIB_FOOT, font=F_FOOT, fill=0)
    d.text((M, FOOT_Y + 40), LIB_FOOT_2, font=F_FOOT, fill=0)
    return _np(im)


def import_list_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, "Importo PDF · Import PDF", len(v.pages), v.page)
    if not v.rows:
        _center(d, "Asnjë PDF i gjetur", F_SUB, 360)
        _center(d, "No PDFs found", F_SUB, 420)
    else:
        def row(y, f):
            known = v.known(f)
            ink = 110 if known else 0
            size = _gb(f.size)
            sw = d.textlength(size, font=F_HINT)
            d.text((W - M - sw, y + 8), size, font=F_HINT, fill=ink)
            d.text((M + 100, y), _fit(d, os.path.basename(f.path), F_BODY, W - 2 * M - 100 - sw - 40),
                   font=F_BODY, fill=ink)
            info = f.where + ("  ·  tashmë në bibliotekë · already in the library" if known else "")
            d.text((M + 100, y + 50), _fit(d, info, F_HINT, W - 2 * M - 100), font=F_HINT, fill=ink)
        _list_rows(d, v, row)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    d.text((M, FOOT_Y), IMPORT_FOOT, font=F_FOOT, fill=0)
    d.text((M, FOOT_Y + 40), IMPORT_FOOT_2, font=F_FOOT, fill=0)
    return _np(im)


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
        view.sel = sel if sel is not None and sel < len(view.rows) else None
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
    redraw(draft, None, len(draft), deep=False)
    return draft


def open_library(stash=""):
    """/l or F4, from any screen: History, Models and Help close underneath;
    the text they set aside goes along."""
    global view
    _hist["confirm"] = None
    if isinstance(view, HelpView):
        view, _help["back"] = _help["back"], None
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


def _run_with_progress(label, work, stages=None, cancel=None):
    """Run work(progress) in a worker, the power button still working, with
    the status line counting pages and parts (or, with stages, whatever each
    stage says). With cancel (an Event), ESC sets it. Returns work's result."""
    state = {"text": label}
    done = threading.Event()

    def progress(stage, n, total):
        if cancel is not None and cancel.is_set():
            return
        if stages and stage in stages:
            state["text"] = stages[stage](n, total)
            return
        word = {"read": "faqja · page", "index": "pjesa · part", "rebuild": "dokumenti · document"}[stage]
        state["text"] = "%s  %s %d/%d" % (label, word, n, total)

    def watch_esc():                             # ESC stops it; other keys are dropped
        if cancel is not None and not cancel.is_set() and b"\x1b" in read_bytes(0):
            cancel.set()
            state["text"] = USB_STOPPING

    def ticker():
        shown = None
        while not done.wait(3.0):
            if state["text"] != shown:
                shown = state["text"]
                try:
                    with EPD.lock:
                        update_input("", shown, cursor=False)
                except Exception:
                    return

    def stop_ticker():
        done.set()
        th.join(timeout=25)

    update_input("", label, cursor=False)
    th = threading.Thread(target=ticker, daemon=True)
    th.start()
    assistant.blinking = True
    try:
        return _run_watching_power(lambda: work(progress), before_off=stop_ticker,
                                   on_tick=watch_esc if cancel is not None else None)
    finally:
        assistant.blinking = False
        stop_ticker()


def import_files(files):
    """Import the files (Found), one after another. Returns the status."""
    ok, failed, status = 0, 0, None
    for f in files:
        name = os.path.basename(f.path)
        print("[noah-ui] importing a PDF (%d bytes)" % f.size, flush=True)
        try:
            doc = _run_with_progress(lib_status("importing", name),
                                     lambda progress: LIBRARY.import_pdf(f.path, progress))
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
USB_OPENING = "Po kërkoj modele në USB… · Looking for models on USB…"
USB_NONE = "Asnjë model në USB ose inbox · No models on USB or in the inbox"
USB_HINT = "Numri + ENTER e instalon · Number + ENTER installs it"
USB_NOT_THIS = "Ky s'mund të instalohet · This one cannot be installed"
USB_STOPPING = "Po ndaloj… · Stopping…"
ERRORS.update({USB_NONE, USB_NOT_THIS})
USB_FOOT = ("Numri + ENTER  instalo · install      /n N emri  me emër tjetër · another name")
USB_FOOT_2 = ("ESC ose /b  kthehu · back      Gjatë instalimit ESC e ndal · ESC stops an install")
MODEL_INBOX = os.path.join(os.path.dirname(modelimport.STAGING_DIR), "noah-models-inbox")
_mimp: dict = {"confirm": None, "usb": []}


def mi_status(kind, name="", pct=None):
    a = _short(name)
    p = "" if pct is None else " %d%%" % pct
    text = {
        "copy": "Po kopjoj %s%s · Copying %s%s   (ESC ndalon · stops)" % (a, p, a, p),
        "verify": "Po kontrolloj %s · Checking %s" % (a, a),
        "upload": "Po e jap te Ollama%s · Handing it to Ollama%s" % (p, p),
        "create": "Po krijoj modelin %s · Creating the model %s" % (a, a),
        "installed": "U instalua %s. ENTER e përdor · Installed %s. ENTER uses it" % (a, a),
        "replace": "Ta zëvendësoj %s? po + ENTER · Replace %s? yes + ENTER" % (a, a),
        "unchecked": "%s s'ka kontroll. Ta instaloj? po + ENTER · No checksum. Install? yes + ENTER" % a,
        "malformed": "%s është i dëmtuar · %s is damaged" % (a, a),
        "unsupported": "%s nuk mbështetet · %s is not supported" % (a, a),
        "split": "%s është ndarë në pjesë · %s is split into parts" % (a, a),
        "safetensors": "%s duhet kthyer në GGUF · %s needs converting to GGUF" % (a, a),
        "checksum": "Kontrolli i %s dështoi · %s failed its checksum" % (a, a),
        "removed": "USB u hoq ose s'lexohet · The USB was removed or can't be read",
        "disk": "S'ka vend në disk për %s · Not enough disk space for %s" % (a, a),
        "cancelled": "Instalimi u ndal, s'mbeti gjë · Install stopped, nothing left behind",
        "ollama": "Ollama nuk e pranoi %s · Ollama refused %s" % (a, a),
        "offline": MODELS_OFFLINE,
        "too-large": "%s është shumë i madh · %s is too large" % (a, a),
        "name": "Emër i pavlefshëm: a-z 0-9 . _ - : · Invalid name: a-z 0-9 . _ - :",
        "verify-failed": "%s s'u verifikua dhe u hoq · %s failed its check, removed" % (a, a),
    }.get(kind) or "%s s'u instalua · %s was not installed" % (a, a)
    if kind not in ("copy", "verify", "upload", "create", "installed"):
        ERRORS.add(text)
    return text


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


_PROBLEM_WORDS = {"malformed": "i dëmtuar · damaged", "unsupported": "nuk mbështetet · not supported",
                  "split": "ndarë në pjesë · split into parts", "checksum": "kontrolli dështoi · checksum failed",
                  "safetensors": "safetensors: duhet GGUF · needs GGUF", "too-large": "shumë i madh · too large",
                  "removed": "s'lexohet · can't be read"}


def package_details(pkg, installed=()):
    info = pkg.info or {}
    parts = [pkg.where]
    parts += [x for x in (info.get("architecture"), modelimport.params_label(info),
                          info.get("quantization")) if x]
    if info.get("context_length"):
        parts.append("%d tokens" % info["context_length"])
    if pkg.problems:
        parts += [_PROBLEM_WORDS.get(pb, pb) for pb in dict.fromkeys(pkg.problems)]
        return "  ·  ".join(parts)
    parts.append("✓ kontroll · checksum" if pkg.sha256 else "pa kontroll · no checksum")
    if "embedding" in pkg.notes:
        parts.append("vetëm kërkim · search only")
    if "no-template" in pkg.notes:
        parts.append("pa shabllon bisede · no chat template")
    if models.may_not_fit(models.ModelInfo(pkg.name, size=pkg.size)):
        parts.append("mund të mos nxërë · may not fit")
    if pkg.name in installed:
        parts.append("instaluar · installed")
    return "  ·  ".join(parts)


def model_usb_image(buf="", status=None, cur=None):
    v = view
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    _history_header(d, "Modele nga USB · Models from USB", len(v.pages), v.page)
    if not v.rows:
        _center(d, "Asnjë model i gjetur", F_SUB, 360)
        _center(d, "No models found", F_SUB, 420)
        _center(d, "GGUF ose një dosje models të Ollama · GGUF files or a copied Ollama models folder",
                F_HINT, 520)
    else:
        def row(y, pkg):
            ink = 0 if pkg.installable else 110
            size = _gb(pkg.size)
            sw = d.textlength(size, font=F_HINT)
            if size:
                d.text((W - M - sw, y + 8), size, font=F_HINT, fill=ink)
            title = pkg.name or os.path.basename(pkg.path)
            d.text((M + 100, y), _fit(d, title, F_BODY, W - 2 * M - 100 - sw - 40), font=F_BODY, fill=ink)
            d.text((M + 100, y + 50), _fit(d, package_details(pkg, v.installed), F_HINT, W - 2 * M - 100),
                   font=F_HINT, fill=ink)
        _list_rows(d, v, row)
    im.paste(Image.fromarray(input_image(buf, status, cur)), (0, INPUT_Y))
    d.text((M, FOOT_Y), USB_FOOT, font=F_FOOT, fill=0)
    d.text((M, FOOT_Y + 40), USB_FOOT_2, font=F_FOOT, fill=0)
    return _np(im)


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
    """Install with progress, ESC stopping it. Returns (status, box text)."""
    global view
    cancel = threading.Event()
    label = mi_status("copy", name, 0)
    stages = {"copy": lambda n, t: mi_status("copy", name, 100 * n // max(t, 1)),
              "verify": lambda n, t: mi_status("verify", name),
              "upload": lambda n, t: mi_status("upload", name, 100 * n // max(t, 1)),
              "create": lambda n, t: mi_status("create", name)}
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
    if HISTORY is None:
        return
    under = _help["back"] if isinstance(view, HelpView) else view
    if isinstance(under, (HistoryList, HistoryView)):   # History open: the box holds
        buf = _hist.get("draft") or ""           # commands, the draft is set aside
        cur = len(buf)                           # (it was lost in a crash there)
    elif isinstance(under, (ModelList, ModelUsbList)):   # the same on the Models screens
        buf = _models.get("draft") or ""
        cur = len(buf)
    elif isinstance(under, (LibraryList, ImportList)):   # and on the Library screens
        buf = _lib.get("draft") or ""
        cur = len(buf)
    if _hist.get("parked"):                      # a draft waiting to come back
        buf = " ".join(t for t in (buf, _hist["parked"]) if t)[:MAX_INPUT]
        cur = len(buf)
    state = {"conversation": CONV.history_id, "draft": buf, "cur": cur}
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
    if HISTORY is None:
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
        try:
            msgs = HISTORY.messages(cid)
        except Exception:
            msgs = []
        users = [m for m in msgs if m.role == "user"]
        replies = [m for m in msgs if m.role == "assistant"]
        if users and replies:
            view = View(users[-1].text, replies[-1].text,
                        replies[-1].question if CONV.pending() else "")
    cur = state.get("cur")
    cur = len(draft) if not isinstance(cur, int) or not 0 <= cur <= len(draft) else cur
    return draft, cur


def session_restored_ok():
    try:
        os.replace(SESSION_FILE + ".loading", SESSION_FILE)
    except OSError:
        pass


# Keys arrive as text from the TTY. Special keys are control characters or
# escape sequences; the pocket keyboard may have none of the optional ones
# (arrows, PgUp/PgDn, Esc, Ctrl), so every action also works with just
# ENTER, BACKSPACE and typed text.
# Ctrl+H (0x08) used to be a second Backspace. The device's console sends 0x7f
# for the Backspace key, so 0x08 is free for History; a keyboard whose
# Backspace sends 0x08 would open History instead (none does on the device).
_CTRL = {"\r": "ENTER", "\n": "ENTER", "\x7f": "BACKSPACE", "\x08": "HISTORY",
         "\x0e": "NEW", "\x17": "WORD_BACK", "\x15": "CLEAR"}
_CSI = {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT", "H": "HOME", "F": "END",
        "1~": "HOME", "7~": "HOME", "4~": "END", "8~": "END", "3~": "DEL",
        "5~": "PGUP", "6~": "PGDN",
        # function keys, xterm (ESC O P) and VT220 (ESC [ 11 ~) styles
        "P": "F1", "Q": "F2", "R": "F3", "S": "F4", "11~": "F1", "12~": "F2", "13~": "F3",
        "14~": "F4"}
_ESC_SEQ = re.compile(r"\x1b[\[O]([0-9;]*)([A-Za-z~])")
# the Linux console sends F1..F5 as ESC [ [ A..E; before this they were read
# as ESC (clearing the box) followed by the letters "[[A" typed into it
_LINUX_FKEY = re.compile(r"\x1b\[\[([A-E])")
_LINUX_FKEYS = {"A": "F1", "B": "F2", "C": "F3", "D": "F4"}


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
                code = (m.group(1).split(";")[0] + "~") if m.group(2) == "~" else m.group(2)
                if code in _CSI:
                    out.append(_CSI[code])
                i = m.end()
                continue
            out.append("ESC")
        elif ch in _CTRL:
            out.append(_CTRL[ch])
        elif ch.isprintable():
            out.append(ch)
        i += 1
    return out


def read_text(decoder):
    """Keyboard text so far. The UTF-8 decoder is incremental, so an ë or ç
    split across two reads still arrives whole; an escape sequence split
    across reads is completed with a short extra read."""
    data = read_bytes(0.3)
    if data and re.search(rb"\x1b(?:\[\[?|O)?[0-9;]*$", data):   # incl. "ESC [ [" (F-keys)
        data += read_bytes(0.05)
    return decoder.decode(data) if data else ""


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
        if EPD is None:                        # dead panel: the button still works
            _wait_for_panel()
        # After a power on there is no session to bring back, so the home screen
        # is drawn (about 5 s on this panel) while the model loads, with a status
        # that says so. Letters typed meanwhile wait in the terminal and appear
        # when Noah is ready. A restart in the same boot keeps the loading screen.
        early = not os.path.exists(SESSION_FILE) and not os.path.exists(SESSION_FILE + ".loading")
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
        failed_status = _startup_notice[0] or MODEL_FAILED
        if restored is not None:
            buf, cur = restored
            start_status = (_startup_notice[0] or SESSION_RESTORED) if ok else failed_status
            redraw(buf, start_status, cur)     # the conversation and the draft, crisp
            session_restored_ok()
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
        panel_errs = []                        # recent loop exceptions, for escalation
        fast_until = 0.0                       # typing burst: A2 + tighter cadence
        last_iter = _since_boot()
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
            if text:
                fast_until = now + 60.0
                last_key = now
            box_was_empty = not buf                  # before this batch of keys
            for k in keys(text):
                before = buf
                if k == "ENTER":
                    q = buf.strip()
                    if not q:                            # empty box:
                        if _hist["confirm"]:             # "delete it?" answered with
                            _hist["confirm"] = None      # nothing: keep it
                            status = HISTORY_KEPT
                            update_input("", status)
                        elif isinstance(view, HistoryList) and view.selected() is not None:
                            st = open_conversation(view.selected())   # open the highlight
                            if st:
                                status = st
                                update_input("", status)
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
                    if isinstance(view, HelpView):       # ENTER acts on the screen
                        if q.lower() in HISTORY_CMDS + MODEL_CMDS + LIBRARY_CMDS:   # under Help (a number
                            view, _help["back"] = _help["back"], None   # used to go to the
                        else:                            # model); the list is drawn next anyway
                            close_help(buf, cur)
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
                        view = View(q, reply.body, reply.question)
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
                    if cur > 0:
                        buf, cur = buf[:cur - 1] + buf[cur:], cur - 1
                    elif not buf and box_was_empty:      # empty box: previous page.
                        turn_page(-1, buf, cur)          # Not when this batch just
                                                         # emptied it: a held key's
                                                         # repeats turned pages back
                elif k == "WORD_BACK":                   # Ctrl+W: delete the word
                    left = re.sub(r"(\w+\W*|\W+)$", "", buf[:cur])   # before the cursor
                    buf, cur = left + buf[cur:], len(left)
                elif k == "ESC" and _hist.get("offer"):  # "continue with another model?"
                    _hist["offer"] = None                # no: the text stays in the box
                    status = RESUME_CANCELLED
                    update_input(buf, status, cur=cur)
                elif k == "ESC" and not buf and box_was_empty and _hist["confirm"]:
                    _hist["confirm"] = None              # ESC answers "delete it?" with no
                    status = HISTORY_KEPT
                    update_input("", status)
                elif k == "ESC" and not buf and box_was_empty and isinstance(view, HelpView):
                    status = close_help(buf, cur)        # ESC closes Help
                elif k == "ESC" and not buf and box_was_empty and \
                        isinstance(view, (LibraryList, ImportList)):
                    if _lib["confirm"]:                  # ESC answers "delete it?" with no
                        status = _confirm_yes("")
                    else:
                        status = None
                        buf = library_back()             # back, the set-aside text with it
                        cur = len(buf)
                elif k == "ESC" and not buf and box_was_empty and isinstance(view, ModelUsbList):
                    if _mimp["confirm"]:                 # ESC answers "replace it?" with no
                        status, buf = model_usb_enter("")
                    else:
                        status = model_usb_back()        # back to the Models list
                    cur = len(buf)
                elif k == "ESC" and not buf and box_was_empty and isinstance(view, ModelList):
                    status = None                        # ESC on an empty box: back,
                    buf = models_back()                  # with the text that was set aside
                    cur = len(buf)
                elif k == "ESC" and not buf and box_was_empty and \
                        isinstance(view, (HistoryList, HistoryView)):
                    status = None                        # ESC on an empty box: back
                    buf = history_back()                 # (the draft comes back with it)
                    cur = len(buf)
                elif k in ("ESC", "CLEAR"):              # clear the box
                    buf, cur = "", 0
                elif k == "NEW":                         # Ctrl+N
                    buf = new_conversation()
                    cur, status = len(buf), (DRAFT_BACK if buf else None)
                    before = buf
                    dirty = unshown = False
                elif k == "HISTORY":                     # Ctrl+H
                    _hist["confirm"] = None
                    if isinstance(view, HelpView):       # Help closes underneath
                        view, _help["back"] = _help["back"], None
                    if isinstance(view, (ModelList, ModelUsbList)):   # so does Models; the text it set
                        buf = leave_models()             # aside goes along (its box holds
                                                         # commands, like History's)
                    elif isinstance(view, (LibraryList, ImportList)):   # and the Library
                        buf = leave_library()
                    stash = buf if not isinstance(view, (HistoryList, HistoryView)) else ""
                    status = show_history(draft=stash)   # the draft is set aside
                    buf, cur = "", 0
                    before = buf
                    dirty = unshown = False
                elif k == "F1":                          # Help, again to close
                    status = show_help(buf, cur)
                    dirty = unshown = False
                elif k == "F4":                          # the Library
                    lists = (HistoryList, HistoryView, ModelList, ModelUsbList, LibraryList, ImportList)
                    under = _help["back"] if isinstance(view, HelpView) else view
                    status = open_library(stash="" if isinstance(under, lists) else buf)
                    buf, cur = "", 0
                    before = buf
                    dirty = unshown = False
                elif k == "F3":                          # the Models screen
                    lists = (HistoryList, HistoryView, ModelList, ModelUsbList, LibraryList, ImportList)
                    under = _help["back"] if isinstance(view, HelpView) else view
                    status = open_models(stash="" if isinstance(under, lists) else buf)
                    buf, cur = "", 0
                    before = buf
                    dirty = unshown = False
                elif k == "F2":                          # rename, in History
                    text_, st = rename_prefill()
                    if text_:
                        buf, cur, status = text_, len(text_), None
                    else:
                        status = st
                        update_input(buf, status, cur=cur)
                elif k == "UP":                          # a list: the highlight;
                    if isinstance(view, (HistoryList, ModelList, ModelUsbList, LibraryList, ImportList)):
                        list_move(-1, buf, cur)
                    else:
                        turn_page(-1, buf, cur)
                elif k == "DOWN":
                    if isinstance(view, (HistoryList, ModelList, ModelUsbList, LibraryList, ImportList)):
                        list_move(+1, buf, cur)
                    else:
                        turn_page(+1, buf, cur)
                elif k == "PGUP":
                    turn_page(-1, buf, cur)
                elif k == "PGDN":
                    turn_page(+1, buf, cur)
                elif k == "LEFT":
                    cur, dirty = max(0, cur - 1), True
                elif k == "RIGHT":
                    cur, dirty = min(len(buf), cur + 1), True
                elif k == "HOME":
                    cur, dirty = 0, True
                elif k == "END":
                    cur, dirty = len(buf), True
                elif k == "DEL" and not buf and box_was_empty and isinstance(view, LibraryList) \
                        and view.selected() is not None and LIBRARY is not None:
                    status = ask_delete_library_row(view.selected())   # asks first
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


if __name__ == "__main__":
    main()
