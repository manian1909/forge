"""Alarms and reminders that ring even when jarvis is closed.

"wake me up at 6:30", "set an alarm for 7 am tomorrow", "remind me at 5 pm to call mom", "remind me in 10 minutes to
drink water", "what alarms do I have", "cancel my alarms".

Each one is a one-shot Windows scheduled task (folder \\Jarvis\\, wakes the PC from sleep), so nothing of jarvis has to
stay running. When it fires, ``python -m assistant.alarms --fire <id>`` says it out loud in jarvis's voice, rings, and
shows a box; the ringing stops when you press OK (or after 10 minutes).
"""

import datetime as dt
import json
import re
import subprocess
import sys
import time
import uuid

from .session import forge_home

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "half an": 30,
             "an": 1, "a": 1}
TRIGGER_RE = re.compile(r"\b(wake me(?: up)?|alarms?|remind me|reminders?)\b", re.I)
LIST_RE = re.compile(r"\b(what|which|list|show|any)\b.*\b(alarms?|reminders?)\b", re.I)
CANCEL_RE = re.compile(r"\b(cancel|delete|remove|clear|turn off|stop)\b.*\b(alarms?|reminders?)\b", re.I)
CLOCK_RE = re.compile(r"\b(?:at|for|by)?\s*(\d{1,2})(?:[:.](\d{2})|\s+(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?=\W|$)", re.I)
IN_RE = re.compile(r"\bin\s+(\d+|" + "|".join(sorted(NUM_WORDS, key=len, reverse=True)) + r")\s*(minutes?|mins?|hours?|hrs?)\b", re.I)
RING_S = 600
NAG_S = 300           # an alarm nobody stopped after this long calls the phone again and writes on WhatsApp


def _file():
    return forge_home() / "alarms.json"


def load():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data):
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(data, indent=1), encoding="utf-8")


HOURS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
MINUTES = {"o'clock": 0, "oclock": 0, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "twenty five": 25, "thirty": 30,
           "thirty five": 35, "forty": 40, "forty five": 45, "fifty": 50, "fifty five": 55}
_H = "|".join(HOURS)
_M = "|".join(sorted(MINUTES, key=len, reverse=True)).replace(" ", r"[\s-]")


def spoken_clock(text):
    """Whisper writes times as words: "three-thirty", "half past seven", "quarter to six", "five pm" -> digits."""
    text = re.sub(r"\bnoon\b", "12 pm", re.sub(r"\bmidnight\b", "12 am", text, flags=re.I), flags=re.I)
    t = re.sub(r"\b(?:half past|half)\s+(\d{1,2}|" + _H + r")\b", lambda m: f"{HOURS.get(m.group(1).lower(), m.group(1))}:30", text, flags=re.I)
    t = re.sub(r"\bquarter past\s+(\d{1,2}|" + _H + r")\b", lambda m: f"{HOURS.get(m.group(1).lower(), m.group(1))}:15", t, flags=re.I)
    t = re.sub(r"\bquarter to\s+(\d{1,2}|" + _H + r")\b",
               lambda m: f"{(int(HOURS.get(m.group(1).lower(), m.group(1))) - 2) % 12 + 1}:45", t, flags=re.I)
    t = re.sub(rf"\b({_H}|\d{{1,2}})[\s-]+({_M})\b",
               lambda m: f"{HOURS.get(m.group(1).lower(), m.group(1))}:{MINUTES[re.sub(r'[\s-]+', ' ', m.group(2).lower())]:02d}", t, flags=re.I)
    return re.sub(rf"\b({_H})(?=\s*(?:a\.?m|p\.?m)\b)", lambda m: str(HOURS[m.group(1).lower()]), t, flags=re.I)


def when_from(text, now=None):
    """The datetime a spoken time means, or None. A clock time already past today means tomorrow."""
    now = now or dt.datetime.now()
    text = spoken_clock(text)
    m = IN_RE.search(text)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else NUM_WORDS[m.group(1).lower()]
        return now + (dt.timedelta(hours=n) if m.group(2).lower().startswith("h") else dt.timedelta(minutes=n))
    for m in CLOCK_RE.finditer(text):
        hour, minute, ampm = int(m.group(1)), int(m.group(2) or m.group(3) or 0), (m.group(4) or "").lower()
        if not (ampm or m.group(2) or m.group(3) or re.search(rf"\b(?:at|for)\s+{m.group(1)}\b", text)):
            continue                     # a bare number ("2 tasks") is not a time
        if hour > 23 or minute > 59 or (ampm and hour > 12):
            continue
        if ampm.startswith("p") and hour < 12:
            hour += 12
        if ampm.startswith("a") and hour == 12:
            hour = 0
        if not ampm and hour < 12 and re.search(r"\b(evening|tonight|night|afternoon)\b", text, re.I):
            hour += 12
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if re.search(r"\btomorrow\b", text, re.I) or at <= now:
            at += dt.timedelta(days=1)
        return at
    return None


TUNE_RE = re.compile(r"\b(?:set|change|make|use)\b.*?\b(?:alarm|reminder)s?\s*(?:tune|sound|ringtone|song|music)\b"
                     r"(?:\s+(?:to|as|=))?\s*(.*)$", re.I)
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".wma", ".aac", ".flac"}


def find_tune(name):
    """An audio file on this PC for a path or a spoken song name (Music, Downloads, Desktop, Videos), or None."""
    from pathlib import Path
    name = name.strip().strip("\"'").strip(" .")
    p = Path(name).expanduser()
    if p.is_file() and p.suffix.lower() in AUDIO_EXT:
        return p
    if not name:
        return None
    from rapidfuzz import fuzz
    best, score = None, 0
    for folder in ("Music", "Downloads", "Desktop", "Videos", "OneDrive/Music"):
        root = Path.home() / folder
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if f.suffix.lower() in AUDIO_EXT:
                s = fuzz.token_set_ratio(name.lower(), f.stem.lower())
                if s > score:
                    best, score = f, s
    return best if score >= 70 else None


def set_tune(name):
    from .tui import save_config
    if re.fullmatch(r"\s*(?:default|beeps?|normal|reset)\s*", name or "", re.I):
        save_config(alarm_tune="")
        return "Okay boss, alarms will beep again."
    f = find_tune(name)
    if f is None:
        return f"I couldn't find a song called '{name.strip()}' in Music, Downloads or Desktop. Give me the full path?"
    save_config(alarm_tune=str(f))
    return f"Done boss, your alarms will now play {f.stem}."


def parse(text):
    """{"op": "set", "when": datetime, "message": str, "kind": "alarm"|"reminder"} or {"op": "list"} / {"op": "cancel"}
    / {"op": "tune", "name": str}, or None when this is not about alarms."""
    m = TUNE_RE.search(text or "")
    if m:
        return {"op": "tune", "name": m.group(1)}
    if not TRIGGER_RE.search(text or "") and not LIST_RE.search(text or ""):
        return None
    if CANCEL_RE.search(text):
        return {"op": "cancel"}
    if LIST_RE.search(text) and not re.search(r"\d", text):
        return {"op": "list"}
    when = when_from(text)
    if when is None:
        return None                     # "remind me to buy milk" (no time) is a to-do: the model's google_tasks
    kind = "reminder" if re.search(r"\bremind", text, re.I) else "alarm"
    m = re.search(r"\b(?:to|that|about)\s+(.+)$", text, re.I)
    message = re.sub(r"\s+(?:at|in|by|tomorrow)\b.*$", "", m.group(1)).strip(" .!?") if m and kind == "reminder" else ""
    return {"op": "set", "when": when, "message": message, "kind": kind}


def say_time(t):
    day = "tomorrow " if t.date() > dt.date.today() else ""
    return f"{day}{t.strftime('%I:%M %p').lstrip('0')}"


def _ps(script):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=0x08000000 if sys.platform == "win32" else 0)


def schedule(when, message="", kind="alarm", lecture=None):
    """Make the scheduled task. Returns the sentence jarvis says."""
    aid = uuid.uuid4().hex[:8]
    py = sys.executable.replace("python.exe", "pythonw.exe")       # no console window when it rings
    from .tasks import REPO
    args = f"-m assistant.alarms --fire {aid}"
    script = (f"$a = New-ScheduledTaskAction -Execute '{py}' -Argument '{args}' -WorkingDirectory '{REPO}'; "
              f"$t = New-ScheduledTaskTrigger -Once -At '{when.strftime('%Y-%m-%dT%H:%M:%S')}'; "
              "$s = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
              "-StartWhenAvailable -DeleteExpiredTaskAfter (New-TimeSpan -Days 1); "
              f"$t.EndBoundary = '{(when + dt.timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S')}'; "
              f"Register-ScheduledTask -TaskPath '\\Jarvis\\' -TaskName 'alarm-{aid}' -Action $a -Trigger $t -Settings $s -Force | Out-Null")
    out = _ps(script)
    if out.returncode != 0:
        return f"Error: could not set it ({out.stderr.strip()[-200:]})"
    data = load()
    data[aid] = {"when": when.isoformat(timespec="minutes"), "message": message, "kind": kind}
    if lecture:
        data[aid]["lecture"] = lecture          # booked from the timetable: not booked twice
    _save(data)
    if kind == "reminder":
        return f"Okay boss, I'll remind you {say_time(when)}" + (f" to {message}." if message else ".")
    return f"Done boss, alarm set for {say_time(when)}."


def upcoming():
    now = dt.datetime.now()
    return sorted(((aid, a) for aid, a in load().items() if dt.datetime.fromisoformat(a["when"]) > now), key=lambda x: x[1]["when"])


def describe():
    soon = (dt.datetime.now() + dt.timedelta(days=1)).isoformat()
    items = [(k, a) for k, a in upcoming() if not a.get("lecture") or a["when"] <= soon]   # a week of lecture alarms is noise
    if not items:
        return "You have no alarms or reminders set."
    parts = [f"{a['kind']} {say_time(dt.datetime.fromisoformat(a['when']))}" + (f" ({a['message']})" if a["message"] else "")
             for _, a in items]
    return f"You have {len(parts)}: " + "; ".join(parts) + "."


def cancel_all():
    _ps("Get-ScheduledTask -TaskPath '\\Jarvis\\' -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false")
    n = len(upcoming())
    _save({})
    return f"Cancelled {n} alarm{'s' if n != 1 else ''} and reminders." if n else "There was nothing to cancel."


def _ring_file():
    return forge_home() / "alarm.ringing"


def ringing():
    """An alarm is ringing right now (its fire process is alive)."""
    try:
        import psutil
        return psutil.pid_exists(int(_ring_file().read_text()))
    except (OSError, ValueError, ImportError):
        return False


def stop_ringing():
    if not ringing():
        return "No alarm is ringing."
    (forge_home() / "alarm.stop").write_text("1")
    return "Alarm stopped. Good morning boss."


def run(cmd):
    if cmd["op"] == "stop":
        return stop_ringing()
    if cmd["op"] == "list":
        return describe()
    if cmd["op"] == "cancel":
        return cancel_all()
    if cmd["op"] == "tune":
        return set_tune(cmd["name"])
    return schedule(cmd["when"], cmd["message"], cmd["kind"])


def fire(aid):
    """Runs from the scheduled task: speak, ring, show a box until OK."""
    import ctypes
    import threading
    a = load().get(aid, {"kind": "alarm", "message": ""})
    now = dt.datetime.now().strftime("%I:%M %p").lstrip("0")
    if a["kind"] == "reminder":
        line = f"Hey boss, a reminder: {a['message'] or 'you asked me to remind you now'}."
    else:
        line = f"Wake up boss! It's {now}." + (f" {a['message']}." if a.get("message") else " Time to get up.")
    done = threading.Event()
    import os
    stop_file = forge_home() / "alarm.stop"
    stop_file.unlink(missing_ok=True)
    _ring_file().write_text(str(os.getpid()))
    from . import media
    try:
        before = media.get_volume()
        media.set_volume(100)                   # an alarm you cannot hear is no alarm; the old level comes back after
    except Exception:  # noqa: BLE001 - no audio API: ring at the current level
        before = None

    def watch_stop():                           # "jarvis stop" from the voice service, or the phone
        nag_at = time.time() + NAG_S
        while not done.is_set():
            if a["kind"] == "alarm" and time.time() > nag_at:      # still ringing: not awake yet
                nag_at = float("inf")
                from . import phonecall, wa_inbox
                phonecall.call_me(line + " You did not stop the alarm. Get up!")
                wa_inbox.queue_message(f"⏰ {line} The alarm has rung for {NAG_S // 60} minutes. Reply 'jarvis stop' to silence it.")
            if stop_file.exists():
                done.set()
                ctypes.windll.user32.PostMessageW(ctypes.windll.user32.FindWindowW(None, "Jarvis " + a["kind"]), 0x0010, 0, 0)
            done.wait(0.5)
    threading.Thread(target=watch_stop, daemon=True).start()
    from . import phonecall
    if a["kind"] == "alarm":                    # alarms ring the phone too (if Twilio keys are set); reminders do not
        threading.Thread(target=phonecall.call_me, args=(line,), daemon=True).start()

    def ring():
        import winsound
        from .speech import Mp3Player, Speaker
        from .tui import load_config
        cfg = load_config()
        spk = Speaker(cfg.get("voice_engine", "edge"), cfg.get("voice", ""), cfg.get("voice_rate", "+0%"))
        spk.enabled = True
        tune = cfg.get("alarm_tune") or ""
        player = Mp3Player(alias="forge_alarm")
        player.stop_flag = done                 # pressing OK stops the song at once
        end = time.time() + RING_S
        while not done.is_set() and time.time() < end:
            spk.say(line)
            while spk.busy() and not done.is_set():
                time.sleep(0.1)
            if tune and player.play(tune):      # the whole song, then the line again
                continue
            for _ in range(6):                  # no tune, or the file is gone: beeps
                if done.is_set():
                    break
                winsound.Beep(880, 300)
                time.sleep(0.2)
            done.wait(4)
    t = threading.Thread(target=ring, daemon=True)
    t.start()
    ctypes.windll.user32.MessageBoxW(0, line, "Jarvis " + a["kind"], 0x40 | 0x40000 | 0x1000)   # info, topmost, system modal
    done.set()
    t.join(2)
    _ring_file().unlink(missing_ok=True)
    stop_file.unlink(missing_ok=True)
    if before is not None:
        try:
            media.set_volume(before)
        except Exception:  # noqa: BLE001
            pass
    data = load()
    data.pop(aid, None)
    _save(data)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fire":
        fire(sys.argv[2])
