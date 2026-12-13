"""Background tasks that always finish: a queue on disk and a standby worker that works through it.

Each task is one JSON file in ``~/.forge/tasks``. Before every model call the whole conversation is written to that
file, so wherever the worker stops (paused for a game, the laptop shut down, Ollama crashed, the process was killed)
the next start carries on from the last completed step instead of from the beginning.

The worker (``jarvis --worker``, or started by itself by ``/bg``) waits on standby: it picks up the next task, lets
the governor pause it whenever another program needs the memory, retries after server errors, and writes the answer
to ``<jarvis folder>/results``. Only one worker runs at a time (a lock file holds its process id).
"""

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .session import forge_home

REPO = Path(__file__).resolve().parent.parent
MAX_ERRORS = 8           # server/connection failures in a row before a task is given up as failed
MAX_ROUNDS = 4           # "too many tool steps" stops that are continued before giving up
OPEN = ("queued", "running")
REGULAR_GAP = 60         # seconds between items of a /regular task, so searches are not hammered
REGULAR_REMEMBER = 40    # item names fed back to the model so it does not repeat itself (the notes file keeps all)
BAD_REST = 1800          # seconds to rest after MAX_BAD_TURNS failures in a row
HARVEST_BUDGET = 600     # seconds a harvest round may take before it reports its closest misses (harvest.py)
HARVEST_REST = 1800      # seconds to rest after a harvest round that filed nothing; its pages are cached, so sooner would only repeat it
MAX_BAD_TURNS = 12       # failed items in a row before a /regular task gives up (a dead network, not one bad page)
SHEET_RE = re.compile(r"excel|xlsx|spreadsheet", re.I)
PAIR_RE = re.compile(r"^\W*Label:\s*(.+?)\s*\n\W*Value:\s*(.+)$", re.M | re.I)
LABEL_RE = re.compile(r"^[*\-\s]*([A-Za-z][\w /]{1,30}?)[*_]*\s*:\s*(.+)$", re.M)   # also "**Label**: value"
MAX_NUDGES = 3           # times a round is sent back (to open a page, or to answer in the right form) before it fails
NUDGE = ("You have only searched. A search shows links, not the posting. Call fetch_url on one of those links now, read "
         "the page, then answer with the 'ITEM:' line and the details.")
MIN_ITEM_CHARS = 400     # a filed item has to be a real write-up, not a one-liner
MIN_PAGE_CHARS = 800     # and some tool must have returned real content for it


def folder():
    d = forge_home() / "tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(task_id):
    return folder() / f"{task_id}.json"


def save(task):
    """Atomic: a crash while saving leaves the previous version, never half a file."""
    task["updated"] = time.time()
    task["log"] = task.get("log", [])[-200:]
    tmp = _path(task["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _path(task["id"]))
    return task


def load(task_id):
    try:
        return json.loads(_path(task_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def all_tasks():
    rows = []
    for p in folder().glob("*.json"):
        try:
            rows.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(rows, key=lambda t: t["created"])


REPEAT_RE = re.compile(r"\b(regular|repeating|recurring)\s+(job|task)\b|\bkeep\s+(on\s+)?(surfing|searching|looking|browsing|hunting)\b", re.I)


def add(prompt, regular=False, harvest=None):
    """Queue a task. A repeating 'find postings into a sheet' task gets ``harvest`` (code picks the sources, see harvest.py)
    unless ``harvest=False``; tasks made before that existed keep the agent loop. A request that asks for a repeating job in
    words ("run a regular job ...", "keep surfing") is one, so the phone can start them too."""
    regular = regular or bool(REPEAT_RE.search(prompt))
    n = len(list(folder().glob("*.json"))) + 1
    task = {"id": time.strftime("%Y%m%d-%H%M%S") + f"-{n}", "prompt": prompt, "status": "queued", "created": time.time(),
            "messages": [], "answer": "", "errors": 0, "rounds": 0, "pauses": 0, "paused_s": 0.0, "log": [],
            "regular": regular, "items": [], "bad_turns": 0}
    if regular and harvest is not False:
        from . import harvest as hv
        task["harvest"] = hv.applies(prompt)
    stats_of(task)
    return save(task)


def stats_of(task):
    """The task's counters (old tasks get theirs the first time they run); describe() turns them into numbers."""
    return task.setdefault("stats", {"started": task.get("created", time.time()), "active_s": 0.0, "rounds": 0, "searches": 0,
                                     "pages": 0, "candidates": 0, "filed": 0, "reasons": {}})


REASON_LABELS = ((r"already filed or rejected", "repeat of an earlier one"), (r"already in the sheet", "already in the sheet"),
                 (r"is not (?:above|over|more than|greater than|exceeding|at least|minimum of)", "figure too low"),
                 (r"is not a figure", "figure not stated"), (r"does not include", "wrong year"),
                 (r"does not mention", "year not on the page"), (r"does not show the", "figure not on the linked page"),
                 (r"did not open", "link did not open"), (r"no web link", "no link"), (r"listing page", "listing page, not the posting"),
                 (r"stopped early|no ITEM line|too short|requested fields|field: value", "wrong answer form"),
                 (r"no page was opened|only searched", "no page opened"), (r"stipend not stated", "figure not stated"),
                 (r"batch not stated", "year not stated"), (r"not an engineering", "not an engineering role"),
                 (r"deadline .* has passed", "deadline passed"))


def note_reason(task, why, candidate=True):
    """Count one verdict on an item (``candidate``) and why it went wrong, under a short label."""
    s = stats_of(task)
    s["candidates"] += candidate
    if why:
        label = next((l for pat, l in REASON_LABELS if re.search(pat, why, re.I)), re.split(r"[\d'\"(]", why)[0].strip()[:40] or "other")
        s["reasons"][label] = s["reasons"].get(label, 0) + 1


def skip(task, name, why):
    """Remember a rejected name once; the full reason for it is kept for the model and the avoid banners."""
    if not _name_key_in(name, task):
        task["skipped"] = task.get("skipped", []) + [name]
        task.setdefault("skip_why", {})[name] = why


def find(prefix):
    """A task by id, id suffix, or its number in the list (1 = oldest shown)."""
    rows = all_tasks()
    if prefix.isdigit() and 1 <= int(prefix) <= len(rows):
        return rows[int(prefix) - 1]
    return next((t for t in rows if t["id"] == prefix or t["id"].endswith(prefix)), None)


def chat_busy_path():
    return forge_home() / "chat.busy"


def chat_busy():
    """True while a terminal chat is working on a request (it writes its pid there; a crashed chat's file does not count)."""
    try:
        return pid_alive(int(chat_busy_path().read_text()))
    except (OSError, ValueError):
        return False


def request_waiting():
    """Something a repeating job must step aside for: a request typed in the terminal chat, or a queued one-off job."""
    return chat_busy() or any(t["status"] in OPEN and not t.get("regular") for t in all_tasks())


def next_task():
    """An interrupted task first (it was running when the worker stopped), then the oldest queued one."""
    rows = all_tasks()
    for regular in (False, True):       # a repeating job never ends, so it only gets the worker when nothing else waits
        pool = [t for t in rows if bool(t.get("regular")) == regular and not (regular and chat_busy())]
        if regular:                     # repeating jobs take turns: the one that waited longest goes next
            pool.sort(key=lambda t: t.get("turn_at", 0))
        found = next((t for t in pool if t["status"] == "running"), None) or next((t for t in pool if t["status"] == "queued"), None)
        if found:
            return found
    return None


def cancel(task_id):
    task = load(task_id)
    if task and task["status"] in OPEN:
        task["status"] = "cancelled"
        save(task)
        return True
    return False


# ---------------------------------------------------------------- one worker at a time
def pid_alive(pid):
    if not pid:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == 259                    # STILL_ACTIVE


def _lock():
    return folder() / "worker.lock"


def worker_pid():
    try:
        pid = int(_lock().read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if pid_alive(pid) else None


def claim_worker():
    other = worker_pid()
    if other and other not in (os.getpid(), os.getppid()):     # start_worker wrote our pid (or our launcher's) already
        return False
    _lock().write_text(str(os.getpid()))
    return True


def release_worker():
    if worker_pid() == os.getpid():
        try:
            _lock().unlink()
        except OSError:
            pass


def log_path():
    return folder() / "worker.log"


def rotate(path, limit=2_000_000):
    """A log past about 2 MB becomes <name>.1 (one old copy is kept), so it starts small again. Call it before opening the log."""
    try:
        if path.stat().st_size > limit:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass


def start_worker(extra_args=()):
    """Start the standby worker in the background (no window) unless one is already running. Returns its pid."""
    pid = worker_pid()
    current = _stamp_file().exists() and _stamp_file().read_text() == code_stamp()
    if pid and current:
        return pid
    if pid:                                  # a worker from before the code last changed would run the old logic for days
        stop_worker(pid)
    cmd = [_python(), str(REPO / "jarvis.py"), "--worker", *extra_args]
    flags = 0x00000008 | 0x08000000 | 0x00000200 if sys.platform == "win32" else 0   # detached, no window, own group
    out = open(folder() / "worker.out", "a", encoding="utf-8")       # a crash before logging starts still leaves a trace
    proc = subprocess.Popen(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            creationflags=flags, close_fds=True)
    _lock().write_text(str(proc.pid))       # held for the new worker right away, so a second /bg does not start another
    _stamp_file().write_text(code_stamp())
    return proc.pid


def code_stamp():
    return str(max(f.stat().st_mtime_ns for f in (REPO / "assistant").glob("*.py")))


def _stamp_file():
    return folder() / "worker.stamp"


def stop_worker(pid):
    """Tasks are journaled before every model call, so killing the worker loses nothing."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    else:
        os.kill(pid, 15)
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.25)
    _lock().unlink(missing_ok=True)


def _python():
    """python.exe, not pythonw.exe: pythonw has no stdout at all, which breaks console code; the window is hidden anyway."""
    exe = Path(sys.executable)
    return str(exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe)


def startup_file():
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "jarvis-standby.vbs"


def set_autostart(on):
    """Start the worker when you log in (a script in your Startup folder; no admin rights needed)."""
    f = startup_file()
    if not on:
        f.unlink(missing_ok=True)
        return None
    # window style 0 = hidden; output goes to worker.out like start_worker's
    log = folder() / "worker.out"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f'CreateObject("WScript.Shell").Run "cmd /c """"{_python()}"" ""{REPO / "jarvis.py"}"" --worker >> ""{log}"" 2>&1""", 0, False\r\n',
                 encoding="utf-8")
    return f


# ---------------------------------------------------------------- the worker loop
def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower())[:40].strip("-") or "task"


def doc_base(task, results_dir):
    """Where a repeating task's notes (.md) and sheet (.xlsx) live. Named after the task text, not the job, so the
    same task run again (a new job, a restart) keeps adding to one sheet and its duplicate check sees every row."""
    import hashlib
    tag = hashlib.sha1(" ".join(task["prompt"].split()).lower().encode()).hexdigest()[:6]
    where = results_dir or folder()
    old = where / f"{_slug(task['prompt'])}-{tag}"
    named = sheet_name(task["prompt"])
    if not named or old.with_suffix(".xlsx").exists() or old.with_suffix(".md").exists():   # files made before the name was read stay in use
        return old
    return where / f"{_slug(named)}-{tag}"


def sheet_name(prompt):
    """The name the task asks for ('name the sheet as interns'), or ''."""
    m = re.search(r"\bname\s+(?:the\s+)?(?:sheet|file|workbook)\s+(?:as|to|called)\s+[\"']?([\w -]{1,30}?)[\"']?\s*(?:[.,;\n]|$)", prompt, re.I)
    return m.group(1).strip() if m else ""


def _hm(seconds):
    m = round(seconds / 60)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def numbers(t):
    """The figures a status question needs, worked out here so the model only has to quote them."""
    s = stats_of(t)
    ago = (time.time() - s["started"]) / 86400
    c, f, r = s["candidates"], s["filed"], s["candidates"] - s["filed"]
    mins = s["active_s"] / 60
    out = [f"started: {time.strftime('%Y-%m-%d %H:%M', time.localtime(s['started']))} ({ago:.1f} days ago); "
           f"active work time: {_hm(s['active_s'])}",
           f"rounds: {s['rounds']}, searches: {s['searches']}, pages opened: {s['pages']}",
           f"candidates checked: {c}, filed: {f}" + (f" ({100 * f / c:.1f}%), rejected: {r} ({100 * r / c:.1f}%)" if c else "")]
    avg = [f"{mins / s['rounds']:.1f} min per round" if s["rounds"] else "",
           f"{mins / s['searches']:.1f} min per search" if s["searches"] else "", f"{mins / c:.1f} min per candidate" if c else "",
           f"{mins / f:.0f} min per filed item" if f else "no item filed yet"]
    out.append("average: " + ", ".join(x for x in avg if x))
    if s.get("per_item_s"):
        out.append("seconds from the start of a round to its filed row: " + ", ".join(f"{x:.0f}" for x in s["per_item_s"][-10:]))
    top = sorted(s["reasons"].items(), key=lambda kv: -kv[1])[:5]
    if top:
        out.append("top rejection reasons: " + ", ".join(f"{k} {v}" for k, v in top))
    return out


def describe(number=None):
    """What /jobs shows, as text for the model (the jarvis_jobs tool)."""
    rows = all_tasks()
    if number is not None:
        earlier = [t for t in rows if t["status"] != "running" or t.get("regular")]   # not the question being asked now
        t = earlier[number] if number < 0 and -number <= len(earlier) else find(str(number))
        if not t:
            return f"No job {number}. There are {len(rows)} jobs."
        out = [f"job {rows.index(t) + 1} ({t['id']}): {t['status']}" + (", repeating" if t.get("regular") else ""),
               f"task: {t['prompt']}"]
        if t.get("regular"):
            out.append(f"items filed: {len(t.get('items', []))}" + (f" ({'; '.join(t['items'][-10:])})" if t.get("items") else ""))
            out.append(f"items rejected: {len(t.get('skipped', []))} distinct")
            out += numbers(t)
        if t.get("near_misses"):
            close = sorted(t["near_misses"].values(), key=lambda r: r["rank"])[:3]
            out.append("closest postings that did not qualify:\n" + "\n".join(
                f"- {r['company']} {r['role']} ({r['stipend']}, batch {r['batch']}): {r['why']}" for r in close))
        out += [f"{k.replace('_', ' ')}: {t[k]}" for k in ("sheet_file", "doc_file", "result_file", "log_file") if t.get(k)]
        if t.get("answer") and not t.get("regular"):
            out.append(f"answer: {t['answer'][:600]}")
        results = [m.get("content") or "" for m in t.get("messages", []) if m.get("role") == "tool"][-3:]
        if results:                     # what the tools really reported, which beats the model's own summary
            out.append("last tool results:\n" + "\n".join("- " + " ".join(r.split())[-300:] for r in results))
        out.append("latest log:\n" + "\n".join(t.get("log", [])[-8:]))
        return "\n".join(out)
    pid = worker_pid()
    lines = [f"{i}. {t['status']}{' (repeating, ' + str(len(t.get('items', []))) + ' items filed)' if t.get('regular') else ''}: "
             f"{t['prompt'][:90]}" for i, t in enumerate(rows, 1)]
    return "\n".join(lines[-25:] or ["no jobs"]) + f"\nworker {'running (pid %d)' % pid if pid else 'not running'}"


def write_result(task, results_dir):
    results_dir.mkdir(parents=True, exist_ok=True)
    out = results_dir / f"{task['id']}-{_slug(task['prompt'])}.md"
    out.write_text(f"# Task\n\n{task['prompt']}\n\n# Answer ({task['status']})\n\n{task['answer']}\n", encoding="utf-8")
    return out


def tool_args(messages, tool):
    """The arguments of every call to ``tool`` in a conversation."""
    out = []
    for m in messages:
        for c in m.get("tool_calls") or []:
            if c["function"]["name"] == tool:
                try:
                    out.append(json.loads(c["function"].get("arguments") or "{}"))
                except ValueError:
                    pass
    return out


def use_up_pages(task, messages):
    """The pages opened this round gave an item that was filed or a repeat: do not open them again."""
    from .tools import norm_url
    used = task.setdefault("used_pages", [])
    have = {norm_url(u) for u in used}
    for a in tool_args(messages, "fetch_url"):
        if a.get("url") and norm_url(a["url"]) not in have:
            used.append(a["url"])
            have.add(norm_url(a["url"]))
    nxt = task.setdefault("next_pages", [])
    for m in messages:                  # a used-up list may have a second page that is not used up
        for url in re.findall(r"\[Next page of this list: (\S+?)\]", m.get("content") or "") if m.get("role") == "tool" else []:
            if url not in nxt:
                nxt.append(url)


def harvest_queries(task, messages):
    queries = task.setdefault("queries", [])
    queries += [q for a in tool_args(messages, "web_search") if (q := (a.get("query") or "").strip()) and q.lower() not in
                {x.lower() for x in queries}]


SITES = {"internshala": "internshala.com", "wellfound": "wellfound.com", "unstop": "unstop.com", "linkedin": "linkedin.com",
         "naukri": "naukri.com", "indeed": "indeed.com", "glassdoor": "glassdoor.com", "github": "github.com"}


def sources_of(prompt):
    """Places the task names, as search hints (a default list would only mislead tasks that are not about jobs)."""
    low = prompt.lower()
    out = [f"put site:{d} in your web_search query" for k, d in SITES.items() if k in low]
    return out + (["look for a company's own careers page, not a job board"] if "careers" in low else [])


def turn_prompt(task):
    """A /regular task is the same request every round, plus the names of what is already in the notes file."""
    note = round_note(task)
    return f"{task['prompt']}\n\n{note}" if note else task["prompt"]


def round_note(task):
    """What a repeating job adds under the request each round ('' for a one-off job). It goes in as a hint, so the agent's
    checks on what the user wrote (an address they gave must be fetched) never read the addresses listed here."""
    if not task.get("regular"):
        return ""
    seen = "; ".join(task["items"][-REGULAR_REMEMBER:]) or "nothing yet"
    skipped = "; ".join(f"{n} ({task.get('skip_why', {}).get(n, 'failed')})" for n in task.get("skipped", [])) or "none"
    used, queries, sources = task.get("used_pages", [])[-10:], task.get("queries", [])[-10:], sources_of(task["prompt"])
    from .tools import norm_url
    gone = {norm_url(u) for u in task.get("used_pages", [])}
    more = [u for u in task.get("next_pages", []) if norm_url(u) not in gone][-3:]
    extra = ((f" Pages already used up, do not open again: {'; '.join(used)}." if used else "") +
             (f" Next pages of those lists, not used yet: {'; '.join(more)}." if more else "") +
             (f" Searches already run, use a different one: {'; '.join(queries)}." if queries else "") +
             (f" This round: {sources[stats_of(task)['rounds'] % len(sources)]}." if sources else ""))
    fields = requested_fields(task["prompt"]) if SHEET_RE.search(task["prompt"]) else []
    if fields:                      # shown before the first answer, not only after a bad one
        extra += " Answer in exactly this form, nothing else:\nITEM: <short name>\n" + "\n".join(f"{f}: ..." for f in fields) + "\n"
    return (f"(Repeating job. Do exactly ONE new item this round, then stop. Actually open its page "
            "(fetch_url, or its README/API with http_request) and write it up in detail: what it is, its main features, "
            "how it works, popularity or numbers, and what is notable. If the page is empty, blocked or an error, pick a "
            "different item in the same round. Start your final answer with a line 'ITEM: <short name>'. "
            + ("Then give each detail on its own line written as '<field name>: <what you found>' (for example 'Price: 20'), "
               "using exactly the field names the task asks for, in that order (if it names none, pick short ones), because "
               "the details go into a spreadsheet row. " if SHEET_RE.search(task["prompt"]) else "")
            +
            f"Already covered, do not repeat: {seen}. Failed earlier, do not retry: {skipped}.{extra})")


def opened_a_page(messages):
    """True if fetch_url / http_request returned real content (a web_search list of links is not a page)."""
    names = {}
    for x in messages:
        if x.get("role") == "assistant":
            names = {c["id"]: c["function"]["name"] for c in x.get("tool_calls") or []}
        elif x.get("role") == "tool" and names.get(x.get("tool_call_id")) in ("fetch_url", "http_request"):
            text = x.get("content") or ""
            if len(text) >= MIN_PAGE_CHARS and not text.lstrip().startswith("Error"):
                return True
    return False


FIELDS_RE = re.compile(r"(?:lines|columns|fields|headers|details)\s*:\s*([^.\n]+)", re.I)


def requested_fields(prompt):
    """Field names the task lists after a cue like 'details as lines:' ('' when it lists none)."""
    m = FIELDS_RE.search(prompt)
    names = [x.strip(" .") for x in re.split(r",|\band\b", m.group(1))] if m else []
    return [n for n in names if 0 < len(n) <= 30] if len(names) >= 3 else []


def good_item(answer, messages, fields=(), sheet=False):
    """(ok, name, why not). ok needs an ITEM line, a real write-up, and an opened page behind it."""
    m = re.search(r"ITEM:\s*(.+)", answer)
    name = (m.group(1) if m else answer.strip().splitlines()[0] if answer.strip() else "(no answer)")[:80].strip()
    why = ("stopped early" if answer.startswith("(stopped") else "no ITEM line" if not m else
           f"answer too short ({len(answer)} chars)" if len(answer) < MIN_ITEM_CHARS and not sheet else   # a row of short fields is fine
           "no page was opened" if not opened_a_page(messages) else
           "no 'field: value' lines to put in a row" if sheet and len(parse_row(answer)) < 2 else
           "missing the requested fields" if fields and sum(f.lower() in answer.lower() for f in fields) < len(fields) / 2 else "")
    return not why, name, why


NUDGE_REJECTED = ("'{name}' cannot be used: {why}. Pick a DIFFERENT item from the pages you already opened (or open "
                  "another page) and answer again in the same form. Do not name '{name}' again.")
NUDGE_REPEAT = ("'{name}' cannot be used: {why}. Do not name it again, and do not open the pages you already opened. "
                "Search for a NEW page (a different query or site) and answer again in the same form.")
NUDGE_FORMAT = ("That is not the form I need. Reply now with ONE item taken from the pages you opened: the first line "
                "'ITEM: <short name>', then one '<field name>: <what you found>' line per field the task asked for, no other text.")


THRESH_RE = re.compile(r"\b(above|over|more than|greater than|exceeding|at least|minimum of)\s*(?:rs\.?|inr|₹|\$|€)?\s*"
                       r"([\d,]+(?:\.\d+)?)\s*(k|lakhs?|lacs?)?", re.I)
MONEY_RE = re.compile(r"stipend|salary|pay|price|cost|fee|compensation|package", re.I)
AMOUNT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?|lacs?|lpa)?", re.I)
UNIT = {"k": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "lpa": 1e5}
MONTHLY_RE = re.compile(r"per month|a month|/\s*month|monthly|/mo\b", re.I)
YEARLY_RE = re.compile(r"lpa|per annum|\bp\.a\.|/\s*(?:year|yr|annum)|per year|a year|yearly|annual|ctc", re.I)
YEAR_RE = re.compile(r"\b(?:19|20)\d\d\b")
ELIGIBLE_RE = re.compile(r"eligib|batch|graduat|passing|year of", re.I)


LAKH_RE = re.compile(r"(\d)\s*L\b")                                                       # '1L' -> '1 lakh'
RANGE_RE = re.compile(r"(\d[\d,.]*)\s*(?:-|–|—|to)\s*(\d[\d,.]*)\s*(k|lakhs?|lacs?|lpa)\b", re.I)   # '6-8 LPA': the unit is on the 2nd number


def money_text(text):
    """A text with '1L' and '6-8 LPA' spelled so AMOUNT_RE reads them: '1 lakh', '6 LPA - 8 LPA'."""
    return RANGE_RE.sub(lambda m: f"{m.group(1)} {m.group(3)} - {m.group(2)} {m.group(3)}", LAKH_RE.sub(r"\1 lakh", text or ""))


def parse_amount(text):
    """The first amount in a text as a number ('₹50,000/month' 50000, '1.25 Lakhs' 125000); a range gives its lower end."""
    m = AMOUNT_RE.search(money_text(text))
    return float(m.group(1).replace(",", "")) * UNIT.get((m.group(2) or "").lower(), 1) if m else None


def content_problem(task, answer, results_dir):
    """Checks on what an item says, beyond its shape: not tried before, a number the task requires, not already in the sheet."""
    if _name_key_in(first_item_name(answer), task):
        return "already filed or rejected earlier"
    if not SHEET_RE.search(task["prompt"]):
        return ""
    row = parse_row(first_item(answer))
    years = set(YEAR_RE.findall(task["prompt"]))       # 'the 2028 batch': a row that names other years only is out
    who = next((k for k in row if ELIGIBLE_RE.search(k)), None)
    if years and who and YEAR_RE.search(row[who]) and not years & set(YEAR_RE.findall(row[who])):
        return f"{who} '{row[who][:60]}' does not include {', '.join(sorted(years))}"
    t = THRESH_RE.search(task["prompt"])
    money = next((k for k in row if MONEY_RE.search(k)), None)
    if t and money:
        need = float(t.group(2).replace(",", "")) * UNIT.get((t.group(3) or "").lower(), 1)
        got = parse_amount(row[money])
        if got is None:
            return f"{money} '{row[money][:40]}' is not a figure"
        if MONTHLY_RE.search(task["prompt"]) and YEARLY_RE.search(row[money]):
            got /= 12                      # '3.5 LPA' against 'per month': compare like with like
        if got < need or (got == need and t.group(1).lower() != "at least" and t.group(1).lower() != "minimum of"):
            return f"{money} {got:,.0f} is not {t.group(1).lower()} {need:,.0f}"
    from .tools import norm_url
    link = re.search(r"https?://\S+", next((row[k] for k in row if k.lower() in LINK_KEYS), ""))
    if link and norm_url(link.group(0)) in {norm_url(u) for u in task.get("used_pages", []) + task.get("links", [])}:
        return "link is a listing page, not the posting; open the posting and give its own address"
    path = doc_base(task, results_dir).with_suffix(".xlsx")
    if path.exists():
        from openpyxl import load_workbook
        ws = load_workbook(path).active
        head = [c.value for c in ws[1]]
        key = lambda r: next((str(v).strip().lower() for h, v in zip(head, r) if h and str(h).lower() in ("link", "url") and v),
                             " | ".join(str(v).strip().lower() for v in r[:2]))
        mine = key([row.get(h, "") for h in head]) if head else ""
        if mine and any(key(r) == mine for r in ws.iter_rows(min_row=2, values_only=True)):
            return "already in the sheet"
    return link_problem(task, row, money if t else None, years)


LINK_KEYS = ("link", "url", "apply link", "posting link", "source")


def fetch_page(url):
    """The page text, or '' when it will not open (tried three times: this laptop's DNS drops out now and then)."""
    from .tools import Toolbox
    for attempt in range(3):
        try:
            text = Toolbox(folder()).fetch_url(url)
            if len(text) > 200:
                return text
        except Exception:  # noqa: BLE001
            pass
        time.sleep(5 * (attempt + 1))
    return ""


def link_problem(task, row, money, years):
    """Open the row's link ourselves: the posting must be there, with the pay figure and the year the task asks for.
    This is what keeps a row honest when the model mixes up postings or copies a number from the wrong one."""
    link = next((row[k] for k in row if k.lower() in LINK_KEYS), "")
    url = re.search(r"https?://\S+", link)
    if not url:
        wanted = [f.lower() for f in requested_fields(task["prompt"])]
        return f"no web link given ({link[:40] or 'empty'})" if any(f in LINK_KEYS for f in wanted) else ""
    page = fetch_page(url.group(0).rstrip(").,>"))
    if not page:
        return f"its link {url.group(0)[:80]} did not open"
    if money:
        stated = parse_amount(row[money])
        on_page = {float(m.group(1).replace(",", "")) * UNIT.get((m.group(2) or "").lower(), 1)
                   for m in AMOUNT_RE.finditer(money_text(page)) if m.group(1).strip(",")}
        if not any(abs(v - stated) <= stated * 0.01 for v in on_page):
            return f"its link does not show the {money.lower()} {row[money][:30]!r}; the figure must come from the posting itself"
    if years and not any(y in page for y in years):
        return f"its link does not mention {', '.join(sorted(years))}"
    return ""


from .desktop import OFFLINE_RE, network_up  # noqa: E402 - tests patch tasks.network_up


def offline_failure(messages):
    """True when the turn's tool results show DNS or connection errors and the network really is down."""
    return any(m.get("role") == "tool" and OFFLINE_RE.search(str(m.get("content"))) for m in messages) and not network_up()


def first_item_name(answer):
    m = re.search(r"ITEM:\s*(.+)", answer)
    return m.group(1).strip(" *") if m else ""


def _name_key_in(name, task):
    """True when an item with (nearly) this name was already filed or rejected in this task."""
    from .tools import _name_key
    key = _name_key(name)
    return bool(key) and any(_name_key(n) == key for n in task.get("items", []) + task.get("skipped", []))


def first_item(answer):
    """The model sometimes lists several items in one reply; a round files only the first."""
    starts = [m.start() for m in re.finditer(r"^\W*ITEM:", answer, re.M)]
    return answer[:starts[1]] if len(starts) > 1 else answer


def add_item(task, answer, results_dir):
    """Append one finished item to the task's notes file; the conversation that produced it can then be dropped."""
    answer = first_item(answer)   # one item per round
    m = re.search(r"ITEM:\s*(.+)", answer)
    name = (m.group(1) if m else answer.strip().splitlines()[0])[:80].strip(" *")
    task["items"].append(name)
    stats_of(task)["filed"] += 1
    link = re.search(r"https?://\S+", next((v for k, v in parse_row(answer).items() if k.lower() in LINK_KEYS), ""))
    if link:
        task.setdefault("links", []).append(link.group(0).rstrip(").,>"))
    out = doc_base(task, results_dir).with_suffix(".md")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "a", encoding="utf-8") as f:
        f.write(f"\n## {len(task['items'])}. {name}\n\n{answer.strip()}\n")
    task["result_file"] = str(out)
    if SHEET_RE.search(task["prompt"]):
        task["sheet_file"] = str(add_row(out.with_suffix(".xlsx"), answer, sheet_name(task["prompt"])))


def parse_row(answer):
    """{column: value} from the 'field: value' lines of an answer (markdown bold is stripped)."""
    answer = PAIR_RE.sub(lambda m: f"{m.group(1)}: {m.group(2)}", answer)   # 'Label: Batch' then 'Value: 2028' means 'Batch: 2028'
    answer = re.sub(r"\[[^\]]*\]\((https?://[^)\s]+)\)", r"\1", answer)    # '[Apply](https://...)' keeps the address
    row = {k.strip().title(): v.strip(" *") for k, v in LABEL_RE.findall(answer) if k.strip().upper() != "ITEM"}
    return {k: v for k, v in row.items() if v}


def add_row(path, answer, title=""):
    """One 'Label: value' line per column. The harness writes the row, so the model never edits a workbook."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    row = parse_row(answer)
    wb = load_workbook(path) if path.exists() else Workbook()
    ws = wb.active
    if title:
        ws.title = title[:31]           # Excel's limit for a sheet name
    header = [c.value for c in ws[1] if c.value]
    header += [k for k in row if k not in header]       # new labels become new columns on the right
    for i, h in enumerate(header, 1):
        ws.cell(1, i, h).font = Font(bold=True)
        ws.column_dimensions[get_column_letter(i)].width = 40 if h in ("Link", "Apply", "Skills") else 22
    ws.append([row.get(h, "") for h in header])
    ws.freeze_panes = "A2"
    wb.save(path)
    return path


def _target(args):
    """What a tool call is about, for the job log: the address, query, path or command."""
    for key in ("url", "query", "path", "command", "name"):
        if args and args.get(key):
            return str(args[key])[:140]
    return str(args)[:140]


def run_one(task, make_agent, hints_for, say, results_dir=None, sleep=time.sleep, ensure=None):
    """Work on one task until it is done, failed or cancelled. Safe to interrupt at any point."""
    job_log = (results_dir or folder()) / f"{task['id']}-{_slug(task['prompt'])}.log.txt"

    def log(m):
        line = f"{time.strftime('%H:%M:%S')} {m}"
        task["log"].append(line)
        line = f"{time.strftime('%m-%d')} {line}"       # the file spans days; the short log in the task does not need it
        say(f"[{task['id']}] {m}")
        try:                       # a plain file you can open (or tail) while the job runs
            job_log.parent.mkdir(parents=True, exist_ok=True)
            with open(job_log, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    task["log_file"] = str(job_log)
    if not task.get("regular") and not task["messages"] and try_quick(task, say):      # /bg and phone requests too
        return task
    from . import phone_extras
    if not task["messages"] and (extra := phone_extras.parse(task["prompt"])) and extra[0] == "claude":
        log("handing the request to Claude Code")
        ok, text = phone_extras.run_claude(extra[1])
        task["status"], task["answer"] = ("done" if ok else "failed"), text
        log(f"Claude {'finished' if ok else 'failed'}: {text[:120]}")
        save(task)
        return task
    from . import research
    if "research_job" not in task:          # also jobs queued before research.py existed
        task["research_job"] = research.applies(task["prompt"])
    if task["research_job"] and not task.get("research") and (ask_back := research.question(task["prompt"])):
        task["status"], task["answer"] = "failed", ask_back
        log("the request points at something it did not give; asking which")
        save(task)
        return task

    def journal(messages):
        latest = load(task["id"]) or {}
        if latest.get("status") == "cancelled":
            raise Cancelled()
        task["messages"] = messages
        save(task)
        urgent()

    def urgent():
        if task.get("regular") and request_waiting():
            raise Yielded()             # a request is waiting: park this repeating job here and carry on with it later

    def check_in():
        if (load(task["id"]) or {}).get("status") == "cancelled":
            raise Cancelled()
        urgent()

    def rest_interrupted():
        return ((load(task["id"]) or {}).get("status") == "cancelled" or request_waiting()
                or any(t["status"] == "queued" and t.get("regular") and t["id"] != task["id"] for t in all_tasks()))

    from . import wa_inbox
    if not task.get("regular") and not task["messages"] and wa_inbox.send_request(task["prompt"]):
        from .harvest import llm_ask
        result = wa_inbox.send_by_form(task["prompt"], llm_ask(make_agent().llm, wa_inbox.SEND_SYSTEM, wa_inbox.SEND_SCHEMA, 200))
        if result is not None:          # else the tool loop below takes it
            task["status"], task["answer"] = ("failed" if result.startswith("Error") else "done"), result
            log(f"send files: {result[:160]}")
            save(task)
            return task
    while True:
        agent = make_agent()
        agent.journal = journal
        governor = getattr(agent.llm, "governor", None)
        if governor is not None:        # also while paused for your apps, or halfway through a reply
            governor.interrupt = urgent
        if task.get("gtask") or task.get("wa"):           # asked from the phone: approvals are asked there too
            agent.confirm = phone_confirm(agent.confirm, log, wa=bool(task.get("wa")))
        if task.get("regular") and hasattr(agent, "toolbox"):
            why = task.get("skip_why", {})
            agent.toolbox.fetched = set()
            agent.toolbox.used_pages = task.setdefault("used_pages", [])     # the same list, so pages added mid-round count at once
            agent.toolbox.avoid = [(n, "already filed") for n in task.get("items", [])] + \
                                  [(n, why.get(n, "rejected")) for n in task.get("skipped", [])]
        if hasattr(agent.llm, "on_pause"):           # a GovernedLLM: note pauses in the task's log
            def on_pause(reason):
                task["pauses"] += 1
                log(f"paused: {reason}")
            agent.llm.on_pause = on_pause
        waited_before = getattr(agent.llm, "waited", 0.0)
        task["status"] = "running"
        save(task)
        def on_tool(n, a):
            s = stats_of(task)
            s["searches"] += n == "web_search"
            s["pages"] += n in ("fetch_url", "http_request")
            log(f"{n}: {_target(a)}")
        started = time.monotonic()
        hooks = dict(on_tool=on_tool,
                     on_result=lambda n, r: log(f"  -> {len(r)} chars: {' '.join(r.split())[:140] if r.strip() else '(no output)'}"),
                     on_retry=lambda why: log(f"retrying: {why}"))
        use_harvest = bool(task.get("regular") and task.get("harvest"))     # code picks the sources; the model only fills in a page's fields
        use_research = bool(task.get("research_job")) and not use_harvest   # code does the steps; the model plans searches and judges pages
        made_before = agent.toolbox.snapshot() if hasattr(agent, "toolbox") and not task.get("regular") else None
        try:
            if ensure and not use_harvest:
                ensure()
            if use_harvest:
                check_in()
                from . import harvest
                base_ask = harvest.llm_ask(agent.llm)

                def ask(text):
                    if ensure:
                        ensure()                # the server is only needed once a page has to go to the model
                    return base_ask(text)
                filed = harvest.run_round(task, results_dir, log, llm=agent.llm, budget_s=HARVEST_BUDGET, between=check_in, ask=ask)
            elif use_research:
                check_in()
                filed = research.run_round(task, results_dir, log, llm=agent.llm, between=check_in, sleep=sleep)
            elif task["messages"]:
                log("resuming from the last saved step")
                answer, _ = agent.resume(task["prompt"], task["messages"], **hooks)
            else:
                log("starting")
                stats_of(task)["rounds"] += 1
                notes = [round_note(task), hints_for(task["prompt"]) if hints_for else ""]
                answer, _ = agent.run(task["prompt"], hints="\n\n".join(n for n in notes if n), **hooks)
        except Cancelled:
            say(f"[{task['id']}] cancelled")
            return load(task["id"])
        except Yielded:
            task["status"] = "queued"
            log("stepping aside for a waiting request; will carry on from here afterwards")
            save(task)
            return task
        except KeyboardInterrupt:
            log("worker stopped; the task will resume from here next time")
            raise
        except Exception as e:  # noqa: BLE001 - a dead server, a dropped connection: wait and carry on
            task["errors"] += 1
            task["messages"] = agent.messages
            if task["errors"] >= MAX_ERRORS:
                task["status"], task["answer"] = "failed", f"(gave up after {task['errors']} errors; last: {e})"
                log(task["answer"])
                break
            wait = min(600, 15 * 2 ** task["errors"])
            log(f"error ({type(e).__name__}: {str(e)[:120]}); retrying in {wait}s from the last saved step")
            save(task)
            sleep(wait)
            started += wait             # the retry wait is not working time
            continue
        finally:                        # working time: model and tools, not the waits for a game or between items
            stats_of(task)["active_s"] += max(0.0, time.monotonic() - started - (getattr(agent.llm, "waited", 0.0) - waited_before))
        task["messages"] = agent.messages
        task["paused_s"] += getattr(agent.llm, "waited", 0.0) - waited_before
        if use_research and not task.get("regular"):
            task["errors"] = 0
            if stats_of(task)["rounds"] < research.ROUNDS:
                save(task)
                continue
            task["status"], task["answer"] = "done" if task["research"]["found"] else "failed", research.answer(task)
            log(task["status"])
            break
        if use_research and filed:
            first_to_phone(task, research.answer(task), task.get("doc_file"))
        elif use_harvest and filed:
            first_to_phone(task, f"First one saved: {task['items'][-1]}", task.get("sheet_file") or task.get("result_file"))
        if use_harvest or use_research:
            task["errors"] = 0
            for resting in (False, True):           # decide before the rest and again after it: a cancel made during the rest must not be saved over
                if resting:
                    rest = REGULAR_GAP if filed else HARVEST_REST
                    for _ in range(max(1, rest // 30)):     # in slices, so a cancel or a waiting request is noticed
                        sleep(30)
                        if rest_interrupted():
                            break
                if rest_interrupted():
                    if (load(task["id"]) or {}).get("status") == "cancelled":
                        say(f"[{task['id']}] cancelled")
                        return load(task["id"])
                    task["status"], task["turn_at"] = "queued", time.time()   # a request or another job waits: step aside
                    save(task)
                    return task
                save(task)
            continue
        if answer.startswith("(stopped: too many tool steps") and task["rounds"] + 1 < MAX_ROUNDS:
            task["rounds"] += 1
            log("used its step budget; continuing")
            continue
        task["errors"] = 0
        if task.get("regular"):           # one item done: file it, forget the conversation, go again
            if (load(task["id"]) or {}).get("status") == "cancelled":
                say(f"[{task['id']}] cancelled")
                return load(task["id"])
            fields = requested_fields(task["prompt"]) if SHEET_RE.search(task["prompt"]) else []
            ok, name, why = good_item(answer, agent.messages, fields, bool(SHEET_RE.search(task["prompt"])))
            if not ok and offline_failure(agent.messages):         # no network is not the item's fault: wait, then redo it
                log("the network is down; waiting for it instead of counting a failed item")
                while not network_up():
                    if (load(task["id"]) or {}).get("status") == "cancelled":
                        say(f"[{task['id']}] cancelled")
                        return load(task["id"])
                    sleep(30)
                task["messages"], task["nudges"] = [], 0
                log("the network is back; trying the item again")
                save(task)
                continue
            if not ok and task.get("nudges", 0) < MAX_NUDGES and not answer.startswith("(stopped"):
                opened = opened_a_page(agent.messages)           # searched only -> open a result; opened -> answer properly
                note_reason(task, "wrong answer form" if opened else "only searched", candidate=False)
                task["nudges"] = task.get("nudges", 0) + 1
                task["messages"] = agent.messages + [{"role": "user", "content": (NUDGE_FORMAT + (f" Use exactly these field names, one per line: {', '.join(fields)}." if fields else ""))
                                                  if opened else NUDGE}]
                log("answer is not in the required form; asking again" if opened else "only searched, no page opened; asking it to open one")
                save(task)
                continue
            if ok:
                why = content_problem(task, answer, results_dir)
                ok = not why
                if not ok and task.get("nudges", 0) < MAX_NUDGES:
                    task["nudges"] = task.get("nudges", 0) + 1
                    skip(task, name, why)
                    note_reason(task, why)
                    repeat = "already filed or rejected" in why or "already in the sheet" in why     # a repeat: its pages are used up
                    if repeat:
                        use_up_pages(task, agent.messages)
                    task["messages"] = agent.messages + [{"role": "user", "content": (NUDGE_REPEAT if repeat else NUDGE_REJECTED).format(name=name, why=why)}]
                    log(f"item rejected ({name}): {why}; asking for a different one from {'a new page' if repeat else 'the same pages'}")
                    save(task)
                    continue
            if ok:
                use_up_pages(task, agent.messages)
            harvest_queries(task, agent.messages)
            task["messages"], task["rounds"], task["nudges"] = [], 0, 0
            if not ok:                    # empty page, blocked site, thin answer: note it and move on to a different item
                task["bad_turns"] += 1
                skip(task, name, why)
                note_reason(task, why)
                log(f"item failed ({name}): {why}; trying another. The answer began: {' '.join(answer.split())[:160]!r}")
                if task["bad_turns"] >= MAX_BAD_TURNS:     # a repeating job runs until cancelled: cool off, then keep trying
                    log(f"{task['bad_turns']} failed items in a row; resting {BAD_REST // 60} min, then trying again")
                    task["bad_turns"] = 0
                    save(task)
                    sleep(BAD_REST)
            else:
                task["bad_turns"] = 0
                note_reason(task, "")
                add_item(task, answer, results_dir)
                log(f"item {len(task['items'])} saved: {task['items'][-1]}")
                first_to_phone(task, f"First one saved: {task['items'][-1]}", task.get("sheet_file") or task.get("result_file"))
            if request_waiting():
                task["status"] = "queued"      # something else is waiting: step aside after this item, come back later
                save(task)
                return task
            save(task)
            sleep(REGULAR_GAP)
            continue
        task["status"] = "failed" if answer.startswith("(stopped") else "done"
        task["answer"] = answer
        if made_before is not None:         # files this job made or changed, so "send me the doc" finds one made by run_python too
            task["made_files"] = [p for p, m in agent.toolbox.snapshot().items() if made_before.get(p) != m][:20]
        from .agent import wants_desktop_action
        if task["status"] == "done" and wants_desktop_action(task["prompt"]) and not any(m.get("tool_calls") for m in agent.messages):
            task["status"], task["answer"] = "failed", f"No tool was used, so nothing was done. The model said: {answer[:200]}"
        log(f"{task['status']}")
        break
    save(task)
    if results_dir is not None and not task.get("regular"):   # a repeating task's notes file is its result
        task["result_file"] = str(write_result(task, results_dir))
        save(task)
    return task


def first_to_phone(task, text, file=None):
    """A repeating job never ends, so a job asked from the phone gets its first result once; the file keeps growing."""
    if task.get("wa") and not task.get("delivered"):
        from . import wa_inbox
        wa_inbox.queue_message(f"{text}\n\nI'll keep adding to it.", [Path(file)] if file else [])
        task["delivered"] = True


class Cancelled(Exception):
    pass


class Yielded(Exception):
    pass


GOOGLE_EVERY = 20        # seconds between looks at the Google Tasks list (about 4,300 calls a day; the free quota is 50,000)


def phone_confirm(base, log, wa=False):
    """For a request that came from the phone: a call that needs the user's yes (a WhatsApp message, a new folder to write in) is asked as a
    Google Task (or, with ``wa``, in the WhatsApp chat) and waits up to 10 minutes for  jarvis yes. Everything else is
    decided as before."""
    refused = []

    def confirm(name, args):
        from .tools import always_ask, lookup_key
        if not always_ask(name, args):
            return base(name, args) if base else True
        if refused:                     # you said no: the model trying again does not ask again
            log("already refused in this job; not asking again")
            return False
        from . import gtasks, wa_inbox
        from .tools import describe_approval
        summary, details = describe_approval(name, args)
        log(f"asking for approval on {'WhatsApp' if wa else 'Google Tasks'}: {summary}")
        try:
            ok = wa_inbox.ask_approval(summary, details) if wa else gtasks.ask_approval(lookup_key, summary, details)
        except Exception as e:  # noqa: BLE001 - offline: no approval, so nothing is sent
            log(f"could not ask for approval ({type(e).__name__}: {str(e)[:100]}); not sending")
            return False
        log("approved on the phone" if ok else "not approved; not sending")
        if not ok:
            refused.append(details)
        return ok
    return confirm


def listener_control(command):
    """Phone versions of the listening phrases: stop the mic (the same 'step aside' file the terminal chat uses), start the
    background listener, or ask the open terminal chat to quit (it watches exit.request)."""
    from . import voice
    if command == "/listen off":
        pid = voice.running_pid()
        if not pid:
            return "Nothing was listening."
        voice.stop_path().write_text(str(pid))
        end = time.time() + 5
        while time.time() < end and voice.running_pid() == pid:
            time.sleep(0.2)
        voice.stop_path().unlink(missing_ok=True)
        return "Stopped listening."
    if command == "/listen on":
        return "Already listening." if voice.running_pid() else f"Started listening (pid {voice.start_service()})."
    voice.exit_request_path().write_text(str(time.time()))
    return "Asked jarvis to exit."


def try_quick(task, say):
    """A simple desktop command (lock the PC, play a song, open an app, stop listening) is done at once with no model.
    Returns True when it was handled; the task is then done or failed."""
    from . import commands, voicemodes
    from . import phone_extras
    prompt = task["prompt"]
    mode = voicemodes.parse(prompt)
    extra = phone_extras.parse(prompt)
    if extra and extra[0] == "claude":       # can take many minutes: run_one does it, not the inbox poller
        return False
    try:
        if extra:
            ok, result = phone_extras.handle(*extra)
            result = result if ok else f"Error: {result}"
        elif mode and mode[0] in ("/listen off", "/listen on", "/exit"):
            result = listener_control(mode[0])
        else:
            cmd = commands.parse(prompt)
            if cmd is None:
                return False
            result = commands.run(cmd)
    except Exception as e:  # noqa: BLE001 - a failed quick command is reported, not retried with the model
        result = f"Error: {type(e).__name__}: {str(e)[:120]}"
    task["answer"] = result
    task["status"] = "failed" if result.startswith(("Error", "Could not")) else "done"
    task["log"].append(f"{time.strftime('%H:%M:%S')} quick command: {result}")
    say(f"[{task['id']}] quick command, no model: {result}")
    save(task)
    return True


def sync_google(say):
    """One pass: queue every new  jarvis "..."  task, and hand finished answers back as Google Tasks."""
    from . import gtasks
    from .tools import lookup_key
    if not gtasks.has_credentials(lookup_key):
        return
    seen = gtasks.load_seen()
    for gid, lid, prompt in gtasks.prompts_waiting(lookup_key):
        if gid in seen:
            continue
        task = add(prompt)
        task["gtask"] = {"id": gid, "list": lid}
        save(task)
        gtasks.mark_seen(gid)           # after the task is on disk: a crash in between repeats the job, never loses it
        say(f"google task -> queued {task['id']}: {prompt[:80]}")
        try:                            # the phone shows the request was picked up (jobs 21 to 33 were the same request sent many times)
            gtasks.note(lookup_key, task["gtask"], f"queued as job {len(all_tasks())}")
        except Exception as e:  # noqa: BLE001 - only the courtesy note failed; the job is queued
            say(f"could not write the queued note: {type(e).__name__}")
        try_quick(task, say)            # a simple command runs now, ahead of the queue and without the model
    for task in all_tasks():
        if task.get("gtask") and task["status"] in ("done", "failed") and not task.get("delivered"):
            gtasks.deliver(lookup_key, task["gtask"], task["prompt"], task["answer"], task["status"] == "done")
            task["delivered"] = True
            save(task)
            say(f"google task <- answer for {task['id']} delivered and the request ticked off")


WA_ANSWER_CHARS = 3500   # a longer answer is cut in the chat and sent whole as a file


def sync_whatsapp(say, rows, bases=()):
    """One pass over the self chat's parsed rows (wa_inbox.parse_rows): queue each new  jarvis ...  request and tell the chat,
    then hand finished answers (and the files they asked for) to the outbox. The first ever pass only notes what is
    already there, so old messages never run."""
    from . import wa_inbox
    seen = wa_inbox.load_seen()
    if seen is None:
        wa_inbox.mark_seen([r["id"] for r in rows])
        say(f"whatsapp -> first look at the chat: {len(rows)} old messages noted, none run")
        return
    for r in rows:
        if r["id"] in seen:
            continue
        if r["kind"] == "reply":           # a yes or no: it answers an open question, otherwise it is nothing (never a job)
            used = wa_inbox.take_reply(r["prompt"], wa_inbox.when_of(r["when"]))
            say(f"whatsapp -> {'answer to a question' if used else 'a reply with no open question, ignored'}: {r['prompt'][:20]}")
        elif r["kind"] == "stale":
            wa_inbox.queue_message(wa_inbox.skip_message(r))
            say(f"whatsapp -> skipped an old request: {r['prompt'][:80]}")
        elif r["kind"] == "request":
            task = add(r["prompt"])
            task["wa"] = {"msg_id": r["id"]}
            save(task)
            wa_inbox.mark_seen([r["id"]])      # after the task is on disk: a crash in between repeats the job, never loses it
            say(f"whatsapp -> queued {task['id']}: {r['prompt'][:80]}")
            if not try_quick(task, say):       # a simple command runs now and its answer goes out with the others below
                wa_inbox.queue_message(f"Queued as job {len(all_tasks())}: {r['prompt'][:80]}")
        wa_inbox.mark_seen([r["id"]])
    for task in all_tasks():
        if task.get("wa") and task["status"] in ("done", "failed") and not task.get("delivered"):
            text, files = wa_reply(task, bases)
            wa_inbox.queue_message(text, files)
            task["delivered"] = True
            save(task)
            say(f"whatsapp <- answer for {task['id']} queued")


def wa_reply(task, bases=()):
    """(text, files) for a finished job: the answer, cut when long, and the files the request asked for."""
    from . import wa_inbox
    ok = task["status"] == "done"
    answer = (task.get("answer") or "(no answer)").strip()
    files, left_out = wa_inbox.pick_files(task, bases)
    if len(answer) > WA_ANSWER_CHARS:
        whole = Path(task["result_file"]) if task.get("result_file") and Path(task["result_file"]).is_file() else None
        if whole is None and bases:
            whole = Path(bases[0]) / f"{task['id']}-answer.md"
            whole.parent.mkdir(parents=True, exist_ok=True)
            whole.write_text(answer, encoding="utf-8")
        answer = answer[:WA_ANSWER_CHARS] + ("\n... (the full answer is attached)" if whole else "\n... (cut)")
        files = files + [whole] if whole else files
    notes = []
    if wa_inbox.wants_files(task.get("prompt")):
        if not files:
            notes.append("No file was found to send.")
        elif left_out:
            notes.append(f"{left_out} file{'s' if left_out > 1 else ''} left out (too big, too many, or private).")
    head = f"{'✅' if ok else '❌'} {task['prompt'][:60]}"
    return "\n\n".join([head, answer, *notes]), files


def _google_loop(say, every):
    while True:
        try:
            sync_google(say)
        except Exception as e:  # noqa: BLE001 - offline or a bad token must not stop the worker; try again next time
            if "refused the refresh token" in str(e):       # a revoked login never heals by itself: say it once, stop asking
                say("google tasks: the login was revoked, so Google Tasks is off until the worker restarts with a new token")
                return
            say(f"google tasks sync failed: {type(e).__name__}: {str(e)[:150]}")
        time.sleep(every)


def work(make_agent, hints_for, say, results_dir=None, once=False, idle=None, sleep=time.sleep, ensure=None, google_every=GOOGLE_EVERY,
         wa_bases=()):
    """The standby loop. ``idle()`` is called once when the queue runs dry (the governor unloads the model there)."""
    if not claim_worker():
        say(f"another worker is already running (pid {worker_pid()})")
        return []
    if google_every and not once:
        import threading
        threading.Thread(target=_google_loop, args=(say, google_every), daemon=True).start()
    if not once:                        # requests typed in your own WhatsApp chat (switched on by  /key WHATSAPP_NUMBER <number>)
        from .tools import lookup_key
        if lookup_key("WHATSAPP_NUMBER"):
            import threading
            from . import wa_inbox
            bases = [*wa_bases, *([results_dir] if results_dir else [])]
            threading.Thread(target=wa_inbox.poll_forever, args=(say, lookup_key("WHATSAPP_NUMBER"), bases), daemon=True).start()
    done, was_busy = [], True
    try:
        while True:
            task = next_task()
            if task is None:
                if once:
                    break
                if not chat_busy():     # the terminal chat is using the model: do not unload it under it
                    if was_busy and idle:
                        idle()
                    was_busy = False
                sleep(5)
                continue
            was_busy = True
            done.append(run_one(task, make_agent, hints_for, say, results_dir, sleep=sleep, ensure=ensure))
    finally:
        release_worker()
    return done
