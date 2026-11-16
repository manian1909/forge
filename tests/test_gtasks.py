"""google_tasks: token refresh, request shape and which actions ask first (httpx is faked)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from assistant import gtasks  # noqa: E402
from assistant.tools import needs_confirmation  # noqa: E402


class Resp:
    def __init__(self, data, status=200):
        self.status_code, self._data, self.text, self.content = status, data, str(data), b"x"

    def json(self):
        return self._data


def test_add_refreshes_token_then_posts(monkeypatch):
    sent = {}
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp({"access_token": "tok"}))

    def fake(method, url, headers=None, json=None, **kw):
        sent.update(method=method, url=url, auth=headers["Authorization"], body=json)
        return Resp({"title": json["title"], "id": "abc"})

    monkeypatch.setattr(httpx, "request", fake)
    out = gtasks.run(lambda k: "v", "add", title="buy milk", due="2026-10-30")
    assert sent["auth"] == "Bearer tok" and sent["method"] == "POST" and sent["url"].endswith("/lists/@default/tasks")
    assert sent["body"]["due"] == "2026-10-30T00:00:00.000Z" and "buy milk" in out


def test_missing_credentials_and_confirmation():
    try:
        gtasks.run(lambda k: None, "list")
    except RuntimeError as e:
        assert "GOOGLE_CLIENT_ID" in str(e)
    assert not needs_confirmation("google_tasks", {"action": "list"})
    assert needs_confirmation("google_tasks", {"action": "delete"})


def test_prompt_titles_are_recognised():
    ok = ['jarvis "summarize my day"', "Jarvis 'what is 2+2'", "jarvis: “find a book”", '  JARVIS   "x y"  ']
    assert [gtasks.PROMPT_RE.match(t).group(1) for t in ok] == ["summarize my day", "what is 2+2", "find a book", "x y"]
    for no in ["buy milk", "jarvis said hi", 'tell jarvis "x"', 'jarvis ""']:
        assert not (gtasks.PROMPT_RE.match(no) and gtasks.PROMPT_RE.match(no).group(1).strip())


def test_google_requests_are_queued_once_and_answers_go_back(tmp_path, monkeypatch):
    from assistant import tasks
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    monkeypatch.setattr(gtasks, "has_credentials", lambda k: True)
    monkeypatch.setattr(gtasks, "prompts_waiting", lambda k: [("g1", "@default", "what is 2+2")])
    sent = []
    notes = []
    monkeypatch.setattr(gtasks, "note", lambda k, gt, text: notes.append((gt["id"], text)))
    monkeypatch.setattr(gtasks, "deliver", lambda k, gt, prompt, answer, ok: sent.append((gt["id"], prompt, answer, ok)))
    say = lambda m: None
    tasks.sync_google(say)
    tasks.sync_google(say)                                   # the same Google task is not queued twice
    rows = tasks.all_tasks()
    assert len(rows) == 1 and rows[0]["prompt"] == "what is 2+2" and rows[0]["gtask"]["id"] == "g1" and not sent
    assert notes == [("g1", "queued as job 1")]                  # the phone sees it was picked up, once
    rows[0].update(status="done", answer="4")
    tasks.save(rows[0])
    tasks.sync_google(say)
    tasks.sync_google(say)
    assert sent == [("g1", "what is 2+2", "4", True)]


def test_a_repeating_job_gives_way_to_a_waiting_one(tmp_path, monkeypatch):
    from assistant import tasks
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    regular = tasks.add("loop forever", regular=True)
    one_off = tasks.add("quick question")
    assert tasks.next_task()["id"] == one_off["id"]
    one_off.update(status="done")
    tasks.save(one_off)
    assert tasks.next_task()["id"] == regular["id"]


def phone(tmp_path, monkeypatch, prompt):
    """Queue one phone request with the desktop and the voice service faked; returns the task and what ran."""
    from assistant import commands, desktop, tasks, voice
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    monkeypatch.setattr(gtasks, "has_credentials", lambda k: True)
    monkeypatch.setattr(gtasks, "prompts_waiting", lambda k: [("g1", "@default", prompt)])
    monkeypatch.setattr(gtasks, "deliver", lambda *a: None)
    monkeypatch.setattr(gtasks, "note", lambda *a: None)
    ran = []
    monkeypatch.setattr(desktop, "power", lambda what: ran.append(("power", what)) or "Locked the PC.")      # never lock the real PC
    monkeypatch.setattr(desktop, "play_music", lambda q, s="youtube_music": ran.append(("play", q)) or f"Playing {q}.")
    monkeypatch.setattr(voice, "running_pid", lambda: None)
    monkeypatch.setattr(voice, "start_service", lambda *a: 4242)
    tasks.sync_google(lambda m: None)
    return tasks.all_tasks()[0], ran


def test_a_phone_lock_request_runs_at_once_without_a_model(tmp_path, monkeypatch):
    task, ran = phone(tmp_path, monkeypatch, "lock my pc, press windows and l , don't shut down")
    assert ran == [("power", "lock")] and task["status"] == "done" and task["answer"] == "Locked the PC."


def test_a_phone_play_request_on_my_laptop_plays_the_song(tmp_path, monkeypatch):
    task, ran = phone(tmp_path, monkeypatch, "play believer on my laptop")
    assert ran == [("play", "believer")] and task["status"] == "done"


def test_a_phone_request_for_the_model_stays_queued(tmp_path, monkeypatch):
    task, ran = phone(tmp_path, monkeypatch, "what is the capital of france")
    assert ran == [] and task["status"] == "queued"


def test_phone_listening_and_exit_requests(tmp_path, monkeypatch):
    from assistant import voice
    task, _ = phone(tmp_path, monkeypatch, "start listening")
    assert task["status"] == "done" and "4242" in task["answer"]
    task, _ = phone(tmp_path.joinpath("b"), monkeypatch, "stop listening")
    assert task["answer"] == "Nothing was listening."
    task, _ = phone(tmp_path.joinpath("c"), monkeypatch, "exit")
    assert voice.exit_request_path().exists() and task["status"] == "done"


def test_requests_without_quotes_are_accepted_but_jarvis_own_titles_are_not():
    assert gtasks.request_in("jarvis play believer on my laptop") == "play believer on my laptop"
    assert gtasks.request_in("Jarvis, lock my pc") == "lock my pc"
    assert gtasks.request_in('jarvis "lock my pc"') == "lock my pc"
    assert gtasks.request_in("jarvis yes") == "yes"
    for own in ("Jarvis: lock my pc", "Jarvis failed: lock my pc", "Jarvis asks: send on WhatsApp x", "jarvis", "jarvisx hi", "buy milk"):
        assert gtasks.request_in(own) is None, own


def test_unquoted_phone_requests_are_queued(monkeypatch):
    from assistant import tasks
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp({"access_token": "tok"}))
    monkeypatch.setattr(httpx, "request", lambda method, url, **kw: Resp({"items": [
        {"id": "a", "title": "jarvis play believer"}, {"id": "b", "title": "Jarvis: play believer"}, {"id": "c", "title": "jarvis yes"}]}))
    assert gtasks.prompts_waiting(lambda k: "x") == [("a", "@default", "play believer")]       # the answer and the yes/no reply are not requests
    assert tasks.GOOGLE_EVERY == 20


def test_a_repeating_job_waits_while_the_terminal_chat_is_answering(tmp_path, monkeypatch):
    import os
    from assistant import tasks
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    regular = tasks.add("loop forever", regular=True)
    tasks.chat_busy_path().write_text(str(os.getpid()))
    assert tasks.request_waiting() and tasks.next_task() is None
    tasks.chat_busy_path().write_text("999999999")            # a chat that crashed mid-answer does not block for ever
    assert not tasks.request_waiting() and tasks.next_task()["id"] == regular["id"]
