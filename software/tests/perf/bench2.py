"""One cold-start case per process: python3 tests/perf/bench2.py MODE PREFETCH(0/1)
MODE albanian: first Albanian message after a fresh start (translator not loaded)
MODE firstaid: first aid message with the embedding model unloaded (idle >5 min)
Prints one JSON line: wall time of the message and of the load inside it."""
import json, subprocess, sys, time
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # tests/, for stubs
import stubs  # noqa
import requests
_post = requests.post
emb = []


def post(url, *a, **k):
    t = time.perf_counter()
    try:
        return _post(url, *a, **k)
    finally:
        if url.endswith("/api/embed") and k.get("json", {}).get("input") != ["warm up"]:
            emb.append(time.perf_counter() - t)


requests.post = post
import assistant, translator
mode, pre = sys.argv[1], sys.argv[2] == "1"
get_wait = []
_real_get = translator._get


def timed_get():
    t = time.perf_counter()
    try:
        return _real_get()
    finally:
        get_wait.append(time.perf_counter() - t)


if mode == "albanian":
    msg, typing = "Si ta bëj bukën në shtëpi pa maja?", 8.0
else:
    msg, typing = "My friend was stung by a wasp and his face is swelling.", 6.0
    _post(assistant.OLLAMA + "/api/embed", json={"model": "nomic-embed-text", "input": ["x"],
          "keep_alive": 0}, timeout=60)
    for _ in range(30):                          # wait until ollama really dropped it
        if "nomic" not in subprocess.run(["ollama", "ps"], capture_output=True, text=True).stdout:
            break
        time.sleep(0.5)
if pre:
    assistant.prefetch(msg)                      # what the UI does as the text is typed
time.sleep(typing)                               # the user typing the message
translator._get = timed_get
t = time.perf_counter()
assistant.converse(msg, assistant.Conversation())
total = time.perf_counter() - t
print("RESULT " + json.dumps({"mode": mode, "prefetch": pre, "total_s": round(total, 2),
                              "translator_wait_s": round(sum(get_wait), 2),
                              "embed_s": round(emb[0], 2) if emb else None}))
