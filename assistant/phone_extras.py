"""Two phone (and /bg) requests that skip the local model:

    jarvis claude <request>            the request goes to Claude Code on this PC as it is, and its answer comes back
    jarvis switch model to forge3      the local model jarvis uses from now on (also: "which model", "list models")
    jarvis switch claude model to opus the model the claude requests above use
"""

import re
import shutil
import subprocess
from pathlib import Path

import httpx

CLAUDE_RE = re.compile(r"^\s*(?:ask\s+|use\s+)?claude\b(?!\s+model)[\s,:-]*(?P<req>\S.*)$", re.I | re.S)
MODEL_RE = re.compile(r"^\s*(?:(?:switch|change|set)\s+(?:the\s+)?(?P<c1>claude\s+)?model\s+(?:to\s+)?|use\s+(?:the\s+)?(?P<c2>claude\s+)?model\s+)"
                      r"(?P<name>[\w.:/-]+)\s*[.!]?\s*$", re.I)
WHICH_RE = re.compile(r"^\s*(?:which|what)(?:'s|\s+is)?\s+(?:the\s+)?(?:current\s+)?model\b|^\s*(?:list|show)\s+(?:the\s+)?models\s*$", re.I)
CLAUDE_TIMEOUT = 1800      # a long coding request can take a while; past this it is reported as stuck


def parse(prompt):
    """("claude", request) | ("model", name) | ("claude_model", name) | ("which", None) | None."""
    if m := MODEL_RE.match(prompt):
        return ("claude_model" if (m["c1"] or m["c2"]) else "model", m["name"])
    if WHICH_RE.match(prompt):
        return ("which", None)
    if m := CLAUDE_RE.match(prompt):
        return ("claude", m["req"].strip())
    return None


def local_models(url="http://127.0.0.1:11434"):
    return [m["name"].removesuffix(":latest") for m in httpx.get(f"{url}/api/tags", timeout=10).json().get("models", [])]


def switch_model(name, models=None):
    from .tui import load_config, save_config
    models = local_models() if models is None else models
    if name.removesuffix(":latest") not in models:
        return f"Could not switch: no local model called {name}. Installed: {', '.join(models)}"
    old = load_config().get("model", "forge-open")
    save_config(model=name.removesuffix(":latest"))
    return f"Model switched from {old} to {name}. The next request uses it."


def which(models=None):
    from .tui import load_config
    cfg = load_config()
    models = local_models() if models is None else models
    return (f"Local model: {cfg.get('model', 'forge-open')}. Claude model: {cfg.get('claude_model', 'default')}.\n"
            f"Installed: {', '.join(models)}")


def run_claude(request, timeout=CLAUDE_TIMEOUT, runner=subprocess.run):
    """Claude Code in print mode, auto permission mode (its own safety checks stand in for the yes/no questions nobody is
    there to answer). Returns (ok, text)."""
    from .tui import load_config
    exe = shutil.which("claude")
    if not exe:
        return False, "Could not run Claude: the claude command is not installed on this PC."
    cmd = [exe, "-p", request, "--permission-mode", "auto", "--output-format", "text"]
    if model := load_config().get("claude_model"):
        cmd += ["--model", model]
    try:
        p = runner(cmd, cwd=str(Path.home()), capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, f"Claude did not finish within {timeout // 60} minutes."
    out = (p.stdout or "").strip()
    if p.returncode != 0:
        return False, f"Claude failed (exit {p.returncode}): {(p.stderr or out).strip()[:500]}"
    return True, out or "(Claude finished with no text)"


def handle(kind, arg):
    """Runs a parsed request; returns (ok, text)."""
    if kind == "claude":
        return run_claude(arg)
    try:
        if kind == "model":
            text = switch_model(arg)
            return not text.startswith("Could not"), text
        if kind == "claude_model":
            from .tui import save_config
            save_config(claude_model=arg)
            return True, f"Claude requests now use the {arg} model."
        return True, which()
    except httpx.HTTPError as e:
        return False, f"Could not reach Ollama to check the models: {type(e).__name__}"
