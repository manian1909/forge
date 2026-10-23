"""Google Tasks over the REST API. Credentials (GOOGLE_CLIENT_ID / _SECRET / _REFRESH_TOKEN) come from the saved keys."""

import httpx

API = "https://tasks.googleapis.com/tasks/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
WRITES = {"add", "complete", "delete"}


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


def run(lookup_key, action, title=None, notes=None, due=None, task_id=None, list_id=None):
    headers = {"Authorization": f"Bearer {_access_token(lookup_key)}"}

    def call(method, path, **kw):
        r = httpx.request(method, f"{API}{path}", headers=headers, timeout=30, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"Google Tasks {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    if action == "lists":
        items = call("GET", "/users/@me/lists").get("items", [])
        return "\n".join(f"{i['title']}  (id {i['id']})" for i in items) or "(no task lists)"
    lid = list_id or "@default"
    if action == "list":
        items = call("GET", f"/lists/{lid}/tasks", params={"showCompleted": "false", "maxResults": 100}).get("items", [])
        return "\n".join(f"- {t.get('title') or '(untitled)'}"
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
