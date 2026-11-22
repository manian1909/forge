"""Jarvis's diary of its own mistakes (training data for the next round)."""
from assistant import failures
from assistant.agent import Agent


class Script:
    """A model that announces instead of acting, then gets it right after the push."""
    model = "fake"

    def __init__(self, replies):
        self.replies = list(replies)

    def chat(self, messages, tools=None, on_token=None, **kw):
        return {"role": "assistant", "content": self.replies.pop(0)}, {}


class NoTools:
    def snapshot(self):
        return {}


def test_a_pushed_turn_is_written_down():
    agent = Agent(Script(["Okay, I'll open notepad for you.", "Opened."]), NoTools(), faithful=False, verify_code=False)
    agent.record_failures = True
    agent.run("open notepad")
    rows = failures.load()
    assert len(rows) == 1 and rows[0]["prompt"] == "open notepad" and rows[0]["reasons"]


def test_a_clean_turn_is_not():
    agent = Agent(Script(["Paris is the capital of France."]), NoTools(), faithful=False, verify_code=False)
    agent.record_failures = True
    agent.run("capital of france?")
    assert failures.load() == []


def test_secrets_are_hidden():
    failures.record("my api_key: sk-123 please use it", ["x"], "", [])
    assert "sk-123" not in failures.load()[0]["prompt"]
