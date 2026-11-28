"""Once a day, jarvis checks itself and sends what it got wrong to the cluster for the next training round.

Started by the terminal jarvis (``start_if_due``); it runs at most once per calendar day, however many jarvis windows
open or restart. The check:

1. a fresh slice of the TRAINING cases (data/train_cases.py, never the stress exam) goes through the real agent with
   stand-in tools; every case it fails is written to the failure diary (~/.forge/failures.jsonl, source "daily")
2. the diary and the code go to the cluster (``scripts/train_round.py push``), where the next round trains on them

It steps aside while you are talking to jarvis (one case at a time, waiting while the chat is busy), runs at low
priority, and writes what it did to ~/.forge/daily.log.

    python -m assistant.daily            run now if today's check has not run yet
    python -m assistant.daily --force    run now anyway
"""

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .session import forge_home

CASES_PER_DAY = 30
REPO = Path(__file__).resolve().parent.parent


def _file():
    return forge_home() / "daily.json"


def _log(line):
    try:
        with open(forge_home() / "daily.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass


def claim(name, today=None):
    """True exactly once per day for ``name`` (across processes): the day is written down before the work starts."""
    today = (today or dt.date.today()).isoformat()
    lock = _file().with_suffix(".lock")
    _file().parent.mkdir(parents=True, exist_ok=True)
    for _ in range(50):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.time() - lock.stat().st_mtime > 60:      # left behind by a crash
                lock.unlink(missing_ok=True)
            time.sleep(0.1)
    else:
        return False
    try:
        try:
            data = json.loads(_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data.get(name) == today:
            return False
        data[name] = today
        _file().write_text(json.dumps(data, indent=1), encoding="utf-8")
        return True
    finally:
        os.close(fd)
        lock.unlink(missing_ok=True)


def todays_cases(n=CASES_PER_DAY, today=None):
    """A different slice of the training cases each day (all of them come round every few months)."""
    sys.path.insert(0, str(REPO))
    from data.train_cases import build_train_cases
    cases = sorted(build_train_cases(), key=lambda c: c["id"])
    start = ((today or dt.date.today()).toordinal() * n) % max(1, len(cases))
    return (cases + cases)[start:start + n]


def self_check(cases):
    """Run the cases through the real agent; record each failure in the diary. Returns (passed, failed)."""
    from rich.console import Console

    from bench.stress import run_case
    from . import failures, serve, tasks, tui
    model = tui.load_config().get("model", "forge-open")
    ws = tui.default_folder() / "daily-ws"
    ws.mkdir(parents=True, exist_ok=True)
    args = tui.build_parser().parse_args(["--yes", "--model", model, "--workspace", str(ws)])
    ok, problem = serve.ensure_ready(args.url, model, say=lambda *_: None)
    if not ok:
        raise RuntimeError(problem)
    ui = tui.Jarvis(args, Console(quiet=True))
    passed = failed = 0
    for c in cases:
        while tasks.chat_busy():                 # you come first
            time.sleep(10)
        row = run_case(ui, c)
        if row["ok"]:
            passed += 1
            continue
        failed += 1
        failures.record(c["prompt"], [f"daily check: {why}" for why in row["failed"]], row["reply"] or "",
                        [{"role": "user", "content": c["prompt"]}] + [
                            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": n, "arguments": json.dumps(a)}}]}
                            for n, a, _ in row["calls"]], source="daily")
    return passed, failed


def run(force=False):
    if not force and not claim("self_check"):
        return
    _log("self check started")
    try:
        passed, failed = self_check(todays_cases())
        _log(f"self check done: {passed} passed, {failed} failed (written to the failure diary)")
    except Exception as e:  # noqa: BLE001 - a bad day must not stop tomorrow's
        _log(f"self check stopped: {type(e).__name__}: {e}")
    script = REPO / "scripts/train_round.py"          # your own training-round script, if you have one
    if not script.exists():
        return
    p = subprocess.run([sys.executable, str(script), "push"], cwd=REPO, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=3600)
    _log("sent the diary to the cluster" if p.returncode == 0 else f"could not reach the cluster: {(p.stdout + p.stderr).strip()[-300:]}")


def due(today=None):
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data.get("self_check") != (today or dt.date.today()).isoformat()


def start_if_due():
    """Called when jarvis starts: a detached, low-priority run when today's check has not happened yet."""
    if not due():
        return False
    flags = 0x00000008 | 0x08000000 | 0x00004000 if sys.platform == "win32" else 0    # detached, no window, below normal
    subprocess.Popen([sys.executable, "-m", "assistant.daily"], cwd=REPO, creationflags=flags, close_fds=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


if __name__ == "__main__":
    from . import nowindow
    nowindow.install()
    run(force="--force" in sys.argv)
