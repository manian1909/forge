"""Things the boss tells jarvis to remember ("remember that my exam is on Friday", "Priya is my sister").

Kept in ~/.forge/memory.json; every model call gets them under the system prompt, so she can use them later.
"what do you remember", "forget that my exam is on Friday", "forget everything" are quick commands (no model).
"""

import json
import re

from .session import forge_home

MAX_FACTS = 40                      # shortcut: all facts go in every prompt; past ~40 pick the relevant ones instead
REMEMBER_RE = re.compile(r"^\s*(?:please\s+)?(?:remember|note|keep in mind|don'?t forget)(?:\s+(?:that|this))?[:,]?\s+(.{3,})$", re.I)
FORGET_RE = re.compile(r"^\s*forget\s+(?:that\s+|about\s+)?(.+)$", re.I)
RECALL_RE = re.compile(r"\bwhat (?:do|did) you (?:remember|know) about me\b|\bwhat do you remember\b", re.I)
EVERYTHING_RE = re.compile(r"^(?:everything|all) (?:about me|you (?:know|remember)(?: about me)?)\W*$", re.I)   # bare "forget everything" resets the chat


def _file():
    return forge_home() / "memory.json"


def facts():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(items):
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(items[-MAX_FACTS:], indent=1, ensure_ascii=False), encoding="utf-8")


def _first_person(fact):
    """Store it as said about the boss: "my exam" -> "the boss's exam", "I am" -> "the boss is"."""
    f = fact.strip().rstrip(".!")
    for a, b in ((r"\bI am\b|\bI'm\b", "the boss is"), (r"\bI have\b|\bI've\b", "the boss has"), (r"\bmy\b", "the boss's"),
                 (r"\bI\b", "the boss"), (r"\bme\b", "the boss")):
        f = re.sub(a, b, f, flags=re.I)
    return f[0].upper() + f[1:]


def parse(text):
    t = (text or "").strip()
    if RECALL_RE.search(t):
        return {"op": "recall"}
    m = REMEMBER_RE.match(t)
    if m and not re.match(r"^\s*(?:remind|to\s)", m.group(1), re.I):       # "remember to call mom at 5" is a reminder
        return {"op": "remember", "fact": m.group(1)}
    m = FORGET_RE.match(t)
    if m and not re.search(r"\b(it|this)\s*$|^\s*forget (?:everything|it all|that example)\W*$", t, re.I):
        return {"op": "forget", "what": m.group(1)}
    return None


def run(cmd):
    items = facts()
    if cmd["op"] == "recall":
        return ("Here's what I remember: " + "; ".join(items) + ".") if items else "You haven't told me anything to remember yet, boss."
    if cmd["op"] == "remember":
        fact = _first_person(cmd["fact"])
        if fact.lower() not in (i.lower() for i in items):
            items.append(fact)
            _save(items)
        return f"Got it boss, I'll remember that."
    if EVERYTHING_RE.match(cmd["what"].strip()):
        _save([])
        return "Done boss, I've forgotten everything you told me."
    from rapidfuzz import fuzz
    target = _first_person(cmd["what"]).lower()
    keep = [i for i in items if fuzz.token_set_ratio(target, i.lower()) < 75]
    if len(keep) == len(items):
        return "I didn't have that remembered, boss."
    _save(keep)
    return "Done boss, forgotten."


def block():
    """The text added under the system prompt, or '' when there is nothing."""
    items = facts()
    return ("\n\nThings the boss asked you to remember (use them when they matter, don't recite them):\n"
            + "\n".join(f"- {i}" for i in items)) if items else ""
