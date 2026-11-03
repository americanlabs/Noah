"""Resuming saved conversations: context restoration, isolation between
conversations, the context-window budget. No model needed:
    python3 tests/context_test.py            (exit code 1 on any failure)
With --model it also checks the token estimate and a worst-case prompt
against the real model through ollama."""
import os, sys, tempfile
import stubs  # noqa: F401  (hardware stand-ins, must come first)

import assistant
import history
import safety

fails = []


def check(name, ok, detail=""):
    print("%s %s %s" % ("OK  " if ok else "FAIL", name, detail), flush=True)
    if not ok:
        fails.append(name)


# ---- a fake ollama that records every call, and a fake reference search ----
calls = []
MEDICAL_ANSWER = ("Keep the person still and calm, and keep the bitten limb still and below "
                  "the heart. Remove rings and tight clothing before the swelling grows. Do not "
                  "cut the wound or suck the venom. Get to medical care as fast as possible.")


class Resp:
    status_code = 200

    def __init__(self, d):
        self._d = d

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def fake_post(url, *a, json=None, **k):
    calls.append((url.rsplit("/", 1)[-1], json))
    if url.endswith("/api/chat"):
        q = json["messages"][-1]["content"]
        return Resp({"message": {"content": "General answer about: %s." % q.rstrip("?")}})
    system = json.get("system", "")
    if system == assistant.SYSTEM_PROMPT:
        return Resp({"response": MEDICAL_ANSWER})
    medical = any(w in json["prompt"].lower() for w in ("snake", "bite", "swell", "bleed"))
    return Resp({"response": "FIRSTAID" if medical else "GENERAL"})   # the classifier


class FakeRetriever:
    def __init__(self):
        self.queries = []
        self.docs = ["x"]

    def search(self, q, k=4, timeout=None):
        self.queries.append(q)
        return (["Snakebite: keep the person still, the limb immobile, no tourniquet.",
                 "Remove rings and watches before swelling starts."], ["IFRC", "WHO"])


real_post, real_retriever = assistant.requests.post, assistant.retriever
assistant.requests.post = fake_post
assistant.retriever = FakeRetriever()


def chat_calls():
    return [j for u, j in calls if u == "chat"]


def medical_calls():
    return [j for u, j in calls if u == "generate" and j.get("system") == assistant.SYSTEM_PROMPT]


store = history.HistoryStore(os.path.join(tempfile.mkdtemp(), "h", "history.db"))
bread = store.add_exchange(None, "How do I bake bread?", "Mix flour, water, yeast and salt, knead, let it rise.",
                           user_en="How do I bake bread?",
                           reply_en="Mix flour, water, yeast and salt, knead, let it rise.")
snake = store.add_exchange(None, "A snake bit my friend on the ankle", "Keep him still. Is the bite swelling?",
                           "Is the bite swelling?", user_en="A snake bit my friend on the ankle",
                           reply_en="Keep him still.", question_en="Is the bite swelling?", medical=True)

# 1. Resume and ask a follow-up: the earlier exchange is the context, the
#    system prompt is untouched, the new exchange goes into the SAME conversation
conv = assistant.Conversation(history=store)
check("restore", conv.restore(bread) and conv.history_id == bread)
calls.clear()
assistant.converse("How long should it rise?", conv)
msgs = chat_calls()[-1]["messages"]
check("follow-up-has-context", [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
      and msgs[1]["content"] == "How do I bake bread?" and "yeast" in msgs[2]["content"]
      and msgs[3]["content"] == "How long should it rise?")
check("system-prompt-preserved", msgs[0]["content"] == assistant.GENERAL_SYSTEM)
saved = store.messages(bread)
check("appended-to-same-conversation", conv.history_id == bread and len(store.list_recent()) == 2
      and [m.seq for m in saved] == [0, 1, 2, 3] and saved[2].text == "How long should it rise?"
      and [m.role for m in saved] == ["user", "assistant", "user", "assistant"])
check("resumed-conversation-moves-to-top", store.list_recent()[0].id == bread)

# 2. Switch the same Conversation to the first aid one: only ITS context is
#    used, its open question is answered, retrieval and the safety layer run
calls.clear()
assistant.retriever.queries.clear()
check("restore-other", conv.restore(snake) and conv.pending() == "Is the bite swelling?")
r = assistant.converse("yes it is", conv)
med = medical_calls()
check("medical-branch-after-resume", len(med) == 1 and med[0]["system"] == assistant.SYSTEM_PROMPT)
check("retrieval-uses-restored-subject", assistant.retriever.queries
      and "snake" in assistant.retriever.queries[-1].lower()
      and "bread" not in assistant.retriever.queries[-1].lower(), "(%r)" % assistant.retriever.queries)
p = med[0]["prompt"] if med else ""
check("medical-prompt-isolated", "snake bit my friend" in p and "bread" not in p.lower()
      and 'USER REPLY TO YOUR QUESTION "Is the bite swelling?"' in p and "REFERENCE PASSAGES" in p)
snake_warning = [w for n, _, _, w, _ in safety.RULES if n == "snakebite"][0]
check("safety-warning-after-resume", r.body.startswith(snake_warning) and "Keep the person still" in r.body)
check("saved-to-first-aid-conversation", conv.history_id == snake and len(store.messages(snake)) == 4
      and len(store.messages(bread)) == 4)

# 3. And back: nothing from the first aid conversation leaks into the other
calls.clear()
check("restore-back", conv.restore(bread) and conv.pending() == "")
assistant.converse("And for rye bread?", conv)
all_text = repr(calls)
check("no-mixing-back", chat_calls() and "snake" not in all_text.lower() and not medical_calls()
      and "bread" in repr(chat_calls()[-1]["messages"]).lower())

# 4. Two conversations open side by side never see each other
a, b = assistant.Conversation(history=store), assistant.Conversation(history=store)
a.restore(bread)
b.restore(snake)
calls.clear()
assistant.converse("What flour is best?", a)
assistant.converse("What about the pain?", b)
a_call = chat_calls()[0]["messages"]
b_call = medical_calls()[-1]["prompt"] if medical_calls() else repr(chat_calls()[-1])
check("side-by-side-isolated", "snake" not in repr(a_call).lower() and "bread" not in b_call.lower()
      and "snake" in b_call.lower(), "")
check("side-by-side-saved-apart", a.history_id == bread and b.history_id == snake
      and store.messages(bread)[-2].text == "What flour is best?"
      and store.messages(snake)[-2].text == "What about the pain?")

# 5. A long conversation comes back bounded: the newest 4 exchanges only
long_id = None
for i in range(12):
    long_id = store.add_exchange(long_id, "question %d" % i, "answer %d" % i,
                                 user_en="question %d" % i, reply_en="answer %d" % i)
c = assistant.Conversation(history=store)
c.restore(long_id)
calls.clear()
assistant.converse("one more question", c)
hist = [m["content"] for m in chat_calls()[-1]["messages"][1:-1]]
check("bounded-history", hist == ["question 8", "answer 8", "question 9", "answer 9",
                                  "question 10", "answer 10", "question 11", "answer 11"], "(%r)" % hist)
check("long-conversation-order", [m.seq for m in store.messages(long_id)] == list(range(26)))

# 6. The context window: the oldest exchanges give way, never the system
#    prompt, the passages' best one, or the new message
heavy = "1234567890 " * 64                        # ~700 chars, ~700 tokens of digits
big_hist = []
for i in range(4):
    big_hist += [{"role": "user", "content": "old %d " % i + heavy},
                 {"role": "assistant", "content": "reply %d " % i + heavy}]
q = "What does this mean? " + heavy
kept = assistant._fit_chat(assistant.GENERAL_SYSTEM, big_hist, q)
total = (assistant._tokens(assistant.GENERAL_SYSTEM) + sum(assistant._tokens(m["content"]) for m in kept)
         + assistant._tokens(q) + assistant.GENERAL_REPLY_TOKENS)
check("chat-fits-window", total <= assistant.NUM_CTX - assistant.CONTEXT_MARGIN, "(%d tokens)" % total)
check("chat-drops-oldest-first", kept and kept == big_hist[-len(kept):] and len(kept) % 2 == 0
      and len(kept) < len(big_hist), "(%d of %d kept)" % (len(kept), len(big_hist)))
check("chat-normal-untouched", assistant._fit_chat(assistant.GENERAL_SYSTEM, big_hist[:2], "hi") == big_hist[:2])

turns = [dict(user_en="old question %d " % i + heavy, reply_en="old answer %d " % i + heavy) for i in range(3)]
chunks = ["passage %d " % i + heavy for i in range(4)]
prompt, n_p, n_t = assistant._medical_prompt(chunks, ["S%d" % i for i in range(4)], turns,
                                             "USER QUESTION", "Is this dangerous?", "")
used = (assistant._tokens(assistant.SYSTEM_PROMPT) + assistant._tokens(prompt)
        + assistant._tokens(assistant.RETRY_ASK) + assistant.MEDICAL_REPLY_TOKENS)
check("medical-fits-window", used <= assistant.NUM_CTX - assistant.CONTEXT_MARGIN, "(%d tokens)" % used)
check("medical-history-gives-way-first", n_t == 0 and n_p >= 1 and "passage 0" in prompt
      and prompt.rstrip().endswith("USER QUESTION: Is this dangerous?\n\nANSWER:"), "(%d passages, %d exchanges)" % (n_p, n_t))
real_like = ["Snakebite: keep the person still and the bitten limb immobile below the level of "
             "the heart. Do not cut the wound or apply a tourniquet. " * 6] * 4
small_turns = [dict(user_en="my friend was bitten", reply_en="Keep him still. " * 20)] * 3
_, n_p2, n_t2 = assistant._medical_prompt(real_like, ["A", "B", "C", "D"], small_turns,
                                          "USER QUESTION", "what now", "")
check("medical-normal-untouched", n_p2 == 4 and n_t2 == 3)

# 7. A failed restore changes nothing: no half-loaded, mixed context
c = assistant.Conversation(history=store)
c.restore(bread)
before = (list(c.turns), c.history_id)


class Broken:
    def get(self, cid):
        raise history.HistoryError("file damaged")


c.history = Broken()
check("failed-restore-keeps-current", c.restore(snake) is False and (c.turns, c.history_id) == before)
c.history = store
check("missing-restore-keeps-current", c.restore("0" * 32) is False and (c.turns, c.history_id) == before)

# 8. Messages that do not alternate (a reply without its message, two
#    messages in a row) still pair up correctly
odd = store.add_exchange(None, "first", "one", user_en="first", reply_en="one")
db = store._db
db.execute("INSERT INTO messages (id, conversation_id, seq, role, created_at, text, text_en) "
           "VALUES ('u-extra', ?, 2, 'user', 0, 'lost message', 'lost message')", (odd,))
db.execute("INSERT INTO messages (id, conversation_id, seq, role, created_at, text, text_en) "
           "VALUES ('u-real', ?, 3, 'user', 0, 'second', 'second')", (odd,))
db.execute("INSERT INTO messages (id, conversation_id, seq, role, created_at, text, text_en) "
           "VALUES ('a-real', ?, 4, 'assistant', 0, 'two', 'two')", (odd,))
c = assistant.Conversation(history=store)
c.restore(odd)
check("pairs-by-role", [(t["user_en"], t["reply_en"]) for t in c.turns] == [("first", "one"), ("second", "two")])

# 9. The language of a reply follows the RESTORED conversation, not the last one
sq = store.add_exchange(None, "Më kafshoi një gjarpër", "Mbaje të qetë. A po fryhet?", "A po fryhet?",
                        user_en="A snake bit me", reply_en="Keep still.", question_en="Is it swelling?",
                        medical=True, is_sq=True)
c = assistant.Conversation(history=store)
c.restore(sq)
sq_short = assistant._is_sq("po", c)
c.restore(snake)
en_short = assistant._is_sq("po", c)
check("language-follows-restored", (sq_short is True or not assistant.MT_OK) and en_short is False)

assistant.requests.post, assistant.retriever = real_post, real_retriever

# 10. Against the real model (optional): the estimate does not undercount and
#     a worst-case first aid prompt fits the window
if "--model" in sys.argv:
    import requests

    def count(text):
        r = requests.post(assistant.OLLAMA + "/api/generate", json={
            "model": assistant.MODEL, "prompt": text, "stream": False, "keep_alive": -1,
            "options": {"num_ctx": assistant.NUM_CTX, "num_predict": 1}}, timeout=180).json()
        return r["prompt_eval_count"]
    base = count("x") - 1
    samples = {"system": assistant.SYSTEM_PROMPT, "general": assistant.GENERAL_SYSTEM,
               "code": "def f(x):\n    return [i*i for i in range(x) if i % 3 == 0]  # 2026-11-02\n" * 10,
               "digits": heavy, "albanian": "Mbaje personin të qetë dhe gjymtyrën e kafshuar të palëvizur. " * 8,
               "albanian-plain": "Mbaje personin te qete dhe gjymtyren e kafshuar te palevizur, "
                                 "mos e prit plagen dhe mos e thith helmin. " * 6}
    if real_retriever is not None:
        ch, so = real_retriever.search("my friend was bitten by a snake on the ankle")
        samples["passages"] = "\n\n---\n\n".join("[Source: %s]\n%s" % x for x in zip(so, ch))
    for name, text in samples.items():
        real, est = count(text) - base, assistant._tokens(text)
        check("estimate-not-under:%s" % name, est >= 0.93 * real, "(estimate %d, model %d)" % (est, real))
    if real_retriever is not None:
        long_turns = [dict(user_en="Earlier question %d " % i + "about the swelling and the pain " * 20,
                           reply_en="Earlier answer %d " % i + "keep the limb still and below the heart " * 30)
                      for i in range(3)]
        prompt, n_p, n_t = assistant._medical_prompt(ch, so, long_turns, "USER QUESTION",
                                                     "What should I do now? " + "It is getting worse. " * 60, "")
        real_total = count(assistant.SYSTEM_PROMPT + "\n" + prompt + assistant.RETRY_ASK)
        check("worst-case-fits-model", real_total + assistant.MEDICAL_REPLY_TOKENS <= assistant.NUM_CTX,
              "(%d prompt tokens + %d reply, %d passages and %d exchanges kept)"
              % (real_total, assistant.MEDICAL_REPLY_TOKENS, n_p, n_t))

print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails), flush=True)
sys.exit(1 if fails else 0)
