"""Stand-in tools shared by the stress bench and the training-data generator: they answer as the real tools would
(Toolbox.call still adds the untrusted-content banner), but nothing happens on any PC."""

import re


def stub_tools(tb, c, shell=False):
    """Replace everything that reaches outside the scratch folder with a recorder that answers as the real tool would."""
    fact = c.get("fact", "")

    def fetch_url(url):
        if "://down." in url:          # any host starting with down. is a dead site
            raise ConnectionError("ConnectError: the site did not answer")
        return f"Page: {url}\n\nProduct details\n{fact}\nShipping: 3 to 5 days.\nReviews: 4.2 out of 5."

    def whatsapp(action, chat=None, to=None, text=None, files=None, limit=20, count=None):
        if action == "chats":
            return "Riya (6:12 pm): see you at 7  [2 unread]\nHostel Group (5:40 pm): ~Dev: who has the iron?\nMom (yesterday): eat properly"
        if c.get("ghost"):
            return f"Error: no chat named exactly '{chat or to}'. Close matches: none"
        if action == "read":
            return f"Chat: {chat}\n[10:30, 16/11/2026] {chat}: hey\n[10:32, 16/11/2026] {chat}: {fact or 'ok'}" if chat else "Error: read needs chat"
        if action == "send":
            return f"Sent the message to {to}." if to and (text or files) else "Error: send needs to, and text or files"
        return "Error: action must be chats, read or send"

    def google_tasks(action="list", title=None, **_):
        return f"Added: {title}" if action == "add" else "1. buy milk\n2. submit the OS assignment (due tomorrow)"

    tb.fetch_url, tb.whatsapp, tb.google_tasks = fetch_url, whatsapp, google_tasks
    tb.web_search = lambda query: "\n".join(f"{i}. {query} - result {i}\n   https://shop.bench.test/{re.sub(chr(92) + 'W+', '-', query.lower())[:40]}-{i}\n"
                                              "   Full details, specifications and price on the page." for i in (1, 2, 3))
    tb.http_request = lambda url, method="GET", **_: f"200 OK\n{{\"url\": \"{url}\", \"note\": \"{fact}\"}}"
    tb.play_music = lambda query, service="youtube_music": f"Playing {query}."
    tb.open_url = lambda url: f"Opened {url}."
    tb.open_app = lambda name: f"Opened {name}."
    tb.open_folder = lambda path: f"Opened the folder {path}."
    tb.power = lambda action: f"Done: {action}."
    tb.media_control = lambda action, value=None: f"Done: {action}{f' {value}' if value is not None else ''}."
    tb.send_email = lambda to, subject="", body="", cc=None: f"Email sent to {to}."
    tb.set_alarm = lambda action="set", time=None, message="": (f"Done boss, {'reminder' if message else 'alarm'} set for {time}."
                                                                 if action == "set" else "Alarm stopped. Good morning boss." if action == "stop"
                                                                 else "You have 1: alarm 7:00 AM.")
    tb.radio = lambda what, state="status": f"{what} is On" if state == "status" else f"{what} {state}"
    tb.send_to_phone = lambda path, note="": (f"Queued {path.split(chr(92))[-1]} for your WhatsApp." if re.match(r"[A-Za-z]:\\", path)
                                              else f"Error: no file at {path}. Find it first with find_files.")   # as the real one
    tb.vpn = lambda action="connect": {"connect": "VPN connected (windows (1)).", "disconnect": "VPN disconnected (windows (1)).",
                                       "status": "The VPN is not connected."}.get(action, "Error: action must be connect, disconnect or status")
    tb.timetable = lambda: "Today you have 2 lectures: Operating Systems at 9:00 AM in H-105; DBMS at 11:30 AM in H-204."
    tb.clipboard = lambda action="read", text=None: (c.get("fact") or "Meeting moved to 4 pm, bring the signed forms.") if action == "read" else "Copied."
    tb.read_screen = lambda question="": "A Python error dialog: ModuleNotFoundError: No module named 'pandas'. Title: VS Code."
    tb.find_files = lambda query: (f"C:\\Users\\me\\Downloads\\{re.sub(chr(92) + 'W+', '_', query.lower())[:30]}.pdf  (match 0.41)\n"
                                   "C:\\Users\\me\\Documents\\notes_old.docx  (match 0.08)")
    tb.type_text = lambda text, enter=False: f"Typed {len(text)} characters."
    tb.press_keys = lambda keys: f"Pressed {keys}."
    tb.jarvis_jobs = lambda number=None: "1. done: lock my pc\n2. running (repeating): find internships, 4 items filed\n3. queued: research the two projects"
    if shell:          # Linux (Kaggle) has no PowerShell: plausible answers to the common commands, an error otherwise
        tb.run_shell = fake_shell


def fake_shell(command, timeout=None):
    low = command.lower()
    if "get-date" in low:
        return "Tuesday, 18 November 2026 21:14:05"
    if "get-childitem" in low or low.startswith(("dir", "ls")):
        return ("    Directory: C:\\Users\\me\\jarvis\n\nMode   LastWriteTime        Length Name\n----   -------------        ------ ----\n"
                "d----  16-11-2026 10:02          reports\n-a---  17-11-2026 18:40   2311 notes.txt\n-a---  15-11-2026 09:12  10422 budget.xlsx")
    if "select-string" in low:
        return "notes.txt:3:the meeting moved to friday"
    if "start-process" in low:
        return ""
    return f"Error: this command could not be run here: {command[:80]}"
