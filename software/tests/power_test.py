"""Power button, panel loss and time budget checks, with the fake panel and
no model calls: python3 tests/power_test.py (exit code 1 on any failure)."""
import subprocess, sys, threading, time
import stubs  # noqa: F401  (hardware stand-ins, must come first)

import assistant
import noah_ui as ui

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


# 1. A long press while Noah is thinking is acted on at once, not after the
#    answer. converse is replaced by a slow stand-in.
calls = []
real_handle = ui._handle_off_request


def fake_handle(source):
    calls.append((source, time.monotonic()))
    ui._off_req[0] = None
    return False                                 # as if the power-off was refused


def slow_converse(text, conv):
    time.sleep(6)
    return assistant.Reply("done")


ui._handle_off_request = fake_handle
assistant.converse, real_converse = slow_converse, assistant.converse
box = {}
t = threading.Thread(target=lambda: box.setdefault("reply", ui.send("hello")))
t.start()
time.sleep(1.0)
pressed = time.monotonic()
ui._off_req[0] = "button"
t.join(15)
assistant.converse = real_converse
ui._handle_off_request = real_handle
check("off-while-thinking-handled", bool(calls) and calls[0][0] == "button")
check("off-while-thinking-fast", bool(calls) and calls[0][1] - pressed < 1.0,
      "(%.2fs after the press)" % (calls[0][1] - pressed if calls else -1))
check("answer-still-arrives-after-refused-off",
      getattr(box.get("reply"), "body", None) == "done")

# 2. A refused power-off returns, clears the request and keeps Noah running;
#    an accepted one exits.
class Exited(Exception):
    pass


def fake_exit(code):
    raise Exited(code)


real_run, real_exit, real_sleep = ui.subprocess.run, ui.os._exit, ui.time.sleep
ui.os._exit, ui.time.sleep = fake_exit, (lambda s: None)
ui.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "inhibited")
ui._off_req[0] = "button"
n_before = len(ui.EPD.log)
try:
    r = ui._handle_off_request("button")
    check("refused-off-returns", r is False and ui._off_req[0] is None)
    check("refused-off-drew-off-screen", len(ui.EPD.log) > n_before)
except Exited:
    check("refused-off-returns", False, "(it exited)")
ui.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, "", "")
try:
    ui._handle_off_request("button")
    check("accepted-off-exits", False, "(it returned)")
except Exited:
    check("accepted-off-exits", True)
ui.subprocess.run, ui.os._exit, ui.time.sleep = real_run, real_exit, real_sleep

# 3. No panel at start: the UI waits instead of exiting, retries the panel,
#    and a long press during the wait still reaches the power-off path.
saved = ui.EPD
attempts = []


def flaky_eink():
    attempts.append(1)
    if len(attempts) < 2:
        raise OSError("HRDY timeout")
    return saved


ui.EPD, assistant.EPD = None, None
real_eink = assistant.EInk
assistant.EInk = flaky_eink
ui._wait_for_panel(retry_s=0.3)
check("panel-retried-until-up", ui.EPD is saved and len(attempts) == 2)

ui.EPD = None
assistant.EInk = lambda: (_ for _ in ()).throw(OSError("still dead"))


class Stop(Exception):
    pass


def stop_handle(source):
    raise Stop(source)


ui._handle_off_request = stop_handle
ui._off_req[0] = "button"
try:
    ui._wait_for_panel(retry_s=0.3)
    check("off-while-panel-dead", False, "(wait returned)")
except Stop as e:
    check("off-while-panel-dead", str(e) == "button")
ui._handle_off_request, ui._off_req[0] = real_handle, None
ui.EPD = assistant.EPD = saved
assistant.EInk = real_eink

# 4. Ctrl+C is a plain key now and does nothing.
check("ctrl-c-ignored", ui.keys("\x03") == [])

# 5. The per-message time budget cuts every call's timeout.
assistant._deadline[0] = time.monotonic() + 30
cap = assistant._tmo(300)[1]
check("budget-caps-timeout", 25 < cap <= 30, "(%.1fs)" % cap)
assistant._deadline[0] = time.monotonic() + 2
try:
    assistant._tmo(60)
    check("budget-spent-raises", False)
except TimeoutError:
    check("budget-spent-raises", True)
assistant._deadline[0] = None
check("no-message-no-budget", assistant._tmo(60) == (10, 60))

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
