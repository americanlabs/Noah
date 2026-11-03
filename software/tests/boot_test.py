"""Starting up: the home screen is drawn while the model loads, letters typed
meanwhile are kept, and a model that does not load still says so (2026-11-30).
    python3 tests/boot_test.py [fail]      (no model needed)"""
import os, pty, subprocess, sys, threading, time, _thread
import stubs  # noqa: F401  (hardware stand-ins, must come first)

FAIL = "fail" in sys.argv
session = os.path.join(stubs.TEST_DIR, "boot-test-session.json")
for p in (session, session + ".loading"):
    if os.path.exists(p):
        os.remove(p)
os.environ["NOAH_SESSION_FILE"] = session
os.environ["NOAH_MODEL"] = "tiny:1b"
master, slave = pty.openpty()
os.dup2(slave, 0)
import models
import noah_ui as ui
EPD, failures, order, statuses = ui.EPD, [], [], []
T0 = time.monotonic()
_input = ui.input_image


def input_image(buf, *a, **k):
    statuses.append((time.monotonic() - T0, buf, a[0] if a else k.get("status")))
    return _input(buf, *a, **k)


def startup(estimate=None):                      # a model that takes a while
    order.append(("load-start", time.monotonic() - T0))
    time.sleep(2.5)
    order.append(("load-end", time.monotonic() - T0))
    if FAIL:
        return "tiny:1b", "offline", "tiny:1b", False
    with models._lock:
        models._state["active"], models._state["resolved"] = "tiny:1b", True
    return "tiny:1b", None, "tiny:1b", True


_display = EPD._display


def display(mode, *a, **k):
    order.append(("mode%d" % mode, time.monotonic() - T0))
    return _display(mode, *a, **k)


def check(name, ok, detail=""):
    print("[test] CHECK %s %s %s" % ("OK" if ok else "FAIL", name, detail), flush=True)
    if not ok:
        failures.append(name)


def driver():
    try:
        while not any(k == "load-start" for k, _ in order):
            time.sleep(0.05)
        time.sleep(0.8)
        os.write(master, b"hello")               # typed while the model still loads
        ui.READY.wait(20)
        t_ready = time.monotonic() - T0
        time.sleep(2.5)
        deep = [t for k, t in order if k == "mode2"]
        end = next(t for k, t in order if k == "load-end")
        check("home-drawn-during-load", deep and deep[0] < end, "(%r load ends %.1f)" % (deep[:2], end))
        check("says-it-is-loading", any(s == ui.STARTING and t < end for t, _b, s in statuses))
        check("typed-text-kept", any(b == "hello" for t, b, _s in statuses if t >= t_ready - 0.1),
              "(%r)" % [b for _t, b, _s in statuses][-4:])
        if FAIL:
            check("failure-shown", any(s == ui.MODEL_FAILED for _t, _b, s in statuses))
        else:
            check("one-deep-redraw-only", len(deep) == 2, "(%d halves)" % len(deep))
            check("status-cleared", statuses[-1][2] != ui.STARTING)
            check("ready-soon-after-load", t_ready - end < 1.5, "(%.1f s)" % (t_ready - end))
    except Exception as e:
        failures.append("driver %r" % e)
    finally:
        _thread.interrupt_main()


if not FAIL:                                     # prewarm(): waits for ollama, never raises
    info = models.ModelInfo("tiny:1b", chat=True)
    tries, loaded = [0], []
    real = models.discover, models._load

    def discover(*a, **k):
        tries[0] += 1
        if tries[0] < 3:
            raise models.ModelError("offline")
        return [info]

    def load(m, timeout=None):
        loaded.append(m.name)

    def broken(m, timeout=None):
        raise models.ModelError("memory")

    models.discover, models._load = discover, load
    check("prewarm-waits-for-ollama", models.prewarm(5) is True and loaded == ["tiny:1b"])
    info.chat = False
    check("prewarm-never-a-search-model", models.prewarm(1) is False and loaded == ["tiny:1b"])
    info.chat = True
    models._load = broken
    check("prewarm-failure-is-quiet", models.prewarm(1) is False)
    models.discover, models._load = real
ui.input_image, models.startup, EPD._display = input_image, startup, display
threading.Thread(target=driver, daemon=True).start()
try:
    ui.main()
except KeyboardInterrupt:
    pass
if not FAIL and not failures:
    r = subprocess.run([sys.executable, os.path.abspath(__file__), "fail"], capture_output=True, text=True, timeout=120)
    print("\n".join(ln for ln in r.stdout.splitlines() if "[test]" in ln), flush=True)
    if r.returncode:
        failures.append("failed-model run")
print("[test] %s" % ("ALL CHECKS PASS" if not failures else "FAILED: " + ", ".join(failures)), flush=True)
os._exit(1 if failures else 0)
