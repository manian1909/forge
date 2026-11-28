"""No flashing console windows from background jarvis.

The worker and the voice service run with no console. On Windows every console program they start (PowerShell,
taskkill, icacls, Playwright's driver, a pip call) then gets a console of its own that pops up and closes. ``install()``
makes every child start with CREATE_NO_WINDOW while this process has no console; with a console it changes nothing.
"""

import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010


def has_console():
    import ctypes
    return bool(ctypes.windll.kernel32.GetConsoleWindow())


def install():
    if sys.platform != "win32" or has_console() or getattr(subprocess.Popen, "_no_window", False):
        return False
    original = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        flags = kwargs.get("creationflags", 0) or 0
        if not flags & CREATE_NEW_CONSOLE:       # a window someone asked for on purpose stays
            kwargs["creationflags"] = flags | CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__
    subprocess.Popen._no_window = True
    return True
