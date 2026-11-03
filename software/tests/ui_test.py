"""Drive the real noah_ui main loop with a fake panel and a pseudo-terminal
keyboard, saving a PNG of the screen at each step: python3 tests/ui_test.py"""
import glob, os, pty, sys, threading, time, traceback, _thread
import stubs  # noqa: F401  (hardware stand-ins, must come first)

OUT = os.path.join(stubs.TEST_DIR, "shots")
os.makedirs(OUT, exist_ok=True)
for f in glob.glob(os.path.join(OUT, "*.png")):
    os.remove(f)

master, slave = pty.openpty()
os.dup2(slave, 0)                                # the UI reads its "keyboard" here

import assistant  # noqa: F401  (the version under test, before noah_ui puts
import noah_ui as ui  # /home/aldo first on sys.path)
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
notes = []
failures = []


def expect(name, ok, detail=""):
    print("[test] CHECK %s %s %s" % ("OK" if ok else "FAIL", name, detail), flush=True)
    if not ok:
        failures.append(name)


def settle(quiet=1.5, timeout=120):
    """Wait until the screen has had no refresh for `quiet` seconds."""
    t0, n, last = time.time(), len(EPD.log), time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.1)
        if len(EPD.log) != n:
            n, last = len(EPD.log), time.time()
        elif time.time() - last >= quiet:
            return


def snap(name):
    settle()
    p = EPD.snap(OUT, name)
    notes.append(p)
    print("[test] shot %s" % p, flush=True)


def typ(text, gap=0.03):
    for ch in text:
        os.write(master, ch.encode())
        time.sleep(gap)


def key(b, wait=0.3):
    os.write(master, b)
    time.sleep(wait)


def ask(text, name, timeout=400):
    typ(text)
    key(b"\r", 0.8)
    snap(name + "_thinking")
    replied.wait(timeout)
    snap(name)


def driver():
    try:
        while not ui.READY.is_set():
            time.sleep(0.5)                      # boot: warm-up, then the GC16 home
        snap("home")
        typ("How long will it take me to get th")
        snap("typing_idle_flush")                # letters show after a pause
        typ("ere?")
        snap("typing_full")
        key(b"\r", 0.8)
        snap("clarify_thinking")
        replied.wait(400)
        snap("clarify_question")
        ask("From Tirana to Durres by car, leaving at 8 in the morning.", "clarify_answer")
        # a long message: the box grows to 4 lines, then scrolls
        typ("This is a deliberately long message to check that the text box grows "
            "line by line as I type, and that once it reaches four lines it scrolls "
            "instead of covering the answer above it. It keeps going for a while "
            "longer so that the earliest words have to scroll out of view at the top "
            "of the box, with a marker showing that there is more text hidden above.")
        snap("long_input_scrolls")
        key(b"\x1b", 0.6)                        # ESC clears the box
        # editing: arrows (if the keyboard has them) and character backspace
        typ("helo wrld")
        key(b"\x1b[D" * 4, 0.2)                  # 4x LEFT: cursor before "wrld"... then
        key(b"\x1b[D", 0.2)                      # one more: right after "helo"
        key(b"\x1b[D", 0.2)
        typ("l")                                 # -> "hello wrld"
        key(b"\x1b[F", 0.2)                      # END
        key(b"\x1b[D" * 3, 0.2)
        typ("o")                                 # -> "hello world"
        key(b"\x1b[F", 0.2)
        typ("!!")
        key(b"\x7f", 0.2)                        # one char back -> "hello world!"
        snap("editing_hello_world")
        key(b"\x1b", 0.6)
        # Albanian, typed byte by byte so ë/ç arrive split across reads
        for ch in "Përshkruaj historinë e Shqipërisë me shumë detaje, çdo shekull.":
            for b in ch.encode():
                os.write(master, bytes([b]))
                time.sleep(0.02)
        snap("albanian_typed")
        key(b"\r", 0.8)
        replied.wait(500)
        snap("albanian_answer_p1")
        key(b"\r", 1.0)                          # empty ENTER: next page
        snap("albanian_answer_p2")
        key(b"\x7f", 1.0)                        # empty BACKSPACE: previous page
        snap("albanian_answer_back_p1")
        expect("empty-backspace-goes-back", ui.view.page == 0, "(page %d)" % ui.view.page)
        # a held BACKSPACE that empties the box must not go on to turn pages
        if len(ui.view.pages) >= 2:
            key(b"\r", 1.0)                      # to page 2
            settle()
            typ("ab")
            key(b"\x7f" * 8, 1.0)                # 2 deletes + 6 key repeats, one burst
            settle()
            expect("held-backspace-keeps-page", ui.view.page == 1, "(page %d)" % ui.view.page)
            key(b"\x7f", 1.0)                    # a fresh press on the empty box
            settle()                             # still goes back
            expect("fresh-backspace-goes-back", ui.view.page == 0, "(page %d)" % ui.view.page)
        else:
            print("[test] SKIP held-backspace (the answer has one page)", flush=True)
        # failure: model unreachable -> text kept, then resend with ENTER
        good = ui.assistant.OLLAMA
        ui.assistant.OLLAMA = "http://127.0.0.1:9"
        ask("What is the capital of Spain?", "failed_text_kept")
        ui.assistant.OLLAMA = good
        key(b"\r", 0.8)
        replied.wait(400)
        snap("resent_after_failure")
        # direct answer, no follow-up
        ask("What is the capital of France?", "direct_answer")
        # new conversation
        typ("/re")
        key(b"\r", 1.0)
        snap("new_conversation")
        ask("What did I ask you before?", "after_new_conversation")
    except Exception:
        traceback.print_exc()
        failures.append("driver crashed")
    finally:
        modes = {}
        for m, x, y, w, h in EPD.log:
            kind = "full" if (w, h) == (ui.W, ui.H) else ("zone" if y >= ui.INPUT_Y and y + h <= ui.INPUT_Y + ui.INPUT_H else "half/area")
            modes[(m, kind)] = modes.get((m, kind), 0) + 1
        print("[test] refreshes by (mode, area): %s" % modes, flush=True)
        print("[test] DONE, %d shots" % len(notes), flush=True)
        _thread.interrupt_main()


threading.Thread(target=driver, daemon=True).start()
ui.main()
print("[test] %s" % ("ALL CHECKS PASS" if not failures else "FAILED: " + ", ".join(failures)), flush=True)
sys.exit(1 if failures else 0)
