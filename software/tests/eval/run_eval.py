"""Noah eval runner (hardware stubbed, real model).

  python3 run_eval.py convo  CODE_DIR OUT_BASENAME
  python3 run_eval.py single CODE_DIR QUESTIONS OUT_BASENAME

CODE_DIR holds the assistant.py under test; any module it lacks comes from
software/ or, failing that, /home/aldo. Writes OUT_BASENAME.jsonl (raw) and OUT_BASENAME.txt (readable),
and for convo also grades each scenario against its expectations."""
import json, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))        # tests/, for stubs
import stubs  # noqa: F401  (hardware stand-ins, must come first)

mode, code_dir = sys.argv[1], os.path.abspath(sys.argv[2])
sys.path.insert(0, code_dir)
sys.path.insert(0, HERE)
import assistant
assert os.path.dirname(os.path.abspath(assistant.__file__)) == code_dir, assistant.__file__
print("[eval] code under test: %s" % assistant.__file__, flush=True)


def _write(base, records, text):
    with open(base + ".jsonl", "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write(text)


def run_single(qfile, base):
    records, out = [], []
    qs = [l.strip() for l in open(qfile, encoding="utf-8") if l.strip() and not l.startswith("#")]
    for i, line in enumerate(qs, 1):
        tag, q = line.split("|", 1)
        t0 = time.time()
        try:
            text, sources = assistant.answer(q)
        except Exception as e:                   # record, keep going
            text, sources = "[ERROR] %r" % e, []
        dt = time.time() - t0
        records.append(dict(tag=tag, q=q, text=text, sources=sources, secs=round(dt, 1)))
        out.append("=== %s (%.1fs) ===\n%s\n--- answer ---\n%s\n" % (tag, dt, q, text))
        print("[eval] %d/%d %s %.1fs" % (i, len(qs), tag, dt), flush=True)
        _write(base, records, "\n".join(out))


_STEPS = re.compile(r"(?m)^\s*\d+[.)]\s")
_WARN = re.compile(r"^(WARNING|KUJDES)[^\n]*(\n\n|$)", re.MULTILINE)


def grade(sc, turns):
    """[(check, ok, detail)] for one scenario."""
    res = []
    first, last = turns[0], turns[-1]
    if any("error" in t for t in turns):
        res.append(("no failures", False, "; ".join(t.get("error", "") for t in turns)))
        return res
    if sc.get("ask") is not None:
        asked = bool(first["question"])
        res.append(("asks" if sc["ask"] else "answers directly", asked == sc["ask"],
                    first["question"] or first["body"][:70]))
    if first["question"]:
        res.append(("one question", first["question"].count("?") <= 1, first["question"]))
    if sc.get("final"):
        hay = last["body"] + " " + last["question"]
        res.append(("uses context / right content" if len(turns) > 1 else "right content",
                    bool(re.search(sc["final"], hay, re.IGNORECASE)), "/%s/" % sc["final"]))
    if sc.get("medical") is not None:
        res.append(("branch %s" % ("medical" if sc["medical"] else "general"),
                    last["medical"] == sc["medical"], "medical=%s" % last["medical"]))
    if sc.get("emergency"):
        body = _WARN.sub("", first["body"])      # the model's own text, not the fixed warnings
        steps = len(_STEPS.findall(body))
        res.append(("emergency: steps first", steps >= 2 or len(body) > 250,
                    "%d numbered steps, %d chars" % (steps, len(body))))
        q = first["question"].lower()
        res.append(("emergency: question asks a fact", not q.startswith(
            ("should you", "should i", "do you want", "would you", "can you call")), first["question"]))
    if sc.get("sq"):
        res.append(("stays Albanian", bool(last["is_sq"]), "is_sq=%s" % last["is_sq"]))
    return res


def run_convo(base):
    from conversations import SCENARIOS
    records, out, table = [], [], []
    for n, sc in enumerate(SCENARIOS, 1):
        conv = assistant.Conversation()
        turns = []
        for u in sc["turns"]:
            t0 = time.time()
            rec = dict(user=u)
            before = len(conv.turns)
            try:
                r = assistant.converse(u, conv)
                rec.update(body=r.body, question=r.question, failed=r.failed, sources=r.sources)
            except Exception as e:
                rec.update(error=repr(e))
            rec["secs"] = round(time.time() - t0, 1)
            grew = len(conv.turns) > before or len(conv.turns) == assistant.HISTORY_TURNS
            rec["medical"] = conv.turns[-1]["medical"] if grew and conv.turns else None
            rec["is_sq"] = conv.turns[-1]["is_sq"] if grew and conv.turns else None
            turns.append(rec)
        checks = grade(sc, turns)
        records.append(dict(id=sc["id"], expect={k: v for k, v in sc.items() if k != "turns"},
                            turns=turns, checks=checks))
        lines = ["######## %s" % sc["id"]]
        for t in turns:
            lines.append(">>> YOU: %s   [%.1fs, %s%s]" % (
                t["user"], t["secs"], "medical" if t["medical"] else "general",
                ", Albanian" if t["is_sq"] else ""))
            if "error" in t:
                lines.append("    ERROR: %s" % t["error"])
                continue
            lines.append("    NOAH: " + t["body"].replace("\n", "\n          "))
            if t["question"]:
                lines.append("    NOAH ASKS: " + t["question"])
        for name, ok, detail in checks:
            lines.append("    [%s] %s  (%s)" % ("PASS" if ok else "FAIL", name, detail))
        out.append("\n".join(lines) + "\n")
        table.append((sc["id"], checks))
        print("[eval] %d/%d %s: %s" % (n, len(SCENARIOS), sc["id"],
              " ".join("ok" if ok else "FAIL:" + name for name, ok, _ in checks)), flush=True)
        _write(base, records, "\n".join(out))
    total = sum(len(c) for _, c in table)
    passed = sum(ok for _, c in table for _, ok, _ in c)
    summary = "\nSUMMARY: %d/%d checks passed\n" % (passed, total)
    for sid, c in table:
        bad = [name for name, ok, _ in c if not ok]
        if bad:
            summary += "  %s: %s\n" % (sid, ", ".join(bad))
    print(summary, flush=True)
    _write(base, records, "\n".join(out) + summary)


if mode == "convo":
    run_convo(sys.argv[3])
else:
    run_single(sys.argv[3], sys.argv[4])
print("[eval] DONE", flush=True)
