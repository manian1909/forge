"""Desktop actions: open a site or an app, play a song, send an Outlook mail.

These run in jarvis's own process, not in the low-integrity jail: a jailed Chrome or Outlook could not reach its
profile, and it is the jail that stops the model's free-form commands from changing the machine. Each action here takes
a narrow input (a search text, an app name, a URL, a mail) so the model cannot use them to run arbitrary code. None of
them needs administrator rights.
"""

import difflib
import os
import re
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

VIDEO_ID = re.compile(r'"videoRenderer":\{"videoId":"([\w-]{11})"')
ANY_VIDEO_ID = re.compile(r'"videoId":"([\w-]{11})"')
APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
START_MENU = [Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
              Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
# words people say that are not the file name of the program
ALIASES = {"chrome": "chrome.exe", "google chrome": "chrome.exe", "edge": "msedge.exe", "firefox": "firefox.exe",
           "outlook": "outlook.exe", "excel": "excel.exe", "word": "winword.exe", "powerpoint": "powerpnt.exe",
           "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
           "explorer": "explorer.exe", "file explorer": "explorer.exe", "task manager": "taskmgr.exe",
           "cmd": "cmd.exe", "command prompt": "cmd.exe", "powershell": "powershell.exe"}


def _registered_path(exe):
    """Full path of a program Windows knows by name (the 'App Paths' registry key), or None."""
    if sys.platform != "win32":
        return None
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, rf"{APP_PATHS}\{exe}") as key:
                path = winreg.QueryValue(key, None)
        except OSError:
            continue
        if path and Path(path.strip('"')).exists():
            return path.strip('"')
    return None


def chrome_path():
    return _registered_path("chrome.exe") or next(
        (str(p) for p in (Path(os.environ.get(v, "")) / r"Google\Chrome\Application\chrome.exe"
                          for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")) if p.exists()), None)


def open_url(url):
    """Open a web address in Chrome (or the default browser)."""
    url = url.strip()
    if not re.match(r"https?://", url, re.I):
        if re.match(r"[\w.-]+\.[a-z]{2,}(/|$)", url, re.I):
            url = "https://" + url
        else:
            return "Error: open_url needs an http(s) address like https://www.youtube.com"
    chrome = chrome_path()
    if chrome:
        subprocess.Popen([chrome, url], close_fds=True)
        return f"Opened {url} in Chrome."
    webbrowser.open(url)
    return f"Opened {url} in the default browser."


def find_video(query):
    """Id and title-less URL of the top YouTube search hit for ``query`` (no API key; reads the results page)."""
    import httpx
    for _ in range(2):                       # YouTube sometimes serves another page layout: one more try, then any id
        resp = httpx.get("https://www.youtube.com/results", params={"search_query": query}, timeout=20,
                         follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                         "AppleWebKit/537.36 Chrome/120 Safari/537.36",
                                                         "Accept-Language": "en-US,en;q=0.9"},
                         cookies={"CONSENT": "YES+1", "SOCS": "CAI"})
        resp.raise_for_status()
        ids = VIDEO_ID.findall(resp.text) or ANY_VIDEO_ID.findall(resp.text)
        if ids:
            return ids[0]
    return None


def reuse_tab(url, service):
    """Point an already open YouTube / YouTube Music tab at ``url`` (so a new song does not add a second tab and a second
    song playing at the same time). True if a tab was reused. Windows UI Automation through PowerShell; no admin."""
    script = Path(__file__).with_name("reuse_tab.ps1")
    if sys.platform != "win32" or not script.exists() or not chrome_path():
        return False
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                             env={**os.environ, "JARVIS_URL": url, "JARVIS_SERVICE": service}, creationflags=0x08000000 if sys.platform == "win32" else 0).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.strip().startswith("REUSED")


def _show(url, service):
    """Open ``url`` in the tab that is already playing, else in a new tab (pausing whatever else is playing first)."""
    if reuse_tab(url, service):
        return "in the tab that was already open"
    try:
        from . import media
        if media.audio_active(0.3):
            media.press("play_pause")            # something else is playing: stop it, or two songs play at once
            time.sleep(0.3)
    except Exception:  # noqa: BLE001 - no audio device: just open the page
        pass
    open_url(url)
    return "in a new tab"


OFFLINE_MSG = "Boss, I'm offline. Please connect to the internet."
OFFLINE_RE = re.compile(r"getaddrinfo failed|DNSError|Name or service not known|Temporary failure in name resolution|"
                        r"ConnectError|ConnectTimeout|Network is unreachable|No route to host", re.I)


def network_up():
    """A cheap DNS lookup of a big site: False means this machine is offline (a dead website alone cannot make it fail)."""
    import socket
    try:
        socket.getaddrinfo("www.google.com", 443)
        return True
    except OSError:
        return False


def play_music(query, service="youtube_music"):
    """Find the song on YouTube and play it in Chrome, in the tab that is already playing if there is one."""
    query = (query or "").strip()
    if not query:
        return "Error: say which song to play."
    try:
        vid = find_video(query)
    except Exception as e:  # noqa: BLE001 - offline, blocked, page changed
        if not network_up():
            return OFFLINE_MSG
        vid = None
        why = f" ({type(e).__name__})"
    else:
        why = ""
    host = "music.youtube.com" if service == "youtube_music" else "www.youtube.com"
    if not vid:
        page = "search?q=" if host.startswith("music") else "results?search_query="
        url = f"https://{host}/{page}{urllib.parse.quote_plus(query)}"
        _show(url, service)
        return f"Couldn't find '{query}'{why}, so its search page is open: click the first result."
    url = f"https://{host}/watch?v={vid}"
    where = _show(url, service)
    return f"Playing '{query}' {where}. It should start by itself."


def music_switch(mode):
    """Press YouTube Music's Song / Video switch in the open tab. "DONE", "ALREADY", "NOTAB" or "NOSWITCH"."""
    script = Path(__file__).with_name("music_mode.ps1")
    if sys.platform != "win32" or not script.exists():
        return "NOTAB"
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                             env={**os.environ, "JARVIS_MODE": mode}, creationflags=0x08000000).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return "NOTAB"
    return out.splitlines()[-1] if out else "NOTAB"


def _start_menu_match(name):
    wanted = name.lower().strip()
    best = None
    for root in START_MENU:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == wanted:
                return lnk
            if wanted in stem and (best is None or len(stem) < len(best.stem)):
                best = lnk
    return best


_start_apps = {"at": 0.0, "apps": {}}


def start_apps(max_age=600):
    """{name: AppID} of everything in the Start menu, Store apps included (Get-StartApps); cached for a few minutes."""
    if time.time() - _start_apps["at"] > max_age or not _start_apps["apps"]:
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                  "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ForEach-Object { $_.Name + \"`t\" + $_.AppID }"],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                                 creationflags=0x08000000 if sys.platform == "win32" else 0).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        apps = dict(line.split("\t", 1) for line in out.splitlines() if "\t" in line)
        if apps:
            _start_apps.update(at=time.time(), apps=apps)
    return _start_apps["apps"]


def match_app(name, apps):
    """Best Start-menu entry for a spoken or typed name: exact, then whole-word, then substring, then close spelling."""
    wanted = re.sub(r"\s+", " ", name.lower().strip())
    wanted = re.sub(r"^(the|my)\s+|\s+(app|application|program|software)$", "", wanted)
    names = {n.lower(): n for n in apps}
    if wanted in names:
        return names[wanted]
    words = [n for low, n in names.items() if re.search(rf"\b{re.escape(wanted)}\b", low)]
    if not words:
        words = [n for low, n in names.items() if wanted in low]
    skip = re.compile(r"uninstall|help|readme|documentation|license|release notes|manual", re.I)
    words = [n for n in words if not skip.search(n)] or words
    if words:
        return min(words, key=len)
    close = difflib.get_close_matches(wanted, list(names), n=1, cutoff=0.72)
    return names[close[0]] if close else None


def close_app(name):
    """Close a running program politely (like clicking X, so it can still ask to save)."""
    import psutil
    low = (name or "").strip().lower()
    exe = ALIASES.get(low, low.replace(" ", "") + ".exe")
    if low in ("explorer", "file explorer"):
        return "I won't close Explorer, it runs the taskbar."
    running = {p.info["name"].lower() for p in psutil.process_iter(["name"]) if p.info["name"]}
    if exe.lower() not in running:
        return f"{name} isn't open."
    subprocess.run(["taskkill", "/im", exe], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return f"Closed {name}."


def open_app(name):
    """Start any installed program by name (Chrome, Outlook, Excel, Spotify, WhatsApp, Calculator, Settings...)."""
    name = (name or "").strip()
    if not name or re.search(r"[\\/:;|&<>]", name):
        return "Error: give just the app's name, like 'Outlook' or 'Spotify'."
    low = name.lower()
    if re.fullmatch(r"(the )?(file|files|windows)? ?explorer|my computer|this pc", low):
        os.startfile("explorer.exe")
        return "Opened File Explorer."
    if low in ("settings", "windows settings"):
        os.startfile("ms-settings:")
        return "Opened Settings."
    exe = ALIASES.get(low)
    target = (_registered_path(exe) or exe) if exe else None
    if target:
        try:
            os.startfile(target)
            return f"Started {name}."
        except OSError:
            pass
    apps = start_apps()
    hit = match_app(name, apps)
    if hit:
        os.startfile(f"shell:AppsFolder\\{apps[hit]}")
        return f"Started {hit}."
    lnk = _start_menu_match(name)
    if lnk:
        os.startfile(str(lnk))
        return f"Started {lnk.stem}."
    near = difflib.get_close_matches(name, list(apps), n=3, cutoff=0.4) or difflib.get_close_matches(low, [a.lower() for a in apps], n=3, cutoff=0.4)
    return f"Error: no installed app called '{name}' was found in the Start menu." + (f" Closest: {', '.join(near)}." if near else "")


# ------------------------------------------------------------------------------------------- power
POWER_DELAY = 60
_signout_timer = None
_scheduled_at = 0.0       # when a shutdown, restart or sign out was last scheduled


def power_pending():
    """True within the delay after a shutdown, restart or sign out was scheduled ("cancel that" then means cancel it)."""
    return time.time() - _scheduled_at < POWER_DELAY


def _shutdown(*args):
    """Run shutdown.exe with a list (no shell); returns (exit code, output)."""
    r = subprocess.run(["shutdown", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout + r.stderr).strip()


def power(action):
    """Lock, sleep, shut down, restart, sign out the PC, or cancel a scheduled one. None of it needs admin."""
    global _signout_timer, _scheduled_at
    action = (action or "").strip().lower()
    if action == "lock":
        import ctypes
        if ctypes.windll.user32.LockWorkStation():
            return "Locked the PC."
        return "Error: Windows did not lock the PC."
    if action == "sleep":
        import ctypes
        # shortcut: with hibernate turned on Windows may hibernate instead; we don't change that setting
        if ctypes.windll.powrprof.SetSuspendState(False, True, False):
            return "Putting the PC to sleep."
        return "Error: Windows did not put the PC to sleep."
    if action in ("shutdown", "restart"):
        # the 60 s delay is the safety net in every channel, so no separate confirmation is needed
        code, out = _shutdown("/s" if action == "shutdown" else "/r", "/t", str(POWER_DELAY))
        if code:
            return f"Error: {out or 'shutdown failed'}"
        _scheduled_at = time.time()
        verb = "Shutting down" if action == "shutdown" else "Restarting"
        return f"{verb} in {POWER_DELAY} seconds. Say or send 'cancel shutdown' to stop it."
    if action == "signout":
        # sign-out closes apps without saving, so it waits on a timer that cancel can stop
        import threading
        if _signout_timer:
            _signout_timer.cancel()
        _signout_timer = threading.Timer(POWER_DELAY, _shutdown, ["/l"])
        _signout_timer.daemon = True
        _signout_timer.start()
        _scheduled_at = time.time()
        return f"Signing out in {POWER_DELAY} seconds. Say or send 'cancel sign out' to stop it."
    if action == "cancel":
        stopped = bool(_signout_timer and _signout_timer.is_alive())
        if stopped:
            _signout_timer.cancel()
        _scheduled_at = 0.0
        code, out = _shutdown("/a")
        if code and not stopped:
            return "Nothing was scheduled."       # shutdown /a exits 1116 when there is nothing to abort
        return "Cancelled."
    return "Error: action must be lock, sleep, shutdown, restart, signout or cancel."


# ------------------------------------------------------------------------------------------- vpn
OPENVPN_GUI = Path(r"C:\Program Files\OpenVPN\bin\openvpn-gui.exe")


def vpn_up():
    """True when an OpenVPN adapter is connected."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "Get-NetAdapter | ? { $_.InterfaceDescription -match 'TAP-Windows|Wintun|OpenVPN|ovpn-dco' -and $_.Status -eq 'Up' } | Measure | % Count"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                         creationflags=0x08000000 if sys.platform == "win32" else 0)
    return out.stdout.strip() not in ("", "0")


def vpn(action="connect", wait_s=30):
    """Connect or disconnect the OpenVPN GUI profile (config "vpn_profile", default the owner's 'windows (1)')."""
    if not OPENVPN_GUI.exists():
        return "Error: OpenVPN GUI is not installed (C:\\Program Files\\OpenVPN)."
    from .tui import load_config
    profile = load_config().get("vpn_profile") or "windows (1)"
    if action == "status":
        return "The VPN is connected." if vpn_up() else "The VPN is not connected."
    import psutil
    running = any(p.info["name"] == "openvpn-gui.exe" for p in psutil.process_iter(["name"]))
    verb = "connect" if action == "connect" else "disconnect"
    args = ["--command", verb, profile] if running else (["--connect", profile] if verb == "connect" else None)
    if args is None:
        return "The VPN is not connected."
    subprocess.Popen([str(OPENVPN_GUI), *args], close_fds=True)
    end = time.time() + wait_s
    while time.time() < end:
        time.sleep(2)
        if vpn_up() == (verb == "connect"):
            return f"VPN {'connected' if verb == 'connect' else 'disconnected'} ({profile})."
    if verb == "connect":
        return f"Error: the VPN did not connect within {wait_s} s. OpenVPN may be asking for a password in its window."
    return "Asked OpenVPN to disconnect; it still shows as connected."


def radio(what, state):
    """Wi-Fi / Bluetooth on, off or status, or the mobile hotspot (assistant/radios.ps1, WinRT, no admin)."""
    if what not in ("wifi", "bluetooth", "hotspot") or state not in ("on", "off", "status"):
        return "Error: what must be wifi, bluetooth or hotspot; state on, off or status."
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(Path(__file__).with_name("radios.ps1")),
                          "-What", what, "-State", state], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=60, creationflags=0x08000000 if sys.platform == "win32" else 0)
    said = (out.stdout.strip() or out.stderr.strip()[-200:] or "no answer").splitlines()[-1]
    return said if out.returncode == 0 or said.startswith("Error") else f"Error: {said}"


def recent_items(n=6):
    """[(path, opened datetime)] newest first, from Windows' own Recent folder (files and folders you opened)."""
    import datetime as dt
    script = ("$sh = New-Object -ComObject WScript.Shell; Get-ChildItem \"$env:APPDATA\\Microsoft\\Windows\\Recent\\*.lnk\" | "
              f"Sort-Object LastWriteTime -Descending | Select-Object -First {n * 3} | "
              "% { $t = $sh.CreateShortcut($_.FullName).TargetPath; if ($t) { \"$($_.LastWriteTime.ToString('s'))|$t\" } }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=30, creationflags=0x08000000 if sys.platform == "win32" else 0)
    items, seen = [], set()
    for line in out.stdout.splitlines():
        when, _, target = line.partition("|")
        if target and target.lower() not in seen and Path(target).exists() and not re.search(r"\\AppData\\|\\Temp\\", target, re.I):
            seen.add(target.lower())
            items.append((target, dt.datetime.fromisoformat(when)))
    return items[:n]


def left_off(reopen=False):
    """'Where did I leave off': the last things you opened; with reopen, open the newest three again."""
    items = recent_items()
    if not items:
        return "I can't see anything you opened recently."
    if reopen:
        for target, _ in items[:3]:
            os.startfile(target)
        return "Reopened: " + ", ".join(Path(t).name for t, _ in items[:3]) + "."
    lines = [f"{Path(t).name} ({w.strftime('%a %I:%M %p').replace(' 0', ' ')})" for t, w in items]
    return "Last you had open: " + "; ".join(lines) + ". Say 'reopen my work' to open the first three again."


# ------------------------------------------------------------------------------------------- small facts
def clock():
    return time.strftime("It's %I:%M %p on %A, %d %B.")


def battery():
    try:
        import psutil
        b = psutil.sensors_battery()
    except Exception:  # noqa: BLE001 - psutil missing or no battery API
        return "Could not read the battery."
    if b is None:
        return "This PC has no battery."
    return f"Battery is at {b.percent:.0f}%, {'charging' if b.power_plugged else 'on battery'}."


def screenshot(folder):
    """Save the whole screen as a PNG in ``folder`` (the jarvis folder)."""
    from PIL import ImageGrab
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / time.strftime("screenshot-%Y%m%d-%H%M%S.png")
    ImageGrab.grab(all_screens=True).save(path)
    return f"Saved a screenshot to {path}."


# ------------------------------------------------------------------------------------------- folders
KNOWN_FOLDERS = {"documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "downloads": "374DE290-123F-4565-9164-39C4925E467B",
                 "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
                 "music": "4BD8D571-6D19-48D3-BE97-422220080E43", "videos": "18989B1D-99B5-43EB-A281-6845E8AC66C0"}
FOLDER_WORDS = {"document": "documents", "docs": "documents", "download": "downloads", "picture": "pictures",
                "photos": "pictures", "photo": "pictures", "images": "pictures", "video": "videos", "movies": "videos",
                "songs": "music", "home": "home", "user": "home", "my pc": "home"}
SEARCH_SKIP = {"appdata", "node_modules", ".git", "__pycache__", "windows", "program files", "program files (x86)", "$recycle.bin"}


def known_folder(name):
    """Real path of Documents, Downloads, Desktop... as Windows has it (follows OneDrive redirection)."""
    guid = KNOWN_FOLDERS.get(name)
    if not guid or sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    g = GUID()
    ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p("{" + guid + "}"), ctypes.byref(g))
    out = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) != 0:
        return None
    path = out.value
    ctypes.windll.ole32.CoTaskMemFree(out)
    return Path(path) if path else None


def _search_roots():
    roots = [known_folder(n) for n in ("desktop", "documents", "downloads", "pictures", "music", "videos")]
    return [r for r in [Path.home(), *roots] if r and r.is_dir()]


def find_folder(name, max_depth=3):
    """A folder called ``name`` under the user's own folders (exact name first, then names that contain it)."""
    wanted = name.lower().strip()
    partial = None
    for root in _search_roots():
        stack = [(root, 0)]
        while stack:
            folder, depth = stack.pop(0)
            try:
                kids = [k for k in folder.iterdir() if k.is_dir() and k.name.lower() not in SEARCH_SKIP and not k.name.startswith(".")]
            except OSError:
                continue
            for k in kids:
                if k.name.lower() == wanted:
                    return k
                if partial is None and wanted in k.name.lower():
                    partial = k
                if depth + 1 < max_depth:
                    stack.append((k, depth + 1))
    return partial


def _closest_child(base, name):
    """A folder right inside ``base`` named like ``name``: same name ignoring case, then plural/singular, then one
    that contains it."""
    try:
        kids = [k for k in base.iterdir() if k.is_dir()]
    except OSError:
        return None
    want = name.lower().strip()
    stem = want.rstrip("s")
    for test in (lambda n: n == want, lambda n: n.rstrip("s") == stem, lambda n: stem in n):
        hits = sorted((k for k in kids if test(k.name.lower())), key=lambda k: len(k.name))
        if hits:
            return hits[0]
    return None


def similar_folders(name, limit=5, max_depth=3):
    """Folders under the user's folders whose names look like ``name``, closest first (for 'did you mean')."""
    import difflib
    want = name.lower().replace("\\", "/").split("/")[-1].strip()
    stem = want.rstrip("s")
    seen = {}
    for root in _search_roots():
        stack = [(root, 0)]
        while stack:
            folder, depth = stack.pop(0)
            try:
                kids = [k for k in folder.iterdir() if k.is_dir() and k.name.lower() not in SEARCH_SKIP and not k.name.startswith(".")]
            except OSError:
                continue
            for k in kids:
                n = k.name.lower()
                score = max(difflib.SequenceMatcher(None, want, n).ratio(), 0.8 if len(stem) > 2 and stem in n else 0)
                if score >= 0.6:
                    seen.setdefault(str(k), score)
                if depth + 1 < max_depth:
                    stack.append((k, depth + 1))
    return [p for p, _ in sorted(seen.items(), key=lambda x: -x[1])[:limit]]


def resolve_folder(spec):
    """A folder from what the user said: 'documents', 'd drive', 'C:\\Users\\me\\Work', 'jarvis', 'project reports'."""
    text = (spec or "").strip().strip("\"'")
    low = re.sub(r"\s+", " ", text.lower())
    low = re.sub(r"^(the|my)\s+|\s+(folder|directory|dir)$", "", low).strip()
    low = re.sub(r"^(the|my)\s+", "", low)
    if re.match(r"^[a-z]:[\\/]|^\\\\|^~|%\w+%", text, re.I):
        p = Path(os.path.expandvars(os.path.expanduser(text)))
        return p if p.is_dir() else None
    parts = [x for x in re.split(r"[\\/]+", text) if x]
    if len(parts) > 1:                     # 'downloads/cte': a folder we know, then the path inside it
        base = resolve_folder(parts[0])
        p = base.joinpath(*parts[1:]) if base else None
        if p and not p.is_dir() and len(parts) == 2 and base.is_dir():
            p = _closest_child(base, parts[1]) or p      # "resumes" -> resume, "Resume" -> resume
        return p if p and p.is_dir() else None
    m = re.fullmatch(r"([a-z]):?(?: ?drive)?", low) or re.fullmatch(r"(?:drive )([a-z])", low)
    if m and Path(f"{m.group(1).upper()}:\\").exists():
        return Path(f"{m.group(1).upper()}:\\")
    low = FOLDER_WORDS.get(low, low)
    if low in KNOWN_FOLDERS:
        return known_folder(low)
    if low == "home":
        return Path.home()
    if low == "jarvis":
        import json
        from .session import forge_home
        try:
            saved = json.loads((forge_home() / "config.json").read_text(encoding="utf-8")).get("folder")
        except (OSError, ValueError):
            saved = None
        return Path(saved or Path.home() / "Downloads" / "jarvis")
    return find_folder(low)


def open_folder(path):
    """Open a folder in File Explorer: Documents, Downloads, a drive, a full path, or a folder name anywhere under the user's folders."""
    spec = (path or "").strip()
    if not spec:
        return "Error: say which folder to open."
    if re.fullmatch(r"(?i)recycle bin|trash|bin", spec):
        os.startfile("shell:RecycleBinFolder")
        return "Opened the Recycle Bin."
    folder = resolve_folder(spec)
    if folder is None or not folder.is_dir():
        near = similar_folders(spec)
        if near:
            return f"Error: could not find a folder called '{spec}'. Similar folders: {'; '.join(near)}. Ask the user which one."
        return f"Error: could not find a folder called '{spec}'. Ask the user for its full path."
    os.startfile(str(folder))
    return f"Opened {folder} in File Explorer."


def send_email(to, subject, body, cc=None):
    """Send a mail through the user's classic Outlook (COM). New Outlook has no COM; then a draft is opened instead."""
    to = (to or "").strip()
    if not re.fullmatch(r"[^@\s;,]+@[^@\s;,]+(\s*[;,]\s*[^@\s;,]+@[^@\s;,]+)*", to):
        return "Error: 'to' must be one or more email addresses."
    try:
        import win32com.client
        outlook = win32com.client.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)
        mail.To, mail.Subject, mail.Body = to.replace(",", ";"), subject or "", body or ""
        if cc:
            mail.CC = cc.replace(",", ";")
        mail.Send()
        return f"Sent from Outlook to {to}: '{subject}'."
    except Exception as e:  # noqa: BLE001 - not installed, new Outlook, no pywin32, profile not set up
        q = urllib.parse.quote
        os.startfile(f"mailto:{to}?subject={q(subject or '')}&body={q(body or '')}")
        return (f"Could not send automatically ({type(e).__name__}); a draft is open in the default mail app. "
                "Tell the user to press Send.")
