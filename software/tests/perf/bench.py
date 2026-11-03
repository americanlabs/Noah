"""Noah performance baseline: python3 tests/perf/bench.py OUT.json (run from software/)
Times every stage with the real model on this machine and counts model calls."""
import json, os, sys, time, statistics as st
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # tests/, for stubs
R = {}
t0 = time.perf_counter()
import stubs  # noqa
t_stubs = time.perf_counter()
import requests
_real_post = requests.post
CALLS = []


def counting_post(url, *a, **k):
    t = time.perf_counter()
    try:
        return _real_post(url, *a, **k)
    finally:
        CALLS.append((url.rsplit("/", 1)[-1], time.perf_counter() - t))


requests.post = counting_post
import assistant
t_import = time.perf_counter()
R["startup_import_assistant_s"] = round(t_import - t_stubs, 2)

import chromadb, retrieval, safety, translator
# startup pieces, measured again in isolation
t = time.perf_counter()
col = chromadb.PersistentClient(path=assistant.DB_PATH).get_collection("emergency")
t1 = time.perf_counter()
ret = retrieval.Retriever(col)
t2 = time.perf_counter()
R["startup_chroma_open_s"] = round(t1 - t, 2)
R["startup_retriever_build_s"] = round(t2 - t1, 2)


def timeit(fn, n=20):
    xs = []
    for _ in range(n):
        t = time.perf_counter(); fn(); xs.append(time.perf_counter() - t)
    return round(st.median(xs) * 1000, 2)       # ms


Q = "my friend was bitten by a snake on the ankle and it is swelling, what do i do"
qx = retrieval.expand(Q)
R["retrieval_query_tokens"] = len(retrieval._tok(qx))
R["retrieval_bm25_scores_ms"] = timeit(lambda: ret.bm25.get_scores(retrieval._tok(qx)))
vec = retrieval._embed(qx)
R["retrieval_embed_ms"] = timeit(lambda: retrieval._embed(qx), 5)
R["retrieval_chroma_query_ms"] = timeit(lambda: col.query(query_embeddings=[vec], n_results=10))
R["retrieval_search_total_ms"] = timeit(lambda: ret.search(Q), 5)

# safety layer
body = ("Keep the person still and calm. Do not cut the wound or suck out the venom. "
        "Remove rings and tight clothing before swelling starts. Keep the bitten limb "
        "below heart level if possible. Get to medical care as fast as you can.\n") * 6
R["safety_fired_rules_ms"] = timeit(lambda: safety.fired_rules(Q, Q, False), 50)
R["safety_danger_scrub_ms"] = timeit(lambda: safety.danger_scrub(body), 20)

# translation
t = time.perf_counter(); translator._get(); R["translator_load_s"] = round(time.perf_counter() - t, 2)
R["lang_is_albanian_ms"] = timeit(lambda: translator.is_albanian("How do I make bread at home?"), 50)
R["translate_sq_to_en_ms"] = timeit(lambda: translator.sq_to_en("gjarpri me kafshoi ne kembe cfare te bej"), 5)
R["translate_en_to_sq_ms"] = timeit(lambda: translator.en_to_sq(body), 3)

# whole messages: wall time and the model calls behind each
MSGS = [("general", "What is the capital of Australia?"),
        ("general_long", "Explain how a refrigerator works."),
        ("medical", "My friend was bitten by a snake on the ankle. What do I do?"),
        ("medical_followup", None),
        ("albanian_general", "Si ta bëj bukën në shtëpi?")]
conv = None
for name, msg in MSGS:
    if name == "medical_followup":
        msg = "It is swelling now."
    else:
        conv = assistant.Conversation()
    CALLS.clear()
    t = time.perf_counter()
    r = assistant.converse(msg, conv)
    R["msg_%s_s" % name] = round(time.perf_counter() - t, 2)
    R["msg_%s_calls" % name] = [(u, round(s, 2)) for u, s in CALLS]

# screen rendering (CPU side; the panel transfer is not measured here)
import noah_ui as ui
reply = assistant.converse("Explain how a refrigerator works.", assistant.Conversation())
R["ui_view_build_ms"] = timeit(lambda: ui.View("Explain how a refrigerator works.", reply.body, "Which part?"))
ui.view = ui.View("Explain how a refrigerator works.", reply.body, "Which part?")
R["ui_chat_image_ms"] = timeit(lambda: ui.chat_image("hello"))
long_buf = "word " * 110
R["ui_input_image_short_ms"] = timeit(lambda: ui.input_image("How long will it take"))
R["ui_input_image_550chars_ms"] = timeit(lambda: ui.input_image(long_buf))


def type_once():
    ui._prev_strip = ui.input_image("How long will it take", None, None)
    ui.update_input("How long will it take m", cur=None)
R["ui_keystroke_update_ms"] = timeit(type_once)
R["ui_home_image_ms"] = timeit(lambda: ui.home_image(""))

if hasattr(assistant, "prefetch"):
    # --- the optimizations, each measured both ways in the same run ---------
    ask = "Is the person awake and able to swallow?"
    old_ms = timeit(lambda: (translator.en_to_sq(body), translator.en_to_sq(ask)), 3)
    new_ms = timeit(lambda: assistant._to_sq_both(body, ask), 3)
    o = (translator.en_to_sq(body), translator.en_to_sq(ask))
    n = assistant._to_sq_both(body, ask)
    R["translate_body+question_2calls_ms"] = old_ms
    R["translate_body+question_1call_ms"] = new_ms
    R["translate_1call_same_text"] = (o == n)

    def unload_embed():
        _real_post(assistant.OLLAMA + "/api/embed", json={"model": "nomic-embed-text",
                   "input": ["x"], "keep_alive": 0}, timeout=60)
        time.sleep(2)

    MED = "My friend was stung by a wasp and his face is swelling."

    def first_aid_message(prefetch):
        unload_embed()
        if prefetch:                              # what the UI does while typing
            assistant._last_embed_warm[0] = None
            assistant.prefetch(MED)
            time.sleep(3.0)                       # a few seconds of typing
        CALLS.clear()
        t = time.perf_counter()
        assistant.converse(MED, assistant.Conversation())
        total = time.perf_counter() - t
        emb = [s for u, s in CALLS if u == "embed"]
        return round(total, 2), round(emb[0], 2) if emb else None

    R["first_aid_after_idle_no_prefetch_s(total,embed)"] = first_aid_message(False)
    R["first_aid_after_idle_prefetch_s(total,embed)"] = first_aid_message(True)

    SQ = "Si ta bëj bukën në shtëpi pa maja?"

    def first_albanian(prefetch):
        translator._tok = translator._ct = None   # as after a fresh start
        if prefetch:
            assistant.prefetch(SQ)
            time.sleep(8.0)                       # typing the sentence
        t = time.perf_counter()
        assistant.converse(SQ, assistant.Conversation())
        return round(time.perf_counter() - t, 2)

    R["first_albanian_no_prefetch_s"] = first_albanian(False)
    R["first_albanian_prefetch_s"] = first_albanian(True)

out = sys.argv[1] if len(sys.argv) > 1 else "/root/bench.json"
json.dump(R, open(out, "w"), indent=1, ensure_ascii=False)
for k, v in R.items():
    print("%-34s %s" % (k, v))
print("BENCH DONE")
