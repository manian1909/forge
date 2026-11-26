"""Ring the owner's phone when an alarm fires (Twilio voice call). Only ever the owner's own number.

Keys (saved with /key or as env vars): TWILIO_SID, TWILIO_TOKEN, TWILIO_FROM (the Twilio number), MY_PHONE (your number
with country code, e.g. +9198xxxxxxxx; WHATSAPP_NUMBER is used when MY_PHONE is not set). With no keys nothing happens.
Twilio bills only answered calls; one that rings out unanswered costs nothing.
"""

import re
from xml.sax.saxutils import escape

RING_S = 40          # how long the phone rings before Twilio gives up


def number(raw):
    """'98765 43210' / '+91 98765-43210' -> '+919876543210' (a bare 10-digit number is taken as Indian)."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10:
        digits = "91" + digits
    return f"+{digits}" if len(digits) >= 11 else None


def call_me(message):
    """Start the call; returns a short status line (never raises)."""
    from .tools import lookup_key
    sid, token, src = lookup_key("TWILIO_SID"), lookup_key("TWILIO_TOKEN"), lookup_key("TWILIO_FROM")
    to = number(lookup_key("MY_PHONE") or lookup_key("WHATSAPP_NUMBER"))
    if not (sid and token and src and to):
        return "phone call skipped (no Twilio keys)"
    twiml = f"<Response><Say voice=\"alice\" loop=\"3\">{escape(message)}</Say></Response>"
    try:
        import httpx
        r = httpx.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json", auth=(sid, token), timeout=20,
                       data={"To": to, "From": number(src) or src, "Twiml": twiml, "Timeout": RING_S})
        return "calling your phone" if r.status_code < 300 else f"phone call failed ({r.status_code}: {r.text[:150]})"
    except Exception as e:  # noqa: BLE001 - no network: the alarm on the PC still rings
        return f"phone call failed ({e})"


assert number("98765 43210") == "+919876543210" and number("+1 (415) 555-0100") == "+14155550100" and number("123") is None
