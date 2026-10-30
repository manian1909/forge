"""Run ONE harvest round against the real web and print a timeline and the time to the first row.

    python scripts/harvest_check.py "<the prompt of a repeating posting hunt>" [--budget 600] [--model forge-open]

Everything goes into a scratch folder (its own FORGE_HOME, so the page cache is cold and the real job list is not touched).
Exit code 0 when a row was filed, or when nothing qualified and a near-miss report came out within the budget; 1 otherwise.
"""

import argparse
import os
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt")
    ap.add_argument("--budget", type=int, default=600)
    ap.add_argument("--model", default=None, help="Ollama model for the form-filler (default: jarvis's own choice)")
    ap.add_argument("--url", default="http://127.0.0.1:11434/v1")
    ap.add_argument("--no-model", action="store_true", help="skip the model: tier 2 pages that need it are left out")
    args = ap.parse_args()
    scratch = Path(tempfile.mkdtemp(prefix="harvest-check-"))
    os.environ["FORGE_HOME"] = str(scratch / "forge")
    from assistant import harvest, tasks

    if not harvest.applies(args.prompt):
        sys.exit("harvest.applies() is false for this prompt: it needs a sheet, internships/jobs, a pay bar or a year, and 3+ fields")
    llm = None
    if not args.no_model:
        from assistant.tui import load_config
        llm = types.SimpleNamespace(base_url=args.url, model=args.model or load_config().get("model", "forge"))
    task = tasks.add(args.prompt, regular=True)
    start = time.monotonic()
    stamp = lambda m: print(f"{time.monotonic() - start:7.1f}s  {m}", flush=True)
    filed = harvest.run_round(task, scratch / "results", stamp, llm=llm, budget_s=args.budget)
    took = time.monotonic() - start
    s = tasks.stats_of(task)
    print(f"\nfinished in {took:.1f} s; searches {s['searches']}, pages fetched {s['pages']}, candidates judged {s['candidates']}")
    if filed:
        print(f"TIME TO FIRST ROW: {s['per_item_s'][-1]} s -> {task['items'][-1]}")
        print(f"sheet: {task.get('sheet_file')}")
    else:
        print("NO ROW FILED; closest misses:")
        for r in sorted(task.get("near_misses", {}).values(), key=lambda r: r["rank"])[:5]:
            print(f"  - {r['company']} | {r['role']} | {r['stipend']} | batch {r['batch']} | {r['why']} | {r['link']}")
    print(f"results folder: {scratch}")
    sys.exit(0 if (filed or took <= args.budget + 30) else 1)


if __name__ == "__main__":
    main()
