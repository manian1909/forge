"""Tools that work with what is on the PC right now: the clipboard, the screen, typing into the app in front, and
finding your own files by what they are about.

The screen is read by the small vision model (vision.VISION_MODEL); with OLLAMA_MAX_LOADED_MODELS=1 Ollama swaps it in
for the call and jarvis's model back after, so a screen question takes 20-60 s on the 4 GB GPU.
"""

import json
import os
import re
import time
from pathlib import Path

from .session import forge_home

SCREEN_PROMPT = ("This is a screenshot of the user's Windows screen. {question} Read any text that matters word for word "
                 "(error messages, titles, numbers). Be concrete and brief.")
INDEX_DIRS = ("Documents", "Downloads", "Desktop")
TEXT_EXT = {".txt", ".md", ".py", ".csv", ".json", ".html", ".js", ".java", ".c", ".cpp"}
DOC_EXT = {".txt", ".md", ".pdf", ".docx", ".pptx"}      # code files filled the 4000-file cap and drowned the documents
INDEX_MAX_FILES = 4000
INDEX_AGE_S = 6 * 3600


# ------------------------------------------------------------------------------------------- clipboard
def clipboard(action="read", text=None):
    import pyperclip
    if action == "write":
        pyperclip.copy(text or "")
        return f"Copied {len(text or '')} characters to the clipboard."
    got = pyperclip.paste() or ""
    return got if got.strip() else "The clipboard is empty (or holds a picture, not text)."


# ------------------------------------------------------------------------------------------- screen
def read_screen(question="Describe what is on the screen."):
    from PIL import ImageGrab
    from . import vision
    png = forge_home() / "screen.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    shot = ImageGrab.grab(all_screens=False)
    shot.thumbnail((1600, 1600))                 # enough to read text; a 4K grab would not fit the vision model's context
    shot.save(png)
    return vision.describe_image(png, SCREEN_PROMPT.format(question=question.strip().rstrip("?") + "?"))


# ------------------------------------------------------------------------------------------- typing
KEY_RE = re.compile(r"^[a-z0-9]+(\+[a-z0-9]+)*$")


def type_text(text, enter=False):
    """Types into whatever window is in front (the user approved it first: NEEDS_CONFIRMATION)."""
    import pyautogui
    time.sleep(0.6)                              # the approval prompt hands focus back first
    pyautogui.write(text, interval=0.01) if text.isascii() else _paste(text)
    if enter:
        pyautogui.press("enter")
    return f"Typed {len(text)} characters" + (" and pressed Enter." if enter else ".")


def _paste(text):
    import pyautogui
    import pyperclip
    old = pyperclip.paste()
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.2)
    pyperclip.copy(old)


def press_keys(keys):
    """'ctrl+s', 'alt+tab', 'enter', 'ctrl+shift+t'."""
    import pyautogui
    keys = keys.strip().lower().replace(" ", "")
    if not KEY_RE.match(keys):
        return "Error: give keys like ctrl+s, alt+tab or enter."
    time.sleep(0.6)
    pyautogui.hotkey(*keys.split("+"))
    return f"Pressed {keys}."


# ------------------------------------------------------------------------------------------- file search
def _text_of(path, limit=4000):
    ext = path.suffix.lower()
    try:
        if ext in TEXT_EXT:
            return path.read_text(encoding="utf-8", errors="replace")[:limit]
        if ext == ".pdf":
            from pypdf import PdfReader
            return " ".join((p.extract_text() or "") for p in PdfReader(str(path)).pages[:3])[:limit]
        if ext == ".docx":
            import docx
            return " ".join(p.text for p in docx.Document(str(path)).paragraphs)[:limit]
        if ext == ".pptx":
            from pptx import Presentation
            return " ".join(s.text for sl in Presentation(str(path)).slides[:8] for s in sl.shapes if s.has_text_frame)[:limit]
    except Exception:  # noqa: BLE001 - a broken or locked file is just left out
        return ""
    return ""


def _index_file():
    return forge_home() / "file_index.json"


def build_index(roots=None):
    """{path: [mtime, words]} for documents under Documents, Downloads and Desktop; unchanged files keep their text."""
    roots = roots or [Path.home() / d for d in INDEX_DIRS]
    try:
        old = json.loads(_index_file().read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError):
        old = {}
    files = {}
    for root in roots:
        for dirpath, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith((".", "node_modules", "__pycache__", "venv"))]
            for n in names:
                p = Path(dirpath) / n
                if p.suffix.lower() not in DOC_EXT or len(files) >= INDEX_MAX_FILES:
                    continue
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                key = str(p)
                files[key] = old[key] if key in old and old[key][0] == mtime else [mtime, _text_of(p)]
    _index_file().parent.mkdir(parents=True, exist_ok=True)
    _index_file().write_text(json.dumps({"built": time.time(), "files": files}), encoding="utf-8")
    return files


def find_files(query, limit=8, roots=None):
    """Your documents ranked by how well their name and first pages match what you described."""
    try:
        data = json.loads(_index_file().read_text(encoding="utf-8"))
        files = data["files"] if time.time() - data["built"] < INDEX_AGE_S and not roots else build_index(roots)
    except (OSError, ValueError, KeyError):
        files = build_index(roots)
    if not files:
        return "No documents found in Documents, Downloads or Desktop."
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    paths = list(files)
    docs = [(Path(p).stem.replace("_", " ").replace("-", " ") + " ") * 3 + files[p][1] for p in paths]   # the name counts more
    vec = TfidfVectorizer(stop_words="english", sublinear_tf=True, ngram_range=(1, 2), min_df=1)
    scores = cosine_similarity(vec.fit_transform(docs + [query]))[-1][:-1]
    best = sorted(range(len(paths)), key=lambda i: -scores[i])[:limit]
    hits = [f"{paths[i]}  (match {scores[i]:.2f})" for i in best if scores[i] > 0.02]
    return "\n".join(hits) if hits else f"Nothing in your documents matches '{query}'."
