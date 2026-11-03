"""E-ink refreshes per action on the new screens (Models, USB install,
Library, Import, resuming), through the real keyboard loop with the
simulated panel and a fake ollama: how many refreshes, which waveform, how
much of the panel, and the panel time that costs on the device (from the
device timings: a GC16 half 2.75 s, a full DU 0.45 s, an A2 or DU sliver
0.2 s).   python3 tests/perf/eink_audit.py OUT.json"""
import json, os, pty, sys, tempfile, threading, time, _thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)
WORK = tempfile.mkdtemp(prefix="noah-eink-")
for k, v in (("NOAH_HISTORY_DB", "history.db"), ("NOAH_SESSION_FILE", "session.json"),
             ("NOAH_SETTINGS", "settings.json"), ("NOAH_LIBRARY_DIR", "library"), ("NOAH_IMPORT_DIR", "staging")):
    os.environ[k] = os.path.join(WORK, v)
import stubs  # noqa: E402,F401
import assistant, models, retrieval, library  # noqa: E402
from testpdf import pdf_bytes  # noqa: E402

OUT = sys.argv[1]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        d = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)

    def do_GET(self):
        if self.path == "/api/tags":
            return self._send({"models": [dict(name=n, size=2e9, details=dict(family="llama", parameter_size="3B"))
                                          for n in ("llama3.2:3b", "qwen2.5:0.5b", "nomic-embed-text:latest")]})
        return self._send({"models": [], "version": "0.40.11"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        name = body.get("model", "")
        if self.path == "/api/show":
            return self._send({"capabilities": ["embedding"] if "embed" in name else ["completion"]})
        if self.path == "/api/embed":
            return self._send({"embeddings": [[1.0] + [0.0] * 7 for _ in body.get("input", [])]})
        if self.path == "/api/chat":
            return self._send({"message": {"content": "An answer."}})
        return self._send({"response": "GENERAL"})


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
models.OLLAMA = assistant.OLLAMA = retrieval.OLLAMA = "http://127.0.0.1:%d" % srv.server_address[1]
lib = library.Library(os.environ["NOAH_LIBRARY_DIR"])
for i in range(3):
    p = os.path.join(WORK, "doc%d.pdf" % i)
    open(p, "wb").write(pdf_bytes(["Document %d about the pump and the valve. " % i * 20]))
    lib.import_pdf(p)
lib.close()
open(os.path.join(WORK, "library", "inbox", "new.pdf"), "wb").write(pdf_bytes(["A new manual. " * 40]))

master, slave = pty.openpty()
os.dup2(slave, 0)
import noah_ui as ui  # noqa: E402
EPD = ui.EPD
ui.library.mount_usb = lambda: []
ui.library.unmount_usb = lambda pts: None
COST = {ui.MODE_GC16: 2.75, ui.MODE_DU: 0.45, ui.MODE_A2: 0.2}
rows = []


def settle(quiet=0.6):
    n, last = len(EPD.log), time.time()
    while time.time() - last < quiet:
        time.sleep(0.05)
        if len(EPD.log) != n:
            n, last = len(EPD.log), time.time()


def act(label, keys, wait=0.6, typed=False):
    start = len(EPD.log)
    for k in keys:
        os.write(master, k.encode())
        time.sleep(0.02 if typed else 0.05)
    time.sleep(1.0 if typed else wait)
    settle()
    log = EPD.log[start:]
    secs = 0.0
    for mode, x, y, w, h in log:
        full = w * h >= ui.W * ui.H * 0.4
        secs += COST.get(mode, 0.45) if (full or mode == ui.MODE_GC16) else 0.2
    rows.append(dict(action=label, refreshes=len(log),
                     gc16=sum(1 for m, *_ in log if m == ui.MODE_GC16),
                     du=sum(1 for m, *_ in log if m == ui.MODE_DU),
                     a2=sum(1 for m, *_ in log if m == ui.MODE_A2),
                     panel_share=round(sum(w * h for _, _, _, w, h in log) / (ui.W * ui.H), 2),
                     device_s=round(secs, 1)))
    print("%-34s %s" % (label, rows[-1]), flush=True)


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        settle()
        act("type a word", "hello", typed=True)
        os.write(master, b"\x15")
        settle()
        act("F3 open Models", ["\x1b[[C"])
        act("Down (highlight)", ["\x1b[B"])
        act("Down again", ["\x1b[B"])
        act("Up", ["\x1b[A"])
        act("type a wrong number + ENTER", ["9", "\r"], typed=True)
        act("/u USB screen (empty)", ["/", "u", "\r"], typed=True)
        act("ESC back to Models", ["\x1b"])
        act("switch model (ENTER on highlight)", ["\x1b[B", "\x1b[B", "\r"], wait=1.5)
        act("F4 open Library", ["\x1b[[D"])
        act("toggle doc 1 (number + ENTER)", ["1", "\r"], typed=True)
        act("Down in Library", ["\x1b[B"])
        act("/i Import screen", ["/", "i", "\r"], typed=True)
        act("import 1 (small PDF)", ["1", "\r"], wait=2.0, typed=True)
        act("ESC to Library", ["\x1b"])
        act("ESC back", ["\x1b"])
        act("ask with documents", list("How does the valve work?") + ["\r"], wait=2.0, typed=True)
        act("Ctrl+H History", ["\x08"])
        act("open conversation 1", ["1", "\r"], typed=True)
        act("ESC to list", ["\x1b"])
        act("ESC back", ["\x1b"])
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        json.dump(rows, open(OUT, "w"), indent=1)
        _thread.interrupt_main()


threading.Thread(target=driver, daemon=True).start()
try:
    ui.main()
except KeyboardInterrupt:
    pass
srv.shutdown()
print("AUDIT DONE", flush=True)
os._exit(0)
