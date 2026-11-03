"""Security and privacy checks, no model needed: python3 tests/security_test.py
(exit code 1 on any failure)."""
import os, re, socket, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

# A proxy in the environment, set BEFORE Noah is imported, as it would be in a
# shell or a container that has one.
proxy_hits = []
psock = socket.socket()
psock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
psock.bind(("127.0.0.1", 0))
psock.listen(5)
PROXY = "http://127.0.0.1:%d" % psock.getsockname()[1]
for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
    os.environ[k] = PROXY
os.environ.pop("NO_PROXY", None)
os.environ.pop("no_proxy", None)
os.environ.pop("NOAH_LOG_TEXT", None)


def proxy_loop():
    while True:
        try:
            c, _ = psock.accept()
        except OSError:
            return
        proxy_hits.append(c.recv(4096).split(b"\r\n")[0])
        c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        c.close()


threading.Thread(target=proxy_loop, daemon=True).start()

import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)
import assistant  # noqa: E402
import noah_ui as ui  # noqa: E402

fails = []
SOFTWARE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(SOFTWARE)


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


# 1. Calls to the local model never go through a proxy (they carry the
#    user's question). A fake local "ollama" answers; the proxy must see nothing.
local_hits = []


class FakeOllama(BaseHTTPRequestHandler):
    def do_POST(self):
        local_hits.append(self.path)
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b'{"response": "GENERAL"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
threading.Thread(target=srv.serve_forever, daemon=True).start()
for host in ("localhost", "127.0.0.1"):
    assistant.OLLAMA = "http://%s:%d" % (host, srv.server_address[1])
    local_hits.clear()
    proxy_hits.clear()
    label = assistant._label("Label it.", "my private medical question")
    check("local-call-skips-proxy:%s" % host, local_hits == ["/api/generate"] and not proxy_hits
          and label == "GENERAL", "(local %r, proxy %r)" % (local_hits, proxy_hits))
srv.shutdown()

# 2. Questions and answers stay out of the system journal unless a developer
#    turns that on.
check("log-text-off-by-default", ui.LOG_TEXT is False)
check("log-shows-size-only", ui._private("my chest hurts") == "<14 chars>")
out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import stubs, "
                      "noah_ui; print(noah_ui._private('x y'))" % os.path.dirname(os.path.abspath(__file__))],
                     env=dict(os.environ, NOAH_LOG_TEXT="1"), capture_output=True, text=True, cwd=SOFTWARE)
check("log-text-opt-in", out.stdout.strip().endswith("'x y'"), "(%r)" % out.stdout.strip()[-20:])

seen = []


def fake_converse(text, conv):
    return assistant.Reply("The answer mentions chest pain.", "Is the pain spreading?")


real_converse = assistant.converse
assistant.converse = fake_converse
import io, contextlib  # noqa: E402
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ui.send("I think I have chest pain")
assistant.converse = real_converse
log = buf.getvalue()
check("send-logs-no-content", "chest" not in log and "spreading" not in log and "chars>" in log,
      "(%r)" % log.strip()[:120])

# 3. Input is cleaned before the pipeline uses it, whoever calls it.
check("control-chars-removed", assistant.clean_message("hi\x1b[2J\x00there\nok") == "hi [2J there\nok")
check("length-capped", len(assistant.clean_message("a" * 10000)) == assistant.MAX_MESSAGE_CHARS)
got = []
real_inner = assistant._converse
assistant._converse = lambda q, c: got.append(q) or assistant.Reply("x")
assistant.converse("what\x07 is\x1b this", assistant.Conversation())
assistant._converse = real_inner
check("converse-uses-clean-text", got == ["what  is  this"], "(%r)" % got)

# 4. No credentials in the repository, and no shell commands built from text.
CRED = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_|glpat-|xox[bap]-|AKIA[0-9A-Z]{16}"
                  r"|sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30}|-----BEGIN [A-Z ]*PRIVATE KEY")
hits, shell = [], []
for root, dirs, files in os.walk(REPO):
    dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "shots") and not d.startswith("results_")]
    for f in files:
        if not f.endswith((".py", ".md", ".sh", ".service", ".conf", ".txt", ".json")):
            continue
        p = os.path.join(root, f)
        try:
            text = open(p, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if f != "security_test.py" and CRED.search(text):   # (this file holds the patterns)
            hits.append(os.path.relpath(p, REPO))
        if f.endswith(".py") and f != "security_test.py" and re.search(r"shell\s*=\s*True|os\.system\(|os\.popen\(", text):
            shell.append(os.path.relpath(p, REPO))
check("no-credentials-in-repo", not hits, "(%s)" % ", ".join(hits))
# the UI runs as root: it starts systemctl by full path, not whatever is on PATH
check("systemctl-full-path", ui.SYSTEMCTL.startswith("/") or not os.path.exists("/usr/bin/systemctl"),
      "(%s)" % ui.SYSTEMCTL)
check("no-shell-commands", not shell, "(%s)" % ", ".join(shell))

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
