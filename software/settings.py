"""What the user chose on the Settings screen (2026-12-01).

Kept in the one settings file Noah already had (models.py writes it so a power
cut leaves the old file or the new one). Every value is checked when it is
read: a missing, damaged or unknown one is the default, so an edited or half
broken file can never stop Noah from starting.

    get(key)         the value in use
    put(key, value)  use it from now on; True when it is also on disk
    step(key, n)     the value n places further on (for a key press)
"""
import i18n
import models

# key: (default, the values allowed). The default is what Noah did before
# there were settings, so an update changes nothing by itself. The languages
# are the files in locales/ (i18n.py): a new file is a new choice here.
CHOICES: dict = {
    "language": (i18n.DEFAULT, i18n.codes() or (i18n.BASE,)),   # of the screens, not of the answers
    "text_size": ("normal", ("small", "normal", "large", "xlarge")),   # xlarge: everything bigger
    "line_spacing": ("normal", ("normal", "relaxed")),
    "bold_text": (False, (False, True)),
    "startup": ("new", ("new", "resume", "history")),      # the first screen after a power on
    "refresh": ("balanced", ("clean", "balanced", "fast")),
    "sleep_after": (0, (0, 5, 10, 15, 30, 60)),            # minutes, 0 = never
    "save_history": (True, (True, False)),
}
_unsaved: dict = {}                      # values the disk did not take: used until a restart


def _valid(key, value):
    default, allowed = CHOICES[key]
    # the type too: 0 and False are equal in Python, and a list cannot be looked up
    return type(value) is type(default) and value in allowed


def get(key):
    value = _unsaved[key] if key in _unsaved else models.stored(key)
    return value if _valid(key, value) else CHOICES[key][0]


def put(key, value):
    if not _valid(key, value):
        raise ValueError("%s cannot be %r" % (key, value))
    try:
        models.store(**{key: value})
    except OSError as e:                         # (a full or read-only disk)
        print("[settings] %s not saved: %s" % (key, type(e).__name__), flush=True)
        _unsaved[key] = value
        return False
    _unsaved.pop(key, None)
    return True


def step(key, n=1):
    allowed = CHOICES[key][1]
    return allowed[(allowed.index(get(key)) + n) % len(allowed)]
