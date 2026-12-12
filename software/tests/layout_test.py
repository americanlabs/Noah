"""Screen layout checks for every state the one panel goes through, with no
model: python3 tests/layout_test.py (PNGs in shots/layout_*, exit 1 on failure).

The device has a single 1872 x 1404 panel (7.8 in, 300 dpi), so instead of
screen sizes this walks the layout's variables: text box 1 to 4 lines, a
follow-up question band of 0 to 5 lines, one or many answer pages, every
status message, and checks that nothing overlaps or gets cut."""
import os, re, sys
import numpy as np
import stubs  # noqa: F401  (hardware stand-ins, must come first)
import noah_ui as ui
from PIL import Image, ImageDraw

OUT = os.path.join(stubs.TEST_DIR, "shots")
os.makedirs(OUT, exist_ok=True)
fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


d = ImageDraw.Draw(Image.new("L", (8, 8)))
room = ui.W - 2 * ui.M


# 1. every status message fits on its line uncut, in the font it is drawn in
# (side by side, the widest; tests/i18n_test.py measures every language)
statuses = [str(ui.THINKING) + "  180s", ui.FAILED, ui.PARTIAL, ui.OFF_FAILED, ui.NOT_CAUGHT,
            ui.TOO_LONG, ui.MODEL_FAILED, ui.OPENING_PAGE, ui.STARTING_NEW,
            ui.Msg("status.last_page"), ui.Msg("status.first_page"), ui.Msg("status.new_conversation"),
            ui.Msg("prompt.home"), ui.Msg("prompt.reply"), ui.Msg("prompt.continue")]
for s in statuses:
    err, s = s in ui.ERRORS, str(s)
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    w = d.textlength(text, font=font)
    check("status-fits:%s" % s[:28], w <= room, "(%d of %d px%s)" % (w, room, ", error" if err else ""))

# 2. the warning sign is a real glyph in the bold font, not an empty box
def ink(ch, font):
    im = Image.new("L", (80, 80), 255)
    ImageDraw.Draw(im).text((10, 10), ch, font=font, fill=0)
    return np.asarray(im) < 128


check("warning-glyph-drawn", ink("⚠", ui.F_STATUS_B).sum() > 0 and
      not np.array_equal(ink("⚠", ui.F_STATUS_B), ink("", ui.F_STATUS_B)))

# 3. the input zone: status always inside it, for 1 to 4 box lines
for n in range(1, 5):
    bottom = 8 + 2 * ui.BOX_PAD + n * ui.LINE
    status_bottom = bottom + 8 + sum(ui.F_STATUS_B.getmetrics())
    check("status-in-zone:%d-lines" % n, status_bottom <= ui.INPUT_H,
          "(%d of %d px)" % (status_bottom, ui.INPUT_H))

# 4. the conversation screen: body, continuation cue, question band and box
#    never overlap, for a question of 0 to 5 lines
long_body = " ".join("Sentence %d of a long answer that fills several pages." % i for i in range(80))
words = "Which of these places do you mean when you say there"
for qlines in range(0, 6):
    q = ""
    while qlines and len(ui.EPD._wrap(d, q, ui.F_ASK, room - 36)) < qlines:
        q = (q + " " + words).strip()
    v = ui.View("a question", long_body, q + "?" if q else "")
    body_end = ui.BODY_Y + v.per_page * ui.LINE
    row_end = ui.CHAT_ROW_Y + sum(ui.F_HINT.getmetrics())   # the page row (Page 2/4, ▲ Back ▼ More)
    band_top = ui.BAND_END - v.band_h
    box_top = ui.chat_zone()[0] + 8
    ok = row_end <= box_top and ui.BAND_END <= ui.CHAT_ROW_Y and \
        body_end <= (band_top if v.qlines else ui.CHAT_ROW_Y + 2)
    check("chat-layout:question-%d-lines" % len(v.qlines), ok and len(v.pages) > 1,
          "(%d pages, %d lines per page)" % (len(v.pages), v.per_page))
# the box lower and the keys gone (2026-12-10): two more reply lines a page than before, at every
# text size and spacing; the zone in 16 px steps, its end clear of the hint, Help and the menu
# opening under it
for size, (px, pitch) in ui.TEXT_SIZES.items():
    for extra in (0, pitch // 6):
        check("chat-two-lines-more:%s+%d" % (size, extra),
              (ui.CHAT_ROW_Y + 2 - ui.BODY_Y) // (pitch + extra) >= (ui.INPUT_Y - 24 - ui.BODY_Y) // (pitch + extra) + 2)
zy, zh = ui.chat_zone()
check("chat-zone-in-16-px-steps", zy % 16 == 0 and zh % 16 == 0, "(%d %d)" % (zy, zh))
check("chat-zone-clear-of-the-hint", zy + zh <= ui.SET_FOOT_Y + 40, "(%d)" % (zy + zh))
for which in ("_controls", "_menu"):
    getattr(ui, which)["open"] = True
    zy2, zh2 = ui.chat_zone()
    top = (ui.controls_box() if which == "_controls" else ui.menu_box())[0]
    check("chat-zone-above%s" % which, zy2 == zy and zy2 + zh2 <= top, "(%d %d)" % (zy2 + zh2, top))
    getattr(ui, which)["open"] = False

# 5. the conversation screen (2026-12-10): "Chat", ◀ Reply 3/5 ▶ at the top right, Page 2/4 and
# ▲ Back ▼ More right above the box, inside the margins and apart in every language; no keys
# at the bottom (they are in Help)
_row = []
_real_row = ImageDraw.ImageDraw.text
ImageDraw.ImageDraw.text = lambda self, xy, s, *a, **k: (_row.append((xy, s, k.get("font"))), _real_row(self, xy, s, *a, **k))[1]
try:
    _ex = [ui.Exchange("q%d" % i, long_body if i == 1 else "A short one.") for i in range(3)]
    for lang in ("en", "sq", "both"):
        ui.settings.put("language", lang)
        cv = ui.View.timeline(_ex, at=1)
        ui.view = cv
        for p, want in ((0, ("▼",)), (1, ("▲", "▼")), (len(cv.pages) - 1, ("▲",))):
            cv.go(1, p)
            _row.clear()
            ui.chat_image("")
            said = [s for _, s, _ in _row]
            row = sorted((xy[0], xy[0] + d.textlength(s, font=f)) for xy, s, f in _row if xy[1] == ui.CHAT_ROW_Y)
            cue = [s for xy, s, _ in _row if xy[1] == ui.CHAT_ROW_Y and xy[0] > ui.W / 2]
            check("chat-page-row:%s:p%d" % (lang, p + 1), len(row) == 2 and row[0][0] >= ui.M - 1
                  and row[-1][1] <= ui.W - ui.M + 1 and row[0][1] + 40 <= row[1][0]
                  and all((a in cue[0]) for a in want) and all(a not in cue[0] for a in {"▲", "▼"} - set(want)),
                  "(%r)" % [s for xy, s, _ in _row if xy[1] == ui.CHAT_ROW_Y])
            check("chat-title:%s:p%d" % (lang, p + 1), said[0] == ui.t("chat.title"))
            check("chat-no-keys-at-the-bottom:%s:p%d" % (lang, p + 1),
                  not any(ui.FOOT_Y - 10 <= xy[1] < ui.FOOT_Y + 80 for xy, _, _ in _row)
                  and not any(s.startswith("ENTER") for s in said), "(%r)" % said[-4:])
        cv.go(1, 0)
        _row.clear()
        ui.chat_image("")
        bar = sorted((xy[0], s) for xy, s, _ in _row if xy[1] == 64)
        check("chat-reply-bar:%s" % lang, [s for _, s in bar] in (
            ["◀", ui.t("chat.exchange_of", i=2, n=3), "▶"], ["◀", ui.t("chat.exchange_of", first=True, i=2, n=3), "▶"])
            and bar[-1][0] + d.textlength("▶", font=ui.F_HINT) <= ui.W - ui.M + 1, "(%r)" % bar)
        for at, ends in ((0, ("◁", "▶")), (2, ("◀", "▷"))):
            cv.go(at, 0)
            _row.clear()
            ui.chat_image("")
            bar = [s for _, s in sorted((xy[0], s) for xy, s, _ in _row if xy[1] == 64)]
            check("chat-reply-bar-ends:%s:%d" % (lang, at + 1), (bar[0], bar[-1]) == ends, "(%r)" % bar)
        _row.clear()
        ui.view = ui.View("one", "A short one.")
        ui.chat_image("")
        check("chat-one-reply-one-page-no-bar-no-row:%s" % lang,
              not any(xy[1] in (64, ui.CHAT_ROW_Y) for xy, _, _ in _row), "(%r)" % _row[:4])
finally:
    ImageDraw.ImageDraw.text = _real_row
    ui.settings.put("language", "en")
    ui.view = None
check("chat-prompt-is-ask-a-follow-up", ui.t("prompt.continue") == "Ask a follow-up")
check("earlier-prompt-names-no-key", ui.t("prompt.earlier") == "An earlier reply: what you type continues the conversation"
      and "End" not in ui.i18n.raw("sq", "prompt.earlier"))

# 6. pictures of the states, for a look by eye
def save(name, frame):
    Image.fromarray(frame).save(os.path.join(OUT, "layout_%s.png" % name))


ui.view = None
save("home_error", ui.screen_image("", ui.MODEL_FAILED))
ui.view = ui.View("Përshkruaj historinë e Shqipërisë", long_body,
                  "Which century are you most interested in, the ancient or the modern one?")
save("chat_page1_question_failed", ui.screen_image("What is the capital of Spain?", ui.FAILED))
save("chat_page1_opening_page", ui.screen_image("", ui.OPENING_PAGE))
ui.view.page = len(ui.view.pages) - 1
save("chat_lastpage_long_box", ui.screen_image("word " * 70, "%s  42s" % ui.THINKING))
ui.view = ui.View("hi", "Hello, I'm Noah.")
save("chat_short_starting_new", ui.screen_image("", ui.STARTING_NEW))
# 7. slow repaints show a status first (a small strip refresh in the input
#    zone), so a key press is never met by a screen that does not change
def zone(entry):
    m, x, y, w, h = entry
    return y >= ui.INPUT_Y and y + h <= ui.INPUT_Y + ui.INPUT_H


ui.view = ui.View("q", long_body)
ui.redraw("", None, 0)
n0 = len(ui.EPD.log)
ui.turn_page(+1, "", 0)
new = ui.EPD.log[n0:]
check("page-turn-one-quick-pass", len(new) == 1 and new[0][0] == ui.MODE_DU, "(%r)" % new)   # (see 13)
ui._sent[0] = None                               # what the panel holds is not sure: all of it is drawn,
n0 = len(ui.EPD.log)                             # with a word first
ui.turn_page(-1, "", 0)
new = ui.EPD.log[n0:]
check("page-turn-shows-status-first", len(new) >= 2 and zone(new[0]) and not zone(new[-1]),
      "(%d refreshes)" % len(new))
n0 = len(ui.EPD.log)
ui.new_conversation()
new = ui.EPD.log[n0:]
check("new-conversation-shows-status-first", len(new) >= 2 and zone(new[0]) and not zone(new[-1]),
      "(%d refreshes)" % len(new))
# 8. History screens (2026-11-02)
import history  # noqa: E402
import time  # noqa: E402

# the History list (2026-12-11): History and ◀ Page 1/3 ▶ at the top, the search box under the
# rule, ten conversations a page between it and the hint; on a row the name, the date on its
# line (the name cut before it) and the replies under it; no keys at the bottom (they are in Help)
_hv = ui.HistoryList([])
check("history-ten-a-page-above-the-hint", _hv.per_page == 10 and _hv.bottom <= ui.SET_FOOT_Y + 40
      and ui.HIST_LIST_Y >= ui.HIST_TOP + ui.HIST_ZONE_H and ui.HIST_TOP % 16 == 0 and ui.HIST_ZONE_H % 16 == 0
      and ui.HIST_TOP >= 116 + 8)
_day = 86400
_now = time.mktime((2026, 12, 11, 15, 0, 0, 0, 0, -1))
_at = (time.mktime((2026, 12, 11, 1, 0, 0, 0, 0, -1)), _now - 60, _now - _day, _now - 2 * _day, _now - 6 * _day,
       _now - 7 * _day, time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1)), time.mktime((2025, 12, 31, 12, 0, 0, 0, 0, -1)),
       _now - 365 * _day, _now + 3600)
_sq = ["Sot", "Sot", "Dje", "Këtë javë", "Këtë javë", "4 dhj", "1 jan", "31 dhj 2025", "11 dhj 2025", "Sot"]
for lang, want in (("en", ["Today", "Today", "Yesterday", "This week", "This week", "Dec 4", "Jan 1", "Dec 31, 2025",
                           "Dec 11, 2025", "Today"]), ("sq", _sq), ("both", _sq)):
    ui.settings.put("language", lang)
    got = [ui._when_label(ts, _now) for ts in _at]
    check("history-dates:%s" % lang, got == want, "(%r)" % got)
check("history-date-unset-clock", ui._when_label(1_000_000, _now) == "" and ui._when_label(0, _now) == "")
ui.settings.put("language", "en")
_rows = [history.ConversationInfo("c%d" % i, ("A very long name for a conversation that goes on and on past the "
                                              "date " * 2) if i == 0 else "Trip %d" % i, False, time.time(), time.time() - i * _day,
                                  2 * (i + 1), "", "", "") for i in range(23)]
_hl = []
_real_hl = ImageDraw.ImageDraw.text
ImageDraw.ImageDraw.text = lambda self, xy, s, *a, **k: (_hl.append((xy, s, k.get("font"))), _real_hl(self, xy, s, *a, **k))[1]
try:
    ui.view = ui.HistoryList(_rows)
    ui.history_list_image("")
finally:
    ImageDraw.ImageDraw.text = _real_hl
_top = ui.HIST_LIST_Y
_row0 = [(xy, s, f) for xy, s, f in _hl if _top <= xy[1] < _top + ui.HIST_ROW_H]
_name = [(xy, s, f) for xy, s, f in _row0 if f is ui.F_SET_ROW and s != "1"][0]
_date = [(xy, s) for xy, s, f in _row0 if s == "Today"][0]
check("history-name-cut-before-the-date", _name[1].endswith("…") and _name[0][0] + d.textlength(_name[1], font=ui.F_SET_ROW)
      + 20 <= _date[0][0] and abs(_date[0][1] - _name[0][1]) <= 12, "(%r %r)" % (_name[:2], _date))
check("history-replies-under-the-name", any(s == "1 reply" and xy[1] > _name[0][1] + 30 for xy, s, f in _row0)
      and any(s == "4 replies" for _, s, _ in _hl), "(%r)" % [s for _, s, _ in _row0])
check("history-ten-rows-drawn", sum(1 for _, s, f in _hl if f is ui.F_SET_ROW and s.isdigit()) == 10)
check("history-page-bar", [s for xy, s, _ in sorted((xy, s, f) for xy, s, f in _hl if xy[1] == 64)]
      == ["◁", "Page 1/3", "▶"], "(%r)" % [s for xy, s, _ in _hl if xy[1] == 64])
check("history-no-logo-no-keys-at-the-bottom", not any(xy[1] > _hv.bottom for xy, _, _ in _hl)
      and not any(re.search(r"ENTER|Ctrl|BACKSPACE", s) for _, s, _ in _hl), "(%r)" % [s for _, s, _ in _hl][-5:])
ui.view = None
# the home screen (2026-12-10): the wordmark and the tagline under it, in the middle of the space
# above the text box, and the box, lower than in a conversation; no rule, model line, byline, site
# or keys (those are in Help, ⊞); the sleep screen keeps its byline
_said = []
_real_text = ImageDraw.ImageDraw.text
ImageDraw.ImageDraw.text = lambda self, xy, s, *a, **k: (_said.append((xy, s)), _real_text(self, xy, s, *a, **k))[1]
try:
    ui.view = None
    for lang in ("en", "sq", "both"):
        ui.settings.put("language", lang)
        del _said[:]
        ui.input_image("", None)
        n_box = len(_said)
        ui.home_image("", None)
        home_said = [s for _, s in _said[n_box:]]
        box_said = home_said[-n_box:] if n_box else []
        own = home_said[:len(home_said) - n_box]
        check("home-says-only-the-tagline:%s" % lang, own[-1:] == [ui.t("home.tagline")] and len(own) <= 2
              and box_said == [s for _, s in _said[:n_box]], "(%r %r)" % (own, box_said))
        check("home-has-no-byline-model-or-keys:%s" % lang, not [s for s in home_said if re.search(
              r"American|american\.al|Model|ENTER  |Ctrl\+H", s)], "(%r)" % home_said)
        tag_y = [xy[1] for xy, s in _said[n_box:] if s == ui.t("home.tagline")][0]
        logo_y = ui.home_logo_y()
        box_top = ui.home_zone()[0] + 8
        below = box_top - (tag_y + ui.F_SUB.getbbox("Ay")[3])
        check("home-tagline-under-the-logo:%s" % lang, tag_y == logo_y + ui.TAGLINE_GAP
              and ui.TAGLINE_GAP == 315 + 24 - 160 and logo_y + 125 < tag_y, "(%r %r)" % (logo_y, tag_y))
        check("home-block-in-the-middle-above-the-box:%s" % lang, abs(logo_y - below) <= 1 and logo_y > 300,
              "(above %d, below %d)" % (logo_y, below))
    ui.settings.put("language", "en")
    del _said[:]
    ui.EPD.screen[:] = 255
    ui.draw_sleep_screen()
    check("sleep-screen-keeps-its-byline", "by American Labs" in [s for _, s in _said] and "american.al"
          in [s for _, s in _said])
    check("sleep-screen-drawn-deep", [m[0] for m in ui.EPD.log[-2:]] == [ui.MODE_GC16] * 2
          and sum(m[4] for m in ui.EPD.log[-2:]) == ui.H, "(%r)" % ui.EPD.log[-2:])
finally:
    ImageDraw.ImageDraw.text = _real_text
check("home-prompt-is-ask-me-anything", ui.t("prompt.home") == "Ask me anything and press ENTER")
# the box lower than in a conversation, the rule gone, and Help or the menu never over the box
ui.view = None
frame = ui.home_image("", None)
zy, zh = ui.home_zone()
check("home-box-lower", zy == ui.INPUT_Y + ui.HOME_DROP and ui.HOME_DROP > 0 and zy % 16 == 0 and zh == ui.INPUT_H
      and (frame[zy + 8, ui.M:ui.W - ui.M] == 0).all(), "(%d %d)" % (zy, zh))
rows = [y for y in range(0, zy) if (frame[y] == 0).sum() > ui.W // 2]
check("home-has-no-rule", not rows, "(%r)" % rows[:3])
long_text = "word " * 120
for key in ("_controls", "_menu"):
    getattr(ui, key)["open"] = True
    zy2, zh2 = ui.home_zone()
    top = ui.controls_box()[0] if key == "_controls" else ui.menu_box()[0]
    strip = ui.input_image(long_text, None, zh=zh2)
    check("home-%s-under-the-box" % key.strip("_"), zy2 == zy and zy2 + zh2 < top and strip.shape[0] == zh2
          and (strip[-1] == 255).all(), "(%d+%d %d)" % (zy2, zh2, top))
    getattr(ui, key)["open"] = False
strip = ui.input_image(long_text, None, zh=zh)
inked = np.nonzero((strip == 0).any(axis=1))[0]
check("home-box-grows-as-in-a-conversation", (strip == ui.input_image(long_text, None, zh=ui.INPUT_H)).all()
      and inked[-1] < zh - 4, "(%d)" % inked[-1])
for s in (ui.HISTORY_OPENING, ui.CONV_OPENING, ui.HISTORY_LIST_HINT, ui.HISTORY_BACK_HINT,
          ui.HISTORY_READ_HINT, ui.HISTORY_RENAMED, ui.HISTORY_DELETED, ui.HISTORY_KEPT,
          ui.HISTORY_NO_NUMBER, ui.HISTORY_NEED_TITLE, ui.HISTORY_NEED_NAME, ui.HISTORY_GONE,
          ui.HISTORY_ERROR, ui.HISTORY_OFF_ERR, ui.confirm_text("A very long conversation title " * 4),
          ui.CONFIRM_ALL, ui.HISTORY_ALL_DELETED):
    err, s = s in ui.ERRORS, str(s)
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("history-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))

# a full history: 50 conversations, numbered across pages, nothing overlapping
store = history.HistoryStore(os.path.join(__import__("tempfile").mkdtemp(), "h.db"))
for i in range(50):
    store.add_exchange(None, "Conversation number %d about something quite long that goes on "
                       "and on until it has to be cut" % (i + 1), "r")
rows = store.list_recent()
v = ui.HistoryList(rows, rows[0].id)
check("history-rows-per-page", ui.HIST_ROWS == 10 and len(v.pages) == 5 and len(v.pages[-1]) == 10,
      "(%d per page, %d pages)" % (ui.HIST_ROWS, len(v.pages)))
check("history-numbers-across-pages", v.number(12) is rows[11] and v.number(51) is None and v.number(0) is None)
last_row_bottom = v.top + ui.HIST_ROWS * ui.HIST_ROW_H
check("history-rows-above-the-hint", last_row_bottom <= ui.SET_FOOT_Y + 40, "(%d)" % last_row_bottom)
check("history-unset-clock-no-date", ui._when(0) == "" and ui._when(1_000_000_000) == "")
ui.view = v
ui.view.page = 4
save("history_list_last_page", ui.screen_image(""))
ui.view = ui.HistoryList([], None)
save("history_empty", ui.screen_image(""))
ui.view = ui.HistoryList([], None, off=True)
save("history_off", ui.screen_image(""))

# a long saved conversation: every page stays above the box, labels never last
cid = None
for i in range(12):
    cid = store.add_exchange(cid, "Question %d about the weather in the mountains?" % i,
                             "\n\n".join("Answer %d, paragraph %d, with enough words to wrap over "
                                         "two lines on the panel." % (i, k) for k in range(4)),
                             "Which valley?" if i % 3 == 0 else "")
hv = ui.HistoryView(store.get(cid), store.messages(cid))   # an exchange at a time (the timeline)
pages = []
for i in range(hv.n):
    hv.go(i, 0)
    check("history-read-starts-with-you:%d" % i, hv.pages[0][0][1] is ui.F_YOU_B and hv.pages[0][0][0].key == "chat.you")
    pages += hv.pages
heights = [sum(h for _, _, h in p) for p in pages]
check("history-read-pages-fit", max(heights) <= ui.INPUT_Y - 24 - ui.BODY_Y and hv.n == 12 and len(pages) >= 12,
      "(%d exchanges, %d pages, tallest %d px)" % (hv.n, len(pages), max(heights)))
check("history-read-no-label-last", all(p[-1][1] is not ui.F_YOU_B for p in pages if p))
check("history-read-noah-label-each", sum(1 for p in pages for it in p if it[0] == "Noah") == 12)
hv.go(0, 0)
ui.view = hv
save("history_read", ui.screen_image(""))

# 9. Keyboard additions (2026-11-02; the F1 controls box 2026-12-05): the
# box, the list highlight, the count (tests/controls_test.py checks the box
# on every screen and in every language)
cell = (ui.W - 2 * ui.M) // ui.CTL_COLS - 24
for c in ui.CONTROLS:
    parts, fits = ui.control_parts(d, c, cell)
    check("control-fits:%s:%s" % (c.label, "+".join(c.keys)), fits)
ui.view = None
top, bottom, nrows = ui.controls_box()
check("controls-box-under-text-box", top >= ui.INPUT_Y + ui.INPUT_H and bottom <= ui.H, "(%d..%d)" % (top, bottom))
check("controls-box-small", bottom - top <= 0.25 * ui.H, "(%.0f%% of the height)" % (100.0 * (bottom - top) / ui.H))
for s_ in (ui.F2_WHERE, ui.CHOOSE_FIRST, ui.SESSION_RESTORED, ui.DRAFT_BACK):
    check("kb-status-fits:%s" % str(s_)[:24], d.textlength(str(s_), font=ui.F_STATUS) <= room)
check("not-saved-fits", d.textlength("⚠ " + str(ui.NOT_SAVED), font=ui.status_font(d, str(ui.NOT_SAVED))) <= room)
ui._controls["open"] = True
save("controls_home", ui.screen_image("a question being typed"))
ui._controls["open"] = False
v = ui.HistoryList(rows, rows[0].id)
v.sel = 3
ui.view = v
check("highlight-pointer-in-margin", ui.M - 62 >= 16)
save("history_highlight", ui.screen_image(""))
ui._controls["open"] = True
save("controls_history", ui.screen_image(""))
check("controls-history-rows-above-box", ui.SET_Y + v.per_page * v.row_h <= ui.controls_box()[0],
      "(%d rows)" % v.per_page)
ui._controls["open"] = False
ui.screen_image("")                              # (the full page count again)
ui.view = None
for text in ("a", "x" * 300, "x" * ui.MAX_INPUT):
    strip = ui.input_image(text, None, len(text))
    check("count-inside-zone:%d" % len(text), strip.shape[0] == ui.INPUT_H)
save("count_full", ui.screen_image("x " * 300))

# the Models screen (2026-11-03): every status fits with the longest name a
# status shows, the footers fit, and a long list draws inside its area
far = "x" * 60                                   # cut to MODEL_NAME_CHARS in a status
model_texts = [ui.model_status(k, far) for k in ("loading", "using", "same", "not-chat", "gone",
                                                 "memory", "timeout", "error", "offline")]
model_texts += [ui.model_status(k, far, far) for k in ("startup-gone", "startup-fallback")]
model_texts += [ui.MODELS_OPENING, ui.MODELS_HINT, ui.MODELS_NONE, ui.MODELS_OFFLINE, ui.MODEL_NO_NUMBER]
for s in model_texts:
    err, s = s in ui.ERRORS, str(s)
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("model-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
check("models-rows-fit", ui.LIST_Y + ui.MODEL_ROWS * ui.MODEL_ROW_H <= ui.SET_RULE and ui.MODEL_ROWS >= 6,
      "(%d rows)" % ui.MODEL_ROWS)
for scr in ("models", "usb"):                     # the controls box holds every row
    n = sum(scr in c.where for c in ui.CONTROLS)
    check("controls-fit:%s" % scr, n <= 4 * ui.CTL_COLS, "(%d rows)" % n)
MI = ui.models.ModelInfo
mrows = [MI("llama3.2:3b", 2_019_393_189, "llama", "3.2B", "Q4_K_M", 131072, ("completion",), True, loaded=True),
         MI("qwen2.5:0.5b", 397_821_319, "qwen2", "494M", "Q4_K_M", 32768, ("completion",), True),
         MI("a-model-with-a-really-long-name-for-testing:70b-instruct-q4_K_M", 40_000_000_000, "llama", "70B",
            "Q4_K_M", 131072, ("completion",), True, extra={"tight": True}),
         MI("old-model:1b", 800_000_000, "llama", "1B", "Q8_0", 2048, (), None),
         MI("nomic-embed-text:latest", 274_302_450, "nomic-bert", "137M", "F16", 2048, ("embedding",), False,
            why_not="embedding")] + [MI("extra-%d:7b" % i, 4_100_000_000, "mistral", "7B", "Q4_0", 32768,
                                        ("completion",), True) for i in range(8)]
v = ui.ModelList(mrows, "llama3.2:3b")
ui.view = v
check("models-pages", len(v.pages) == 2 and v.number(13).name == "extra-7:7b")
save("models_list", ui.screen_image(""))
v.sel = 2
save("models_highlight", ui.screen_image("", ui.model_status("memory", mrows[2].name)))
check("models-details-cut", all(d.textlength(ui._fit(d, ui.model_details(m), ui.F_HINT, room - 100),
                                              font=ui.F_HINT) <= room - 100 for m in mrows))
ui.view = ui.ModelList([], None, offline=True)
save("models_offline", ui.screen_image("", ui.MODELS_OFFLINE))
ui.view = None
save("home_with_model", ui.screen_image(""))

# the Library (2026-11-03): statuses with the longest names a status shows,
# footers, the chat header's document count, and the two screens
far_pdf = "a-very-long-document-name-from-a-usb-stick-2026.pdf"
lib_texts = [ui.lib_status(k, far_pdf) for k in (
    "on", "off", "assigned", "unassigned", "in", "out", "importing", "imported", "partial", "words",
    "damaged", "encrypted", "too-large", "no-text", "duplicate", "timeout", "full", "disk", "missing",
    "error", "not-pdf")]
lib_texts += [ui.lib_status("all", n=120, m=33), ui.lib_status("rebuilt", n=300),
              ui.lib_status("rebuilt-some", n=280, m=20),
              "%s  %s 4800/6000" % (ui.lib_status("importing", far_pdf), ui.t("progress.part")),
              ui.LIB_OPENING, ui.LIB_HINT, ui.LIB_EMPTY_HINT, ui.LIB_OFF, ui.LIB_NO_NUMBER, ui.LIB_NEED_NAME,
              ui.LIB_ONLY_DOCS, ui.LIB_KEPT, ui.LIB_ERROR, ui.LIB_CONFIRM_REBUILD, ui.LIB_REBUILDING,
              ui.IMPORT_OPENING, ui.IMPORT_HINT, ui.IMPORT_NONE, ui.confirm_text(far_pdf)]
for s in lib_texts:                              # as drawn: side by side, else the first language
    err = s in ui.ERRORS
    text, font = ui._status_text(d, s) if isinstance(s, ui.Msg) else \
        (("⚠ " + str(s), ui.status_font(d, str(s))) if err else (str(s), ui.F_STATUS))
    check("library-status-fits:%s" % str(s)[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
for scr in ("library", "import"):
    n = sum(scr in c.where for c in ui.CONTROLS)
    check("controls-fit:%s" % scr, n <= 4 * ui.CTL_COLS, "(%d rows)" % n)
counter = "·  " + ui.t("chat.docs", n=300)
pg = ui.t("common.page_of", n=12, total=12)
check("chat-header-count-fits", ui.M + 150 + d.textlength(counter, font=ui.F_HINT)
      < ui.W - ui.M - d.textlength(pg, font=ui.F_HINT) - 20)
L = ui.library
docs = [L.Document(1, "zorblat-pump-manual.pdf", 3_400_000, 120, 120, 118, 300, False, "nomic-embed-text", 0,
                   ("Workshop",), ("llama3.2:3b",)),
        L.Document(2, far_pdf, 180_000_000, 2400, 1500, 1500, 6000, True, "", 0),
        L.Document(3, "bread.pdf", 40_000, 2, 2, 2, 2, False, "nomic-embed-text", 0)]
colls = [L.Collection(7, "Workshop", (1,), ("llama3.2:3b",))]
v = ui.LibraryList(colls, docs, {1, 3})
v.sel = 2
ui.view = v
check("library-rows", [r[0] for r in v.rows] == ["collection", "doc", "doc", "doc"]
      and v.is_on(v.rows[0]) and not v.is_on(v.rows[2]))
save("library_list", ui.screen_image("", ui.lib_status("on", "zorblat-pump-manual.pdf")))
ui.view = ui.LibraryList([], [], set())
save("library_empty", ui.screen_image("", ui.LIB_EMPTY_HINT))
found = [L.Found("/run/noah-usb/sda1/Manuals/zorblat-pump-manual.pdf", 3_400_000, "USB STICK"),
         L.Found("/home/aldo/noah-library/inbox/" + far_pdf, 180_000_000, "Inbox")]
ui.view = ui.ImportList(found, {("zorblat-pump-manual.pdf", 3_400_000)})
save("import_list", ui.screen_image("", "%s  %s 40/1500" % (ui.lib_status("importing", far_pdf), ui.t("progress.page"))))

# installing a model from USB (2026-11-03): statuses, footers, the screen
far_model = "a-really-long-model-name-from-a-usb-stick:q4_k_m"
mi_texts = [ui.mi_status(k, far_model, 100) for k in (
    "copy", "verify", "upload", "create", "installed", "replace", "unchecked", "malformed", "unsupported",
    "split", "safetensors", "checksum", "removed", "disk", "cancelled", "ollama", "offline", "too-large",
    "name", "verify-failed", "error")]
mi_texts += [ui.USB_OPENING, ui.USB_NONE, ui.USB_HINT, ui.USB_NOT_THIS, ui.USB_STOPPING,
             ui.USB_STOP_ASK, ui.USB_ESC_STOPS, ui.BUSY_KEYS, ui.LIB_STOP_ASK, ui.LIB_STOPPING, ui.LIB_ESC_STOPS,
             ui.lib_status("stopped", n=12, m=30)]       # (the keys pressed while Noah works, 2026-12-07)
for s in mi_texts:
    err, s = s in ui.ERRORS, str(s)
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("model-usb-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
MP = ui.modelimport.Package
pk = [MP("gguf", "/run/noah-usb/sda1/models/pocket.gguf", "USB STICK", "pocket:q4_k_m", 2_019_000_000,
         sha256="a" * 64, info={"architecture": "llama", "size_label": "3B", "quantization": "Q4_K_M",
                                "context_length": 131072}),
      MP("gguf", "/run/noah-usb/sda1/" + far_model, "USB STICK", far_model, 41_000_000_000,
         info={"architecture": "llama", "size_label": "70B", "quantization": "Q4_K_M", "context_length": 131072},
         notes=["no-checksum"]),
      MP("ollama", "/run/noah-usb/sda1/backup/manifests/x", "USB STICK", "nomic-embed-text:latest", 274_000_000,
         sha256="b" * 64, info={"architecture": "nomic-bert", "size_label": "137M", "quantization": "F16",
                                "context_length": 2048, "embedding": True}, notes=["embedding"]),
      MP("gguf", "/run/noah-usb/sda1/broken.gguf", "USB STICK", "broken:usb", 900_000, problems=["malformed"]),
      MP("unsupported", "/run/noah-usb/sda1/hf-model", "USB STICK", "hf-model", 0, problems=["safetensors"])]
v = ui.ModelUsbList(pk, {"pocket:q4_k_m"})
v.sel = 0
ui.view = v
check("usb-details-cut", all(d.textlength(ui._fit(d, ui.package_details(p, v.installed), ui.F_HINT, room - 100),
                                          font=ui.F_HINT) <= room - 100 for p in pk))
check("usb-details-say", "installed" in ui.package_details(pk[0], v.installed)
      and "no checksum" in ui.package_details(pk[1]) and "search only" in ui.package_details(pk[2])
      and "damaged" in ui.package_details(pk[3]) and "needs GGUF" in ui.package_details(pk[4]))
save("models_usb", ui.screen_image("", ui.mi_status("copy", "pocket:q4_k_m", 42)))

# resuming a conversation (2026-11-03): its model's notices fit with long names
far_a, far_b = "a-very-long-model-name:70b-instruct", "another-long-model-name:13b"
for s in (ui.model_status("resume-offer", far_a, far_b), ui.model_status("resume-offer-load", far_a, far_b),
          ui.model_status("resume-none", far_a), ui.RESUME_CANCELLED, ui.lib_status("via", far_pdf)):
    err, s = s in ui.ERRORS, str(s)
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("resume-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
# History (2026-12-11): a selected row is black from end to end; what is typed and the
# messages change only the search box and its status line
hv = ui.view = ui.HistoryList(rows, rows[0].id)
f = ui.screen_image()
y0 = hv.top
check("history-selected-black", (f[y0 + 12:y0 + hv.row_h - 14, ui.M:ui.W - ui.M] == 0).mean() > 0.75)
zy, zh = ui._zone()
g = ui.screen_image("some words typed", None, 4)
check("history-typing-in-the-search-box", (zy, zh) == (ui.HIST_TOP, ui.HIST_ZONE_H) and (f != g).any()
      and not (f[:zy] != g[:zy]).any() and not (f[zy + zh:] != g[zy + zh:]).any())
for text in ("", "x" * ui.MAX_INPUT):
    for cur in (0, len(text) // 2, len(text)):
        check("history-search-size:%d:%d" % (len(text), cur), ui.input_image(text, None, cur).shape == (zh, ui.W))
long_text = "w" * ui.MAX_INPUT
ink = (ui.input_image(long_text, None, len(long_text)) == 0).any(axis=0).nonzero()[0]
check("history-search-text-inside-the-box", ink[-1] <= ui.W - ui.M + 2, "(%d)" % ink[-1])
# the lists as pages (2026-12-03): nothing reaches the footer, a selected row is
# black from end to end, and messages and typing stay in the footer
for name, lv in (("models", ui.ModelList(mrows, "llama3.2:3b")),
                 ("library", ui.LibraryList(colls, docs, {1, 3})), ("import", ui.ImportList(found, set())),
                 ("usb", ui.ModelUsbList(pk, set()))):
    ui.view = lv
    lv.sel, lv.page = 0, 0
    f = ui.screen_image()
    y0 = ui.LIST_Y
    check("page-selected-black:%s" % name, (f[y0 + 12:y0 + lv.row_h - 14, ui.M:ui.W - ui.M] == 0).mean() > 0.75)
    check("page-rows-end:%s" % name, ui.LIST_Y + lv.per_page * lv.row_h <= ui.SET_RULE)
    g = ui.screen_image("/d 2 something typed", None, 4)
    check("page-typing-in-footer:%s" % name, (f != g).any() and not (f[:ui.SET_FOOT_Y] != g[:ui.SET_FOOT_Y]).any())
    for text in ("", "x" * ui.MAX_INPUT):
        for cur in (0, len(text) // 2, len(text)):
            check("page-footer-size:%s:%d:%d" % (name, len(text), cur), ui.input_image(text, None, cur).shape == (ui.SET_FOOT_H, ui.W))
    ink = (f[ui.SET_FOOT_Y:ui.SET_FOOT_Y + ui.SET_FOOT_H] == 0).any(axis=0).nonzero()[0]
    check("page-keys-right:%s" % name, abs(ink[-1] - (ui.W - ui.M)) < 8, "(%d)" % ink[-1])
ui.view = None

# 12. every screen, in every language, as usual and with "Extra large" (2026-12-12: everything is
# bigger), closed and with Help or the menu open: no text meets another one, leaves the page, is
# half under the text box or a box, and no word of the interface is cut ("…")
_said = []                                       # (text, x0, y0, x1, y1) of the ink, in the screen's pixels
_hit = []
_plain_text, _plain_input = ImageDraw.ImageDraw.text, ui.input_image
_boxes = {"controls_draw": lambda: ui.controls_box()[0], "menu_draw": lambda: ui.menu_box()[0]}
_plain_boxes = {n: getattr(ui, n) for n in _boxes}


def _text(self, xy, s, *a, **k):
    if s.strip():
        x0, y0, x1, y1 = k["font"].getbbox(s.rstrip())
        _said.append((s, xy[0] + x0, xy[1] + y0, xy[0] + x1, xy[1] + y1))
    return _plain_text(self, xy, s, *a, **k)


def _input(*a, **k):
    n = len(_said)
    im = _plain_input(*a, **k)
    y, h = ui._zone()
    _hit.extend(s for s, _, y0, _, y1 in _said[:n] if y1 > y + 8 and y0 < y + h)   # covered by the zone
    _said[n:] = [(s, x0, y0 + y, x1, y1 + y) for s, x0, y0, x1, y1 in _said[n:]]
    _hit.extend(s for s, _, _, _, y1 in _said[n:] if y1 > y + h)                  # past its end
    return im


def _over(name):
    def draw(d):
        top = _boxes[name]()
        _hit.extend(s for s, _, y0, _, y1 in _said if y0 < top < y1)
        _said[:] = [x for x in _said if x[4] <= top]
        n = len(_said)
        _plain_boxes[name](d)
        _hit.extend(s for s, _, y0, _, y1 in _said[n:] if y0 < top or y1 > ui.H - 8)
    return draw


def _met():
    """The pairs of texts whose ink meets."""
    out = []
    for i, (s, x0, y0, x1, y1) in enumerate(_said):
        out += [(s[:30], s2[:30]) for s2, a0, b0, a1, b1 in _said[i + 1:]
                if min(x1, a1) - max(x0, a0) > 1 and min(y1, b1) - max(y0, b0) > 1]
    return out


_names = ui.HistoryList, ui.HistoryView, ui.ModelList, ui.ModelUsbList, ui.LibraryList, ui.ImportList   # (names may be cut)
_now = time.time()
_hrows = [history.ConversationInfo("c%d" % i, "A long name for a conversation that goes on past the date " * (1 + i % 2), False,
                                   _now, _now - i * 40 * 86400, 2 * (i + 1), "", "", "") for i in range(120)]
_ex = [ui.Exchange("Tell me about rivers", long_body, "Which of these rivers do you mean when you say that? " * n) for n in (1, 2, 4)]
_msgs = store.messages(store.list_recent()[0].id)


def _views():
    yield "home", None
    for i in range(3):
        for p in (0, 1, -1):
            v = ui.View.timeline(_ex, at=i)
            v.go(i, p % len(v.pages))
            yield "chat-%d-%d" % (i, p), v
    v = ui.HistoryView(store.list_recent()[0], _msgs)
    yield "read", v
    for name in ui.SETTINGS_PAGES:
        yield "settings-" + name, ui.SettingsList(name)
    v = ui.HistoryList(_hrows)
    yield "history", v
    v = ui.HistoryList(_hrows)
    v.page, v.sel = len(v.pages) - 1, 119
    yield "history-last", v
    yield "history-empty", ui.HistoryList([])
    yield "history-off", ui.HistoryList([], off=True)
    v = ui.HistoryList(_hrows)
    v.query = "zebra"
    v.show([])
    yield "history-nothing-found", v
    yield "models", ui.ModelList(mrows, "llama3.2:3b")
    v = ui.ModelList([MI("model-%d:3b" % i, 2_000_000_000, chat=True) for i in range(20)], "model-1:3b")
    v.page, v.sel = 1, v.per_page
    yield "models-page-2", v
    yield "models-none", ui.ModelList([], None)
    yield "library", ui.LibraryList(colls, docs, {1, 3})
    yield "library-empty", ui.LibraryList([], [], set())
    yield "library-pages", ui.LibraryList(colls, docs * 8, {1, 3})
    yield "info-pages", ui.InfoView("mistral-nemo:12b-instruct-2407-q4_K_M", [("Row %d" % i, "value %d" % i) for i in range(30)])
    yield "import", ui.ImportList(found, set())
    yield "import-empty", ui.ImportList([], set())
    yield "usb", ui.ModelUsbList(pk, set())
    yield "usb-empty", ui.ModelUsbList([], set())
    yield "info", ui.InfoView(ui.t("settings.row.diagnostics"), [(a, "%s  %s" % ("✓" if ok else "✗", b))
                                                               for a, ok, b in ui.diagnose()])


ImageDraw.ImageDraw.text, ui.input_image = _text, _input
for _n in _boxes:
    setattr(ui, _n, _over(_n))
try:
    for size in ("normal", "xlarge"):
        ui.settings.put("text_size", size)
        ui.apply_display()
        for lang in ("en", "sq", "both"):
            ui.settings.put("language", lang)
            bad = []
            for name, v in _views():
                for which in (None, "_controls", "_menu"):
                    for buf in ("", "some words typed"):
                        ui.view = v
                        if which:
                            getattr(ui, which)["open"] = True
                        del _said[:], _hit[:]
                        ui.screen_image(buf)
                        cut = [] if isinstance(v, _names) and not which else \
                            [s for s, _, y0, _, _ in _said if s.endswith("…") and s != ui._NUM
                             and not (isinstance(v, _names) and y0 < (ui.controls_box() if which == "_controls" else ui.menu_box())[0])]
                        out = [s for s, x0, _, x1, y1 in _said if x0 < ui.M - 34 or x1 > ui.W - ui.M + 4 or y1 > ui.H - 8]
                        if ui._full_page() and not which:   # the pages (2026-12-12): no mark, no keys at
                            said = [s for s, *_ in _said]    # the bottom but the hint, ◀ Page 1/2 ▶ where
                            turns = len(v.pages) > 1 and not isinstance(v, ui.SettingsList)   # ← → turn them
                            bar = [s for s in said if s in ("◀", "◁", "▶", "▷")] if not isinstance(v, ui.SettingsList) else []
                            if "Noah" in said or [s for s in said if re.search(r"ENTER|BACKSPACE|↑ ↓|Del\b", s) and buf in s
                                                  and s != buf and not (name.endswith("empty") and "/i" in s)] \
                                    or len(bar) != (2 if turns else 0):
                                out.append((said[-6:], bar))
                        if _met() or _hit or out or cut:
                            bad.append((name, which, buf[:4], _met()[:2], _hit[:2], out[:2], cut[:2]))
                        if which:
                            getattr(ui, which)["open"] = False
            check("nothing-meets-or-is-cut:%s:%s" % (size, lang), not bad, "(%d: %s)" % (len(bad), bad[:6]))
            bad = []                             # the screens without a box: starting, off, asleep
            for draw in (ui.boot_image, ui.draw_off_screen, ui.draw_sleep_screen):
                del _said[:], _hit[:]
                draw()
                out = [s for s, x0, _, x1, _ in _said if x0 < ui.M - 34 or x1 > ui.W - ui.M + 4]
                if _met() or out or len(_said) < 4:
                    bad.append((draw.__name__, _met()[:2], out))
            check("start-off-sleep-screens:%s:%s" % (size, lang), not bad, "(%r)" % bad)
            # the messages, in the zone of the conversation screens and in a page's footer
            wide = []
            for s in {x for x in vars(ui).values() if isinstance(x, ui.Msg)}:
                shown, font = ui._status_text(d, s)
                if d.textlength(shown, font=font) > ui.W - 2 * ui.M:
                    wide.append(s.key)
            check("messages-fit:%s:%s" % (size, lang), not wide, "(%r)" % wide)
    # with Extra large: everything is 1.2 times as large, the zones stay in their 16 px steps
    check("extra-large-fonts", ui.UI == 1.2 and (ui.F_HINT.size, ui.F_SET_ROW.size, ui.F_STATUS.size, ui.F_FOOT.size, ui.F_CAP.size)
          == (36, 50, 38, 34, 31) and ui.R_BODY.size == 56)
    for v in (None, ui.View("q", long_body, ""), ui.HistoryList(_hrows), ui.SettingsList("main")):
        for which in (None, "_controls", "_menu"):
            ui.view = v
            if which:
                getattr(ui, which)["open"] = True
            zy, zh = ui._zone()
            top = ui.controls_box()[0] if which == "_controls" else ui.menu_box()[0] if which else ui.SET_FOOT_Y + 50
            check("extra-large-zone:%s:%s" % (type(v).__name__, which), zy % 16 == 0 and zh % 16 == 0
                  and (zy + zh <= top or ui._full_page()), "(%d %d %d)" % (zy, zh, top))
            if which:
                getattr(ui, which)["open"] = False
    check("extra-large-history-8-a-page", ui.HistoryList(_hrows).per_page == 8 and ui.HistoryList(_hrows).bottom <= ui.SET_FOOT_Y + 46)
finally:
    ImageDraw.ImageDraw.text, ui.input_image = _plain_text, _plain_input
    for _n in _boxes:
        setattr(ui, _n, _plain_boxes[_n])
for size in ("small", "normal", "large"):
    ui.settings.put("text_size", size)
    ui.apply_display()
    check("only-extra-large-changes-the-screens:%s" % size, ui.UI == 1 and {n: getattr(ui, n).size for n in ui.UI_FONTS}
          == {n: px for n, (px, _) in ui.UI_FONTS.items()} and (ui.HIST_ROW_H, ui.HIST_ROWS, ui.HIST_LIST_Y) == (104, 10, 280))
ui.settings.put("text_size", "normal")
ui.settings.put("language", "en")
ui.apply_display()

# 13. a list's other page sends only what differs (2026-12-12). The fake panel has a memory and a
# glass: after every step both must hold exactly what drawing the whole screen would show, also with
# typing, Help, the menu, a new language or size in between, and after a transfer that failed
import pty  # noqa: E402
import random  # noqa: E402

os.dup2(pty.openpty()[1], 0)                     # a keyboard: a page change reads it (drain), and a closed one ends Noah
rnd = random.Random(12)
EPD = ui.EPD


def _lists():
    ui._hist["confirm"] = None
    v = ui.View.timeline([ui.Exchange("Question %d about rivers" % i, ("Sentence of reply %d. " % i) * (8 + 60 * (i % 3)),
                                      "Which one?" if i % 2 else "") for i in range(5)], at=2)
    yield "chat", v
    yield "read", ui.HistoryView(store.list_recent()[0], _msgs * 3)
    yield "history", ui.HistoryList(_hrows)
    yield "models", ui.ModelList([MI("model-%d:3b" % i, 2_000_000_000 + i * 90_000_000, chat=True) for i in range(30)], "model-1:3b")
    yield "library", ui.LibraryList(colls, docs * 8, {1, 3})
    yield "import", ui.ImportList(found * 8, set())
    yield "info", ui.InfoView("llama3.2:3b", [("Row %d" % i, "value %d" % (i * i)) for i in range(40)])


def _holds(buf, status):
    """The panel's memory, its glass and _sent are the whole screen as it would be drawn now."""
    want = ui.screen_image(buf, status, len(buf))
    return np.array_equal(EPD.buf, want) and np.array_equal(EPD.screen, want) and np.array_equal(ui._sent[0], want)


for size, lang in (("normal", "en"), ("xlarge", "both"), ("large", "sq")):
    ui.settings.put("text_size", size)
    ui.settings.put("language", lang)
    ui.apply_display()
    for name, v in _lists():
        ui.view = v
        buf, status, wrong, turns = "", None, [], 0
        ui.redraw(buf, status, 0, deep=False)
        for step in range(60):
            op = rnd.choice(("next", "next", "back", "down", "up", "type", "say", "help", "menu", "band"))
            talk = isinstance(v, (ui.View, ui.HistoryView))
            page = (getattr(v, "ex", 0), v.page)
            if op in ("next", "back"):
                ends = (ui.AT_LATEST, ui.AT_FIRST) if talk and v.n > 1 else (ui.Msg("status.last_page"), ui.Msg("status.first_page"))
                moved = ui.turn_page(1 if op == "next" else -1, buf, len(buf))
                if moved or len(v.pages) > 1 or talk and v.n > 1:
                    status = None if moved else ends[op == "back"]
            elif op in ("up", "down") and talk:      # another reply, or the first and the latest
                far = rnd.random() < 0.3
                moved = ui.jump(op == "down", buf, len(buf)) if far else ui.step_reply(1 if op == "down" else -1, buf, len(buf))
                status = None if moved else ui.AT_LATEST if op == "down" else ui.AT_FIRST
            elif op in ("up", "down") and not isinstance(v, ui.InfoView):
                far = (v.page + 1) * v.per_page - 1 if op == "down" else v.page * v.per_page   # (over the edge)
                ui.list_select(min(far, len(v.rows) - 1), buf, len(buf))
                ui.list_move(1 if op == "down" else -1, buf, len(buf))
                if v.page != page[1]:
                    status = None
            elif op == "type":
                buf = rnd.choice(("", "3", "/d 12", "some words"))
                status = None
                ui.update_input(buf, status, cur=len(buf))
            elif op == "say":
                status = rnd.choice((ui.Msg("status.ready"), None))
                ui.update_input(buf, status, cur=len(buf))
            elif op in ("help", "menu"):
                key, other = ("_controls", "_menu") if op == "help" else ("_menu", "_controls")
                if not getattr(ui, other)["open"]:
                    before = ui.screen_image(buf, status, len(buf))
                    getattr(ui, key)["open"] = not getattr(ui, key)["open"]
                    ui._refresh_changed(before, ui.screen_image(buf, status, len(buf)))
            elif not buf and status is None:     # (redraw_band: without typed text)
                ui.redraw_band(300, 700)
            turns += (getattr(v, "ex", 0), v.page) != page
            if not _holds(buf, status):
                wrong.append((step, op, page, v.page, buf, str(status)))
        ui._controls["open"] = ui._menu["open"] = False
        check("page-changes-exact:%s:%s:%s" % (size, lang, name), not wrong and turns >= 8, "(%d turns, %r)" % (turns, wrong[:4]))
    # what a search finds, letter by letter and back, as the main loop and Enter draw it


    class _Finds:
        def search(self, q):
            return {r.id for i, r in enumerate(_hrows) if i % (len(q) + 1) == 0 and len(q) < 9}


    _was, ui.HISTORY = ui.HISTORY, _Finds()
    v = ui.view = ui.HistoryList(_hrows)
    ui.redraw("", None, 0, deep=False)
    wrong = []
    for q in ("r", "ri", "river", "river bank", "river", "", "zz", "", "snake", "a", ""):
        ui.update_input(q, None, cur=len(q))
        if ui.history_search(q):
            ui._draw_page(q, len(q), say=False)
        if not _holds(q, None):
            wrong.append((q, len(v.rows)))
    ui.HISTORY = _was
    check("search-exact:%s:%s" % (size, lang), not wrong and len(v.rows) == 120, "(%r)" % wrong)
ui.settings.put("text_size", "normal")
ui.settings.put("language", "en")
ui.settings.put("refresh", "balanced")
ui.apply_display()


def _turn(delta=1):
    """(pixels sent, displays, loads of the whole screen) of one page change."""
    n, sent, load = len(EPD.log), [], EPD._load
    EPD._load = lambda img, x=0, y=0, addr=None: (sent.append(img.size), load(img, x, y, addr))[1]
    try:
        ui.turn_page(delta, "", 0)
    finally:
        EPD._load = load
    return sum(sent), EPD.log[n:], sum(s == ui.W * ui.H for s in sent)


for name, v in _lists():
    ui.view = v
    EPD.refreshes = 0
    ui.redraw("", None, 0, deep=False)
    sent, new, whole = _turn(1 if v.page < len(v.pages) - 1 else -1)
    check("page-change-sends-little:%s" % name, sent < 0.6 * ui.W * ui.H and not whole and len(new) == 1 and new[0][0] == ui.MODE_DU,
          "(%.0f%% of the screen, %d displays)" % (100 * sent / (ui.W * ui.H), len(new)))
v = ui.view = ui.HistoryList(_hrows)
ui.redraw("", None, 0)
whole = [_turn()[2] for _ in range(11)]          # against ghosts: every flush_every-th drawing is whole,
check("page-changes-flush-the-ghosts", EPD.flush_every == 8 and sum(whole) == 1, "(%r)" % whole)   # after a flush
ui.settings.put("refresh", "clean")              # the cleaner refresh: every page deep, as before
ui.apply_display()
sent, new, whole = _turn(-1)
check("page-change-clean-refresh-deep", whole == 1 and [m for m, *_ in new].count(ui.MODE_GC16) >= 2, "(%r)" % new)
ui.settings.put("refresh", "balanced")
ui.apply_display()
for what in ("_load", "_display"):               # a transfer that fails: the next page is drawn whole
    ui.view = ui.HistoryList(_hrows)
    ui.redraw("", None, 0)
    real = getattr(EPD, what)
    setattr(EPD, what, lambda *a, **k: (_ for _ in ()).throw(TimeoutError("HRDY")))
    try:
        ui.turn_page(1, "", 0)
        failed = False
    except TimeoutError:
        failed = True
    finally:
        setattr(EPD, what, real)
    unsure = ui._sent[0] is None
    whole = _turn()[2]
    check("after-a-failed-%s-whole" % what.strip("_"), failed and unsure and whole == 1 and _holds("", None))
for draw in (ui.draw_sleep_screen, ui.draw_off_screen, ui.show_boot):
    ui.view = ui.HistoryList(_hrows)
    ui.redraw("", None, 0)
    draw()
    check("not-sure-after:%s" % draw.__name__, ui._sent[0] is None)
ui.view = None
store.close()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
