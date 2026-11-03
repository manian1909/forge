"""Phone requests over WhatsApp: the self chat is read every 30 s, requests become jobs, answers go back in the chat."""

import sys
import types
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import whatsapp  # noqa: E402


def fake_playwright(monkeypatch):
    @contextmanager
    def sync_playwright():
        yield object()
    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = sync_playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", mod)


class Ctx:
    def close(self):
        pass


def test_the_want_file_exists_only_while_a_session_works(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    fake_playwright(monkeypatch)
    monkeypatch.setattr(whatsapp, "_open", lambda p, headless: (Ctx(), object()))
    monkeypatch.setattr(whatsapp, "_logged_in", lambda page, s: True)
    monkeypatch.setattr(whatsapp, "dismiss_popups", lambda page: None)
    monkeypatch.setattr(whatsapp.time, "sleep", lambda s: None)
    seen = []
    assert whatsapp.session(lambda page: seen.append(whatsapp.someone_wants_it()) or "ok") == "ok"
    assert seen == [True] and not whatsapp.someone_wants_it()

    def boom(page):
        raise RuntimeError("page changed")
    try:
        whatsapp.session(boom)
    except RuntimeError:
        pass
    assert not whatsapp.want_path().exists()                 # removed even when the work failed


def test_a_want_file_from_a_crashed_caller_goes_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    whatsapp.want_path().write_text("1")
    assert whatsapp.someone_wants_it()
    assert not whatsapp.someone_wants_it(stale=-1) and not whatsapp.want_path().exists()


def test_send_still_checks_the_chat_then_sends_into_it(monkeypatch):
    calls = []
    monkeypatch.setattr(whatsapp, "open_chat", lambda page, to: "Mom")
    monkeypatch.setattr(whatsapp, "send_here", lambda page, text, files, name: calls.append((text, name)) or "done")
    assert whatsapp.send(None, "Mom", "hi") == "done" and calls == [("hi", "Mom")]
    try:
        whatsapp.send(None, "Dad", "hi")
    except LookupError:
        calls.append("refused")
    assert calls[-1] == "refused"                            # a chat with another name is never sent into
