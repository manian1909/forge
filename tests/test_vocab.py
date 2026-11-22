"""Voice vocabulary: hotwords, fixing what was heard, learning from a retyped command."""
from assistant import vocab


def test_misheard_app_name_is_fixed():
    assert vocab.correct("open snipping tule") == "open Snipping Tool"
    assert vocab.correct("open notpad") == "open Notepad"
    assert vocab.correct("what is the time") == "what is the time"


def test_played_song_is_remembered_and_fixed():
    vocab.remember("Kesariya")
    assert "Kesariya" in vocab.hotwords()
    assert vocab.correct("play kasariya") == "play Kesariya"


def test_retyped_command_teaches_a_fix():
    assert vocab.learn("play pass ori", "play pasoori") == {"pass ori": "pasoori"}
    assert vocab.correct("play pass ori on youtube").lower() == "play pasoori on youtube"
    assert vocab.learn("what's the weather", "open my downloads folder") == {}
