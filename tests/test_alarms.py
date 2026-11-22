"""Spoken alarm and reminder times."""
import datetime as dt

from assistant import alarms
from assistant.voice import spoken_ack

NOW = dt.datetime(2026, 11, 22, 7, 0)


def test_clock_times():
    assert alarms.when_from("wake me up at 6:30", NOW) == dt.datetime(2026, 11, 23, 6, 30)       # past today: tomorrow
    assert alarms.when_from("set an alarm for 9 pm", NOW) == dt.datetime(2026, 11, 22, 21, 0)
    assert alarms.when_from("alarm at 8 tomorrow", NOW) == dt.datetime(2026, 11, 23, 8, 0)
    assert alarms.when_from("remind me in ten minutes", NOW) == NOW + dt.timedelta(minutes=10)
    assert alarms.when_from("i have 2 tasks", NOW) is None


def test_parse():
    r = alarms.parse("remind me to call mom at 5 pm")
    assert r["kind"] == "reminder" and r["message"] == "call mom"
    assert alarms.parse("cancel my alarms") == {"op": "cancel"}
    assert alarms.parse("what alarms do i have") == {"op": "list"}
    assert alarms.parse("remind me to buy milk") is None        # no time: a to-do for the model


def test_every_voice_command_is_answered():
    assert spoken_ack("Started notepad.").endswith("Started notepad.")
    assert spoken_ack("Error: no such app") == "Error: no such app"


def test_times_spoken_as_words():
    assert alarms.when_from("wake me at three-thirty PM.", NOW) == dt.datetime(2026, 11, 22, 15, 30)
    assert alarms.when_from("wake me at half past seven", NOW) == dt.datetime(2026, 11, 22, 7, 30)
    assert alarms.when_from("alarm at quarter to six pm", NOW) == dt.datetime(2026, 11, 22, 17, 45)
    assert alarms.when_from("wake me at five pm", NOW) == dt.datetime(2026, 11, 22, 17, 0)
    assert alarms.when_from("At 3.30 PM.", NOW) == dt.datetime(2026, 11, 22, 15, 30)


def test_the_model_gets_an_alarm_tool_not_music():
    from assistant.tools import tools_for
    for t in ("wake me at three-thirty PM.", "At 3.30 PM.", "set a reminder"):
        assert "set_alarm" in {x["function"]["name"] for x in tools_for(t)}
