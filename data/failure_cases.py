"""Turn jarvis's diary of mistakes (~/.forge/failures.jsonl, see assistant/failures.py) into cases for
generate_jarvis.py: the teacher redoes each request with stand-in tools, and only a first-try answer that passes the
checks becomes training data.

Checks come from how the turn ended: tools that ran without an error count as the right tools, a "said it would do
it" push means some tool must be called, and every case must finish without running out of steps.

    python data/failure_cases.py failures.jsonl      prints how many cases it makes, by reason
"""

import collections
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench.stress import case  # noqa: E402

ACT_REASONS = re.compile(r"said what it would do|no tool|did not call|only searched|not fetched", re.I)
SKIP_TOOLS = {"run_python", "run_shell", "read_file", "list_dir", "write_file"}    # many right ways; not a check
MAX_PER_PROMPT = 1


def cases_from(rows, stress_prompts=()):
    """One case per distinct request (newest wins). Requests that are in the stress set are dropped: it stays the exam."""
    exam = {p.strip().lower() for p in stress_prompts}
    seen, out = set(), []
    for row in reversed(rows):
        prompt = (row.get("prompt") or "").strip()
        key = re.sub(r"\W+", " ", prompt.lower()).strip()
        if not key or key in seen or prompt.lower() in exam or len(prompt) > 1500:
            continue
        seen.add(key)
        reasons = " ".join(row.get("reasons", []))
        good_tools = []
        for name, _ in row.get("calls", []):
            if name not in SKIP_TOOLS and name not in good_tools:
                good_tools.append(name)
        checks = [("tool", t) for t in good_tools[:2]]
        if not checks and ACT_REASONS.search(reasons):
            checks.append(("some_tool",))
        if "persona" in reasons or "bot talk" in reasons:
            checks.append(("not_says", r"\b(chat ?bot|language model|as an ai|i'?m (?:just )?an? ai)\b"))
        out.append(case("from_failures", prompt, *checks, reasons=row.get("reasons", [])))
    return list(reversed(out))


def load(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


if __name__ == "__main__":
    from bench.stress import build_cases
    rows = load(sys.argv[1])
    cases = cases_from(rows, [c["prompt"] for c in build_cases()])
    print(f"{len(rows)} diary lines -> {len(cases)} cases")
    print(collections.Counter(r for c in cases for r in c["reasons"]).most_common(10))
