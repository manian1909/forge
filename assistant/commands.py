"""Understand short everyday commands without asking the language model.

"next song", "vol to 40%", "reduce the volume a bit", "play <song>" are simple, and an 8B model on this laptop needs
seconds (and sometimes guesses a PowerShell command that does not exist). So these are matched here, run at once by
``run()``, and anything that is not one of them (``parse`` returns None) goes to the model as before.

The same code serves typed requests and spoken ones. For speech the text has already been through the recogniser, so
the matching is tolerant: "vol" for "volume", number words, filler words, "please".
"""

import re
import time

from . import media

UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
         "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
        "ninety": 90}
LEVELS = {"max": 100, "maximum": 100, "full": 100, "half": 50, "min": 10, "minimum": 10, "low": 20, "medium": 50}
STEP, SMALL, BIG = 10, 5, 25          # default change, "a little", "a lot"

NUM = r"(\d{1,3}|[a-z]+?(?: [a-z]+?)??)"
ADDRESS = re.compile(r"^\s*(?:(?:hey|ok|okay|hi|hello)\s+)?jarvis\b|\bjarvis\s*$", re.I)   # the name, only when it addresses us
FILLER = re.compile(r"\b(please|hey|ok|okay|can you|could you|would you|will you|i want you to|i want to|"
                    r"i would like to|just|now|for me|kindly|hello)\b")
SERVICES = {"youtube music": "youtube_music", "utube music": "youtube_music", "u tube music": "youtube_music", "yt music": "youtube_music", "you tube music": "youtube_music",
            "youtube": "youtube", "you tube": "youtube", "utube": "youtube", "u tube": "youtube"}


def to_number(text):
    """'60' -> 60, 'sixty' -> 60, 'sixty five' -> 65, 'a hundred' -> 100; None if it is not a number."""
    t = text.strip().lower().replace("-", " ")
    if t.isdigit():
        return int(t)
    t = re.sub(r"^(a|one) hundred$", "hundred", t)
    if t == "hundred":
        return 100
    if t in LEVELS:
        return LEVELS[t]
    parts = t.split()
    if len(parts) == 1:
        return UNITS.get(parts[0]) if parts[0] in UNITS else TENS.get(parts[0])
    if len(parts) == 2 and parts[0] in TENS and parts[1] in UNITS and UNITS[parts[1]] < 10:
        return TENS[parts[0]] + UNITS[parts[1]]
    return None


def normalise(text):
    """Lower-case, no punctuation, no filler words, '60%' -> '60 percent', 'vol' -> 'volume'."""
    t = text.lower().strip()
    t = re.sub(r"(\d)\s*%", r"\1 percent", t)
    t = t.replace("per cent", "percent")
    t = re.sub(r"[^\w\s]", " ", t)
    t = FILLER.sub(" ", ADDRESS.sub(" ", t))
    t = re.sub(r"\b(vol|voll|vole|volum|volumne|wallum|valium|vall?um)\b", "volume", t)
    t = re.sub(r"\bval(?= (?:\d|up|down|to |at ))", "volume", t)      # "val 60" / "val up": how recognisers hear "vol"
    if not re.match(r"(play|put on|listen)\b", t):
        t = re.sub(r"\b(sound|audio)\b", "volume", t)       # "play sound of rain" is a song, not a volume request
    t = re.sub(r"\b(sung|songs|soon|son)\b(?= *$)", "song", t) if re.search(r"\b(next|previous|skip|last)\b", t) else t
    return re.sub(r"\s+", " ", t).strip()


SONG = r"(?:song|track|one|music|tune)"
PATTERNS = [
    ("unmute", rf"^(?:un ?mute|turn (?:the )?(?:volume |sound )?on)(?: volume)?$"),
    ("mute", rf"^(?:mute|silence)(?: the)?(?: volume| music| sound)?$"),
    ("next", rf"^(?:play |go to |skip to |switch to |change to |put on )?(?:the )?next(?: {SONG})?(?: please)?$"),
    ("next", rf"^(?:skip|change)(?: this| the| that)?(?: {SONG})?$"),
    ("prev", rf"^(?:play |go to |go back to |switch to |put on )?(?:the )?(?:previous|prev|last|earlier|old)(?: {SONG})?$"),
    ("prev", r"^go back$"),
    ("restart", rf"^(?:play |start )?(?:this |the |that |it )?(?:{SONG} )?(?:again|from the start|from the beginning|from start)$"),
    ("pause", rf"^(?:pause|stop|hold|hold on)(?: the| this| that)?(?: {SONG}| playing| playback| it)?$"),
    ("resume", rf"^(?:resume|continue|unpause|play|start|go on|carry on)(?: the| this| that)?(?: {SONG}| playing| playback| it)?$"),
    ("time", r"^(?:what(?: is| s)? )?(?:the )?(?:current )?time(?: is it)?$|^what time is it$|^tell me the time$"),
    ("battery", r"^(?:what(?: is| s)? )?(?:the |my )?battery(?: level| status| percentage| percent| left)?$|^how much battery(?: is)?(?: left)?(?: do i have)?$"),
    ("screenshot", r"^(?:take |capture |grab )?(?:a )?(?:screenshot|screen shot|screen capture)(?: of my screen)?$"),
]


def _vol_delta(rest):
    if re.search(r"\b(a lot|much|way|heavily)\b", rest):
        return BIG
    if re.search(r"\b(a bit|little|slightly|tad|touch|notch|abit)\b", rest):
        return SMALL
    m = re.search(rf"\bby {NUM}(?: percent)?\b", rest)
    n = to_number(m.group(1)) if m else None
    return n if n else STEP


DEVICE = r"(?:pc|laptop|computer|system)"
THE = r"(?:(?:my|the|this) )?"
NEGATED = re.compile(r"\b(?:don t|do not|dont|never|not)(?: \w+){0,3} $")
ON_DEVICE = re.compile(rf"\s+(?:on|in|from) {THE}(?:laptop|pc|computer|system)$")     # "play X on my laptop": the laptop is not the song
# the risky ones come after lock, which is reversible and wins when both are asked for
POWER = [
    ("shutdown", rf"\b(?:(?:shut|turn|power|switch) (?:down|off) {THE}{DEVICE}|shutdown {THE}{DEVICE})\b"),
    ("restart", rf"\b(?:(?:restart|reboot) {THE}{DEVICE}|reboot)\b"),      # a bare "restart" means the song
    ("sleep", rf"\b(?:(?:put|send) {THE}{DEVICE} (?:to )?sleep|sleep {THE}{DEVICE}|hibernate)\b"),   # "go to sleep" is for jarvis
    ("signout", r"\b(?:sign|log) (?:out|off)\b(?! of)"),
]
LOCK = (rf"\block {THE}(?:{DEVICE}|screen)\b(?! (?:settings|saver|timeout|wallpaper))|^lock(?: it)?$"
        r"|\b(?:win|windows)(?: key)?(?: and| plus)? l\b")


def power_intent(t):
    """'lock my pc' -> 'lock', 'cancel the shutdown' -> 'cancel'; None when t asks for no power action."""
    if re.search(r"\b(?:cancel|abort|stop) (?:the |that |my )?(?:shut ?down|restart|reboot|sign ?out|log ?out)\b", t):
        return "cancel"      # "don't shut down" is not here: next to "lock my pc" it means leave the PC on
    if re.search(LOCK, t):
        return "lock"
    for what, pattern in POWER:
        m = re.search(pattern, t)
        if m and not NEGATED.search(t[:m.start()]):
            return what
    return None


MULTI_STEP = re.compile(r"\b(?:and then|after that|after this|afterwards|followed by)\b|"
                        r"\bthen (?:lock|play|open|send|shut|restart|sign|start|turn|mute|put|set|pause|skip)\b")


STEP_SPLIT = re.compile(r"\s*(?:,?\s*\band then\b|,?\s*\bafter that\b|,?\s*\bthen\b|,?\s*\band\b|[,;.](?=\s+\w))\s*", re.I)
PRESS_RE = re.compile(r"^(?:please\s+)?(?:press|hit|tap|push)\s+(?:the\s+)?(?:letter\s+)?(.+?)(?:\s+(?:key|button|keys))?(?:\s+please)?$")
KEY_WORDS = {"control": "ctrl", "ctl": "ctrl", "escape": "esc", "return": "enter", "windows": "win", "spacebar": "space", "space bar": "space",
             "delete": "delete", "backspace": "backspace", "page down": "pagedown", "page up": "pageup",
             "up arrow": "up", "down arrow": "down", "left arrow": "left", "right arrow": "right", "arrow up": "up",
             "arrow down": "down", "arrow left": "left", "arrow right": "right", "caps lock": "capslock",
             "print screen": "printscreen", "f 5": "f5", "alternate": "alt"}
KNOWN_KEYS = set("abcdefghijklmnopqrstuvwxyz0123456789") | {f"f{i}" for i in range(1, 13)} | {
    "ctrl", "alt", "shift", "win", "esc", "enter", "space", "tab", "delete", "backspace", "home", "end", "pagedown",
    "pageup", "up", "down", "left", "right", "capslock", "printscreen", "insert"}


def press_keys_of(t):
    """'press d', 'hit enter', 'press control shift t', 'press ctrl plus s' -> 'd', 'enter', 'ctrl+shift+t', 'ctrl+s'.
    None when the words after 'press' are not all keys ('press the play button on the site' goes to the model)."""
    m = PRESS_RE.match(t)
    if not m:
        return None
    s = m.group(1).replace("+", " plus ")
    for spoken, key in sorted(KEY_WORDS.items(), key=lambda kv: -len(kv[0])):
        s = re.sub(rf"\b{spoken}\b", key, s)
    parts = [p for p in re.split(r"\s+(?:plus|and|then)?\s*|\s+", s) if p and p not in ("plus", "and")]
    if not parts or len(parts) > 4 or not all(p in KNOWN_KEYS for p in parts):
        return None
    return "+".join(dict.fromkeys(parts))


# YouTube Music's Song / Video switch: "video mode", "switch to audio", "play the video version", "play kesariya video version"
MODE_WORD = r"(?:video|audio|song|music)"
MODE_ONLY = re.compile(rf"^(?:(?:switch|change|go|turn)(?: it)?(?: back)? to |play |show(?: me)? |put on )?(?:the |a )?{MODE_WORD}"
                       rf"(?: mode| version| only)(?: of (?:this|it|the song))?(?: please)?$"
                       rf"|^(?:switch|change|go)(?: it)?(?: back)? to (?:the )?{MODE_WORD}$|^show(?: me)? the video$"
                       rf"|^(?:click|press|tap|hit|select)(?: on)?(?: the)? {MODE_WORD}(?: button| option| tab| switch)?$", re.I)
MODE_SONG = re.compile(rf"^(?:play |put on )(?:the )?(?P<a>.+?) {MODE_WORD} version$|^(?:play |put on )(?:the )?{MODE_WORD} version of (?P<b>.+)$", re.I)


def music_mode_of(text):
    """{"action": "music_mode", "mode": "Video" or "Song", "query": song or ""} for the Song / Video switch, else None."""
    t = re.sub(r"[.!?,]+$", "", (text or "").strip()).strip()
    m = MODE_ONLY.match(t) or MODE_SONG.match(t)
    if not m:
        return None
    query = (m.groupdict().get("a") or m.groupdict().get("b") or "").strip()
    rest = t.lower().replace(query.lower(), " ") if query else t.lower()
    return {"action": "music_mode", "mode": "Video" if re.search(r"\bvideo\b", rest) else "Song", "query": query}


def parse(text):
    """Return a command dict, or None when this is not a simple command (hand it to the model).

    {"action": "next"} · {"action": "volume_set", "value": 60} · {"action": "volume_up", "value": 10}
    {"action": "play", "query": "...", "service": "youtube_music"} · {"action": "open_app", "name": "outlook"}
    {"action": "power", "what": "lock"}
    """
    t = normalise(text)
    if not t:
        return None
    parts = [p.strip() for p in STEP_SPLIT.split(text) if p and p.strip(" ,.")]
    if len(parts) > 1:              # "play X and open downloads": every part a known command -> all of them, in order
        steps = [parse(p) for p in parts]
        if all(steps) and not any(s["action"] in ("steps", "power") for s in steps):     # power keeps its own rules
            return {"action": "steps", "steps": steps}
    if MULTI_STEP.search(t):        # several steps in order go to the model; the one command inside would skip the rest
        return None
    mode = music_mode_of(text)
    if mode:
        return mode
    site = re.match(r"^\W*(?:(?:hey|ok|okay)\s+)?(?:jarvis\W+)?(?:please\s+)?(?:open|go to|visit|launch)\s+((?:https?://)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:/\S*?)?)[.!]?$",
                    text.strip(), re.I)
    if site:                        # "open youtube.com": a web address, not an app called "youtube com"
        return {"action": "open_url", "url": site.group(1)}
    keys = press_keys_of(t)
    if keys and not power_intent(t):        # "press windows l" stays a lock, with its own safety rules
        return {"action": "press", "keys": keys}
    from . import alarms, memory
    try:
        from . import ada               # private (ada cluster), not in the public repo
    except ImportError:
        ada = None
    op = ada and ada.parse(t)
    if op:
        return {"action": "ada", "op": op}
    mem = memory.parse(text)
    if mem:
        return {"action": "memory", **mem}
    alarm = alarms.parse(text)      # the raw text: normalise turns 6:30 into "6 30"
    if alarm:
        return {"action": "alarm", **alarm}
    if re.search(r"\b(?:my|the|today s|todays) (?:schedule|timetable|time table|classes|lectures)\b|\b(?:classes|lectures)\b", t) \
            and re.search(r"\btoday\b|^(?:my )?(?:schedule|timetable)$|\b(?:what|which|any|tell|read)\b", t) \
            and len(t.split()) <= 9 and not re.search(r"\b(?:set|make|create|add|change|update|save|write|cancel|bunk|skip)\b", t):
        return {"action": "schedule"}
    if re.search(r"\b(?:what can (?:i|you)|how reliable|how smart|what are you good at|can i (?:rely|trust)|what can i trust)\b", t) \
            and len(t.split()) <= 10:
        return {"action": "canido"}
    if re.fullmatch(r"(?:where (?:did|was) i (?:leave off|left off|stop|stopped)|what was i (?:doing|working on)(?: last)?|"
                    r"where i left off)(?: last time| yesterday)?", t):
        return {"action": "left_off", "reopen": False}
    if re.fullmatch(r"(?:reopen|re open|open again|restore) (?:my |the )?(?:work|last files?|last work|what i was doing|where i left off)", t):
        return {"action": "left_off", "reopen": True}
    m = re.search(r"\b(hot ?spot)\b", t) or re.search(r"\b(wi ?fi|wifi|bluetooth|blue tooth)\b", t)   # "wifi hotspot" is the hotspot
    if m and len(t.split()) <= 8 and not re.search(r"\b(?:password|connect to|which|how|why|speed|slow)\b", t):
        what = {"w": "wifi", "b": "bluetooth", "h": "hotspot"}[m.group(1)[0]]
        state = ("status" if re.match(r"(?:is|are|check|what s|whats) ", t) else
                 "off" if re.search(r"\b(?:off|disable|stop|band)\b", t) else
                 "on" if re.search(r"\b(?:on|enable|start|chalu)\b", t) else "status" if re.search(r"\b(?:is|status)\b", t) else None)
        if state:
            return {"action": "radio", "what": what, "state": state}
    if re.search(r"\b(?:vpn|openvpn|open vpn)\b", t) and len(t.split()) <= 8:
        op = ("disconnect" if re.search(r"\b(?:off|disconnect|stop|close|kill|disable)\b", t)
              else "status" if re.search(r"\b(?:is|status|connected\?|check)\b", t) and not re.search(r"\b(?:on|connect|start|enable)\b", t)
              else "connect")
        return {"action": "vpn", "what": op}
    for action, pattern in PATTERNS:
        if re.match(pattern, t):
            if action == "pause":
                from . import alarms
                if alarms.ringing():           # "jarvis stop" while an alarm rings stops the alarm, not the music
                    return {"action": "alarm", "op": "stop"}
            return {"action": action}

    is_play = bool(re.match(r"(play|put on|start playing|listen to)\s+\S", t))
    what = None if is_play else power_intent(t)       # "play lock me up" is a song
    if what:
        return {"action": "power", "what": what}
    t = ON_DEVICE.sub("", t)
    if not is_play and re.search(r"\bvolume\b|\b(louder|quieter|softer)\b", t) or re.match(r"^(?:turn|bring|take|pump|crank) (?:it |that )?(?:up|down)\b", t):
        # an exact level: "volume 60", "set volume to sixty percent", "volume to max", "60 percent volume"
        m = (re.search(rf"\bvolume (?:to |at |on |level )?(?:to )?{NUM}(?: percent)?$", t)
             or re.search(rf"\b(?:set|make|put|change)(?: the)? volume {NUM}(?: percent)?$", t)
             or re.search(rf"^{NUM} percent volume$", t))
        if m:
            n = to_number(m.group(1))
            if n is not None and 0 <= n <= 100:
                return {"action": "volume_set", "value": n}
        down = re.search(r"\b(down|lower|lesser|reduce|decrease|drop|less|quieter|softer|quiet|minus|low)\b", t)
        up = re.search(r"\b(up|raise|increase|higher|louder|more|boost|plus|pump|crank|bump)\b", t)
        if up and not down:
            return {"action": "volume_up", "value": _vol_delta(t)}
        if down and not up:
            return {"action": "volume_down", "value": _vol_delta(t)}
        return None

    m = re.match(r"^(?:play|put on|start playing|listen to)\s+(.+)$", t)
    if m:
        query, service = m.group(1), "youtube_music"
        for name, svc in sorted(SERVICES.items(), key=lambda kv: -len(kv[0])):
            tail = re.search(rf"\s+(?:on|in|using|from|via)\s+(?:the\s+)?{name}$", query)
            if tail:
                query, service = ON_DEVICE.sub("", query[:tail.start()]), svc
                break
        query = re.sub(r"^(?:the |me |a |some )?(?:song|track|music|tune)s? ", "", query).strip()
        query = re.sub(r"\s+(?:song|music)$", "", query).strip() if len(query.split()) > 2 else query
        if query:
            return {"action": "play", "query": query, "service": service}

    m = re.fullmatch(rf"in (?:the |my )?({FOLDER_NAMES})(?: folder)?,? (?:open|show|go to) (?:the |my )?(?:folder |directory )?(?:called |named )?([a-z0-9 _.-]{{2,40}}?)(?: folder| directory)?", t)
    if m:                           # "in download folder open folder resume"
        return {"action": "open_folder", "path": f"{m.group(1)}/{m.group(2).strip()}"}
    m = CLOSE_RE.match(t)
    if m and (m.group(1) in ("close", "quit", "kill", "exit") or m.group(2) in desktop_aliases()):   # a misheard "close" only before a known app
        return {"action": "close_app", "name": m.group(2)}
    m = re.match(r"^(?:open|launch|start|show|go to|browse|take me to)\s+(.+)$", t)
    if m:
        rest = m.group(1)
        spec = _folder_spec(rest)
        if spec:
            return {"action": "open_folder", "path": spec}
        if re.fullmatch(r"(?:the )?(?:files? |windows )?explorer|this pc|my computer", rest):
            return {"action": "open_app", "name": "file explorer"}
        m = re.match(r"^(?:open|launch|start|run)\s+(?:the\s+)?([a-z0-9 ]{2,30})$", t)
        if m and not re.search(r"\b(file|folder|script|program|code|website|site|page|link|document)\b", m.group(1)):
            return {"action": "open_app", "name": m.group(1).strip()}
    return None


CLOSE_RE = re.compile(r"^(close|quit|kill|exit|puris|paris|clothes|cross|clues|clause|klaus|closed)\s+(?:the\s+)?"
                      r"(?!jarvis|tabs?\b|windows?\b|it\b|this\b|that\b|all\b|down\b|everything)([a-z0-9 ]{2,30}?)(?:\s+app)?$")


def desktop_aliases():
    from .desktop import ALIASES
    return set(ALIASES) | {"spotify", "whatsapp", "vs code", "settings", "camera", "teams", "discord"}


FOLDER_NAMES = r"documents?|docs|downloads?|desktop|pictures?|photos|images|music|songs|videos?|movies|recycle bin|home|jarvis"
DRIVE = r"(?:[a-z] drive|drive [a-z]|[a-z]:)"


def _folder_spec(rest):
    """The folder named in 'open ...' (documents, d drive, 'reports folder', 'explorer ... then the downloads folder')."""
    m = re.fullmatch(rf"(?:the |my )?([a-z0-9 _.-]{{2,40}}?) (?:folder|directory) (?:in|inside|from) (?:the |my )?({FOLDER_NAMES})(?: folder)?", rest)
    if m:                           # "resume folder in downloads": the folder inside that one, not downloads itself
        return f"{m.group(2)}/{m.group(1)}"
    last = re.split(r"\b(?:in that|in it|and then|and|then)\s+(?:open|show|go to)\s+|\bin\s+(?=(?:the |my )?(?:" + FOLDER_NAMES + r"))", rest)[-1]
    last = re.sub(r"^(?:the |my |a )+", "", last.strip())
    if re.fullmatch(rf"(?:{FOLDER_NAMES}|{DRIVE})(?: folder| directory)?", last):
        return re.sub(r" (?:folder|directory)$", "", last)
    m = re.fullmatch(r"([a-z0-9 _.-]{2,40}) (?:folder|directory)", last)        # "project reports folder"
    if m and not re.search(r"\b(file|explorer)\b", m.group(1)):
        return m.group(1).strip()
    m = re.fullmatch(r"(?:folder|directory) (?:called |named )?([a-z0-9 _.-]{2,40})", last)
    return m.group(1).strip() if m else None


def run(cmd, toolbox=None):
    """Do a parsed command; returns a short sentence to show or say."""
    action = cmd["action"]
    if action == "steps":
        out = []
        for step in cmd["steps"]:
            out.append(run(step, toolbox))
            time.sleep(0.8) if step["action"] in ("play", "open_app", "open_folder", "open_url") else None   # let the window come up
        return " ".join(out)
    if action == "music_mode":
        from . import desktop
        mode = cmd["mode"]
        if not cmd.get("query"):
            done = desktop.music_switch(mode)
            if done in ("DONE", "ALREADY"):
                return f"{mode} mode." if done == "DONE" else f"It is already in {mode.lower()} mode."
        query = cmd.get("query") or last_song()          # no switch on screen: play that version of the song instead
        if cmd.get("query"):
            save_last_song(query)
        return desktop.play_music(f"{query} {'official video' if mode == 'Video' else 'audio'}")
    if action == "press":
        from . import pc
        return pc.press_keys(cmd["keys"])
    if action == "play":
        from . import desktop, vocab
        query = cmd["query"]
        if GENERIC_MUSIC.match(query):           # "play songs for me": no song named, so the last one played
            query = last_song()
        else:
            vocab.remember(query)
            save_last_song(query)
        return desktop.play_music(query, cmd.get("service", "youtube_music"))
    if action == "ada":
        from . import ada
        return ada.run(cmd["op"])
    if action == "alarm":
        from . import alarms
        return alarms.run(cmd)
    if action == "memory":
        from . import memory
        return memory.run(cmd)
    if action in ("time", "battery", "screenshot"):
        from . import desktop
        if action == "screenshot":
            from .tui import default_folder
            return desktop.screenshot(default_folder())
        return desktop.clock() if action == "time" else desktop.battery()
    if action == "power":
        from . import desktop
        return desktop.power(cmd["what"])
    if action == "schedule":
        from . import timetable
        return timetable.today_text()
    if action == "canido":
        from . import reliability
        from .tui import load_config
        return reliability.card(load_config().get("model") or "forge3")
    if action == "left_off":
        from . import desktop
        return desktop.left_off(cmd["reopen"])
    if action == "radio":
        from . import desktop
        return desktop.radio(cmd["what"], cmd["state"])
    if action == "vpn":
        from . import desktop
        return desktop.vpn(cmd["what"])
    if action == "open_app":
        from . import desktop
        return desktop.open_app(cmd["name"])
    if action == "open_url":
        from . import desktop
        return desktop.open_url(cmd["url"])
    if action == "close_app":
        from . import desktop
        return desktop.close_app(cmd["name"])
    if action == "open_folder":
        from . import desktop
        return desktop.open_folder(cmd["path"])
    out = media.do(action, cmd.get("value"))
    if action == "resume" and out == "Playing." and media.audio_active(2.5) is False:
        from . import desktop                # the play key reached no paused player: nothing was open, so start a song
        return desktop.play_music(last_song())
    return out


GENERIC_MUSIC = re.compile(r"^(?:some|a|any|my|the)?\s*(?:songs?|music|tunes?|tracks?|something)(?:\s+(?:music|songs?))?$", re.I)
DEFAULT_SONG = "top hindi songs mix"


def _last_song_path():
    from .session import forge_home
    return forge_home() / "last_song.txt"


def last_song():
    try:
        return _last_song_path().read_text(encoding="utf-8").strip() or DEFAULT_SONG
    except OSError:
        return DEFAULT_SONG


def save_last_song(query):
    try:
        _last_song_path().write_text(query, encoding="utf-8")
    except OSError:
        pass
