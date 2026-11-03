"""How often Noah gets sums right, with the real model.
    python3 tests/perf/math_eval.py OUT.json [--runs N] [--no-calc]
--no-calc switches the calculator off, for the comparison. Also asks everyday
questions with numbers in them, which the calculator must leave alone."""
import json, os, re, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["NOAH_SETTINGS"] = os.path.join(tempfile.mkdtemp(), "s.json")
os.environ.setdefault("NOAH_MODEL", "llama3.2:3b")
import stubs  # noqa: E402,F401
import assistant  # noqa: E402

SUMS = [("What is 47 * 83?", 3901), ("What is 18% of 250?", 45), ("What is 1234 + 8766 - 450?", 9550),
        ("What is 987 divided by 21?", 47), ("What is 15.75 x 12?", 189), ("What is the square root of 1764?", 42),
        ("What is 2 to the power of 16?", 65536), ("What is (45 + 55) * 12 / 8?", 150),
        ("Convert 26.2 miles to km", 42.164813), ("What is 98.6 F in celsius?", 37), ("How many seconds in 3 hours?", 10800),
        ("What is 37.5% of 640?", 240), ("What is 8463 - 5789?", 2674), ("What is 123 times 456?", 56088),
        ("Convert 75 kg to pounds", 165.346697), ("Sa është 15 për qind e 480?", 72), ("Sa bën 34 herë 27?", 918),
        ("What is 1 / 8?", .125), ("What is 999 * 999?", 998001), ("What is 12.5 + 7.25 * 4?", 41.5)]
STORIES = [
    ("A pack holds 24 bottles. I buy 17 packs and drink 39 bottles. How many bottles are left?", 369),
    ("I drive 340 km using 27.2 litres of fuel. How many km do I get per litre?", 12.5),
    ("A jacket costs 160 euros and is 35% off. How much does it cost now?", 104),
    ("Three friends split a bill of 187.50 equally. How much does each pay?", 62.5),
    ("I need 2.5 litres of water a day for 6 people over 4 days. How many litres is that in total?", 60),
    ("A solar panel gives 80 watts for 6 hours. How many watt hours is that in total?", 480),
    ("I walk 4.5 km per hour. How far do I walk in 3 hours and a half?", 15.75),
    ("A recipe for 4 people uses 300 grams of rice. How much rice do I need for 14 people?", 1050),
    ("I earn 1450 a month and spend 38% on rent. How much is left after rent?", 899),
    ("A battery of 640 Wh runs a 16 W device. How many hours does it last in total?", 40),
    ("I bought 7 notebooks at 3.40 each and paid with 50. How much change do I get?", 26.2),
    ("A tank holds 1200 litres and loses 45 litres per day. How many litres are left after 13 days?", 615),
    ("A train leaves with 248 people, 67 get off and 94 get on. How many people are on it in total?", 275),
    ("The sum of my marks is 432 over 6 tests. What is the average?", 72),
    ("A rope of 45 metres is cut into pieces of 2.5 metres each. How many pieces are there?", 18),
    ("A phone costs 480 plus 20% tax. How much is the total cost?", 576),
    ("I read 35 pages a day. How many days do I need for a book of 420 pages in total?", 12),
    ("A farmer has 18 rows with 26 trees each and cuts down 59 trees. How many trees are left?", 409),
    ("A car uses 6.5 litres per 100 km. How many litres does it use in total for 740 km?", 48.1),
    ("I save 125 a week for 52 weeks and then spend 2300. How much is left?", 4200)]
OTHER = ["How many days a week should I exercise to stay fit at 40?", "How many moons do Mars and Jupiter have in total?",
         "Who won the world cup in 1998 and in 2002?", "How old were the Beatles when they split in 1970?",
         "What is 5G?", "How much sleep do a 5 year old and a 10 year old each need?"]


def number_in(text, want):
    t = (text or "").replace(" ", "").replace(" ", "")
    vals = []
    for m in re.findall(r"-?\d[\d,]*(?:\.\d+)?", t):
        try:
            vals.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return any(abs(v - want) <= max(0.006 * abs(want) if want != int(want) else 1e-9, 1e-9) for v in vals[-6:])


runs = int(sys.argv[sys.argv.index("--runs") + 1]) if "--runs" in sys.argv else 1
if "--no-calc" in sys.argv:
    assistant._exact_answer = lambda *a: None
    assistant._story_sum = lambda *a: None
R = {"rows": []}
for kind, items in (("sums", SUMS), ("stories", STORIES)):
    good, secs, n = 0, 0.0, 0
    for q, want in items:
        for _ in range(runs):
            t0 = time.time()
            try:
                body = assistant.converse(q, assistant.Conversation()).body or ""
            except Exception as e:
                body = "ERROR %s" % type(e).__name__
            secs += time.time() - t0
            n += 1
            ok = number_in(body, want)
            good += ok
            R["rows"].append([kind, q, want, ok, body[:200]])
            if not ok:
                print("  BAD %-60s want %s | %s" % (q[:60], want, body.replace("\n", " ")[:150]), flush=True)
    R[kind] = "%d/%d" % (good, n)
    R[kind + "_avg_s"] = round(secs / n, 2)
    print(kind.upper(), R[kind], "%.2f s each" % (secs / n), flush=True)
for q in OTHER:
    print("  OTHER %-60s calc=%s sum=%s" % (q[:60], assistant._exact_answer(q, q, False), assistant._story_sum(q)), flush=True)
json.dump(R, open(sys.argv[1], "w"), indent=1)
