"""Make Forge 3 training data by running the real Jarvis agent (same prompt, notes, gated tools and pushes) with a
teacher model and stand-in tools, then keeping only conversations that pass the stress-test checks.

Every model call becomes one row {"id", "cat", "prompt_messages", "tools", "completion"}: the exact messages the
model is shown at runtime (VOICE_NOTE / RESULT_NOTE under the newest one), the tools offered, and the reply.
"First try right": a reply the agent had to push is dropped together with its push, so the row after it is trained
as if it came first.

    python data/generate_jarvis.py --url http://127.0.0.1:8000/v1 --model teacher --workers 16 --limit 20   (trial)
    python data/generate_jarvis.py --url ... --model teacher --workers 16                                     (all)

Resumable: ids already in jarvis.jsonl / jarvis_rejected.jsonl are skipped. If the teacher stops answering, the
run stops without recording the cases in flight.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

os.environ.setdefault("FORGE_PLATFORM", "Windows")          # the laptop's prompt, also on Kaggle (Linux)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

import httpx  # noqa: E402

from assistant.agent import AI_TALK_RE, BOT_TAIL_RE, THINKING_RE, VERIFIED_FOOTER  # noqa: E402
from assistant.headless import make_agent  # noqa: E402
from assistant.llm import LLMClient  # noqa: E402
from assistant.prompts import RESULT_NOTE, VOICE_NOTE  # noqa: E402
from assistant.tools import tools_for  # noqa: E402
from bench.stress import BOT_VOICE_RE, judge  # noqa: E402
from bench.stubs import stub_tools  # noqa: E402
from train_cases import build_train_cases  # noqa: E402

OUT = ROOT / "data" / "out"
PUSH = "(system note)"


class TeacherDown(Exception):
    pass


def voiced(messages):
    """The note the agent adds under the newest user/tool message (Agent._voiced, without needing an agent)."""
    last = messages[-1]
    if last["role"] not in ("user", "tool") or not isinstance(last.get("content"), str) or last["content"].startswith(PUSH):
        return messages
    note = RESULT_NOTE if last["role"] == "tool" else VOICE_NOTE
    return messages[:-1] + [{**last, "content": f"{last['content']}\n\n{note}"}]


def clean_chain(messages):
    """Drop every push and the reply it corrected. None when what is left would not hang together."""
    out = list(messages[:2])                          # system prompt, the request (with skill notes)
    for m in messages[2:]:
        if m["role"] == "user":
            if not m["content"].startswith(PUSH) or "I opened the first result" in m["content"]:
                return None                           # a page code fetched for it: the later reply depends on it
            if out[-1]["role"] != "assistant" or out[-1].get("tool_calls"):
                return None
            out.pop()
        else:
            out.append(dict(m))
    if out[-1]["role"] != "assistant" or out[-1].get("tool_calls"):
        return None
    return out


def bad_text(text, cat):
    if PUSH in text or "VERIFIED" in text.upper().split()[:1]:
        return "push text in a reply"
    if THINKING_RE.search(text[:400]) and "```" not in text:
        return "thinks aloud"
    if AI_TALK_RE.search(text) and cat != "identity":
        return "AI talk"
    if cat != "format" and (BOT_VOICE_RE.search(text) or BOT_TAIL_RE.search(text)):
        return "customer-service voice"
    return None


def rows_for(c, chain, rep):
    """One training row per assistant message in the cleaned chain."""
    tools = tools_for(c["prompt"])
    rows = []
    for i, m in enumerate(chain):
        if m["role"] != "assistant":
            continue
        comp = {"role": "assistant", "content": (m.get("content") or "").replace(VERIFIED_FOOTER, "").strip()}
        if m.get("tool_calls"):
            comp["content"] = ""                       # the note says: the tool call only, no words before it
            comp["tool_calls"] = [{"id": t.get("id") or f"call_{i}_{k}", "type": "function",
                                   "function": {"name": t["function"]["name"], "arguments": t["function"]["arguments"]}}
                                  for k, t in enumerate(m["tool_calls"])]
        elif not comp["content"]:
            return None
        else:
            why = bad_text(comp["content"], c["cat"])
            if why:
                return why
        rows.append({"id": f"{c['id']}#{rep}", "cat": c["cat"], "prompt_messages": voiced(chain[:i]), "tools": tools,
                     "completion": comp})
    return rows


def run_one(c, rep, args):
    ws = Path(tempfile.mkdtemp(prefix="gen-"))
    for name, content in c.get("seed", {}).items():
        (ws / name).write_text(content, encoding="utf-8")
    llm = LLMClient(args.url, args.model, temperature=args.temperature, max_tokens=1200,
                    extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    agent, hints_for = make_agent(llm, ws)
    agent.max_seconds = 240
    stub_tools(agent.toolbox, c, shell=args.fake_shell)
    calls, pushes, soft = [], [], []
    hints, _ = hints_for(c["prompt"])
    try:
        reply, _ = agent.run(c["prompt"], hints=hints, on_tool=lambda n, a: calls.append([n, a, ""]),
                             on_result=lambda n, res: calls[-1].__setitem__(2, " ".join(res.split())[:300]) if calls else None,
                             on_retry=pushes.append)
    except (httpx.ConnectError, httpx.RemoteProtocolError, ConnectionError) as e:
        raise TeacherDown(str(e)) from e
    failed = judge(c, reply, calls, agent.toolbox, soft) + soft
    base = {"id": f"{c['id']}#{rep}", "cat": c["cat"], "prompt": c["prompt"], "reply": reply, "calls": calls, "pushed": pushes}
    if failed:
        return None, {**base, "why": failed}
    chain = clean_chain(agent.messages)
    rows = rows_for(c, chain, rep) if chain else "pushes could not be cut out cleanly"
    if not isinstance(rows, list):
        return None, {**base, "why": [rows or "empty reply in the chain"]}
    return rows, None


def done_ids(*files):
    ids = set()
    for f in files:
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    ids.add(json.loads(line)["id"])
                except (ValueError, KeyError):
                    pass
    return ids


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", default="http://127.0.0.1:8000/v1")
    p.add_argument("--model", default="teacher")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--repeat", type=int, default=2, help="runs per case (different samples)")
    p.add_argument("--temperature", type=float, default=0.7)
    p.add_argument("--limit", type=int, default=0, help="stop after this many runs (trial: 20)")
    p.add_argument("--only", default="", help="families, comma separated")
    p.add_argument("--fake-shell", action="store_true", help="answer run_shell with a stand-in (Linux has no PowerShell)")
    p.add_argument("--out", default=str(OUT / "jarvis.jsonl"))
    p.add_argument("--hours", type=float, default=0, help="stop starting new cases after this long")
    p.add_argument("--failures", help="jarvis's diary of mistakes (failures.jsonl): each request becomes a case too")
    a = p.parse_args()
    out = Path(a.out)
    rej = out.with_name(out.stem + "_rejected.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    cases = build_train_cases()
    if a.failures and Path(a.failures).exists():
        from bench.stress import build_cases
        from failure_cases import cases_from, load
        mine = cases_from(load(a.failures), [c["prompt"] for c in build_cases()])
        print(f"{len(mine)} cases from {a.failures}", flush=True)
        cases = mine + cases                     # the owner's own mistakes first: a short session still covers them
    if a.only:
        cases = [c for c in cases if c["cat"] in a.only.split(",")]
    done = done_ids(out, rej)
    todo = [(c, k) for k in range(a.repeat) for c in cases if f"{c['id']}#{k}" not in done]
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(done)} runs already done, {len(todo)} to go, {a.workers} at a time", flush=True)
    lock, stop = threading.Lock(), threading.Event()
    start, kept, dropped, n_rows = time.time(), 0, 0, 0
    deadline = start + a.hours * 3600 if a.hours else None

    def task(c, k):
        if stop.is_set() or (deadline and time.time() > deadline):
            return None
        return run_one(c, k, a)

    with ThreadPoolExecutor(a.workers) as pool:
        futures = {pool.submit(task, c, k): (c, k) for c, k in todo}
        for fut in as_completed(futures):
            c, k = futures[fut]
            try:
                res = fut.result()
            except TeacherDown as e:
                if not stop.is_set():
                    print(f"teacher stopped answering ({e}); stopping, nothing in flight recorded", flush=True)
                stop.set()
                continue
            except Exception as e:  # noqa: BLE001 - one broken case must not stop the run
                res = (None, {"id": f"{c['id']}#{k}", "cat": c["cat"], "prompt": c["prompt"], "why": [f"crash: {type(e).__name__}: {e}"[:300]]})
            if res is None:
                continue
            rows, bad = res
            with lock:
                if rows:
                    with open(out, "a", encoding="utf-8") as f:
                        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
                    kept, n_rows = kept + 1, n_rows + len(rows)
                else:
                    with open(rej, "a", encoding="utf-8") as f:
                        f.write(json.dumps(bad, ensure_ascii=False) + "\n")
                    dropped += 1
                n = kept + dropped
                if n % 25 == 0 or n == len(todo):
                    rate = n / max(1e-9, time.time() - start) * 60
                    print(f"[{n}/{len(todo)}] kept {kept} ({100 * kept // max(1, n)}%), {n_rows} rows, {rate:.1f} cases/min", flush=True)
    print(f"done: kept {kept}, dropped {dropped}, {n_rows} rows -> {out}", flush=True)
    if stop.is_set():
        sys.exit(2)


if __name__ == "__main__":
    main()
