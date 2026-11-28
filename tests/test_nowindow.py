"""Background jarvis must not flash a console window for each command it starts."""

import subprocess
import sys

import pytest

from assistant import nowindow

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows consoles only")


def test_children_get_no_window_only_when_there_is_no_console(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess.Popen, "__init__", lambda self, *a, **k: seen.append(k.get("creationflags", 0)))
    monkeypatch.delattr(subprocess.Popen, "_no_window", raising=False)
    monkeypatch.setattr(nowindow, "has_console", lambda: True)
    assert nowindow.install() is False
    monkeypatch.setattr(nowindow, "has_console", lambda: False)
    assert nowindow.install() is True
    subprocess.Popen(["x"])
    subprocess.Popen(["x"], creationflags=0x00000200)
    subprocess.Popen(["x"], creationflags=nowindow.CREATE_NEW_CONSOLE)
    assert seen == [nowindow.CREATE_NO_WINDOW, 0x00000200 | nowindow.CREATE_NO_WINDOW, nowindow.CREATE_NEW_CONSOLE]
