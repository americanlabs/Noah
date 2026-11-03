"""A wall clock change is not a wake; a real sleep still is.

On the device the first internet time sync moved the wall clock, and the main
loop took it for a wake: an extra full redraw and the keys of that moment
dropped (HIL test 2026-11-06). This drives the real main loop with a fake
panel and keyboard, jumps the wall clock both ways, then jumps the clock that
counts sleep.   python3 tests/clock_test.py"""
import os, pty, sys, threading, time, traceback, _thread
import stubs  # noqa: F401  (hardware stand-ins, must come first)

master, slave = pty.openpty()
os.dup2(slave, 0)                                # the UI reads its "keyboard" here

import assistant  # noqa: F401
import noah_ui as ui
EPD = ui.EPD
failures = []
_real_time = time.time
_real_boot = getattr(ui, "_since_boot", time.monotonic)
offset = {"wall": 0.0, "boot": 0.0}


class _Clock:
    """The time module as noah_ui sees it, with a movable wall clock."""
    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return _real_time() + offset["wall"]


ui.time = _Clock()
ui._since_boot = lambda: _real_boot() + offset["boot"]
said = []
_print = print


def watch(*a, **k):
    said.append(" ".join(str(x) for x in a))
    _print(*a, **k)


ui.print = watch


def expect(name, ok, detail=""):
    _print("[test] CHECK %s %s %s" % ("OK" if ok else "FAIL", name, detail), flush=True)
    if not ok:
        failures.append(name)


def settle(quiet=1.5, timeout=60):
    t0, n, last = _real_time(), len(EPD.log), _real_time()
    while _real_time() - t0 < timeout:
        time.sleep(0.1)
        if len(EPD.log) != n:
            n, last = len(EPD.log), _real_time()
        elif _real_time() - last >= quiet:
            return


def wakes():
    return sum("wake detected" in s for s in said)


def typ(text):
    for ch in text:
        os.write(master, ch.encode())
        time.sleep(0.03)


def driver():
    try:
        while not ui.READY.is_set():
            time.sleep(0.5)                      # boot: warm-up, then the GC16 home
        settle()
        for name, jump in (("forward", 3600.0), ("back", -7200.0)):
            n, w = len(EPD.log), wakes()
            typ("abc")
            offset["wall"] += jump               # an NTP correction mid-typing
            typ("def")
            time.sleep(2.0)
            settle()
            deep = [m for m, *_ in EPD.log[n:] if m == ui.MODE_GC16]   # the wake redraw
            expect("wall-%s-not-a-wake" % name, wakes() == w, "(%d wake lines)" % (wakes() - w))
            expect("wall-%s-no-deep-redraw" % name, not deep, "(%d GC16 refreshes)" % len(deep))
            expect("wall-%s-keys-kept" % name, _last_saved[0].endswith("abcdef"), "(box %r)" % _last_saved[0])
            os.write(master, b"\x1b")            # ESC clears the box
            time.sleep(0.6)
            settle()
        w = wakes()
        offset["boot"] += 120.0                  # two minutes asleep
        time.sleep(1.5)
        settle()
        expect("sleep-still-wakes", wakes() == w + 1, "(%d wake lines)" % (wakes() - w))
    except Exception:
        traceback.print_exc()
        failures.append("driver crashed")
    finally:
        _thread.interrupt_main()


_last_saved = [""]                               # the text box, as the loop saves it
_save = ui.save_session


def save_session(buf, cur):
    _last_saved[0] = buf
    return _save(buf, cur)


ui.save_session = save_session
threading.Thread(target=driver, daemon=True).start()
try:
    ui.main()
except KeyboardInterrupt:
    pass
_print("[test] %s" % ("ALL CHECKS PASS" if not failures else "FAILED: " + ", ".join(failures)), flush=True)
sys.exit(1 if failures else 0)
