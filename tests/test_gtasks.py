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
    monkeypatch.setattr(gtasks, "deliver", lambda k, gt, prompt, answer, ok: sent.append((gt["id"], prompt, answer, ok)))
    say = lambda m: None
    tasks.sync_google(say)
    tasks.sync_google(say)                                   # the same Google task is not queued twice
    rows = tasks.all_tasks()
    assert len(rows) == 1 and rows[0]["prompt"] == "what is 2+2" and rows[0]["gtask"]["id"] == "g1" and not sent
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
