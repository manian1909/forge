"""Run the WhatsApp inbox poller in the foreground and print every look, to check it live.

    python scripts/wa_check.py [minutes]        (default 5; needs  /key WHATSAPP_NUMBER <number>)

Send  jarvis battery  (a quick command, no model) to your own chat while it runs. Jobs that need the model are only queued
here: the worker (jarvis --worker) runs them.
"""

import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import wa_inbox  # noqa: E402
from assistant.tools import lookup_key  # noqa: E402

minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 5
number = lookup_key("WHATSAPP_NUMBER")
if not number:
    sys.exit("save the number first:  /key WHATSAPP_NUMBER <number>")
end = time.time() + minutes * 60
say = lambda m: print(time.strftime("%H:%M:%S"), m, flush=True)
poller = wa_inbox.Poller(number, say)
ticks = [0]


def stop():
    ticks[0] += 1
    say(f"look {ticks[0]}")
    return time.time() > end


poller.run(stop=stop)
say("done")
