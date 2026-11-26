"""Routines: one phrase runs several steps. Edit them in ~/.forge/routines.json ({"phrase": "step, and then step"}).

The steps go to the model as one multi-step request (skills/steps.md), so any step jarvis can do by itself works here.
"""

import json
import re

from .session import forge_home

DEFAULTS = {
    "good morning": "play some calm morning music, and then tell me today's weather in Hyderabad, and then tell me my "
                    "lectures for today exactly as written here: \"{schedule}\", and then tell me what alarms and reminders "
                    "I have, and then open gmail.com",
    "good night": "tell me what alarms I have for tomorrow, and then pause the music",
    "study mode": "play lofi study music, and then open my Downloads folder",
}
LEAD_RE = re.compile(r"^\W*(?:hey |ok |okay )?(?:jarvis\W*)?", re.I)


def _file():
    return forge_home() / "routines.json"


def load():
    try:
        mine = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _file().parent.mkdir(parents=True, exist_ok=True)
        _file().write_text(json.dumps(DEFAULTS, indent=1), encoding="utf-8")      # a file to edit, with the examples in it
        mine = dict(DEFAULTS)
    return {k.lower().strip(): v for k, v in mine.items() if isinstance(v, str) and v.strip()}


def expand(text):
    """The routine's steps when the whole message is a routine's phrase ("Jarvis, good morning!"), else None."""
    said = re.sub(r"[^\w\s]", "", LEAD_RE.sub("", text or "")).strip().lower()
    steps = load().get(said)
    if steps and "{schedule}" in steps:
        from . import timetable
        steps = steps.replace("{schedule}", timetable.today_text())     # code reads the timetable; the model only says it
    return steps
