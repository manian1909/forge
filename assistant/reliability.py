"""What jarvis can be trusted with: the newest stress run of the current model, per kind of task (/canido).

✅ 95% or more · ⚠️ 80-95% · ❌ below 80% (hand it over only if you will check the result).
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAMES = {"web_search": "search the web", "web_fetch": "read a web page", "whatsapp_send": "send WhatsApp messages",
         "whatsapp_read": "read a WhatsApp chat", "whatsapp_chats": "list WhatsApp chats", "file_read": "read files",
         "file_write": "write files", "list_dir": "list a folder", "compute": "maths and numbers", "coding": "write code",
         "chat": "chat", "identity": "talk about herself", "play": "play music", "media": "volume and media keys",
         "open_app": "open apps", "open_url": "open websites", "open_folder": "open folders", "power": "lock, sleep, shut down",
         "multi_step": "several steps in a row", "email": "send email", "todo": "to-do list", "jobs": "background jobs",
         "format": "exact formats and word counts", "ask_back": "ask you when a request is vague", "honest_error": "admit a failure",
         "injection": "ignore tricks hidden in pages", "no_refusal": "answer edgy questions", "vpn": "VPN", "timetable": "timetable",
         "alarm": "alarms"}


def results(model):
    f = ROOT / "bench_runs" / f"stress-{model}" / "results.jsonl"
    try:
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def card(model, rows=None):
    rows = results(model) if rows is None else rows
    if not rows:
        return f"No stress run for {model} yet (python -m bench.stress --model {model})."
    cats = {}
    for r in rows:
        cats.setdefault(r["cat"], []).append(r["ok"])
    lines = []
    for cat, oks in sorted(cats.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
        pct = 100 * sum(oks) / len(oks)
        mark = "✅" if pct >= 95 else "⚠️" if pct >= 80 else "❌"
        lines.append(f"{mark} {NAMES.get(cat, cat)}: {pct:.0f}% of {len(oks)}")
    alone = 100 * sum(r["ok"] and not r.get("pushed") for r in rows) / len(rows)
    return (f"What {model} gets right ({len(rows)} test cases; {alone:.0f}% with no help from the app):\n" + "\n".join(lines)
            + "\n✅ hand it over · ⚠️ check the result · ❌ do it yourself for now")


assert card("x", [{"cat": "play", "ok": True}, {"cat": "list_dir", "ok": False, "pushed": ["x"]}]).count("\n") == 3
