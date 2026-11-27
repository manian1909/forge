"""Training rows for the research judge: every hand-labelled page (bench/research/*gold*.json) with the RIGHT verdict,
so the pages the model got wrong (its failures) are taught with the correction. The model's own good answers from
~/.forge/research/judgments.jsonl are used for the wording when the verdict agrees with the label.

    python scripts/export_research_judge.py      -> data/out/research_judge.jsonl (build_dataset mixes it in)"""
import glob
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from assistant import research  # noqa: E402
from assistant.session import forge_home  # noqa: E402


def first_sentences(text, n=2):
    parts = [p.strip() for p in " ".join(str(text).split()).split(". ") if p.strip()]
    return ". ".join(parts[:n]).rstrip(".") + "." if parts else ""


def rows():
    seen = {}
    log = Path(forge_home()) / "research" / "judgments.jsonl"
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                j = json.loads(line)
            except ValueError:
                continue
            seen[j["user"].split("):\n", 1)[-1][:200]] = j["reply"]       # keyed by the page text, as below
    out = []
    for path in sorted(glob.glob(str(ROOT / "bench" / "research" / "*gold*.json"))):
        gold = json.loads(Path(path).read_text(encoding="utf-8"))
        t = gold["topic"]
        for it in gold["items"]:
            page = f"{it['title']}\n\n{it['body']}"
            ask = research.judge_ask(t, "paper", page)
            own = seen.get(page[:200]) or {}
            if it["label"]:
                reply = own if own.get("relevant") is True and own.get("what") else {
                    "relevant": True, "title": it["title"], "kind": "paper", "what": first_sentences(it["body"]),
                    "relation": f"It addresses the same goal as {t['name']}: {first_sentences(t['summary'], 1)}"}
            else:
                reply = {"relevant": False, "title": it["title"], "kind": "paper", "what": first_sentences(it["body"]),
                         "relation": f"It does not help the goal of {t['name']}; it is about another field or purpose."}
            reply = {k: reply.get(k, "") for k in research.PAGE_SCHEMA["required"]}     # the schema's order: verdict last
            out.append({"id": "rj-" + hashlib.sha1(ask.encode()).hexdigest()[:12], "category": "research_judge",
                        "failure_fixed": bool(it.get("old")) != bool(it["label"]),
                        "messages": [{"role": "system", "content": research.PAGE_SYSTEM}, {"role": "user", "content": ask},
                                     {"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)}]})
    plans = Path(forge_home()) / "research" / "plan_failures.jsonl"     # the model gave no usable new searches
    for line in (plans.read_text(encoding="utf-8").splitlines() if plans.exists() else []):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if len(j.get("made") or []) < 3:
            continue
        name, _, summary = j["user"].split("\n\n")[0].partition(": ")
        reply = {"name": name, "summary": summary, "queries": j["made"]}
        out.append({"id": "rp-" + hashlib.sha1(j["user"].encode()).hexdigest()[:12], "category": "research_plan",
                    "failure_fixed": True,
                    "messages": [{"role": "system", "content": j["system"]}, {"role": "user", "content": j["user"]},
                                 {"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)}]})
    return list({r["id"]: r for r in out}.values())     # one row per distinct request


if __name__ == "__main__":
    r = rows()
    dest = ROOT / "data" / "out" / "research_judge.jsonl"
    with open(dest, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in r)
    print(f"{len(r)} rows ({sum(x['failure_fixed'] for x in r)} of them correct earlier failures) -> {dest}")
