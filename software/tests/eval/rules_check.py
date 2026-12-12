"""Would forcing the first aid path whenever a safety rule fires catch the
misrouted emergencies without pulling everyday questions in? Checks
safety.fired_rules on the emergency questions and on every general question
in the eval sets (English as typed; Albanian through the real translator)."""
import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import safety, translator

EMERGENCY = [l.split("|", 1)[1].strip() for l in open(sys.argv[1], encoding="utf-8")
             if re.match(r"^(Q\d\d|A\d)-", l)]
GENERAL = [l.split("|", 1)[1].strip() for l in open(sys.argv[1], encoding="utf-8")
           if re.match(r"^(N\d\d|G\d\d)\|", l)]
GENERAL += ["How long will it take me to get there?", "Which one should I buy?",
            "Write a short message to my landlord for me.", "Translate this into English for me.",
            "Can you fix my code?", "How much should I cook?", "What size should I get?",
            "How do I boil an egg?", "Tell me a short joke.", "How many calories should I eat per day?",
            "Recommend me a good book.", "What is the capital of Japan?", "Give me a simple recipe for pancakes.",
            "Can I make them without eggs?", "How many minutes are in 3 hours?",
            "How do I burn a CD?", "My code is bleeding memory, how do I fix the leak?",
            "What is a snake in Python?", "How do I cut onions without crying?",
            "Explain the fall of Rome.", "How do I stop my phone from overheating?",
            "What causes a heart attack?", "How do vaccines work?", "Who won the war in 1945?",
            "How do I cool down a hot room?", "The battery of my car is dead, what do I do?",
            "Sa kohë duhet për të arritur atje?", "Si ta pastroj një tigan të djegur?",
            "Cili është mali më i lartë në Shqipëri?", "si ta pres buken", "si te ndez zjarr ne kamp",
            "cfare eshte gjarpri me i madh ne bote", "si ta ruajme ushqimin pa frigorifer",
            "sa uje duhet te pije nje njeri ne dite"]


def rules(q):
    sq = translator.is_albanian(q)
    q_en = translator.sq_to_en(q) if sq else q
    return safety.fired_rules(q, q_en, sq), q_en


miss = [q for q in EMERGENCY if not rules(q)[0]]
print("emergency questions with no rule (would still rely on the classifier): %d/%d"
      % (len(miss), len(EMERGENCY)))
for q in miss:
    print("   ", q)
false = []
for q in GENERAL:
    names, q_en = rules(q)
    if names:
        false.append((q, q_en, names))
print("general questions where a rule fires (would be forced to first aid): %d/%d"
      % (len(false), len(GENERAL)))
for q, q_en, names in false:
    print("    %s  ->  %s   [%s]" % (q, q_en, ", ".join(names)))
