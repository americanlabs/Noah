"""How often does translator.is_albanian() call short English 'Albanian', and
does it still catch the diacritic-free Albanian the device is typed in?"""
import os, sys
SOFTWARE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, SOFTWARE)
import translator

EN = ["Tell me a short joke.", "What is the capital of Australia?", "Write a haiku about rain.",
      "How do I boil an egg?", "What is 15% of 80?", "Recommend me a good book.",
      "And in 5 hours?", "Which one should I buy?", "Can you fix my code?", "hello there",
      "What size should I get?", "is it ok to exercise every day", "what can you do",
      "Explain what a black hole is in simple words.", "How long will it take me to get there?",
      "my father has chest pain", "he collapsed", "a snake bit my friend", "Thanks!", "yes, please"]
SQ = [l.split("|", 1)[-1].strip() for l in open(os.path.join(SOFTWARE, "eval", "sq_long_questions.txt"), encoding="utf-8")
      if l.strip() and not l.startswith("#")]
SQ += ["si je", "sa ore gjumi duhen ne nate", "a eshte i mire uji me gaz", "cfare ushqimesh kane hekur",
       "a ndihmon mjalti per kollen", "sa shpesh duhet ti laj dhembet", "cfare eshte tensioni i larte i gjakut",
       "si ta mbaj ushqimin te fresket ne udhetim", "Si ta pastroj një tigan të djegur?", "po, me sheqer"]
RUNS = 10
for name, items, want in (("English", EN, False), ("Albanian", SQ, True)):
    wrong = []
    for s in items:
        hits = sum(translator.is_albanian(s) != want for _ in range(RUNS))
        if hits:
            wrong.append("%d/%d  %s" % (hits, RUNS, s))
    print("%s: %d sentences x %d runs, %d sometimes misdetected" % (name, len(items), RUNS, len(wrong)))
    for w in wrong:
        print("   ", w)
