"""WhatsApp through WhatsApp Web, driven in Chrome with Jarvis's own browser profile (~/.forge/whatsapp-profile).

The first use opens a visible Chrome window with the QR code: scan it once from the phone (Linked devices) and the
login stays in that profile, so later calls run without a window. Sending is always approved by the user first
(see tools.always_ask); this module only checks that the chat it opened is exactly the one that was approved.
"""

import glob
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from .session import forge_home

URL = "https://web.whatsapp.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
LOGIN_WAIT = 180          # seconds to scan the QR code
CHAT_LIST = "#pane-side"
CHAT_ROW = "#pane-side [role='row']"
COMPOSER = "#main footer div[contenteditable='true']"
POPUP_BUTTONS = re.compile(r"^(continue|ok|got it|close|not now|dismiss|skip)$", re.I)
COUNTRY_CODE = "91"       # shortcut: a bare 10-digit number is taken as Indian; make it a setting if other countries matter
MAX_FILES = 30
UPLOAD_WAIT = 600         # seconds for files to finish uploading; closing the browser earlier kills the upload


class NotLoggedIn(Exception):
    pass


def profile_dir():
    d = forge_home() / "whatsapp-profile"
    d.mkdir(parents=True, exist_ok=True)
    return d


@contextmanager
def profile_lock(wait=300):
    """One Chrome per profile: a second WhatsApp action (a phone request while you type one) waits its turn."""
    import msvcrt
    f = open(forge_home() / "whatsapp.lock", "a+")
    deadline = time.time() + wait
    while True:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if time.time() > deadline:
                f.close()
                raise TimeoutError("another WhatsApp action is still running; try again in a minute")
            time.sleep(2)
    try:
        yield
    finally:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        f.close()


def _open(p, headless):
    ctx = p.chromium.launch_persistent_context(str(profile_dir()), channel="chrome", headless=headless,
                                               user_agent=UA, viewport={"width": 1280, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(URL, wait_until="domcontentloaded", timeout=60000)
    return ctx, page


def _logged_in(page, seconds):
    try:
        page.wait_for_selector(CHAT_LIST, timeout=seconds * 1000)
        return True
    except Exception:  # noqa: BLE001 - a timeout: the QR code is showing instead
        return False


def dismiss_popups(page):
    """'What's new' and similar dialogs cover the page and swallow every click until they are closed."""
    for _ in range(3):
        dialogs = page.locator("[role='dialog']")
        if not dialogs.count():
            return
        buttons = [b for b in dialogs.first.locator("button, [role='button']").all()
                   if POPUP_BUTTONS.match((b.inner_text() or b.get_attribute("aria-label") or "").strip())]
        if buttons:
            buttons[0].click()
        else:
            page.keyboard.press("Escape")
        time.sleep(1)


def want_path():
    return forge_home() / "whatsapp.want"


@contextmanager
def wanting():
    """Tell the inbox poller (which keeps the browser open) to let go while this caller works."""
    want_path().write_text(str(time.time()))
    try:
        yield
    finally:
        want_path().unlink(missing_ok=True)


def someone_wants_it(stale=900):
    """True while another caller waits for the browser. A file older than 15 minutes is a crashed caller's: removed."""
    try:
        age = time.time() - want_path().stat().st_mtime
    except OSError:
        return False
    if age > stale:
        want_path().unlink(missing_ok=True)
        return False
    return True


def session(fn):
    """Run fn(page) in a logged-in WhatsApp Web. Opens a visible window for the QR code when there is no login yet."""
    from playwright.sync_api import sync_playwright
    with wanting(), profile_lock(), sync_playwright() as p:
        ctx, page = _open(p, headless=True)
        try:
            if not _logged_in(page, 45):
                ctx.close()
                ctx, page = _open(p, headless=False)
                if not _logged_in(page, LOGIN_WAIT):
                    raise NotLoggedIn("WhatsApp is not linked yet. A Chrome window showed the QR code: on your phone open "
                                      "WhatsApp > Linked devices > Link a device, scan it, then ask again.")
            time.sleep(2)                      # the chat list fills in a moment after it appears
            dismiss_popups(page)
            return fn(page)
        finally:
            ctx.close()


def chats(page, limit=15):
    rows = page.locator(CHAT_ROW)
    out = []
    for i in range(min(rows.count(), limit)):
        parts = [x.strip() for x in rows.nth(i).inner_text().splitlines() if x.strip()]
        if parts:
            out.append(format_chat_row(parts))
    return ("Recent chats, newest first (the first line is the latest message):\n" + "\n".join(out)) if out else "(no chats found)"


TIME_RE = re.compile(r"\d{1,2}:\d\d( ?[ap]m)?|yesterday|\w+day|\d+/\d+/\d+", re.I)


def format_chat_row(parts):
    """['IIITH', '12:35 am', '186 unread messages', 'Mess', '186', '~Harith', ':', 'SELL'] -> 'IIITH (12:35 am): ...  [186 unread]'."""
    name, rest = parts[0], parts[1:]
    if rest[:1] == ["(You)"]:
        name, rest = f"{name} (You)", rest[1:]
    when = rest.pop(0) if rest and TIME_RE.fullmatch(rest[0]) else ""
    unread = next((m.group(1) for x in rest if (m := re.fullmatch(r"(\d+) unread messages?", x))), "")
    rest = [x for x in rest if not re.fullmatch(r"\d+( unread messages?)?|:", x)]
    return f"{name}{f' ({when})' if when else ''}: {' '.join(rest)[:120]}" + (f"  [{unread} unread]" if unread else "")


def phone_number(to):
    """'+91 90000 00002' / '9000000002' -> '919000000002'; None when `to` is a name."""
    if not re.fullmatch(r"\+?[\d\s()-]{8,}", (to or "").strip()):
        return None
    digits = re.sub(r"\D", "", to)
    return COUNTRY_CODE + digits if len(digits) == 10 else digits


def row_names(page, limit=15):
    """Each row's chat title ('' for headers like 'Chats' in search results), read at once without waiting on any."""
    return page.evaluate("""(n) => [...document.querySelectorAll("#pane-side [role='row']")].slice(0, n)
                              .map(r => r.querySelector('[title]')?.getAttribute('title') || '')""", limit)


def open_chat(page, to):
    """Open the chat titled exactly `to` (case and spacing aside), or a phone number's chat. Returns its title."""
    number = phone_number(to)
    if number:
        page.goto(f"{URL}/send?phone={number}", wait_until="domcontentloaded")
        _logged_in(page, 60)
        try:
            page.wait_for_selector(COMPOSER, timeout=45000)
        except Exception:  # noqa: BLE001
            dismiss_popups(page)
            raise LookupError(f"{to} does not seem to be on WhatsApp (no chat opened)")
        return title(page)
    box = page.get_by_role("textbox", name=re.compile("search", re.I)).first
    box.click()
    box.fill(to)
    time.sleep(2.5)
    names = row_names(page)
    exact = [i for i, n in enumerate(names) if same_name(n, to)]
    if not exact:
        raise LookupError(f"no chat named exactly {to!r}. Close matches: {', '.join(n for n in names if n)[:300] or 'none'}")
    page.locator(CHAT_ROW).nth(exact[0]).click()
    page.wait_for_selector(COMPOSER, timeout=20000)
    return title(page)


def same_name(a, b):
    norm = lambda s: " ".join(re.sub(r"[\u202a-\u202e]", "", s or "").lower().split())
    return norm(a) == norm(b)


def title(page):
    return page.locator("#main header span[title], #main header span[dir='auto']").first.inner_text().strip()


def read(page, chat, limit=20):
    name = open_chat(page, chat)
    time.sleep(2)
    # every message row, files included; a text message also carries '[10:32, 25/10/2026] Mom:' as its header
    rows = page.evaluate("""(n) => [...document.querySelectorAll('#main [data-id]')].slice(-n).map(e => {
        const h = e.querySelector('[data-pre-plain-text]');
        return [h ? h.getAttribute('data-pre-plain-text').trim() : '', e.innerText.replace(/\\s+/g, ' ').trim()]; })""", limit)
    out = [f"{head} {text}".strip() for head, text in rows if text]
    return f"Chat: {name}\n" + ("\n".join(out) or "(no messages loaded)")


def resolve_files(files):
    """Paths, folders or patterns ('~/Downloads/cte/*.pdf', 'Downloads\\cte') -> existing files. Relative ones start
    from the home folder, so 'Downloads/cte/*.pdf' works as said."""
    if isinstance(files, str):
        files = [f for f in re.split(r"[;\n]", files) if f.strip()]
    out = []
    for spec in files or []:
        spec = os.path.expandvars(os.path.expanduser(str(spec).strip().strip('"')))
        p = Path(spec)
        if not p.is_absolute():                # 'downloads/cte/*.pdf': the first part is a folder like Downloads
            from .desktop import resolve_folder
            first, *rest = re.split(r"[\\/]+", spec)
            base = resolve_folder(first) if rest else None
            p = base.joinpath(*rest) if base else Path.home() / p
        if p.is_dir():
            out += sorted(x for x in p.iterdir() if x.is_file())
        else:
            out += sorted(Path(x) for x in glob.glob(str(p)) if Path(x).is_file())
    seen, unique = set(), []
    for f in out:
        if f.resolve() not in seen:
            seen.add(f.resolve())
            unique.append(f.resolve())
    return unique


NEW_ROWS_JS = """(before) => [...document.querySelectorAll('#main [data-id]')]
    .filter(e => !before.includes(e.getAttribute('data-id')))
    .map(e => ({text: e.innerText, labels: [...e.querySelectorAll('[aria-label]')].map(i => i.getAttribute('aria-label')).join('|')}))"""
DONE_RE = re.compile(r"\b(sent|delivered|read)\b", re.I)          # WhatsApp's own status: the message has left
FAILED_RE = re.compile(r"something went wrong|failed|couldn.t send|not sent", re.I)


def message_ids(page):
    return page.evaluate("() => [...document.querySelectorAll('#main [data-id]')].map(e => e.getAttribute('data-id'))")


def wait_until_sent(page, before, wanted, wait):
    """'sent' once every wanted message is marked Sent, Delivered or Read by WhatsApp; 'failed: <names>' when one
    shows an error; 'pending' if time runs out. 'Pending' is a label too, so no clock icon is not enough."""
    deadline = time.time() + wait
    status = {}
    while time.time() < deadline:
        time.sleep(2)
        rows = page.evaluate(NEW_ROWS_JS, before)
        status = {w: message_status([r["labels"] for r in rows if plain(w) in plain(r["text"])]) for w in wanted}
        failed = [w for w, st in status.items() if st == "failed"]
        if failed:
            return "failed: " + ", ".join(failed)
        if all(st == "sent" for st in status.values()):
            return "sent"
    return "pending"


def plain(text):
    """ASCII words only, single-spaced: WhatsApp draws emoji as images, so a row's text lacks them and a message that starts
    with one (every Jarvis reply starts with the robot) would never be found by its own text."""
    return " ".join(re.sub(r"[^\x00-\x7f]+", "", text or "").split())


def message_status(labels):
    """The status of the row(s) for one message: 'sent', 'failed', or 'pending' (not there yet, or still uploading)."""
    if not labels:
        return "pending"
    if any(FAILED_RE.search(x) for x in labels):
        return "failed"
    return "sent" if all(DONE_RE.search(x) for x in labels) else "pending"


def attach(page, files):
    """Send documents in the open chat and wait until every upload is done (closing the browser would cancel them)."""
    before = message_ids(page)
    page.locator("#main footer").get_by_role("button", name="Attach").click()
    with page.expect_file_chooser() as chooser:
        page.get_by_role("menuitem", name="Document").click()
    chooser.value.set_files([str(f) for f in files])
    page.get_by_role("button", name=re.compile(r"^Send \d+ selected", re.I)).click(timeout=60000)   # the preview's own send button
    return wait_until_sent(page, before, [f.name for f in files], UPLOAD_WAIT)


def send(page, to, text=None, files=()):
    name = open_chat(page, to)
    if not phone_number(to) and not same_name(name, to):     # a number opens that number's chat; a name must match
        raise LookupError(f"the chat that opened is {name!r}, not {to!r}; nothing was sent")
    return send_here(page, text, files, name)


def send_here(page, text=None, files=(), name=None):
    """Send into the chat that is already open (the inbox poller never navigates away from its chat)."""
    name = name or title(page)
    done, problems = [], []
    if files:
        st = attach(page, files)
        if st == "sent":
            done.append(f"{len(files)} file{'s' if len(files) > 1 else ''}")
        else:
            problems.append(f"the files did not go through ({st}); WhatsApp shows 'Something went wrong' on them"
                            if st.startswith("failed") else "the files were still uploading after 10 minutes")
    if text:
        before = message_ids(page)
        page.locator(COMPOSER).click()
        for i, line in enumerate(text.split("\n")):
            if i:
                page.keyboard.press("Shift+Enter")            # a plain Enter would send the half-written message
            page.keyboard.insert_text(line)
        page.keyboard.press("Enter")
        st = wait_until_sent(page, before, [text.split("\n")[0][:30]], 60)
        (done if st == "sent" else problems).append("the message" if st == "sent" else f"the message is {st}")
    head = f"Sent {' and '.join(done)} to {name}." if done else f"Nothing was confirmed as sent to {name}."
    return head + (f" Problem: {'; '.join(problems)}. Tell the user it was not sent." if problems else "")


def run(action, chat=None, to=None, text=None, files=None, limit=20, count=None):
    try:
        if action == "chats":
            return session(chats)
        if action == "read":
            if not chat:
                return "Error: read needs chat (a contact or group name, or a phone number)"
            return session(lambda page: read(page, chat, limit))
        if action == "send":
            paths = (resolve_files(files) if files else [])[:count or None]     # 'any 2 pdfs': the first two
            if files and not paths:
                return f"Error: no files found for {files!r}. Give full paths or a pattern like C:\\Users\\me\\Downloads\\cte\\*.pdf"
            if len(paths) > MAX_FILES:
                return f"Error: {len(paths)} files; send at most {MAX_FILES} at a time"
            if not to or not (text or paths):
                return "Error: send needs to, and text or files"
            return session(lambda page: send(page, to, text, paths))
        return "Error: action must be chats, read or send"
    except (NotLoggedIn, LookupError, TimeoutError) as e:
        return f"Error: {e}"
    except Exception as e:  # noqa: BLE001 - a page that changed or loaded slowly: say what failed, in one line
        return f"Error: WhatsApp Web did not respond as expected ({type(e).__name__}: {str(e).splitlines()[0][:200]})"


def describe_send(args):
    """What the user approves, in words: who, which files, what text."""
    paths = (resolve_files(args.get("files")) if args.get("files") else [])[:args.get("count") or None]
    lines = [f"to: {args.get('to', '')}"]
    if paths:
        lines.append(f"files ({len(paths)}):")
        lines += [f"  {p.name}" for p in paths[:MAX_FILES]]
    elif args.get("files"):
        lines.append(f"files: {args['files']} (none found)")
    if args.get("text"):
        lines += ["", str(args["text"])]
    return "\n".join(lines)
