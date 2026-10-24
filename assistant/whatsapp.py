"""WhatsApp through WhatsApp Web, driven in Chrome with Jarvis's own browser profile (~/.forge/whatsapp-profile).

The first use opens a visible Chrome window with the QR code: scan it once from the phone (Linked devices) and the
login stays in that profile, so later calls run without a window. Sending is always approved by the user first
(see tools.ALWAYS_ASK); this module only checks that the chat it opened is exactly the one that was approved.
"""

import re
import time

from .session import forge_home

URL = "https://web.whatsapp.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
LOGIN_WAIT = 180          # seconds to scan the QR code
CHAT_LIST = "#pane-side"
COMPOSER = "#main footer div[contenteditable='true']"


class NotLoggedIn(Exception):
    pass


def profile_dir():
    d = forge_home() / "whatsapp-profile"
    d.mkdir(parents=True, exist_ok=True)
    return d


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


def session(fn):
    """Run fn(page) in a logged-in WhatsApp Web. Opens a visible window for the QR code when there is no login yet."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx, page = _open(p, headless=True)
        try:
            if not _logged_in(page, 45):
                ctx.close()
                ctx, page = _open(p, headless=False)
                if not _logged_in(page, LOGIN_WAIT):
                    raise NotLoggedIn("WhatsApp is not linked yet. A Chrome window showed the QR code: on your phone open "
                                      "WhatsApp > Linked devices > Link a device, scan it, then ask again.")
            time.sleep(2)                      # the chat list fills in a moment after it appears
            return fn(page)
        finally:
            ctx.close()


def chats(page, limit=15):
    rows = page.locator(f"{CHAT_LIST} [role='listitem'], {CHAT_LIST} [role='row']")
    out = []
    for i in range(min(rows.count(), limit)):
        parts = [x.strip() for x in rows.nth(i).inner_text().splitlines() if x.strip()]
        if parts:
            out.append(format_chat_row(parts))
    return "\n".join(out) or "(no chats found)"


def format_chat_row(parts):
    """['Mom', '10:32', 'see you', '2'] -> 'Mom (10:32): see you  [2 unread]'."""
    name, rest = parts[0], parts[1:]
    when = rest.pop(0) if rest and re.fullmatch(r"\d{1,2}:\d\d( ?[ap]m)?|yesterday|\w+day|\d+/\d+/\d+", rest[0], re.I) else ""
    unread = rest.pop() if rest and rest[-1].isdigit() else ""
    return f"{name}{f' ({when})' if when else ''}: {' '.join(rest)[:120]}" + (f"  [{unread} unread]" if unread else "")


def open_chat(page, to):
    """Open the chat titled exactly `to` (case and spacing aside); a phone number opens that number's chat."""
    digits = re.sub(r"[^\d]", "", to)
    if re.fullmatch(r"\+?[\d\s-]{8,}", to.strip()):
        page.goto(f"{URL}/send?phone={digits}", wait_until="domcontentloaded")
        page.wait_for_selector(COMPOSER, timeout=45000)
        return title(page)
    box = page.get_by_role("textbox").first          # the search box above the chat list
    box.click()
    box.fill(to)
    time.sleep(2)
    hits = page.locator(f"{CHAT_LIST} span[title]")
    names = [hits.nth(i).get_attribute("title") or "" for i in range(min(hits.count(), 12))]
    exact = [i for i, n in enumerate(names) if same_name(n, to)]
    if not exact:
        raise LookupError(f"no chat named exactly {to!r}. Close matches: {', '.join(n for n in names if n)[:300] or 'none'}")
    hits.nth(exact[0]).click()
    page.wait_for_selector(COMPOSER, timeout=20000)
    return title(page)


def same_name(a, b):
    norm = lambda s: " ".join((s or "").lower().split())
    return norm(a) == norm(b)


def title(page):
    return page.locator("#main header span[title], #main header span[dir='auto']").first.inner_text().strip()


def read(page, chat, limit=20):
    name = open_chat(page, chat)
    time.sleep(2)
    msgs = page.locator("#main [data-pre-plain-text]")
    out = []
    for i in range(max(0, msgs.count() - limit), msgs.count()):
        m = msgs.nth(i)
        head = (m.get_attribute("data-pre-plain-text") or "").strip()     # '[10:32, 25/10/2026] Mom:'
        out.append(f"{head} {' '.join(m.inner_text().split())}")
    return f"Chat: {name}\n" + ("\n".join(out) or "(no messages loaded)")


def send(page, to, text):
    name = open_chat(page, to)
    if not (same_name(name, to) or re.sub(r"\D", "", name) == re.sub(r"\D", "", to)):
        raise LookupError(f"the chat that opened is {name!r}, not {to!r}; nothing was sent")
    box = page.locator(COMPOSER)
    box.click()
    for i, line in enumerate(text.split("\n")):
        if i:
            page.keyboard.press("Shift+Enter")            # a plain Enter would send the half-written message
        page.keyboard.insert_text(line)
    page.keyboard.press("Enter")
    time.sleep(3)                                          # let it leave before the browser closes
    last = page.locator("#main .message-out").last.inner_text() if page.locator("#main .message-out").count() else ""
    sent = text.split("\n")[0][:30] in last
    return f"Sent to {name}." if sent else f"Typed and sent to {name}, but could not see it in the chat yet; check WhatsApp."


def run(action, chat=None, to=None, text=None, limit=20):
    try:
        if action == "chats":
            return session(chats)
        if action == "read":
            if not chat:
                return "Error: read needs chat (a contact or group name, or a phone number)"
            return session(lambda page: read(page, chat, limit))
        if action == "send":
            if not to or not text:
                return "Error: send needs to and text"
            return session(lambda page: send(page, to, text))
        return "Error: action must be chats, read or send"
    except (NotLoggedIn, LookupError) as e:
        return f"Error: {e}"
