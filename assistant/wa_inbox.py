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
        if str(r.get("id") or "").startswith("false_"):
            pass                        # someone else's message (WhatsApp marks incoming ids false_): never run it
        elif text.startswith(BOT):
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
    out = [task[k] for k in ("sheet_file", "doc_file") if task.get(k)] + list(task.get("made_files") or [])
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


def send_file(path, note=""):
    """Queue a file, a folder's files or a pattern ('downloads/cte/*.pdf') for the owner's self chat (the send_to_phone
    tool). Private files are never sent; at most MAX_FILES go, each under MAX_FILE_MB."""
    p = Path(path).expanduser()
    if p.is_file():
        found = [p]
    elif p.is_dir() or "*" in str(path):
        from .whatsapp import resolve_files
        found = resolve_files([str(path)])
    else:
        found = []
    if not found:
        return f"Error: no file at {path}. Find it first with find_files."
    return queue_files(found, note)


def queue_files(found, note=""):
    sent, skipped = [], []
    for f in (x.resolve() for x in found):
        if SECRET_RE.search(f.name) or ".ssh" in f.parts or forge_home().resolve() in f.parents:
            skipped.append(f"{f.name} (private)")
        elif f.stat().st_size > MAX_FILE_MB * 2**20:
            skipped.append(f"{f.name} (over {MAX_FILE_MB} MB)")
        elif len(sent) < MAX_FILES:
            sent.append(f)
        else:
            skipped.append(f"{f.name} (over {MAX_FILES} files)")
    if not sent:
        return "Error: nothing was sent: " + ", ".join(skipped)
    queue_message(note or "Here " + ("is " + sent[0].name if len(sent) == 1 else f"are {len(sent)} files"), files=sent)
    left = f" Not sent: {', '.join(skipped)}." if skipped else ""
    return f"Queued {', '.join(f.name for f in sent)} for your WhatsApp; it arrives within a minute if the worker is running.{left}"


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
    // WhatsApp draws emoji as <img alt="the emoji">, which innerText leaves out: read them from alt (the robot marks our own messages)
    const plain = n => n.nodeType === 3 ? n.nodeValue : n.tagName === 'IMG' ? (n.alt || '') : n.tagName === 'BR' ? '\n'
                     : [...n.childNodes].map(plain).join('');
    const text = [...box.querySelectorAll(sel.text)].map(plain).join('\n');
    return [e.getAttribute('data-id') || '', h ? h.getAttribute('data-pre-plain-text') : '', text];
})"""


def rows_from_raw(raw):
    """[[id, header, text], ...] from the page -> the dicts parse_rows takes. Rows with no text (files, stickers) are dropped."""
    return [{"id": i, "when": (h or "").strip(), "text": (t or "").strip()} for i, h, t in raw if i and (t or "").strip()]


def read_rows(page, limit=40):
    return rows_from_raw(page.evaluate(READ_ROWS_JS, [limit, SELECTORS]))


# ---------------------------------------------------------------- the poller (wired in by tasks.work)
RELOAD_S = 6 * 3600       # the browser is reopened now and then so Chrome's memory stays small
LOW_MB, OK_MB = 500, 900      # free RAM below the first closes the browser; it comes back above the second. Below the
                              # standby governor's pause (1.2 GB), which unloads the model first: the inbox must keep listening
LOGIN_BACKOFF = 600       # seconds to wait after "WhatsApp is not linked" before looking again
STUCK_S = 900             # a look that takes longer than this is hung (the longest honest one is a 10 minute upload)
FAST = 5                 # seconds between looks while a question waits for your yes


def open_self_chat(page, number):
    """Your own chat. A link to your own number is tried first; if WhatsApp does not open it, the chat-list row marked (You)."""
    from . import whatsapp
    try:
        return whatsapp.open_chat(page, number)
    except LookupError:
        rows = page.locator(whatsapp.CHAT_ROW)
        for i in range(min(rows.count(), 15)):
            if "(You)" in rows.nth(i).inner_text():
                rows.nth(i).click()
                page.wait_for_selector(whatsapp.COMPOSER, timeout=20000)
                return whatsapp.title(page)
        raise


class Browser:
    """One headless Chrome on Jarvis's WhatsApp profile with the self chat open. Only the thread that made it may use it."""

    def __init__(self, number, lock_wait=60):
        from contextlib import ExitStack
        from playwright.sync_api import sync_playwright
        from . import whatsapp
        self.stack = ExitStack()
        try:
            self.stack.enter_context(whatsapp.profile_lock(wait=lock_wait))
            pw = self.stack.enter_context(sync_playwright())
            ctx, self.page = whatsapp._open(pw, headless=True)
            self.stack.callback(ctx.close)
            if not whatsapp._logged_in(self.page, 45):          # never a visible QR window from here: that is a manual step
                raise whatsapp.NotLoggedIn("WhatsApp is not linked any more. Ask jarvis to read a chat from the terminal "
                                           "and scan the QR code that appears.")
            time.sleep(2)
            whatsapp.dismiss_popups(self.page)
            open_self_chat(self.page, number)
        except BaseException:
            self.stack.close()
            raise
        self.opened = time.time()

    def close(self):
        self.stack.close()


def kill_profile_chrome():
    """Kill the Chrome that runs on Jarvis's WhatsApp profile (found by its profile folder, so never the user's own Chrome).
    A Playwright call that hangs cannot be stopped from another thread; without its browser it fails and the poller goes on."""
    import subprocess
    from . import whatsapp
    find = (f"Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object {{ $_.CommandLine -like '*{whatsapp.profile_dir()}*' }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True, timeout=120)


class Poller:
    """Every `every` seconds: read the self chat, queue requests, send what is in the outbox. It keeps its browser open
    between looks and lets go of it when another WhatsApp action (whatsapp.session) asks, or when RAM runs low."""

    def __init__(self, number, say, bases=(), every=WA_EVERY, make_browser=Browser, sleep=time.sleep, free_mb=None, kill=kill_profile_chrome):
        if free_mb is None:
            from .governor import free_mb
        self.number, self.say, self.bases, self.every = number, say, list(bases), every
        self.make_browser, self.sleep, self.free_mb = make_browser, sleep, free_mb
        self.browser, self.low, self.said_login, self.was_low = None, False, False, False
        self.busy_since, self.kill = None, kill

    def unstick(self):
        """Called from a second thread: a look that has run for STUCK_S holds the browser (and its lock) for ever, so
        its Chrome is killed. That happened on 2026-11-16: no phone request was read and no chat could be opened for hours."""
        if self.busy_since and time.time() - self.busy_since > STUCK_S:
            self.say("whatsapp poll: a look has been stuck for 15 minutes; closing its browser so it starts again")
            self.busy_since = None
            self.kill()
            return True
        return False

    def interval(self):
        return FAST if approval_path().exists() else self.every

    def ram_ok(self):
        mb = self.free_mb()
        if mb is not None:
            self.low = mb < (OK_MB if self.low else LOW_MB)
        return not self.low

    def close(self):
        browser, self.browser = self.browser, None
        if browser is not None:
            try:
                browser.close()
            except Exception:  # noqa: BLE001 - Chrome may already be gone; the next tick opens a fresh one
                pass

    def tick(self):
        """One look. Returns 'ok', 'yielded' (someone else is using WhatsApp) or 'low' (not enough RAM)."""
        from . import tasks, whatsapp
        if whatsapp.someone_wants_it():
            self.close()
            return "yielded"
        if not self.ram_ok():
            if self.browser is not None:
                self.say("whatsapp poll: memory is low, browser closed until it frees up")
            self.close()
            self.was_low = True
            return "low"
        if self.browser is not None and time.time() - self.browser.opened > RELOAD_S:
            self.close()
        if self.browser is None:
            if self.was_low:
                self.say("whatsapp poll: memory is back, listening again")
            self.browser = self.make_browser(self.number)
            self.said_login = self.was_low = False
        tasks.sync_whatsapp(self.say, parse_rows(read_rows(self.browser.page)), self.bases)
        self.send_outbox(self.browser.page)
        return "ok"

    def send_outbox(self, page):
        from . import whatsapp
        for path in pending():
            entry = json.loads(path.read_text(encoding="utf-8"))
            files = [Path(f) for f in entry.get("files", []) if Path(f).is_file()]
            result = whatsapp.send_here(page, entry["text"], files)
            if result.startswith("Sent") and "Problem:" not in result:
                path.unlink(missing_ok=True)
                continue
            gave_up = failed_attempt(path, result)
            self.say(f"whatsapp poll: a reply did not go out ({result[:120]})" + ("; given up on it" if gave_up else "; will retry"))
            break                                                # keep the order: later messages wait for this one

    def rest(self, seconds):
        from . import whatsapp
        waited = 0
        while waited < seconds:
            self.sleep(2)
            waited += 2
            if whatsapp.someone_wants_it():
                return

    def run(self, stop=lambda: False):
        """Never ends on its own and never raises: any failure is one line in the log and a retry after the usual wait."""
        from . import whatsapp
        while not stop():
            delay = self.every
            try:
                self.busy_since = time.time()
                state = self.tick()
                self.busy_since = None
                if state == "yielded":
                    while whatsapp.someone_wants_it():           # not before they are done, or this would win the lock back
                        self.sleep(2)
                    continue
                delay = self.interval()
            except whatsapp.NotLoggedIn as e:
                if not self.said_login:
                    self.say(f"whatsapp poll: {e}")
                    self.said_login = True
                self.close()
                delay = LOGIN_BACKOFF
            except Exception as e:  # noqa: BLE001 - a page that changed, Chrome that died, the lock busy: say it and go on
                self.say(f"whatsapp poll failed: {type(e).__name__}: {str(e).splitlines()[0][:150] if str(e) else ''}")
                self.close()
            self.busy_since = None
            self.rest(delay)
        self.close()


def poll_forever(say, number, bases=()):
    import threading
    poller = Poller(number, say, bases)

    def watch():
        while True:
            time.sleep(30)
            poller.unstick()
    threading.Thread(target=watch, daemon=True).start()
    poller.run()


# ---------------------------------------------------------------- "send me all pdfs in folder X"
# The model reads the request (any wording) and fills a small form; code finds the folder, forgiving typos, and sends.
KINDS = {"doc": ("doc", "docx"), "word": ("doc", "docx"), "ppt": ("ppt", "pptx"), "slides": ("ppt", "pptx"),
         "powerpoint": ("ppt", "pptx"), "xls": ("xls", "xlsx"), "excel": ("xls", "xlsx"), "jpg": ("jpg", "jpeg"),
         "jpeg": ("jpg", "jpeg"), "image": ("jpg", "jpeg", "png", "webp"), "photo": ("jpg", "jpeg", "png", "webp"),
         "picture": ("jpg", "jpeg", "png", "webp"), "video": ("mp4", "mkv", "mov"), "file": (), "all": ()}
SEND_SYSTEM = ("The user asks to send files from their PC. Fill the JSON form from their words only. folders: the folder "
               "names they mention, outermost first, as they wrote them (e.g. ['downloads', 'bullet_rgbd']); leave out words "
               "like 'that folder'. file_types: the kinds of file asked for as extensions (pdf, docx, jpg, ...), empty when "
               "they want every file. include_subfolders: true only if they ask for files inside subfolders too. for_me: true "
               "when the files go to the user themself (\"send me\", \"to my phone\"), false when they name another person "
               "or number.")
SEND_SCHEMA = {"type": "object", "additionalProperties": False,
               "required": ["folders", "file_types", "include_subfolders", "for_me"],
               "properties": {"folders": {"type": "array", "items": {"type": "string"}},
                              "file_types": {"type": "array", "items": {"type": "string"}},
                              "include_subfolders": {"type": "boolean"}, "for_me": {"type": "boolean"}}}
SEND_WORD_RE = re.compile(r"\b(send|share|forward|give|mail|whats ?app)\b", re.I)
FOLDER_WORD_RE = re.compile(r"\b(folders?|directory|dir|downloads?|documents?|desktop|pictures?)\b", re.I)
MAX_SCAN = 400            # files looked at in one send, so a huge folder tree does not hang the job


def send_request(prompt):
    """Cheap first look: asks to send something and mentions a folder. The model then decides what it really means."""
    return bool(SEND_WORD_RE.search(prompt or "") and FOLDER_WORD_RE.search(prompt or ""))


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def find_folder(words):
    """['download', 'bulet rgbd'] -> Downloads/bullet_rgbd. The first word may be a known folder (typos and singulars
    allowed); every next word is the closest subfolder, one or two levels down. None when nothing is close enough."""
    from rapidfuzz import fuzz
    from .desktop import FOLDER_WORDS, KNOWN_FOLDERS, known_folder
    words = [w for w in (str(x).strip() for x in words or []) if _norm(w)]
    if not words:
        return None
    names = list(KNOWN_FOLDERS) + [k for k, v in FOLDER_WORDS.items() if v in KNOWN_FOLDERS]
    first = _norm(re.sub(r"(?i)\b(my|the|folders?)\b", "", words[0]))
    best = max(names, key=lambda n: fuzz.ratio(first, _norm(n)))
    if fuzz.ratio(first, _norm(best)) >= 75:
        current, words = [known_folder(FOLDER_WORDS.get(best, best))], words[1:]
    else:
        current = [known_folder(n) for n in KNOWN_FOLDERS]
    current = [c for c in current if c and c.is_dir()]
    for word in words:
        target, picked = _norm(word), None
        for depth in (1, 2):
            kids = []
            for c in current:
                try:
                    level = [k for k in c.iterdir() if k.is_dir()]
                    kids += level if depth == 1 else [g for k in level for g in k.iterdir() if g.is_dir()]
                except OSError:
                    continue
            scored = sorted(((fuzz.ratio(target, _norm(k.name)), k) for k in kids), key=lambda x: -x[0])
            if scored and scored[0][0] >= 80:
                picked = scored[0][1]
                break
        if picked is None:
            return None
        current = [picked]
    return current[0] if len(current) == 1 else None


def send_by_form(prompt, ask):
    """One model call fills SEND_SCHEMA, code does the rest. Returns what was done, or None when the job should go to the
    normal tool loop instead (for someone else, no folder named, folder not found, the form unreadable)."""
    try:
        form = json.loads(ask(prompt))
    except Exception:  # noqa: BLE001 - a bad form just means the tool loop takes the request
        return None
    if not isinstance(form, dict) or not form.get("for_me") or not form.get("folders"):
        return None
    folder = find_folder(form["folders"])
    if folder is None:
        return None
    exts = set()
    for t in form.get("file_types") or []:
        t = _norm(str(t))
        t = t[:-1] if t.endswith("s") and len(t) > 3 else t        # pdfs -> pdf, images -> image; xls stays
        exts.update(KINDS.get(t, (t,)) if t else ())
    walk = folder.rglob("*") if form.get("include_subfolders") else folder.iterdir()
    found = []
    for f in itertools.islice(walk, MAX_SCAN):
        if f.is_file() and (not exts or f.suffix.lower().lstrip(".") in exts):
            found.append(f)
    if not found:
        kinds = ", ".join(sorted(exts)) or "files"
        return f"Error: there are no {kinds} files in {folder}."
    return f"From {folder}: " + queue_files(sorted(found))
