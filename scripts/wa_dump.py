"""Print what WhatsApp Web's own chat looks like, to check the selectors in assistant/wa_inbox.py.

    python scripts/wa_dump.py [number] [--html out.html]

Opens the chat of `number` (default: WHATSAPP_NUMBER) in the logged-in profile, prints the title and the last 15 rows.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import wa_inbox, whatsapp  # noqa: E402
from assistant.tools import lookup_key  # noqa: E402

ROWS_JS = r"""(n) => [...document.querySelectorAll('#main [data-id]')].slice(-n).map(e => ({
    id: e.getAttribute('data-id'),
    header: (e.querySelector('[data-pre-plain-text]') || {getAttribute: () => null}).getAttribute('data-pre-plain-text'),
    inner: e.innerText.replace(/\s+/g, ' ').trim().slice(0, 120),
    selectable: [...e.querySelectorAll('span.selectable-text')].map(s => s.innerText).join(' | ').slice(0, 120),
    html: e.outerHTML.slice(0, 600)}))"""


def dump(page, number, html_out=None):
    name = wa_inbox.open_self_chat(page, number)
    import time
    time.sleep(3)
    rows = page.evaluate(ROWS_JS, 15)
    print("chat title:", name)
    print("composer present:", page.locator(whatsapp.COMPOSER).count() > 0)
    print("read_rows():", json.dumps(wa_inbox.read_rows(page), ensure_ascii=False, indent=1))
    print("raw rows:", json.dumps(rows, ensure_ascii=False, indent=1))
    if html_out:
        Path(html_out).write_text("\n".join(r["html"] for r in rows[-4:]), encoding="utf-8")
    return name


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = sys.argv[sys.argv.index("--html") + 1] if "--html" in sys.argv else None
    number = args[0] if args and args[0] != out else lookup_key("WHATSAPP_NUMBER")
    if not number:
        sys.exit("give the number, or save it with /key WHATSAPP_NUMBER <number>")
    print(whatsapp.session(lambda page: dump(page, number, out)))
