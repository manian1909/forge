"""Writing outside the jarvis folder: the first file in a folder asks for a yes, then the folder stays open, and a .bat
run in the sandbox can use (and add) files there."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import tasks, tools  # noqa: E402
from assistant.agent import Agent  # noqa: E402
from assistant.tools import Toolbox, always_ask, new_write_folder, unsafe_folder  # noqa: E402
from test_agent import Script, call, say  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "forge"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))     # pytest's temp folder lives under the real one
    jail_root = tmp_path / "jarvis"
    outside = tmp_path / "Desktop" / "test"
    return Toolbox(jail_root, sandbox=jail_root), outside


def test_only_absolute_paths_outside_open_folders_ask(home):
    tb, outside = home
    assert new_write_folder("write_file", {"path": "notes.txt"}) is None
    assert new_write_folder("write_file", {"path": str(tb.sandbox / "a.txt")}) is None
    assert new_write_folder("write_file", {"path": str(outside / "a.txt")}) == Path(tools._real(outside))
    assert always_ask("write_file", {"path": str(outside / "a.txt")})
    assert not always_ask("run_shell", {"command": "dir"})


def test_system_folders_and_whole_drives_are_never_offered():
    for bad in ("C:/", Path.home(), Path.home() / "AppData" / "Roaming" / "x", Path.home() / ".forge"):
        assert unsafe_folder(bad), bad
        assert new_write_folder("write_file", {"path": str(Path(bad) / "f.txt")}) is None
    assert not unsafe_folder(Path.home() / "Desktop" / "test")


def test_yes_opens_the_folder_for_good_and_no_writes_nothing(home, monkeypatch):
    tb, outside = home
    monkeypatch.setattr("assistant.jail.available", lambda: False)     # no icacls here; the label itself is tested below
    target = str(outside / "notes.txt")
    asked = []
    no = Agent(Script(call("write_file", path=target, content="hi"), say("ok")), tb, confirm=lambda n, a: asked.append(n) or False)
    no.run("make notes.txt on my desktop")
    assert asked == ["write_file"] and not Path(target).exists()

    yes = Agent(Script(call("write_file", path=target, content="hi"), say("ok")), tb, confirm=lambda n, a: True)
    yes.run("make notes.txt on my desktop")
    assert Path(target).read_text() == "hi"
    assert json.loads(tools.write_folders_path().read_text()) == [str(tools._real(outside))]
    assert not always_ask("write_file", {"path": str(outside / "second.txt")})     # no second question


def test_phone_question_names_the_folder(home, monkeypatch):
    tb, outside = home
    seen = {}
    monkeypatch.setattr("assistant.wa_inbox.ask_approval", lambda s, d: seen.update(s=s, d=d) or True)
    confirm = tasks.phone_confirm(lambda n, a: True, lambda m: None, wa=True)
    assert confirm("write_file", {"path": str(outside / "n.txt"), "content": "x"})
    assert str(tools._real(outside)) in seen["s"] and "n.txt" in seen["d"]


@pytest.mark.skipif(sys.platform != "win32", reason="the sandbox is Windows-only")
def test_a_sandboxed_bat_reads_the_file_and_writes_next_to_it(home):
    tb, outside = home
    tools.allow_folder(outside)                         # labels it like a yes would
    (outside / "notes.txt").write_text("hello from jarvis\n")
    (outside / "run.bat").write_text('@echo off\r\ntype "%~1"\r\ntype "%~1" > "%~dp1copy.txt"\r\n')
    out = tb.run_shell(f'& "{outside / "run.bat"}" "{outside / "notes.txt"}"')
    assert "hello from jarvis" in out
    assert (outside / "copy.txt").read_text().strip() == "hello from jarvis"
    still_closed = Path(tempfile.mkdtemp())
    tb.run_shell(f'Set-Content -Path "{still_closed / "x.txt"}" -Value no')
    assert not (still_closed / "x.txt").exists()
