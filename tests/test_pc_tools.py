"""Routines, file search by topic, and the gating of the new PC tools."""
from assistant import pc, routines
from assistant.tools import tools_for


def names(text):
    return {t["function"]["name"] for t in tools_for(text)}


def test_routine_phrases():
    assert "weather" in routines.expand("Jarvis, good morning!")
    assert routines.expand("good morning, can you open notepad") is None


def test_find_files_by_topic(tmp_path):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "lec7.txt").write_text("Round robin and shortest job first are CPU scheduling algorithms.")
    (tmp_path / "notes" / "lec8.txt").write_text("TCP congestion control uses slow start.")
    out = pc.find_files("cpu scheduling", roots=[tmp_path])
    assert out.splitlines()[0].startswith(str(tmp_path / "notes" / "lec7.txt"))


def test_new_tools_only_when_asked():
    assert "clipboard" in names("summarise what i copied")
    assert "read_screen" in names("what does this error on my screen say")
    assert "find_files" in names("find the pdf about OS scheduling")
    assert not names("open notepad") & {"clipboard", "read_screen", "type_text", "press_keys", "find_files"}


def test_bad_keys_are_refused():
    assert pc.press_keys("ctrl+s; rm").startswith("Error")
