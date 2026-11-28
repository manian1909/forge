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


def test_a_retyped_correction_skips_jarvis_punctuation_and_names_inside_songs(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    from assistant import vocab
    vocab.remember("mere rashke qamar")
    vocab.remember("manmira")
    assert vocab.learn("Play Mere.", "jarvis play mann mera") == {}           # "mere" is part of a song you play
    assert vocab.learn("Play Manmira.", "Jarvis, play mann mera") == {"manmira": "mann mera"}
    assert vocab.correct("play manmira") == "play mann mera"
    assert vocab.correct("play mere rashke qamar") == "play mere rashke qamar"
    assert "manmira" not in vocab.load()["names"]
