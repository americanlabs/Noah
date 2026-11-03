"""Exact arithmetic and unit conversion, done by code (2026-11-30).

A small language model gets sums wrong. This answers the plain ones itself and
gives the model the exact result for the ones written as a story:

    answer(text)        "what is 18% of 250?" -> "18% of 250 = 45", or None.
                        None unless every word is understood, so anything that
                        is more than a sum goes to the model as before.
    evaluate(expr)      the exact value of "12*(3+4)", as a Fraction
    looks_numeric(text) whether a question is worth asking the model to write
                        as one expression (assistant.py does that)

Nothing is executed: the expression goes through the parser below, with limits
on its length, its depth and the size of its numbers.
"""
import math
import re
from fractions import Fraction

MAX_LEN = 200            # characters of an expression
MAX_DEPTH = 30           # nested brackets
MAX_POWER = 512          # the exponent
MAX_DIGITS = 120         # digits in a result


class CalcError(ValueError):
    """Not a sum this can work out (or too large)."""


# ---- the parser ----------------------------------------------------------------
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?|\.\d+)|(sqrt)|(\*\*|[-+*/^()%]))")


def _tokens(expr):
    if len(expr) > MAX_LEN:
        raise CalcError("too long")
    out, i = [], 0
    expr = expr.strip()
    while i < len(expr):
        m = _TOKEN.match(expr, i)
        if not m or m.end() == i:
            raise CalcError("unexpected %r" % expr[i:i + 10])
        out.append(("num", Fraction(m.group(1))) if m.group(1) else ("fn", "sqrt") if m.group(2)
                   else ("op", "^" if m.group(3) == "**" else m.group(3)))
        i = m.end()
    return out


def _check(v):
    if isinstance(v, Fraction) and (len(str(abs(v.numerator))) > MAX_DIGITS or
                                    len(str(v.denominator)) > MAX_DIGITS):
        raise CalcError("too large")
    return v


def _power(a, b):
    if b.denominator == 1:
        n = b.numerator
        if abs(n) > MAX_POWER or (a == 0 and n < 0):
            raise CalcError("power")
        size = max(len(str(abs(a.numerator))), len(str(a.denominator)))
        if size * abs(n) > 4 * MAX_DIGITS:
            raise CalcError("too large")
        return _check(a ** n)
    if b == Fraction(1, 2):
        return _sqrt(a)
    raise CalcError("power")


def _sqrt(a):
    if a < 0:
        raise CalcError("root of a negative number")
    n, d = math.isqrt(a.numerator), math.isqrt(a.denominator)
    if n * n == a.numerator and d * d == a.denominator:
        return Fraction(n, d)
    scale = 10 ** 15                              # not a whole root: 15 decimals
    return Fraction(math.isqrt(a.numerator * a.denominator * scale * scale), a.denominator * scale)


class _Parser:
    def __init__(self, toks):
        self.t, self.i, self.depth = toks, 0, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expr(self):
        v = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            w = self.term()
            v = _check(v + w if op == "+" else v - w)
        return v

    def term(self):
        v = self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            w = self.unary()
            if op == "/" and w == 0:
                raise CalcError("division by zero")
            v = _check(v * w if op == "*" else v / w)
        return v

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return -self.guard(self.unary)
        if self.peek() == ("op", "+"):
            self.take()
            return self.guard(self.unary)
        return self.pow()

    def pow(self):
        v = self.atom()
        while self.peek() == ("op", "%"):
            self.take()
            v = v / 100
        if self.peek() == ("op", "^"):
            self.take()
            return _power(v, self.guard(self.unary))
        return v

    def guard(self, fn):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise CalcError("too deep")
        try:
            return fn()
        finally:
            self.depth -= 1

    def atom(self):
        kind, val = self.take()
        if kind == "num":
            return val
        if kind == "fn":
            if self.peek() != ("op", "("):
                return _sqrt(self.guard(self.atom))
            return _sqrt(self.guard(self.atom))
        if (kind, val) == ("op", "("):
            v = self.guard(self.expr)
            if self.take() != ("op", ")"):
                raise CalcError("bracket")
            return v
        raise CalcError("expected a number")


def evaluate(expr):
    """The exact value of an arithmetic expression, or CalcError."""
    toks = _tokens(expr.replace("×", "*").replace("·", "*").replace("÷", "/").replace("−", "-"))
    if not toks:
        raise CalcError("empty")
    p = _Parser(toks)
    v = p.expr()
    if p.i != len(toks):
        raise CalcError("left over")
    return v


def show(v, places=6):
    """A value as people write it: 1,250 or 0.333333 (rounded, with ≈ added
    by the caller when exact() says it was)."""
    if v.denominator == 1:
        return format(v.numerator, ",")
    scale = 10 ** places
    n = abs(v.numerator) * scale * 2 + v.denominator
    r = n // (2 * v.denominator)
    whole, frac = divmod(r, scale)
    text = format(whole, ",")
    if frac:
        text += "." + str(frac).zfill(places).rstrip("0")
    elif whole == 0:                              # smaller than the last place shown
        text = "%.3g" % float(abs(v))
    return ("-" if v < 0 else "") + text


def exact(v, places=6):
    return (v * 10 ** places).denominator == 1


def _result(left, v):
    return "%s %s %s" % (left, "=" if exact(v) else "≈", show(v))


# ---- units ------------------------------------------------------------------------
F = Fraction
_UNITS = {
    "length": {"mm": F(1, 1000), "cm": F(1, 100), "m": F(1), "km": F(1000), "in": F(254, 10000),
               "ft": F(3048, 10000), "yd": F(9144, 10000), "mi": F(1609344, 1000), "nmi": F(1852)},
    "mass": {"mg": F(1, 1000000), "g": F(1, 1000), "kg": F(1), "t": F(1000), "oz": F(28349523125, 10 ** 12),
             "lb": F(45359237, 10 ** 8)},
    "volume": {"ml": F(1, 1000), "cl": F(1, 100), "dl": F(1, 10), "l": F(1), "gal": F(3785411784, 10 ** 9),
               "pt": F(473176473, 10 ** 9)},
    "time": {"s": F(1), "min": F(60), "h": F(3600), "day": F(86400), "week": F(604800)},
    "speed": {"km/h": F(1000, 3600), "m/s": F(1), "mph": F(1609344, 3600000), "kn": F(1852, 3600)},
    "area": {"m²": F(1), "km²": F(10 ** 6), "ha": F(10 ** 4), "acre": F(40468564224, 10 ** 7), "ft²": F(9290304, 10 ** 8)},
    "data": {"KB": F(10 ** 3), "MB": F(10 ** 6), "GB": F(10 ** 9), "TB": F(10 ** 12)},
}
_NAMES = {}
for _u, _n in {
    "mm": "mm millimeter millimeters millimetre millimetres milimetër milimetra", "cm": "cm centimeter centimeters centimetre centimetres centimetër centimetra",
    "m": "m meter meters metre metres metër metra", "km": "km kilometer kilometers kilometre kilometres kilometër kilometra",
    "in": "in inch inches inç", "ft": "ft foot feet", "yd": "yd yard yards", "mi": "mi mile miles milje",
    "nmi": "nmi", "mg": "mg milligram milligrams miligram miligramë", "g": "g gram grams gramë", "kg": "kg kilo kilos kilogram kilograms kilogramë",
    "t": "tonne tonnes", "oz": "oz ounce ounces", "lb": "lb lbs pound pounds", "ml": "ml milliliter milliliters millilitre millilitres mililitër mililitra",
    "cl": "cl", "dl": "dl", "l": "l liter liters litre litres litër litra", "gal": "gal gallon gallons", "pt": "pint pints",
    "s": "s sec secs second seconds sekondë sekonda", "min": "min mins minute minutes minutë minuta", "h": "h hr hrs hour hours orë",
    "day": "day days ditë", "week": "week weeks javë", "km/h": "km/h kmh kph", "m/s": "m/s", "mph": "mph", "kn": "knot knots",
    "ha": "hectare hectares hektar hektarë", "acre": "acre acres", "KB": "kb", "MB": "mb", "GB": "gb", "TB": "tb",
}.items():
    for _w in _n.split():
        _NAMES[_w] = _u
_TEMP = {"c": "C", "°c": "C", "celsius": "C", "centigrade": "C", "f": "F", "°f": "F", "fahrenheit": "F",
         "k": "K", "kelvin": "K"}
_UNIT_WORD = r"[°a-zA-Zë/ç²]+"
_NUM = r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+"


def _number(text):
    t = text.replace(" ", "")
    if "," in t:
        if not re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", t):
            raise CalcError("comma")             # "2,5" may mean 2.5 or 25: the model asks
        t = t.replace(",", "")
    return Fraction(t)


def _convert(v, a, b):
    ta, tb = _TEMP.get(a.lower()), _TEMP.get(b.lower())
    if ta and tb:
        c = v if ta == "C" else (v - 32) * F(5, 9) if ta == "F" else v - F(27315, 100)
        if c < F(-27315, 100):
            raise CalcError("below absolute zero")
        r = c if tb == "C" else c * F(9, 5) + 32 if tb == "F" else c + F(27315, 100)
        unit = {"C": "°C", "F": "°F", "K": "K"}
        return _result("%s %s" % (show(v), unit[ta]), r) + " " + unit[tb]
    ua, ub = _NAMES.get(a.lower()), _NAMES.get(b.lower())
    for table in _UNITS.values():
        if ua in table and ub in table:
            if v < 0:
                raise CalcError("negative")
            a, b = (w.lower() if len(w) > 3 else u for w, u in ((a, ua), (b, ub)))   # as asked
            return _result("%s %s" % (show(v), a), v * table[ua] / table[ub]) + " " + b
    raise CalcError("units")


_LEAD = re.compile(r"^(?:(?:hey |hi |ok |please |noah[, ]+)*)(?:can you |could you )?(?:please )?"
                   r"(?:what(?:'s| is| are|s)|how much (?:is|are)|calculate|compute|work out|solve|evaluate|"
                   r"tell me|sa (?:bën|bëjnë|bejne|ben|është|eshte)|llogarit|njehso)\s+", re.IGNORECASE)
_WORDS = [  # spoken operators, English and Albanian, longest first
    (r"\bthe square root of\b|\bsquare root of\b|\brrënja katrore e\b|\brrenja katrore e\b", " sqrt "),
    (r"\bdivided by\b|\bpjesëtuar (?:me|për)\b|\bpjesetuar (?:me|per)\b", "/"),
    (r"\bmultiplied by\b|\btimes\b|\bshumëzuar me\b|\bshumezuar me\b|\bherë\b|\bhere\b", "*"),
    (r"\bto the power of\b|\bnë fuqi(?:në)?\b", "^"),
    (r"\bsquared\b|\bnë katror\b", "^2"), (r"\bcubed\b|\bnë kub\b", "^3"),
    (r"\bplus\b", "+"), (r"\bminus\b", "-"),
]
_PCT = re.compile(r"^(%s)\s*(?:%%|percent|per cent|përqind|perqind|për qind|per qind)\s*(?:of|e|i|nga|të|te)\s+(%s)$" % (_NUM, _NUM), re.IGNORECASE)
_CONV = [re.compile(r"^(?:convert\s+|kthe\s+)?(%s)\s*(%s)\s+(?:to|in|into|as|në|ne)\s+(%s)$" % (_NUM, _UNIT_WORD, _UNIT_WORD), re.IGNORECASE),
         re.compile(r"^how (?:many|much)\s+(?P<b>%s)\s+(?:is|are|in|are in|is in|are there in)\s+(?P<v>%s)\s*(?P<a>%s)$" % (_UNIT_WORD, _NUM, _UNIT_WORD), re.IGNORECASE),
         re.compile(r"^sa\s+(?P<b>%s)\s+(?:janë|jane|është|eshte|ka në|kanë)\s+(?P<v>%s)\s*(?P<a>%s)$" % (_UNIT_WORD, _NUM, _UNIT_WORD), re.IGNORECASE)]


def answer(text):
    """The answer to a plain sum or unit conversion, or None."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t or len(t) > MAX_LEN or not re.search(r"\d", t):
        return None
    t = re.sub(r"\s*[?!=.]+\s*$", "", t)
    try:
        for n, pat in enumerate(_CONV):
            for cand in (t, _LEAD.sub("", t)):
                m = pat.match(cand)
                if m:
                    v, a, b = (m.group(1), m.group(2), m.group(3)) if n == 0 else (m.group("v"), m.group("a"), m.group("b"))
                    return _convert(_number(v), a, b)
        t = _LEAD.sub("", t)
        m = _PCT.match(t)
        if m:
            p, v = _number(m.group(1)), _number(m.group(2))
            return _result("%s%% of %s" % (show(p), show(v)), p * v / 100)
        e = t.lower()
        for pat, op in _WORDS:
            e = re.sub(pat, op, e)
        e = re.sub(r"(?<=\d)\s*x\s*(?=[\d(.-])", "*", e)
        e = re.sub(r"\d[\d,]*,\d[\d,]*(?:\.\d+)?", lambda k: str(_plain(k.group(0))), e)
        if "%" in e:                             # "7 % 3", "200 + 10%": more than one meaning
            return None
        if not re.search(r"\d\s*[-+*/^×÷·−%]|sqrt", e) or re.fullmatch(r"\s*-?[\d.]+\s*%?\s*", e):
            return None
        if re.fullmatch(r"\s*\d{1,4}\s*[-/]\s*\d{1,2}(?:\s*[-/]\s*\d{1,4})?\s*", e) and not _asked(text):
            return None                          # "24/7", "12-11-2026": not sums
        v = evaluate(e)
    except (CalcError, ValueError, ZeroDivisionError, OverflowError, RecursionError):
        return None
    return _result(_pretty(e), v)


def _plain(num):
    v = _number(num)
    return num.replace(",", "") if v is not None else num


def _asked(text):
    return bool(_LEAD.match(text.strip())) or "=" in text


def _pretty(e):
    s = re.sub(r"\s+", "", e).replace("**", "^").replace("*", " × ").replace("/", " ÷ ")
    s = re.sub(r"(?<=[\d)%])([-+])", r" \1 ", s)
    s = s.replace("sqrt", "√").replace("×", "×").replace("·", "×")
    return re.sub(r"\d{4,}(?:\.\d+)?", lambda m: show(Fraction(m.group(0))), s) if "." not in s else s


_STORY = re.compile(r"\b(how (?:many|much|far|long|old|fast)|total|altogether|in all|left|remain\w*|each|per|average|"
                    r"cost\w*|price|change|share|split|percent|discount|half|double|twice|triple|sum|difference|product|"
                    r"more than|less than|fewer)\b", re.IGNORECASE)
_NUMBER_WORD = re.compile(r"\d|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|"
                          r"forty|fifty|sixty|hundred|thousand|dozen|half|double|twice|triple)\b", re.IGNORECASE)


_WORD_VALUES = dict(zip("two three four five six seven eight nine ten eleven twelve".split(), range(2, 13)))
_WORD_VALUES.update(fifteen=15, twenty=20, thirty=30, forty=40, fifty=50, sixty=60, hundred=100,
                    thousand=1000, dozen=12, half=2, double=2, twice=2, triple=3)
_CONSTANTS = {F(n) for n in (1, 2, 7, 10, 12, 24, 52, 60, 100, 365, 1000, 3600)} | {F(1, 2), F(1, 100)}


def drawn_from(expr, text):
    """Whether an expression uses the question's own numbers (at least two of
    them) and otherwise only common constants: a model that brings other
    numbers is answering from memory, not working something out."""
    own = set()
    for n in re.findall(r"\d[\d,]*(?:\.\d+)?|\.\d+", text or ""):
        try:
            own.add(_number(n.rstrip(",")))
        except (CalcError, ValueError):
            own.update(F(x) for x in re.findall(r"\d+", n))
    own |= {F(v) for w, v in _WORD_VALUES.items() if re.search(r"\b%s\b" % w, text or "", re.IGNORECASE)}
    halves = {a + F(1, 2) for a in own} if re.search(r"\bhalf\b", text or "", re.IGNORECASE) else set()
    try:
        used = [v for k, v in _tokens(expr) if k == "num"]
    except CalcError:
        return False
    allowed = own | halves | {v / 100 for v in own} | {1 - v / 100 for v in own} | {1 + v / 100 for v in own}
    return all(v in allowed or v in _CONSTANTS for v in used) and sum(v in allowed for v in used) >= 2


def looks_numeric(text):
    """A question told as a story with at least two numbers, asking for one."""
    t = text or ""
    return bool("?" in t and len(t) <= 600 and len(_NUMBER_WORD.findall(re.sub(r"\d[\d,.]*", "1", t))) >= 2 and
                _STORY.search(t))
