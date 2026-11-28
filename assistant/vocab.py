"""Your own words, so the voice side hears them right.

Three things, all kept in ~/.forge/vocab.json:
- ``hotwords()``: names Whisper should lean towards (apps, folders, people you message, songs you played).
- ``correct(text)``: after hearing, fixes you taught it ("kasariya" -> "kesariya"), then a close-spelling match of the
  thing after "open/play/start" against those same names ("open snipping tule" -> "open snipping tool").
- ``learn(heard, typed)``: you retyped a voice command soon after it was heard: the words that differ become fixes.
"""

import difflib
import json
import re
import threading

from .session import forge_home

_lock = threading.Lock()
BASE = ["Jarvis", "Spotify", "YouTube", "WhatsApp", "Chrome", "Edge", "Excel", "Word", "PowerPoint", "Notepad",
        "Calculator", "Settings", "File Explorer", "Task Manager", "Snipping Tool", "VS Code", "Paint", "Camera",
        "Downloads", "Documents", "Desktop", "Pictures", "Music", "Videos"]
VERB_RE = re.compile(r"^(?P<verb>(?:please\s+)?(?:open|play|start|launch|put on|text|message|call|read my chat with)\s+)(?P<obj>.+?)"
                     r"(?P<tail>\s+(?:on|for me|please|now|in the browser|on youtube|on spotify))?\s*[.!?]?$", re.I)
MAX_HOTWORDS = 60      # a long list makes Whisper slower and starts to push unrelated words towards it


def _path():
    return forge_home() / "vocab.json"


def load():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {"names": data.get("names", []), "fixes": data.get("fixes", {})}


def _save(data):
    _path().parent.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def remember(name):
    """A name you used (a song you played, a person you messaged): newest first, 200 kept."""
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not name or len(name) > 60:
        return
    with _lock:
        data = load()
        names = [n for n in data["names"] if n.lower() != name.lower()]
        data["names"] = [name, *names][:200]
        _save(data)


def known():
    data = load()
    seen, out = set(), []
    for n in data["names"] + BASE:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def hotwords():
    """One string for faster-whisper's ``hotwords``: your newest names first, then the built-in ones."""
    return ", ".join(known()[:MAX_HOTWORDS])


def _apply_fixes(text, fixes):
    for wrong in sorted(fixes, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", fixes[wrong], text, flags=re.I)
    return text


def correct(text, names=None):
    """The heard text with your fixes applied and a misheard name after open/play/... replaced by the close one."""
    data = load()
    text = _apply_fixes(text or "", data["fixes"])
    m = VERB_RE.match(text.strip())
    if not m:
        return text
    obj = m.group("obj")
    from .commands import STEP_SPLIT
    first = STEP_SPLIT.split(obj, 1)
    if len(first) > 1:              # "play X and open Y": only X is a name; the rest is another command, left as said
        rest = obj[len(first[0]):]
        return correct(f"{m.group('verb')}{first[0]}", names).rstrip() + rest + (m.group("tail") or "")
    names = names if names is not None else known()
    if any(obj.lower() == n.lower() for n in names):
        return text
    from rapidfuzz import fuzz, process
    hit = process.extractOne(obj, names, scorer=fuzz.ratio, score_cutoff=80, processor=str.lower)
    if not hit:
        return text
    return f"{m.group('verb')}{hit[0]}{m.group('tail') or ''}"


WAKE_LEAD = re.compile(r"^\W*(?:(?:hey|hi|ok|okay)\s+)?jarvis\b\W*", re.I)


def _words(text):
    """Lower-case words without punctuation or a leading "jarvis" (typed out of habit)."""
    return re.findall(r"[\w']+", WAKE_LEAD.sub("", (text or "").lower()))


def learn(heard, typed):
    """Save the words that differ between what was heard and what you typed instead. Returns the new fixes."""
    a, b = _words(heard), _words(typed)
    if not a or not b or difflib.SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() < 0.6:
        return {}                                    # a different request, not a correction
    others = [n.lower() for n in load()["names"]]
    new = {}
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if op == "replace" and i2 - i1 <= 3 and j2 - j1 <= 3:
            wrong, right = " ".join(a[i1:i2]), " ".join(b[j1:j2])
            inside = any(n != wrong and re.search(rf"(?<!\w){re.escape(wrong)}(?!\w)", n) for n in others)
            if difflib.SequenceMatcher(None, wrong, right).ratio() >= 0.4 and not inside:   # sounds alike; and not part
                new[wrong] = right                   # of a song you play ("mere" in "mere rashke qamar" stays "mere")
    if new:
        with _lock:
            data = load()
            data["fixes"].update(new)
            data["names"] = [n for n in data["names"] if n.lower() not in new]    # stop leaning Whisper to the wrong one
            _save(data)
        for right in new.values():
            remember(right)
    return new
