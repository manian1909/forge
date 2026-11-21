import subprocess

from assistant import phone_extras as px
from assistant import tasks
from assistant.tui import load_config


def test_parse():
    assert px.parse("claude fix the bug in chat.py") == ("claude", "fix the bug in chat.py")
    assert px.parse("Ask Claude: what is 2+2") == ("claude", "what is 2+2")
    assert px.parse("switch model to forge3") == ("model", "forge3")
    assert px.parse("use model forge-open") == ("model", "forge-open")
    assert px.parse("change the claude model to opus") == ("claude_model", "opus")
    assert px.parse("which model?") == ("which", None)
    assert px.parse("list models") == ("which", None)
    assert px.parse("play believer") is None
    assert px.parse("write a model of the solar system") is None


def test_switch_model(monkeypatch, tmp_path):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    assert px.switch_model("nope", models=["forge3"]).startswith("Could not")
    assert "forge3" in px.switch_model("forge3:latest", models=["forge3"])
    assert load_config()["model"] == "forge3"


def test_run_claude_passes_request_and_model(monkeypatch, tmp_path):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    monkeypatch.setattr(px.shutil, "which", lambda n: "claude")
    from assistant.tui import save_config
    save_config(claude_model="opus")
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="done it\n", stderr="")
    assert px.run_claude("make a file", runner=runner) == (True, "done it")
    assert seen["cmd"][1:3] == ["-p", "make a file"] and seen["cmd"][-2:] == ["--model", "opus"]
    fail = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")  # noqa: E731
    assert px.run_claude("x", runner=fail) == (False, "Claude failed (exit 1): boom")


def test_claude_request_skips_quick_path_but_runs_in_job(monkeypatch, tmp_path):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("claude summarise my notes")
    assert tasks.try_quick(task, lambda m: None) is False          # never on the poller thread
    monkeypatch.setattr(px, "run_claude", lambda req: (True, f"Claude did: {req}"))
    out = tasks.run_one(task, make_agent=None, hints_for=None, say=lambda m: None, results_dir=tmp_path)
    assert out["status"] == "done" and out["answer"] == "Claude did: summarise my notes"


def test_model_switch_is_a_quick_command(monkeypatch, tmp_path):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    monkeypatch.setattr(px, "local_models", lambda: ["forge3", "forge-open"])
    task = tasks.add("switch model to forge3")
    assert tasks.try_quick(task, lambda m: None) is True
    assert task["status"] == "done" and load_config()["model"] == "forge3"
