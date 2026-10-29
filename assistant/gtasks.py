"""Google Tasks over the REST API. Credentials (GOOGLE_CLIENT_ID / _SECRET / _REFRESH_TOKEN) come from the saved keys."""

import json
import re

import httpx

API = "https://tasks.googleapis.com/tasks/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
WRITES = {"add", "complete", "delete"}
# a task titled:  jarvis "do this"   (straight or curly quotes)
PROMPT_RE = re.compile(r"""^\s*jarvis\b[\s:,-]*["“”'‘’](.+)["“”'‘’]\s*$""", re.I | re.S)
# the same without quotes (Google Assistant and quick typing add none):  jarvis play believer. A colon is not allowed here
# and "failed"/"asks" are not either, because the titles jarvis posts itself are "Jarvis: ...", "Jarvis failed: ..." and "Jarvis asks: ..."
BARE_RE = re.compile(r"^\s*jarvis\b[\s,-]+(?!(?:failed|asks)\b)(.+?)\s*$", re.I | re.S)


def request_in(title):
    """The request in a task title  jarvis "..."  or  jarvis ..., or None for any other title."""
    m = PROMPT_RE.match(title or "") or BARE_RE.match(title or "")
    return m.group(1).strip() if m and m.group(1).strip() else None


def has_credentials(lookup_key):
    return all(lookup_key(f"GOOGLE_{k}") for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"))


def _access_token(lookup_key):
    creds = {k: lookup_key(f"GOOGLE_{k}") for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")}
    missing = [f"GOOGLE_{k}" for k, v in creds.items() if not v]
    if missing:
        raise RuntimeError(f"missing {', '.join(missing)}; save them with /key NAME value")
    resp = httpx.post(TOKEN_URL, timeout=30, data={
        "client_id": creds["CLIENT_ID"], "client_secret": creds["CLIENT_SECRET"],
        "refresh_token": creds["REFRESH_TOKEN"], "grant_type": "refresh_token"})
    if resp.status_code != 200:
        raise RuntimeError(f"Google refused the refresh token ({resp.status_code}: {resp.text[:200]}). "
                           "If the OAuth app is in Testing mode the token expires after 7 days; make a new one.")
    return resp.json()["access_token"]


def client(lookup_key):
    """call(method, path, **kw) -> parsed JSON, with a fresh access token."""
    headers = {"Authorization": f"Bearer {_access_token(lookup_key)}"}

    def call(method, path, **kw):
        r = httpx.request(method, f"{API}{path}", headers=headers, timeout=30, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"Google Tasks {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}
    return call


def run(lookup_key, action, title=None, notes=None, due=None, task_id=None, list_id=None, show_done=False):
    call = client(lookup_key)
    if action == "lists":
        items = call("GET", "/users/@me/lists").get("items", [])
        return "\n".join(f"{i['title']}  (id {i['id']})" for i in items) or "(no task lists)"
    lid = list_id or "@default"
    if action == "list":
        done = str(bool(show_done)).lower()      # finished tasks are 'hidden' once cleared, so both flags are needed
        items = call("GET", f"/lists/{lid}/tasks",
                     params={"showCompleted": done, "showHidden": done, "maxResults": 100}).get("items", [])
        return "\n".join(f"- {'[done] ' if t.get('status') == 'completed' else ''}{t.get('title') or '(untitled)'}"
                         + (f"  due {t['due'][:10]}" if t.get("due") else "") + f"  (id {t['id']})" for t in items) \
            or "(no open tasks)"
    if action == "add":
        if not title:
            return "Error: add needs a title"
        body = {"title": title, **({"notes": notes} if notes else {}),
                **({"due": f"{due[:10]}T00:00:00.000Z"} if due else {})}  # the API keeps only the date of due
        t = call("POST", f"/lists/{lid}/tasks", json=body)
        return f"Added: {t['title']} (id {t['id']})"
    if action in ("complete", "delete"):
        if not task_id:
            return f"Error: {action} needs task_id (use action list to find it)"
        if action == "complete":
            call("PATCH", f"/lists/{lid}/tasks/{task_id}", json={"status": "completed"})
            return "Marked done."
        call("DELETE", f"/lists/{lid}/tasks/{task_id}")
        return "Deleted."
    return "Error: action must be lists, list, add, complete or delete"


# ---------------------------------------------------------------- tasks that ask Jarvis to do something
def prompts_waiting(lookup_key):
    """[(google task id, list id, prompt)] for open tasks titled  jarvis "..."  in the default list."""
    items = client(lookup_key)("GET", "/lists/@default/tasks", params={"showCompleted": "false", "maxResults": 100}).get("items", [])
    return [(t["id"], "@default", r) for t in items
            if (r := request_in(t.get("title"))) and not REPLY_RE.match(r)]


# ---------------------------------------------------------------- approving from the phone
REPLY_RE = re.compile(r"^\s*(yes|y|yeah|yep|ok|okay|approve[d]?|allow|go ahead|send it|no|n|nope|deny|don'?t|cancel|stop)\s*[.!]*\s*$", re.I)
NO_RE = re.compile(r"^\s*(no|n|nope|deny|don'?t|cancel|stop)\b", re.I)
APPROVAL_WAIT = 600      # seconds a phone approval is waited for


def ask_approval(lookup_key, summary, details, wait=APPROVAL_WAIT, every=15, sleep=None):
    """Post 'Jarvis asks: ...' and wait for a  jarvis "yes"  or  jarvis "no"  task made after it. True only on a yes;
    no answer in time counts as no. The reply and the question are both ticked off afterwards."""
    import time
    sleep = sleep or time.sleep
    call = client(lookup_key)
    open_now = call("GET", "/lists/@default/tasks", params={"showCompleted": "false", "maxResults": 100}).get("items", [])
    for t in open_now:                  # one question at a time: one left open by a restart is out of date
        if (t.get("title") or "").startswith("Jarvis asks:"):
            call("PATCH", f"/lists/@default/tasks/{t['id']}", json={"status": "completed"})
    ask = call("POST", "/lists/@default/tasks", json={
        "title": f"Jarvis asks: {summary[:90]}",
        "notes": f"{details}\n\nTo allow it, add a task:  jarvis \"yes\"\nTo refuse:  jarvis \"no\"\n"
                 f"I wait {wait // 60} minutes; no answer means no."[:8000]})
    asked_at = ask.get("updated", "")
    deadline = time.time() + wait
    answer = None
    while answer is None and time.time() < deadline:
        sleep(every)
        call = client(lookup_key)                 # a fresh token: a long wait can outlive the old one
        items = call("GET", "/lists/@default/tasks", params={"showCompleted": "false", "maxResults": 100}).get("items", [])
        for t in sorted(items, key=lambda t: t.get("updated", "")):
            reply = request_in(t.get("title"))
            if reply and REPLY_RE.match(reply) and t.get("updated", "") >= asked_at:   # an older 'yes' is not this answer
                answer = not NO_RE.match(reply)
                call("PATCH", f"/lists/@default/tasks/{t['id']}", json={"status": "completed"})
                mark_seen(t["id"])
                break
    verdict = "allowed" if answer else "refused" if answer is False else f"no answer in {wait // 60} minutes, so not done"
    call("PATCH", f"/lists/@default/tasks/{ask['id']}", json={"status": "completed", "notes": f"{details}\n\n-> {verdict}"[:8000]})
    return bool(answer)


def note(lookup_key, google_task, text):
    """Write a line into the request's notes so the phone shows it was picked up."""
    client(lookup_key)("PATCH", f"/lists/{google_task['list']}/tasks/{google_task['id']}", json={"notes": text[:8000]})


def deliver(lookup_key, google_task, prompt, answer, ok):
    """Put the answer in the task list as a new task, then tick the task that asked for it."""
    call = client(lookup_key)
    call("POST", f"/lists/{google_task['list']}/tasks", json={
        "title": ("Jarvis: " if ok else "Jarvis failed: ") + prompt[:80],
        "notes": (answer or "(no answer)")[:8000]})          # a task's notes are capped at 8192 characters
    call("PATCH", f"/lists/{google_task['list']}/tasks/{google_task['id']}", json={"status": "completed"})


def seen_path():
    from .session import forge_home
    return forge_home() / "gtasks_seen.json"


def load_seen():
    try:
        return set(json.loads(seen_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def mark_seen(task_id):
    seen = load_seen() | {task_id}
    seen_path().write_text(json.dumps(sorted(seen)), encoding="utf-8")
