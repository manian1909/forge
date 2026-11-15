"""Skills: short, tested how-to notes that are added to a request only when it needs them.

An 8B model knows roughly how reportlab or openpyxl work but gets details wrong. A recipe that is known to run, shown
right next to the request, fixes most of that without any training, and costs context only when it is relevant.

A skill is a markdown file with a small header:

    ---
    name: excel
    description: one line for /skills
    triggers: excel|xlsx|spreadsheet        (a regular expression, case-insensitive)
    ---
    the notes and example code

Built-in skills live in ``skills/`` in the repo. Your own go in ``~/.forge/skills/`` and win over a built-in one with
the same name.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from .session import forge_home

BUILTIN = Path(__file__).resolve().parent.parent / "skills"
MAX_PER_TURN = 2
SHORT_NOTES = {"steps"}      # a few lines that apply on top of any recipe, so they do not use up one of the slots


@dataclass
class Skill:
    name: str
    description: str
    triggers: re.Pattern
    body: str
    path: Path
    replaces: str = ""        # names (comma separated) of generic skills this one makes redundant
    verbatim: bool = False    # True: the recipe is meant to be run as written (it makes its own sample data)


def parse(path):
    text = Path(path).read_text(encoding="utf-8")
    m = re.match(r"---\s*\n(.*?)\n---\s*\n(.*)", text, re.S)
    if not m:
        return None
    head = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    head = {k.strip(): v.strip() for k, v in head.items()}
    try:
        trig = re.compile(head.get("triggers") or r"(?!)", re.I)
    except re.error:
        return None
    return Skill(head.get("name") or Path(path).stem, head.get("description", ""), trig, m.group(2).strip(), Path(path),
                 head.get("replaces", ""), head.get("verbatim", "").lower() in ("yes", "true"))


def load_skills(extra_dirs=None):
    found = {}
    for folder in [BUILTIN, forge_home() / "skills", *(extra_dirs or [])]:
        for p in sorted(Path(folder).glob("*.md")) if Path(folder).is_dir() else []:
            skill = parse(p)
            if skill:
                found[skill.name] = skill
    return found


def match(text, skills, already=()):
    """Skills whose triggers appear in the request, most trigger hits first, skipping ones already in the conversation."""
    scored = []
    for s in skills.values():
        if s.name in already:
            continue
        hits = len(s.triggers.findall(text))
        if hits:
            scored.append((hits, s.name, s))
    picked = [s for _, _, s in sorted(scored, key=lambda x: (-x[0], x[1]))]
    replaced = {r.strip() for s in picked for r in s.replaces.split(",") if r.strip()}
    kept = [s for s in picked if s.name not in replaced]
    return [s for s in kept if s.name not in SHORT_NOTES][:MAX_PER_TURN] + [s for s in kept if s.name in SHORT_NOTES]


# The model once ran the Word recipe as it stands and reported its "Title" and "Pen" as the finished document. This line
# tells it, and the agent refuses to run a recipe that still has its placeholders (agent.is_example).
SHAPE_ONLY = ("(The code below only shows the shape. Its texts and numbers are placeholders: get the real content first, "
              "then put it in before you run it.)")


def render(skills):
    return "\n\n".join(f"(skill notes: {s.name})\n{'' if s.verbatim else SHAPE_ONLY + chr(10)}{s.body}" for s in skills)
