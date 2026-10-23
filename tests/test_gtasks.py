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
