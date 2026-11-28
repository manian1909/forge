"""Entry point for the `jarvis` command. Run `python scripts/install_jarvis.py` once to make `jarvis` work anywhere."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from assistant import nowindow  # noqa: E402

nowindow.install()                       # the worker and voice service have no console: their children must not flash one

from assistant.tui import main  # noqa: E402

if __name__ == "__main__":
    main()
