"""Real low storage and the translator offline (2026-11-03 review). Needs root:
it mounts a small tmpfs that really fills up. Uses the real local ollama.
    sudo python3 tests/perf/lowdisk_offline.py OUT.json"""
import json, os, shutil, socket, subprocess, sys, tempfile

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)
WORK = tempfile.mkdtemp(prefix="noah-lowdisk-")
SMALL = os.path.join(WORK, "small")
os.makedirs(SMALL)
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
os.environ["NOAH_IMPORT_DIR"] = os.path.join(SMALL, "staging")
import stubs  # noqa: E402,F401
LOOKUPS, CONNECTS = [], []
_gai, _conn = socket.getaddrinfo, socket.socket.connect
socket.getaddrinfo = lambda host, *a, **k: (LOOKUPS.append(str(host)), _gai(host, *a, **k))[1]


def conn(self, address):
    if isinstance(address, tuple):
        CONNECTS.append(str(address[0]))
    return _conn(self, address)


socket.socket.connect = conn
import assistant, library, models, modelimport as mi  # noqa: E402
from testpdf import pdf_bytes  # noqa: E402

R = {}
subprocess.run(["mount", "-t", "tmpfs", "-o", "size=6m", "tmpfs", SMALL], check=True)
try:
    lib = library.Library(os.path.join(SMALL, "lib"))
    pdf = os.path.join(WORK, "book.pdf")
    with open(pdf, "wb") as f:
        f.write(pdf_bytes(["Page %d about the river pump and its valve. " % i + "river pump valve " * 120
                           for i in range(600)]))
    R["pdf_mb"] = round(os.path.getsize(pdf) / 1e6, 2)
    library.DISK_RESERVE = 0                     # past the up-front check: the disk really fills
    filler = os.path.join(SMALL, "filler")
    free = shutil.disk_usage(SMALL).free
    with open(filler, "wb") as f:
        f.write(b"\0" * max(0, free - int(os.path.getsize(pdf) * 1.3)))
    try:
        lib.import_pdf(pdf)
        R["pdf_import_full_disk"] = "ok"
    except library.LibraryError as e:
        R["pdf_import_full_disk"] = e.reason
    R["pdf_import_left_files"] = sorted(os.listdir(lib.files))
    os.remove(filler)
    try:
        doc = lib.import_pdf(pdf)
        R["pdf_import_after_space_freed"] = "ok, %d parts" % doc.chunks
    except library.LibraryError as e:
        R["pdf_import_after_space_freed"] = e.reason
    lib.close()
    pkgs = [p for p in mi.scan([(mi.ollama_models_dir(), "TEST")]) if p.installable and not p.info.get("embedding")]
    small = min(pkgs, key=lambda p: p.size)
    try:
        mi.check_disk(small.size)
        R["model_check_disk"] = "ok"
    except mi.ImportError_ as e:
        R["model_check_disk"] = e.reason
    mi.check_disk = lambda size: None            # past the check: the staging copy fills it
    try:
        mi.install(small, "noah-lowdisk-test:latest")
        R["model_import_full_disk"] = "ok"
    except mi.ImportError_ as e:
        R["model_import_full_disk"] = e.reason
    R["model_staging_left"] = os.listdir(mi.STAGING_DIR) if os.path.isdir(mi.STAGING_DIR) else []
    R["model_not_installed"] = "noah-lowdisk-test:latest" not in mi.installed_names()
finally:
    subprocess.run(["umount", SMALL])

# the translator, with a library, offline
models.startup(assistant._estimate)
lib = library.Library(os.path.join(WORK, "lib2"))
doc = lib.import_pdf(pdf)
c = assistant.Conversation(library=lib)
c.set_docs({doc.id})
r = assistant.converse("Si funksionon valvola e pompës?", c)
R["albanian_answer_chars"] = len(r.body)
R["albanian_sources_line"] = r.body.strip().splitlines()[-1][:80]
local = {"127.0.0.1", "localhost", "::1", ""}
R["network_lookups_not_local"] = sorted({h for h in LOOKUPS if h not in local})
R["network_connects_not_local"] = sorted({h for h in CONNECTS if h not in local})
for k, v in R.items():
    print("%-32s %s" % (k, v), flush=True)
json.dump(R, open(sys.argv[1], "w"), indent=1)
print("LOWDISK DONE", flush=True)
