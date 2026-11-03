"""History screens, driven through the real UI loop with a pseudo-terminal
keyboard, the fake panel and a fake model (no hardware, no ollama):
python3 tests/history_ui_test.py   (PNGs in shots/history_*, exit 1 on failure)"""
import glob, os, pty, sys, threading, time, traceback, _thread
import stubs  # noqa: F401  (hardware stand-ins, must come first)

OUT = os.path.join(stubs.TEST_DIR, "shots")
os.makedirs(OUT, exist_ok=True)
for f in glob.glob(os.path.join(OUT, "*_history_*.png")):
    os.remove(f)

master, slave = pty.openpty()
os.dup2(slave, 0)                                # the UI reads its "keyboard" here

import assistant  # noqa: E402


class Resp:
    status_code = 200

    def __init__(self, data):
        self._d = data

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


answers = {"capital": "Canberra is the capital of Australia.",
           "story": "\n\n".join("Paragraph %d of a long story about a lighthouse keeper "
                                "who counts the ships that pass each night." % i
                                for i in range(1, 30)),
           "egg": "Boil it for nine minutes, then cool it in cold water."}


def fake_post(url, *a, json=None, **k):
    if url.endswith("/api/generate"):            # classifier and warm-up
        return Resp({"response": "GENERAL"})
    text = json["messages"][-1]["content"].lower()
    key = next((k for k in answers if k in text), "egg")
    return Resp({"message": {"content": answers[key]}})


assistant.requests.post = fake_post
import noah_ui as ui  # noqa: E402

EPD = ui.EPD
fails, notes = [], []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


def settle(quiet=0.8, timeout=60):
    t0, n, last = time.time(), len(EPD.log), time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.05)
        if len(EPD.log) != n:
            n, last = len(EPD.log), time.time()
        elif time.time() - last >= quiet:
            return


def snap(name):
    settle()
    notes.append(EPD.snap(OUT, "history_" + name))


def typ(text):
    for ch in text:
        os.write(master, ch.encode())
        time.sleep(0.01)


def enter(text="", wait=0.6):
    typ(text)
    os.write(master, b"\r")
    time.sleep(wait)
    settle()


def refreshes_since(n0):
    return EPD.log[n0:]


def zone_only(entries):
    return entries and all(y >= ui.INPUT_Y for m, x, y, w, h in entries)


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.2)                      # boot: warm-up, then the home screen
        settle()
        # empty state
        enter("/h")
        check("empty-list", isinstance(ui.view, ui.HistoryList) and ui.view.rows == [])
        snap("empty")
        enter("/b")
        check("back-to-home", ui.view is None)
        # three conversations, saved on their own
        enter("What is the capital of Australia?")
        enter("And how do I boil an egg?")
        enter("/re")
        enter("Tell me a long story")
        enter("/re")
        enter("How do I boil an egg?")
        store = ui.HISTORY
        rows = store.list_recent()
        check("saved-automatically", len(rows) == 3 and rows[0].title == "How do I boil an egg?"
              and store.get(rows[2].id).message_count == 4, "(%r)" % [r.title for r in rows])
        # the list, newest first, the one in progress marked
        enter("/h")
        check("list-newest-first", [r.title for r in ui.view.rows] ==
              ["How do I boil an egg?", "Tell me a long story", "What is the capital of Australia?"])
        check("list-marks-current", ui.view.current_id == ui.CONV.history_id == rows[0].id)
        snap("list")
        # a wrong number: only the status strip changes
        n0 = len(EPD.log)
        enter("9")
        check("wrong-number-status-only", zone_only(refreshes_since(n0)) and
              ui.view.__class__ is ui.HistoryList, "(%d refreshes)" % len(refreshes_since(n0)))
        snap("wrong_number")
        # open the long one: read it, page through it
        n0 = len(EPD.log)
        enter("2")
        check("open-conversation", isinstance(ui.view, ui.HistoryView)
              and ui.view.info.title == "Tell me a long story" and len(ui.view.pages) > 1)
        check("open-uses-deep-repaint", any(m == ui.MODE_GC16 for m, *_ in refreshes_since(n0)))
        snap("read_p1")
        enter("")                                 # empty ENTER: next page
        check("read-next-page", ui.view.page == 1)
        snap("read_p2")
        os.write(master, b"\x7f")                 # empty BACKSPACE: previous page
        time.sleep(0.6)
        settle()
        check("read-previous-page", ui.view.page == 0)
        # rename from inside: only the header band and the status strip change
        n0 = len(EPD.log)
        enter("/r Lighthouse story")
        new = refreshes_since(n0)
        check("rename-in-view", store.get(ui.view.id).title == "Lighthouse story"
              and ui.view.info.title == "Lighthouse story")
        check("rename-minimal-refresh", all(h <= 140 or y >= ui.INPUT_Y for m, x, y, w, h in new),
              "(%r)" % [(y, h) for m, x, y, w, h in new])
        snap("renamed")
        # back to the list, rename there by number
        enter("/b")
        check("back-to-list", isinstance(ui.view, ui.HistoryList))
        enter("/r 3 Capital cities")
        check("rename-in-list", [r.title for r in ui.view.rows][2] == "Capital cities"
              and store.list_recent()[2].title == "Capital cities")
        n0 = len(EPD.log)
        enter("/r 3")                             # no name: an error, nothing renamed
        check("rename-needs-name", store.list_recent()[2].title == "Capital cities"
              and zone_only(refreshes_since(n0)))
        # delete with confirmation: "jo" keeps it, "po" deletes it
        enter("/d 3")
        check("delete-asks", ui._hist["confirm"] is not None)
        snap("delete_confirm")
        enter("jo")
        check("delete-cancelled", len(store.list_recent()) == 3 and ui._hist["confirm"] is None)
        enter("/d 3")
        enter("po")
        check("delete-confirmed", [r.title for r in store.list_recent()] ==
              ["How do I boil an egg?", "Lighthouse story"] and len(ui.view.rows) == 2)
        snap("deleted")
        # ESC on an empty box answers "delete it?" with no
        enter("/d 1")
        os.write(master, b"\x1b")
        time.sleep(0.6)
        settle()
        check("esc-cancels-delete", ui._hist["confirm"] is None and len(store.list_recent()) == 2)
        # continue an old conversation: its context comes back
        enter("2")
        lid = ui.view.id
        enter("Tell me the end of the story")
        check("continue-conversation", isinstance(ui.view, ui.View) and ui.CONV.history_id == lid
              and store.get(lid).message_count == 4
              and ui.CONV.turns[0]["user_en"] == "Tell me a long story")
        snap("continued")
        # deleting the conversation in progress starts a fresh one
        enter("/h")
        enter("/d 1")
        enter("po")
        check("delete-current-resets", ui.CONV.history_id is None and ui.CONV.turns == [])
        enter("/b")
        check("back-after-deleting-current-goes-home", ui.view is None)
        # a new conversation from the list
        enter("/h")
        enter("/re")
        check("new-from-list", ui.view is None and ui.CONV.history_id is None)
        # text that is not a number on the list is not sent to the model
        enter("/h")
        before = len(store.list_recent())
        enter("hello there")
        check("list-text-not-sent", isinstance(ui.view, ui.HistoryList)
              and len(store.list_recent()) == before)
        os.write(master, b"\x1b")                 # ESC: back
        time.sleep(0.6)
        settle()
        check("esc-back", ui.view is None)
        # delete everything: asks first, "jo" keeps it all, "po" clears it
        enter("Something new to keep")
        enter("/h")
        n = len(store.list_recent())
        enter("/d all")
        check("delete-all-asks", ui._hist["confirm"] is ui.ALL and n >= 1)
        snap("delete_all_confirm")
        enter("jo")
        check("delete-all-cancelled", len(store.list_recent()) == n)
        enter("/d all")
        enter("po")
        check("delete-all-done", store.list_recent() == [] and ui.view.rows == []
              and ui.CONV.history_id is None and ui.CONV.turns == [])
        snap("delete_all_done")
    except Exception:
        traceback.print_exc()
        fails.append("driver crashed")
    finally:
        print("[test] %d shots" % len(notes), flush=True)
        _thread.interrupt_main()


threading.Thread(target=driver, daemon=True).start()
ui.main()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
