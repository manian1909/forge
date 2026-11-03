"""Phone requests over WhatsApp: type  jarvis <request>  in your own "Message yourself" chat and the standby worker runs it.

Jarvis and the phone are the same WhatsApp account, so both your requests and Jarvis's replies are your own outgoing
messages. Every message Jarvis writes therefore starts with the robot emoji, and only messages starting with "jarvis" run.
Everything here is plain logic on files (no browser): the poller that drives Chrome is at the bottom of the module.
"""

import itertools
import json
import re
import time
from datetime import datetime
from pathlib import Path

from .gtasks import NO_RE, REPLY_RE, request_in
from .session import forge_home

WA_EVERY = 30             # seconds between looks at the chat
BOT = "\U0001F916"        # every message Jarvis sends starts with this, so it can never be read back as a request
STALE_HOURS = 6           # a request older than this is not run (a "lock my pc" from yesterday must not fire on boot)
SEEN_KEEP = 2000
OUTBOX_TRIES = 5
MAX_FILES = 10
MAX_FILE_MB = 100
# how the page is read; kept in one place so a change in WhatsApp Web is fixed here (checked by scripts/wa_dump.py)
FILES_RE = re.compile(r"\b(send|share|attach|give|file|files|pdf|excel|xlsx|sheet|doc|docx|word|ppt|pptx|slides|csv|report|"
                      r"image|screenshot)\b", re.I)
SECRET_RE = re.compile(r"keys|secret|token|\.env|id_rsa|\.ssh|credential|password", re.I)
WHEN_RE = re.compile(r"\[(\d{1,2}):(\d\d)(?:\s*([ap])\.?m\.?)?,\s*(\d{1,2})/(\d{1,2})/(\d{4})\]", re.I)
PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|*?]+")        # shortcut: a path with spaces in the answer text is not found
PATH_KEYS = ("path", "file", "files", "out", "output")
_counter = itertools.count()


# ---------------------------------------------------------------- what was seen
def seen_path():
    return forge_home() / "wa_seen.json"


def load_seen():
    """The ids already handled, oldest first; None when there is no file yet (the first run)."""
    try:
        return list(json.loads(seen_path().read_text(encoding="utf-8")))
    except OSError:
        return None
    except ValueError:
        return []


def mark_seen(ids):
    seen = load_seen() or []
    have = set(seen)
    seen += [i for i in ids if i not in have]
    seen_path().write_text(json.dumps(seen[-SEEN_KEEP:]), encoding="utf-8")


# ---------------------------------------------------------------- reading rows
def when_of(header):
    """'[10:32, 25/10/2026] Me:' -> datetime, or None when the header is not in that shape. Day first; month first only
    when the first number cannot be a month."""
    m = WHEN_RE.search(header or "")
    if not m:
        return None
    hour, minute, ap, a, b, year = int(m[1]), int(m[2]), (m[3] or "").lower(), int(m[4]), int(m[5]), int(m[6])
    if ap:
        hour = hour % 12 + (12 if ap == "p" else 0)
    day, month = (a, b) if b <= 12 else (b, a)
    try:
        return datetime(year, month, day, hour, minute)
    except ValueError:
        return None


def parse_rows(rows, now=None):
    """rows: [{"id", "text", "when"}] oldest first -> the same dicts plus  kind  ('request', 'reply', 'own', 'ignore', 'stale')
    and  prompt  (the request or reply with the word jarvis and the quotes taken off)."""
    now = now or datetime.now()
    out = []
    for r in rows:
        text = (r.get("text") or "").strip()
        row = {**r, "text": text, "kind": "ignore", "prompt": None}
        if text.startswith(BOT):
            row["kind"] = "own"
        elif (prompt := request_in(text)):
            row["prompt"] = prompt
            row["kind"] = "reply" if REPLY_RE.match(prompt) else "request"
            sent = when_of(r.get("when"))
            if row["kind"] == "request" and sent and (now - sent).total_seconds() > STALE_HOURS * 3600:
                row["kind"] = "stale"
        out.append(row)
    return out


def skip_message(row):
    m = WHEN_RE.search(row.get("when") or "")
    when = f"{m[1]}:{m[2]}{(' ' + m[3] + 'm') if m[3] else ''}, {m[4]}/{m[5]}/{m[6]}" if m else "earlier"
    return f'{BOT} Skipped "{row["prompt"][:80]}": it was sent at {when}, over {STALE_HOURS} hours ago. Send it again if you still want it.'


# ---------------------------------------------------------------- what Jarvis says back
def outbox_dir():
    d = forge_home() / "wa_outbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def queue_message(text, files=()):
    """The only way the rest of Jarvis writes into the self chat; the poller sends the oldest first."""
    if not text.startswith(BOT):
        text = f"{BOT} {text}"
    body = json.dumps({"text": text, "files": [str(f) for f in files], "tries": 0}, ensure_ascii=False)
    while True:      # the Windows clock ticks coarsely: two messages queued together must not share a name (and overwrite)
        path = outbox_dir() / f"{time.time_ns()}-{next(_counter):04d}.json"
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(body)
            return path
        except FileExistsError:
            continue


def pending():
    return sorted(p for p in outbox_dir().glob("*.json"))


def failed_attempt(path, why=""):
    """Keep the message for the next tick; after OUTBOX_TRIES it moves to wa_outbox/failed/ so it cannot block the rest."""
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["tries"] = entry.get("tries", 0) + 1
    entry["why"] = why[:200]
    path.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
    if entry["tries"] >= OUTBOX_TRIES:
        (outbox_dir() / "failed").mkdir(exist_ok=True)
        path.replace(outbox_dir() / "failed" / path.name)
        return True
    return False


# ---------------------------------------------------------------- approvals
APPROVAL_WAIT = 600       # seconds a yes/no is waited for; no answer means no


def approval_path():
    return forge_home() / "wa_approval.json"


def _read_approval():
    try:
        return json.loads(approval_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ask_approval(summary, details, wait=APPROVAL_WAIT, every=5, sleep=None):
    """Ask in the chat and wait for  jarvis yes  or  jarvis no  (the poller records it through take_reply). True only on
    a yes; no answer in time counts as no. One question at a time: an older open one is replaced."""
    sleep = sleep or time.sleep
    approval_path().write_text(json.dumps({"asked": time.time(), "answer": None}), encoding="utf-8")
    queue_message(f"Jarvis asks: {summary}\n{details}\n\nReply  jarvis yes  or  jarvis no  "
                  f"({wait // 60} minutes; no answer means no).")
    deadline = time.time() + wait
    answer = None
    while answer is None and time.time() < deadline:
        sleep(every)
        answer = (_read_approval() or {}).get("answer")
    approval_path().unlink(missing_ok=True)
    return bool(answer)


def take_reply(reply, sent_at=None):
    """A yes/no row from the chat. Records it as the answer when a question is open and the reply was not sent before it
    (messages carry only the minute, so the question's minute counts). True when it was used."""
    open_q = _read_approval()
    if not open_q or open_q.get("answer") is not None:
        return False
    if sent_at and sent_at < datetime.fromtimestamp(open_q["asked"]).replace(second=0, microsecond=0):
        return False
    open_q["answer"] = not NO_RE.match(reply)
    approval_path().write_text(json.dumps(open_q), encoding="utf-8")
    return True


# ---------------------------------------------------------------- files
def wants_files(prompt):
    return bool(FILES_RE.search(prompt or ""))


def candidate_paths(task):
    out = [task["sheet_file"]] if task.get("sheet_file") else []
    out += [m.rstrip(".,;:)") for m in PATH_RE.findall(task.get("answer") or "")]
    for msg in task.get("messages") or []:
        for call in msg.get("tool_calls") or []:
            try:
                args = json.loads(call["function"]["arguments"])
            except (KeyError, TypeError, ValueError):
                continue
            for key in PATH_KEYS:
                val = args.get(key) if isinstance(args, dict) else None
                out += [str(v) for v in (val if isinstance(val, list) else [val]) if v]
    return out


def pick_files(task, bases=()):
    """(files to send, how many were left out) for a request that asks for files. Never anything from the jarvis folder or
    that looks like a key; at most MAX_FILES of at most MAX_FILE_MB each."""
    if not wants_files(task.get("prompt")):
        return [], 0
    home = forge_home().resolve()
    kept, left_out, seen = [], 0, set()
    for raw in candidate_paths(task):
        p = Path(raw)
        for cand in ([p] if p.is_absolute() else [Path(b) / p for b in bases]):
            try:
                if not cand.is_file():
                    continue
                cand = cand.resolve()
            except OSError:
                continue
            if cand in seen:
                break
            seen.add(cand)
            too_big = cand.stat().st_size > MAX_FILE_MB * 2**20
            secret = SECRET_RE.search(cand.name) or ".ssh" in cand.parts
            if secret or home in cand.parents or too_big or len(kept) >= MAX_FILES:
                left_out += 1
            else:
                kept.append(cand)
            break
    return kept, left_out


# ---------------------------------------------------------------- reading the open chat
# Unconfirmed until scripts/wa_dump.py has been run on the live page (PLAN_WHATSAPP_INBOX.md, step 1): fix them here only.
SELECTORS = {"row": "#main [data-id]", "header": "[data-pre-plain-text]", "text": "span.selectable-text",
             "more": "[role='button']"}
READ_ROWS_JS = r"""([n, sel]) => [...document.querySelectorAll(sel.row)].slice(-n).map(e => {
    const more = [...e.querySelectorAll(sel.more)].find(b => /^read more$/i.test((b.innerText || '').trim()));
    if (more) more.click();
    const h = e.querySelector(sel.header);
    const box = h || e;
    const text = [...box.querySelectorAll(sel.text)].map(s => s.innerText).join('\n');
    return [e.getAttribute('data-id') || '', h ? h.getAttribute('data-pre-plain-text') : '', text];
})"""


def rows_from_raw(raw):
    """[[id, header, text], ...] from the page -> the dicts parse_rows takes. Rows with no text (files, stickers) are dropped."""
    return [{"id": i, "when": (h or "").strip(), "text": (t or "").strip()} for i, h, t in raw if i and (t or "").strip()]


def read_rows(page, limit=40):
    return rows_from_raw(page.evaluate(READ_ROWS_JS, [limit, SELECTORS]))
