"""Screen layout checks for every state the one panel goes through, with no
model: python3 tests/layout_test.py (PNGs in shots/layout_*, exit 1 on failure).

The device has a single 1872 x 1404 panel (7.8 in, 300 dpi), so instead of
screen sizes this walks the layout's variables: text box 1 to 4 lines, a
follow-up question band of 0 to 5 lines, one or many answer pages, every
status message, and checks that nothing overlaps or gets cut."""
import os, sys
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
statuses = [ui.THINKING + "  180s", ui.FAILED, ui.PARTIAL, ui.OFF_FAILED, ui.NOT_CAUGHT,
            ui.TOO_LONG, ui.MODEL_FAILED, ui.OPENING_PAGE, ui.STARTING_NEW,
            "Kjo është faqja e fundit · This is the last page",
            "Kjo është faqja e parë · This is the first page",
            "Bisedë e re · New conversation",
            "Shkruaj pyetjen dhe shtyp ENTER · Type your question and press ENTER",
            "Përgjigju pyetjes së Noah-ut · Reply to Noah's question",
            "Vazhdo bisedën ose pyet diçka tjetër · Continue, or ask something else"]
for s in statuses:
    err = s in ui.ERRORS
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
    cue_end = body_end + 2 + sum(ui.F_HINT.getmetrics())
    cue_w = d.textlength("vazhdon · continues  ▼", font=ui.F_HINT)
    band_top = ui.INPUT_Y - 24 - v.band_h
    label_end_x = ui.M + 36 + d.textlength("Noah pyet · Noah asks", font=ui.F_LABEL)
    box_top = ui.INPUT_Y + 8
    ok = cue_end <= box_top and body_end <= (band_top if v.qlines else box_top)
    if v.qlines:                              # the cue may reach into the band's
        ok = ok and ui.W - ui.M - cue_w > label_end_x + 40   # rows, never its text
    check("chat-layout:question-%d-lines" % len(v.qlines), ok and len(v.pages) > 1,
          "(%d pages, %d lines per page)" % (len(v.pages), v.per_page))

# 5. footer hints fit the width
for t in ("ENTER  dërgo · send          /re + ENTER  bisedë e re · new conversation",
          "Kutia bosh · Empty box:   ENTER  faqja tjetër · next page      BACKSPACE  faqja para · previous page"):
    check("footer-fits", d.textlength(t, font=ui.F_FOOT) <= room)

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
save("chat_lastpage_long_box", ui.screen_image("word " * 70, ui.THINKING + "  42s"))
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

for name, t in (("history-footer-list", ui.HISTORY_FOOT_LIST), ("history-footer-read", ui.HISTORY_FOOT_READ),
                ("history-footer-2", ui.HISTORY_FOOT_2),
                ("chat-footer", ui.CHAT_FOOT)):
    check(name, d.textlength(t, font=ui.F_FOOT) <= room, "(%d of %d px)" % (d.textlength(t, font=ui.F_FOOT), room))
check("home-footer", d.textlength(ui.HOME_FOOT, font=ui.F_HINT) <= room - 300,
      "(%d px)" % d.textlength(ui.HOME_FOOT, font=ui.F_HINT))   # leaves room for "american.al"
for s in (ui.HISTORY_OPENING, ui.CONV_OPENING, ui.HISTORY_LIST_HINT, ui.HISTORY_BACK_HINT,
          ui.HISTORY_READ_HINT, ui.HISTORY_RENAMED, ui.HISTORY_DELETED, ui.HISTORY_KEPT,
          ui.HISTORY_NO_NUMBER, ui.HISTORY_NEED_TITLE, ui.HISTORY_NEED_NAME, ui.HISTORY_GONE,
          ui.HISTORY_ERROR, ui.HISTORY_OFF_ERR, ui.confirm_text("A very long conversation title " * 4),
          ui.CONFIRM_ALL, ui.HISTORY_ALL_DELETED):
    err = s in ui.ERRORS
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
check("history-rows-per-page", ui.ROWS_PER_PAGE == 11 and len(v.pages) == 5 and len(v.pages[-1]) == 6,
      "(%d per page, %d pages)" % (ui.ROWS_PER_PAGE, len(v.pages)))
check("history-numbers-across-pages", v.number(12) is rows[11] and v.number(51) is None and v.number(0) is None)
last_row_bottom = ui.LIST_Y + ui.ROWS_PER_PAGE * ui.ROW_H
check("history-rows-above-box", last_row_bottom <= ui.INPUT_Y - 24 + 8, "(%d)" % last_row_bottom)
date_w = d.textlength(ui._when(time.time()), font=ui.F_HINT)
title_room = ui.W - ui.M - date_w - 40 - (ui.M + 100)
longest = max(d.textlength(ui._fit(d, "● " + r.title, ui.F_ASK, title_room), font=ui.F_ASK) for r in rows)
check("history-title-stops-before-date", ui.M + 100 + longest < ui.W - ui.M - date_w,
      "(%d < %d)" % (ui.M + 100 + longest, ui.W - ui.M - date_w))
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
hv = ui.HistoryView(store.get(cid), store.messages(cid))
heights = [sum(h for _, _, h in p) for p in hv.pages]
check("history-read-pages-fit", max(heights) <= ui.INPUT_Y - 24 - ui.BODY_Y and len(hv.pages) > 3,
      "(%d pages, tallest %d px)" % (len(hv.pages), max(heights)))
check("history-read-no-label-last", all(p[-1][1] is not ui.F_YOU_B for p in hv.pages if p))
check("history-read-no-gap-first", all(p[0][1] is not None for p in hv.pages if p))
ui.view = hv
save("history_read", ui.screen_image(""))

# 9. Keyboard additions (2026-11-02): Help, the list highlight, the count
for page_no, page in enumerate(ui.HelpView().pages):
    y = ui.LIST_Y
    for title, help_rows in page:
        y += 50
        for k, desc in help_rows:
            kw = d.textlength(k, font=ui.F_YOU_B)
            dw = d.textlength(desc, font=ui.F_YOU)
            check("help-key-fits:%s" % k[:16], kw <= ui.HELP_KEY_W - 20, "(%d px)" % kw)
            check("help-text-uncut:%s" % desc[:20], dw <= ui.W - 2 * ui.M - ui.HELP_KEY_W, "(%d px)" % dw)
            y += ui.HELP_ROW_H
        y += 22
    check("help-page-%d-above-box" % (page_no + 1), y <= ui.INPUT_Y - 24 - 40, "(ends at %d)" % y)
check("help-footer-fits", d.textlength("F1 ose Esc  mbyll · close          Kutia bosh · Empty box:  ENTER / BACKSPACE  "
                                       "faqet · pages", font=ui.F_FOOT) <= room)
for s_ in (ui.HELP_STATUS, ui.F2_WHERE, ui.CHOOSE_FIRST, ui.SESSION_RESTORED, ui.DRAFT_BACK):
    check("kb-status-fits:%s" % s_[:24], d.textlength(s_, font=ui.F_STATUS) <= room)
check("not-saved-fits", d.textlength("⚠ " + ui.NOT_SAVED, font=ui.status_font(d, ui.NOT_SAVED)) <= room)
ui.view = ui.HelpView()
save("help_everywhere", ui.screen_image(""))
ui.view = ui.HelpView(in_history=True)
save("help_history", ui.screen_image(""))
v = ui.HistoryList(rows, rows[0].id)
v.sel = 3
ui.view = v
check("highlight-pointer-in-margin", ui.M - 62 >= 16)
save("history_highlight", ui.screen_image(""))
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
    err = s in ui.ERRORS
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("model-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
for name, t in (("models-footer", ui.MODELS_FOOT), ("models-footer-2", ui.MODELS_FOOT_2)):
    check(name, d.textlength(t, font=ui.F_FOOT) <= room, "(%d of %d px)" % (d.textlength(t, font=ui.F_FOOT), room))
home_line = "Modeli · Model:  %s          F3  /m  ndrysho · change" % ui._short(far, 40)
check("home-model-line-fits", d.textlength(home_line, font=ui.F_HINT) <= room,
      "(%d px)" % d.textlength(home_line, font=ui.F_HINT))
check("models-rows-fit", ui.LIST_Y + ui.MODEL_ROWS * ui.MODEL_ROW_H <= ui.INPUT_Y - 24 and ui.MODEL_ROWS >= 6,
      "(%d rows)" % ui.MODEL_ROWS)
y = ui.LIST_Y                                     # Help, first page, with the new row
for title, hrows in ui.HelpView().pages[0]:
    y += 50 + len(hrows) * ui.HELP_ROW_H + 22
check("help-fits-with-models-row", y <= ui.INPUT_Y - 24, "(%d of %d)" % (y, ui.INPUT_Y - 24))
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
              ui.lib_status("rebuilt-some", n=280, m=20), ui.lib_status("importing", far_pdf) + "  pjesa · part 4800/6000",
              ui.LIB_OPENING, ui.LIB_HINT, ui.LIB_EMPTY_HINT, ui.LIB_OFF, ui.LIB_NO_NUMBER, ui.LIB_NEED_NAME,
              ui.LIB_ONLY_DOCS, ui.LIB_KEPT, ui.LIB_ERROR, ui.LIB_CONFIRM_REBUILD, ui.LIB_REBUILDING,
              ui.IMPORT_OPENING, ui.IMPORT_HINT, ui.IMPORT_NONE, ui.confirm_text(far_pdf)]
for s in lib_texts:
    err = s in ui.ERRORS
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("library-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
for name, t in (("library-footer", ui.LIB_FOOT), ("library-footer-2", ui.LIB_FOOT_2),
                ("import-footer", ui.IMPORT_FOOT), ("import-footer-2", ui.IMPORT_FOOT_2)):
    check(name, d.textlength(t, font=ui.F_FOOT) <= room, "(%d of %d px)" % (d.textlength(t, font=ui.F_FOOT), room))
y = ui.LIST_Y
for title, hrows in ui.HelpView().pages[0]:
    y += 50 + len(hrows) * ui.HELP_ROW_H + 22
check("help-fits-with-library-row", y <= ui.INPUT_Y - 24, "(%d of %d)" % (y, ui.INPUT_Y - 24))
counter = "·  %d dokumente · documents (F4)" % 300
pg = "faqja %d/%d · page %d/%d" % (12, 12, 12, 12)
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
save("import_list", ui.screen_image("", ui.lib_status("importing", far_pdf) + "  faqja · page 40/1500"))

# installing a model from USB (2026-11-03): statuses, footers, the screen
far_model = "a-really-long-model-name-from-a-usb-stick:q4_k_m"
mi_texts = [ui.mi_status(k, far_model, 100) for k in (
    "copy", "verify", "upload", "create", "installed", "replace", "unchecked", "malformed", "unsupported",
    "split", "safetensors", "checksum", "removed", "disk", "cancelled", "ollama", "offline", "too-large",
    "name", "verify-failed", "error")]
mi_texts += [ui.USB_OPENING, ui.USB_NONE, ui.USB_HINT, ui.USB_NOT_THIS, ui.USB_STOPPING]
for s in mi_texts:
    err = s in ui.ERRORS
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("model-usb-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
for name, t in (("usb-footer", ui.USB_FOOT), ("usb-footer-2", ui.USB_FOOT_2),
                ("models-footer-usb", ui.MODELS_FOOT), ("models-footer-usb-2", ui.MODELS_FOOT_2)):
    check(name, d.textlength(t, font=ui.F_FOOT) <= room, "(%d of %d px)" % (d.textlength(t, font=ui.F_FOOT), room))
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
    err = s in ui.ERRORS
    text, font = ("⚠ " + s, ui.status_font(d, s)) if err else (s, ui.F_STATUS)
    check("resume-status-fits:%s" % s[:24], d.textlength(text, font=font) <= room,
          "(%d px%s)" % (d.textlength(text, font=font), ", error" if err else ""))
ui.view = None
store.close()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
