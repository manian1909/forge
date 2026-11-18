import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "data"))

import generate_jarvis as G  # noqa: E402


def call(name):
    return {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}}]}


def test_a_pushed_reply_is_cut_out_with_its_push():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "play x"},
            {"role": "assistant", "content": "one sec!"}, {"role": "user", "content": "(system note) do it"},
            call("play_music"), {"role": "tool", "tool_call_id": "c1", "content": "Playing x."},
            {"role": "assistant", "content": "on it, enjoy x"}]
    chain = G.clean_chain(msgs)
    assert [m["role"] for m in chain] == ["system", "user", "assistant", "tool", "assistant"]
    rows = G.rows_for({"id": "a", "cat": "play", "prompt": "play x"}, chain, 0)
    assert len(rows) == 2 and rows[0]["completion"]["tool_calls"]
    assert "(system note) If this needs a tool" in rows[0]["prompt_messages"][-1]["content"]
    assert rows[1]["prompt_messages"][-1]["content"].startswith("Playing x.\n\n(system note) If one more tool")


def test_a_page_code_opened_drops_the_case():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}, {"role": "assistant", "content": "found nothing"},
            {"role": "user", "content": "(system note) You only searched ... I opened the first result:\n..."}, {"role": "assistant", "content": "a"}]
    assert G.clean_chain(msgs) is None
