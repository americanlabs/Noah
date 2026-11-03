"""What a conversation runs with: its model and its knowledge (2026-11-03).

Every saved conversation keeps the model that answered it (with the model's
family and size, history.py) and its own documents and collections
(library.py, kept by assistant.Conversation at its first answer). Resuming
one brings both back, so a conversation never quietly continues with another
model's defaults:

    plan = resume_plan(history, conversation_id, installed, active)
      plan.action  "same"      its model is the active one, or it predates
                               saving models (an older conversation): go on
                   "switch"    its model is installed but not active: load it
                   "missing"   its model is gone: plan.alternative is the
                               closest installed chat model (same family, the
                               nearest size), or None when there is none

The screen asks before continuing with an alternative; the next answers
are then saved with the model that wrote them. Switching models never
deletes anything: the old conversation stays in History with its model.
"""
import math
import re
from dataclasses import dataclass


@dataclass
class Plan:
    action: str                    # "same", "switch" or "missing"
    wanted: str = ""               # the conversation's model
    alternative: str = ""          # for "missing": the closest installed model, or ""


def size_value(label):
    """'3.2B' -> 3.2e9, '494M' -> 4.94e8, '' -> None."""
    m = re.match(r"^\s*([\d.]+)\s*([KMBT])\b", label or "", re.IGNORECASE)
    if not m:
        return None
    try:
        return float(m.group(1)) * {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[m.group(2).upper()]
    except ValueError:
        return None


def _same_name(a, b):
    """'llama3.2:3b' is 'llama3.2:3b'; 'phi3' is 'phi3:latest'."""
    norm = lambda n: n if ":" in (n or "") else (n or "") + ":latest"   # noqa: E731
    return norm(a) == norm(b)


def compatible_alternative(wanted, family, params, installed, active=None):
    """The installed chat model closest to `wanted` (which is gone): the same
    family first, then the nearest size; with nothing of that family, the
    active model; else the first chat model by name. None when no chat model
    is installed. installed: models.ModelInfo items."""
    chat = [m for m in installed if m.chat is not False and not _same_name(m.name, wanted)]
    if not chat:
        return None
    want = size_value(params)
    if family:
        same = [m for m in chat if (m.family or "").lower() == family.lower()]
        if same:
            def distance(m):
                have = size_value(m.parameter_size)
                if want and have:
                    return abs(math.log(have / want))
                return 99.0
            return min(same, key=lambda m: (distance(m), m.name)).name
    for m in chat:
        if active and _same_name(m.name, active):
            return m.name
    return sorted(chat, key=lambda m: m.name)[0].name


def resume_plan(history, conversation_id, installed, active):
    """What continuing a saved conversation needs (see the module doc).
    installed is models.discover()'s list, or None when ollama could not be
    asked (then nothing is switched: the active model goes on)."""
    info = history.get(conversation_id) if history is not None else None
    wanted = (info.model if info else "") or ""
    if not wanted or installed is None or (active and _same_name(wanted, active)):
        return Plan("same", wanted)
    usable = [m for m in installed if m.chat is not False]
    for m in usable:
        if _same_name(m.name, wanted):
            return Plan("switch", m.name)
    alt = compatible_alternative(wanted, info.model_family, info.model_params, installed, active)
    return Plan("missing", wanted, alt or "")
