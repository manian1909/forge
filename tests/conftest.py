import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import tools


@pytest.fixture(autouse=True)
def _own_sandbox_roots():
    """Each sandboxed Toolbox adds its folder to a process-wide set; keep one test's folders out of the next test."""
    saved = set(tools._JAIL_ROOTS)
    yield
    tools._JAIL_ROOTS.clear()
    tools._JAIL_ROOTS.update(saved)


@pytest.fixture(autouse=True)
def _own_vocab(tmp_path, monkeypatch):
    """Songs and names the tests play or message must not land in the owner's real ~/.forge/vocab.json."""
    from assistant import vocab
    monkeypatch.setattr(vocab, "_path", lambda: tmp_path / "vocab.json")


@pytest.fixture(autouse=True)
def _own_routines(tmp_path, monkeypatch):
    from assistant import pc, routines
    monkeypatch.setattr(routines, "_file", lambda: tmp_path / "routines.json")
    monkeypatch.setattr(pc, "_index_file", lambda: tmp_path / "file_index.json")


@pytest.fixture(autouse=True)
def _own_failures(tmp_path, monkeypatch):
    from assistant import failures
    monkeypatch.setattr(failures, "path", lambda: tmp_path / "failures.jsonl")


@pytest.fixture(autouse=True)
def _own_memory_and_config(tmp_path, monkeypatch):
    from assistant import daily, memory, tui
    monkeypatch.setattr(memory, "_file", lambda: tmp_path / "memory.json")
    monkeypatch.setattr(daily, "_file", lambda: tmp_path / "daily.json")
    monkeypatch.setattr(tui, "config_path", lambda: tmp_path / "config.json")
