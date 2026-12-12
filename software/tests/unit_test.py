"""Regression tests that need no model and no panel: python3 tests/unit_test.py
(exit code 1 on any failure). Each block names the bug it locks down."""
import os, pty, sys, tempfile, time
import stubs  # noqa: F401  (hardware stand-ins, must come first)

import assistant
import noah_ui as ui
from PIL import Image, ImageDraw

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


class FakeResp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise assistant.requests.HTTPError("HTTP %d" % self.status_code)


# 1. An ollama ERROR reply (model failed to load: HTTP 404/500 with
#    {"error": ...}) must count as "classifier unavailable", which routes to
#    the safety path, not as an empty label that routes to the general branch.
real_post = assistant.requests.post
assistant.requests.post = lambda *a, **k: FakeResp(500, {"error": "model failed to load"})
check("classifier-error-routes-to-safety",
      assistant._is_firstaid_question("my friend fainted and is pale") is None)
assistant.requests.post = lambda *a, **k: FakeResp(200, {"response": "GENERAL"})
check("classifier-general-still-general",
      assistant._is_firstaid_question("what is the capital of peru") is False)
assistant.requests.post = lambda *a, **k: FakeResp(200, {"response": "FIRSTAID"})
check("classifier-firstaid-still-firstaid",
      assistant._is_firstaid_question("my friend fainted and is pale") is True)
assistant.requests.post = real_post

# 2. Text layout: a word wider than the line was drawn past the right edge;
#    code lost its indentation.
d = ImageDraw.Draw(Image.new("L", (8, 8)))
maxw = ui.W - 2 * ui.M
url = "https://example.org/" + "a-very-long-path-segment/" * 12
lines = ui.EPD._wrap(d, "See " + url + " for details.", ui.F_BODY, maxw)
check("long-word-broken", all(d.textlength(l, font=ui.F_BODY) <= maxw for l in lines),
      "(%d lines)" % len(lines))
check("long-word-text-kept", "".join(l.strip() for l in lines).replace(" ", "")
      == ("See" + url + "fordetails."))
code = "def f(x):\n    if x:\n        return 1\n    return 0"
check("code-indentation-kept", ui.EPD._wrap(d, code, ui.F_BODY, maxw) == code.split("\n"))
item = "1. " + "word " * 40
wrapped = ui.EPD._wrap(d, item.strip(), ui.F_BODY, maxw)
check("list-item-hangs", len(wrapped) > 1 and all(l.startswith("   ") for l in wrapped[1:]))

# 3. Markdown and emoji: fences and backticks showed literally, emoji showed
#    as empty boxes, and "# comment" / "**kwargs" inside code were mangled.
md = ("Use `print()` like this 🙂:\n```python\n# say hi\ndef f(**kwargs):\n"
      "    print('hi')\n```\n**Done.**")
plain = ui._plain(md)
check("fences-removed", "```" not in plain and "`" not in plain.split("\n")[0])
check("code-kept-exactly", "# say hi\ndef f(**kwargs):\n    print('hi')" in plain)
check("emoji-removed", "🙂" not in plain and plain.startswith("Use print() like this :"))
check("bold-outside-code-removed", plain.endswith("Done."))

# 4. A follow-up question longer than the 5-line band was cut silently.
v = ui.View("q", "body", "Is it " + "really " * 80 + "this long?")
check("long-question-marked", len(v.qlines) == 5 and v.qlines[4].endswith("…"))

# 5. A hung-up keyboard terminal spun the main loop at 100% CPU forever;
#    now it ends Noah (systemd restarts it on a fresh terminal).
master, slave = pty.openpty()
saved_stdin = os.dup(0)
os.dup2(slave, 0)
os.close(slave)
os.close(master)                                 # hang up the "keyboard"
t0 = time.time()
try:
    for _ in range(100):
        ui.read_bytes(0.1)
    check("hung-up-keyboard-ends", False, "(kept reading)")
except ui.KeyboardGone:
    check("hung-up-keyboard-ends", time.time() - t0 < 10, "(%.1fs)" % (time.time() - t0))
finally:
    os.dup2(saved_stdin, 0)

# 6. Search: a failed embedding call threw away the keyword results too, so
#    the model got no passages at all.
import retrieval


class FakeCol:
    def get(self):
        # three documents: with two, BM25 gives a word found in one of them
        # zero weight, so nothing would score
        return {"ids": ["a", "b", "c"], "documents": [
            "For a burn, cool the skin under running water for 20 minutes.",
            "Snakebite: keep the person still and the limb immobile.",
            "Choking: give up to five back blows between the shoulder blades."],
            "metadatas": [{"source": "IFRC"}] * 3}

    def query(self, **kw):
        raise AssertionError("not reached: the embedding fails first")


real_embed = retrieval._embed
retrieval._embed = lambda *a, **k: (_ for _ in ()).throw(OSError("embed model down"))
chunks, sources = retrieval.Retriever(FakeCol()).search("my hand has a burn", k=1)
retrieval._embed = real_embed
check("bm25-only-when-embedding-fails", len(chunks) == 1 and "burn" in chunks[0])

# 7. Albanian answers: a long paragraph line lost its last sentences (the
#    decoder stops at 300 tokens). Lines are now translated in pieces.
try:
    from transformers import AutoTokenizer
    import translator
    tok = AutoTokenizer.from_pretrained(translator.HF_MODEL, local_files_only=True)
except Exception as e:
    tok = None
    print("SKIP translator pieces (no local tokenizer: %s)" % e)
if tok is not None:
    sents = ["Sentence number %d is about a different plant and the light it needs." % i
             for i in range(1, 30)]
    para = " ".join(sents)
    pieces = translator._pieces(para, tok)
    check("one-sentence-each", pieces == sents)
    check("long-line-nothing-lost", " ".join(pieces) == para)
    check("numbered-step-not-split", translator._sentences("1. Press hard.") == ("1. ", ["Press hard."]))

# 7b. The translator dropped sentences from lines of several (2026-11-30): each
#     sentence goes alone, and step numbers are kept aside.
sent = []
_tr, _gt = translator._translate, translator._get
_us, translator._unsafe = translator._unsafe, lambda en, sq: False    # the stand-in answers in English
translator._get = lambda: (None, None)
translator._translate = lambda texts, src, tgt: sent.extend(texts) or ["<%s>" % t for t in texts]
out = translator.en_to_sq("Do this now:\n1. Press firmly. Do not remove the cloth.\n\n2. Call for help!")
check("every-sentence-translated", sent == ["Do this now:", "Press firmly.", "Do not remove the cloth.",
                                            "Call for help!"], "(%r)" % sent)
check("step-numbers-kept", "\n1. <" in out and "\n2. <" in out and "\n\n" in out, "(%r)" % out)
sent.clear()
q = translator.sq_to_en("Kam djegur dorën. Nuk kam ujë. Çfarë të bëj?")
check("every-question-part-translated", len(sent) == 3 and q.count("<") == 3, "(%r)" % sent)
check("abbreviation-and-decimals", translator._sentences("See Dr. Hoxha at 2.5 km. Go.")[1]
      == ["See Dr. Hoxha at 2.5 km.", "Go."])
check("empty-message", translator.sq_to_en("  ") == "  ")
translator._translate, translator._get = _tr, _gt
translator._unsafe = _us

# 7c. Meaning lost in translation (2026-11-30): "Do not give an unconscious
#     person water" reached the screen as "a conscious person", and "Do NOT move
#     the person" without its "not".
P = translator._prep_en
check("unconscious-reworded", P("Do not give an unconscious person water.") == "Do not give water to a person who has lost consciousness.",
      "(%r)" % P("Do not give an unconscious person water."))
check("unconscious-reworded-2", P("If he is unresponsive, call.") == "If he has lost consciousness, call."
      and P("If she is still unresponsive, get help.") == "If she still does not wake up, get help."
      and P("Is your friend unconscious?") == "Has your friend lost consciousness?")
check("capitals-not", P("Do NOT move the person.") == "Do not move the person.")
check("other-words-kept", P("NASA is in the USA. I am fully conscious.") == "NASA is in the USA. I am fully conscious.")
check("number-range", P("Give 100\u2013120 a minute for 10-15 minutes.") == "Give 100 to 120 a minute for 10 to 15 minutes.")
check("or-bleeding", "or if there is heavy bleeding" in P("If he is not breathing, or bleeding heavily, call."))
U = translator._unsafe
check("lost-not-caught", U("Do not move him.", "L\u00ebvizeni.") and not U("Do not move him.", "Mos e l\u00ebvizni."))
check("avoid-lost-caught", U("Avoid removing the object.", "P\u00ebrpiquni t\u00eb hiqni objektin."))
check("added-not-caught", U("If he bleeds heavily, call.", "N\u00ebse nuk i del gjak, telefononi."))
check("wrong-number-caught", U("Wait 20 minutes.", "Prisni 200 minuta.") and U("Wait 20 minutes.", "Prisni.")
      and not U("Give 1 glass.", "Jepni nj\u00eb got\u00eb."))
check("half-missing-caught", U("Use cold water, not boiling water.", "E jo nga uji."))
check("noise-caught", U("Remove it.", "JE JE JE JE JE JE JE"))
G = translator._guard
check("guard-conscious", "pa ndjenja" in G("Do not give an unconscious person water.", "Mos i jep uj\u00eb nj\u00eb personi n\u00eb nd\u00ebrgjegje."))
check("guard-adds-words", G("Loosen the tourniquet.", "Lirojeni.") == "Lirojeni (turniket).")
check("guard-leaves-good", G("If he is unconscious, call.", "N\u00ebse \u00ebsht\u00eb pa ndjenja, telefono.") == "N\u00ebse \u00ebsht\u00eb pa ndjenja, telefono.")
check("guard-butter", "gjalp\u00eb" in G("Do not use butter.", "Mos p\u00ebrdorni vaj.") and "vaj" in G("Do not use butter or oil.", "Mos p\u00ebrdorni gjalp\u00eb ose vaj."))
calls = []


def fake_mt(texts, src, tgt):
    calls.append(texts)
    return "L\u00ebvizeni." if isinstance(texts, str) else ["L\u00ebvizeni." for _ in texts]


translator._translate, translator._get = fake_mt, lambda: (None, None)
check("never-shows-the-opposite", translator.en_to_sq("Do not move him.") == "Do not move him." and len(calls) == 1, "(%r)" % calls)
translator._translate, translator._get = _tr, _gt
K = translator._keep_terms
check("albanian-term-kept", K("e ka kafshuar rriqra", "She was bitten.") == "She was bitten (tick)." and K("rriqra", "A tick bit her.") == "A tick bit her.")
check("typed-as-written", translator._as_written("shoku im eshte pa ndjenja a duhet ti jap uje").endswith("?")
      and translator._as_written("jam mire") == "Jam mire.")
_has, _load, _ld, _eng = translator._has_opus, translator._load_opus, (translator._tok, translator._ct, translator._failed_at), translator.engine
translator._tok = translator._ct = translator._failed_at = None
translator._has_opus = lambda: True
translator._load_opus = lambda: ({"x": 1}, {"x": 2})
translator._get()
check("opus-when-installed", translator.engine == "opus" and translator.loaded())
translator._tok = translator._ct = translator._failed_at = None
translator._load_opus = lambda: 1 / 0
translator.engine = None
try:
    translator._get()
    check("nllb-backup", translator.engine == "nllb")
except Exception as e:
    print("SKIP nllb backup (not installed: %s)" % e)
translator._has_opus, translator._load_opus, translator.engine = _has, _load, _eng
translator._tok, translator._ct, translator._failed_at = _ld

# 8. Index build: the live index was deleted first, so a failure halfway left
#    a partial index that Noah loaded without a word.
try:
    import chromadb, ingest
except Exception as e:
    ingest = None
    print("SKIP ingest swap (%s)" % e)
if ingest is not None:
    tmp = tempfile.mkdtemp()
    lib = os.path.join(tmp, "lib")
    os.makedirs(lib)
    open(os.path.join(lib, "IFRC_test.txt"), "w").write(
        ("Cool a burn under cool running water for twenty minutes.\n" * 40))
    ingest.LIBRARY, ingest.DB_PATH = lib, os.path.join(tmp, "db")
    ingest.embed = lambda texts: [[0.1, 0.2, 0.3] for _ in texts]
    ingest.build()
    n_good = chromadb.PersistentClient(path=ingest.DB_PATH).get_collection("emergency").count()

    def broken(texts):
        raise OSError("ollama stopped")
    ingest.embed = broken
    try:
        ingest.build()
    except OSError:
        pass
    n_after = chromadb.PersistentClient(path=ingest.DB_PATH).get_collection("emergency").count()
    check("failed-rebuild-keeps-old-index", n_good > 0 and n_after == n_good,
          "(%d chunks before, %d after)" % (n_good, n_after))

# 9. "ok thanks" after Noah asked a first aid question was read as the answer
#    and the whole first aid reply was generated again. Real answers ("no
#    thanks", "ok he is breathing") must still go to the model.
calls = []


def counting_post(*a, **k):
    calls.append(a[0] if a else k.get("url"))
    raise assistant.requests.ConnectionError("no model in this test")


def medical_conv():
    c = assistant.Conversation()
    c.add(user="my friend collapsed", user_en="my friend collapsed",
          reply_en="Check his breathing.\nIs he breathing?", question_en="Is he breathing?",
          medical=True, is_sq=False)
    return c


assistant.requests.post = counting_post
for msg in ("ok thanks", "Okay, thank you so much!", "thx", "great, bye"):
    calls.clear()
    c = medical_conv()
    r = assistant.converse(msg, c)
    check("thanks-closes:%s" % msg, not calls and "welcome" in r.body and not r.question
          and c.pending() == "" and len(c.turns) == 1,
          "(%d model calls, reply %r)" % (len(calls), r.body[:40]))
calls.clear()
r = assistant.converse("faleminderit shume", medical_conv())
check("thanks-closes-albanian", not calls and r.body.startswith("S'ka gjë"), "(%r)" % r.body[:40])
for msg in ("no thanks", "ok he is breathing", "thanks, what about a bee sting?", "ok"):
    calls.clear()
    try:
        assistant.converse(msg, medical_conv())
    except Exception:
        pass                                     # no model here: only the routing counts
    check("still-answered:%s" % msg, bool(calls), "(%d model calls)" % len(calls))
assistant.requests.post = real_post

# 10. Performance changes (2026-11-02) keep their behaviour.
#   a. body and question translated in one call, split back correctly
import translator as tr_mod
real_en_to_sq = tr_mod.en_to_sq
tr_calls = []


def fake_en_to_sq(text):
    tr_calls.append(text)
    return "\n".join("SQ:" + ln if ln.strip() else ln for ln in text.split("\n"))


tr_mod.en_to_sq = fake_en_to_sq
b, q = assistant._to_sq_both("Line one.\n\nLine two.", "Is he awake?")
check("one-call-translation", len(tr_calls) == 1 and b == "SQ:Line one.\n\nSQ:Line two."
      and q == "SQ:Is he awake?", "(%r, %r)" % (b, q))
tr_calls.clear()
check("one-call-no-question", assistant._to_sq_both("Body.", "") == ("SQ:Body.", "") and len(tr_calls) == 1)
tr_mod.en_to_sq = real_en_to_sq

#   b. prefetch loads the translator for Albanian typing and warms the
#      embedding model for first aid typing, at most every 4 minutes
started = []
real_bg, real_loaded = assistant._background, tr_mod.loaded
assistant._background = lambda fn: started.append(getattr(fn, "__name__", repr(fn)))
tr_mod.loaded = lambda: False
saved_retriever = assistant.retriever
assistant.retriever = object()                   # "an index is installed"
assistant._last_embed_warm[0] = None
assistant.prefetch("Si ta bëj bukën në shtëpi")
check("prefetch-albanian-loads-translator", started == ["_get"] or (not assistant.MT_OK and not started),
      "(%r)" % started)
started.clear()
assistant.prefetch("my friend was stung by a wasp")
check("prefetch-first-aid-warms-embedding", started == ["warm"], "(%r)" % started)
started.clear()
assistant.prefetch("my friend was stung by a wasp again")
check("prefetch-warm-rate-limited", started == [], "(%r)" % started)
started.clear()
assistant.prefetch("what is the capital of peru")
check("prefetch-nothing-for-general", started == [], "(%r)" % started)
# right after boot the monotonic clock is near 0: the first warm-up must
# still happen (it was skipped for the first 4 minutes of uptime)
started.clear()
assistant._last_embed_warm[0] = None
real_mono = assistant.time.monotonic
assistant.time.monotonic = lambda: 5.0
try:
    assistant.prefetch("my friend was stung by a wasp")
finally:
    assistant.time.monotonic = real_mono
check("prefetch-warms-right-after-boot", started == ["warm"], "(%r)" % started)
assistant._background, tr_mod.loaded, assistant.retriever = real_bg, real_loaded, saved_retriever

#   c. the boot screen is painted once: skipped when the splash painted it,
#      painted again on a later restart
flag = os.path.join(tempfile.mkdtemp(), "splash-drawn")
open(flag, "w").write("1")
ui.SPLASH_FLAG = flag
n0 = len(ui.EPD.log)
ui.show_boot()
check("boot-skips-after-splash", len(ui.EPD.log) == n0 and not os.path.exists(flag))
ui.show_boot()
check("boot-paints-on-restart", len(ui.EPD.log) == n0 + 1)

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
