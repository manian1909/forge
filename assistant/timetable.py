"""The owner's lecture timetable: today's classes for "good morning", and an alarm before each lecture.

~/.forge/timetable.json:
    {"remind_min": 10,
     "Monday": [{"start": "09:00", "end": "10:00", "course": "Operating Systems", "room": "H-105"}], "Tuesday": [...]}

Lecture alarms are ordinary jarvis alarms (assistant.alarms), booked for the next 7 days and topped up on every jarvis
start, so a changed timetable is picked up within a day.
"""

import datetime as dt
import json

from .session import forge_home

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def path():
    return forge_home() / "timetable.json"


def load():
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def classes(day, table=None):
    """The day's lectures, sorted by start time."""
    table = load() if table is None else table
    rows = table.get(DAYS[day.weekday()], [])
    return sorted((r for r in rows if r.get("start") and r.get("course")), key=lambda r: r["start"])


def _clock(hhmm):
    return dt.datetime.strptime(hhmm, "%H:%M").strftime("%I:%M %p").lstrip("0")


def today_text(day=None, table=None):
    day = day or dt.date.today()
    if not (load() if table is None else table):
        return "I don't have your timetable yet. Give me the file and tell me it's your courses."
    rows = classes(day, table)
    if not rows:
        return f"No lectures today ({DAYS[day.weekday()]})."
    parts = [f"{r['course']} at {_clock(r['start'])}" + (f" in {r['room']}" if r.get("room") else "") for r in rows]
    return f"Today you have {len(rows)} lecture{'s' if len(rows) > 1 else ''}: " + "; ".join(parts) + "."


def plan(now, table, booked):
    """(when, message, key) for each lecture alarm in the next 7 days that is not booked yet."""
    out = []
    before = dt.timedelta(minutes=int(table.get("remind_min", 10)))
    for i in range(8):
        day = now.date() + dt.timedelta(days=i)
        for r in classes(day, table):
            start = dt.datetime.combine(day, dt.datetime.strptime(r["start"], "%H:%M").time())
            key = f"{start:%Y-%m-%dT%H:%M} {r['course']}"
            if now < start - before <= now + dt.timedelta(days=7) and key not in booked:
                out.append((start - before, f"{r['course']} starts at {_clock(r['start'])}"
                            + (f" in {r['room']}" if r.get("room") else ""), key))
    return out


def book_alarms(now=None):
    """Book the missing lecture alarms; returns how many were set."""
    from . import alarms
    table = load()
    if not table:
        return 0
    booked = {a.get("lecture") for a in alarms.load().values()}
    n = 0
    for when, message, key in plan(now or dt.datetime.now(), table, booked):
        n += not alarms.schedule(when, message, "alarm", lecture=key).startswith("Error")
    return n


def _selftest():
    t = {"Monday": [{"start": "11:00", "course": "OS", "room": "H-105"}, {"start": "09:00", "course": "DSA"}]}
    mon = dt.datetime(2026, 11, 30, 8, 0)               # a Monday
    assert today_text(mon.date(), t) == "Today you have 2 lectures: DSA at 9:00 AM; OS at 11:00 AM in H-105."
    p = plan(mon, t, set())
    assert [w.strftime("%d %H:%M") for w, _, _ in p] == ["30 08:50", "30 10:50"], p   # next Monday is past 7 days
    assert plan(mon, t, {k for _, _, k in p}) == []
    assert today_text(dt.date(2026, 12, 1), t).startswith("No lectures")


_selftest()
