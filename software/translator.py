#!/usr/bin/env python3
"""Noah translation layer: OPUS-MT (one small model per direction), or NLLB-200-600M
when the OPUS models are not installed or do not load. ctranslate2 int8 on CPU.

MT sandwich: Albanian queries -> English before retrieval; English answers ->
Albanian after generation. The LLM never needs Albanian (gemma3:4b failed it).
Model dirs: /data/models/opus-mt-{sq-en,en-sq}-int8 (Helsinki-NLP), /data/models/nllb-ct2-int8
(facebook/nllb-200-distilled-600M). NOAH_TRANSLATOR=opus or nllb forces one.
"""
import os
import re
# Noah never goes online. The tokenizer comes from the local cache, but
# transformers 4.57 still asked huggingface.co about the model while loading
# it (a "Mistral tokenizer?" check), even with local_files_only: found
# 2026-11-03 by tests/models_test.py, which records every connection. Offline
# mode stops that, and a network without internet can no longer stall the
# first Albanian message on a DNS lookup either.
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
import langdetect
from langdetect import DetectorFactory
DetectorFactory.seed = 0          # langdetect is nondeterministic unless seeded!

HF_MODEL = "facebook/nllb-200-distilled-600M"
CT2_DIR = "/data/models/nllb-ct2-int8"
SQ, EN = "als_Latn", "eng_Latn"
OPUS_DIR = {SQ: "/data/models/opus-mt-sq-en-int8", EN: "/data/models/opus-mt-en-sq-int8"}   # by source
_tok = _ct = None        # OPUS: {source: (source pieces, target pieces)} and {source: translator}
engine = None            # "opus" or "nllb", once loaded
_failed_at = None        # time.monotonic() of the last failed load
RETRY_AFTER = 300        # seconds: a failed load is not retried on every message


import threading
_load_lock = threading.Lock()   # the model may be loaded ahead, while the user
                                # types, so a message must wait for that load
                                # instead of starting a second one


def loaded():
    return _ct is not None


def _has_opus():
    return all(os.path.isfile(os.path.join(d, f)) for d in OPUS_DIR.values()
               for f in ("model.bin", "source.spm", "target.spm"))


def available():
    """Whether any translator is installed."""
    return _has_opus() or os.path.isdir(CT2_DIR)


def _get():
    if _ct is None:
        with _load_lock:
            return _load()
    return _tok, _ct


def _load():
    global _tok, _ct, _failed_at, engine
    if _ct is None:
        import time
        if _failed_at is not None and time.monotonic() - _failed_at < RETRY_AFTER:
            raise RuntimeError("translator unavailable (load failed, retrying later)")
        want = os.environ.get("NOAH_TRANSLATOR", "")
        if want != "nllb" and _has_opus():
            try:
                _tok, _ct = _load_opus()
                engine, _failed_at = "opus", None
                return _tok, _ct
            except Exception as e:               # NLLB is the backup
                print("[translator: OPUS failed (%s)]" % e)
        if want == "opus":
            _failed_at = time.monotonic()
            raise RuntimeError("translator unavailable (OPUS)")
        try:
            import ctranslate2
            from transformers import AutoTokenizer
            # the local cache only: a missing tokenizer turns translation
            # off (like a missing model), it is never downloaded
            tok = AutoTokenizer.from_pretrained(HF_MODEL, local_files_only=True)
            ct = ctranslate2.Translator(CT2_DIR, device="cpu", compute_type="int8",
                                        inter_threads=1, intra_threads=4)
        except Exception:
            _failed_at = time.monotonic()
            raise
        engine = "nllb"                          # before _ct: loaded() means all is set
        _tok, _ct, _failed_at = tok, ct, None
    return _tok, _ct


def _load_opus():
    import ctranslate2
    import sentencepiece
    toks, cts = {}, {}
    for src, d in OPUS_DIR.items():
        cts[src] = ctranslate2.Translator(d, device="cpu", compute_type="int8",
                                          inter_threads=1, intra_threads=4)
        toks[src] = tuple(sentencepiece.SentencePieceProcessor(os.path.join(d, f))
                          for f in ("source.spm", "target.spm"))
    return toks, cts


# a sentence ends at . ! ? after a letter (not "1." of a numbered step), after
# a closing quote or bracket, or after a digit when a capital follows ("for 10
# minutes at 40. Do not...")
_SENT_END = re.compile(r"(?<=[^\W\d_][.!?])\s+|(?<=[.!?][\"')\]])\s+|(?<=[^\w\s.!?][.!?])\s+"
                       r"|(?<=[\d!?][.!?])\s+(?=[A-Z\u00cb\u00c7])|(?<=[!?])\s+")
_LIST_MARK = re.compile(r"^(\s*(?:(?:\d{1,3}[.)]|[-*\u2022])\s+)?)(.*)$", re.DOTALL)
_ABBREV = re.compile(r"(?:\b(?:Dr|Mr|Mrs|Ms|St|No|vs|etc|approx|e\.g|i\.e|p\.sh|nr|z)\.)$", re.IGNORECASE)


def _sentences(line):
    """One line as (its list mark or indent, [its sentences])."""
    mark, rest = _LIST_MARK.match(line).groups()
    out = []
    for part in _SENT_END.split(rest):
        if not part.strip():
            continue
        if out and _ABBREV.search(out[-1]):      # "Dr. Hoxha" is one sentence
            out[-1] += " " + part
        else:
            out.append(part)
    return mark, out


def _pieces(line, tok):
    """The sentences of a line, each translated on its own.

    NLLB is trained on single sentences. Given a line of several it drops some:
    26 of 28 test lines lost content (2026-11-30), among them "Do not remove
    the cloth. Call for help." of a first aid step and the actual question of a
    two part message. One sentence at a time loses none, and is faster (20
    lines: 89 s before, 54 s now, on the Jetson)."""
    return _sentences(line)[1] or [line]


# Words that essentially never appear in English text, a deterministic sq signal.
SQ_STRONG = {
    "cfare", "çfarë", "eshte", "është", "duhet", "bej", "bëj", "kembe", "këmbë",
    "kafshoi", "kafshuar", "dogj", "djeg", "thike", "thikë", "helm", "helmuar",
    "mbytur", "dhemb", "dhimbje", "plage", "plagë", "femija", "fëmija", "gjak",
    "gjarpri", "gjarperi", "gjarpëri", "ndihme", "ndihmë", "zjarr", "fryme",
    "frymë", "vetëdije", "ndjenja", "shpejt", "menjehere", "menjëherë", "shqip",
    "ujë", "uje", "pyetje", "shoku", "vellai", "vëllai", "motra", "nena", "nëna",
    # 2026-08-31 long-eval: colloquial emergency words langdetect missed
    "pickoi", "pickuar", "akrepi", "akrep", "dridhet", "shkume", "shkumë",
    "korrenti", "korrent", "rrjedh", "ndalon", "hundet", "hundët", "ndjen",
    "vjell", "vjella", "kembet", "këmbët", "doren", "dorën", "naten", "natën",
    "qeni", "barku", "zemra", "zemër", "kocka", "krahun", "diarre", "ethe",
    "vapa", "djersit", "ftohte", "ftohtë", "akull", "teli", "ndricues",
    "ndriçues", "detergjent", "piu", "lindjes", "mjek", "dhembi", "dhëmbi",
    # round 8: "me ra acid ne krah" evaded detection (all words EN-plausible)
    "krah", "krahu", "vithja", "vithet", "hunde", "hundes", "vesh", "veshi",
    "gjuhe", "gjuhë", "sperkati", "spërkati", "zbardhues", "ngrire", "ngrirë",
    "bora", "soba", "sobe", "sobën", "mangall", "gjemb", "monedhe", "monedhë",
    "grep", "astme", "pompa", "fasule", "gunge", "gungë", "shkallet",
    "biciklete", "bicikletë", "urinoj", "flluske", "kyci", "kyçi",
    # round 9: inflected forms that evaded detection ("plaga e kembes")
    "plaga", "plagen", "plagës", "kocke", "kockes", "kembes", "gishta",
    "gishtat", "gjoksi", "sharra", "herdhet", "herdheve", "dasme", "hengrem",
    "thoi", "shtypur", "shtatzene", "shtatzënë", "foshnja", "muajshe",
    "fishkellen", "saldimin", "zbehte", "zbehtë", "gjakderdhje",
    # round 10
    "varur", "litar", "bletet", "hale", "peshku", "gozhde", "ndryshkur",
    "shkeli", "unaza", "shushunje", "kerpudha", "tensioni", "perzhit",
    "hekurosur", "theri", "plazh", "oborr", "ngecur", "enjtet",
    # general-mode battery 2026-09-02: everyday words that evaded detection
    "ndihmon", "mjalti", "mjalte", "kollen", "kolla", "dhembet", "dhëmbët",
    "laj", "gjumi", "ushqimin", "fresket",
    # round 12
    "bateri", "gelltitur", "cigare", "paniku", "gjilpera", "mendte",
    "nxire", "qepur", "fjetur", "dridhen",
    # round 13
    "rene", "diellit", "pika", "krampet", "iriq", "kandili", "grire",
    "aksident", "shoferi", "motori", "grusht", "shtremberuar", "aceton",
    "kollitet", "ngeci", "vape",
    # 2026-09-17 review: burn verb forms ("u dogja me soba" had no other signal
    # once "u"/"me" stopped counting as Albanian context)
    "dogja", "dogji", "dogjen", "dogjem", "dogjet", "dogjur", "fyt", "fyti", "fytin",
    # crisis words that carried "po/te/ia" queries once those function words
    # were dropped for colliding with English ("po me digjet soba", "bora te madhe")
    "digjet", "digjem", "madhe", "madh", "sot", "futa", "futi",
}

# SQ_STRONG members that are also ordinary English words. A lone one of these is
# NOT enough to call the text Albanian (it forced e.g. "grep", "vape" to sq and
# round-tripped English through NLLB). They only count alongside a diacritic,
# another Albanian word, or langdetect agreeing.
_SQ_AMBIG = {"grep", "vape", "hale", "bora", "soba", "sot"}
# Albanian function words with no English homograph. One of these next to an
# ambiguous word settles "e kam grep ne dore" as Albanian without langdetect.
# Deliberately absent because they collide with English text: u, e, me, ai, per,
# im/ime (casual "I'm", IME), po (.po/PO), pa/ky/ia (US states), si/sa (SI, SA),
# te, mos, ata (ATA). "ne" (Nebraska) is kept: it carries too much Albanian recall.
_SQ_FUNC = {"ne", "ka", "kam", "eshte", "është", "dhe", "nga", "ti", "cfare", "çfarë",
            "kur", "ku", "tani", "ajo", "je", "kemi", "keni", "nuk", "duhet", "mund",
            "shume", "shumë", "ose", "por", "edhe", "qe", "që", "kjo", "ato", "tij",
            "saj", "ju", "juaj", "jone", "jonë", "mua", "atij", "asaj"}
# English words that are not Albanian words, with or without diacritics. With
# no Albanian word in the text, one of these makes it English: langdetect,
# seeded, calls "Tell me a short joke." Albanian every time. Deliberately
# absent because they are Albanian too: a, i, e, u, me, do, ne, po, pa, si,
# sa, ku, ta, ti, at, are (arë), be (bë), per.
_EN_FUNC = {"the", "is", "it", "in", "on", "of", "and", "to", "you", "your", "my",
            "what", "how", "why", "who", "where", "when", "which", "this", "that",
            "with", "from", "for", "an", "about", "can", "could", "should", "would",
            "will", "does", "did", "have", "has", "please", "tell", "give", "write",
            "explain", "show", "make", "help", "want", "need"}


def is_albanian(text):
    low = text.lower()
    words = set(re.findall(r"[a-zëç]+", low))
    hits = words & SQ_STRONG
    # ë is Albanian-specific (ç is not: "façade"); an unambiguous domain word, or
    # an ambiguous one with Albanian function words around it, is decisive
    if hits - _SQ_AMBIG or "ë" in low or (hits and words & _SQ_FUNC):
        return True
    if words & _EN_FUNC:                         # at most an ambiguous word, in English
        return False                             # ("how do I use grep")
    try:                                         # only an ambiguous word, no Albanian
        return langdetect.detect(text) == "sq"   # context: let the detector decide
    except Exception:                            # ("how do I use grep" -> en)
        return bool(hits)                        # detector unavailable: trust the hit


def _translate(texts, src, tgt):
    tok, ct = _get()
    single = isinstance(texts, str)
    batch = [texts] if single else list(texts)
    if engine == "opus":
        enc, dec = tok[src]
        res = ct[src].translate_batch([enc.encode(t, out_type=str)[:480] + ["</s>"] for t in batch],
                                      max_decoding_length=300, beam_size=2, max_batch_size=16)
        out = [_clean_opus(dec.decode([p for p in r.hypotheses[0] if p != "</s>"]).strip(), t)
               for r, t in zip(res, batch)]
        return out[0] if single else out
    tok.src_lang = src
    srcs = [tok.convert_ids_to_tokens(tok.encode(t, truncation=True, max_length=480))
            for t in batch]
    res = ct.translate_batch(srcs, target_prefix=[[tgt]] * len(srcs),
                             max_decoding_length=300, beam_size=2)
    out = []
    for r in res:
        toks = r.hypotheses[0]
        if toks and toks[0] == tgt:
            toks = toks[1:]
        out.append(tok.decode(tok.convert_tokens_to_ids(toks),
                              skip_special_tokens=True).strip())
    return out[0] if single else out


def _clean_opus(out, src):
    """OPUS was trained on subtitles and software text: their leftovers go."""
    for junk in ("\u266b", "\u266a", "$", "udh\u00ebrr\u00ebfyes"):
        if junk in out and junk not in src:
            out = re.sub(r"\s*" + re.escape(junk) + r"\s*", " ", out).strip()
    return out


# English wording that does not survive translation, replaced by wording that
# does, before it is translated. Found by running 1,168 sentences of real first
# aid answers through both models (2026-11-30): "Do NOT" in capitals became
# noise without its "not" (NLLB), and "an unconscious person" became "a
# conscious person" (NLLB) or an indifferent one (OPUS).
_CAPS = re.compile(r"\b(?:DO|NOT|NEVER|ONLY|ALWAYS|MUST|SIDE|ANY|NO|AND|OR|BACK|STOP|IMMEDIATELY|NOW|BEFORE|AFTER|UNLESS|CANNOT)\b")
_WHO = (r"(person|child|adult|baby|infant|man|woman|boy|girl|victim|friend|patient|casualty|individual|"
        r"brother|sister|son|daughter|husband|wife|father|mother)")
_OUT = r"(?:unconscious|unresponsive|not conscious)"
EN_PREP = [
    (r"(?<=\d)\s*[\u2013\u2014]\s*(?=\d)", " to "),
    (r"(?<=\d)-(?=\d+ (?:minute|second|hour|day|compression|time|step|cm|inch|litre|liter|glass|drop|percent|breath))", " to "),
    # give X to someone unconscious: the recipient last, or it is lost
    (r"\bgive (?:an?|any|the|your) %s %s ((?:any |some )?(?:water|food|drinks?|anything|fluids?|liquids?|milk|medicine|medication|aspirin|juice)\b[^.,;:]*)" % (_OUT, _WHO),
     r"give \2 to a \1 who has lost consciousness"),
    (r"\ban? %s %s\b" % (_OUT, _WHO), r"a \1 who has lost consciousness"),
    (r"\b(the|your|his|her|their|my|any) %s %s\b" % (_OUT, _WHO), r"\1 \2 who has lost consciousness"),
    (r"\b%s (person|people|individual|individuals|victims?|patients?)\b" % _OUT, r"\1 who have lost consciousness"),
    (r"\b(is|are) (he|she|they|it|(?:the|your|his|her) \w+) (?:still )?%s(?=\s*(?:\?|,| or | and ))" % _OUT,
     lambda m: ("have " if m.group(2).lower() == "they" else "has ") + m.group(2) + " lost consciousness"),
    (r"\b(?:is|'s) still %s\b" % _OUT, "still does not wake up"),
    (r"\b(?:are|'re) still %s\b" % _OUT, "still do not wake up"),
    (r"\b(?:is|'s) %s\b" % _OUT, "has lost consciousness"),
    (r"\b(?:are|'re) %s\b" % _OUT, "have lost consciousness"),
    (r"\b(?:becomes|goes|falls) %s\b" % _OUT, "loses consciousness"),
    (r"\b(?:become|go|fall) %s\b" % _OUT, "lose consciousness"),
    (r"\b(?:passes out|faints)\b", "loses consciousness"),
    (r"\b(?:pass out)\b", "lose consciousness"),
    (r"\b(?:passed out|fainted)\b", "lost consciousness"),
    (r"\bfainting\b", "losing consciousness"),
    (r"\bunresponsiveness\b", "loss of consciousness"),
    # "not breathing, or bleeding heavily" came out as "or not bleeding" (OPUS)
    (r"\b(not breathing(?: (?:properly|normally))?),? or bleeding (?:heavily|severely|badly)\b",
     r"\1, or if there is heavy bleeding"),
    (r",? or bleeding (?:heavily|severely|badly)\b", ", or if there is heavy bleeding"),
    (r"\bconsciousness, bleeding heavily, or\b", "consciousness, if there is heavy bleeding, or"),
    (r"\b%s\b" % _OUT, "without consciousness"),
    (r"\bthey loses consciousness", "they lose consciousness"),
    (r"\b(?:the )?EMS(?: arrives?)\b", "the ambulance arrives"),
    (r"\b(?:access|activate) emergency medical services(?: \(EMS\))?", "call emergency medical services"),
    (r"\s*\(EMS\)", ""),
]
# for OPUS only (NLLB has its own list of corrections after the translation)
EN_PREP_OPUS = [
    (r"\b(?:an? )?(?:(makeshift|temporary) )?tourniquet\b", "a tight strap"),
    (r"\b(the|this|that|your|his|her|second|first) a tight strap\b", r"\1 tight strap"),
    (r"\ba ((?:second|first|new|loose) )a? ?tight strap\b", r"a \1tight strap"),
    (r"\b(?:apply|applying)(?= (?:a|the) (?:\w+ )?tight strap)", lambda m: "put" if m.group(0).lower() == "apply" else "putting"),
    (r"\bsplint (it|the \w+|your \w+|his \w+|her \w+) (?:against|to|with)\b", r"tie \1 to"),
    (r"(?:(?<=^)|(?<=[,;:] )|(?<=and )|(?<=then ))splint (it|the \w+|your \w+|his \w+|her \w+)\b", r"tie \1 to a board"),
    (r"\bsplints?\b", "wooden board"),
    (r"\bcool (the|your|his|her) (burn|burned area|burned skin)(?= (?:under|in|with))", r"hold \1 \2"),
    (r"\bhold (the|your|his|her) (burn\w*(?: \w+)?) with (?=(?:\w+ ){0,3}water)", r"hold \1 \2 under "),
    (r"\b(on|to|near|over) (the|a|your|his|her|their) burns?\b(?! (?:with|and|under))", r"\1 \2 burned skin"),
    (r"\b(?:lean|leans) forward\b", "bend forward"),
    (r"(?:(?<=^)|(?<=[,;:] )|(?<=and )|(?<=then )|(?<=to ))cool (?=(?:the|your|his|her|it|them|him|any)\b)(?!(?:\w+ )?(?:down|off))([^.,;:]*?)(?= (?:with|using|by|in|under|until|for)\b|[.,;:]|$)", r"make \1 cold"),
    (r"\b(?:to )?a rolling boil\b", "to the boil"),
    (r"\bbring (it|the water|water) to (?:the|a) boil\b", r"you should boil \1"),
    (r"\band you should boil\b", "and boil"),
    (r"\bdizziness\b", "feeling dizzy"),
    (r"\bpinch (?=(?:the|your|his|her) (?:soft|nose|nostril))", "squeeze "),
    (r"\belevate\b", "raise"),
    (r"^boil (?=(?:the |your |all |it|some )?)", "you should boil "),
    (r"\b(?:affected|injured|wounded|bitten) limb\b", "injured arm or leg"),
    (r"^bleeding that (does not|doesn't|will not|won't) stop", r"the bleeding \1 stop"),
    (r"^bleeding or oozing\b", "blood or liquid that comes"),
    (r"\bscrape (?=(?:an?|the) (?:\w+ )?stinger)", "remove "),
    (r"\bback blows?\b", "blows to the back"),
]


def _prep_en(text):
    """An English sentence in wording that survives translation."""
    out = _CAPS.sub(lambda m: m.group(0).lower(), text)
    for pat, rep in EN_PREP + (EN_PREP_OPUS if engine == "opus" else []):
        out = re.sub(pat, rep, out, flags=re.IGNORECASE)
    if out != text and out[:1].islower() and text[:1].isupper():
        out = out[0].upper() + out[1:]
    return out


# After translation: what the Albanian must say when the English does (and must
# not), with the words added at the end when it does not. Words in brackets are
# better than a first aid step that says the opposite.
_SQ_NEG = re.compile(r"\b(?:mos|nuk|s'\w+|pa|as|jo|kurr\w*|asnj\w*|shmang\w*)\b", re.IGNORECASE)
_EN_NEG = re.compile(r"\b(?:do not|don't|never|must not|should not|shouldn't|cannot|can't|avoid\w*)\b", re.IGNORECASE)
_EN_OUT = re.compile(r"\b(?:unconscious|unresponsive|not conscious|lose consciousness|loses consciousness|lost consciousness|"
                     r"pass(?:es|ed)? out|faint(?:s|ed)\b)", re.IGNORECASE)
_SQ_OUT = re.compile(r"pa ndjenja|pa vet[ëe]dije|pavet[ëe]d|humb\w* (?:vet[ëe]dij|ndjenj)|fik[ëe]t|nuk (?:zgjoh|reag|p[ëe]rgjigj)|"
                     r"mos (?:zgjoh|reag)|alivan|humbje\w* (?:e |t[ëe] )?vet[ëe]dij", re.IGNORECASE)
_GUARD = [   # English, Albanian that must be there, words added otherwise
    (_EN_OUT, _SQ_OUT, "pa ndjenja"),
    (re.compile(r"\btourniquet", re.IGNORECASE), re.compile(r"turnik|tourniquet", re.IGNORECASE), "turniket"),
    (re.compile(r"\bsplint", re.IGNORECASE), re.compile(r"d[ëe]rras|\bshin[ëea]", re.IGNORECASE), "shinë"),
]
_SWAP = [    # English, wrong Albanian, right Albanian
    (r"\b(?:lose|loses|lost|loss of) consciousness|unconscious|unresponsive", r"\b(humb\w*) nd[ëe]rgjegj\w*", r"\1 vetëdijen"),
    (r"\bunconscious|lost consciousness", r"\bn[ëe] nd[ëe]rgjegje\b", "pa ndjenja"),
    (r"\bunconscious|unresponsive", r"\bi pafuqish[ëe]m\b|\be pafuqishme\b|\bi papandehur\b|\bindiferent\w*", "pa ndjenja"),
    (r"^(?!.*\b(?:flames?|fire)\b).*\bburn", r"\bn[ëe] flak[ëe]\w*", "mbi djegien"),
    (r"\b(?:tilt|tilted|tilting)\b.{0,20}\bhead|head.{0,12}\btilted",
     r"\b(?:anoje|ktheja|kthejeni|kthe|ktheni|ule|ulni|uleni|p[ëe]rkule|p[ëe]rkulni|shtrir[ëe]|ngjitni)(?: (?:e|atij|asaj))? kok[ëe]n?(?: e (?:saj|tij|tyre))?(?: (?:mbrapa|prapa|pas))?",
     "anoji kokën prapa"),
    (r"head.{0,12}\btilted", r"\b(?:e saj |e tij |e tyre )?(?:aberted|tilted|e shtrir[ëe])\b", "të anuar"),
    (r"\btourniquet", r"\brripin(?: (?:e|i|të) (?:ngushtë|shtrënguar))?", "turniketin"),
    (r"\btourniquet", r"\brripit?(?: (?:e|i|të) (?:ngushtë|shtrënguar))?", lambda m: "turniketit" if m.group(0).lower().startswith("rripit") else "turniketi"),
    (r"\btourniquet", r"\brrip(?: (?:e|i|të) (?:ngushtë|shtrënguar))?\b", "turniket"),
    (r"\btourniquet", r"\bturniket (të|e|i) (dytë|parë|ri) (?:të|e|i) ngushtë", r"turniket \1 \2"),
    (r"\bcool", r"\b[Zz]bavit\w*", "ftohni"), (r"\bdizz", r"\bzbavitj\w*", "marramendje"),
    (r"\bwheel", r"\btimonin\b", "rrotën"), (r"\bwheel", r"\btimoni\b", "rrota"),
    (r"^(?!.*\boils?\b).*\bbutter\b", r"\bvaj\b", "gjalpë"),
    (r"\bvomit", r"\bvjesht(?:je|a|en|ja)\b", "të vjella"),
    (r"\bstrap|\btourniquet", r"\bmakin[ëe]n\b|\brubin[ëe]n\b", "turniketin"),
]
_NUM_WORDS = re.compile(r"\b(?:nj[ëe]|dy|tre|tri|kat[ëe]r|pes[ëe]|gjasht[ëe]|shtat[ëe]|tet[ëe]|n[ëe]nt[ëe]|dhjet[ëe])\b", re.IGNORECASE)


def _numbers_wrong(en, sq):
    """Numbers the Albanian invents, or loses when they are above 10."""
    norm = lambda t: sorted(re.sub(r"[.,]", "", n) for n in re.findall(r"\d+(?:[.,]\d+)*", t))
    a, b = norm(en), norm(sq)
    return [n for n in b if n not in a] or [n for n in a if n not in b and not (n.isdigit() and int(n) <= 10)]


def _guard(en, sq):
    """One translated sentence, checked against the English it came from."""
    for e, bad, good in _SWAP:
        if re.search(e, en, re.IGNORECASE):
            sq = re.sub(bad, good, sq, flags=re.IGNORECASE)
    for e, must, words in _GUARD:
        if e.search(en) and not must.search(sq):
            m = re.match(r"^(.*?)(\s*[.!?:;,]*)$", sq, re.DOTALL)
            sq = "%s (%s)%s" % (m.group(1), words, m.group(2))
    return sq


_EN_ANYNEG = re.compile(r"\b(?:not|no|never|none|nothing|nobody|neither|nor|without|cannot|unless|un\w+|in\w+|im\w+|dis\w+|avoid\w*|"
                        r"stop\w*|lack\w*|lose\w*|lost|loss|fail\w*|hardly|only|until|less|free|absen\w+|anything|any|from|prevent\w*|non)\b|n't\b", re.IGNORECASE)
_SQ_NEG2 = re.compile(r"\b(?:nuk|mos)\b", re.IGNORECASE)


def _more_negative(en, sq):
    """More "nuk" and "mos" in the Albanian than there are negatives in the English
    (a "do not A or B" may well become "mos A dhe mos B")."""
    if re.match(r"(?:please )?(?:do not|don't|never|avoid)\b", en, re.IGNORECASE):
        return False
    return len(_SQ_NEG2.findall(sq)) > len(_EN_ANYNEG.findall(en))


def _unsafe(en, sq):
    """A translation that must not be shown: a lost "not", an added one, a wrong
    number, or the same word over and over."""
    if _more_negative(en, sq) or len(sq) < 0.62 * len(en) and len(en) > 24:   # half of it is missing
        return True
    return bool((_EN_NEG.search(en) and not _SQ_NEG.search(sq)) or _numbers_wrong(en, sq)
                or re.search(r"(\b\w+\b)(?:[ ,]+\1\b){4,}", sq, re.IGNORECASE))


def _retry(en):
    """Simpler readings of an English sentence whose translation was unsafe."""
    plain = re.sub(r"\s*\([^)]*\)", "", en)
    avoid = re.sub(r"\bavoid (?=\w+ing\b)", "do not start ", plain, flags=re.IGNORECASE)
    return [t for t in (avoid, plain) if t and t != en]


# Crisis-Albanian normalization: panicked typing drops diacritics, which wrecks
# NLLB. Restore the statistically-dominant forms for this domain + fix idioms.
SQ_IDIOMS = [
    ("ka humbur ndjenjat", "ka humbur vetëdijen"),
    ("pa ndjenja", "pa vetëdije"),
    ("i ra te fiket", "ka humbur vetëdijen"),
    ("i bie te fiket", "po humb vetëdijen"),
    # ambiguous nouns NLLB mistranslates, so embed the English term to steer it
    # (round 7: "flluskë"→bubble→trouser flotation; "kyçi"→cord care)
    ("flluske", "blister (fshikëz)"),
    ("flluska", "blister (fshikëz)"),
    ("flluskë", "blister (fshikëz)"),
    ("kyci i kembes", "nyja e këmbës (ankle)"),
    ("kyçi i këmbës", "nyja e këmbës (ankle)"),
    ("rriqra", "rriqra (tick)"),
    ("rriqer", "rriqër (tick)"),
    ("kokerr fasule", "send i vogël (a bean, foreign object)"),
    ("kokërr fasule", "send i vogël (a bean, foreign object)"),
    ("shushunje", "shushunjë (leech)"),
    ("hale peshku", "halë peshku (fish bone)"),
    ("kerpudha te egra", "kërpudha të egra (wild mushrooms)"),
    ("me luge", "me lugë (spoon)"),
    ("gjemb peshku", "gjemb peshku (fish spine splinter)"),
    ("hedh miell", "hedh miell (flour)"),
    ("hape gjumi", "hape gjumi (sleeping pills)"),
    ("uji me gaz", "ujë i gazuar (sparkling water)"),
    ("uje me gaz", "ujë i gazuar (sparkling water)"),
    ("laj dhembet", "laj dhëmbët (brush my teeth)"),
    ("mjalti per kollen", "mjalti për kollën (honey for cough)"),
    ("po me merren mendte", "po më vjen rrotull, gati të më bjerë të fikët (I feel faint and dizzy)"),
    ("me merren mendte", "më vjen rrotull (I feel faint)"),
    ("me shkoi gjilpera", "më hyri gjilpëra (a sewing needle pierced)"),
    ("bateri ore", "bateri ore (button battery)"),
    ("i eshte grire", "është gërvishtur rëndë (badly scraped skin, road rash)"),
    ("grire krahu", "gërvishtur krahu (scraped arm, road rash)"),
    ("kandili i detit", "kandili i detit (jellyfish)"),
    ("iriq deti", "iriq deti (sea urchin)"),
    # "me" + crisis verb = the clitic "më" (bit ME), not "with"
    ("me kafshoi", "më kafshoi"),
    ("me ka kafshuar", "më ka kafshuar"),
    ("me dhemb", "më dhemb"),
    ("me dogji", "më dogji"),
    ("me theri", "më theri"),
    ("me ra", "më ra"),
    ("a ta heq", "a duhet ta heq"),
    # disambiguation: "mbytet" = both choking and drowning; food context = choking
    ("po mbytet me ushqim", "i ka ngecur ushqimi në fyt dhe nuk merr dot frymë"),
    ("po mbytet nga ushqimi", "i ka ngecur ushqimi në fyt dhe nuk merr dot frymë"),
    ("mbytet me ushqim", "i ka ngecur ushqimi në fyt"),
    # stroke idioms: literal MT of "i ra pika" destroys retrieval
    ("i ra pika", "ka pësuar goditje në tru"),
    ("i ka rene pika", "ka pësuar goditje në tru"),
    ("i ka r[ëe]n[ëe] pika", "ka pësuar goditje në tru"),
    ("i varet goja", "i është shtrembëruar goja në një anë"),
    # dialect: "flama" = flu/cold, otherwise MT loses the topic entirely
    ("me ka rene flama", "kam marrë grip"),
    ("me ka r[ëe]n[ëe] flama", "kam marrë grip"),
    ("flama", "gripi"),
]
SQ_WORDS = {
    "te": "të", "ne": "në", "eshte": "është", "jane": "janë", "cfare": "çfarë",
    "bej": "bëj", "ben": "bën", "kembe": "këmbë", "dore": "dorë", "koke": "kokë",
    "qafe": "qafë", "shpine": "shpinë", "zemer": "zemër", "mushkeri": "mushkëri",
    "syte": "sytë", "uje": "ujë", "fryme": "frymë", "femija": "fëmija",
    "femije": "fëmijë", "nena": "nëna", "per": "për", "qe": "që", "shume": "shumë",
    "thike": "thikë", "plage": "plagë", "semure": "sëmurë", "semundje": "sëmundje",
    "temperature": "temperaturë", "ndihme": "ndihmë", "menjehere": "menjëherë",
    "veshtire": "vështirë", "gjarperi": "gjarpëri", "perdor": "përdor",
    "jam vetem": "jam krejt vetëm", "kane": "kanë", "nje": "një", "hunde": "hundë", "vjellje": "vjellje", "gelltiti": "gëlltiti", "gelltitur": "gëlltitur",
}


def normalize_sq(text):
    import re
    t = text
    for a, b in SQ_IDIOMS:
        if engine == "opus":                     # the English hints are for NLLB (OPUS
            b = "fshikëz" if b.startswith("blister") else b.split(" (")[0]   # garbles them, see _SQ_TERMS)
        # an entry with a character class ("r[ëe]n[ëe]") is a pattern; every
        # other entry is literal text (escaping the pattern ones meant they
        # could never match)
        pat = a if "[" in a else re.escape(a)
        t = re.sub(pat, b, t, flags=re.IGNORECASE)
    for a, b in SQ_WORDS.items():
        t = re.sub(r"\b%s\b" % a, b, t, flags=re.IGNORECASE)
    return t


# Albanian words the English must keep, and the word to add when it did not: the
# first aid rules, the search and the model all work from the English.
_SQ_TERMS = [(re.compile(a, re.IGNORECASE), re.compile(b, re.IGNORECASE), c) for a, b, c in [
    (r"\brriq", r"\btick", "tick"), (r"\bshushunj", r"leech", "leech"), (r"\bhal[ëe] peshku", r"bone", "fish bone"),
    (r"\bgjemb peshku", r"spine|thorn", "fish thorn"), (r"\bhap[ea] gjumi", r"pill", "sleeping pills"),
    (r"\bbateri ore", r"battery", "button battery"), (r"\biriq", r"urchin|hedgehog", "sea urchin"),
    (r"\bkandil\w* i? ?detit", r"jellyfish", "jellyfish"), (r"\bgjilp[ëe]r", r"needle", "needle"),
    (r"\bflluck|\bfllusk|\bfshik[ëe]z", r"blister|bubble", "blister"), (r"\bgjarp[ëe]r", r"snake", "snake"),
    (r"\bakrep", r"scorpion", "scorpion"), (r"\bgjak", r"blood|bleed", "bleeding"), (r"\bhelm(?:in|i|uar)?\b", r"poison|venom", "poison"),
    (r"\bdetergjent", r"detergent|soap", "detergent"), (r"\bk[ëe]rpudh", r"mushroom", "mushrooms"), (r"\btemperatur", r"temperature|fever", "fever"),
    (r"pa ndjenja|pa vet[ëe]dije|humb\w* ndjenj|ra t[ëe] fik[ëe]t", r"unconscious|conscious|passed out|faint", "unconscious"),
    (r"\bjam (?:krejt )?vet[ëe]m\b", r"\balone\b|on my own|by myself", "alone"), (r"merren mend", r"dizz|faint", "dizzy"),
    (r"\bgjum[iëe]", r"sleep|nap|pill", "sleep"), (r"\buj[ëei]\w* (?:me gaz|(?:i|të) gazuar)", r"sparkling|carbonated|fizzy", "sparkling water"),
    (r"\btension\w* (?:i|të|e) (?:lart|gjak)", r"pressure|tension", "blood pressure"), (r"\bkoll[ëae]", r"cough", "cough"),
    (r"\btigan", r"\bpan\b|skillet|frying", "frying pan"), (r"\bbyrek", r"\bpie\b|byrek|burek", "byrek, a savoury pie"),
    (r"goj\w* (?:t[ëe] |e )?shtremb", r"crooked|twisted|droop|bent", "crooked mouth"), (r"\bshtatz[ëe]n", r"pregnan", "pregnant"),
    (r"\bdjeg(?:ie|ur)|\bdogj", r"burn|scald", "burn"), (r"valuar|valë\b", r"boil", "boiling"), (r"\bkyç?ci i k[ëe]mb", r"ankle", "ankle"),
]]
_SQ_ASK = re.compile(r"^(?:a|si|[çc]far[ëe]|cil\w+|ku|kur|pse|sa|kush|[çc]'?)\s|\b[çc]far[ëe] (?:t[ëe] b[ëe]j\w*|duhet)|\ba (?:duhet|mund|ta|t[ëe]|ti|t'i|[ëe]sht[ëe]|ka|b[ëe]n|b[ëe]j)\b", re.IGNORECASE)


def _as_written(sent):
    """A sentence typed in a hurry as it would be written (OPUS knows little else)."""
    sent = sent.strip()
    if sent and sent[-1] not in ".!?:;,…":
        sent += "?" if _SQ_ASK.search(sent) else "."
    return sent[:1].upper() + sent[1:]


def _keep_terms(sq, en):
    for a, b, word in _SQ_TERMS:
        if a.search(sq) and not b.search(en):
            m = re.match(r"^(.*?)(\s*[.!?:;,]*)$", en, re.DOTALL)
            en = "%s (%s)%s" % (m.group(1), word, m.group(2))
    return en


def sq_to_en(text):
    """A message into English, sentence by sentence (see _pieces)."""
    lines = normalize_sq(text).split("\n")
    raw_lines = text.split("\n")
    owner, pieces = [], []
    for i, line in enumerate(lines):
        mark, sents = _sentences(line)
        lines[i] = mark if sents else line
        owner += [i] * len(sents)
        pieces += sents
    if not pieces:
        return text
    if engine == "opus":
        pieces = [_as_written(p) for p in pieces]
    for i, t in zip(owner, _translate(pieces, SQ, EN)):
        lines[i] += (" " if lines[i] and not lines[i].endswith(" ") else "") + t
    return "\n".join(_keep_terms(a, b) for a, b in zip(raw_lines, lines)).strip()


# NLLB lacks the Albanian medical register: curated post-MT corrections,
# built from an audited phrase battery (2026-08-29). Evidence-based only.
SQ_FIXES = [
    (r"ngjitu\w* p[ëe]rpara", "përkuluni përpara"),
    (r"ngjit\w* kok[ëe]n (mbrapa|prapa)", "anoni kokën prapa"),
    (r"frym[ëe]zo(jeni|ni|je)", "merrni frymë"),
    (r"frym[ëe]zon\b", "merr frymë"),
    (r"frym[ëe]zo\w*", "merrni frymë"),
    (r"hidhni (ndonj[ëe] |çdo )?gjak\w*", "pështyjeni gjakun"),
    (r"(t[ëe] )?flis\w* gjak\w*", "pështyni gjakun"),
    (r"shp[ëe]rth\w+ (çdo|ndonj[ëe]) gjak\w*( q[ëe] d\w+)?", "pështyjeni çdo gjak që del"),
    (r"\bqyshje\b", "vjellje"),
    (r"uj[ëe] t[ëe] ftoht[ëe] \(jo t[ëe] ftoht[ëe]\)", "ujë të vakët (jo të akullt)"),
    (r"sponjo(ni|jeni)", "fshijeni me leckë të njomë"),
    (r"mjaftoni dor[ëe]n", "zhysni dorën"),
    (r"t[ëe] tokik", "lokal"),
    (r"ngjyra m[ëe] e madhe", "skuqje më e madhe"),
    (r"shkarko\w*", "largoni"),
    (r"\bsyja\b", "syri"),
    (r"\bnga sy\b", "nga syri"),
    (r"mb[ëe]shtjellni syrin me uj[ëe]", "shpëlajeni syrin me ujë"),
    (r"mjesh t[ëe] hyj[ëe] uji", "mos lejoni të hyjë uji"),
    (r"zhurmo\w* p[ëe]rmes goj[ëe]s", "merrni frymë me gojë"),
    (r"respiro\w* p[ëe]rmes goj[ëe]s", "merrni frymë me gojë"),
    (r"dressing(it|ut)\b", "fashës"),
    (r"dressing\w*", "fashë"),
    (r"gjaku\s+(i\s+)?mbyt\w*\s+(p[ëe]rmes|n[ëe]p[ëe]r|nga)", "gjaku depërton nëpër"),
    (r"mashtroj[ëe]?\b", "përtypë"),
    (r"mashtroni\b", "përtypni"),
    (r"mashtron\b", "përtyp"),
    (r"shp[ëe]rth\w+ (k[ëe]mb[ëe]n|krahun|dor[ëe]n)", r"lidheni me shinë \1"),
    (r"pozit[ëe]n e rim[ëe]k[ëe]mbjes", "pozicionin e shpëtimit"),
    (r"pozicionin e rim[ëe]k[ëe]mbjes", "pozicionin e shpëtimit"),
    (r"hidhni gjak\b", "pështyjeni gjakun"),
    (r"mb[ëe]shtjellni zjarrin", "mbulojeni djegien"),
    (r"push\w* pjes[ëe]n e but[ëe]", "shtrëngoni pjesën e butë"),
    (r"push pjes[ëe]n", "shtrëngoni pjesën"),
    (r"pusho\w* p[ëe]rmes goj[ëe]s", "merrni frymë me gojë"),
    (r"hapni frym[ëe]", "merrni frymë"),
    (r"thithni çdo gjak", "pështyjeni çdo gjak"),
    (r"u ul dhe u shtr[ëe]ngua p[ëe]rpara", "uluni dhe përkuluni përpara"),
    (r"\bdjegi\b", "djegien"),
    (r"\s*bullshit\s*", " "),
    (r"t[ëe] hos[ëe]", "të kollitet"),
    (r"lugina e majt[ëe]", "ija e majtë"),
    (r"lugin[ëe]s s[ëe] djatht[ëe]", "ijës së djathtë"),
    (r"pundim i kthimit", "dhimbje kur hiqet dora"),
    (r"me nj[ëe] veshje t[ëe] past[ëe]r", "me një fashë të pastër"),
    (r"me nj[ëe] l[ëe]kur[ëe] t[ëe] past[ëe]r", "me një fashë të pastër"),
    (r"shp[ëe]rth\w+ ngadal[ëe]", "derdhni ngadalë"),
    (r"shp[ëe]rth\w+ .{0,12}(uj[ëe]|filxhan)", "derdhni ngadalë ujë"),
    (r"t[ëe] vrullur", "marramendje"),
    (r"\bpomp\b", "pomadë"),
    (r"ngjyra e rritur", "skuqje e shtuar"),
    # 2026-08-31 long-eval audit additions:
    (r"[çc]akull[ëe]?n?\w*", "nofullën"),
    (r"ngjit\w* kok[ëe]n (e tij |e saj )?larg", "anojani kokën pas"),
    (r"shtr[ëe]ngo\w* kok[ëe]n (e tij |e saj )?larg", "anojani kokën pas"),
    (r"Shkencat po p[ëe]rkeq[ëe]sohen", "Shenjat e përkeqësimit"),
    (r"\bShpirtimi\b", "Frymëmarrja"),
    (r"Pjella e f[ëe]mij[ëe]s", "Lëkura e fëmijës"),
    (r"\brabin[ëe]\b", "tërbim"),
    (r"\brabin[ëe]n\b", "tërbimin"),
    (r"MJ[ËE]M[ËE]N syt[ëe]", "MOS i fërkoni sytë"),
    (r"\bMJ[ËE]M?[ËE]?N[ËE]?\b", "MOS"),
    (r"duart e gota", "duart e palara"),
    (r"shkopin e dor[ëe]s", "fundin e shuplakës"),
    (r"madh[ëe]sin[ëe] e nx[ëe]n[ëe]sve( tuaj)?", "madhësinë e bebëzave"),
    (r"\bnx[ëe]n[ëe]sve tuaj\b", "bebëzave tuaja"),
    (r"ngjitni brakun", "ngrijani mjekrën"),
    (r"R[ËE]SHIM:", "KUJDES:"),
    (r"\bqajit\b", "të qarit"),
    (r"(\bJE\b[ ,]*){4,}", " "),
    (r"[Tt]hithni uj[ëe] t[ëe] [çc]muar", "Derdhni ujë të freskët"),
    (r"uj[ëe] t[ëe] [çc]muar", "ujë të freskët"),
    (r"vaj antibiotik", "pomadë antibiotike"),
    (r"xhel[ëe] e naft[ëe]s", "vazelinë"),
    (r"pla[çc]k[ëe] gaze", "garza"),
    # round 7: prompt-template echoes + fresh MT garbles
    (r"Filloni me veprimin m[ëe] (t[ëe] )?urgjent[:.]?\s*", ""),
    (r"Pastaj jepni hapa t[ëe] num[ëe]ruar n[ëe] rendin q[ëe] duhet t[ëe] kryhen[:.]?\s*", ""),
    (r"ngush[ëe]llim i r[ëe]nd[ëe] i barkut", "ngurtësim i barkut"),
    (r"gjak t[ëe] pjekur", "vjellje me gjak"),
    (r"\bFev[ëe]ria\b", "Ethe"),
    (r"Motimi i ushqimit", "Refuzimi i ushqimit"),
    (r"\bQytni\b", "Pritni"),
    (r"mbi gjunj[ëe] (e|t[ëe]) majt[ëe]", "mbi ijën e majtë"),
    (r"mbi gjunj[ëe] (e|t[ëe]) djatht[ëe]", "mbi ijën e djathtë"),
    (r"pajisje t[ëe] prodhuar p[ëe]r t[ëe] hequr l[ëe]kur[ëe]n", "vegël për heqjen e rriqrës"),
    (r"kap(ur|ni)? l[ëe]kur[ëe]n sa m[ëe] afr[ëe] l[ëe]kur[ëe]s", "kapni rriqrën sa më afër lëkurës"),
    (r"\bpiker[ëe]\b", "pincetë"),
    (r"l[ëe]kur[ëe] t[ëe] sh[ëe]mtuar", "leukoplast i butë (moleskin)"),
    (r"\bkaset[ëe]\b", "leukoplast"),
    (r"helmin e bi[çc]iklet[ëe]s", "kaskën e biçikletës"),
    (r"[Tt]hithni uj[ëe]", "Derdhni ujë"),
    (r"uj\w* (t[ëe]|e) [çc]muar", "ujë të freskët"),
    (r"pikat e stomakut", "ulçerat e stomakut"),
    # strip classification-label echoes that survive into the Albanian text
    (r"(?m)^\s*(E )?P[ËE]RGJITHSHME\s*:\s*", ""),
    (r"(?m)^\s*(URGJENC[ËE]|EMERGJENC[ËE]|GENERAL|EMERGENCY)\s*:\s*", ""),
    (r"(?m)^\s*Kjo [ëe]sht[ëe] nj[ëe] (pyetje|situat[ëe]) (e p[ëe]rgjithshme|urgjente)[.:]?\s*", ""),
    (r"F[ëe]mija [ëe]sht[ëe] ve[çc]an[ëe]risht i pasur me hekur", "Mëlçia është veçanërisht e pasur me hekur"),
    (r"[Uu]ji i xhuxhur", "Uji i gazuar"),
    (r"[Pp]esh\w*(?=\s+dh[ëe]mb)", "lani"),
    (r"l[ëe]ngje, shuma", "lëngje, supa"),
    (r"\bfjetra e djalit\b", "ethja e djalit"),
    (r"\bShp[ëe]tohu n[ëe] nj[ëe] vend", "Shko në një vend"),
    (r"t[ëe] magjepsur( dhe t[ëe] v[ëe]shtira)?", "me marramendje"),
    (r"madh[ëe]si\w* (e|s[ëe]) nx[ëe]n[ëe]sve", "madhësinë e bebëzave"),
    (r"(e )?vajit t[ëe] vajit( t[ëe] vajit)*", "vazelinë"),
    (r"institucion\w* t[ëe] lindjes", "spital"),
    (r"\bvjeksim\b", "të vjella"),
    (r"\bvremje\b", "vjellje"),
    (r"je mj[ëe]m[ëe]n", "mbajeni të palëvizur"),
    (r"MJ[ËE]N.?I jepni", "MOS i jepni"),
    (r"\bmjesh\b", "mos"),
    (r"xhelis[ëe] s[ëe] naft[ëe]s", "vazelinë"),
]

# SQ_FIXES are corrections of NLLB's own mistakes; on OPUS text some would do
# harm ("cakull" is gravel, "shkarko" is download). OPUS has its own.
SQ_FIXES_OPUS = [
    (r"\b[çc]icken\w*", "pulë"), (r"\bsrimp\w*", "karkaleca"), (r"\bs?pampkin\w*|\bspampkin\w*", "kungulli"), (r"\bpipea\w*", "bizele"),
    (r"\bpoulteri\w*", "shpendë"), (r"\bspinach\b", "spinaq"), (r"\bkale\b", "lakër jeshile"), (r"\blente\b", "thjerrëza"),
    (r"\bspi(?:li)?nt\b", "shinë"),
    (r"pozicion(in|i) (e|i) rim[ëe]k[ëe]mbjes", r"pozicion\1 \2 shpëtimit"),
    (r"\bngjeshj(e|en|et|es) (t[ëe]|e) (kraharorit|gjoksit)", r"shtypj\1 \2 gjoksit"),
    (r"\bngjeshje\b(?= gjoksi)", "shtypje"),
]


def _polish_sq(text):
    for pat, rep in (SQ_FIXES_OPUS if engine == "opus" else SQ_FIXES):
        text = re.sub(pat, rep, text, flags=re.IGNORECASE)
    lines = []
    for ln in text.split("\n"):
        m = re.match(r"^(\s*(?:\d+\.\s*)?)(\w)(.*)$", ln, re.UNICODE)
        lines.append(m.group(1) + m.group(2).upper() + m.group(3) if m else ln)
    return "\n".join(lines)


def en_to_sq(text):
    """Line by line, to keep the numbered steps, and sentence by sentence (see
    _pieces). The step number is kept aside: the model sometimes dropped it."""
    lines = text.split("\n")
    idx = [i for i, ln in enumerate(lines) if ln.strip()]
    if not idx:
        return text
    tok, _ = _get()
    marks = {i: _sentences(lines[i])[0] for i in idx}
    owner, pieces = [], []                       # each piece remembers its line
    for i in idx:
        for p in _pieces(lines[i], tok):
            owner.append(i)
            pieces.append(p)
    prepared = [_prep_en(p) for p in pieces]
    translated = _translate(prepared, EN, SQ)
    for i, (en, t) in enumerate(zip(prepared, translated)):
        if _unsafe(en, t):                       # rare: one more try, then the English
            for alt in _retry(en)[:2]:           # itself, which at least is not wrong
                t = _translate(alt, EN, SQ)
                if not _unsafe(en, t):
                    break
            else:
                t = pieces[i]
        translated[i] = t if t == pieces[i] else _guard(pieces[i], t)
    joined = {}
    for i, t in zip(owner, translated):
        joined[i] = (joined[i] + " " + t) if i in joined else t
    for i, t in joined.items():
        lines[i] = marks[i] + t
    return _polish_sq("\n".join(lines))


if __name__ == "__main__":
    import time
    t0 = time.time(); _get()
    print("load: %.1fs" % (time.time() - t0))
    for q in ["gjarpri me kafshoi ne kembe cfare te bej",
              "femija u dogj me uje te valuar cfare te bej",
              "shoku im eshte pa ndjenja a duhet ti jap uje"]:
        t0 = time.time()
        print("SQ :", q)
        print("EN :", sq_to_en(q), "(%.1fs, det=%s)" % (time.time() - t0, langdetect.detect(q)))
        print()
    sample = ("Do not give him anything to eat or drink.\n"
              "1. Lay him on his side with his head tilted back.\n"
              "2. Check that he is breathing normally.\n"
              "3. Seek medical help immediately.")
    t0 = time.time()
    print("EN answer -> SQ:")
    print(en_to_sq(sample))
    print("(%.1fs)" % (time.time() - t0))
