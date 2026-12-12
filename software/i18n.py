"""The words on Noah's screens, in the language chosen in Settings (2026-12-05).

Every text the interface shows is in locales/<code>.json, one file per
language, read when Noah starts:

    "@name"   the language's own name, as the Settings list shows it
    "@pair"   only in a file that shows two languages side by side
              (both.json): the two. A key that file does not have is the
              two texts joined by " · "; a key it has is written for the
              narrow places where the joined texts would not fit.
    "key": "text"                           {name} is filled in when drawn
    "key": {"one": "...", "other": "..."}   chosen by the number {n}

Each language falls back to English key by key, so a new file can start
with a few texts and every screen still works. Adding a language is adding a
file; the code does not change, and Settings lists it by itself.

This is only the interface. The answers are in the language of the question
(assistant.py, translator.py) whatever the screens show, and saved
conversations, documents and model names are shown as they are.

    t(key, **values)   the text in the interface language, now
    Msg(key, ...)      a text to draw later, in the language of that moment
    each(key, ...)     the texts of the languages on the screen, one each
    codes(), name(code), follow(fn), use(code), speaking(code)
"""
import contextlib
import json
import os
import string

FOLDER = os.environ.get("NOAH_LOCALES") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
BASE = "en"                          # has every key; what a missing text falls back to
DEFAULT = BASE                       # the language until one is chosen (load() sets it)
SEP = " · "
_cat: dict = {}                      # code -> {key: text, "@name": ...}
_order: list = []
_told: set = set()                   # (code, key) already reported missing
_source = [lambda: DEFAULT]


def _clean(data):
    """Only what can be drawn: text, or the forms of a counted text."""
    out = {}
    for k, v in data.items():
        if isinstance(v, str) or (k == "@pair" and isinstance(v, list) and all(isinstance(x, str) for x in v)):
            out[k] = v
        elif isinstance(v, dict) and v and all(isinstance(x, str) for x in v.values()):
            out[k] = dict(v)
    return out


def load(folder=None):
    """Read every language file. A damaged one is left out (and said once in
    the log); the screens then use English, never a crash."""
    global DEFAULT
    folder = folder or FOLDER
    _cat.clear()
    _told.clear()
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError as e:
        print("[i18n] no language files: %s" % type(e).__name__, flush=True)
        names = []
    for n in names:
        try:
            with open(os.path.join(folder, n), encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as e:
            print("[i18n] %s left out: %s" % (n, type(e).__name__), flush=True)
            continue
        _cat[n[:-5]] = _clean(data)
    for code, data in list(_cat.items()):        # a pair needs both of its languages
        pair = data.get("@pair")
        if pair is not None and not (len(pair) == 2 and all(p in _cat and "@pair" not in _cat[p] for p in pair)):
            print("[i18n] %s left out: its pair is missing" % code, flush=True)
            del _cat[code]
    pairs = [c for c in sorted(_cat) if "@pair" in _cat[c]]
    lead = [p for c in pairs for p in _cat[c]["@pair"]]
    _order[:] = list(dict.fromkeys(pairs + lead + sorted(_cat)))
    DEFAULT = pairs[0] if pairs else (BASE if BASE in _cat else (_order[0] if _order else BASE))


def codes():
    """The languages, in the order Settings lists them."""
    return tuple(_order)


def name(code):
    return (_cat.get(code) or {}).get("@name") or code


def follow(fn):
    """Where the language comes from: fn() gives its code, asked at every
    text, so a change shows on the next screen drawn. (noah_ui: Settings.)"""
    _source[0] = fn


def use(code):
    follow(lambda: code)


@contextlib.contextmanager
def speaking(code):
    """In this language for a while, then as before (noah_splash.py draws its
    one screen so, without taking over where the language comes from)."""
    old = _source[0]
    use(code)
    try:
        yield
    finally:
        _source[0] = old


def current():
    try:
        code = _source[0]()
    except Exception:                            # a broken source: still words
        code = DEFAULT
    return code if code in _cat else DEFAULT


def has(key):
    return key in (_cat.get(BASE) or {})


def _form(entry, values):
    if isinstance(entry, dict):                  # counted: one, or other
        n = values.get("n")
        return entry.get("one" if n == 1 else "other") or entry.get("other") or next(iter(entry.values()))
    return entry


def _render(code, key, values, fallback=True):
    entry = (_cat.get(code) or {}).get(key)
    if entry is None:
        if not fallback:
            return None
        if code != BASE and (code, key) not in _told:
            _told.add((code, key))
            print("[i18n] %s has no text for %s, English used" % (code, key), flush=True)
        if code == BASE or (_cat.get(BASE) or {}).get(key) is None:
            return key                           # never a blank: the key says what is missing
        return _render(BASE, key, values)
    text = _form(entry, values)
    try:
        return text.format_map(values)
    except (KeyError, IndexError, ValueError, AttributeError):   # a broken {field} in a translation
        if code != BASE:
            if (code, key, "format") not in _told:
                _told.add((code, key, "format"))
                print("[i18n] %s text for %s does not fit its values, English used" % (code, key), flush=True)
            return _render(BASE, key, values)
        return text


def t(key, sep=SEP, first=False, **values):
    """The text for key in the interface language. Side by side: both
    languages joined by sep, unless the pair file words it itself; first =
    only the first language (keys like "Numri + ENTER" are not doubled)."""
    code = current()
    pair = (_cat.get(code) or {}).get("@pair")
    if not pair:
        return _render(code, key, values)
    if first:
        return _render(pair[0], key, values)
    own = _render(code, key, values, fallback=False)
    if own is not None:
        return own
    return sep.join(each(key, **values))


def each(key, **values):
    """One text per language on the screen (two side by side, the same one
    once): for the places that draw them on lines of their own."""
    code = current()
    pair = (_cat.get(code) or {}).get("@pair")
    if not pair:
        return [_render(code, key, values)]
    out: list = []
    for c in pair:
        text = _render(c, key, values)
        if text not in out:
            out.append(text)
    return out


class Msg:
    """A text that is kept (a status, a footer) and drawn later: it is put
    into words when drawn, so it is always in the language of that moment.
    Two are equal when their key and values are; error = drawn bold, with
    the warning sign."""
    __slots__ = ("key", "values", "error", "first")

    def __init__(self, key, error=False, first=False, **values):
        self.key, self.values, self.error, self.first = key, values, error, first

    def __str__(self):
        return t(self.key, first=self.first, **self.values)

    def __contains__(self, part):
        """part in msg: whether the text, as it reads now, has it."""
        return part in str(self)

    def _id(self):
        return (self.key, tuple(sorted(self.values.items())))

    def __eq__(self, other):
        if not isinstance(other, Msg):
            return NotImplemented
        return self._id() == other._id()

    def __hash__(self):
        return hash(self._id())

    def __repr__(self):
        return "Msg(%r%s)" % (self.key, "".join(", %s=%r" % kv for kv in sorted(self.values.items())))


def fields(text):
    """The {names} a text fills in (the tests check translations keep them)."""
    forms = text.values() if isinstance(text, dict) else [text]
    return {f for s in forms for _, f, _, _ in string.Formatter().parse(s) if f}


def keys(code=BASE):
    return [k for k in (_cat.get(code) or {}) if not k.startswith("@")]


def raw(code, key):
    """The entry as written in a file (None when that file lacks it)."""
    return (_cat.get(code) or {}).get(key)


load()
