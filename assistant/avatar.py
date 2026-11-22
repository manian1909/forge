"""Jarvis's face: a small always-on-top window in the corner of the screen.

It shows while she listens or talks and hides otherwise, and during full-screen apps (games, videos). The mouth moves
while she speaks, the eyes blink, and a ring glows while she listens. Costs no GPU (plain tkinter, 15 frames a second).

Your own character: put idle.png and talk.png (same size, about 200x200) in ~/.forge/avatar/ and they are used instead
of the drawn face (talk.png while she speaks). Turn it off with "avatar": false in ~/.forge/config.json.
"""

import random
import threading
import time

from .session import forge_home

SIZE = 170
HIDE_AFTER_S = 4.0            # stays up a little after she finishes


def state_of(speaking, ducked):
    """'talk' while her voice plays, 'listen' while other apps are lowered for you, else 'idle'."""
    return "talk" if speaking else "listen" if ducked else "idle"


class Avatar:
    def __init__(self, speaking, ducked):
        self.speaking, self.ducked = speaking, ducked        # functions polled on the window's own thread
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, name="jarvis-avatar", daemon=True).start()
        return self

    def _run(self):
        import tkinter as tk
        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        key = "#010203"
        root.configure(bg=key)
        try:
            root.attributes("-transparentcolor", key)       # only the face shows, no square window around it
        except tk.TclError:
            pass
        x, y = root.winfo_screenwidth() - SIZE - 24, root.winfo_screenheight() - SIZE - 70
        root.geometry(f"{SIZE}x{SIZE}+{x}+{y}")
        c = tk.Canvas(root, width=SIZE, height=SIZE, bg=key, highlightthickness=0)
        c.pack()
        images = self._images(tk)
        shown, last_active, blink_until, next_blink = True, 0.0, 0.0, time.time() + 3

        def frame():
            nonlocal shown, last_active, blink_until, next_blink
            if self.stop.is_set():
                root.destroy()
                return
            try:
                st = state_of(self.speaking(), self.ducked())
            except Exception:  # noqa: BLE001 - never take the chat down over a picture
                st = "idle"
            now = time.time()
            if st != "idle":
                last_active = now
            want = now - last_active < HIDE_AFTER_S and not _fullscreen()
            if want != shown:
                root.deiconify() if want else root.withdraw()
                shown = want
            if shown:
                if now > next_blink:
                    blink_until, next_blink = now + 0.15, now + random.uniform(2.5, 5.5)
                c.delete("all")
                mouth = random.choice((0.2, 0.6, 1.0)) if st == "talk" else 0.0
                if images:
                    c.create_image(SIZE // 2, SIZE // 2, image=images["talk" if st == "talk" and mouth > 0.3 else "idle"])
                else:
                    draw_face(c, mouth, now < blink_until)
                if st == "listen":
                    c.create_oval(4, 4, SIZE - 4, SIZE - 4, outline="#5fd3ff", width=4)
            root.after(66, frame)

        root.withdraw()
        shown = False
        frame()
        root.mainloop()
        import gc
        del c, images, root, frame         # Tk objects must die on this thread, or Python crashes at exit
        gc.collect()

    @staticmethod
    def _images(tk):
        d = forge_home() / "avatar"
        try:
            if (d / "idle.png").exists() and (d / "talk.png").exists():
                return {"idle": tk.PhotoImage(file=str(d / "idle.png")), "talk": tk.PhotoImage(file=str(d / "talk.png"))}
        except tk.TclError:
            pass
        return None


def draw_face(c, mouth, blink):
    s = SIZE
    c.create_oval(s * .12, s * .06, s * .88, s * .9, fill="#2b1a3a", outline="")          # hair
    c.create_oval(s * .22, s * .18, s * .78, s * .84, fill="#f6d5c3", outline="")          # face
    c.create_rectangle(s * .2, s * .14, s * .8, s * .32, fill="#2b1a3a", outline="")       # fringe
    for ex in (.38, .62):
        if blink:
            c.create_line(s * (ex - .06), s * .5, s * (ex + .06), s * .5, fill="#2b1a3a", width=3)
        else:
            c.create_oval(s * (ex - .05), s * .44, s * (ex + .05), s * .56, fill="#3a2a6a", outline="")
            c.create_oval(s * (ex - .015), s * .46, s * (ex + .015), s * .49, fill="white", outline="")
    c.create_oval(s * .3, s * .58, s * .38, s * .62, fill="#f3a8a8", outline="")          # cheeks
    c.create_oval(s * .62, s * .58, s * .7, s * .62, fill="#f3a8a8", outline="")
    h = 2 + mouth * s * .07
    c.create_oval(s * .44, s * .68 - h / 2, s * .56, s * .68 + h / 2, fill="#b0405a", outline="")


_fs = [0.0, False]


def _fullscreen():
    """Asked at most every 2 s (it walks the windows)."""
    if time.time() - _fs[0] > 2:
        try:
            from .governor import _fullscreen_window
            _fs[1] = bool(_fullscreen_window())
        except Exception:  # noqa: BLE001
            _fs[1] = False
        _fs[0] = time.time()
    return _fs[1]


def start_for(ui, bridge):
    """Show the avatar for this terminal jarvis unless "avatar": false is in the config."""
    from .tui import load_config
    if load_config().get("avatar", True) is False:
        return None
    voice = lambda: getattr(bridge, "voice", None)          # the listener may start after the window
    return Avatar(speaking=lambda: ui.speaker.busy(),
                  ducked=lambda: bool(voice() and voice().duck.depth > 0)).start()
