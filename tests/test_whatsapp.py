"""WhatsApp: every message is approved by the user, whatever the mode, and never sent from an unattended job."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import whatsapp  # noqa: E402
from assistant.agent import Agent  # noqa: E402
from assistant.tools import Toolbox, always_ask, needs_confirmation  # noqa: E402

SEND = {"action": "send", "to": "Mom", "text": "hi"}


def test_only_sending_asks():
    assert always_ask("whatsapp", SEND) and needs_confirmation("whatsapp", SEND)
    assert not needs_confirmation("whatsapp", {"action": "chats"}) and not always_ask("run_shell", {})


def test_auto_mode_and_always_do_not_skip_the_question(monkeypatch):
    from assistant.tui import Jarvis
    ui = Jarvis.__new__(Jarvis)
    ui.mode, ui.always = "auto", {"whatsapp"}
    assert not ui.auto_runs("whatsapp", SEND) and ui.auto_runs("whatsapp", {"action": "read", "chat": "Mom"})


def test_an_unattended_agent_never_sends(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(whatsapp, "run", lambda *a: sent.append(a) or "Sent")
    replies = iter([{"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {
        "name": "whatsapp", "arguments": '{"action": "send", "to": "Mom", "text": "hi"}'}}]},
                    {"role": "assistant", "content": "ok"}])

    class LLM:
        def chat(self, messages, tools=None, on_token=None, **kw):
            return next(replies), {"tokens": 1, "tokens_per_sec": 1.0, "time_to_first_token": 0.0}

    agent = Agent(LLM(), Toolbox(tmp_path), confirm=None)
    agent.run("text mom hi")
    assert not sent and any("nobody is asking them" in str(m.get("content")) for m in agent.messages)


def test_chat_rows_and_names():
    assert whatsapp.format_chat_row(["Mom", "10:32", "see you", "2"]) == "Mom (10:32): see you  [2 unread]"
    assert whatsapp.format_chat_row(["Work", "Yesterday", "ok"]) == "Work (Yesterday): ok"
    assert whatsapp.same_name(" mom  ", "Mom") and not whatsapp.same_name("Mom's friend", "Mom")
