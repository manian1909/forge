"""How well the research judge keeps the close papers and drops the rest, on a hand-labelled set.

    python -m bench.research_judge [--model forge3] [--gold bench/research/judge_gold.json]

Prints precision, recall and every miss, and appends each verdict to bench/research/runs.jsonl."""
import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace

from assistant import harvest, research


def run(model, gold_path, url="http://127.0.0.1:11434/v1"):
    gold = json.loads(Path(gold_path).read_text(encoding="utf-8"))
    topic = {**gold["topic"], "used": [], "queries": []}
    llm = SimpleNamespace(base_url=url, model=model)
    judge = harvest.llm_ask(llm, research.PAGE_SYSTEM, research.PAGE_SCHEMA, 400)
    rows, t0, words = [], time.time(), research.topic_words(topic)
    for it in gold["items"]:
        got = (not research.off_topic(words, {"title": it["title"], "body": it["body"]})        # the code filter, as in a round
               and research.judge_page(judge, topic, "paper", f"{it['title']}\n\n{it['body']}"))
        rows.append({**it, "got": bool(got)})
    tp = sum(r["got"] and r["label"] for r in rows)
    kept, rel = sum(r["got"] for r in rows), sum(r["label"] for r in rows)
    out = {"model": model, "when": time.strftime("%Y-%m-%d %H:%M"), "precision": round(tp / max(kept, 1), 3),
           "recall": round(tp / max(rel, 1), 3), "kept": kept, "n": len(rows), "s_per_item": round((time.time() - t0) / len(rows), 1),
           "misses": [("kept, should drop" if r["got"] else "dropped, should keep") + ": " + r["title"][:80]
                      for r in rows if r["got"] != r["label"]]}
    with open(Path(gold_path).parent / "runs.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False) + "\n")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="forge3")
    ap.add_argument("--gold", default="bench/research/judge_gold.json")
    a = ap.parse_args()
    print(json.dumps(run(a.model, a.gold), indent=1, ensure_ascii=False))
