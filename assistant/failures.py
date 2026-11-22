"""Jarvis keeps a diary of its own mistakes, which becomes the next round of training data (cluster/README.md).

A turn is written to ~/.forge/failures.jsonl when the agent had to push the model (it promised instead of acting,
dropped the persona, ...), when it ran out of steps or time, when it ended on a tool error, or when you said /bad.
Each line holds the request, the pushes, the tools it called, the final reply and the whole conversation, so a
teacher model can later redo the turn properly. Nothing leaves the laptop until you run scripts/train_round.py.
"""

import json
import re
import threading
import time

from .session import forge_home

_lock = threading.Lock()
SECRET_RE = re.compile(r"(?i)(api[_-]?key|token|password|secret)\W{0,3}[:=]\s*\S+")    # keys pasted into a chat stay out
MAX_LINES = 20000


def path():
    return forge_home() / "failures.jsonl"


def why(pushes, reply, last_result=""):
    """The reasons this turn counts as a failure, or [] when it went fine first time."""
    reasons = list(pushes)
    if reply.startswith("(stopped"):
        reasons.append("ran out of steps or time")
    if reply.startswith("That didn't work"):
        reasons.append("ended on a tool error")
    elif re.match(r"^(?:\[[^\]]*\] )?Error:", last_result or ""):
        reasons.append("the last tool failed")
    return reasons


def record(user_text, reasons, reply, messages, source="chat"):
    calls = [(c["function"]["name"], c["function"].get("arguments", "")) for m in messages if m.get("role") == "assistant"
             for c in m.get("tool_calls") or []]
    row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": source, "prompt": SECRET_RE.sub(r"\1: [hidden]", user_text),
           "reasons": reasons, "reply": reply[:2000], "calls": calls[:20],
           "messages": [{k: (SECRET_RE.sub(r"\1: [hidden]", v) if isinstance(v, str) else v) for k, v in m.items()}
                        for m in messages if m.get("role") != "system"][-30:]}
    with _lock:
        path().parent.mkdir(parents=True, exist_ok=True)
        with open(path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def load():
    try:
        with open(path(), encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()][-MAX_LINES:]
    except (OSError, ValueError):
        return []
