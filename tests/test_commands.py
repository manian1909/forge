"""Simple typed or spoken commands are matched without the model; everything else must fall through to it."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import commands  # noqa: E402
from assistant.commands import parse, to_number  # noqa: E402


@pytest.mark.parametrize("text,expected", [
    ("next song", {"action": "next"}), ("play next song", {"action": "next"}), ("Play the next one, please.", {"action": "next"}),
    ("skip", {"action": "next"}), ("skip this song", {"action": "next"}), ("Jarvis, next track", {"action": "next"}),
    ("play previous song", {"action": "prev"}), ("previous", {"action": "prev"}), ("go back", {"action": "prev"}),
    ("play the last song", {"action": "prev"}), ("play prev song", {"action": "prev"}),
    ("pause", {"action": "pause"}), ("stop the music", {"action": "pause"}), ("resume", {"action": "resume"}),
    ("play", {"action": "resume"}), ("continue playing", {"action": "resume"}),
    ("mute", {"action": "mute"}), ("unmute", {"action": "unmute"}),
    ("play it again", {"action": "restart"}),
])
def test_media_commands(text, expected):
    assert parse(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("vol to 40%", ("volume_set", 40)), ("volume 60", ("volume_set", 60)), ("set the volume to sixty percent", ("volume_set", 60)),
    ("vol 60%", ("volume_set", 60)), ("volume at fifty five", ("volume_set", 55)), ("volume to max", ("volume_set", 100)),
    ("volume to half", ("volume_set", 50)), ("set volume to 0", ("volume_set", 0)), ("60 percent volume", ("volume_set", 60)),
    ("vol up", ("volume_up", 10)), ("volume down", ("volume_down", 10)), ("turn it up", ("volume_up", 10)),
    ("reduce the vol a bit", ("volume_down", 5)), ("increase the volume a lot", ("volume_up", 25)),
    ("volume up by 20", ("volume_up", 20)), ("lower the volume", ("volume_down", 10)), ("louder", ("volume_up", 10)),
    ("turn the volume down by fifteen", ("volume_down", 15)), ("Voll 60%.", ("volume_set", 60)),
    ("Vol 60%!", ("volume_set", 60)), ("val up", ("volume_up", 10)), ("make it quieter", ("volume_down", 10)),
])
def test_volume_commands(text, expected):
    cmd = parse(text)
    assert (cmd["action"], cmd["value"]) == expected


def test_play_a_song():
    assert parse("play mere rashke kamar on utube music") == {"action": "play", "query": "mere rashke kamar", "service": "youtube_music"}
    assert parse("play Mere Rashke Qamar") == {"action": "play", "query": "mere rashke qamar", "service": "youtube_music"}
    assert parse("Play Believer on YouTube.") == {"action": "play", "query": "believer", "service": "youtube"}
    assert parse("play the song kesariya")["query"] == "kesariya"


def test_song_titles_that_look_like_commands_are_songs():
    assert parse("play next to me by imagine dragons")["action"] == "play"
    assert parse("play sound of rain")["query"] == "sound of rain"
    assert parse("play volume 4 by sugarland")["action"] == "play"
    assert parse("play last christmas")["query"] == "last christmas"


def test_open_app():
    assert parse("open outlook") == {"action": "open_app", "name": "outlook"}
    assert parse("launch spotify") == {"action": "open_app", "name": "spotify"}


@pytest.mark.parametrize("text", [
    "", "what is the capital of france", "write a python script that sorts a list", "open the file notes.txt",
    "what's the volume of a sphere with radius 3", "tell me a joke", "send an email to ravi", "next week's weather in delhi",
])
def test_everything_else_goes_to_the_model(text):
    assert parse(text) is None


def test_numbers():
    assert to_number("sixty five") == 65 and to_number("a hundred") == 100 and to_number("fifteen") == 15
    assert to_number("twenty-one") == 21 and to_number("banana") is None


def test_run_calls_media_and_desktop(monkeypatch):
    calls = []
    monkeypatch.setattr(commands.media, "do", lambda action, value=None: calls.append((action, value)) or "ok")
    assert commands.run({"action": "volume_set", "value": 40}) == "ok" and calls == [("volume_set", 40)]
    from assistant import desktop
    monkeypatch.setattr(desktop, "play_music", lambda q, s: f"playing {q} on {s}")
    assert commands.run({"action": "play", "query": "x", "service": "youtube"}) == "playing x on youtube"


@pytest.mark.parametrize("text,what", [
    ("lock my pc", "lock"), ("lock", "lock"), ("Lock the screen.", "lock"), ("lock it", "lock"),
    ("press windows and l", "lock"), ("win l", "lock"),
    ("lock my pc, press windows and l , don't shut down", "lock"),
    ("lock the laptop and shut down the pc", "lock"),
    ("shut down my pc", "shutdown"), ("turn off the laptop", "shutdown"), ("shutdown the pc", "shutdown"),
    ("power off the computer", "shutdown"),
    ("restart my pc", "restart"), ("reboot", "restart"), ("restart the computer", "restart"),
    ("put my pc to sleep", "sleep"), ("sleep the laptop", "sleep"), ("hibernate", "sleep"),
    ("sign out", "signout"), ("log off", "signout"),
    ("cancel shutdown", "cancel"), ("cancel the restart", "cancel"), ("abort the shutdown", "cancel"),
    ("Jarvis, cancel shutdown please", "cancel"),
])
def test_power_phrases(text, what):
    assert parse(text) == {"action": "power", "what": what}


@pytest.mark.parametrize("text", [
    "don't shut down", "do not shut down my pc", "never restart the pc", "restart the song", "restart", "go to sleep",
    "shut down", "shut down jarvis", "log out of youtube", "open lock screen settings", "play lock me up",
])
def test_not_power_phrases(text):
    cmd = parse(text)
    assert cmd is None or cmd["action"] != "power"


def test_run_power_calls_desktop(monkeypatch):
    from assistant import desktop
    monkeypatch.setattr(desktop, "power", lambda what: f"did {what}")     # never lock or shut down the real PC
    assert commands.run({"action": "power", "what": "lock"}) == "did lock"


def test_on_my_laptop_is_not_part_of_the_song_or_app():
    assert parse("play believer on my laptop")["query"] == "believer"
    assert parse("play believer on youtube music on my pc") == {"action": "play", "query": "believer", "service": "youtube_music"}
    assert parse("open chrome on the laptop") == {"action": "open_app", "name": "chrome"}


@pytest.mark.parametrize("text,action", [
    ("what time is it", "time"), ("what's the time", "time"), ("battery", "battery"), ("how much battery is left", "battery"),
    ("take a screenshot", "screenshot"), ("screenshot", "screenshot"),
])
def test_small_fact_commands(text, action):
    assert parse(text) == {"action": action}


def test_run_small_facts(monkeypatch, tmp_path):
    from assistant import desktop, tui
    monkeypatch.setattr(desktop, "screenshot", lambda folder: f"shot in {folder}")      # no real screen grab
    monkeypatch.setattr(tui, "default_folder", lambda: tmp_path)
    assert commands.run({"action": "screenshot"}) == f"shot in {tmp_path}"
    assert commands.run({"action": "time"}).startswith("It's ")
    monkeypatch.setattr(desktop, "battery", lambda: "Battery is at 80%, charging.")
    assert commands.run({"action": "battery"}) == "Battery is at 80%, charging."


def test_press_a_key_by_voice():
    cases = {"press d": "d", "Press the letter D.": "d", "hit enter": "enter", "press control shift t": "ctrl+shift+t",
             "press ctrl plus s": "ctrl+s", "press the space bar": "space", "press alt tab": "alt+tab", "press f5": "f5"}
    for said, keys in cases.items():
        assert commands.parse(said) == {"action": "press", "keys": keys}, said
    assert commands.parse("press the play button on the website") is None      # not keys: the model handles it


def test_two_quick_commands_joined_by_and_run_both():
    got = commands.parse("Play next song and open the Downloads folder.")
    assert got == {"action": "steps", "steps": [{"action": "next"}, {"action": "open_folder", "path": "downloads"}]}
    assert commands.parse("play tom and jerry")["action"] == "play"              # a name with "and" stays one song
    assert commands.parse("pause the music and tell me a joke") is None          # a part the quick path cannot do: the model


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))      # last_song.txt must not land in the real ~/.forge


def test_play_with_no_song_named_plays_the_last_one(monkeypatch):
    from assistant import desktop
    played = []
    monkeypatch.setattr(desktop, "play_music", lambda q, s="youtube_music": played.append(q) or "ok")
    assert parse("play songs for me")["query"] == "songs"
    commands.run({"action": "play", "query": "songs"})
    commands.run({"action": "play", "query": "kesariya"})
    commands.run({"action": "play", "query": "some music"})
    assert played == [commands.DEFAULT_SONG, "kesariya", "kesariya"]


def test_play_key_that_reached_no_player_starts_a_song(monkeypatch):
    from assistant import desktop
    monkeypatch.setattr(commands.media, "do", lambda action, value=None: "Playing.")
    monkeypatch.setattr(desktop, "play_music", lambda q, s="youtube_music": f"playing {q}")
    monkeypatch.setattr(commands.media, "audio_active", lambda seconds=0.6: False)
    assert parse("Play music for me.") == {"action": "resume"}
    assert commands.run({"action": "resume"}) == f"playing {commands.DEFAULT_SONG}"
    monkeypatch.setattr(commands.media, "audio_active", lambda seconds=0.6: True)
    assert commands.run({"action": "resume"}) == "Playing."


@pytest.mark.parametrize("text,mode,query", [
    ("video mode", "Video", ""), ("switch to audio", "Song", ""), ("Switch to video mode.", "Video", ""),
    ("play the song version", "Song", ""), ("show me the video", "Video", ""),
    ("play kesariya video version", "Video", "kesariya"), ("play the video version of mann mera", "Video", "mann mera"),
])
def test_song_or_video_mode(text, mode, query):
    assert parse(text) == {"action": "music_mode", "mode": mode, "query": query}


def test_song_titles_with_video_or_music_in_them_still_play():
    assert parse("play video games")["action"] == "play"
    assert parse("play some video songs")["action"] == "play"


def test_mode_switch_falls_back_to_playing_that_version(monkeypatch):
    from assistant import desktop
    monkeypatch.setattr(desktop, "music_switch", lambda mode: "NOSWITCH")
    monkeypatch.setattr(desktop, "play_music", lambda q, s="youtube_music": f"playing {q}")
    commands.save_last_song("mann mera")
    assert commands.run({"action": "music_mode", "mode": "Video", "query": ""}) == "playing mann mera official video"
    monkeypatch.setattr(desktop, "music_switch", lambda mode: "DONE")
    assert commands.run({"action": "music_mode", "mode": "Song", "query": ""}) == "Song mode."


@pytest.mark.parametrize("text,mode", [("Click the song button.", "Song"), ("press the video button", "Video"), ("tap on song", "Song")])
def test_clicking_the_song_or_video_button(text, mode):
    assert parse(text) == {"action": "music_mode", "mode": mode, "query": ""}
    assert parse("press d") == {"action": "press", "keys": "d"}


def test_close_app_and_a_misheard_close():
    assert commands.parse("close PowerPoint") == {"action": "close_app", "name": "powerpoint"}
    assert commands.parse("Puris PowerPoint.") == {"action": "close_app", "name": "powerpoint"}
    assert commands.parse("paris hilton") is None or commands.parse("paris hilton")["action"] != "close_app"
    assert commands.parse("close jarvis") is None or commands.parse("close jarvis")["action"] != "close_app"


def test_open_a_web_address():
    assert commands.parse("open youtube.com") == {"action": "open_url", "url": "youtube.com"}
    assert commands.parse("Jarvis, go to github.com/manian1909.") == {"action": "open_url", "url": "github.com/manian1909"}
    assert commands.parse("open notepad")["action"] == "open_app"
