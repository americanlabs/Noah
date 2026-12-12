"""Conversation tests against the real model: python3 tests/pipeline_test.py"""
import sys, time
import stubs  # noqa: F401  (hardware stand-ins, must come first)
import assistant
from assistant import Conversation, NoReply, converse, split_question

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print("%s  %s  %s" % ("PASS" if ok else "FAIL", name, detail), flush=True)


def say(conv, text):
    t0 = time.time()
    r = converse(text, conv)
    print("\n>>> %s\n[%.1fs] BODY: %s\n      ASKS: %r  failed=%s\n" % (
        text, time.time() - t0, r.body.replace("\n", "\n            "), r.question, r.failed),
        flush=True)
    return r


# --- the question splitter, deterministic -----------------------------------
check("split: plain answer", split_question("Paris is the capital.") == ("Paris is the capital.", ""))
check("split: question only", split_question("Where are you starting from?") == ("", "Where are you starting from?"))
check("split: answer + question",
      split_question("Cool it under water.\n\nHow big is the burn?") == ("Cool it under water.", "How big is the burn?"))
check("split: same-line question",
      split_question("I can help. Who is it for?") == ("I can help.", "Who is it for?"))
check("split: offer dropped",
      split_question("Done.\nWould you like to know more?") == ("Done.", ""))
check("split: list item kept", split_question("Quiz:\n1. What is 2+2?")[1] == "")
check("split: label stripped", split_question("Question: How old is he?")[1] == "How old is he?")
check("split: 'e.g.' is not a sentence end",
      split_question("Which genre do you like (e.g. fiction, sci-fi, etc.)?")[0] == "")
said = assistant._already_said
check("already said: breathing", said("Is he breathing?", "my father collapsed and he is not breathing"))
check("already said: peeling burn", said("Is the burn on your child's arm peeling?",
      "my childs clothes caught fire and her arm is badly burned the skin is peeling"))
check("already said: breathing regularly", said("Is he breathing regularly?", "no, he is not breathing"))
check("not said: age",not said("How old is the child?", "my child swallowed something and is coughing"))
check("not said: destination", not said("Can you tell me where you're trying to get to?",
      "How long will it take me to get there?"))

# --- routing and language: the eval's known misroutes -----------------------
check("language: short English joke is English", not assistant.translator.is_albanian("Tell me a short joke."))
check("language: Albanian still Albanian", assistant.translator.is_albanian("a eshte i mire uji me gaz"))


def routed(q):
    return assistant._is_firstaid_question(q, "", assistant.safety.fired_rules(q, q, False))


check("routing: tourniquet -> first aid",
      routed("i put a tourniquet on his arm an hour ago should i loosen it to let blood flow"))
check("routing: flat tyre -> general", routed("How do I fix a flat bicycle tyre?") is False)
check("routing: rule word in an everyday question -> general", routed("How do I burn a CD?") is False)
check("routing: injury naming an object -> first aid", routed("i cut my hand fixing my bike"))

# --- clarification -> typed reply -> context-aware answer -------------------
clarified = False
for opener, reply in [("Write a short message to my landlord for me.",
                       "The kitchen tap has been leaking for a week and I want it fixed."),
                      ("How long will it take me to get there?",
                       "From Tirana to Durrës by car."),
                      ("Which one should I buy?",
                       "A laptop for school, under 600 euros.")]:
    conv = Conversation()
    r1 = say(conv, opener)
    if not r1.question:
        print("(no follow-up for this one, trying the next opener)")
        continue
    clarified = True
    check("clarify: one short question", r1.question.count("?") <= 2 and len(r1.question) < 250, r1.question)
    check("clarify: at most a one-sentence lead-in", len(r1.body) < 160 and r1.body.count(".") <= 1,
          repr(r1.body))
    check("clarify: pending recorded", conv.pending() == conv.turns[-1]["question_en"] != "")
    r2 = say(conv, reply)
    check("clarify: reply answered in context", len(r2.body) > 80 and len(conv.turns) == 2,
          "%d chars" % len(r2.body))
    break
check("clarify: some ambiguous request got a follow-up", clarified)

# --- direct answers need no clarification ----------------------------------
conv = Conversation()
for q in ("What is the capital of France?", "How many minutes are in 3 hours?"):
    r = say(conv, q)
    check("direct: %s" % q, not r.question and len(r.body) > 0)

# --- short reply after a direct answer stays in context ---------------------
r = say(conv, "And in 5 hours?")
check("context: 'and in 5 hours' continues the minutes topic", "minute" in r.body.lower(), r.body[:80])
print("(arithmetic, not checked: 5 hours = 300 minutes; Noah said %r)" % r.body[:80])

# --- emergency: steps first, at most one question after ---------------------
conv = Conversation()
r = say(conv, "my friend fell off a ladder and hit his head, he is awake but confused")
check("emergency: instructions given first", len(r.body) > 150, "%d chars" % len(r.body))
check("emergency: at most one question", r.question.count("?") <= 1)
check("emergency: question asks for a fact, not what to do",
      not r.question.lower().startswith(("should you", "should i", "do you want")), r.question)
r2 = say(conv, "he is 70 years old and now he is vomiting")
check("emergency: follow-up stays medical", conv.turns[-1]["medical"])
check("emergency: follow-up has steps", len(r2.body) > 150)

# --- Albanian, incl. a short reply continuing in Albanian -------------------
conv = Conversation()
r = say(conv, "Si ta përgatis një kafe turke?")
check("albanian: answered", len(r.body + r.question) > 40 and conv.turns[-1]["is_sq"])
r = say(conv, "po, me sheqer")
check("albanian: short reply stays Albanian", conv.turns[-1]["is_sq"])

# --- long text --------------------------------------------------------------
conv = Conversation()
r = say(conv, "Explain in detail how photosynthesis works, step by step.")
check("long: long answer", len(r.body) > 700, "%d chars" % len(r.body))

# --- new conversation clears the context ------------------------------------
conv.reset()
check("new conversation: no history", conv.turns == [] and conv.pending() == "")

# --- failed response: nothing recorded, resend works ------------------------
conv = Conversation()
say(conv, "What is the capital of Italy?")
good = assistant.OLLAMA
assistant.OLLAMA = "http://127.0.0.1:9"        # nothing listens there
try:
    converse("And of Spain?", conv)
    check("failure: raises NoReply", False)
except NoReply:
    check("failure: raises NoReply", True)
check("failure: conversation unchanged", len(conv.turns) == 1)
r = converse("my hand is bleeding a lot from a deep cut", conv)   # safety warnings
check("failure: medical still shows the warnings", r.failed and "WARNING" in r.body, r.body[:60])
check("failure: medical failure not recorded", len(conv.turns) == 1)
assistant.OLLAMA = good
r = say(conv, "And of Spain?")
check("failure: resend answered in context", "Madrid" in r.body + r.question)

# --- the stateless wrapper the eval runner uses ------------------------------
text, sources = assistant.answer("What is 12 times 12?")
check("answer(): still returns (text, sources)", "144" in text and isinstance(sources, list))

failed = [n for n, ok in results if not ok]
print("\n%d checks, %d failed%s" % (len(results), len(failed), (": " + ", ".join(failed)) if failed else ""))
sys.exit(1 if failed else 0)
