"""Mode phrases become the slash commands you could type; the terminal bridge routes what you say."""

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import commands, voice, voicemodes  # noqa: E402


@pytest.mark.parametrize("text,command", [
    ("auto mode", "/mode auto"), ("switch to auto mode", "/mode auto"), ("go autonomous", "/mode auto"),
    ("ask mode", "/mode ask"), ("switch to ask mode", "/mode ask"), ("sandbox mode", "/mode jail"),
    ("what mode am i in", "/mode"), ("reset", "/reset"), ("start over", "/reset"), ("new conversation", "/reset"),
    ("clear the screen", "/clear"), ("compact", "/compact"), ("undo that", "/undo"), ("try again", "/retry"),
    ("show usage", "/usage"), ("list tools", "/tools"), ("help", "/help"), ("speak on", "/speak on"),
    ("start speaking", "/speak on"), ("stop speaking", "/nospeak"), ("voice off", "/nospeak"), ("list jobs", "/jobs"),
    ("standby on", "/standby on"), ("standby off", "/standby off"), ("use the open model", "/model forge-open"),
    ("standard model", "/model forge"), ("learning off", "/learn off"), ("mark that as good", "/good"),
    ("exit", "/exit"), ("goodbye jarvis", "/exit"), ("quit jarvis", "/exit"),
    ("run this in the background write a report on tigers", "/bg write a report on tigers"),
    ("write a report in the background", "/bg write a report"),
])
def test_mode_phrases(text, command):
    got = voicemodes.parse(text)
    assert got is not None and got[0] == command


@pytest.mark.parametrize("text", ["play next song", "what is the capital of france", "open the documents folder", "volume up",
                                  "what is playing in the background", "music in the background", "write me a poem", "mute"])
def test_other_requests_are_not_modes(text):
    assert voicemodes.parse(text) is None


def test_stop_words():
    assert all(voicemodes.is_stop(t) for t in ("stop", "cancel that", "never mind", "abort"))
    assert not voicemodes.is_stop("stop the music please now")


class Ui:
    task_running = False


def test_bridge_routes_what_you_say(monkeypatch):
    ran = []
    monkeypatch.setattr(commands, "run", lambda c, toolbox=None: ran.append(c) or "Volume 40 percent.")
    bridge = voice.TerminalBridge(Ui())
    heard = voice.Heard("x", True)
    assert bridge.handler("auto mode", heard).note == "/mode auto"
    assert bridge.take()[:2] == ("cmd", "/mode auto")
    reply = bridge.handler("volume 40 percent", heard)
    assert reply.chime and ran == [{"action": "volume_set", "value": 40}] and bridge.take() is None   # done at once, not queued
    reply = bridge.handler("write a poem about the sea", heard)
    assert reply.llm and bridge.take()[:2] == ("task", "write a poem about the sea")


def test_voice_stop_interrupts_a_running_task_but_otherwise_pauses_the_music(monkeypatch):
    interrupted = []
    monkeypatch.setattr(voice._thread, "interrupt_main", lambda: interrupted.append(1))
    monkeypatch.setattr(commands, "run", lambda c, toolbox=None: "Paused.")
    ui = Ui()
    bridge = voice.TerminalBridge(ui)
    ui.task_running = True
    bridge.handler("stop", voice.Heard("stop", True))
    assert interrupted == [1]
    ui.task_running = False
    reply = bridge.handler("stop", voice.Heard("stop", True))
    assert interrupted == [1] and reply.chime                 # no task: it is the pause command


def test_poke_is_harmless_when_nothing_is_waiting_for_input():
    bridge = voice.TerminalBridge(Ui())
    bridge.poke()
    bridge.session = object()
    bridge.poke()
    assert threading.active_count() >= 1


@pytest.mark.parametrize("text,command", [
    ("Jarvis, exit.", "/exit"), ("jarvis exit", "/exit"), ("shut down jarvis", "/exit"), ("Shut down, Jarvis.", "/exit"),
    ("close yourself", "/exit"), ("turn yourself off", "/exit"), ("exit the app", "/exit"), ("close jarvis", "/exit"),
    ("stop listening", "/listen off"), ("stop hearing", "/listen off"), ("don't listen", "/listen off"),
    ("mute yourself", "/listen off"), ("go to sleep", "/listen off"), ("sleep jarvis", "/listen off"),
    ("stop the mic", "/listen off"), ("start listening", "/listen on"),
])
def test_exit_and_listening_phrases(text, command):
    assert voicemodes.parse(text)[0] == command


@pytest.mark.parametrize("text", ["shut down my pc", "shut down", "shutdown the laptop", "turn off the computer"])
def test_shut_down_is_not_exit(text):
    got = voicemodes.parse(text)
    assert got is None or got[0] != "/exit"


def test_shut_down_my_pc_reaches_the_power_command(monkeypatch):
    ran = []
    monkeypatch.setattr(commands, "run", lambda c, toolbox=None: ran.append(c) or "Shutting down in 60 seconds.")
    bridge = voice.TerminalBridge(Ui())
    bridge.handler("shut down my pc", voice.Heard("x", True))
    assert ran == [{"action": "power", "what": "shutdown"}] and bridge.take() is None


def test_background_service_obeys_exit_and_listen_off(monkeypatch):
    released = []
    monkeypatch.setattr(voice, "release", lambda: released.append(1))
    v = voice.Voice.__new__(voice.Voice)            # no microphone or models needed for the handler
    v.stop = threading.Event()
    for phrase in ("stop listening", "Jarvis exit"):
        v.stop.clear()
        reply = v.service_handler(phrase, voice.Heard("x", True))
        assert v.stop.is_set() and reply.speak
    assert released == [1, 1]


def test_stop_in_terminal_hands_the_mic_back_only_when_asked(monkeypatch):
    started = []
    monkeypatch.setattr(voice, "release", lambda: None)
    monkeypatch.setattr(voice, "autostart_enabled", lambda: True)
    monkeypatch.setattr(voice, "start_service", lambda *a: started.append(1))
    for hand_back in (False, True):
        bridge = voice.TerminalBridge(Ui())
        bridge.voice = type("V", (), {"stop": threading.Event()})()
        voice.stop_in_terminal(bridge, hand_back=hand_back)
        assert bridge.voice is None
    assert started == [1]
