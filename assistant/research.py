"""Research jobs ("find out about X on the internet and write it up") without the model driving the steps.

An 8B model loses a job like this in a tool loop: it re-reads the files, repeats one search, and never saves anything.
So code does the steps (read the files the request names, search, open pages, write the document) and the model is only
asked two small things in a fixed JSON form: what a topic is and what to search for, and whether ONE page is relevant.
A one-off job does ROUNDS rounds and ends; a repeating job does one round at a time for ever, with new searches.
"""

import json
import re
import time
from pathlib import Path

from . import tasks
from .tools import norm_url, text_to_docx, unsafe_folder

ROUNDS = 2               # rounds of a one-off job (one search per topic each)
PAGES_PER_QUERY = 3      # about 45 s of model time per page on this laptop
MIN_PAGE_CHARS = 400
SOURCE_CHARS = 5000      # of a file the request names, as much as the model is shown
RESEARCH_RE = re.compile(r"\bresearch\b|\b(search|surf|brows)\w*\b.{0,40}\b(internet|web|online)\b", re.I | re.S)
FIND_RE = re.compile(r"\b(find|gather|collect|get|dig up)\b.{0,60}\b(info|information|details|everything)\b", re.I | re.S)
WEB_RE = re.compile(r"\b(internet|web|online|surf\w*)\b", re.I)
PATH_RE = re.compile(r"""['"]([A-Za-z]:[\\/][^'"\n]+)['"]|([A-Za-z]:[\\/][^\s"'<>|*?]+)""")
OUT_NAME_RE = re.compile(r"[\w-]+\.(?:txt|md|docx)\b", re.I)
# shortcut: only the common nouns; a request that points at something else it did not give still goes to a search
POINTS_RE = re.compile(r"\b(?:these|those|the (?:above|following|attached|same))\s+(?:\w+\s+){0,2}?"
                       r"(projects?|files?|docs?|documents?|papers?|links?|repos?|items?|things?|topics?|ideas?)\b", re.I)

STR = {"type": "string"}
PLAN_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["name", "summary", "queries"],
               "properties": {"name": STR, "summary": STR, "queries": {"type": "array", "items": STR}}}
PLAN_SYSTEM = ("You prepare a web research. Read the text and give JSON: name (the short name of the project or topic), summary "
               "(what it is and what it tries to do, in 2 sentences), queries (5 different web searches of 3 to 6 plain words each "
               "that would find existing tools, research papers and open-source projects doing the same thing). Every query "
               "describes the WHOLE idea in general words, not one part of it, and never uses the project's own name.")
PAGE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["relevant", "title", "kind", "what", "relation"],
               "properties": {"relevant": {"type": "boolean"}, "title": STR, "kind": STR, "what": STR, "relation": STR}}
PAGE_SYSTEM = ("You judge ONE web page for a research about a project. Give JSON: relevant (true only if the page is about a tool, "
               "paper, product or open-source project that does something close to the project; false for unrelated pages, shops, "
               "login pages and bare lists of links), title (the name of the thing on the page), kind ('tool', 'paper', "
               "'open-source project', 'article' or 'other'), what (what it is and does, 2 sentences, only from the page), relation "
               "(how it is like the project and how it differs, 1 or 2 sentences). Use only what the page says. Never invent.")


def applies(prompt):
    """True for a request to look something up on the web and write it up (a 'rows in a sheet' hunt is harvest's or the agent's)."""
    from . import harvest
    asks = RESEARCH_RE.search(prompt) or (FIND_RE.search(prompt) and WEB_RE.search(prompt))
    return bool(asks) and not tasks.SHEET_RE.search(prompt) and not harvest.applies(prompt)


def named_paths(prompt):
    return [Path(p.rstrip(".,;:)")) for p in dict.fromkeys(a or b for a, b in PATH_RE.findall(prompt))]


def question(prompt):
    """What to ask back when the request points at something it did not give ('these 2 projects' and nothing else); else ''."""
    m = POINTS_RE.search(prompt)
    given = named_paths(prompt) or re.search(r"https?://", prompt) or ":" in prompt or len(prompt) > 200
    if not m or given:
        return ""
    return (f"Which {m.group(1)} do you mean? All I got was the message itself, so there's nothing for me to look at. "
            "Send me their names, links or file paths (or paste what they're about) and I'll get on it.")


def read_source(path):
    from .tools import docx_to_text
    try:
        return docx_to_text(path) if path.suffix.lower() == ".docx" else path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def sources(prompt):
    """(name, text) of every readable file the request names; with none, the request itself is the one topic."""
    found = [(p.stem, read_source(p)) for p in named_paths(prompt) if p.is_file()]
    return [(n, t) for n, t in found if t.strip()] or [("", prompt)]


def out_path(task, results_dir):
    """Where the write-up goes: the file the request names (in the folder it names), else a file in the results folder.
    A folder that may never be written to (unsafe_folder) falls back to the results folder."""
    prompt, paths = task["prompt"], named_paths(task["prompt"])
    given = {p.name.lower() for p in paths if p.is_file()}
    name = next((n for n in OUT_NAME_RE.findall(prompt) if n.lower() not in given), "")
    whole = next((p for p in paths if name and p.name.lower() == name.lower()), None)
    folder = whole.parent if whole else next((p for p in paths if p.is_dir()), None)
    if folder is None or unsafe_folder(folder):
        folder = Path(results_dir or tasks.folder())
    ext = ".docx" if re.search(r"\b(docx?|word)\b", prompt, re.I) else ".md"
    return folder / (name or f"{tasks._slug(prompt)}-research{ext}")


def state(task):
    return task.setdefault("research", {"topics": [], "seen": [], "found": []})


def _form(ask, text):
    """One model call that must come back as a JSON object; anything else is {} (the caller copes, the call is not repeated)."""
    try:
        data = json.loads(ask(text))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _queries(data, used=()):
    seen = {q.lower() for q in used}
    out = []
    for q in data.get("queries") or []:
        q = " ".join(str(q).split())
        if len(q.split()) >= 3 and q.lower() not in seen:      # "attacker agent" names one part, and finds everything but the idea
            seen.add(q.lower())
            out.append(q)
    return out


def make_topic(plan, name, text):
    data = _form(plan, text[:SOURCE_CHARS])
    name = str(data.get("name") or name or " ".join(text.split()[:6])).strip()
    return {"name": name, "summary": str(data.get("summary") or " ".join(text.split())[:300]).strip(),
            "queries": _queries(data) or [" ".join(text.split()[:8])], "used": []}


def more_queries(plan, topic):
    return _queries(_form(plan, f"{topic['name']}: {topic['summary']}\n\nThese searches were already run, so give 5 different "
                                f"ones (other angles, other words): {'; '.join(topic['used'][-15:])}"), topic["used"])


def judge_page(judge, topic, url, page):
    """The finding for one page, or None when the model says it is not relevant (or did not answer in the form)."""
    data = _form(judge, f"PROJECT: {topic['name']}\n{topic['summary']}\n\nPAGE ({url}):\n{page[:3000]}")
    if data.get("relevant") is not True or not str(data.get("what") or "").strip():
        return None
    return {"topic": topic["name"], "url": url, "title": str(data.get("title") or url).strip()[:120],
            "kind": str(data.get("kind") or "other").strip()[:30], "what": str(data["what"]).strip(),
            "relation": str(data.get("relation") or "").strip()}


def document(task):
    """The whole write-up as text ('# ' headings, so text_to_docx can turn it into a Word file)."""
    r, out = state(task), []
    for t in r["topics"]:
        mine = [f for f in r["found"] if f["topic"] == t["name"]]
        out += [f"# {t['name']}", "", t["summary"], "", f"## Similar work found on the web ({len(mine)})", ""]
        for f in mine:
            out += [f"### {f['title']} ({f['kind']})", f["url"], f"What it is: {f['what']}"]
            out += [f"How it relates: {f['relation']}"] if f["relation"] else []
            out.append("")
        if not mine:
            out += ["Nothing close has turned up yet.", ""]
        out += ["Searches run: " + "; ".join(t["used"]), ""]
    return "\n".join(out)


def write_doc(task, results_dir, log=lambda m: None):
    path = Path(state(task).setdefault("out", str(out_path(task, results_dir))))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() == ".docx":
            text_to_docx(document(task), path)
        else:
            path.write_text(document(task), encoding="utf-8")
        task["doc_file"] = str(path)
    except OSError as e:            # open in Word, a read-only folder: the findings stay in the task and the next write retries
        log(f"could not write {path}: {type(e).__name__}: {e}")
    return path


def fetch_text(url):
    from .tools import Toolbox
    return Toolbox(tasks.folder()).fetch_url(url)


def _patient(fn, arg, between, sleep, tries=3):
    """fn(arg), tried again after a pause when it raises: this laptop's DNS fails single lookups while the network is up.
    None when it never worked. With the network really down it waits for it first (that wait does not use up a try)."""
    for attempt in range(tries):
        try:
            return fn(arg)
        except Exception:  # noqa: BLE001 - a dead page, a blocked site, a dropped lookup
            while not tasks.network_up():
                between()
                sleep(30)
            if attempt < tries - 1:
                sleep(5 * (attempt + 1))
    return None


def run_round(task, results_dir, log, llm=None, between=lambda: None, search=None, fetch=None, plan=None, judge=None, sleep=time.sleep):
    """One round: a new search for every topic, its unseen pages judged one by one, the document rewritten after each
    finding. Returns how many findings were added. ``between`` raises to cancel or step aside; everything found so far is
    in the task, so the next call carries on. ``search``, ``fetch``, ``plan`` and ``judge`` are injectable for tests."""
    from . import harvest
    search, fetch = search or harvest.ddgs_urls, fetch or fetch_text
    plan = plan or harvest.llm_ask(llm, PLAN_SYSTEM, PLAN_SCHEMA, 500)
    judge = judge or harvest.llm_ask(llm, PAGE_SYSTEM, PAGE_SCHEMA, 400)
    r, stats = state(task), tasks.stats_of(task)
    stats["rounds"] += 1
    if not r["topics"]:
        for name, text in sources(task["prompt"]):
            between()
            r["topics"].append(make_topic(plan, name, text))
            log(f"topic: {r['topics'][-1]['name']} | searches planned: {'; '.join(r['topics'][-1]['queries'])}")
        tasks.save(task)
    seen, new = {norm_url(u) for u in r["seen"]}, 0
    for t in r["topics"]:
        between()
        t["queries"] = t["queries"] or more_queries(plan, t)
        if not t["queries"]:
            log(f"no new search ideas for {t['name']} this round")
            continue
        query = t["queries"][0]
        log(f"search ({t['name']}): {query}")
        urls = _patient(search, query, between, sleep)
        if urls is None:                # the query stays first in line for the next round
            log("the search did not go through (network); it is kept for the next round")
            continue
        t["used"].append(t["queries"].pop(0))
        stats["searches"] += 1
        opened = 0
        for url in [u for u in urls if norm_url(u) not in seen]:
            if opened >= PAGES_PER_QUERY:
                break
            between()
            page = _patient(fetch, url, between, sleep)
            if page is None:            # not marked as seen: a page that would not open is tried again when it turns up again
                log(f"  did not open: {url[:110]}")
                continue
            opened += 1
            seen.add(norm_url(url))
            r["seen"].append(url)
            stats["pages"] += 1
            if len(page) < MIN_PAGE_CHARS:
                continue
            stats["candidates"] += 1
            found = judge_page(judge, t, url, page)
            log(f"  {'kept' if found else 'not relevant'}: {url[:110]}")
            if found:
                new += 1
                stats["filed"] += 1
                r["found"].append(found)
                task["items"].append(found["title"])
                write_doc(task, results_dir, log)
            tasks.save(task)
    write_doc(task, results_dir, log)        # also when nothing was kept: the topics and the searches run are worth having
    return new


def answer(task):
    """What the job reports: where the write-up is and the closest things found, counted by code."""
    r = state(task)
    if not r["found"]:
        return (f"I went through {tasks.stats_of(task)['pages']} pages for {', '.join(t['name'] for t in r['topics'])} and none of "
                f"them was really close, so there's nothing solid to report yet. The searches I ran are in {task.get('doc_file', 'the notes')}.")
    lines = [f"Done, it's saved in {task.get('doc_file')}. I read {tasks.stats_of(task)['pages']} pages and kept the "
             f"{len(r['found'])} that are actually close:"]
    for t in r["topics"]:
        mine = [f for f in r["found"] if f["topic"] == t["name"]]
        lines += ["", f"{t['name']} ({len(mine)} found)"] + [f"- {f['title']} ({f['kind']}): {f['url']}" for f in mine[:5]]
    return "\n".join(lines)
