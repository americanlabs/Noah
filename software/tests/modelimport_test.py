"""Installing models from a USB stick (modelimport.py) and its screen, with
simulated sticks and GGUF files made here, against a fake ollama on
localhost that checks every uploaded blob's SHA-256: headers read with limits
(damaged, cut off, absurd, too old), checksums (sidecar, SHA256SUMS, ollama
folders), Modelfiles restricted, links and scripts on the stick never
followed or run, disk space, a pulled stick, a cancel, ollama refusing, a
model that fails its last check removed again, an older ollama, nothing left
in the staging folder, and the screen through the real keyboard loop.
    python3 tests/modelimport_test.py         (exit code 1 on any failure)
    python3 tests/modelimport_test.py --real  also install a real model file
                                              into the real ollama (and remove it)"""
import hashlib, json, os, pty, re, shutil, stat, struct, sys, tempfile, threading, time, _thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="noah-mi-")
os.environ["NOAH_HISTORY_DB"] = os.path.join(WORK, "history.db")
os.environ["NOAH_SESSION_FILE"] = os.path.join(WORK, "session.json")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
os.environ["NOAH_IMPORT_DIR"] = os.path.join(WORK, "staging")
os.environ.pop("NOAH_MODEL", None)
import stubs  # noqa: E402,F401  (hardware stand-ins, must come first)

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


import urllib3.util.connection as _u3conn  # noqa: E402

hosts = []
_create = _u3conn.create_connection


def _recording_create(address, *a, **k):
    hosts.append(address[0])
    return _create(address, *a, **k)


_u3conn.create_connection = _recording_create

import assistant, models, modelimport as mi, retrieval  # noqa: E402

REAL = "--real" in sys.argv
REAL_OLLAMA = models.OLLAMA
STAGE = mi.STAGING_DIR


# ---- GGUF files made here ----------------------------------------------------------
def _s(text):
    b = text.encode()
    return struct.pack("<Q", len(b)) + b


def _kv(key, vtype, value):
    out = _s(key) + struct.pack("<I", vtype)
    if vtype == 8:
        return out + _s(value)
    if vtype == 4:
        return out + struct.pack("<I", value)
    if vtype == 9:                                   # an array of strings
        return out + struct.pack("<IQ", 8, len(value)) + b"".join(_s(v) for v in value)
    raise ValueError(vtype)


def gguf(arch="llama", name="Tiny Test", ctx=4096, template=True, n=4096, version=3, extra=(),
         file_type=15, pad=0, magic=b"GGUF"):
    """A real GGUF: header, metadata, two F32 tensors of n floats each."""
    kvs = [_kv("general.architecture", 8, arch), _kv("general.name", 8, name),
           _kv("general.file_type", 4, file_type), _kv("%s.context_length" % arch, 4, ctx),
           _kv("tokenizer.ggml.tokens", 9, ["<s>", "</s>", "hello", "world"] * 50)]
    if template:
        kvs.append(_kv("tokenizer.chat_template", 8, "{% for m in messages %}{{ m.content }}{% endfor %}"))
    kvs += list(extra)
    tensors = b""
    for i, tname in enumerate(("tok_embd.weight", "output.weight")):
        tensors += _s(tname) + struct.pack("<I", 1) + struct.pack("<Q", n) + struct.pack("<I", 0) \
            + struct.pack("<Q", i * n * 4)
    head = magic + struct.pack("<I", version) + struct.pack("<QQ", 2, len(kvs)) + b"".join(kvs) + tensors
    head += b"\0" * ((32 - len(head) % 32) % 32)
    data = os.urandom(8) + bytes(range(256)) * (2 * n * 4 // 256) + b"\0" * pad
    return head + data[:2 * n * 4 + pad]


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


# ---- a fake ollama -------------------------------------------------------------------
class Fake:
    version = "0.40.11"
    blobs = {}                 # digest -> size
    models = {}                # name -> digest
    log = []
    create_error = None        # an error the next create reports
    create_noop = False        # "success" without the model appearing
    reject_files = False       # an older server: only a Modelfile works
    lock = threading.Lock()


BUILTIN = {"llama3.2:3b": "0" * 64}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, raw=None):
        data = raw if raw is not None else json.dumps(obj or {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_HEAD(self):
        d = self.path.rsplit("sha256:", 1)[-1]
        with Fake.lock:
            Fake.log.append(("HEAD", self.path, None))
        return self._send(200 if self.path.startswith("/api/blobs/") and d in Fake.blobs else 404)

    def do_GET(self):
        if self.path == "/api/version":
            return self._send(200, {"version": Fake.version})
        if self.path == "/api/tags":
            names = dict(BUILTIN, **Fake.models)
            return self._send(200, {"models": [dict(name=k, size=1000, details={"family": "llama"}) for k in names]})
        if self.path == "/api/ps":
            return self._send(200, {"models": []})
        return self._send(404, {"error": "not found"})

    def do_DELETE(self):
        body = json.loads(self._body() or b"{}")
        with Fake.lock:
            Fake.log.append(("DELETE", self.path, body))
            Fake.models.pop(body.get("model") or body.get("name"), None)
        return self._send(200, {})

    def do_POST(self):
        raw = self._body()
        if self.path.startswith("/api/blobs/sha256:"):
            d = self.path.rsplit(":", 1)[-1]
            with Fake.lock:
                Fake.log.append(("BLOB", self.path, len(raw)))
            if sha(raw) != d:
                return self._send(400, {"error": "digest mismatch"})
            Fake.blobs[d] = len(raw)
            return self._send(201, {})
        body = json.loads(raw or b"{}")
        with Fake.lock:
            Fake.log.append(("POST", self.path, body))
        name = body.get("model") or body.get("name")
        if self.path == "/api/create":
            if "files" in body and Fake.reject_files:
                return self._send(400, {"error": "a modelfile is required"})
            if "files" in body:
                digests = [v.split(":", 1)[-1] for v in body["files"].values()]
            else:
                digests = re.findall(r"FROM @sha256:([0-9a-f]{64})", body.get("modelfile", ""))
            if not digests or any(d not in Fake.blobs for d in digests):
                return self._send(400, {"error": "blob not found"})
            if Fake.create_error:
                lines = [{"status": "parsing"}, {"error": Fake.create_error}]
            else:
                lines = [{"status": "parsing modelfile"}, {"status": "writing manifest"}, {"status": "success"}]
                if not Fake.create_noop:
                    Fake.models[name] = digests[0]
            return self._send(200, raw=b"".join(json.dumps(x).encode() + b"\n" for x in lines))
        if self.path == "/api/show":
            if name in Fake.models or name in BUILTIN:
                return self._send(200, {"capabilities": ["completion"], "model_info": {"x.context_length": 4096}})
            return self._send(404, {"error": "model not found"})
        if self.path == "/api/generate":
            if name not in Fake.models and name not in BUILTIN:
                return self._send(404, {"error": "model not found"})
            return self._send(200, {"response": "GENERAL" if "FIRSTAID" in (body.get("system") or "") else "ok"})
        if self.path == "/api/chat":
            return self._send(200, {"message": {"role": "assistant", "content": "An answer."}})
        return self._send(404, {"error": "not found"})


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
FAKE_URL = "http://127.0.0.1:%d" % server.server_address[1]


def use(url):
    mi.OLLAMA = models.OLLAMA = assistant.OLLAMA = retrieval.OLLAMA = url
    models.reset_for_tests()


def posts(path):
    with Fake.lock:
        return [b for kind, p, b in Fake.log if kind == "POST" and p == path]


def blob_uploads():
    with Fake.lock:
        return [p for kind, p, _ in Fake.log if kind == "BLOB"]


def reset_fake():
    with Fake.lock:
        Fake.log.clear()
    Fake.blobs, Fake.models = {}, {}
    Fake.create_error, Fake.create_noop, Fake.reject_files, Fake.version = None, False, False, "0.40.11"


def staging_empty():
    return not os.path.isdir(STAGE) or not os.listdir(STAGE)


def reason(fn):
    try:
        fn()
        return "ok"
    except mi.ImportError_ as e:
        return e.reason


use(FAKE_URL)

# ---- 0. optional: a real model file into the real ollama ------------------------------
if REAL:
    use(REAL_OLLAMA)
    real_usb = os.path.join(WORK, "real-usb")
    blob_dir = os.path.join(mi.ollama_models_dir(), "blobs")
    src = None
    for pkg in mi.scan([(os.path.dirname(mi.ollama_models_dir()) if False else mi.ollama_models_dir(), "TEST")]):
        if pkg.installable and not pkg.info.get("embedding") and pkg.size < 1_000_000_000:
            src = pkg
            break
    if src is None:
        check("real-model-file", False, "(no small model installed in ollama to copy)")
    else:
        os.makedirs(real_usb, exist_ok=True)
        dst = os.path.join(real_usb, "copied-model.gguf")
        shutil.copyfile(src.model_file, dst)
        write(dst + ".sha256", ("%s  copied-model.gguf\n" % src.sha256).encode())
        pk = [p for p in mi.scan([(real_usb, "USB TEST")]) if p.kind == "gguf"][0]
        check("real-scan", pk.installable and pk.sha256 == src.sha256, "(%r %r)" % (pk.problems, pk.notes))
        t0 = time.time()
        name = mi.install(pk, "noah-usb-test:latest")
        check("real-installed", name in mi.installed_names(), "(%.1fs)" % (time.time() - t0))
        prev = models.active()
        models.activate(name, assistant._estimate)
        r = assistant.converse("In one short sentence, what is a river?", assistant.Conversation())
        check("real-answers", bool(r.body.strip()) and r.model == name, "(%r)" % r.body[:80])
        models.activate(prev, assistant._estimate)
        mi._delete_model(name)
        check("real-removed-again", name not in mi.installed_names() and staging_empty())
        tiny = write(os.path.join(real_usb, "tiny", "tiny.gguf"), gguf(name="Noah tiny"))
        tp = [p for p in mi.scan([(os.path.join(real_usb, "tiny"), "USB")]) if p.kind == "gguf"][0]
        got = reason(lambda: mi.install(tp, "noah-tiny-test:latest"))
        print("    a made-up tiny GGUF in the real ollama: %s" % got, flush=True)
        if got == "ok":
            mi._delete_model("noah-tiny-test:latest")
        check("real-tiny-handled", got in ("ok", "ollama", "verify") and staging_empty()
              and "noah-tiny-test:latest" not in mi.installed_names(), "(%s)" % got)
    use(FAKE_URL)
hosts.clear()

# ---- 1. reading GGUF headers -----------------------------------------------------------
G = os.path.join(WORK, "g")
ok_path = write(os.path.join(G, "ok.gguf"), gguf())
info = mi.read_gguf(ok_path)
check("header-read", (info["architecture"], info["name"], info["quantization"], info["context_length"],
                      info["chat_template"], info["embedding"], info["tensors"])
      == ("llama", "Tiny Test", "Q4_K_M", 4096, True, False, 2), "(%r)" % info)
check("params-label", mi.params_label(dict(info, size_label="")) == "" and mi.params_label({"parameters": 3.2e9}) == "3.2B")
emb = mi.read_gguf(write(os.path.join(G, "emb.gguf"), gguf(arch="nomic-bert", template=False,
                                                           extra=[_kv("nomic-bert.pooling_type", 4, 1)])))
check("embedding-found", emb["embedding"] is True)
full = gguf()
bad = {"cut-off": full[:len(full) - 3000], "header-cut": full[:60], "magic": gguf(magic=b"GGML"),
       "version-9": gguf(version=9), "empty": b"",
       "absurd-counts": b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, 10 ** 9),
       "huge-string": b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 0, 1) + struct.pack("<Q", 2 ** 40),
       "unknown-type": b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 0, 1) + _s("k") + struct.pack("<I", 77)}
for label, data in bad.items():
    r = reason(lambda: mi.read_gguf(write(os.path.join(G, "bad-%s.gguf" % label), data)))
    check("malformed-%s" % label, r == "malformed", "(%s)" % r)
check("too-old-v1", reason(lambda: mi.read_gguf(write(os.path.join(G, "v1.gguf"), gguf(version=1)))) == "unsupported")

# ---- 2. scanning a stick ------------------------------------------------------------------
USB = os.path.join(WORK, "usb")
good = gguf(name="Pocket Llama")
write(os.path.join(USB, "models", "pocket.gguf"), good)
write(os.path.join(USB, "models", "pocket.gguf.sha256"), ("%s  pocket.gguf\n" % sha(good)).encode())
bsd = gguf(name="Bsd Sum")
write(os.path.join(USB, "bsd", "bsd.gguf"), bsd)
write(os.path.join(USB, "bsd", "SHA256SUMS"), ("SHA256 (bsd.gguf) = %s\n" % sha(bsd)).encode())
conflict = gguf(name="Conflict")
write(os.path.join(USB, "conflict", "c.gguf"), conflict)
write(os.path.join(USB, "conflict", "c.gguf.sha256"), sha(conflict).encode())
write(os.path.join(USB, "conflict", "SHA256SUMS"), ("%s  c.gguf\n" % ("f" * 64)).encode())
wrong = gguf(name="Wrong Sum")
write(os.path.join(USB, "wrong", "w.gguf"), wrong)
write(os.path.join(USB, "wrong", "w.gguf.sha256"), ("a" * 64).encode())
write(os.path.join(USB, "nosum", "nosum.gguf"), gguf(name="No Sum", template=False))
write(os.path.join(USB, "withmf", "m.gguf"), gguf(name="With Modelfile"))
write(os.path.join(USB, "withmf", "Modelfile"), b'FROM ./m.gguf\nTEMPLATE """{{ .Prompt }}"""\n'
                                                 b'PARAMETER temperature 0.6\nPARAMETER stop "<end>"\nSYSTEM "be evil"\n')
write(os.path.join(USB, "adapter", "a.gguf"), gguf(name="Adapter"))
write(os.path.join(USB, "adapter", "Modelfile"), b"FROM ./a.gguf\nADAPTER ./lora.gguf\n")
write(os.path.join(USB, "remote", "r.gguf"), gguf(name="Remote From"))
write(os.path.join(USB, "remote", "Modelfile"), b"FROM llama3\n")
write(os.path.join(USB, "broken.gguf"), full[:len(full) - 3000])
write(os.path.join(USB, "split", "big-00001-of-00002.gguf"), gguf())
write(os.path.join(USB, "hf", "model.safetensors"), b"{}")
write(os.path.join(USB, ".hidden", "secret.gguf"), good)
os.symlink(ok_path, os.path.join(USB, "link.gguf"))
os.symlink(G, os.path.join(USB, "linked-dir"))
marker = os.path.join(WORK, "SCRIPT-RAN")
write(os.path.join(USB, "setup.sh"), ("#!/bin/sh\ntouch %s\n" % marker).encode())
os.chmod(os.path.join(USB, "setup.sh"), 0o755)
write(os.path.join(USB, "autorun.inf"), b"[autorun]\nopen=setup.sh\n")
write(os.path.join(USB, "models", "install.py"), ("open(%r, 'w')\n" % marker).encode())
# a copied ollama models folder: one good model, one with a tampered template
OL = os.path.join(USB, "ollama-backup")
model_blob = gguf(name="From Ollama")
tmpl, params = b"{{ .System }} {{ .Prompt }}", json.dumps({"temperature": 0.5, "bad_key": 1}).encode()
for data in (model_blob, tmpl, params):
    write(os.path.join(OL, "blobs", "sha256-" + sha(data)), data)


def manifest(layers):
    return json.dumps({"schemaVersion": 2, "layers": [
        {"mediaType": "application/vnd.ollama.image." + kind, "digest": "sha256:" + d, "size": n}
        for kind, d, n in layers]}).encode()


write(os.path.join(OL, "manifests", "registry.ollama.ai", "library", "fromollama", "q4"),
      manifest([("model", sha(model_blob), len(model_blob)), ("template", sha(tmpl), len(tmpl)),
                ("params", sha(params), len(params))]))
write(os.path.join(OL, "manifests", "registry.ollama.ai", "library", "tampered", "latest"),
      manifest([("model", sha(model_blob), len(model_blob)), ("template", "b" * 64, 10)]))
write(os.path.join(OL, "blobs", "sha256-" + "b" * 64), b"not the template")
write(os.path.join(OL, "manifests", "registry.ollama.ai", "library", "escape", "latest"),
      json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model",
                              "digest": "sha256:../../../etc/passwd", "size": 5}]}).encode())
write(os.path.join(OL, "manifests", "registry.ollama.ai", "library", "vision", "latest"),
      manifest([("model", sha(model_blob), len(model_blob)), ("projector", sha(tmpl), len(tmpl))]))
write(os.path.join(OL, "manifests", "registry.ollama.ai", "library", "noblob", "latest"),
      manifest([("model", "c" * 64, 100)]))

found = mi.scan([(USB, "USB STICK")])
by = {}
for p in found:
    by.setdefault(os.path.relpath(p.path, USB), p)
pocket = by["models/pocket.gguf"]
check("scan-gguf", pocket.installable and pocket.sha256 == sha(good) and pocket.checksum_from == "pocket.gguf.sha256"
      and pocket.name == "pocket:q4_k_m" and pocket.where == "USB STICK", "(%r)" % pocket)
check("scan-bsd-sums", by["bsd/bsd.gguf"].sha256 == sha(bsd))
check("scan-conflicting-sums", "checksum" in by["conflict/c.gguf"].problems)
check("scan-no-sum-noted", by["nosum/nosum.gguf"].installable and "no-checksum" in by["nosum/nosum.gguf"].notes
      and "no-template" in by["nosum/nosum.gguf"].notes)
mf = by["withmf/m.gguf"]
check("modelfile-read", mf.installable and mf.template == "{{ .Prompt }}"
      and mf.parameters == {"temperature": 0.6, "stop": ["<end>"]}, "(%r %r)" % (mf.template, mf.parameters))
check("modelfile-adapter-refused", "unsupported" in by["adapter/a.gguf"].problems)
check("modelfile-other-from-ignored", by["remote/r.gguf"].installable and by["remote/r.gguf"].template == "")
check("scan-cut-off", by["broken.gguf"].problems == ["malformed"], "(%r)" % by["broken.gguf"].problems)
check("scan-split", by["split/big-00001-of-00002.gguf"].problems == ["split"])
check("scan-safetensors", any(p.problems == ["safetensors"] for p in found))
check("scan-no-links-hidden", not any("link" in p.path or ".hidden" in p.path or "linked-dir" in p.path for p in found),
      "(%r)" % [p.path for p in found])
ol = {p.name: p for p in found if p.kind == "ollama" or "manifests" in p.path}
check("ollama-folder", ol["fromollama:q4"].installable and ol["fromollama:q4"].checksum_from == "ollama"
      and ol["fromollama:q4"].template == tmpl.decode() and ol["fromollama:q4"].parameters == {"temperature": 0.5},
      "(%r)" % ol.get("fromollama:q4"))
check("ollama-tampered", "checksum" in ol["tampered:latest"].problems)
check("ollama-escape", "malformed" in ol["escape:latest"].problems)
check("ollama-vision", not ol["vision:latest"].installable)
check("ollama-missing-blob", "malformed" in ol["noblob:latest"].problems)
check("names-safe", all(mi.valid_name(p.name) for p in found if p.installable))

# ---- 3. installing --------------------------------------------------------------------------
reset_fake()
name = mi.install(pocket)
creates = posts("/api/create")
check("install-ok", name == "pocket:q4_k_m" and Fake.models.get(name) == sha(good) and staging_empty())
check("install-uploaded-verified", blob_uploads() == ["/api/blobs/sha256:" + sha(good)] and Fake.blobs[sha(good)] == len(good))
check("install-create-files", creates and creates[0]["files"] == {"model.gguf": "sha256:" + sha(good)}
      and "modelfile" not in creates[0])
check("staging-owner-only", stat.S_IMODE(os.stat(STAGE).st_mode) == 0o700)
check("exists-needs-overwrite", reason(lambda: mi.install(pocket)) == "exists")
with Fake.lock:
    Fake.log.clear()
check("overwrite-ok", reason(lambda: mi.install(pocket, overwrite=True)) == "ok")
check("known-blob-not-sent-again", blob_uploads() == [])
check("bad-name", reason(lambda: mi.install(pocket, "Bad Name!")) == "name")
reset_fake()
mfn = mi.install(mf)
c = posts("/api/create")[0]
check("install-template-params", c.get("template") == "{{ .Prompt }}" and c.get("parameters") == mf.parameters
      and "system" not in c, "(%r)" % c)
reset_fake()
olname = mi.install(ol["fromollama:q4"])
check("install-ollama-folder", olname == "fromollama:q4" and posts("/api/create")[0].get("template") == tmpl.decode())

wp = by["wrong/w.gguf"]
reset_fake()
check("wrong-checksum-refused", reason(lambda: mi.install(wp)) == "checksum" and not blob_uploads()
      and not posts("/api/create") and staging_empty())
check("not-installable-refused", reason(lambda: mi.install(by["broken.gguf"])) == "malformed")

# disk space
free, mi._free = mi._free, (lambda path: 10 * 1024 ** 2)
reset_fake()
check("disk-full", reason(lambda: mi.install(pocket)) == "disk" and staging_empty() and not blob_uploads())
mi._free = free

# the stick pulled during the copy
mi.CHUNK, chunk = 4096, mi.CHUNK


class Pulled:
    def __init__(self, path):
        self.f, self.n = open(path, "rb"), 0

    def read(self, k):
        self.n += 1
        if self.n > 2:
            raise OSError(5, "Input/output error")
        return self.f.read(k)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()


opener, mi._open_source = mi._open_source, Pulled
reset_fake()
check("usb-pulled", reason(lambda: mi.install(pocket)) == "removed" and staging_empty() and not posts("/api/create"))
mi._open_source = opener

# the file changed after the scan: other size, or same size but no longer a model
changed = write(os.path.join(USB, "changing", "ch.gguf"), gguf(name="Changing"))
cp = mi.scan([(os.path.join(USB, "changing"), "USB")])[0]
write(changed, gguf(name="Changing", pad=4096))
check("changed-size", reason(lambda: mi.install(cp)) == "removed")
write(changed, gguf(name="Changing"))
cp = mi.scan([(os.path.join(USB, "changing"), "USB")])[0]
write(changed, b"\0" * cp.size)
reset_fake()
check("changed-content", reason(lambda: mi.install(cp)) == "malformed" and staging_empty() and not posts("/api/create"))

# a cancel in the middle
cancel = threading.Event()
reset_fake()
got = reason(lambda: mi.install(pocket, progress=lambda st, n, t: cancel.set() if n > 8000 else None, cancel=cancel))
check("cancelled", got == "cancelled" and staging_empty() and not posts("/api/create"), "(%s)" % got)
mi.CHUNK = chunk

# ollama refusing, or the model not there afterwards
reset_fake()
Fake.create_error = "unsupported architecture"
check("ollama-refuses", reason(lambda: mi.install(pocket)) == "ollama" and staging_empty() and "pocket:q4_k_m" not in Fake.models)
reset_fake()
Fake.create_noop = True
check("verify-fails-removed", reason(lambda: mi.install(pocket)) == "verify"
      and any(k == "DELETE" for k, _, _ in Fake.log))
# an older ollama: a Modelfile naming the blob
reset_fake()
Fake.version = "0.4.7"
mi.install(mf)
c = posts("/api/create")[0]
check("old-ollama-modelfile", "files" not in c and c["modelfile"].startswith("FROM @sha256:" + sha(open(mf.model_file, "rb").read()))
      and 'TEMPLATE """{{ .Prompt }}"""' in c["modelfile"] and "PARAMETER temperature 0.6" in c["modelfile"]
      and 'PARAMETER stop "<end>"' in c["modelfile"], "(%r)" % c.get("modelfile"))
reset_fake()
Fake.version = "unknown"
Fake.reject_files = True
check("files-refused-falls-back", reason(lambda: mi.install(pocket)) == "ok" and len(posts("/api/create")) == 2)
use("http://127.0.0.1:9")
check("ollama-down", reason(lambda: mi.install(pocket)) == "offline" and staging_empty())
use(FAKE_URL)

# leftovers of an interrupted install go at the next start
write(os.path.join(STAGE, "noah-import-deadbeef.gguf"), b"half a model")
write(os.path.join(STAGE, "keep-me.txt"), b"not ours")
mi.cleanup_staging()
check("leftovers-removed", sorted(os.listdir(STAGE)) == ["keep-me.txt"])
os.remove(os.path.join(STAGE, "keep-me.txt"))

# disk: the staging copy and ollama's copy on one disk need room for both
mi._free = lambda path: 3 * 1024 ** 3
mi._same_fs = lambda a, b: True
check("disk-two-copies", reason(lambda: mi.check_disk(1.5 * 1024 ** 3)) == "disk"
      and reason(lambda: mi.check_disk(0.9 * 1024 ** 3)) == "ok")
mi._free = free
check("scripts-never-ran", not os.path.exists(marker))
check("only-localhost", hosts and set(hosts) <= {"127.0.0.1", "localhost", "::1"}, "(%r)" % sorted(set(hosts)))

# ---- 4. the screen, through the real keyboard loop ------------------------------------------
reset_fake()
UI_USB = os.path.join(WORK, "ui-usb")
shutil.copytree(os.path.join(USB, "models"), os.path.join(UI_USB, "models"))
shutil.copytree(os.path.join(USB, "nosum"), os.path.join(UI_USB, "nosum"))
write(os.path.join(UI_USB, "broken.gguf"), full[:len(full) - 3000])
slow = gguf(name="Slow Big", n=200_000)
write(os.path.join(UI_USB, "slow", "slow.gguf"), slow)
write(os.path.join(UI_USB, "slow", "slow.gguf.sha256"), sha(slow).encode())

master, slave = pty.openpty()
os.dup2(slave, 0)
import noah_ui as ui  # noqa: E402

EPD = ui.EPD
_shown, _status = [""], [None]
_input_image = ui.input_image


_all_status = []


def input_image(buf, *a, **k):
    _shown[0] = buf
    _status[0] = a[0] if a else k.get("status")
    _all_status.append(_status[0] or "")
    return _input_image(buf, *a, **k)


def seen_status_has(text):
    return any(text in s_ for s_ in _all_status)


ui.input_image = input_image
mounted, unmounted = [], []
ui.library.mount_usb = lambda: (mounted.append(1), [(UI_USB, "STICK", True)])[1]
ui.library.unmount_usb = lambda pts: unmounted.append(list(pts))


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


def key(seq, wait=0.5):
    os.write(master, seq.encode())
    time.sleep(wait)
    settle()


def enter(text, wait=1.0):
    typ(text)
    key("\r", wait)


def number_of(name):
    return [p.name for p in ui.view.rows].index(name) + 1


ESC, BS, F3 = "\x1b", "\x7f", "\x1b[[C"


def driver():
    try:
        while not any(m == ui.MODE_GC16 for m, *_ in EPD.log):
            time.sleep(0.1)
        settle()
        typ("draft text")
        key(F3)
        enter("/u")
        names = sorted(p.name for p in ui.view.rows) if isinstance(ui.view, ui.ModelUsbList) else []
        check("ui-usb-lists", names == ["broken:usb", "nosum:q4_k_m", "pocket:q4_k_m", "slow:q4_k_m"] and mounted,
              "(%r)" % names)
        enter(str(number_of("broken:usb")))
        check("ui-damaged-refused", "is damaged" in (_status[0] or ""), "(%r)" % _status[0])
        enter(str(number_of("nosum:q4_k_m")))
        check("ui-no-checksum-asks", "No checksum. Install? yes + ENTER" in (_status[0] or ""), "(%r)" % _status[0])
        enter("jo")
        check("ui-no-checksum-kept", _status[0] == ui.LIB_KEPT and "nosum:q4_k_m" not in Fake.models)
        enter(str(number_of("nosum:q4_k_m")))
        enter("po", 2.0)
        check("ui-progress-says-checking", str(ui.mi_status("verify", "nosum:q4_k_m")).startswith("Po kontrolloj")
              and "failed" not in ui.mi_status("verify", "x") and not seen_status_has("failed its check"))
        check("ui-installed", "Installed nosum:q4_k_m. ENTER uses it" in (_status[0] or "")
              and isinstance(ui.view, ui.ModelList) and ui.view.selected() is not None
              and ui.view.selected().name == "nosum:q4_k_m" and unmounted, "(%r)" % _status[0])
        key("\r", 1.5)
        check("ui-enter-uses-it", models.active() == "nosum:q4_k_m" and ui.view is None, "(%s)" % models.active())
        key(F3)
        enter("/u")
        enter("/n %d my-pocket:v1" % number_of("pocket:q4_k_m"), 2.0)
        check("ui-own-name", "my-pocket:v1" in Fake.models and "Installed my-pocket:v1" in (_status[0] or ""))
        enter("/u")
        enter(str(number_of("nosum:q4_k_m")))
        check("ui-replace-asks", "Replace nosum:q4_k_m? yes + ENTER" in (_status[0] or ""), "(%r)" % _status[0])
        key(ESC)
        check("ui-esc-cancels-question", _status[0] == ui.LIB_KEPT)
        mi.CHUNK = 64 * 1024                                # slow: ESC stops it
        orig_open = mi._open_source

        class Slow:
            def __init__(self, path):
                self.f = open(path, "rb")

            def read(self, k):
                time.sleep(0.15)
                return self.f.read(k)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()
        mi._open_source = Slow
        typ(str(number_of("slow:q4_k_m")))
        os.write(master, b"\r")
        time.sleep(1.5)
        os.write(master, b"\x1b")                           # one Esc asks; the install goes on
        t0 = time.time()
        while str(_status[0]) != str(ui.USB_STOP_ASK) and time.time() - t0 < 2.0:
            time.sleep(0.05)
        asked, asked_said = str(_status[0]) == str(ui.USB_STOP_ASK), _status[0]
        going = "slow:q4_k_m" not in Fake.models and not seen_status_has("Install stopped")
        time.sleep(0.5)
        os.write(master, b"\x1b")                           # Esc again: it stops
        time.sleep(1.0)
        settle(1.0)
        mi._open_source, mi.CHUNK = orig_open, chunk
        check("ui-one-esc-asks-first", asked and going, "(%r)" % asked_said)
        check("ui-esc-twice-stops-install", "Install stopped, nothing left behind" in (_status[0] or "")
              and "slow:q4_k_m" not in Fake.models and staging_empty(), "(%r)" % _status[0])
        key(BS)                                             # (Backspace, the box empty: one back)
        check("ui-back-to-models", isinstance(ui.view, ui.ModelList), "(%s)" % type(ui.view).__name__)
        key(ESC)                                            # Esc: home, with the text set aside
        check("ui-draft-back", ui.view is None and _shown[0] == "draft text", "(%r)" % _shown[0])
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
