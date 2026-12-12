"""Library search quality on realistic manuals (tests/perf/manuals.py), and
optionally the answers. Imports the three manuals into a throwaway library with
the real embedding model and reports, per question, the rank of the page that
answers it.
    python3 tests/perf/rank_eval.py OUT.json [--answers N] [--variants]
--variants also scores search settings side by side (this file's experiments)."""
import json, os, re, sys, tempfile, time

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
WORK = tempfile.mkdtemp(prefix="noah-rank-")
os.environ["NOAH_SETTINGS"] = os.path.join(WORK, "settings.json")
os.environ.setdefault("NOAH_MODEL", "llama3.2:3b")
import stubs  # noqa: E402,F401
import assistant, library  # noqa: E402
from testpdf import pdf_bytes  # noqa: E402
from manuals import DOCS, QUESTIONS  # noqa: E402

OUT = sys.argv[1]
R = {}
lib = library.Library(os.path.join(WORK, "lib"))
ids = {}
for name, pages in DOCS.items():
    p = os.path.join(WORK, name)
    open(p, "wb").write(pdf_bytes(pages))
    ids[name] = lib.import_pdf(p).id
all_ids = set(ids.values())


def hit_rank(hits, name, pages):
    for r, h in enumerate(hits, 1):
        if h.filename == name and any(h.page_from <= pg <= h.page_to for pg in pages):
            return r
    return None


def score(search):
    top1 = top2 = top4 = 0
    mrr = 0.0
    rows = []
    for q, name, pages, _ in QUESTIONS:
        hits = search(q)
        r = hit_rank(hits, name, pages)
        top1 += r == 1
        top2 += bool(r) and r <= 2
        top4 += bool(r)
        mrr += 1.0 / r if r else 0.0
        rows.append((q, r, ["%s p.%s" % (h.filename[:6], h.pages) for h in hits]))
    n = len(QUESTIONS)
    return dict(top1="%d/%d" % (top1, n), top2="%d/%d" % (top2, n), top4="%d/%d" % (top4, n),
                mrr=round(mrr / n, 3)), rows


s, rows = score(lambda q: lib.search([q], all_ids))
R["search"] = s
for q, r, hits in rows:
    print("  %-4s %-62s %s" % (r or "-", q[:62], ", ".join(hits)), flush=True)
print("SEARCH", s, flush=True)

if "--answers" in sys.argv:
    n = int(sys.argv[sys.argv.index("--answers") + 1])
    good = cited = 0
    total = 0
    out = []
    for q, name, pages, must in QUESTIONS:
        for _ in range(n):
            c = assistant.Conversation(library=lib)
            c.set_docs(all_ids)
            t0 = time.time()
            r = assistant.converse(q, c)
            body = r.body or ""
            ok = bool(re.search(must, body, re.I))
            src = re.search(r"Sources: (.*)", body)
            cite = bool(src) and name in src.group(1) and any(
                re.search(r"\bp\. [\d, ]*\b%d\b" % pg, src.group(1)) for pg in pages)
            good += ok
            cited += cite
            total += 1
            out.append(dict(q=q, ok=ok, cited=cite, secs=round(time.time() - t0, 1),
                            body=body.replace("\n", " | ")[:300]))
            print("  %s%s %-55s %s" % ("OK " if ok else "BAD", "+" if cite else " ", q[:55],
                                       body.replace("\n", " | ")[:110]), flush=True)
    R["answers"] = dict(correct="%d/%d" % (good, total), cites_right_page="%d/%d" % (cited, total))
    R["answer_rows"] = out
    print("ANSWERS", R["answers"], flush=True)

json.dump(R, open(OUT, "w"), indent=1)
