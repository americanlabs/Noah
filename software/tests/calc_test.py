"""The calculator: sums, units, Albanian wording, what it must leave to the
model, hostile input, and where it sits in a conversation (no model needed)."""
import random, sys, time
import stubs  # noqa: F401
import assistant, calc
from fractions import Fraction

fails = []


def check(name, ok, detail=""):
    print("%-4s %s %s" % ("OK" if ok else "FAIL", name, detail if not ok else ""))
    if not ok:
        fails.append(name)


for q, want in [
        ("What is 18% of 250?", "18% of 250 = 45"), ("25*14", "25 × 14 = 350"), ("what is 1,250 x 3?", "1,250 × 3 = 3,750"),
        ("calculate (12.5+7.5)/4", "(12.5 + 7.5) ÷ 4 = 5"), ("square root of 144", "√144 = 12"),
        ("what is the square root of 2", "√2 ≈ 1.414214"), ("sa bën 12 herë 5?", "12 × 5 = 60"),
        ("sa është 15 për qind e 80?", "15% of 80 = 12"), ("convert 5 miles to km", "5 miles = 8.04672 km"),
        ("72 F in celsius", "72 °F ≈ 22.222222 °C"), ("how many seconds in 2 hours", "2 hours = 7,200 seconds"),
        ("what is -5 + 3", "-5 + 3 = -2"), ("what is 2+3*4", "2 + 3 × 4 = 14"), ("0.1+0.2", "0.1 + 0.2 = 0.3")]:
    check("answers:%s" % q, calc.answer(q) == want, "(%r)" % calc.answer(q))
for q in ["24/7", "12/11/2026", "2-3", "Tell me about the 1990s", "What is 5?", "who won in 1998-2000", "what is 3,5 + 2",
          "5 % 3", "200 + 10%", "1/0", "what is 5 in roman numerals", "", "call 112-113", "What is 5G?", "covid-19",
          "convert 5 kg to km", "-300 C in F", "How many moons does Mars have?", "+355 69 123 4567"]:
    check("left-to-the-model:%s" % q, calc.answer(q) is None, "(%r)" % calc.answer(q))
t0 = time.time()
for q in ["9**9**9", "2^100000", "((((" * 60 + "1", "__import__('os').system('ls')+1", "1+" * 5000 + "1",
          "what is " + "9" * 190 + " * 9", "-" * 150 + "1", "sqrt " * 30 + "4", "0^-1", "what is 10^400 * 10^400"]:
    check("hostile:%s" % q[:20], calc.answer(q) is None or len(calc.answer(q)) < 400)
check("hostile-fast", time.time() - t0 < 2.0, "(%.1f s)" % (time.time() - t0))
rnd = random.Random(4)
bad = 0
for _ in range(3000):                            # random sums, against exact fractions built by hand
    n = [rnd.randint(1, 99) for _ in range(rnd.randint(2, 6))]
    ops = [rnd.choice("+-*/") for _ in n[1:]]
    expr = str(n[0]) + "".join(o + str(v) for o, v in zip(ops, n[1:]))
    terms = [Fraction(n[0])]
    for o, v in zip(ops, n[1:]):
        if o == "*":
            terms[-1] *= v
        elif o == "/":
            terms[-1] /= v
        else:
            terms.append(Fraction(v if o == "+" else -v))
    bad += calc.evaluate(expr) != sum(terms)
check("random-sums-exact", bad == 0, "(%d differ)" % bad)
check("numbers-from-the-question", calc.drawn_from("3*12-5", "Sam has 3 boxes of 12 eggs and breaks 5. How many are left?")
      and not calc.drawn_from("8*5/12+8*10/12", "How much sleep do a 5 year old and a 10 year old each need?")
      and calc.drawn_from("80*(100-25)/100", "A coat costs 80 and is 25% off. What is the price?"))
check("show", calc.show(Fraction(1, 3)) == "0.333333" and calc.show(Fraction(-5, 2)) == "-2.5"
      and calc.show(Fraction(1234567)) == "1,234,567")

asked = []


def no_model(*a, **k):
    asked.append(a)
    raise RuntimeError("no model")


assistant._model_call = no_model
c = assistant.Conversation()
r = assistant.converse("What is 47 * 83?", c)
check("answered-without-the-model", r.body == "47 × 83 = 3,901" and not asked and not r.failed, "(%r)" % r.body)
check("kept-in-the-conversation", c.last() and c.last()["reply_en"] == "47 × 83 = 3,901")
real = assistant.safety.fired_rules
assistant.safety.fired_rules = lambda *a: ["some-rule"]
check("safety-rule-wins", assistant._exact_answer("What is 2 + 2?", "What is 2 + 2?", False) is None)
assistant.safety.fired_rules = real
print("ALL PASS" if not fails else "FAILURES: %s" % ", ".join(fails))
sys.exit(1 if fails else 0)
