"""Model manager, PDF library and conversation history together (2026-11-03),
against a fake ollama on localhost that can install, remove and break models:
models' default collections, collections shared without copying files, the
model and the knowledge kept per conversation and brought back on resuming,
retrieval kept to the conversation's own documents, a missing model replaced
by the closest installed one only after the user says so, switching without
losing history, and older History and Library files still read.
    python3 tests/integration_test.py        (exit code 1 on any failure)"""
import hashlib, json, math, os, pty, re, sqlite3, tempfile, threading, time, _thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-int-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
os.environ["NOAH_LIBRARY_DIR"] = os.path.join(WORK, "library")
os.environ.pop("NOAH_MODEL", None)
os.environ.pop("NOAH_EMBED_MODEL", None)
import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


import assistant, history, library, models, retrieval, workspace  # noqa: E402
from testpdf import pdf_bytes  # noqa: E402


# ---- a fake ollama with models that come and go -----------------------------------
def fake_vec(text, dims=64):
    v = [0.0] * dims
    for w in re.findall(r"[a-z]{3,}", (text or "").lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % dims] += 1.0 if (h >> 8) % 2 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Fake:
    installed = {"llama3.2:3b": ("llama", "3.2B"), "llama3.1:8b": ("llama", "8.0B"),
                 "qwen2.5:0.5b": ("qwen2", "494M"), "nomic-embed-text:latest": ("nomic-bert", "137M")}
    broken = set()                 # installed but will not load (out of memory)
    chats = []
    lock = threading.Lock()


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
            pass

    def do_GET(self):
        if self.path == "/api/tags":
            return self._send(200, {"models": [dict(name=n, size=10 ** 9, details=dict(family=f, parameter_size=p))
                                               for n, (f, p) in Fake.installed.items()]})
        if self.path == "/api/ps":
            return self._send(200, {"models": []})
        if self.path == "/api/version":
            return self._send(200, {"version": "0.40.11"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        name = body.get("model") or ""
        if self.path == "/api/show":
            if name not in Fake.installed:
                return self._send(404, {"error": "model not found"})
            caps = ["embedding"] if "embed" in name else ["completion"]
            return self._send(200, {"capabilities": caps, "model_info": {"x.context_length": 8192}})
        if self.path == "/api/embed":
            if name not in Fake.installed and name + ":latest" not in Fake.installed:
                return self._send(404, {"error": "model not found"})
            return self._send(200, {"embeddings": [fake_vec(t) for t in body.get("input", [])]})
        if name not in Fake.installed:
            return self._send(404, {"error": 'model "%s" not found' % name})
        if self.path == "/api/generate":
            if body.get("keep_alive") == 0 and "prompt" not in body:
                return self._send(200, {"done": True})
            if name in Fake.broken:
                return self._send(500, {"error": "model requires more system memory than is available"})
            system = body.get("system") or ""
            return self._send(200, {"response": "GENERAL" if "FIRSTAID or GENERAL" in system else "ok"})
        if self.path == "/api/chat":
            with Fake.lock:
                Fake.chats.append(body)
            m = re.search(r"<<<\n(.*?)\n>>>", body["messages"][-1]["content"], re.S)
            text = "Answer from %s." % name + ((" The documents say: " + m.group(1)[:200]) if m else "")
            return self._send(200, {"message": {"role": "assistant", "content": text}})
        return self._send(404, {"error": "not found"})


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:%d" % server.server_address[1]
models.OLLAMA = assistant.OLLAMA = retrieval.OLLAMA = URL
models.reset_for_tests()

PUMP = ["Pump manual. To restart the Zorblat pump, turn the brass relief valve three full turns "
        "clockwise, then press the green primer button twice. Keep the intake hose clean."]
BREAD = ["Bread notes. Sourdough starter needs flour and water fed every day; rye dough rises "
         "slowly near the stove. Bake the loaf for forty minutes."]
SAFETY = ["Shared safety sheet. Wear gloves near the stove and the pump; keep a fire blanket nearby "
          "and never leave a running stove alone."]
SRC = os.path.join(WORK, "src")
os.makedirs(SRC)
paths = {}
for name, pages in (("pump.pdf", PUMP), ("bread.pdf", BREAD), ("safety.pdf", SAFETY)):
    paths[name] = os.path.join(SRC, name)
    with open(paths[name], "wb") as f:
        f.write(pdf_bytes(pages))

# ---- 1. choosing an alternative, planning a resume ------------------------------------------
M = models.ModelInfo
inst = [M("llama3.1:8b", family="llama", parameter_size="8.0B", chat=True),
        M("llama3.2:1b", family="llama", parameter_size="1.2B", chat=True),
        M("qwen2.5:0.5b", family="qwen2", parameter_size="494M", chat=True),
        M("nomic-embed-text:latest", family="nomic-bert", chat=False, why_not="embedding")]
check("size-value", workspace.size_value("3.2B") == 3.2e9 and workspace.size_value("494M") == 4.94e8
      and workspace.size_value("") is None)
check("alt-same-family-nearest", workspace.compatible_alternative("llama3.2:3b", "llama", "3.2B", inst) == "llama3.1:8b")
check("alt-smaller-nearer", workspace.compatible_alternative("llama3.2:2b", "llama", "1.5B", inst) == "llama3.2:1b")
check("alt-other-family-active", workspace.compatible_alternative("phi3:mini", "phi3", "3.8B", inst, "qwen2.5:0.5b")
      == "qwen2.5:0.5b")
check("alt-unknown-family", workspace.compatible_alternative("old:1b", "", "", inst) == "llama3.1:8b")
check("alt-never-search-model", workspace.compatible_alternative("x", "nomic-bert", "137M", inst[3:]) is None)
check("alt-none", workspace.compatible_alternative("x", "llama", "3B", []) is None)

hs = history.HistoryStore(os.path.join(WORK, "plan.db"))
a = hs.add_exchange(None, "Q", "A", model="llama3.2:3b", model_family="llama", model_params="3.2B")
old = hs.add_exchange(None, "old Q", "old A")
gone = hs.add_exchange(None, "Q", "A", model="mistral:7b", model_family="mistral", model_params="7.2B")
check("history-keeps-model-details", (hs.get(a).model, hs.get(a).model_family, hs.get(a).model_params)
      == ("llama3.2:3b", "llama", "3.2B"))
plans = {k: workspace.resume_plan(hs, cid, inst + [M("llama3.2:3b", family="llama", parameter_size="3.2B", chat=True)], act)
         for k, cid, act in (("same", a, "llama3.2:3b"), ("switch", a, "qwen2.5:0.5b"), ("old", old, "qwen2.5:0.5b"),
                             ("gone", gone, "qwen2.5:0.5b"))}
check("plan-same", plans["same"].action == "same")
check("plan-switch", (plans["switch"].action, plans["switch"].wanted) == ("switch", "llama3.2:3b"))
check("plan-older-conversation", plans["old"].action == "same")
check("plan-missing", (plans["gone"].action, plans["gone"].alternative) == ("missing", "qwen2.5:0.5b"))
check("plan-ollama-down", workspace.resume_plan(hs, a, None, "qwen2.5:0.5b").action == "same")
check("plan-latest-tag", workspace.resume_plan(hs, hs.add_exchange(None, "q", "a", model="phi3"),
                                               [M("phi3:latest", chat=True)], "x").action == "switch")
hs.close()

# ---- 2. collections: shared without copies, defaults per model, kept per conversation ------
lib = library.Library(os.path.join(WORK, "lib"))
docs = {n: lib.import_pdf(p) for n, p in paths.items()}
for coll, names in (("Workshop", ("pump.pdf", "safety.pdf")), ("Kitchen", ("bread.pdf", "safety.pdf"))):
    for n in names:
        lib.toggle_collection_member(docs[n].id, coll)
cols = {c.name: c for c in lib.collections()}
check("shared-one-copy", len([f for f in os.listdir(lib.files) if f.endswith(".pdf")]) == 3
      and len(lib.documents()) == 3 and docs["safety.pdf"].id in cols["Workshop"].doc_ids
      and docs["safety.pdf"].id in cols["Kitchen"].doc_ids)
check("docs-in-once", lib.docs_in({cols["Workshop"].id, cols["Kitchen"].id})
      == {d.id for d in docs.values()})
lib.set_assigned("collection", cols["Workshop"].id, "llama3.2:3b", True)
lib.set_assigned("collection", cols["Kitchen"].id, "qwen2.5:0.5b", True)
check("model-default-collections", lib.default_collections("llama3.2:3b") == {cols["Workshop"].id}
      and lib.default_collections("qwen2.5:0.5b") == {cols["Kitchen"].id})

models.reset_for_tests()
models.startup(assistant._estimate)
models.activate("llama3.2:3b", assistant._estimate)
store = history.HistoryStore(os.path.join(WORK, "h2.db"))
ca = assistant.Conversation(history=store, library=lib)
check("new-conversation-model-defaults", ca.own_collections() == {cols["Workshop"].id}
      and ca.active_docs() == {docs["pump.pdf"].id, docs["safety.pdf"].id})
Fake.chats.clear()
r = assistant.converse("How do I restart the Zorblat pump?", ca)
user = Fake.chats[-1]["messages"][-1]["content"]
check("retrieval-own-collection", "brass relief valve" in user and "Sourdough" not in user
      and r.model == "llama3.2:3b" and "pump.pdf" in r.body)
info = store.get(ca.history_id)
check("conversation-keeps-model", (info.model, info.model_family, info.model_params) == ("llama3.2:3b", "llama", "3.2B"),
      "(%r)" % info)
check("conversation-keeps-knowledge", lib.conversation_choice(ca.history_id) == (set(), {cols["Workshop"].id}))
lib.set_assigned("collection", cols["Kitchen"].id, "llama3.2:3b", True)      # the model's defaults change later
cr = assistant.Conversation(history=store, library=lib)
check("resume-restores-knowledge", cr.restore(ca.history_id) and cr.own_collections() == {cols["Workshop"].id}
      and cr.active_docs() == {docs["pump.pdf"].id, docs["safety.pdf"].id})
check("new-conversation-new-defaults", assistant.Conversation(library=lib).own_collections()
      == {cols["Workshop"].id, cols["Kitchen"].id})
lib.set_assigned("collection", cols["Kitchen"].id, "llama3.2:3b", False)

# a collection grows: a conversation with it on sees the new document
lib.toggle_collection_member(docs["bread.pdf"].id, "Workshop")
check("collection-on-sees-additions", docs["bread.pdf"].id in cr.active_docs())
lib.toggle_collection_member(docs["bread.pdf"].id, "Workshop")
check("toggle-doc-keeps-collections", cr.toggle_doc(docs["bread.pdf"].id) is True
      and cr.own_collections() == {cols["Workshop"].id} and docs["bread.pdf"].id in cr.active_docs())
check("toggle-collection", cr.toggle_collection(cols["Workshop"].id) is False
      and cr.active_docs() == {docs["bread.pdf"].id})
check("toggle-kept", lib.conversation_choice(ca.history_id) == ({docs["bread.pdf"].id}, set()))

# two conversations, two models, no mixing
models.activate("qwen2.5:0.5b", assistant._estimate)
cb = assistant.Conversation(history=store, library=lib)
Fake.chats.clear()
rb = assistant.converse("How long do I bake the sourdough loaf?", cb)
user = Fake.chats[-1]["messages"][-1]["content"]
check("retrieval-other-conversation", "Sourdough" in user and "brass relief" not in user and rb.model == "qwen2.5:0.5b")
check("two-conversations-kept", store.get(ca.history_id).model == "llama3.2:3b"
      and store.get(cb.history_id).model == "qwen2.5:0.5b" and len(store.list_recent()) == 2)
check("contexts-apart", [t["user_en"] for t in cb.turns] == ["How long do I bake the sourdough loaf?"])
store.close()

# ---- 3. older files still read --------------------------------------------------------------
v2 = os.path.join(WORK, "v2.db")
db = sqlite3.connect(v2)
db.executescript("""
CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, title_custom INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, activity INTEGER NOT NULL,
  message_count INTEGER NOT NULL DEFAULT 0, model TEXT);
CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id)
  ON DELETE CASCADE, seq INTEGER NOT NULL, role TEXT NOT NULL, created_at REAL NOT NULL, text TEXT NOT NULL,
  text_en TEXT, question TEXT, question_en TEXT, medical INTEGER NOT NULL DEFAULT 0, is_sq INTEGER NOT NULL
  DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, sources TEXT, model TEXT, UNIQUE (conversation_id, seq));
INSERT INTO conversations VALUES ('c2', 'From v2', 0, 1, 2, 1, 2, 'llama3.2:3b');
INSERT INTO messages VALUES ('m1', 'c2', 0, 'user', 1, 'Hi', 'Hi', NULL, NULL, 0, 0, 0, NULL, NULL);
INSERT INTO messages VALUES ('m2', 'c2', 1, 'assistant', 2, 'Hello', 'Hello', '', '', 0, 0, 0, '', 'llama3.2:3b');
PRAGMA user_version = 2;
""")
db.close()
s2 = history.HistoryStore(v2)
i2 = s2.get("c2")
check("v2-history-read", (i2.model, i2.model_family, i2.model_params) == ("llama3.2:3b", "", ""))
s2.close()
db = sqlite3.connect(v2)
check("v2-history-version-kept", db.execute("PRAGMA user_version").fetchone()[0] == 2
      and "model_family" in {r[1] for r in db.execute("PRAGMA table_info(conversations)")})
db.close()
s2 = history.HistoryStore(v2)
check("v2-missing-model-falls-back", workspace.resume_plan(s2, "c2", inst, "qwen2.5:0.5b").alternative
      == "qwen2.5:0.5b")
s2.close()
lib.close()
db = sqlite3.connect(os.path.join(WORK, "lib", "library.db"))
db.execute("DROP TABLE conversation_collections")
db.execute("INSERT OR IGNORE INTO conversation_choice VALUES ('old-conv')")
db.execute("INSERT INTO conversation_docs VALUES ('old-conv', ?)", (docs["pump.pdf"].id,))
db.commit()
db.close()
lib = library.Library(os.path.join(WORK, "lib"))
check("old-library-choice-read", lib.conversation_choice("old-conv") == ({docs["pump.pdf"].id}, set())
      and lib.conversation_docs("old-conv") == {docs["pump.pdf"].id})
lib.close()

# ---- 4. the screens: switch, resume, a missing model ------------------------------------------
Fake.chats.clear()
models.reset_for_tests()
ulib = library.Library(os.environ["NOAH_LIBRARY_DIR"])
udocs = {n: ulib.import_pdf(p) for n, p in paths.items()}
for coll, names in (("Workshop", ("pump.pdf", "safety.pdf")), ("Kitchen", ("bread.pdf", "safety.pdf"))):
    for n in names:
        ulib.toggle_collection_member(udocs[n].id, coll)
ucols = {c.name: c.id for c in ulib.collections()}
ulib.set_assigned("collection", ucols["Workshop"], "llama3.2:3b", True)
ulib.set_assigned("collection", ucols["Kitchen"], "qwen2.5:0.5b", True)
ulib.close()
models._save_settings(model="llama3.2:3b")
models.reset_for_tests()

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
_shown, _status = [""], [None]
_input_image = ui.input_image


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    return _input_image(buf, *a, **k)


ui.input_image = input_image


def settle(quiet=0.6, timeout=90):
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


def key(seq, wait=0.6):
    os.write(master, seq.encode())
    time.sleep(wait)
    settle()


def ask(q, wait=60):
    typ(q)
    replied.clear()
    key("\r", 0.3)
    replied.wait(wait)
    settle()


def open_conversation(cid):
    key("\x08")                                  # Ctrl+H
    n = [r.id for r in ui.view.rows].index(cid) + 1
    typ(str(n))
    key("\r")


def last_chat_user():
    return Fake.chats[-1]["messages"][-1]["content"] if Fake.chats else ""


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        settle()
        check("ui-start-model", models.active() == "llama3.2:3b")
        ask("How do I restart the Zorblat pump?")
        conv_a = ui.CONV.history_id
        check("ui-a-uses-workshop", "brass relief valve" in last_chat_user() and "Sourdough" not in last_chat_user()
              and any("pump.pdf" in "".join(p) for p in ui.view.pages))
        # switch on the Models screen: a new conversation, the old one stays
        key("\x1b[[C")                           # F3
        typ(str([m.name for m in ui.view.rows].index("qwen2.5:0.5b") + 1))
        key("\r", 1.5)
        check("ui-switch-new-conversation", models.active() == "qwen2.5:0.5b" and ui.CONV.history_id is None
              and ui.HISTORY.get(conv_a) is not None)
        ask("How long do I bake the sourdough loaf?")
        conv_b = ui.CONV.history_id
        check("ui-b-uses-kitchen", "Sourdough" in last_chat_user() and "brass relief" not in last_chat_user()
              and ui.HISTORY.get(conv_b).model == "qwen2.5:0.5b")
        # resume A: its model and its collections come back
        open_conversation(conv_a)
        check("ui-history-shows-config", isinstance(ui.view, ui.HistoryView) and ui.view.models == ["llama3.2:3b"]
              and "Workshop" in ui.view.knowledge, "(%r)" % getattr(ui.view, "knowledge", None))
        Fake.chats.clear()
        ask("And how often should I clean the intake hose of the pump?")
        check("ui-resume-restores-model", models.active() == "llama3.2:3b" and ui.CONV.history_id == conv_a
              and Fake.chats and Fake.chats[-1]["model"] == "llama3.2:3b", "(%s)" % models.active())
        check("ui-resume-restores-knowledge", "intake hose" in last_chat_user() and "Sourdough" not in last_chat_user())
        msgs = [m for m in ui.HISTORY.messages(conv_a) if m.role == "assistant"]
        check("ui-resume-same-model-saved", [m.model for m in msgs] == ["llama3.2:3b", "llama3.2:3b"])
        check("ui-b-untouched", len(ui.HISTORY.messages(conv_b)) == 2)
        # the model of A is removed: the closest one is offered, nothing mixes until yes
        del Fake.installed["llama3.2:3b"]
        key("\x0e", 1.0)                         # Ctrl+N: a new conversation first
        models.reset_for_tests()
        models.startup(assistant._estimate)
        open_conversation(conv_a)
        before = (ui.CONV.history_id, list(ui.CONV.turns))
        Fake.chats.clear()
        typ("Is the green primer button pressed twice?")
        key("\r", 1.0)
        check("ui-missing-offers-alternative", "llama3.2:3b mungon · is missing.  ENTER: llama3.1:8b"
              in (_status[0] or "") and _shown[0] == "Is the green primer button pressed twice?", "(%r)" % _status[0])
        check("ui-offer-no-mixing", (ui.CONV.history_id, list(ui.CONV.turns)) == before and not Fake.chats)
        key("\x1b")                              # ESC: not now
        check("ui-offer-cancelled", _status[0] == ui.RESUME_CANCELLED and _shown[0] and not ui._hist.get("offer"))
        key("\r", 1.0)                           # asks again
        check("ui-offer-again", "ENTER: llama3.1:8b" in (_status[0] or ""))
        replied.clear()
        key("\r", 0.3)                           # yes
        replied.wait(60)
        settle()
        msgs = [m for m in ui.HISTORY.messages(conv_a) if m.role == "assistant"]
        check("ui-continued-with-alternative", models.active() == "llama3.1:8b" and ui.CONV.history_id == conv_a
              and [m.model for m in msgs] == ["llama3.2:3b", "llama3.2:3b", "llama3.1:8b"], "(%r)" % [m.model for m in msgs])
        check("ui-alternative-keeps-knowledge", "green primer button" in last_chat_user()
              and "Sourdough" not in last_chat_user())
        # B's model installed but it will not load: the closest other model is offered
        Fake.broken.add("qwen2.5:0.5b")
        open_conversation(conv_b)
        typ("And the rye dough?")
        key("\r", 1.5)
        check("ui-load-fails-offers", "qwen2.5:0.5b s'u ngarkua · didn't load.  ENTER: llama3.1:8b" in (_status[0] or "")
              and models.active() == "llama3.1:8b", "(%r)" % _status[0])
        key("\x1b")
        Fake.broken.discard("qwen2.5:0.5b")
        check("ui-history-all-kept", {conv_a, conv_b} <= {r.id for r in ui.HISTORY.list_recent()})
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
server.shutdown()
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
os._exit(1 if fails else 0)
