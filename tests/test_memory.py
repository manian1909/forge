from assistant import commands, memory
from assistant.agent import Agent


def test_remember_recall_forget():
    assert commands.parse("remember that my exam is on friday")["action"] == "memory"
    assert (commands.parse("remember to call mom at 5 pm") or {}).get("action") != "memory"      # a reminder, not a fact
    assert "remember" in commands.run(commands.parse("remember that my exam is on Friday"))
    commands.run(commands.parse("note: Priya is my sister"))
    assert memory.facts() == ["The boss's exam is on Friday", "Priya is the boss's sister"]
    assert "Priya" in commands.run(commands.parse("what do you remember about me"))
    assert "forgotten" in commands.run(commands.parse("forget that my exam is on friday"))
    assert memory.facts() == ["Priya is the boss's sister"]
    assert commands.parse("forget everything") is None or commands.parse("forget everything")["action"] != "memory"
    commands.run(commands.parse("forget everything you know about me"))
    assert memory.facts() == []


def test_the_model_sees_the_facts_but_they_are_not_stored_in_the_chat():
    memory.run({"op": "remember", "fact": "my exam is on Friday"})
    a = Agent.__new__(Agent)
    a.messages, a.voice = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}], False
    sent = a._voiced()
    assert "exam is on Friday" in sent[0]["content"] and a.messages[0]["content"] == "SYS"
