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
JUDGE_PER_ROUND = 6      # pages or papers the model reads per topic and round (about 45 s each); the rest wait in the catalog
SWEEPS_PER_ROUND = 4     # searches per topic and kind each round: no model in them, a few seconds each
PAPERS_PER_SOURCE = 25   # results per paper source and search
MAX_DEPTH = 8            # result pages of one search before it hands over to a new angle
PER_SITE = 2             # pages judged from one site per round, so one site cannot fill the write-up
DRY_ROUNDS = 3           # rounds in a row with nothing new before the job says it has run dry
LIST_MAX = 500           # catalog rows listed in the write-up per topic, best match first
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
# The verdict comes first: measured on bench/research, writing "how it relates" first made the 8B keep 78 of 80 pages.
PAGE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["relevant", "title", "kind", "what", "relation"],
               "properties": {"relevant": {"type": "boolean"}, "title": STR, "kind": STR, "what": STR, "relation": STR}}
PAGE_SYSTEM = ("You judge ONE web page for a research about a project. Give JSON: relevant (true only if the page is about a tool, "
               "paper, product, survey or open-source project that directly helps the project's own goal; false when it only "
               "uses the same kind of technology for another field or purpose (finance, medicine, one language, robots, images, "
               "training instead of running), and for unrelated pages, shops, login pages and bare lists of links), title (the "
               "name of the thing on the page), kind ('tool', 'paper', 'open-source project', 'article' or 'other'), what (what "
               "it is and does, 2 sentences, only from the page), relation (how it is like the project and how it differs, 1 or 2 "
               "sentences). Use only what the page says. Never invent.")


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
    for k, v in (("dry", 0), ("snowballed", [])):      # older jobs saved before these existed
        r.setdefault(k, v)
    return r


def catalog(task):
    """The job's catalog of everything it has come across (see catalog.py), next to the task files."""
    from .catalog import Catalog
    from .session import forge_home
    return Catalog(Path(forge_home()) / "research" / f"job-{task['id']}.db")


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
    """One page of results from several engines (each has a different top 10): url, title and snippet of each."""
    from ddgs import DDGS
    out, errors = {}, 0
    for engine in ENGINES:
        try:
            got = DDGS().text(query, max_results=10, page=page, backend=engine)
        except Exception as e:  # noqa: BLE001 - one engine down or blocking, the others still answer
            errors += 0 if "No results" in str(e) else 1
            continue
        for r in got:
            if r.get("href"):
                out.setdefault(r["href"], {"url": r["href"], "title": r.get("title", ""), "body": r.get("body", "")})
    if not out and errors == len(ENGINES):
        raise ConnectionError("no search engine answered")
    return list(out.values())


def _who(authors):
    return ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")


def _openalex_works(params):
    """OpenAlex works as paper dicts. Without a key it shares one small daily budget with everyone on this IP (a campus
    runs out by noon and gets 429), so the free key from openalex.org (saved with /key OPENALEX_KEY) is sent when there is one."""
    import httpx
    from .tools import load_keys
    key = load_keys().get("OPENALEX_KEY")
    r = httpx.get("https://api.openalex.org/works", timeout=30, params={**params, **({"api_key": key} if key else {})})
    r.raise_for_status()
    out = []
    for w in r.json().get("results") or []:
        inv = w.get("abstract_inverted_index") or {}
        words = sorted((i, word) for word, idx in inv.items() for i in idx)
        out.append({"url": w.get("doi") or w.get("id"), "title": w.get("title"), "abstract": " ".join(word for _, word in words),
                    "who": _who([a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")]),
                    "year": w.get("publication_year"), "oa": (w.get("id") or "").rsplit("/", 1)[-1], "source": "OpenAlex"})
    return out


def paper_search(query, page=1, per=PAPERS_PER_SOURCE):
    """Real papers (title, abstract, authors, year, link) from arXiv, Semantic Scholar and OpenAlex, one page of each.
    No keys needed. A source that fails is left out; ConnectionError only when none answered."""
    import httpx
    import xml.etree.ElementTree as ET
    out, start = [], (page - 1) * per

    def arxiv():
        x = httpx.get("https://export.arxiv.org/api/query", timeout=30,
                      params={"search_query": f"all:{query}", "start": start, "max_results": per}).text
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in ET.fromstring(x).findall("a:entry", ns):
            out.append({"url": e.findtext("a:id", "", ns), "title": e.findtext("a:title", "", ns), "abstract": e.findtext("a:summary", "", ns),
                        "who": _who([a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)]),
                        "year": e.findtext("a:published", "", ns)[:4], "source": "arXiv"})

    def s2():
        j = httpx.get("https://api.semanticscholar.org/graph/v1/paper/search", timeout=30,
                      params={"query": query, "offset": start, "limit": per, "fields": "title,abstract,url,year,authors"}).json()
        for p in j.get("data") or []:
            out.append({"url": p.get("url"), "title": p.get("title"), "abstract": p.get("abstract"), "year": p.get("year"),
                        "who": _who([a.get("name", "") for a in p.get("authors") or []]), "source": "Semantic Scholar"})

    def openalex():
        out.extend(_openalex_works({"search": query, "page": page, "per-page": per}))

    fails = 0
    for source in (arxiv, s2, openalex):
        try:
            source()
        except Exception:  # noqa: BLE001 - rate limit (Semantic Scholar without a key), a slow source, a changed format
            fails += 1
    if not out and fails == 3:
        raise ConnectionError("no paper source answered")
    return [p for p in out if p.get("url") and p.get("title") and p.get("abstract")]


def citations(paper):
    """The papers a kept paper cites and the papers that cite it: where the overlooked good ones are. Semantic Scholar
    first (it takes an arXiv id or DOI directly), OpenAlex when that one is rate limited or does not know the paper."""
    import httpx
    m = ARXIV_RE.search(paper["url"])
    doi = paper["url"].split("doi.org/")[-1] if "doi.org/" in paper["url"] else ""
    ids = ([f"arXiv:{m.group(1) or m.group(2)}"] if m else []) + ([f"DOI:{doi}"] if doi else [])
    ids += [paper["url"].rstrip("/").rsplit("/", 1)[-1]] if "semanticscholar.org/paper/" in paper["url"] else []
    for pid in ids:
        out = []
        try:
            for edge, side in (("citations", "citingPaper"), ("references", "citedPaper")):
                r = httpx.get(f"https://api.semanticscholar.org/graph/v1/paper/{pid}/{edge}", timeout=30,
                              params={"fields": "title,abstract,url,year,authors", "limit": 100})
                r.raise_for_status()
                for e in r.json().get("data") or []:
                    q = e.get(side) or {}
                    out.append({"url": q.get("url"), "title": q.get("title"), "abstract": q.get("abstract"), "year": q.get("year"),
                                "who": _who([a.get("name", "") for a in q.get("authors") or []]), "source": "Semantic Scholar"})
        except Exception:  # noqa: BLE001 - rate limited or unknown there: what came back is kept, then OpenAlex
            pass
        out = [q for q in out if q.get("url") and q.get("title")]
        if out:
            return out
    oa = paper.get("oa")
    if not oa:
        doi = f"10.48550/arXiv.{m.group(1) or m.group(2)}" if m else doi
        if not doi:
            return []
        r = httpx.get(f"https://api.openalex.org/works/doi:{doi}", timeout=30)
        r.raise_for_status()
        oa = (r.json().get("id") or "").rsplit("/", 1)[-1]
    return (_openalex_works({"filter": f"cites:{oa}", "per-page": 50, "sort": "cited_by_count:desc"})
            + _openalex_works({"filter": f"cited_by:{oa}", "per-page": 50})) if oa else []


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


ANGLES = ("github repo", "open source project", "survey paper", "tutorial", "benchmark comparison", "reddit discussion",
          "best alternatives", "how to build", "2025", "2026", "architecture", "self-hosted", "local offline", "python library",
          "case study", "limitations and problems", "awesome list", "blog post", "hacker news", "youtube walkthrough")


PAPER_ANGLES = ("survey", "efficient inference", "benchmark evaluation", "low resource", "empirical study", "framework",
                "consumer hardware", "memory efficient", "acceleration", "comparison of methods")


def more_queries(plan, topic, kind="web", kept=()):
    """New searches from the model; when its answer is unusable (often, for the 8B), code-made angles not run yet,
    then searches seeded by what was kept ("X alternatives"), so a repeating job never runs out of searches."""
    ask = (f"{topic['name']}: {topic['summary']}\n\nThese searches were already run, so give 5 different "
           f"ones (other angles, other words): {'; '.join(topic['used'][-15:])}")
    data = _form(plan, ask)
    got = _queries(data, topic["used"])
    if got:
        return got
    words = " ".join(topic.get("summary", "").split()[:6]) or topic["name"]
    angles = PAPER_ANGLES if kind == "paper" else ANGLES      # "reddit" or "python library" in a paper search finds unrelated papers
    made = [f"{base} {a}" for a in angles for base in (topic["name"], words)]
    for title in kept:
        name = " ".join(title.split(" (")[0].split(":")[0].split()[:8])
        made += [name] if kind == "paper" else [f"open source alternatives to {name}", f"projects similar to {name}"]
    made = _queries({"queries": made}, topic["used"])[:5]
    log_judgment(ask, data, PLAN_SYSTEM, "plan_failures.jsonl", made=made)      # the model's failure and what code did instead
    return made


def log_judgment(ask, data, system=None, name="judgments.jsonl", **extra):
    """Every verdict (and every failed search plan), for training: scripts/export_research_judge.py turns them into rows."""
    try:
        from .session import forge_home
        p = Path(forge_home()) / "research" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"system": system or PAGE_SYSTEM, "user": ask, "reply": data, **extra}, ensure_ascii=False) + "\n")
    except OSError:
        pass                # a log that cannot be written never stops the research


def judge_ask(topic, url, page):
    """The judge's request for one page (the exporter builds training rows with it too, so they match exactly).
    Tried and measured worse: a closing "would someone doing exactly this use it?" (recall 94% to 77%)."""
    return f"PROJECT: {topic['name']}\n{topic['summary']}\n\nPAGE ({url}):\n{page[:3000]}"


def judge_page(judge, topic, url, page):
    """The finding for one page, or None when the model says it is not relevant (or did not answer in the form)."""
    ask = judge_ask(topic, url, page)
    data = _form(judge, ask)
    log_judgment(ask, data)
    if data.get("relevant") is not True or not str(data.get("what") or "").strip():
        return None
    return {"topic": topic["name"], "url": url, "title": str(data.get("title") or url).strip()[:120],
            "kind": str(data.get("kind") or "other").strip()[:30], "what": str(data["what"]).strip(),
            "relation": str(data.get("relation") or "").strip()}


MIN_SHARED = 2     # measured on bench/research: drops 34 of 46 wrong papers before the model, loses 1 of 34 good ones


def topic_words(t):
    from .catalog import STOP
    return {w for w in re.findall(r"[a-z0-9]{3,}", f"{t['name']} {t.get('summary', '')}".lower()) if w not in STOP}


def off_topic(words, row):
    """Too few of the topic's own words in the title and text to be worth a model call (only with a real summary)."""
    # shortcut: papers only (a full abstract); on job 74's web snippets it dropped 196 of 418 good pages (OpenJarvis too)
    if len(words) < 8 or row.get("kind", "paper") != "paper":
        return False
    return len(words & set(re.findall(r"[a-z0-9]{3,}", f"{row['title']} {row['body']}".lower()))) < MIN_SHARED


def about(t):
    return " ".join([t["name"], t["summary"], *t["used"], *t["queries"]])


def document(task):
    """The whole write-up as text ('# ' headings, so text_to_docx can turn it into a Word file): what the model judged
    close, then every other thing found, best match first, so nothing that might matter later is lost."""
    r, out, cat = state(task), [], catalog(task)
    for t in r["topics"]:
        mine = [f for f in r["found"] if f["topic"] == t["name"]]
        out += [f"# {t['name']}", "", t["summary"], "", f"## Read and judged close ({len(mine)})", ""]
        for f in mine:
            out += [f"### {f['title']} ({f['kind']})", f["url"], f"What it is: {f['what']}"]
            out += [f"How it relates: {f['relation']}"] if f["relation"] else []
            out.append("")
        if not mine:
            out += ["Nothing close has turned up yet.", ""]
        rest = cat.ranked(t["name"], about(t), statuses=("new",), limit=LIST_MAX)
        n = cat.counts(t["name"]).get("new", 0)
        more = f", top {LIST_MAX} listed" if n > LIST_MAX else ""
        out += [f"## Everything else found, best match first ({n} not read yet{more})", ""]
        for x in rest:
            meta = ", ".join(str(v) for v in (x["who"], x["year"]) if v)
            name = " ".join((x["title"] or x["url"]).split())[:160]
            out.append(f"- {name}{f' ({meta})' if meta else ''} [{x['kind']}] {x['url']}")
        out += ["", "Searches run: " + "; ".join(t["used"]), ""]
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
              papers=None, cites=None):
    """One round. First the sweep, with no model: several searches per topic, each going one result page deeper every
    round, every result stored in the job's catalog (duplicates stop at the index). Papers too when the request is about
    papers, and the citations of papers already kept. Then the model reads the best-ranked unread ones, JUDGE_PER_ROUND
    per topic. Returns how many findings were added. ``between`` raises to cancel or step aside; the next call carries on.
    ``search``, ``fetch``, ``plan``, ``judge``, ``papers`` and ``cites`` are injectable for tests (False turns one off)."""
    from . import harvest
    search, fetch = search or web_search, fetch or fetch_text
    plan = plan or harvest.llm_ask(llm, PLAN_SYSTEM, PLAN_SCHEMA, 500)
    judge = judge or harvest.llm_ask(llm, PAGE_SYSTEM, PAGE_SCHEMA, 400)
    if papers is None:
        papers = paper_search if PAPERS_RE.search(task["prompt"]) else False
    cites = (citations if papers else False) if cites is None else cites
    r, stats, cat = state(task), tasks.stats_of(task), catalog(task)
    stats["rounds"] += 1
    if not r["topics"]:
        for name, text in sources(task["prompt"]):
            between()
            r["topics"].append(make_topic(plan, name, text))
            log(f"topic: {r['topics'][-1]['name']} | searches planned: {'; '.join(r['topics'][-1]['queries'])}")
        tasks.save(task)
    counts = {"added": 0, "new": 0}

    def store(t, item, kind, source):
        item = {"url": item} if isinstance(item, str) else item
        url = str(item.get("url") or "").strip()
        if url and cat.add(norm_url(url), t["name"], kind, url, " ".join(str(item.get("title") or "").split()),
                           " ".join(str(item.get("abstract") or item.get("body") or "").split()), item.get("who", ""),
                           item.get("year", ""), item.get("oa", ""), item.get("source") or source):
            counts["added"] += 1

    def sweep(t, kind, fn):
        """SWEEPS_PER_ROUND searches: each is the next result page of the first search in line; a search that is
        MAX_DEPTH deep or out of results hands over to the next, and new angles are asked for (once a round) when none are left."""
        depth = t.setdefault(f"{kind}_page", {})
        queue = t["queries"] if kind == "web" else t.setdefault("paper_queries", list(t["used"] + t["queries"]))
        asked = False
        for _ in range(SWEEPS_PER_ROUND):
            between()
            if not queue and not asked:
                asked = True
                queue += [q for q in more_queries(plan, t, kind, [f["title"] for f in r["found"] if f["topic"] == t["name"]][::-1]) if q not in queue]
            if not queue:
                log(f"no new {kind} search ideas for {t['name']} this round")
                break
            query, n = queue[0], depth.get(queue[0], 1)
            got = _patient(lambda q: fn(q, n), query, between, sleep)
            if got is None:             # the search stays first in line for the next round
                log("the search did not go through (network); it is kept for the next round")
                break
            before = counts["added"]
            for item in got:
                store(t, item, kind, kind)
            log(f"{kind} search ({t['name']}, page {n}): {query} -> {len(got)} results, {counts['added'] - before} new")
            if query not in t["used"]:
                t["used"].append(query)
            stats["searches"] += 1
            if not got or n >= MAX_DEPTH:
                queue.pop(0)
                depth.pop(query, None)
            else:
                depth[query] = n + 1
        tasks.save(task)

    def read(t, row):
        """The model's verdict on one catalog row: a paper on its abstract, a web page on its text (fetched now)."""
        if row["kind"] == "paper":
            text = f"{row['title']}\n{row['who']} ({row['year']})\n\n{row['body']}"
        else:
            text = _patient(fetch, row["url"], between, sleep)
            if text is None:
                log(f"  did not open: {row['url'][:110]}")
                cat.mark(row["key"], "dead")
                return
        stats["pages"] += 1
        if cat.copy_of(row["key"], fingerprint(text)):
            log(f"  copy of a page already read: {row['url'][:110]}")
            cat.mark(row["key"], "copy")
            return
        if len(text) < MIN_PAGE_CHARS and row["kind"] != "paper":
            log(f"  too short: {row['url'][:110]}")
            cat.mark(row["key"], "short")
            return
        stats["candidates"] += 1
        found = judge_page(judge, t, row["url"], text)
        log(f"  {'kept' if found else 'not relevant'}: {row['url'][:110]}")
        cat.mark(row["key"], "kept" if found else "not relevant")
        if not found:
            return
        if row["kind"] == "paper":                       # the real title, authors and year, not the judge's guess
            meta = ", ".join(str(v) for v in (row["who"], row["year"]) if v)
            found.update(title=(row["title"] + (f" ({meta})" if meta else ""))[:200], kind="paper")
        else:                                            # links named in a close page: often better than the next result
            for u in dict.fromkeys(LINK_RE.findall(text)):
                u = u.rstrip(".,;")
                if site(u) != site(row["url"]):
                    i = text.find(u)
                    store(t, {"url": u, "title": u, "body": text[max(0, i - 200):i + 200]}, "web", "link in a kept page")
        counts["new"] += 1
        stats["filed"] += 1
        r["found"].append(found)
        task["items"].append(found["title"])
        write_doc(task, results_dir, log)
        tasks.save(task)

    for t in r["topics"]:
        sweep(t, "web", search)
        if papers:
            sweep(t, "paper", papers)
        if cites:
            todo = [f for f in r["found"] if f["topic"] == t["name"] and f["kind"] == "paper" and f["url"] not in r["snowballed"]]
            for f in todo[:3]:
                between()
                got = _patient(cites, cat.get(norm_url(f["url"])) or {"url": f["url"]}, between, sleep) or []
                before = counts["added"]
                for item in got:
                    store(t, item, "paper", "cites or cited by a kept paper")
                r["snowballed"].append(f["url"])
                log(f"citations of {f['title'][:70]}: {len(got)} papers, {counts['added'] - before} new")
    for t in r["topics"]:
        per_site, judged = {}, 0
        words = topic_words(t)
        for row in cat.ranked(t["name"], about(t), limit=JUDGE_PER_ROUND * 8):
            if judged >= JUDGE_PER_ROUND:
                break
            if off_topic(words, row):                  # no model call: it shares under 2 words with the topic
                cat.mark(row["key"], "off topic")
                continue
            if row["kind"] != "paper" and per_site.get(site(row["url"]), 0) >= PER_SITE:
                continue
            between()
            judged += 1
            per_site[site(row["url"])] = per_site.get(site(row["url"]), 0) + 1
            r["seen"].append(row["url"])
            read(t, row)
    r["dry"] = 0 if counts["added"] else r["dry"] + 1
    log(f"round done: {counts['added']} new things in the catalog, {counts['new']} kept, "
        f"{cat.counts().get('new', 0)} waiting to be read")
    if r["dry"] >= DRY_ROUNDS:
        log(f"nothing new for {r['dry']} rounds in a row: deeper result pages and new searches found only what was already found")
    tasks.save(task)
    write_doc(task, results_dir, log)        # also when nothing was kept: the catalog and the searches run are worth having
    return counts["new"]


def answer(task):
    """What the job reports: where the write-up is and the closest things found, counted by code."""
    r = state(task)
    n, pages = sum(catalog(task).counts().values()), tasks.stats_of(task)["pages"]
    if not r["found"]:
        return (f"I collected {n} things and read {pages} of them for {', '.join(t['name'] for t in r['topics'])}, and none "
                f"I read was really close yet. Everything found is listed in {task.get('doc_file', 'the notes')}.")
    lines = [f"Done, it's saved in {task.get('doc_file')}. I collected {n} things, read {pages} and kept the "
             f"{len(r['found'])} that are actually close; the rest are listed there, best match first:"]
    for t in r["topics"]:
        mine = [f for f in r["found"] if f["topic"] == t["name"]]
        lines += ["", f"{t['name']} ({len(mine)} found)"] + [f"- {f['title']} ({f['kind']}): {f['url']}" for f in mine[:5]]
    return "\n".join(lines)
