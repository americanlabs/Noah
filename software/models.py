"""Which local model answers: Noah's model manager (2026-11-03).

Everything here talks to ollama on this device (localhost) and nothing else.
It never downloads a model: it only lists what is already installed, reads
each model's details, checks that one really loads, and remembers the choice
across restarts. No model name is written in the code: the choice comes from
the settings file, else from NOAH_MODEL (the service file's default), else the
first installed model that can chat, by name.

    discover()          the installed models, with what ollama says about them
    startup(estimate)   at boot: pick the model, load it (the warm-up), and
                        fall back to another one if it is gone or will not load
    activate(name, estimate)
                        switch: unload the old model, load the new one, keep
                        the old one if the new one fails, remember the choice
    active(), num_ctx(), token_factor(), request_extras(), clean(text)
                        what every model call needs, read without a network call

Embedding models (the first aid search model among them) are listed but can
never become the chat model, and switching never touches them, so retrieval
and translation work the same with any chat model.
"""
import json, os, re, threading, time
from dataclasses import dataclass, field

import requests

import retrieval                         # local_only(): calls to ollama skip any proxy

retrieval.local_only()

OLLAMA = "http://localhost:11434"
SETTINGS_PATH = os.environ.get("NOAH_SETTINGS") or "/home/aldo/noah-settings/settings.json"
MAX_CTX = 4096          # Noah's context window: what fits next to the translator and
                        # the search model in the Jetson's 8 GB. A model that supports
                        # less gets its own maximum.
LIST_TIMEOUT = 8        # s, listing and reading the details of installed models
LOAD_TIMEOUT = 240      # s, loading a model from the SSD (a large one on the Jetson)
UNLOAD_TIMEOUT = 30
RETRY_EVERY = 30        # s, between tries to reach ollama when it was not up yet
TOKEN_SLACK = 1.075     # the token estimate may count this much under the model's
                        # own count (tests/context_test.py accepts 0.93x), and
                        # CONTEXT_MARGIN absorbs it; only more than this needs a
                        # correction, so a model that counts like Llama gets none
MAX_FACTOR = 3.0
MEMORY_HEADROOM = 400 * 1024 * 1024     # bytes a loaded model needs beyond its file
                                        # (context cache and runtime), roughly


class ModelError(Exception):
    """A model could not be used. reason is one of:
    offline   ollama does not answer
    gone      the model is not installed (any more)
    not-chat  the model cannot hold a conversation (an embedding model)
    memory    not enough memory to load it
    timeout   loading took too long
    active    it is the model in use (only when removing one)
    needed    the search model, which the first aid index and the library use
              (only when removing one)
    error     ollama reported another error (detail has its text)"""

    def __init__(self, reason, detail=""):
        super().__init__("%s: %s" % (reason, detail) if detail else reason)
        self.reason, self.detail = reason, detail


@dataclass
class ModelInfo:
    name: str
    size: int = 0                       # bytes on disk
    family: str = ""
    parameter_size: str = ""
    quantization: str = ""
    context_length: int = 0             # the model's own maximum, 0 = not reported
    capabilities: tuple = ()            # as ollama reports them, () = not reported
    chat: object = None                 # True can chat, False cannot, None unknown
                                        # (an older ollama: the load test decides)
    thinking: bool = False              # writes its reasoning first unless told not to
    loaded: bool = False                # in memory right now
    why_not: str = ""                   # "embedding" / "no-chat" when chat is False
    extra: dict = field(default_factory=dict)

    @property
    def num_ctx(self):
        return min(MAX_CTX, self.context_length) if self.context_length else MAX_CTX


_lock = threading.RLock()               # the state below
_switch = threading.Lock()              # one switch at a time
_state: dict = {"active": None,         # the model every call uses
          "info": {},                   # name -> ModelInfo, from the last discover()
          "factor": {},                 # name -> token correction, from settings
          "resolved": False,            # the choice was checked against ollama
          "tried": None,                # monotonic time of the last failed check
          "settings": None}             # the settings file, as last read


# ---- the settings file -----------------------------------------------------
def _settings():
    """The settings as saved, or {} when there is no usable file. A damaged
    file is ignored, never fatal: the first-start rules pick a model again."""
    with _lock:
        if _state["settings"] is None:
            data = {}
            try:
                with open(SETTINGS_PATH, encoding="utf-8") as f:
                    data = json.load(f)
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as e:
                print("[models] settings file unreadable, ignored: %s" % type(e).__name__)
            if not isinstance(data, dict):
                data = {}
            if not isinstance(data.get("model"), str) or not data.get("model"):
                data.pop("model", None)
            factors = data.get("token_factor")
            data["token_factor"] = {k: float(v) for k, v in (factors or {}).items()
                                    if isinstance(k, str) and isinstance(v, (int, float))
                                    and 1.0 <= v <= MAX_FACTOR} if isinstance(factors, dict) else {}
            _state["settings"] = data
            _state["factor"] = dict(data["token_factor"])
        return _state["settings"]


def _save_settings(**changes):
    """Write the settings so a power cut leaves the old file or the new one,
    never half of one. Raises OSError; callers report it and carry on."""
    with _lock:
        data = dict(_settings())
        data.update(changes)
        folder = os.path.dirname(SETTINGS_PATH) or "."
        os.makedirs(folder, mode=0o700, exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, SETTINGS_PATH)
        try:                                     # the rename itself, on disk
            dfd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
        _state["settings"] = data


def saved_model():
    return _settings().get("model")


def stored(key):
    """One value of the settings file as saved, unchecked (settings.py checks)."""
    return _settings().get(key)


def store(**values):
    """Save values to the settings file. Raises OSError."""
    _save_settings(**values)


# ---- talking to ollama -------------------------------------------------------
def _get(path, timeout=LIST_TIMEOUT):
    r = requests.get(OLLAMA + path, timeout=(3, timeout))
    r.raise_for_status()
    return r.json()


def _post(path, body, timeout):
    return requests.post(OLLAMA + path, json=body, timeout=(10, timeout))


def _context_length(details, model_info):
    n = details.get("context_length")
    if isinstance(n, int) and n > 0:
        return n
    lengths = [v for k, v in (model_info or {}).items()
               if k.endswith(".context_length") and isinstance(v, int) and v > 0]
    return max(lengths) if lengths else 0


def discover():
    """The installed models, chat models first, then by name. Raises
    ModelError("offline") when ollama does not answer."""
    try:
        tags = _get("/api/tags")
    except Exception as e:
        raise ModelError("offline", type(e).__name__) from e
    loaded = set()
    try:
        loaded = {m.get("name") for m in _get("/api/ps").get("models", []) or []}
    except Exception:
        pass                                     # only a label on the screen
    out = []
    for m in tags.get("models", []) if isinstance(tags, dict) else []:
        name = m.get("name") or m.get("model") if isinstance(m, dict) else None
        if not isinstance(name, str) or not name:
            continue
        details = m.get("details") if isinstance(m.get("details"), dict) else {}
        show = {}
        try:
            r = _post("/api/show", {"model": name}, LIST_TIMEOUT)
            if r.status_code < 400:
                show = r.json() if isinstance(r.json(), dict) else {}
        except Exception:
            pass                                 # details stay unknown, the load test decides
        caps = show.get("capabilities")
        model_info = show.get("model_info") if isinstance(show.get("model_info"), dict) else {}
        if isinstance(caps, list):
            caps = tuple(str(c) for c in caps)
            chat = "completion" in caps
            why = "" if chat else ("embedding" if "embedding" in caps else "no-chat")
        else:                                    # an ollama that does not report them:
            caps = ()                            # an embedding model still shows itself
            embedding = any(k.endswith(".pooling_type") for k in model_info)
            chat, why = (False, "embedding") if embedding else (None, "")
        out.append(ModelInfo(
            name=name, size=int(m.get("size") or 0),
            family=str(details.get("family") or ""),
            parameter_size=str(details.get("parameter_size") or ""),
            quantization=str(details.get("quantization_level") or ""),
            context_length=_context_length(details, model_info),
            capabilities=caps, chat=chat, thinking="thinking" in caps,
            loaded=name in loaded, why_not=why))
    out.sort(key=lambda i: (i.chat is False, i.name.lower()))
    with _lock:
        _state["info"] = {i.name: i for i in out}
    return out


def chat_models(models):
    return [m for m in models if m.chat is not False]


def embedding_model():
    """The search (embedding) model for a new index: NOAH_EMBED_MODEL, else
    the one embedding model installed, else None (no search model: keyword
    search only). Raises ModelError("error") when several are installed and
    none is named, so an index is never built with a random one."""
    name = os.environ.get("NOAH_EMBED_MODEL")
    if name:
        return name
    try:
        found = [m.name for m in discover() if m.why_not == "embedding"]
    except ModelError:
        return None
    if len(found) > 1:
        raise ModelError("error", "Several embedding models are installed (%s): pick one "
                                  "with NOAH_EMBED_MODEL=..." % ", ".join(found))
    return found[0] if found else None


def memory_available():
    """Bytes the system could give a model now, or None when unknown."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def may_not_fit(model, models=()):
    """True when the model is larger than the free memory plus what the
    active model would free. A warning only: the load test is what decides."""
    avail = memory_available()
    if avail is None or not model.size or model.loaded:
        return False
    freed = sum(m.size for m in models if m.loaded and m.name != model.name)
    return model.size + MEMORY_HEADROOM > avail + freed


# ---- what every model call needs -------------------------------------------
def active():
    """The model every call uses, or None when there is none yet. Cheap: the
    network is only tried (at most every RETRY_EVERY s) while the choice has
    not been checked against ollama, e.g. when ollama was not up at start."""
    with _lock:
        if not _state["resolved"]:
            tried = _state["tried"]
            if tried is None or time.monotonic() - tried > RETRY_EVERY:
                _resolve()
        return _state["active"]


def current():
    """The active model as known now, without trying ollama (for drawing)."""
    with _lock:
        return _state["active"]


def info(name=None):
    with _lock:
        return _state["info"].get(name or _state["active"])


def num_ctx():
    i = info()
    return i.num_ctx if i else MAX_CTX


def token_factor():
    with _lock:
        _settings()
        return _state["factor"].get(_state["active"], 1.0)


def request_extras():
    """Fields to add to every generate/chat call for the active model."""
    i = info()
    return {"think": False} if i and i.thinking else {}


_THINK = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"^\s*<think>.*\Z", re.DOTALL | re.IGNORECASE)


def clean(text):
    """A reply without any reasoning the model wrote first (<think>...</think>),
    for an ollama that ignores the think switch. An unfinished one is all
    reasoning, so nothing of it is kept."""
    t = _THINK.sub("", text or "")
    return "" if _THINK_OPEN.match(t) else t


# ---- choosing and loading ------------------------------------------------------
def _candidates(models):
    """The order to try at start: the saved choice, the service's default,
    then every other chat model by name."""
    names = [m.name for m in chat_models(models)]
    first = [n for n in (saved_model(), os.environ.get("NOAH_MODEL")) if n]
    return list(dict.fromkeys([n for n in first if n in names] + names))


def _resolve():
    """Pick the model without loading it (under _lock). Without ollama the
    saved choice (or the default) is kept unchecked, and checked later."""
    try:
        models = discover()
    except ModelError:
        _state["tried"] = time.monotonic()
        if _state["active"] is None:
            _state["active"] = saved_model() or os.environ.get("NOAH_MODEL") or None
        return
    order = _candidates(models)
    _state["active"] = order[0] if order else None
    _state["resolved"] = True


def _error_from(data, status):
    msg = str(data.get("error") if isinstance(data, dict) else data)
    low = msg.lower()
    if "memory" in low or "oom" in low or "cudamalloc" in low or "alloc" in low:
        return ModelError("memory", msg[:200])
    if "not found" in low or status == 404:
        return ModelError("gone", msg[:200])
    if "does not support" in low or "not support" in low:
        return ModelError("not-chat", msg[:200])
    return ModelError("error", msg[:200])


def _load(model, timeout=None):
    """Load the model with Noah's context size and answer one token. Raises
    ModelError. This is the warm-up too: the first question then finds the
    model in memory with the same context size, so it does not reload."""
    timeout = timeout or LOAD_TIMEOUT
    body = {"model": model.name, "prompt": "ok", "stream": False, "keep_alive": -1,
            "options": {"num_ctx": model.num_ctx, "num_predict": 1}}
    if model.thinking:
        body["think"] = False
    try:
        r = _post("/api/generate", body, timeout)
    except requests.Timeout as e:
        raise ModelError("timeout", "no answer in %d s" % timeout) from e
    except requests.ConnectionError as e:
        raise ModelError("offline", type(e).__name__) from e
    try:
        data = r.json()
    except ValueError:
        data = {"error": "HTTP %d" % r.status_code}
    if r.status_code >= 400 or not isinstance(data, dict) or "error" in data:
        raise _error_from(data, r.status_code)
    model.chat, model.loaded = True, True      # it answered: it can chat


def _unload(name):
    """Free a model's memory now instead of when ollama decides. Best effort."""
    try:
        _post("/api/generate", {"model": name, "keep_alive": 0}, UNLOAD_TIMEOUT)
    except Exception as e:
        print("[models] unload of the previous model failed: %s" % type(e).__name__)


# The calibration text: prose, code, numbers and Albanian, like Noah's prompts.
_SAMPLES = (
    "Keep the person warm and still, and watch their breathing while help is on the way. "
    "Explain why the sky is blue, in plain words, and keep it short for a small screen. " * 3,
    "def total(xs):\n    return sum(x * 2 for x in xs if x % 3 == 0)  # 2026-11-03\n" * 4,
    "Mbaje personin të qetë dhe gjymtyrën e kafshuar të palëvizur, mos e prit plagën. " * 3,
    "Call 112 or 911; 100-120 compressions per minute, 5-6 cm deep, 30:2 for adults. " * 3,
)


def calibrate(model, estimate):
    """How much more the model counts than Noah's token estimate, from its own
    count of known text (raw, no chat template). 1.0 when it counts no more
    than the estimate allows for; None when the count is unusable."""
    if estimate is None:
        return None
    real = est = 0
    for text in _SAMPLES:
        body = {"model": model.name, "prompt": text, "raw": True, "stream": False,
                "keep_alive": -1, "options": {"num_ctx": model.num_ctx, "num_predict": 1}}
        if model.thinking:
            body["think"] = False
        try:
            data = _post("/api/generate", body, 120).json()
            n = int(data.get("prompt_eval_count") or 0)
        except Exception:
            return None
        e = estimate(text)
        if n < 0.5 * e:                          # a cached prompt is counted short
            return None
        real, est = real + n, est + e
    ratio = real / est if est else 1.0
    return 1.0 if ratio <= TOKEN_SLACK else round(min(MAX_FACTOR, ratio), 3)


def _remember(name, estimate, model, choose=True):
    """After a model loaded: its token correction (measured once) and, with
    choose, the choice, both in the settings file. Written only when
    something changed, so an ordinary boot writes nothing to the SSD. Call
    without _lock held (the measurement talks to ollama)."""
    with _lock:
        known = name in _settings()["token_factor"] or name in _state["factor"]
        if known and (saved_model() == name or not choose):
            return
    f = None if known else calibrate(model, estimate)
    with _lock:
        factors = dict(_state["factor"])
        if f is not None:
            factors[name] = f
        _state["factor"] = factors
        try:
            if choose:
                _save_settings(model=name, token_factor=factors)
            else:
                _save_settings(token_factor=factors)
        except OSError as e:                     # it still works until the next start
            print("[models] choice not saved: %s" % e)


def prewarm(wait=30.0):
    """Start loading the chosen model while the rest of Noah is still starting
    (2026-11-30: the load, about 7 s, used to wait for the screen and the first
    aid index). startup() still decides which model answers, and finds it in
    memory. Best effort: whatever goes wrong here, startup() handles and reports."""
    name = saved_model() or os.environ.get("NOAH_MODEL")
    if not name:
        return False
    until = time.monotonic() + wait
    while True:
        try:
            installed = discover()
            break
        except ModelError:                       # ollama is still starting too
            if time.monotonic() > until:
                return False
            time.sleep(0.3)
    model = next((m for m in installed if m.name == name and m.chat is not False), None)
    if model is None:
        return False
    try:
        _load(model)
    except ModelError:
        return False
    return True


def startup(estimate=None):
    """At boot: pick the model and load it. Falls back, in order, to the
    other chat models when the chosen one is gone or does not load, so a
    removed or too large model never leaves Noah without an answer.
    Returns (name or None, notice, wanted, ok): notice is None, "gone" (the
    saved model is no longer installed), "fallback" (it did not load, so
    another one is used), "none" (no chat model is installed) or "offline";
    wanted is the model that was asked for; ok is whether a model loaded."""
    with _switch:
        try:
            models = discover()
        except ModelError:
            with _lock:
                _state["tried"] = time.monotonic()
                name = saved_model() or os.environ.get("NOAH_MODEL") or None
                _state["active"] = name
            if name is None:
                return None, "offline", None, False
            try:                                 # ollama may come up meanwhile
                _load(ModelInfo(name))
            except ModelError:
                return name, "offline", name, False
            return name, None, name, True
        wanted = saved_model() or os.environ.get("NOAH_MODEL")
        order = _candidates(models)
        by_name = {m.name: m for m in models}
        notice = "gone" if wanted and wanted not in by_name else None
        if not order:
            with _lock:
                _state["active"], _state["resolved"] = None, True
            return None, "none", wanted, False
        last = None
        for name in order:
            try:
                _load(by_name[name])
            except ModelError as e:
                last = e
                print("[models] %s did not load (%s)" % (name, e.reason), flush=True)
                if e.reason == "offline":
                    break
                _unload(name)
                continue
            with _lock:
                _state["active"], _state["resolved"] = name, True
            # A first start saves what it picked. A saved choice that is gone
            # or did not load stays saved: it is tried first again next time
            # (it may be reinstalled, or memory may be free then).
            _remember(name, estimate, by_name[name], choose=not saved_model() or name == saved_model())
            if notice is None and wanted and name != wanted:
                notice = "fallback"
            return name, notice, wanted, True
        with _lock:                              # nothing loaded: keep the first choice,
            _state["active"], _state["resolved"] = order[0], True   # later calls retry it
        return order[0], ("offline" if last and last.reason == "offline" else "fallback"), wanted, False


def activate(name, estimate=None):
    """Switch to model `name`. Unloads the active model first (the Jetson's
    memory holds one at a time next to the translator), loads the new one
    and checks it answers, then remembers the choice. On failure the
    previous model is loaded again and stays active, and ModelError says why.
    Returns the new model's ModelInfo."""
    with _switch:
        models = discover()                      # raises ModelError("offline")
        by_name = {m.name: m for m in models}
        model = by_name.get(name)
        if model is None:
            raise ModelError("gone", name)
        if model.chat is False:
            raise ModelError("not-chat", model.why_not)
        with _lock:
            prev = _state["active"]
        if prev and prev != name and prev in by_name:
            _unload(prev)
        try:
            _load(model)
        except ModelError:
            _unload(name)                        # a half-done load must not hold memory
            if prev and prev != name and prev in by_name:
                try:
                    _load(by_name[prev])
                except ModelError as e2:
                    print("[models] the previous model did not load again either: %s"
                          % e2.reason, flush=True)
            raise
        with _lock:
            _state["active"], _state["resolved"] = name, True
        _remember(name, estimate, model)
        return model


def remove(name):
    """Delete an installed model from ollama. Never the model in use, nor a
    search model: the first aid index and the library were built with it."""
    with _switch:
        model = next((m for m in discover() if m.name == name), None)
        if model is None:
            raise ModelError("gone", name)
        if name == active():
            raise ModelError("active", name)
        if model.chat is False:
            raise ModelError("needed", name)
        _unload(name)
        try:
            r = requests.delete(OLLAMA + "/api/delete", json={"model": name, "name": name}, timeout=(3, 60))
        except requests.RequestException as e:
            raise ModelError("offline", type(e).__name__) from e
        if r.status_code >= 400 or any(m.name == name for m in discover()):
            raise ModelError("error", "ollama did not remove it")
        with _lock:                              # its token correction goes too
            factors = {k: v for k, v in _state["factor"].items() if k != name}
            _state["factor"] = factors
        try:
            _save_settings(token_factor=factors)
        except OSError:
            pass


def reset_for_tests():
    """Forget the in-memory state (tests simulate a restart with it)."""
    with _lock:
        _state.update(active=None, info={}, factor={}, resolved=False, tried=None,
                      settings=None)
