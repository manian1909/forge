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


# ---------------------------------------------------------------- step 3: the pure parts
from datetime import datetime  # noqa: E402

from assistant import wa_inbox  # noqa: E402

NOW = datetime(2026, 10, 25, 12, 0)


def row(text, id="true_1", when="[11:30, 25/10/2026] Me:"):
    return {"id": id, "text": text, "when": when}


def kinds(*texts, now=NOW):
    return [r["kind"] for r in wa_inbox.parse_rows([row(t, id=f"true_{i}") for i, t in enumerate(texts)], now)]


def test_only_jarvis_messages_are_requests():
    assert kinds('jarvis "what is 2+2"', "jarvis play believer", "Jarvis, lock my pc") == ["request"] * 3
    assert kinds("\U0001F916 Queued as job 4: jarvis lock", "Jarvis: answer", "Jarvis failed: x", "Jarvis asks: send",
                 "hello there", "") == ["own", "ignore", "ignore", "ignore", "ignore", "ignore"]


def test_jarvis_yes_is_a_reply_not_a_request():
    assert kinds("jarvis yes", 'Jarvis "no"', "jarvis yes send the pdfs to mom") == ["reply", "reply", "request"]
    rows = wa_inbox.parse_rows([row('jarvis "play x"')], NOW)
    assert rows[0]["prompt"] == "play x"


def test_a_request_over_six_hours_old_is_stale_and_gets_a_skip_message():
    old = row("jarvis lock my pc", when="[05:10, 25/10/2026] Me:")
    new = row("jarvis lock my pc", when="[07:00, 25/10/2026] Me:")
    odd = row("jarvis lock my pc", when="no time here")
    got = wa_inbox.parse_rows([old, new, odd], NOW)
    assert [r["kind"] for r in got] == ["stale", "request", "request"]       # an unreadable time counts as new
    msg = wa_inbox.skip_message(got[0])
    assert msg.startswith("\U0001F916") and "lock my pc" in msg and "05:10, 25/10/2026" in msg and "6 hours" in msg


def test_when_reads_both_clocks_and_date_orders():
    assert wa_inbox.when_of("[10:32, 25/10/2026] Me:") == datetime(2026, 10, 25, 10, 32)
    assert wa_inbox.when_of("[10:32 pm, 25/10/2026] Me:") == datetime(2026, 10, 25, 22, 32)
    assert wa_inbox.when_of("[12:05 am, 10/25/2026] Me:") == datetime(2026, 10, 25, 0, 5)
    assert wa_inbox.when_of("") is None and wa_inbox.when_of("[99:99, 1/1/2026]") is None


def test_the_first_run_has_no_seen_file_and_ids_are_kept_once(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    assert wa_inbox.load_seen() is None                      # None means: baseline, run nothing
    wa_inbox.mark_seen(["a", "b"])
    wa_inbox.mark_seen(["b", "c"])
    assert wa_inbox.load_seen() == ["a", "b", "c"]
    wa_inbox.mark_seen([f"x{i}" for i in range(2500)])
    seen = wa_inbox.load_seen()
    assert len(seen) == wa_inbox.SEEN_KEEP and seen[-1] == "x2499" and "a" not in seen


def test_the_outbox_sends_oldest_first_and_gives_up_after_five_tries(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    first = wa_inbox.queue_message("one")
    second = wa_inbox.queue_message("\U0001F916 two")
    assert wa_inbox.pending() == [first, second]
    assert first.read_text(encoding="utf-8").count("\U0001F916 one") == 1      # always starts with the robot
    for _ in range(4):
        assert not wa_inbox.failed_attempt(first, "chrome closed")
    assert wa_inbox.failed_attempt(first, "chrome closed")
    assert wa_inbox.pending() == [second] and (tmp_path / "wa_outbox" / "failed" / first.name).exists()


def make_task(prompt, tmp_path, answer="", **extra):
    return {"prompt": prompt, "answer": answer, "messages": [], **extra}


def test_files_go_only_when_asked_for_and_never_secrets(tmp_path, monkeypatch):
    forge = tmp_path / "forge"
    forge.mkdir()
    monkeypatch.setenv("FORGE_HOME", str(forge))
    work = tmp_path / "work"
    work.mkdir()
    (work / "fruits.xlsx").write_text("x")
    (work / "notes.pdf").write_text("x")
    (work / "my_api_token.txt").write_text("x")
    (forge / "keys.json").write_text("{}")
    call = {"function": {"name": "write_file", "arguments": '{"path": "fruits.xlsx", "content": "x"}'}}
    task = make_task("make an excel of 5 fruits and send me the file", tmp_path,
                     answer=f"Saved {work / 'notes.pdf'}, {work / 'my_api_token.txt'} and {forge / 'keys.json'}.",
                     messages=[{"role": "assistant", "tool_calls": [call]}])
    files, left_out = wa_inbox.pick_files(task, bases=[work])
    assert sorted(f.name for f in files) == ["fruits.xlsx", "notes.pdf"] and left_out == 2
    assert wa_inbox.pick_files({**task, "prompt": "what is 2+2"}, bases=[work]) == ([], 0)
    assert wa_inbox.pick_files({"prompt": "send me the file", "answer": "nothing", "messages": []}) == ([], 0)


# ---------------------------------------------------------------- step 4: reading the page
def test_raw_page_rows_become_message_dicts_and_media_is_dropped():
    raw = [["true_AAA", "[10:32, 25/10/2026] Me: ", " jarvis lock my pc "], ["true_BBB", "", ""], ["", "x", "no id"],
           ["false_CCC", None, "hello"]]
    assert wa_inbox.rows_from_raw(raw) == [{"id": "true_AAA", "when": "[10:32, 25/10/2026] Me:", "text": "jarvis lock my pc"},
                                           {"id": "false_CCC", "when": "", "text": "hello"}]


def test_read_rows_asks_the_page_with_the_selectors():
    class Page:
        def evaluate(self, js, arg):
            self.arg = arg
            return [["true_1", "[1:00, 1/1/2026] Me:", "jarvis hi"]]
    page = Page()
    assert wa_inbox.read_rows(page, 5)[0]["text"] == "jarvis hi" and page.arg == [5, wa_inbox.SELECTORS]


def test_the_page_script_keeps_its_newline_escape():
    assert "join('" + chr(92) + "n')" in wa_inbox.READ_ROWS_JS         # a real newline inside a JS string is a syntax error
