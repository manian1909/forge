"""Generation speed on fixed Jarvis-style prompts, the same way for Ollama and llama-server.

    python -m bench.speed --url http://127.0.0.1:11434/v1 --model forge3
    python -m bench.speed --url http://127.0.0.1:8080/v1 --model forge3 --label spec-0.6b

Speed is the server's own decode timing, so prompt reading is not counted.
Each run appends one line to bench_runs/speed.jsonl.
"""

import argparse
import json
import time
from pathlib import Path

import httpx

from assistant.prompts import SYSTEM_PROMPT
from assistant.tools import TOOL_SCHEMAS

PROMPTS = {
    "chat": "Explain in about 150 words why the sky looks blue at noon and red at sunset.",
    "code": "Write a Python function that merges overlapping intervals, with a docstring and 3 asserts.",
    "tool": "List the files in my Downloads folder.",
    "edit": "Here is a function:\n\ndef area(r):\n    return 3.14 * r * r\n\ndef perimeter(r):\n    return 2 * 3.14 * r\n\n"
            "Rewrite both functions exactly as they are but use math.pi instead of 3.14, and add the import.",
}


def one(url, model, prompt, max_tokens):
    """Server-measured decode speed: Ollama's eval_duration, llama-server's timings (prompt reading not counted)."""
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
    t0 = time.time()
    if ":11434" in url:
        base = url.rsplit("/v1", 1)[0]
        d = httpx.post(f"{base}/api/chat", timeout=900, json={
            "model": model, "messages": msgs, "tools": TOOL_SCHEMAS, "stream": False, "think": False,
            "options": {"temperature": 0, "num_predict": max_tokens}}).json()
        m = d.get("message", {})
        tokens, gen_s, read_s = d.get("eval_count", 0), d.get("eval_duration", 0) / 1e9, d.get("prompt_eval_duration", 0) / 1e9
        text, extra = (m.get("content") or "") + json.dumps(m.get("tool_calls") or ""), {}
    else:
        d = httpx.post(f"{url}/chat/completions", timeout=900, json={
            "model": model, "messages": msgs, "tools": TOOL_SCHEMAS, "max_tokens": max_tokens, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False}}).json()
        t = d.get("timings", {})
        m = d["choices"][0]["message"]
        tokens, gen_s, read_s = t.get("predicted_n", 0), t.get("predicted_ms", 0) / 1e3, t.get("prompt_ms", 0) / 1e3
        text = (m.get("content") or "") + json.dumps(m.get("tool_calls") or "")
        extra = {"draft_n": t.get("draft_n"), "draft_accepted": t.get("draft_n_accepted")}
    return {"tokens": tokens, "tok_s": round(tokens / gen_s, 2) if gen_s else None, "read_s": round(read_s, 1),
            "wall_s": round(time.time() - t0, 1), "text": text[:300], **extra}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="forge3")
    ap.add_argument("--label", default="")
    ap.add_argument("--max-tokens", type=int, default=300)
    a = ap.parse_args()
    one(a.url, a.model, "hi", 8)                     # load the model before timing
    rows = {}
    for name, p in PROMPTS.items():
        rows[name] = one(a.url, a.model, p, a.max_tokens)
        r = rows[name]
        print(f"{name:5} {r['tokens']:4} tok  {r['tok_s']} tok/s  read {r['read_s']} s  wall {r['wall_s']} s"
              + (f"  draft {r['draft_accepted']}/{r['draft_n']}" if r.get("draft_n") else ""))
    speeds = [r["tok_s"] for r in rows.values() if r["tok_s"]]
    mean = round(sum(speeds) / len(speeds), 2)
    print(f"mean {mean} tok/s")
    out = Path("bench_runs/speed.jsonl")
    out.parent.mkdir(exist_ok=True)
    with out.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M"), "url": a.url, "model": a.model,
                            "label": a.label, "mean_tok_s": mean, "rows": rows}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
