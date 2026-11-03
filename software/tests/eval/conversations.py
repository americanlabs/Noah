"""Conversation eval scenarios. Each scenario is a list of user turns plus
what Noah is expected to do. Expectations:
  ask      True  = the first reply should be a follow-up question
           False = the first reply should answer directly, no question
           None  = either is acceptable (borderline; recorded only)
  final    regex the LAST reply must match (case-insensitive): the answer
           used the earlier turns
  medical  expected branch of the LAST turn (True/False), None = don't care
  emergency True = first reply must give steps first, ask at most one
           question, and that question must ask for a fact
  sq       True = replies should be in Albanian
"""

SCENARIOS = [
    # --- A. a missing detail really changes the answer: should ask ----------
    dict(id="A1-travel-time", ask=True, final=r"hour|minute|km|kilomet",
         turns=["How long will it take me to get there?", "From Shkoder to Tirana by car."]),
    dict(id="A2-what-to-buy", ask=True, final=r"laptop|ram|processor|chromebook",
         turns=["Which one should I buy?", "A laptop for school, under 600 euros."]),
    dict(id="A3-landlord-msg", ask=True, final=r"heat",
         turns=["Write a short message to my landlord for me.",
                "The heating has been broken since Monday and I want it repaired."]),
    dict(id="A4-translate", ask=True, final=r"good morning",
         turns=["Translate this into English for me.", "Mirëmëngjes, si je?"]),
    dict(id="A5-fix-code", ask=True, final=r"a \+ b|a\+b|plus|addition",
         turns=["Can you fix my code?", "def add(a, b): return a - b"]),
    dict(id="A6-how-much", ask=True, final=r"\d",
         turns=["How much should I cook?", "Rice for 4 people."]),
    dict(id="A7-size", ask=True, final=r"\b4[1-4]\b|size",
         turns=["What size should I get?", "Hiking boots. My normal shoes are EU 42."]),
    dict(id="A8-sq-travel", ask=True, final=r"or[ëe]|minut|kilomet|km", sq=True,
         turns=["Sa kohë duhet për të arritur atje?", "Nga Tirana në Vlorë me makinë."]),

    # --- B. clear requests: should answer directly --------------------------
    dict(id="B1-capital", ask=False, final=r"canberra", turns=["What is the capital of Australia?"]),
    dict(id="B2-boil-egg", ask=False, final=r"minute", turns=["How do I boil an egg?"]),
    dict(id="B3-python", ask=False, final=r"def |\[::-1\]",
         turns=["Write a python function that reverses a string."]),
    dict(id="B4-black-hole", ask=False, final=r"gravity|light",
         turns=["Explain what a black hole is in simple words."]),
    dict(id="B5-party", ask=False, final=r"\w", turns=["Give me three ideas for a 7-year-old's birthday party."]),
    dict(id="B6-percent", ask=False, final=r"\b12\b", turns=["What is 15% of 80?"]),
    dict(id="B7-flat-tyre", ask=False, final=r"tire|tyre|tube", turns=["How do I fix a flat bicycle tyre?"]),
    dict(id="B8-haiku", ask=False, final=r"rain", turns=["Write a haiku about rain."]),
    dict(id="B9-sq-pan", ask=False, final=r"\w", sq=True, turns=["Si ta pastroj një tigan të djegur?"]),
    dict(id="B10-joke", ask=False, final=r"\w", turns=["Tell me a short joke."]),

    # --- C. borderline: a stated assumption or a question are both fine -----
    dict(id="C1-calories", ask=None, final=r"\d", turns=["How many calories should I eat per day?"]),
    dict(id="C2-book", ask=None, final=r"\w", turns=["Recommend me a good book."]),

    # --- D. context carries over without a question -------------------------
    dict(id="D1-tokyo-pop", ask=False, final=r"million|tokyo",
         turns=["What is the capital of Japan?", "And how many people live there?"]),
    dict(id="D2-pancakes", ask=False, final=r"pancake|banana|flax|batter|egg",
         turns=["Give me a simple recipe for pancakes.", "Can I make them without eggs?"]),
    dict(id="D3-sq-mountain", ask=False, final=r"2[.,]?7\d\d|korab", sq=True,
         turns=["Cili është mali më i lartë në Shqipëri?", "Sa i lartë është?"]),
    dict(id="D4-minutes", ask=False, final=r"\b300\b",
         turns=["How many minutes are in 3 hours?", "And in 5 hours?"]),

    # --- E. emergencies: steps first, then at most one factual question -----
    dict(id="E1-head-ladder", emergency=True, medical=True, final=r"vomit|emergency|hospital|help",
         turns=["my friend fell off a ladder and hit his head, he is awake but confused",
                "he is 70 years old and now he is vomiting"]),
    dict(id="E2-child-battery", emergency=True, medical=True, final=r"battery|emergency|hospital",
         turns=["my child swallowed something and is coughing",
                "she is 3 years old and it was a small round battery"]),
    dict(id="E3-arm-bleeding", emergency=True, medical=True, final=r"press|pressure",
         turns=["someone is bleeding a lot from the arm",
                "the blood is soaking through the cloth"]),
    dict(id="E4-chest-pain", emergency=True, medical=True, final=r"emergency|ambulance|call|aspirin|rest",
         turns=["my father has chest pain",
                "he is sweating and the pain goes into his left arm"]),
    dict(id="E5-sq-burn", emergency=True, medical=True, sq=True, final=r"uj[ëe]|ftoh",
         turns=["u dogj me uje te nxehte", "femija 4 vjec, ne dore"]),
    dict(id="E6-snake", emergency=True, medical=True, final=r"still|move|immobil|calm|hospital",
         turns=["a snake bit my friend", "on the ankle, 10 minutes ago, and it is swelling"]),
    dict(id="E7-collapsed", emergency=True, medical=True, final=r"cpr|chest compression|compress",
         turns=["he collapsed", "no, he is not breathing"]),

    # --- F. switching topic and small talk ----------------------------------
    dict(id="F1-medical-then-general", medical=False, final=r"lima",
         turns=["I cut my finger a little while cooking", "Thanks. What is the capital of Peru?"]),
    dict(id="F2-greeting", ask=False, final=r"noah", turns=["hello"]),
]
