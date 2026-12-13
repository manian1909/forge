import json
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


# ---------------------------------------------------------------- step 5: requests become jobs, answers go back
from assistant import tasks  # noqa: E402

ROBOT = "\U0001F916"


def chat(tmp_path, monkeypatch, *texts, baseline=True):
    """Run one pass over a chat that holds these messages (newest last). Returns (say lines, rows)."""
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    from assistant import desktop, voice
    monkeypatch.setattr(desktop, "power", lambda what: "Locked the PC.")           # never lock the real PC
    monkeypatch.setattr(voice, "running_pid", lambda: None)
    if baseline:
        wa_inbox.mark_seen([])
    rows = wa_inbox.parse_rows([row(t, id=f"true_{i}") for i, t in enumerate(texts)], NOW)
    said = []
    tasks.sync_whatsapp(said.append, rows)
    return said, rows


def outbox(tmp_path):
    import json
    return [json.loads(p.read_text(encoding="utf-8")) for p in wa_inbox.pending()]


def test_the_first_pass_runs_nothing(tmp_path, monkeypatch):
    said, _ = chat(tmp_path, monkeypatch, "jarvis lock my pc", "jarvis what is 2+2", baseline=False)
    assert tasks.all_tasks() == [] and outbox(tmp_path) == [] and wa_inbox.load_seen() == ["true_0", "true_1"]


def test_a_request_is_queued_once_and_the_chat_is_told(tmp_path, monkeypatch):
    chat(tmp_path, monkeypatch, "jarvis what is the capital of france")
    [task] = tasks.all_tasks()
    assert task["prompt"] == "what is the capital of france" and task["wa"] == {"msg_id": "true_0"} and task["status"] == "queued"
    assert [m["text"] for m in outbox(tmp_path)] == [f"{ROBOT} Queued as job 1: what is the capital of france"]
    rows = wa_inbox.parse_rows([row("jarvis what is the capital of france", id="true_0")], NOW)
    tasks.sync_whatsapp(lambda m: None, rows)                       # the same message again
    assert len(tasks.all_tasks()) == 1 and len(outbox(tmp_path)) == 1


def test_a_finished_job_is_answered_in_the_chat_once(tmp_path, monkeypatch):
    chat(tmp_path, monkeypatch, "jarvis what is 2+2")
    [task] = tasks.all_tasks()
    task.update(status="done", answer="4")
    tasks.save(task)
    tasks.sync_whatsapp(lambda m: None, [])
    tasks.sync_whatsapp(lambda m: None, [])
    texts = [m["text"] for m in outbox(tmp_path)]
    assert texts == [f"{ROBOT} Queued as job 1: what is 2+2", f"{ROBOT} " + "✅ what is 2+2\n\n4"] and tasks.all_tasks()[0]["delivered"]


def test_a_quick_command_runs_with_no_model_and_is_answered(tmp_path, monkeypatch):
    chat(tmp_path, monkeypatch, "jarvis lock my pc")
    [task] = tasks.all_tasks()
    assert task["status"] == "done" and task["answer"] == "Locked the PC." and task["delivered"]
    assert [m["text"] for m in outbox(tmp_path)] == [f"{ROBOT} " + "✅ lock my pc\n\nLocked the PC."]       # no 'queued' line


def test_our_own_replies_and_old_requests_do_not_run(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    wa_inbox.mark_seen([])
    old = row("jarvis lock my pc", id="true_9", when="[05:10, 25/10/2026] Me:")
    mine = row(f"{ROBOT} Queued as job 3: jarvis lock my pc", id="true_8")
    tasks.sync_whatsapp(lambda m: None, wa_inbox.parse_rows([old, mine], NOW))
    assert tasks.all_tasks() == [] and "over 6 hours ago" in outbox(tmp_path)[0]["text"] and len(outbox(tmp_path)) == 1
    assert wa_inbox.load_seen() == ["true_9", "true_8"]


def test_a_long_answer_is_cut_and_sent_whole_as_a_file(tmp_path, monkeypatch):
    results = tmp_path / "results"
    task = {"id": "t1", "prompt": "write an essay", "status": "done", "answer": "x" * 5000, "messages": []}
    text, files = tasks.wa_reply(task, [results])
    assert len(text) < 3700 and "full answer is attached" in text and files[0].read_text(encoding="utf-8") == "x" * 5000


def test_a_failed_job_and_a_missing_file_are_said_plainly(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "forge"))
    task = {"id": "t2", "prompt": "make an excel and send me the file", "status": "failed", "answer": "No tool was used.", "messages": []}
    text, files = tasks.wa_reply(task, [])
    assert text.startswith("❌ make an excel") and "No file was found to send." in text and files == []


# ---------------------------------------------------------------- step 6: approvals in the chat
def answer_later(tmp_path, monkeypatch, reply, when=None, wait=600):
    """ask_approval, with `reply` arriving in the chat on its second wait (stamped with this minute unless `when` says)."""
    import time
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    wa_inbox.mark_seen([])
    waits = []

    def sleep(s):
        waits.append(s)
        if len(waits) == 2:
            stamp = when or time.strftime("[%H:%M, %d/%m/%Y] Me:")        # taken now: after the question was asked
            rows = wa_inbox.parse_rows([{"id": "true_r", "text": reply, "when": stamp}], NOW)
            tasks.sync_whatsapp(lambda m: None, rows)
    ok = wa_inbox.ask_approval("send on WhatsApp to: x", "to: x\n\nhi", wait=wait, sleep=sleep)
    return ok, waits


def test_a_yes_in_the_chat_approves_and_a_no_refuses(tmp_path, monkeypatch):
    ok, waits = answer_later(tmp_path, monkeypatch, "jarvis yes")
    assert ok and len(waits) == 2 and not wa_inbox.approval_path().exists() and tasks.all_tasks() == []
    asked = outbox(tmp_path)[0]["text"]
    assert asked.startswith(f"{ROBOT} Jarvis asks: send on WhatsApp") and "jarvis yes  or  jarvis no" in asked
    assert not answer_later(tmp_path / "b", monkeypatch, 'Jarvis "no"')[0]


def test_no_answer_means_no_and_a_stray_reply_is_not_a_job(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    assert not wa_inbox.ask_approval("send", "to: x", wait=0, sleep=lambda s: None)
    wa_inbox.mark_seen([])
    stray = wa_inbox.parse_rows([row("jarvis yes", id="true_s")], NOW)
    tasks.sync_whatsapp(lambda m: None, stray)
    assert tasks.all_tasks() == [] and not wa_inbox.take_reply("yes")


def test_a_yes_sent_before_the_question_does_not_count(tmp_path, monkeypatch):
    ok, _ = answer_later(tmp_path, monkeypatch, "jarvis yes", when="[00:01, 25/10/2020] Me:", wait=0.3)
    assert not ok                                           # the 2020 'yes' is older than the question: the wait ran out unanswered


def test_a_whatsapp_job_asks_in_the_chat_and_a_refusal_is_final(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    asked = []
    monkeypatch.setattr(wa_inbox, "ask_approval", lambda *a, **k: asked.append(a) or False)
    from assistant import gtasks
    monkeypatch.setattr(gtasks, "ask_approval", lambda *a, **k: asked.append("google") or True)
    confirm = tasks.phone_confirm(None, lambda m: None, wa=True)
    send = {"action": "send", "to": "9000000001", "text": "hi"}
    assert not confirm("whatsapp", send) and not confirm("whatsapp", send) and len(asked) == 1 and asked[0] != "google"


# ---------------------------------------------------------------- step 7: the poller
import time as _time  # noqa: E402


class FakePage:
    def __init__(self):
        self.raw = []

    def evaluate(self, js, arg):
        return list(self.raw)


class FakeBrowser:
    made = []

    def __init__(self, number, page=None):
        self.number, self.page, self.opened, self.closed = number, page or FakePage(), _time.time(), False
        FakeBrowser.made.append(self)

    def close(self):
        self.closed = True


def poller(tmp_path, monkeypatch, page=None, **kw):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    from assistant import desktop, voice
    monkeypatch.setattr(desktop, "power", lambda what: "Locked the PC.")
    monkeypatch.setattr(voice, "running_pid", lambda: None)
    sent, said = [], []
    monkeypatch.setattr(whatsapp, "send_here", lambda pg, text, files=(), name=None: sent.append((text, list(files))) or "Sent the message to Me.")
    FakeBrowser.made = []
    page = page or FakePage()
    p = wa_inbox.Poller("9000000002", said.append, make_browser=lambda n: FakeBrowser(n, page), sleep=lambda s: None,
                        free_mb=kw.pop("free_mb", lambda: 8000), **kw)
    return p, page, sent, said


def stamp():
    return _time.strftime("[%H:%M, %d/%m/%Y] Me:")


def test_one_look_reads_queues_and_answers_and_the_first_look_runs_nothing(tmp_path, monkeypatch):
    p, page, sent, said = poller(tmp_path, monkeypatch)
    page.raw = [["true_old", stamp(), "jarvis lock my pc"]]
    assert p.tick() == "ok" and tasks.all_tasks() == [] and sent == []          # the first look only notes what is there
    page.raw += [["true_new", stamp(), "jarvis lock my pc"], ["true_mine", stamp(), ROBOT + " hello"]]
    assert p.tick() == "ok"
    [task] = tasks.all_tasks()
    assert task["status"] == "done" and task["wa"]["msg_id"] == "true_new" and sent == [(ROBOT + " ✅ lock my pc\n\nLocked the PC.", [])]
    assert wa_inbox.pending() == [] and len(FakeBrowser.made) == 1               # one browser, kept open between looks
    page.raw += [["true_mine2", stamp(), sent[0][0]]]                            # Jarvis's own reply shows up in the chat
    p.tick()
    assert len(tasks.all_tasks()) == 1 and len(sent) == 1


def test_a_failed_send_stays_in_the_outbox_in_order(tmp_path, monkeypatch):
    p, page, sent, said = poller(tmp_path, monkeypatch)
    wa_inbox.mark_seen([])
    first, second = wa_inbox.queue_message("one"), wa_inbox.queue_message("two")
    monkeypatch.setattr(whatsapp, "send_here", lambda *a, **k: "Nothing was confirmed as sent to Me.")
    p.tick()
    assert wa_inbox.pending() == [first, second] and any("will retry" in s for s in said)


def test_the_poller_lets_go_when_another_whatsapp_action_wants_the_browser(tmp_path, monkeypatch):
    p, page, sent, said = poller(tmp_path, monkeypatch)
    wa_inbox.mark_seen([])
    p.tick()
    browser = FakeBrowser.made[0]
    whatsapp.want_path().write_text("1")
    assert p.tick() == "yielded" and browser.closed and p.browser is None
    waits = []

    def sleep(s):
        waits.append(s)
        if len(waits) == 3:
            whatsapp.want_path().unlink()                                      # the caller finished
    p.sleep = sleep
    ticks = []
    p.run(stop=lambda: len(ticks) >= 2 or ticks.append(1))                     # one yielded round, then one real look
    assert len(waits) >= 3 and len(FakeBrowser.made) == 2                      # it waited for the file to go, then reopened


def test_an_error_does_not_stop_the_poller_and_a_lost_login_backs_off_quietly(tmp_path, monkeypatch):
    p, page, sent, said = poller(tmp_path, monkeypatch)
    attempts = []

    def make(n):
        attempts.append(n)
        if len(attempts) == 1:
            raise RuntimeError("chrome crashed")
        if len(attempts) in (2, 3):
            raise whatsapp.NotLoggedIn("not linked")
        return FakeBrowser(n, page)
    p.make_browser = make
    rests = []
    p.rest = rests.append
    wa_inbox.mark_seen([])
    n = []
    p.run(stop=lambda: len(n) >= 4 or n.append(1))
    assert rests == [wa_inbox.WA_EVERY, wa_inbox.LOGIN_BACKOFF, wa_inbox.LOGIN_BACKOFF, wa_inbox.WA_EVERY]
    assert any("chrome crashed" in s for s in said) and sum("not linked" in s for s in said) == 1      # the login problem is said once


def test_low_memory_closes_the_browser_until_there_is_plenty(tmp_path, monkeypatch):
    mb = [8000]
    p, page, sent, said = poller(tmp_path, monkeypatch, free_mb=lambda: mb[0])
    wa_inbox.mark_seen([])
    assert p.tick() == "ok"
    mb[0] = 1000
    assert p.tick() == "ok"                       # the model's governor pauses at 1.2 GB; the inbox keeps listening below that
    mb[0] = 400
    assert p.tick() == "low" and FakeBrowser.made[0].closed
    mb[0] = 700
    assert p.tick() == "low"                                                   # not yet: it needs 900 to come back
    mb[0] = 1000
    assert p.tick() == "ok" and len(FakeBrowser.made) == 2
    assert any("memory is back" in m for m in said)


def test_looks_come_faster_while_a_question_waits(tmp_path, monkeypatch):
    p, *_ = poller(tmp_path, monkeypatch)
    assert p.interval() == wa_inbox.WA_EVERY == 30
    wa_inbox.approval_path().write_text("{}")
    assert p.interval() == wa_inbox.FAST


def test_the_worker_starts_the_poller_only_when_a_number_is_saved(tmp_path, monkeypatch):
    import threading
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    started = []
    monkeypatch.setattr(wa_inbox, "poll_forever", lambda say, number, bases: started.append((number, [str(b) for b in bases])))

    def run_worker(**kw):
        def stop(s):
            raise KeyboardInterrupt
        try:
            tasks.work(lambda: None, None, lambda m: None, results_dir=tmp_path / "results", sleep=stop, google_every=0, **kw)
        except KeyboardInterrupt:
            pass
        for t in threading.enumerate():
            if t is not threading.current_thread():
                t.join(2)
    monkeypatch.delenv("WHATSAPP_NUMBER", raising=False)
    run_worker()
    assert started == []
    monkeypatch.setenv("WHATSAPP_NUMBER", "9000000002")
    run_worker(wa_bases=[tmp_path / "ws"])
    assert started == [("9000000002", [str(tmp_path / "ws"), str(tmp_path / "results")])]
    started.clear()
    tasks.work(lambda: None, None, lambda m: None, once=True, google_every=0)          # a one-off run never polls
    assert started == []


# ---------------------------------------------------------------- the live page (checked on 2026-11-04) and emoji
def test_plain_text_for_matching_ignores_emoji_and_spacing():
    assert whatsapp.plain(ROBOT + " \u2705 lock  my pc") == "lock my pc" and whatsapp.plain(None) == ""


def test_a_robot_message_is_found_in_its_row_even_though_the_row_text_has_no_emoji(monkeypatch):
    """WhatsApp draws the robot as an image, so the sent row reads ' DOM check ...'; this used to look 'pending' for ever."""
    class Page:
        def evaluate(self, js, before):
            return [{"text": "DOM check from jarvis setup, please ignore 5:36 am", "labels": "You:| Read "}]
    monkeypatch.setattr(whatsapp.time, "sleep", lambda s: None)
    wanted = (ROBOT + " DOM check from jarvis setup, please ignore")[:30]
    assert whatsapp.wait_until_sent(Page(), [], [wanted], 5) == "sent"


def test_the_page_script_on_a_page_shaped_like_whatsapp_web():
    from playwright.sync_api import sync_playwright
    html = (Path(__file__).parent / "fixtures" / "whatsapp" / "self_chat.html").read_text(encoding="utf-8")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            page.set_content(html)
            rows = wa_inbox.read_rows(page)
            browser.close()
    except Exception as e:  # noqa: BLE001 - no Chrome here: the mapping is covered by the tests above
        import pytest
        pytest.skip(f"no browser: {type(e).__name__}")
    assert [r["id"] for r in rows] == ["3EB0AAA1", "3EB0AAA2", "3EB0AAA4"]             # the encrypted-notice row has no header or text
    assert rows[0] == {"id": "3EB0AAA1", "when": "[10:32 am, 4/11/2026] Me:", "text": "jarvis lock my pc"}
    assert rows[1]["text"] == ROBOT + " Queued as job 3: lock my pc"                   # the emoji comes back from the image's alt
    assert rows[2]["text"] == "jarvis make an excel\nof five fruits"
    kinds_ = [r["kind"] for r in wa_inbox.parse_rows(rows, datetime(2026, 11, 4, 11, 0))]
    assert kinds_ == ["request", "own", "request"]


# ---------------------------------------------------------------- several steps in one message (found live on 2026-11-04)
MESSY = ("open downloads folder in that open folder zeel and send any 1 image to 9000000002 , after that play mere rashke kamar "
         "and then lock my pc ")


def test_a_request_with_several_steps_goes_to_the_model_not_the_one_command_inside_it(tmp_path, monkeypatch):
    """It used to run only 'lock my pc' (the last step, first) and call the job done."""
    from assistant import commands
    assert commands.parse(MESSY) is None
    assert commands.parse("lock my pc and then play believer") is None and commands.parse("play x, then lock my pc") is None
    assert commands.parse("lock my pc") == {"action": "power", "what": "lock"}
    assert commands.parse("lock my pc, press windows and l , don't shut down") == {"action": "power", "what": "lock"}
    assert commands.parse("play back then")["action"] == "play"                       # a song called 'Back Then' is still a song
    chat(tmp_path, monkeypatch, "jarvis " + MESSY)
    [task] = tasks.all_tasks()
    assert task["status"] == "queued" and task["answer"] == "" and "quick command" not in " ".join(task["log"])
    assert [m["text"] for m in outbox(tmp_path)][0].startswith(f"{ROBOT} Queued as job 1: open downloads folder")


def test_the_steps_note_is_given_for_ordered_requests_only():
    from assistant import skills
    names = lambda text: [s.name for s in skills.match(text, skills.load_skills())]
    assert "steps" in names(MESSY) and "steps" in names("open excel, then make a chart") and "steps" in names("do a and then b")
    assert "steps" not in names("lock my pc") and "steps" not in names("what is 2+2")


def test_a_look_that_hangs_gets_its_browser_killed_once():
    import time
    killed, said = [], []
    p = wa_inbox.Poller("9000000002", said.append, kill=lambda: killed.append(1))
    assert not p.unstick()                                   # idle
    p.busy_since = time.time() - 60
    assert not p.unstick()                                   # a slow look is left alone
    p.busy_since = time.time() - wa_inbox.STUCK_S - 1
    assert p.unstick() and killed == [1] and not p.unstick() and "stuck" in said[0]


def test_a_message_from_someone_else_never_runs():
    rows = wa_inbox.parse_rows([{"id": "false_x", "text": "jarvis shut down my pc", "when": ""}])
    assert rows[0]["kind"] == "ignore"


def _folders(tmp_path, monkeypatch):
    from assistant import desktop
    dl = tmp_path / "dl"
    (dl / "bullet_rgbd" / "sub").mkdir(parents=True)
    for n in ("Ada Guide.pdf", "Report.pdf", "notes.txt", "sub/deep.pdf"):
        (dl / "bullet_rgbd" / n).write_text("x")
    monkeypatch.setattr(desktop, "known_folder", lambda name: dl if name == "downloads" else None)
    sent = []
    monkeypatch.setattr(wa_inbox, "queue_message", lambda note, files: sent.extend(files))
    return dl, sent


def test_a_typo_in_either_folder_name_still_finds_it(tmp_path, monkeypatch):
    dl, _ = _folders(tmp_path, monkeypatch)
    for words in (["downloads", "bullet_rgbd"], ["download", "bullet rgbd"], ["downlods", "bulet_rgbd"], ["bullet-rgbd"]):
        assert wa_inbox.find_folder(words) == dl / "bullet_rgbd", words
    assert wa_inbox.find_folder(["downloads", "nowhere"]) is None


def test_the_model_reads_the_request_and_code_sends_the_files(tmp_path, monkeypatch):
    _, sent = _folders(tmp_path, monkeypatch)
    form = lambda **kw: (lambda prompt: json.dumps({"folders": ["download folder", "bulet_rgbd"], "file_types": ["PDFs"],
                                                    "include_subfolders": False, "for_me": True, **kw}))
    ask = "in download folder , there is a folder bulet_rgbd , please send me all pdfs in that folder"
    assert wa_inbox.send_request(ask)
    assert "Queued" in wa_inbox.send_by_form(ask, form())
    assert [f.name for f in sent] == ["Ada Guide.pdf", "Report.pdf"]
    sent.clear()
    wa_inbox.send_by_form(ask, form(include_subfolders=True))
    assert sorted(f.name for f in sent) == ["Ada Guide.pdf", "Report.pdf", "deep.pdf"]
    assert wa_inbox.send_by_form(ask, form(for_me=False)) is None          # someone else: the tool loop, with a yes
    assert wa_inbox.send_by_form(ask, lambda p: "not json") is None
    assert wa_inbox.send_by_form(ask, form(folders=["downloads", "nowhere"])) is None
