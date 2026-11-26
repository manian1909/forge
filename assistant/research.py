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
from .tools import norm_url as _norm, text_to_docx, unsafe_folder

ROUNDS = 2               # rounds of a one-off job (one search per topic each)
PAGES_PER_QUERY = 3      # about 45 s of model time per page on this laptop
MAX_DEPTH = 4            # result pages of one search; deeper than this is mostly junk, so a new angle is asked for instead
SEARCHES_PER_ROUND = 3   # a search that gives nothing new hands over to the next one, at most this many per topic and round
PER_SITE = 2             # pages from one site per search, so one site cannot fill the write-up with copies of itself
DRY_ROUNDS = 3           # rounds in a row with nothing new before the job says it has run dry
FOLLOW_MAX = 20          # links taken from kept pages, waiting to be opened
ENGINES = ("auto", "bing", "brave", "mojeek")
PAPERS_RE = re.compile(r"\b(papers?|arxiv|scholar|literature|publications?|journals?|studies)\b", re.I)
LINK_RE = re.compile(r"https?://[^\s\"'<>()\]]+")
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
    r = task.setdefault("research", {"topics": [], "seen": [], "found": []})
    for k, v in (("prints", []), ("follow", []), ("dry", 0)):      # older jobs saved before these existed
        r.setdefault(k, v)
    return r


def fingerprint(text):
    """The same article at two addresses (mirrors, AMP, tracking links) gives the same print, so it is judged once.
    shortcut: exact match on the first 300 words, so a copy with a different intro slips through; upgrade to shingles if that shows up."""
    import hashlib
    words = re.findall(r"[a-z0-9]+", text.lower())[:300]
    return hashlib.sha1(" ".join(words).encode()).hexdigest()[:16]


ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|html|pdf)/(\d{4}\.\d{4,5})|10\.48550/arxiv\.(\d{4}\.\d{4,5})", re.I)


def norm_url(url):
    """As tools.norm_url, but one arXiv paper is one address whether it is the abs, html or pdf page, any version, or its DOI."""
    m = ARXIV_RE.search(url)
    return f"arxiv:{m.group(1) or m.group(2)}" if m else _norm(url)


def site(url):
    return norm_url(url).split("/")[0]


def web_search(query, page=1):
    """Result addresses from several engines for one page of results: each has a different top 10."""
    from ddgs import DDGS
    urls, errors = [], 0
    for engine in ENGINES:
        try:
            got = DDGS().text(query, max_results=10, page=page, backend=engine)
        except Exception as e:  # noqa: BLE001 - one engine down or blocking, the others still answer
            errors += 0 if "No results" in str(e) else 1
            continue
        urls += [r["href"] for r in got if r.get("href") and r["href"] not in urls]
    if not urls and errors == len(ENGINES):
        raise ConnectionError("no search engine answered")
    return urls


def paper_search(query, page=1, per=5):
    """Papers (title, abstract, link) from arXiv, Semantic Scholar and OpenAlex: real ones, each with its abstract,
    which is the page text the judge reads. No keys needed. A source that fails is left out."""
    import httpx
    import xml.etree.ElementTree as ET
    out, start = [], (page - 1) * per

    def add(title, abstract, url, authors, year, source):
        title = " ".join(str(title or "").split())
        if title and abstract and url:
            who = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
            out.append({"key": "paper:" + re.sub(r"[^a-z0-9]", "", title.lower())[:80], "url": url, "title": title,
                        "text": f"{title}\n{who} ({year}), {source}\n\n{' '.join(str(abstract).split())}", "who": who, "year": year})

    def arxiv():
        x = httpx.get("https://export.arxiv.org/api/query", timeout=30,
                      params={"search_query": f"all:{query}", "start": start, "max_results": per}).text
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in ET.fromstring(x).findall("a:entry", ns):
            add(e.findtext("a:title", "", ns), e.findtext("a:summary", "", ns), e.findtext("a:id", "", ns),
                [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)], e.findtext("a:published", "", ns)[:4], "arXiv")

    def s2():
        j = httpx.get("https://api.semanticscholar.org/graph/v1/paper/search", timeout=30,
                      params={"query": query, "offset": start, "limit": per, "fields": "title,abstract,url,year,authors"}).json()
        for p in j.get("data") or []:
            add(p.get("title"), p.get("abstract"), p.get("url"), [a.get("name", "") for a in p.get("authors") or []],
                p.get("year"), "Semantic Scholar")

    def openalex():
        j = httpx.get("https://api.openalex.org/works", timeout=30, params={"search": query, "page": page, "per-page": per}).json()
        for w in j.get("results") or []:
            inv = w.get("abstract_inverted_index") or {}
            words = sorted((i, word) for word, idx in inv.items() for i in idx)
            add(w.get("title"), " ".join(word for _, word in words), w.get("doi") or w.get("id"),
                [a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")], w.get("publication_year"), "OpenAlex")

    fails = 0
    for source in (arxiv, s2, openalex):
        try:
            source()
        except Exception:  # noqa: BLE001 - rate limit (Semantic Scholar without a key), a slow source, a changed format
            fails += 1
    if not out and fails == 3:
        raise ConnectionError("no paper source answered")
    return out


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


def run_round(task, results_dir, log, llm=None, between=lambda: None, search=None, fetch=None, plan=None, judge=None, sleep=time.sleep,
              papers=None):
    """One round: a new search for every topic, its unseen pages judged one by one, the document rewritten after each
    finding. Returns how many findings were added. ``between`` raises to cancel or step aside; everything found so far is
    in the task, so the next call carries on. ``search``, ``fetch``, ``plan`` and ``judge`` are injectable for tests."""
    from . import harvest
    search, fetch = search or web_search, fetch or fetch_text
    plan = plan or harvest.llm_ask(llm, PLAN_SYSTEM, PLAN_SCHEMA, 500)
    judge = judge or harvest.llm_ask(llm, PAGE_SYSTEM, PAGE_SCHEMA, 400)
    if papers is None:
        papers = paper_search if PAPERS_RE.search(task["prompt"]) else None
    r, stats = state(task), tasks.stats_of(task)
    stats["rounds"] += 1
    if not r["topics"]:
        for name, text in sources(task["prompt"]):
            between()
            r["topics"].append(make_topic(plan, name, text))
            log(f"topic: {r['topics'][-1]['name']} | searches planned: {'; '.join(r['topics'][-1]['queries'])}")
        tasks.save(task)
    seen, prints = {norm_url(u) for u in r["seen"]}, set(r["prints"])
    counts = {"new": 0, "looked": 0}

    def consider(t, url, page, finding=None):
        """One opened page (or paper): marked as read, skipped when it is a copy of one already read, else judged."""
        seen.add(norm_url(url))
        r["seen"].append(url)
        stats["pages"] += 1
        counts["looked"] += 1
        fp = fingerprint(page)
        if len(page) < MIN_PAGE_CHARS and not finding or fp in prints:
            log(f"  {'copy of a page already read' if fp in prints else 'too short'}: {url[:110]}")
            return
        prints.add(fp)
        r["prints"].append(fp)
        stats["candidates"] += 1
        found = judge_page(judge, t, url, page)
        log(f"  {'kept' if found else 'not relevant'}: {url[:110]}")
        if found:
            if finding:                                   # a paper: the real title, authors and year, not the judge's guess
                found.update(title=f"{finding['title']} ({finding['who']}, {finding['year']})"[:200], kind="paper")
            else:
                r["follow"] = (r["follow"] + [u.rstrip(".,;") for u in LINK_RE.findall(page)
                                              if norm_url(u) not in seen and site(u) != site(url)])[-FOLLOW_MAX:]
            counts["new"] += 1
            stats["filed"] += 1
            r["found"].append(found)
            task["items"].append(found["title"])
            write_doc(task, results_dir, log)
        tasks.save(task)

    def open_web(t, urls):
        """The unseen pages of one result list, at most PAGES_PER_QUERY and PER_SITE; True when unseen ones are left over."""
        opened, per_site = 0, {}
        fresh = [u for u in dict.fromkeys(urls) if norm_url(u) not in seen]
        for url in fresh:
            if opened >= PAGES_PER_QUERY:
                return True
            if per_site.get(site(url), 0) >= PER_SITE:
                continue
            between()
            page = _patient(fetch, url, between, sleep)
            if page is None:            # not marked as seen: a page that would not open is tried again when it turns up again
                log(f"  did not open: {url[:110]}")
                continue
            opened += 1
            per_site[site(url)] = per_site.get(site(url), 0) + 1
            consider(t, url, page)
        return False

    def open_papers(t, found):
        opened, left = 0, False
        for p in found:
            if p["key"] in seen or norm_url(p["url"]) in seen:
                continue
            if opened >= PAGES_PER_QUERY:
                left = True
                break
            between()
            opened += 1
            seen.add(p["key"])
            r["seen"].append(p["key"])
            consider(t, p["url"], p["text"], finding=p)
        return left

    def step(t, kind, fn, opener):
        """Searches for this topic until one gives something new: the same search one result page deeper when a page
        had nothing unread on it, a new search once it is MAX_DEPTH deep (or the engine has no more pages)."""
        depth = t.setdefault(f"{kind}_page", {})
        queue = t["queries"] if kind == "web" else t.setdefault("paper_queries", list(t["used"] + t["queries"]))
        for _ in range(SEARCHES_PER_ROUND):
            between()
            if not queue:
                queue += [q for q in more_queries(plan, t) if q not in queue]
            if not queue:
                log(f"no new {kind} search ideas for {t['name']} this round")
                return
            query, n = queue[0], depth.get(queue[0], 1)
            log(f"{kind} search ({t['name']}, page {n}): {query}")
            got = _patient(lambda q: fn(q, n), query, between, sleep)
            if got is None:             # the search stays first in line for the next round
                log("the search did not go through (network); it is kept for the next round")
                return
            if query not in t["used"]:
                t["used"].append(query)
            stats["searches"] += 1
            before = counts["looked"]
            left = opener(t, got)
            if left:                    # unread results stay on this page for the next round
                return
            if not got or n >= MAX_DEPTH:
                queue.pop(0)
                depth.pop(query, None)
            else:
                depth[query] = n + 1
            if counts["looked"] > before:
                return
            tasks.save(task)

    if r["follow"]:                     # links named in pages that were kept: usually better than the next search result
        t = r["topics"][0]
        for url in r["follow"][:PAGES_PER_QUERY]:
            between()
            r["follow"].remove(url)
            if norm_url(url) in seen:
                continue
            page = _patient(fetch, url, between, sleep)
            if page is not None:
                log(f"following a link from a kept page: {url[:110]}")
                consider(t, url, page)
    for t in r["topics"]:
        step(t, "web", search, open_web)
        if papers:
            step(t, "paper", papers, open_papers)
    r["dry"] = 0 if counts["looked"] else r["dry"] + 1
    if r["dry"] >= DRY_ROUNDS:
        log(f"nothing new for {r['dry']} rounds in a row: deeper result pages and new searches found only what was already read")
    write_doc(task, results_dir, log)        # also when nothing was kept: the topics and the searches run are worth having
    return counts["new"]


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
