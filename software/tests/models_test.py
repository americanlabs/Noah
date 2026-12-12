"""The model manager (models.py) and the Models screen, against a fake ollama
on localhost: discovery and details, which models can chat, switching,
failures that keep the old model, the choice kept across restarts, damaged
settings, the token correction, thinking models, History recording which
model answered (and its file upgrade), retrieval and translation unaffected,
and nothing ever leaving localhost. Then the Models screen through the real
keyboard loop. No real model, no network.
    python3 tests/models_test.py            (exit code 1 on any failure)
    python3 tests/models_test.py --real     also switch between two models
                                            installed in the real ollama"""
import ast, json, os, pty, re, sqlite3, stat, subprocess, sys, tempfile, threading, time, _thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS = os.path.dirname(os.path.abspath(__file__))
SOFTWARE = os.path.dirname(TESTS)
WORK = tempfile.mkdtemp(prefix="noah-models-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
os.environ.pop("NOAH_MODEL", None)
import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


# Every connection made from here on is recorded: Noah must only ever talk
# to this machine.
import urllib3.util.connection as _u3conn  # noqa: E402

hosts = []
_create = _u3conn.create_connection


def _recording_create(address, *a, **k):
    hosts.append(address[0])
    return _create(address, *a, **k)


_u3conn.create_connection = _recording_create

import assistant, history, models, retrieval  # noqa: E402

REAL = "--real" in sys.argv
REAL_OLLAMA = models.OLLAMA


# ---- the fake ollama ---------------------------------------------------------
def model(caps=("completion", "tools"), ctx=131072, size=2_000_000_000, family="llama",
          params="3.2B", quant="Q4_K_M", gen="ok", count=1.0, info=None, delay=0):
    return dict(caps=list(caps) if caps is not None else None, size=size, gen=gen, count=count,
                delay=delay, details=dict(format="gguf", family=family, parameter_size=params,
                                          quantization_level=quant),
                info=info if info is not None else {"%s.context_length" % family: ctx})


class Fake:
    models = {}
    loaded = set()
    log = []
    chat_text = "The answer."
    lock = threading.Lock()


def _gen_text(m, body):
    system = body.get("system") or ""
    if "Label" in system:
        text = "GENERAL" if "FIRSTAID or GENERAL" in system else "INFO"
    else:
        text = "ok"
    return ("<think>let me think about the label</think>" + text) if "thinking" in (m["caps"] or []) else text


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                                 # the client gave up (the timeout check)

    def do_GET(self):
        with Fake.lock:
            Fake.log.append((self.path, None))
        if self.path == "/api/tags":
            return self._send(200, {"models": [dict(name=n, model=n, size=m["size"], details=m["details"])
                                               for n, m in Fake.models.items()]})
        if self.path == "/api/ps":
            return self._send(200, {"models": [dict(name=n, size=Fake.models[n]["size"])
                                               for n in sorted(Fake.loaded) if n in Fake.models]})
        return self._send(404, {"error": "not found"})

    def do_DELETE(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        with Fake.lock:
            Fake.log.append((self.path, body))
        name = body.get("model")
        if name == "stubborn:1b":                # ollama refuses
            return self._send(500, {"error": "busy"})
        Fake.loaded.discard(name)
        return self._send(200 if Fake.models.pop(name, None) else 404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        with Fake.lock:
            Fake.log.append((self.path, body))
        name = body.get("model")
        m = Fake.models.get(name)
        if m is None and isinstance(name, str):          # "nomic-embed-text" = ":latest"
            m = Fake.models.get(name + ":latest")
        if self.path == "/api/show":
            if m is None:
                return self._send(404, {"error": "model '%s' not found" % name})
            out = dict(model_info=m["info"], details=m["details"])
            if m["caps"] is not None:
                out["capabilities"] = m["caps"]
            return self._send(200, out)
        if self.path == "/api/embed":
            if m is None or "embedding" not in (m["caps"] or []):
                return self._send(400, {"error": "this model does not support embeddings"})
            return self._send(200, {"embeddings": [[0.1] * 8 for _ in body.get("input", [])]})
        if self.path not in ("/api/generate", "/api/chat"):
            return self._send(404, {"error": "not found"})
        if m is None:
            return self._send(404, {"error": 'model "%s" not found, try pulling it first' % name})
        if body.get("keep_alive") == 0 and "prompt" not in body and "messages" not in body:
            Fake.loaded.discard(name)
            return self._send(200, {"done": True, "done_reason": "unload"})
        if m["delay"]:
            time.sleep(m["delay"])
        if m["gen"] == "memory":
            return self._send(500, {"error": "model requires more system memory (5.1 GiB) "
                                             "than is available (3.2 GiB)"})
        if "embedding" in (m["caps"] or []) or (m["caps"] is None and m["gen"] == "embed"):
            return self._send(400, {"error": '"%s" does not support generate' % name})
        Fake.loaded.add(name)
        if self.path == "/api/chat":
            text = Fake.chat_text
            if "thinking" in (m["caps"] or []):
                text = "<think>reasoning first</think>" + text
            return self._send(200, {"message": {"role": "assistant", "content": text},
                                    "prompt_eval_count": 50})
        prompt = body.get("prompt") or ""
        return self._send(200, {"response": _gen_text(m, body),
                                "prompt_eval_count": int(assistant._estimate(prompt) * m["count"])})


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
FAKE_URL = "http://127.0.0.1:%d" % server.server_address[1]


def use(url):
    models.OLLAMA = assistant.OLLAMA = retrieval.OLLAMA = url


def calls(path=None, name=None):
    with Fake.lock:
        return [b for p, b in Fake.log if (path is None or p == path) and b is not None
                and (name is None or b.get("model") == name)]


def restart():
    """What a restart forgets: everything in memory (the file stays)."""
    models.reset_for_tests()


def settings():
    try:
        return json.load(open(models.SETTINGS_PATH))
    except (OSError, ValueError):
        return None


def fresh_settings():
    for p in (models.SETTINGS_PATH, models.SETTINGS_PATH + ".tmp"):
        if os.path.exists(p):
            os.remove(p)


LLAMA = model()
QWEN = model(family="qwen2", params="494M", ctx=32768, size=398_000_000, count=1.3)
NOMIC = model(caps=("embedding",), family="nomic-bert", params="137M", quant="F16", ctx=2048,
              size=274_000_000)
BIG = model(params="70B", size=40_000_000_000, gen="memory")
THINK = model(caps=("completion", "thinking"), family="qwen3", params="4B", ctx=40960)
OLD = model(caps=None, family="llama", params="1B", ctx=2048, size=800_000_000)       # no capabilities
OLD_EMBED = model(caps=None, family="bert", params="33M", size=60_000_000, gen="embed",
                  info={"bert.context_length": 512, "bert.pooling_type": 1})


def fixture(named):
    Fake.models = dict(named)
    Fake.loaded = set()
    with Fake.lock:
        Fake.log.clear()


# ---- 0. optional: two real models in the real ollama --------------------------
if REAL:
    use(REAL_OLLAMA)
    fresh_settings()
    restart()
    real = models.discover()
    chat = [m.name for m in real if m.chat]
    check("real-discovers", len(chat) >= 2, "(%s)" % ", ".join(m.name for m in real))
    if len(chat) >= 2:
        first, other = chat[0], chat[1]
        name, notice, wanted, ok = models.startup(assistant._estimate)
        check("real-startup-loads", ok and name == first, "(%s %s)" % (name, notice))
        c = assistant.Conversation()
        r1 = assistant.converse("In one sentence, what is a river?", c)
        check("real-answers-first", bool(r1.body.strip()) and r1.model == first, "(%s: %r)" % (r1.model, r1.body[:80]))
        t0 = time.time()
        models.activate(other, assistant._estimate)
        check("real-switch", models.active() == other, "(%.1fs)" % (time.time() - t0))
        r2 = assistant.converse("In one sentence, what is a lake?", assistant.Conversation())
        check("real-answers-second", bool(r2.body.strip()) and r2.model == other, "(%s: %r)" % (r2.model, r2.body[:80]))
        f = settings()["token_factor"]
        check("real-token-factors", first in f and other in f, "(%r)" % f)
        print("    token factors measured: %r" % f, flush=True)
        try:
            ps = models._get("/api/ps").get("models", [])
            check("real-old-unloaded", first not in [p.get("name") for p in ps], "(%r)" % [p.get("name") for p in ps])
        except Exception as e:
            check("real-old-unloaded", False, "(%r)" % e)
        models.activate(first, assistant._estimate)             # leave it as it was
        check("real-switch-back", models.active() == first)
use(FAKE_URL)
hosts.clear()

# ---- 1. discovery and details ------------------------------------------------
fixture({"llama3.2:3b": LLAMA, "qwen2.5:0.5b": QWEN, "nomic-embed-text:latest": NOMIC, "tiny-old:1b": OLD, "old-embed:latest": OLD_EMBED})
found = models.discover()
names = [m.name for m in found]
check("discover-lists-all", sorted(names) == sorted(Fake.models), "(%r)" % names)
check("discover-chat-first", [m.chat is False for m in found] == sorted(m.chat is False for m in found)
      and names.index("llama3.2:3b") < names.index("qwen2.5:0.5b"), "(%r)" % names)
by = {m.name: m for m in found}
ll = by["llama3.2:3b"]
check("details-read", (ll.family, ll.parameter_size, ll.quantization, ll.size, ll.context_length)
      == ("llama", "3.2B", "Q4_K_M", 2_000_000_000, 131072), "(%r)" % ll)
check("context-capped", ll.num_ctx == 4096 and by["tiny-old:1b"].num_ctx == 2048,
      "(%d %d)" % (ll.num_ctx, by["tiny-old:1b"].num_ctx))
check("embedding-cannot-chat", by["nomic-embed-text:latest"].chat is False
      and by["nomic-embed-text:latest"].why_not == "embedding")
check("old-ollama-chat-unknown", by["tiny-old:1b"].chat is None and by["tiny-old:1b"].capabilities == ())
check("old-ollama-embedding-found", by["old-embed:latest"].chat is False, "(%r)" % by["old-embed:latest"])
check("may-not-fit-huge", models.may_not_fit(models.ModelInfo("x", size=10 ** 13)) is True)
check("may-not-fit-small", models.may_not_fit(models.ModelInfo("y", size=10 ** 6)) is False)
check("details-line", "search only" in __import__("noah_ui").model_details(by["nomic-embed-text:latest"]))

# ---- 2. first start, the default, and the choice across restarts --------------
fresh_settings()
restart()
name, notice, wanted, ok = models.startup(assistant._estimate)
check("first-start-first-chat-model", (name, notice, ok) == ("llama3.2:3b", None, True), "(%s %s %s)" % (name, notice, ok))
loads = calls("/api/generate", "llama3.2:3b")
check("first-start-loads-with-context", loads and loads[0]["options"]["num_ctx"] == 4096
      and loads[0]["keep_alive"] == -1, "(%r)" % (loads[:1],))
st = settings()
check("first-start-saved", st and st.get("model") == "llama3.2:3b" and st["token_factor"].get("llama3.2:3b") == 1.0,
      "(%r)" % st)
check("settings-owner-only", stat.S_IMODE(os.stat(models.SETTINGS_PATH).st_mode) == 0o600
      and not os.path.exists(models.SETTINGS_PATH + ".tmp"))
mtime = os.stat(models.SETTINGS_PATH).st_mtime_ns
restart()
models.startup(assistant._estimate)
check("ordinary-boot-writes-nothing", os.stat(models.SETTINGS_PATH).st_mtime_ns == mtime)

fresh_settings()
restart()
os.environ["NOAH_MODEL"] = "qwen2.5:0.5b"
name, *_ = models.startup(assistant._estimate)
check("service-default-used", name == "qwen2.5:0.5b" and settings()["model"] == "qwen2.5:0.5b", "(%s)" % name)
models.activate("llama3.2:3b", assistant._estimate)
restart()
name, *_ = models.startup(assistant._estimate)
check("saved-choice-beats-default", name == "llama3.2:3b", "(%s)" % name)
os.environ["NOAH_MODEL"] = "not-installed:7b"
fresh_settings()
restart()
name, notice, wanted, ok = models.startup(assistant._estimate)
check("missing-default-falls-back", name == "llama3.2:3b" and notice == "gone" and ok, "(%s %s)" % (name, notice))
os.environ.pop("NOAH_MODEL")

# the saved model was removed, or no longer loads
models.activate("qwen2.5:0.5b", assistant._estimate)
del Fake.models["qwen2.5:0.5b"]
restart()
name, notice, wanted, ok = models.startup(assistant._estimate)
check("saved-model-gone", (name, notice, wanted, ok) == ("llama3.2:3b", "gone", "qwen2.5:0.5b", True),
      "(%s %s %s %s)" % (name, notice, wanted, ok))
check("gone-choice-stays-saved", settings()["model"] == "qwen2.5:0.5b")
Fake.models["qwen2.5:0.5b"] = dict(QWEN, gen="memory")
models._save_settings(model="qwen2.5:0.5b")
restart()
name, notice, wanted, ok = models.startup(assistant._estimate)
check("saved-model-will-not-load", (name, notice, ok) == ("llama3.2:3b", "fallback", True), "(%s %s)" % (name, notice))
check("failed-load-freed", any(b.get("keep_alive") == 0 for b in calls("/api/generate", "qwen2.5:0.5b")))
Fake.models["qwen2.5:0.5b"] = QWEN

# a damaged settings file is ignored and replaced
open(models.SETTINGS_PATH, "w").write("{not json")
restart()
name, notice, wanted, ok = models.startup(assistant._estimate)
check("damaged-settings-ignored", ok and name == "llama3.2:3b" and settings() is not None, "(%s)" % name)
open(models.SETTINGS_PATH, "w").write(json.dumps({"model": 5, "token_factor": {"x": "big", "y": 99}}))
restart()
check("bad-values-ignored", models.saved_model() is None and models._settings()["token_factor"] == {})

# only search models: nothing can chat
fixture({"nomic-embed-text:latest": NOMIC})
restart()
name, notice, wanted, ok = models.startup(assistant._estimate)
check("no-chat-model", (name, notice, ok) == (None, "none", False), "(%s %s)" % (name, notice))

# ollama not up at start: the saved choice is kept, and checked once it is
fixture({"llama3.2:3b": LLAMA, "qwen2.5:0.5b": QWEN, "nomic-embed-text:latest": NOMIC})
models._save_settings(model="qwen2.5:0.5b")
restart()
use("http://127.0.0.1:9")                        # nothing listens there
name, notice, wanted, ok = models.startup(assistant._estimate)
check("offline-keeps-saved", (name, notice, ok) == ("qwen2.5:0.5b", "offline", False), "(%s %s %s)" % (name, notice, ok))
use(FAKE_URL)
models.RETRY_EVERY, retry = 0, models.RETRY_EVERY
check("offline-resolves-later", models.active() == "qwen2.5:0.5b" and models._state["resolved"])
models.RETRY_EVERY = retry

# ---- 3. switching -----------------------------------------------------------
fixture({"llama3.2:3b": LLAMA, "qwen2.5:0.5b": QWEN, "nomic-embed-text:latest": NOMIC, "big:70b": BIG, "tiny-old:1b": OLD, "old-embed:latest": OLD_EMBED})
fresh_settings()
restart()
models.startup(assistant._estimate)
with Fake.lock:
    Fake.log.clear()
info = models.activate("qwen2.5:0.5b", assistant._estimate)
gens = [(b.get("model"), b.get("keep_alive")) for b in calls("/api/generate")]
check("switch-unloads-old-first", gens and gens[0] == ("llama3.2:3b", 0) and ("qwen2.5:0.5b", -1) in gens, "(%r)" % gens[:3])
check("switch-active-and-saved", models.active() == "qwen2.5:0.5b" and settings()["model"] == "qwen2.5:0.5b")
check("switch-context", models.num_ctx() == 4096 and info.context_length == 32768)
f = settings()["token_factor"].get("qwen2.5:0.5b")
check("token-factor-measured", f is not None and 1.25 <= f <= 1.35, "(%r)" % f)
text = "Explain photosynthesis in a few short steps for a curious child. " * 4
check("token-factor-used", assistant._tokens(text) > assistant._estimate(text) * 1.25,
      "(%d vs %d)" % (assistant._tokens(text), assistant._estimate(text)))
check("same-as-llama-no-correction", settings()["token_factor"].get("llama3.2:3b") == 1.0)

before = settings()
for target, reason in (("big:70b", "memory"), ("not-there:1b", "gone"), ("nomic-embed-text:latest", "not-chat"),
                       ("old-embed:latest", "not-chat")):
    with Fake.lock:
        Fake.log.clear()
    try:
        models.activate(target, assistant._estimate)
        got = None
    except models.ModelError as e:
        got = e.reason
    check("refused-%s" % reason + ("-old" if target.startswith("old") else ""),
          got == reason and models.active() == "qwen2.5:0.5b", "(%s, active %s)" % (got, models.active()))
    if reason == "memory":
        back = [b for b in calls("/api/generate", "qwen2.5:0.5b") if b.get("keep_alive") == -1]
        check("memory-failure-reloads-old", bool(back))
    if reason == "not-chat":
        check("not-chat-never-loaded", not calls("/api/generate", target))
check("failures-change-no-settings", settings() == before)

Fake.models["big:70b"] = dict(BIG, gen="ok", delay=3)        # a load that takes too long
models.LOAD_TIMEOUT, load_timeout = 1, models.LOAD_TIMEOUT
try:
    models.activate("big:70b", assistant._estimate)
    got = None
except models.ModelError as e:
    got = e.reason
models.LOAD_TIMEOUT = load_timeout
check("timeout-keeps-old", got == "timeout" and models.active() == "qwen2.5:0.5b", "(%s)" % got)
time.sleep(3)                                                  # the slow request finishes
Fake.models["big:70b"] = BIG

info = models.activate("tiny-old:1b", assistant._estimate)     # an older ollama: the load decides
check("unknown-model-proven-by-load", models.active() == "tiny-old:1b" and info.chat is True
      and models.num_ctx() == 2048, "(%s %d)" % (models.active(), models.num_ctx()))

# ---- 4. every model call uses the active model ---------------------------------
models.activate("qwen2.5:0.5b", assistant._estimate)
with Fake.lock:
    Fake.log.clear()
Fake.chat_text = "Rivers carry water to the sea."
r = assistant.converse("What does a river do?", assistant.Conversation())
used = {b.get("model") for b in calls("/api/generate") + calls("/api/chat")}
ctxs = {b["options"]["num_ctx"] for b in calls("/api/generate") + calls("/api/chat")}
check("calls-use-active-model", used == {"qwen2.5:0.5b"} and ctxs == {4096} and r.model == "qwen2.5:0.5b",
      "(%r %r)" % (used, ctxs))
check("assistant-model-attribute", assistant.MODEL == "qwen2.5:0.5b" and assistant.NUM_CTX == 4096)

# a thinking model: told not to think, and any thinking it writes is dropped
fixture({"think:4b": THINK, "nomic-embed-text:latest": NOMIC})
restart()
models.startup(assistant._estimate)
with Fake.lock:
    Fake.log.clear()
Fake.chat_text = "Bread rises because yeast makes gas."
r = assistant.converse("Why does bread rise?", assistant.Conversation())
bodies = calls("/api/generate") + calls("/api/chat")
check("thinking-switched-off", bodies and all(b.get("think") is False for b in bodies))
check("thinking-dropped", r.body == "Bread rises because yeast makes gas.", "(%r)" % r.body)
check("thinking-label-read", assistant._label("Label it. Reply with only the word FIRSTAID or GENERAL.", "x") == "GENERAL")
check("clean-unfinished-think", models.clean("<think>still going") == "" and models.clean("plain") == "plain")
Fake.chat_text = "The answer."

# ---- 5. retrieval and translation do not change with the chat model ------------
fixture({"llama3.2:3b": LLAMA, "qwen2.5:0.5b": QWEN, "nomic-embed-text:latest": NOMIC, "custom-embed:latest": dict(NOMIC)})
restart()
models.startup(assistant._estimate)
models.activate("qwen2.5:0.5b", assistant._estimate)


class Col:
    def __init__(self, metadata):
        self.metadata = metadata

    def get(self):
        return {"ids": ["a", "b"], "documents": ["apply pressure to the wound",
                                                  "cool the burn under running water"],
                "metadatas": [{"source": "x"}, {"source": "y"}]}

    def query(self, query_embeddings, n_results):
        return {"ids": [["a", "b"]]}


saved_embed = retrieval._embed_model[0]
r_new = retrieval.Retriever(Col({"embed_model": "custom-embed:latest"}))
with Fake.lock:
    Fake.log.clear()
r_new.search("my arm is bleeding", k=2)
emb = [b.get("model") for b in calls("/api/embed")]
check("search-uses-index-model", emb == ["custom-embed:latest"], "(%r)" % emb)
r_old = retrieval.Retriever(Col(None))
with Fake.lock:
    Fake.log.clear()
r_old.search("my arm is bleeding", k=2)
emb = [b.get("model") for b in calls("/api/embed")]
check("old-index-uses-legacy-model", emb == [retrieval.LEGACY_EMBED_MODEL], "(%r)" % emb)
models.activate("llama3.2:3b", assistant._estimate)
with Fake.lock:
    Fake.log.clear()
r_old.search("my arm is bleeding", k=2)
check("switch-leaves-search-model", [b.get("model") for b in calls("/api/embed")] == [retrieval.LEGACY_EMBED_MODEL])
check("switch-never-unloads-search-model", not [b for b in calls("/api/generate")
                                                 if "embed" in (b.get("model") or "")])
retrieval._embed_model[0] = saved_embed

if assistant.MT_OK:
    with Fake.lock:
        Fake.log.clear()
    Fake.chat_text = "Tirana is the capital of Albania."
    c = assistant.Conversation()
    r = assistant.converse("Cili është kryeqyteti i Shqipërisë?", c)
    chat_in = [b["messages"][-1]["content"] for b in calls("/api/chat")]
    check("translation-still-in-front", chat_in and not re.search(r"[ëç]", chat_in[-1], re.I)
          and c.last()["is_sq"] and r.model == "llama3.2:3b", "(%r)" % chat_in)
    Fake.chat_text = "The answer."
else:
    print("    (translation model not installed here: translation check skipped)", flush=True)

# ---- 6. History: which model answered, and the file upgrade -----------------------
store = history.HistoryStore(os.path.join(WORK, "h6.db"))
c = assistant.Conversation(history=store)
assistant.converse("What is a valley?", c)
models.activate("qwen2.5:0.5b", assistant._estimate)
assistant.converse("And a canyon?", c)
msgs = [m for m in store.messages(c.history_id) if m.role == "assistant"]
check("history-records-model", [m.model for m in msgs] == ["llama3.2:3b", "qwen2.5:0.5b"],
      "(%r)" % [m.model for m in msgs])
check("history-conversation-model", store.get(c.history_id).model == "qwen2.5:0.5b"
      and store.list_recent()[0].model == "qwen2.5:0.5b")
c2 = assistant.Conversation(history=store)
check("continue-with-other-model", c2.restore(c.history_id) and len(c2.turns) == 2)
store.close()

V1 = """
CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, title_custom INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, activity INTEGER NOT NULL,
  message_count INTEGER NOT NULL DEFAULT 0);
CREATE INDEX conversations_activity ON conversations(activity);
CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id)
  ON DELETE CASCADE, seq INTEGER NOT NULL, role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
  created_at REAL NOT NULL, text TEXT NOT NULL, text_en TEXT, question TEXT, question_en TEXT,
  medical INTEGER NOT NULL DEFAULT 0, is_sq INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
  sources TEXT, UNIQUE (conversation_id, seq));
INSERT INTO conversations VALUES ('c1', 'Old talk', 0, 1.0, 2.0, 1, 2);
INSERT INTO messages VALUES ('m1', 'c1', 0, 'user', 1.0, 'Hi there', 'Hi there', NULL, NULL, 0, 0, 0, NULL);
INSERT INTO messages VALUES ('m2', 'c1', 1, 'assistant', 2.0, 'Hello!', 'Hello!', '', '', 0, 0, 0, '');
PRAGMA user_version = 1;
"""
v1 = os.path.join(WORK, "v1.db")
db = sqlite3.connect(v1)
db.executescript(V1)
db.close()
store = history.HistoryStore(v1)
old = store.list_recent()
check("upgrade-keeps-conversations", [(i.id, i.title, i.message_count, i.model) for i in old]
      == [("c1", "Old talk", 2, "")], "(%r)" % old)
check("upgrade-keeps-messages", [(m.text, m.model) for m in store.messages("c1")] == [("Hi there", ""), ("Hello!", "")])
store.add_exchange("c1", "And now?", "Now this.", model="llama3.2:3b")
check("upgraded-file-takes-model", store.messages("c1")[-1].model == "llama3.2:3b"
      and store.get("c1").model == "llama3.2:3b")
store.close()
db = sqlite3.connect(v1)
check("upgrade-version-2", db.execute("PRAGMA user_version").fetchone()[0] == 2)
db.close()
newer = os.path.join(WORK, "newer.db")
db = sqlite3.connect(newer)
db.executescript(V1.replace("user_version = 1", "user_version = 9"))
db.close()
size = os.path.getsize(newer)
try:
    history.HistoryStore(newer)
    refused = False
except history.HistoryError:
    refused = True
check("newer-file-untouched", refused and os.path.getsize(newer) == size and os.path.exists(newer))

# ---- 7. no model names in the code, and nothing but localhost -----------------------
NAMES = re.compile(r"\b(?:llama|qwen|mistral|gemma|phi-?\d|nomic|deepseek)", re.IGNORECASE)
found = {}
for fname in ("assistant.py", "models.py", "noah_ui.py", "history.py", "translator.py",
              "retrieval.py", "ingest.py", "safety.py"):
    tree = ast.parse(open(os.path.join(SOFTWARE, fname), encoding="utf-8").read())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            docs.add(id(node.body[0].value))
    hits = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs and NAMES.search(n.value)]
    if hits:
        found[fname] = hits
check("no-model-names-in-code", found == {"retrieval.py": [retrieval.LEGACY_EMBED_MODEL]}, "(%r)" % found)
check("only-localhost", hosts and set(hosts) <= {"127.0.0.1", "localhost", "::1"}, "(%r)" % sorted(set(hosts)))

# ---- 8. the Models screen, through the real keyboard loop ---------------------------
# Start: the saved model is gone, and the first other one does not load.
fixture({"big:70b": BIG, "llama3.2:3b": LLAMA, "qwen2.5:0.5b": QWEN, "nomic-embed-text:latest": NOMIC})
fresh_settings()
models._save_settings(model="gone-model:1b")
restart()

master, slave = pty.openpty()
os.dup2(slave, 0)
import noah_ui as ui  # noqa: E402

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
_shown, _status, drawn = [""], [None], []
_input_image, _center = ui.input_image, ui._center


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    return _input_image(buf, *a, **k)


def center(d, text, *a, **k):
    drawn.append(text)
    return _center(d, text, *a, **k)


ui.input_image, ui._center = input_image, center


def settle(quiet=0.6, timeout=60):
    t0, n, last = time.time(), len(EPD.log), time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.05)
        if len(EPD.log) != n:
            n, last = len(EPD.log), time.time()
        elif time.time() - last >= quiet:
            return


def typ(t):
    for ch in t:
        os.write(master, ch.encode())
        time.sleep(0.01)
    time.sleep(0.9)
    settle(0.4)


def key(seq, wait=0.5):
    os.write(master, seq.encode())
    time.sleep(wait)
    settle()


def ask(q):
    typ(q)
    replied.clear()
    key("\r", 0.3)
    replied.wait(60)
    settle()


def session_draft():
    try:
        return json.load(open(os.environ["NOAH_SESSION_FILE"])).get("draft")
    except (OSError, ValueError):
        return None


UP, DOWN, ESC, F1, F3, CTRL_H, CTRL_U = "\x1b[A", "\x1b[B", "\x1b", "\x1b[[A", "\x1b[[C", "\x08", "\x15"


def number_of(name):
    return [m.name for m in ui.view.rows].index(name) + 1


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        settle()
        check("ui-start-falls-back", models.active() == "llama3.2:3b", "(%s)" % models.active())
        notice = ui._startup_notice[0] or ""
        check("ui-start-says-why", "is gone, now llama3.2:3b" in notice
              and _status[0] == notice, "(%r / %r)" % (notice, _status[0]))
        check("ui-home-shows-no-model", not any("llama3.2:3b" in t for t in drawn)   # (2026-12-10: the
              and any(ui.t("home.tagline") in t for t in drawn))                    # home screen has none)
        ask("What is a river?")
        conv_a = ui.CONV.history_id
        check("ui-answer-saved-with-model", ui.HISTORY.get(conv_a).model == "llama3.2:3b")

        # F3 with text in the box: set aside, back with ESC
        typ("half typed")
        key(F3)
        check("ui-f3-opens-models", isinstance(ui.view, ui.ModelList) and _shown[0] == ""
              and len(ui.view.rows) == 4 and ui.view.active == "llama3.2:3b", "(%r)" % type(ui.view))
        check("ui-models-draft-kept-for-restart", session_draft() == "half typed", "(%r)" % session_draft())
        key(ESC)
        check("ui-esc-back-with-text", isinstance(ui.view, ui.View) and _shown[0] == "half typed",
              "(%r %r)" % (type(ui.view), _shown[0]))
        key(CTRL_U)

        # typed /m, then numbers: a search model, the active one, a wrong number
        typ("/m")
        key("\r")
        check("ui-typed-m-opens", isinstance(ui.view, ui.ModelList))
        with Fake.lock:
            Fake.log.clear()
        typ(str(number_of("nomic-embed-text:latest")))
        key("\r")
        check("ui-search-model-refused", "can't chat" in (_status[0] or "") and isinstance(ui.view, ui.ModelList)
              and not calls("/api/generate", "nomic-embed-text:latest"), "(%r)" % _status[0])
        typ(str(number_of("llama3.2:3b")))
        key("\r")
        check("ui-same-model", "already in use" in (_status[0] or ""), "(%r)" % _status[0])
        typ("9")
        key("\r")
        check("ui-wrong-number", _status[0] == ui.MODEL_NO_NUMBER)
        typ("tell me a joke")
        key("\r")
        check("ui-text-not-sent-from-models", _status[0] == ui.MODELS_HINT and not calls("/api/chat"))

        # a model that does not fit: the old one stays, the screen says why
        before_big = settings()
        typ(str(number_of("big:70b")))
        key("\r", 1.0)
        check("ui-memory-failure-shown", "Not enough memory for big:70b" in (_status[0] or "")
              and isinstance(ui.view, ui.ModelList), "(%r)" % _status[0])
        check("ui-memory-failure-keeps-old", models.active() == "llama3.2:3b" and ui.view.active == "llama3.2:3b"
              and settings() == before_big, "(%r)" % settings())

        # Up/Down, ENTER: switch; a new conversation starts, the old one stays
        check("ui-active-selected", ui.view.selected().name == "llama3.2:3b")
        for _ in range(number_of("qwen2.5:0.5b") - number_of("llama3.2:3b")):
            key(DOWN)
        check("ui-highlight", ui.view.selected() is not None and ui.view.selected().name == "qwen2.5:0.5b",
              "(%r)" % (ui.view.sel,))
        with Fake.lock:
            Fake.log.clear()
        key("\r", 1.0)
        check("ui-switched", models.active() == "qwen2.5:0.5b" and ui.view is None
              and "Now using qwen2.5:0.5b" in (_status[0] or ""), "(%s %r)" % (models.active(), _status[0]))
        check("ui-switch-new-conversation", ui.CONV.history_id is None and ui.CONV.turns == [])
        check("ui-switch-unloaded-old", calls("/api/generate", "llama3.2:3b")
              and calls("/api/generate", "llama3.2:3b")[0].get("keep_alive") == 0)
        check("ui-switch-saved", settings()["model"] == "qwen2.5:0.5b")
        ask("What is a lake?")
        conv_b = ui.CONV.history_id
        check("ui-new-model-answers", conv_b and conv_b != conv_a
              and ui.HISTORY.get(conv_b).model == "qwen2.5:0.5b"
              and {b.get("model") for b in calls("/api/chat")} == {"qwen2.5:0.5b"})

        # continue the first conversation: its context comes back, and so does its
        # model (2026-11-03: resuming restores the conversation's own model)
        key(CTRL_H)
        n = [r.id for r in ui.view.rows].index(conv_a) + 1
        typ(str(n))
        key("\r")
        check("ui-history-shows-model", isinstance(ui.view, ui.HistoryView) and ui.view.models == ["llama3.2:3b"],
              "(%r)" % getattr(ui.view, "models", None))
        ask("And a sea?")
        msgs = [m for m in ui.HISTORY.messages(conv_a) if m.role == "assistant"]
        check("ui-continue-old-with-its-model", ui.CONV.history_id == conv_a and models.active() == "llama3.2:3b"
              and [m.model for m in msgs] == ["llama3.2:3b", "llama3.2:3b"], "(%r)" % [m.model for m in msgs])
        check("ui-other-conversation-kept", ui.HISTORY.get(conv_b).model == "qwen2.5:0.5b")

        # Models -> History keeps the text; /re from Models gives it back
        typ("keep me")
        key(F3)
        key(CTRL_H)
        check("ui-models-to-history-keeps-text", isinstance(ui.view, ui.HistoryList)
              and ui._hist["draft"] == "keep me", "(%r)" % ui._hist["draft"])
        key(ESC)
        check("ui-history-back-gives-text", _shown[0] == "keep me" and ui.view is not None
              and not isinstance(ui.view, (ui.HistoryList, ui.ModelList)), "(%r %r)" % (_shown[0], type(ui.view)))
        key(F3)
        typ("/re")
        key("\r")
        check("ui-new-from-models-gives-text", ui.view is None and _shown[0] == "keep me"
              and _status[0] == ui.DRAFT_BACK, "(%r %r)" % (_shown[0], _status[0]))
        key(CTRL_U)

        # the controls box over Models: a number still picks a model
        key(F3)
        key(F1)
        check("ui-controls-over-models", isinstance(ui.view, ui.ModelList) and ui._controls["open"])
        typ(str(number_of("qwen2.5:0.5b")))
        key("\r", 1.0)
        check("ui-number-under-controls", models.active() == "qwen2.5:0.5b" and ui.view is None, "(%s)" % models.active())
        key(F1)
        check("ui-controls-closed", not ui._controls["open"] and ui.view is None)
    except Exception:
        import traceback
        traceback.print_exc()
        check("ui-driver", False)
    finally:
        _thread.interrupt_main()


threading.Thread(target=driver, daemon=True).start()
try:
    ui.main()
except KeyboardInterrupt:
    pass

# ---- 8b. removing a model (Settings, 2026-12-01) ------------------------------------
fixture({"llama3.2:3b": LLAMA, "qwen2.5:0.5b": QWEN, "nomic-embed-text:latest": NOMIC, "stubborn:1b": LLAMA})
models.activate("llama3.2:3b", assistant._estimate)
for name, want in (("llama3.2:3b", "active"), ("nomic-embed-text:latest", "needed"), ("never-was:1b", "gone"),
                   ("stubborn:1b", "error")):
    try:
        models.remove(name)
        got = None
    except models.ModelError as e:
        got = e.reason
    check("remove-refused-%s" % want, got == want and (name in Fake.models or want == "gone"), "(%s)" % got)
check("refused-never-asked", not [b for p, b in Fake.log if p == "/api/delete" and b["model"] != "stubborn:1b"])
models.remove("qwen2.5:0.5b")
check("removed", "qwen2.5:0.5b" not in Fake.models and models.active() == "llama3.2:3b"
      and "qwen2.5:0.5b" not in settings()["token_factor"])
Fake.models["qwen2.5:0.5b"] = QWEN
models.activate("qwen2.5:0.5b", assistant._estimate)           # as the restart check expects it

# ---- 9. a real restart, in a new process: the choice is still there ------------------
code = r"""
import os, sys
sys.path.insert(0, %r)
import stubs, models, assistant
models.OLLAMA = %r
name, notice, wanted, ok = models.startup(assistant._estimate)
print("RESULT", name, notice, ok)
""" % (TESTS, FAKE_URL)
out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                     env=dict(os.environ))
line = [ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")]
check("restart-keeps-choice", line == ["RESULT qwen2.5:0.5b None True"], "(%r %s)" % (line, out.stderr[-300:]))

server.shutdown()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
os._exit(1 if fails else 0)
