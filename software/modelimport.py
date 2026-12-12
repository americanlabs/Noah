"""Install AI models from a USB stick, fully offline (2026-11-03).

The stick is mounted read-only with nothing allowed to run from it
(library.mount_usb). This module only ever reads files from it: it never runs
a program, script or installer found there, never follows a link out of it,
and never asks ollama to download anything. What it accepts:

  GGUF files          a single *.gguf model. A checksum can come with it, in
                      "<file>.sha256" or a SHA256SUMS file next to it; a
                      Modelfile next to it may give a TEMPLATE and PARAMETERs
                      (anything else in it, like a FROM that is not that very
                      file, is refused: it could make ollama download).
  ollama folders      a copy of an ollama "models" folder (manifests/ and
                      blobs/) from another computer. Every blob's name is its
                      SHA-256, so every file is verified.
  not installable     split GGUF files (-00001-of-0000N.gguf) and safetensors
                      folders are listed with the reason.

A GGUF header is read with strict limits; a damaged, cut off or absurd file
is refused before anything is copied. Installing copies the model to a
staging folder on the device while computing its SHA-256 (one read of the
stick), checks the checksum, reads the copy's header again, then hands it to
ollama the supported way: upload the blob (POST /api/blobs/sha256:...) and
create the model from it (POST /api/create, or for an older ollama, a
generated Modelfile naming the blob). The staging copy is always removed;
a model that fails its final check is removed again. A pulled stick, a full
disk, a wrong checksum or a cancel each stop it cleanly.

    scan(folders)                      -> [Package]
    install(package, name, progress, cancel, overwrite)  -> model name
    cleanup_staging()                  leftovers of an interrupted install
"""
import hashlib, json, os, re, shutil, struct, uuid
from dataclasses import dataclass, field

import requests

import retrieval                         # local_only(): ollama is local, never via a proxy

retrieval.local_only()

OLLAMA = "http://localhost:11434"
STAGING_DIR = os.environ.get("NOAH_IMPORT_DIR") or "/home/aldo/noah-import"
MAX_MODEL_BYTES = 64 * 1024 ** 3      # larger is refused (nothing that size runs here)
DISK_RESERVE = 1024 ** 3              # free space an install must leave
CHUNK = 4 * 1024 * 1024
SCAN_DEPTH = 5
SCAN_LIMIT = 2000                     # files looked at on one stick
SMALL_FILE = 256 * 1024               # templates, parameters, Modelfiles, checksum lists
TEMPLATE_CHARS = 32 * 1024
MANIFEST_BYTES = 1024 * 1024
CREATE_TIMEOUT = 600
OLLAMA_MODEL_DIRS = ("/usr/share/ollama/.ollama/models", "/var/lib/ollama/models",
                     os.path.expanduser("~/.ollama/models"))
PARAM_KEYS = {"temperature", "top_k", "top_p", "min_p", "num_ctx", "num_predict", "stop",
              "repeat_penalty", "repeat_last_n", "seed", "num_keep", "presence_penalty",
              "frequency_penalty", "typical_p", "mirostat", "mirostat_eta", "mirostat_tau",
              "tfs_z", "penalize_newline"}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SPLIT = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.IGNORECASE)
_NAME_OK = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}(?::[a-z0-9][a-z0-9._-]{0,31})?$")


class ImportError_(Exception):
    """An install stopped. reason is one of: malformed, unsupported, checksum,
    removed, disk, cancelled, exists, ollama, offline, too-large, name, verify."""

    def __init__(self, reason, detail=""):
        super().__init__("%s: %s" % (reason, detail) if detail else reason)
        self.reason, self.detail = reason, detail


@dataclass
class Package:
    kind: str                         # "gguf", "ollama", or "unsupported"
    path: str                         # the GGUF file, the manifest, or the folder
    where: str                        # "USB NAME"
    name: str = ""                    # the suggested model name
    size: int = 0                     # bytes to copy (the model file)
    model_file: str = ""              # the GGUF (for an ollama folder: its blob)
    sha256: str = ""                  # the expected SHA-256 of model_file ("" = none supplied)
    checksum_from: str = ""           # where it came from
    template: str = ""
    parameters: dict = field(default_factory=dict)
    info: dict = field(default_factory=dict)    # from the GGUF header
    problems: list = field(default_factory=list)   # any: it cannot be installed
    notes: list = field(default_factory=list)      # warnings to show

    @property
    def installable(self):
        return self.kind in ("gguf", "ollama") and not self.problems


# ---- reading a GGUF header, with limits ------------------------------------
_TYPE_SIZE = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_FILE_TYPE = {0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1",
              10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M",
              16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K", 19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S",
              22: "IQ3_XS", 23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S", 27: "IQ3_M",
              28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16"}
# bytes per block and elements per block of a tensor type (the common ones;
# an unknown type is not size-checked)
_BLOCK = {0: (4, 1), 1: (2, 1), 30: (2, 1), 2: (18, 32), 3: (20, 32), 6: (22, 32), 7: (24, 32),
          8: (34, 32), 10: (84, 256), 11: (110, 256), 12: (144, 256), 13: (176, 256),
          14: (210, 256), 15: (292, 256), 24: (1, 1), 25: (2, 1), 26: (4, 1), 27: (8, 1),
          28: (8, 1)}
EMBED_ARCHS = {"bert", "nomic-bert", "jina-bert-v2", "t5encoder", "nomic-bert-moe"}


class _Reader:
    def __init__(self, f, size):
        self.f, self.size, self.pos = f, size, 0

    def take(self, n):
        if n < 0 or self.pos + n > self.size:
            raise ImportError_("malformed", "the file ends early")
        data = self.f.read(n)
        if len(data) != n:
            raise ImportError_("malformed", "the file ends early")
        self.pos += n
        return data

    def skip(self, n):
        if n < 0 or self.pos + n > self.size:
            raise ImportError_("malformed", "the file ends early")
        self.f.seek(n, 1)
        self.pos += n

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.take(8))[0]

    def string(self, keep=SMALL_FILE):
        n = self.u64()
        if n > 64 * 1024 * 1024:
            raise ImportError_("malformed", "a text field is too long")
        if n > keep:
            self.skip(n)
            return None
        return self.take(n).decode("utf-8", "replace")

    def value(self, vtype, depth=0):
        if vtype == 8:
            return self.string()
        if vtype == 9:
            if depth:
                raise ImportError_("malformed", "nested arrays")
            etype, count = self.u32(), self.u64()
            if count > 50_000_000:
                raise ImportError_("malformed", "an array is too long")
            if etype in _TYPE_SIZE:
                self.skip(count * _TYPE_SIZE[etype])
            elif etype == 8:
                for _ in range(count):
                    self.skip(self.u64())
            else:
                raise ImportError_("malformed", "unknown array type %d" % etype)
            return None
        if vtype not in _TYPE_SIZE:
            raise ImportError_("malformed", "unknown value type %d" % vtype)
        data = self.take(_TYPE_SIZE[vtype])
        fmt = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?",
               10: "<Q", 11: "<q", 12: "<d"}[vtype]
        return struct.unpack(fmt, data)[0]


def read_gguf(path):
    """What the header says: architecture, name, size label, quantization,
    context length, chat template, whether it is an embedding model, and
    the parameter count. Raises ImportError_("malformed" / "unsupported")
    for anything damaged, cut off, absurd or too old."""
    try:
        size = os.path.getsize(path)
        f = open(path, "rb")
    except OSError as e:
        raise ImportError_("removed", type(e).__name__) from e
    with f:
        r = _Reader(f, size)
        if r.take(4) != b"GGUF":
            raise ImportError_("malformed", "not a GGUF file")
        version = r.u32()
        if version == 1:
            raise ImportError_("unsupported", "GGUF version 1 is too old")
        if version not in (2, 3):
            raise ImportError_("malformed", "unknown GGUF version %d" % version)
        n_tensors, n_kv = r.u64(), r.u64()
        if n_tensors > 1_000_000 or n_kv > 100_000:
            raise ImportError_("malformed", "impossible counts in the header")
        kv = {}
        for _ in range(n_kv):
            key = r.string(keep=1024)
            if key is None:
                raise ImportError_("malformed", "a key is too long")
            vtype = r.u32()
            keep_big = key == "tokenizer.chat_template"
            if vtype == 8 and keep_big:
                kv[key] = r.string(keep=TEMPLATE_CHARS * 4)
            else:
                kv[key] = r.value(vtype)
        align = kv.get("general.alignment") or 32
        if not isinstance(align, int) or align <= 0 or align > 1 << 20:
            raise ImportError_("malformed", "bad alignment")
        params, ends = 0, []
        for _ in range(n_tensors):
            name = r.string(keep=1024)
            if name is None:
                raise ImportError_("malformed", "a tensor name is too long")
            n_dims = r.u32()
            if n_dims > 8:
                raise ImportError_("malformed", "a tensor has too many dimensions")
            dims = [r.u64() for _ in range(n_dims)]
            ttype, offset = r.u32(), r.u64()
            count = 1
            for d in dims:
                count *= d
            params += count
            if ttype in _BLOCK:
                per, elems = _BLOCK[ttype]
                ends.append(offset + (count + elems - 1) // elems * per)
            else:
                ends.append(offset)
        data_start = (r.pos + align - 1) // align * align
        if n_tensors and (data_start > size or max(ends) > size - data_start):
            raise ImportError_("malformed", "the file is cut off (an incomplete copy?)")
    arch = kv.get("general.architecture") or ""
    if not isinstance(arch, str) or not arch:
        raise ImportError_("malformed", "no architecture in the header")
    ctx = kv.get("%s.context_length" % arch)
    ft = kv.get("general.file_type")
    return {
        "architecture": arch,
        "name": kv.get("general.name") if isinstance(kv.get("general.name"), str) else "",
        "size_label": kv.get("general.size_label") if isinstance(kv.get("general.size_label"), str) else "",
        "parameters": params,
        "quantization": _FILE_TYPE.get(ft, "type %s" % ft) if ft is not None else "",
        "context_length": ctx if isinstance(ctx, int) else 0,
        "chat_template": bool(kv.get("tokenizer.chat_template")),
        "embedding": arch in EMBED_ARCHS or "%s.pooling_type" % arch in kv,
        "version": version,
        "tensors": n_tensors,
    }


def params_label(info):
    if info.get("size_label"):
        return info["size_label"]
    n = info.get("parameters") or 0
    if n >= 1e9:
        return "%.1fB" % (n / 1e9)
    if n >= 1e6:
        return "%dM" % round(n / 1e6)
    return ""


# ---- checksums and Modelfiles found next to a GGUF ----------------------------
def _small(path):
    """A small text file from the stick, or None (too large, unreadable, a link)."""
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > SMALL_FILE:
            return None
        with open(path, "rb") as f:
            return f.read(SMALL_FILE).decode("utf-8", "replace")
    except OSError:
        return None


def supplied_checksum(gguf):
    """(sha256 hex, where it came from) for the GGUF, from "<file>.sha256" or
    a SHA256SUMS / sha256sum.txt / checksums.txt list next to it, or ("", "").
    Two sources that disagree are reported as "conflict"."""
    folder, base = os.path.dirname(gguf), os.path.basename(gguf)
    found = []
    side = _small(gguf + ".sha256")
    if side:
        m = re.search(r"\b([0-9a-fA-F]{64})\b", side)
        if m:
            found.append((m.group(1).lower(), base + ".sha256"))
    for lst in ("SHA256SUMS", "SHA256SUMS.txt", "sha256sum.txt", "sha256sums.txt", "checksums.txt"):
        text = _small(os.path.join(folder, lst))
        if not text:
            continue
        for line in text.splitlines():
            m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
            if m:                                    # "hash  name" (sha256sum)
                h, name = m.group(1), m.group(2)
            else:                                    # "SHA256 (name) = hash" (BSD)
                m = re.match(r"^\s*SHA256\s*\((.+?)\)\s*=\s*([0-9a-fA-F]{64})\s*$", line)
                if not m:
                    continue
                name, h = m.group(1), m.group(2)
            if os.path.basename(name.strip()) == base:
                found.append((h.lower(), lst))
    hashes = {h for h, _ in found}
    if len(hashes) > 1:
        return "conflict", ", ".join(src for _, src in found)
    return (found[0] if found else ("", ""))


def parse_modelfile(text, gguf_name):
    """(template, parameters) from a Modelfile next to the GGUF. Only FROM
    naming that very file, TEMPLATE, PARAMETER (known keys), SYSTEM and
    LICENSE (both ignored: Noah sends its own instructions) are accepted.
    Raises ImportError_("unsupported") for anything else: another FROM
    could make ollama download a model, an ADAPTER or MESSAGE changes it."""
    template, params = "", {}
    i, lines = 0, text.splitlines()
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        word, rest = word.upper(), rest.strip()
        if rest.startswith('"""'):                  # a multi-line value
            body = rest[3:]
            while '"""' not in body and i < len(lines):
                body += "\n" + lines[i]
                i += 1
            if '"""' not in body:
                raise ImportError_("unsupported", "a Modelfile value is not closed")
            rest = body.split('"""', 1)[0]
        elif rest.startswith('"') and rest.endswith('"') and len(rest) >= 2:
            rest = rest[1:-1]
        if word == "FROM":
            target = rest.strip()
            if target.startswith("./"):
                target = target[2:]
            if target != gguf_name:
                raise ImportError_("unsupported", "the Modelfile names another model (FROM %s)" % target[:40])
        elif word == "TEMPLATE":
            if len(rest) > TEMPLATE_CHARS:
                raise ImportError_("unsupported", "the template is too long")
            template = rest
        elif word == "PARAMETER":
            key, _, val = rest.partition(" ")
            key, val = key.strip().lower(), val.strip()
            if key not in PARAM_KEYS or not val or len(val) > 200:
                raise ImportError_("unsupported", "unknown parameter %s" % key[:30])
            if key == "stop":
                params.setdefault("stop", []).append(val.strip('"'))
            else:
                try:
                    params[key] = int(val) if re.fullmatch(r"-?\d+", val) else float(val)
                except ValueError:
                    raise ImportError_("unsupported", "a parameter is not a number")
        elif word in ("SYSTEM", "LICENSE"):
            continue
        else:
            raise ImportError_("unsupported", "the Modelfile uses %s" % word[:20])
    return template, params


def suggest_name(text, tag=""):
    """A safe ollama model name from a file or model name."""
    base = re.sub(r"\.gguf$", "", os.path.basename(text or ""), flags=re.IGNORECASE).lower()
    base = re.sub(r"[^a-z0-9._-]+", "-", base).strip("-._") or "model"
    tag = re.sub(r"[^a-z0-9._-]+", "-", (tag or "").lower()).strip("-._") or "usb"
    return "%s:%s" % (base[:60], tag[:30])


def valid_name(name):
    return bool(_NAME_OK.match(name or ""))


# ---- scanning a stick -----------------------------------------------------------
def _gguf_package(path, where):
    pkg = Package("gguf", path, where, name=suggest_name(path))
    try:
        st = os.stat(path)
        pkg.size = st.st_size
    except OSError:
        pkg.problems.append("removed")
        return pkg
    pkg.model_file = path
    if _SPLIT.search(path):
        pkg.kind = "unsupported"
        pkg.problems.append("split")
        return pkg
    if pkg.size > MAX_MODEL_BYTES:
        pkg.problems.append("too-large")
    try:
        pkg.info = read_gguf(path)
    except ImportError_ as e:
        pkg.problems.append(e.reason if e.reason != "removed" else "removed")
        pkg.notes.append(e.detail)
        return pkg
    pkg.sha256, pkg.checksum_from = supplied_checksum(path)
    if pkg.sha256 == "conflict":
        pkg.problems.append("checksum")
        pkg.notes.append("the checksum files disagree")
        pkg.sha256 = ""
    mf = _small(os.path.join(os.path.dirname(path), "Modelfile"))
    if mf is not None:
        try:
            pkg.template, pkg.parameters = parse_modelfile(mf, os.path.basename(path))
        except ImportError_ as e:
            if re.search(r"(?im)^\s*FROM\s+\S", mf) and os.path.basename(path) not in mf:
                pass                                 # a Modelfile for another file: not ours
            else:
                pkg.problems.append("unsupported")
                pkg.notes.append(e.detail)
    tag = (pkg.info.get("quantization") or "usb").lower()
    pkg.name = suggest_name(path, tag)
    _notes(pkg)
    return pkg


def _notes(pkg):
    if not pkg.sha256 and "checksum" not in pkg.problems:
        pkg.notes.append("no-checksum")
    if pkg.info.get("embedding"):
        pkg.notes.append("embedding")
    elif not pkg.info.get("chat_template") and not pkg.template:
        pkg.notes.append("no-template")


def _ollama_packages(models_dir, where):
    """Each manifest in a copied ollama models folder, as a Package."""
    out = []
    root = os.path.join(models_dir, "manifests")
    blobs = os.path.join(models_dir, "blobs")
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            mpath = os.path.join(dirpath, fname)
            rel = os.path.relpath(mpath, root).split(os.sep)
            if os.path.islink(mpath) or len(rel) < 2:
                continue
            pkg = Package("ollama", mpath, where, name=suggest_name(rel[-2], rel[-1]))
            out.append(pkg)
            text = _small(mpath)
            try:
                man = json.loads(text) if text and len(text) <= MANIFEST_BYTES else None
            except ValueError:
                man = None
            if not isinstance(man, dict) or not isinstance(man.get("layers"), list):
                pkg.problems.append("malformed")
                pkg.notes.append("the manifest is not readable")
                continue
            model = None
            for layer in man["layers"]:
                if not isinstance(layer, dict):
                    continue
                mt, dg = str(layer.get("mediaType", "")), str(layer.get("digest", ""))
                hexd = dg[7:] if dg.startswith("sha256:") else ""
                if not _HEX64.match(hexd):
                    pkg.problems.append("malformed")
                    pkg.notes.append("a layer has a bad digest")
                    break
                bpath = os.path.join(blobs, "sha256-" + hexd)
                if mt.endswith(".model"):
                    model = (bpath, hexd, layer.get("size"))
                elif mt.endswith((".adapter", ".projector")):
                    pkg.kind = "unsupported"
                    pkg.problems.append("unsupported")
                    pkg.notes.append("adapters and vision parts are not supported")
                elif mt.endswith((".template", ".params")):
                    text = _small(bpath)
                    if text is None or hashlib.sha256(text.encode("utf-8")).hexdigest() != hexd:
                        pkg.problems.append("checksum")
                        pkg.notes.append("a small layer does not match its checksum")
                        break
                    if mt.endswith(".template"):
                        pkg.template = text[:TEMPLATE_CHARS]
                    else:
                        try:
                            p = json.loads(text)
                            pkg.parameters = {k: v for k, v in p.items() if k in PARAM_KEYS} \
                                if isinstance(p, dict) else {}
                        except ValueError:
                            pkg.problems.append("malformed")
            if pkg.problems:
                continue
            if model is None:
                pkg.problems.append("malformed")
                pkg.notes.append("no model layer")
                continue
            pkg.model_file, pkg.sha256, pkg.checksum_from = model[0], model[1], "ollama"
            try:
                if os.path.islink(model[0]) or not os.path.isfile(model[0]):
                    raise OSError("missing blob")
                pkg.size = os.path.getsize(model[0])
                if isinstance(model[2], int) and model[2] != pkg.size:
                    raise ImportError_("malformed", "the model file has the wrong size")
                pkg.info = read_gguf(model[0])
            except ImportError_ as e:
                pkg.problems.append(e.reason)
                pkg.notes.append(e.detail)
                continue
            except OSError:
                pkg.problems.append("malformed")
                pkg.notes.append("the model file is missing")
                continue
            if pkg.size > MAX_MODEL_BYTES:
                pkg.problems.append("too-large")
            _notes(pkg)
    return out


def scan(folders):
    """Every model package in [(folder, where)]: GGUF files, copied ollama
    folders, and what cannot be installed. Links are never followed."""
    found, looked = [], 0
    for folder, where in folders:
        if not os.path.isdir(folder):
            continue
        base = folder.rstrip(os.sep).count(os.sep)
        for dirpath, dirs, files in os.walk(folder, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and not os.path.islink(os.path.join(dirpath, d)))
            if "manifests" in dirs and os.path.isdir(os.path.join(dirpath, "blobs")):
                found.extend(_ollama_packages(dirpath, where))
                dirs[:] = [d for d in dirs if d not in ("manifests", "blobs")]
            if dirpath.count(os.sep) - base >= SCAN_DEPTH:
                dirs[:] = []
            safetensors = False
            for fname in sorted(files):
                looked += 1
                if looked > SCAN_LIMIT:
                    return found
                path = os.path.join(dirpath, fname)
                if fname.startswith(".") or os.path.islink(path) or not os.path.isfile(path):
                    continue
                low = fname.lower()
                if low.endswith(".gguf"):
                    found.append(_gguf_package(path, where))
                elif low.endswith(".safetensors"):
                    safetensors = True
            if safetensors:
                found.append(Package("unsupported", dirpath, where, name=os.path.basename(dirpath),
                                     problems=["safetensors"]))
    return found


# ---- installing -------------------------------------------------------------------
def ollama_models_dir():
    """Where ollama keeps its models (for the disk space check): its own
    service's OLLAMA_MODELS (on the Jetson the models can live on /data),
    else Noah's environment, else the usual places."""
    env = os.environ.get("OLLAMA_MODELS")
    try:
        import subprocess
        out = subprocess.run(["systemctl", "show", "ollama", "-p", "Environment"], capture_output=True,
                             text=True, timeout=5).stdout
        m = re.search(r"OLLAMA_MODELS=(\S+)", out or "")
        if m:
            env = m.group(1).strip('"')
    except Exception:
        pass
    for d in ([env] if env else []) + list(OLLAMA_MODEL_DIRS):
        if d and os.path.isdir(d):
            return d
    return "/"


def _free(path):
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path or "/").free


def _same_fs(a, b):
    def dev(p):
        while p and not os.path.exists(p):
            p = os.path.dirname(p)
        return os.stat(p or "/").st_dev
    try:
        return dev(a) == dev(b)
    except OSError:
        return True


def check_disk(size):
    """Raises ImportError_("disk") unless the staging copy and ollama's copy
    both fit with DISK_RESERVE to spare."""
    models_dir = ollama_models_dir()
    need_stage = size + DISK_RESERVE
    if _same_fs(STAGING_DIR, models_dir):
        if _free(STAGING_DIR) < 2 * size + DISK_RESERVE:
            raise ImportError_("disk", "%.1f GB needed" % ((2 * size + DISK_RESERVE) / 1e9))
    elif _free(STAGING_DIR) < need_stage or _free(models_dir) < need_stage:
        raise ImportError_("disk", "%.1f GB needed" % (need_stage / 1e9))


def cleanup_staging():
    """Remove what an interrupted install left (a power cut, a crash)."""
    try:
        for name in os.listdir(STAGING_DIR):
            if name.startswith("noah-import-"):
                try:
                    os.remove(os.path.join(STAGING_DIR, name))
                except OSError:
                    pass
    except OSError:
        pass


def installed_names():
    try:
        r = requests.get(OLLAMA + "/api/tags", timeout=(3, 10))
        r.raise_for_status()
        return {m.get("name") for m in r.json().get("models", []) if isinstance(m, dict)}
    except Exception as e:
        raise ImportError_("offline", type(e).__name__) from e


def _ollama_version():
    try:
        v = requests.get(OLLAMA + "/api/version", timeout=(3, 10)).json().get("version", "")
        return tuple(int(x) for x in re.findall(r"\d+", v)[:3])
    except Exception:
        return ()


def _open_source(path):
    return open(path, "rb")


def _copy_and_hash(src, dst, size, progress, cancel):
    h = hashlib.sha256()
    done = 0
    try:
        f = _open_source(src)
    except OSError as e:
        raise ImportError_("removed", type(e).__name__) from e
    with f, open(dst, "wb") as out:
        os.fchmod(out.fileno(), 0o600)
        while True:
            if cancel is not None and cancel.is_set():
                raise ImportError_("cancelled")
            try:
                block = f.read(CHUNK)
            except OSError as e:                     # the stick was pulled
                raise ImportError_("removed", type(e).__name__) from e
            if not block:
                break
            try:
                out.write(block)
            except OSError as e:
                raise ImportError_("disk", type(e).__name__) from e
            h.update(block)
            done += len(block)
            if progress:
                progress("copy", done, size)
        out.flush()
        os.fsync(out.fileno())
    if done != size:
        raise ImportError_("removed", "the file changed while it was read")
    return h.hexdigest()


def _upload(path, digest, size, progress, cancel):
    url = "%s/api/blobs/sha256:%s" % (OLLAMA, digest)
    try:
        if requests.head(url, timeout=(3, 30)).status_code == 200:
            if progress:
                progress("upload", size, size)
            return                                   # ollama has this exact file already
    except requests.RequestException as e:
        raise ImportError_("offline", type(e).__name__) from e

    class Body:                                  # a file with a known length, so the
        def __init__(self, f):                   # upload has a Content-Length (no
            self.f, self.sent = f, 0             # chunked encoding), progress and a
                                                 # way to stop
        def __len__(self):
            return size

        def read(self, n=-1):
            if cancel is not None and cancel.is_set():
                raise ImportError_("cancelled")
            block = self.f.read(CHUNK if n is None or n < 0 else n)
            self.sent += len(block)
            if progress and block:
                progress("upload", self.sent, size)
            return block
    try:
        with open(path, "rb") as f:
            r = requests.post(url, data=Body(f), timeout=(10, 600))
    except ImportError_:
        raise
    except requests.RequestException as e:
        if cancel is not None and cancel.is_set():
            raise ImportError_("cancelled") from e
        raise ImportError_("ollama", "upload failed (%s)" % type(e).__name__) from e
    if r.status_code not in (200, 201):
        raise ImportError_("ollama", "upload refused (HTTP %d)" % r.status_code)


def _create(name, digest, pkg, progress):
    """Create the model from the uploaded blob, the way this ollama supports."""
    version = _ollama_version()
    new_api = version >= (0, 5, 5) or version == ()   # files + blobs; older: a Modelfile
    bodies = []
    if new_api:
        b = {"model": name, "files": {"model.gguf": "sha256:" + digest}, "stream": True}
        if pkg.template:
            b["template"] = pkg.template
        if pkg.parameters:
            b["parameters"] = pkg.parameters
        bodies.append(b)
    lines = ["FROM @sha256:%s" % digest]
    if pkg.template:
        lines.append('TEMPLATE """%s"""' % pkg.template.replace('"""', '"\\""'))
    for k, v in sorted(pkg.parameters.items()):
        for item in (v if isinstance(v, list) else [v]):
            lines.append("PARAMETER %s %s" % (k, json.dumps(item) if isinstance(item, str) else item))
    bodies.append({"name": name, "model": name, "modelfile": "\n".join(lines) + "\n", "stream": True})
    last = None
    for body in bodies:
        try:
            r = requests.post(OLLAMA + "/api/create", json=body, stream=True, timeout=(10, CREATE_TIMEOUT))
        except requests.RequestException as e:
            raise ImportError_("offline", type(e).__name__) from e
        error, ok = None, False
        if r.status_code >= 400:
            try:
                error = r.json().get("error", "HTTP %d" % r.status_code)
            except ValueError:
                error = "HTTP %d" % r.status_code
        else:
            for raw in r.iter_lines():
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if msg.get("error"):
                    error = str(msg["error"])
                    break
                if progress:
                    progress("create", 0, 0)
                if msg.get("status") == "success":
                    ok = True
        if ok:
            return
        last = error or "no success reported"
        if "modelfile" not in body and not re.search(r"modelfile|neither|required|invalid", last, re.I):
            break                                    # a real error, not an older API
    raise ImportError_("ollama", (last or "")[:200])


def _delete_model(name):
    try:
        requests.delete(OLLAMA + "/api/delete", json={"model": name, "name": name}, timeout=(3, 60))
    except requests.RequestException:
        pass


def install(pkg, name=None, progress=None, cancel=None, overwrite=False):
    """Install the package as model `name` (default: its suggested name).
    Returns the name. Raises ImportError_; nothing is left behind on failure
    (the staging copy goes, and a model that failed its check is removed)."""
    name = (name or pkg.name or "").strip().lower()
    if not pkg.installable:
        raise ImportError_(pkg.problems[0] if pkg.problems else "unsupported")
    if not valid_name(name):
        raise ImportError_("name", name[:40])
    have = installed_names()
    existed = name in have or (":" not in name and name + ":latest" in have)
    if existed and not overwrite:
        raise ImportError_("exists", name)
    try:
        size = os.path.getsize(pkg.model_file)
    except OSError as e:
        raise ImportError_("removed", type(e).__name__) from e
    if size != pkg.size:
        raise ImportError_("removed", "the file changed since it was found")
    if size > MAX_MODEL_BYTES:
        raise ImportError_("too-large")
    check_disk(size)
    os.makedirs(STAGING_DIR, mode=0o700, exist_ok=True)
    stage = os.path.join(STAGING_DIR, "noah-import-%s.gguf" % uuid.uuid4().hex)
    created = False
    try:
        digest = _copy_and_hash(pkg.model_file, stage, size, progress, cancel)
        if pkg.sha256 and digest != pkg.sha256:
            raise ImportError_("checksum", "expected %s…, got %s…" % (pkg.sha256[:12], digest[:12]))
        read_gguf(stage)                             # the copy itself, not just the stick
        if progress:
            progress("verify", size, size)
        _upload(stage, digest, size, progress, cancel)
        if cancel is not None and cancel.is_set():
            raise ImportError_("cancelled")
        _create(name, digest, pkg, progress)
        created = not existed
        if name not in installed_names() and name + ":latest" not in installed_names():
            raise ImportError_("verify", "ollama does not list it")
        r = requests.post(OLLAMA + "/api/show", json={"model": name}, timeout=(3, 30))
        if r.status_code >= 400:
            raise ImportError_("verify", "ollama cannot read it")
        return name
    except ImportError_ as e:
        if created and e.reason == "verify":
            _delete_model(name)
        raise
    except Exception as e:
        if created:
            _delete_model(name)
        raise ImportError_("ollama", type(e).__name__) from e
    finally:
        try:
            os.remove(stage)
        except OSError:
            pass
