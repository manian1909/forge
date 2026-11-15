"""Find postings for a repeating "put them in a sheet" job without a model driving the search.

Code picks the sources and checks every result against the task's rules; the model is only ever asked to fill in the
fields of ONE page, in a fixed JSON form. See PLAN_WEB_HARVEST.md.
"""

import datetime
import hashlib
import json
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from . import tasks
from .session import forge_home
from .tools import BROWSER_HEADERS, html_to_text, norm_url, render_with_browser

CACHE_TTL = 6 * 3600     # seconds a fetched page is reused
PER_DOMAIN = 2           # parallel requests to one website

WORD_RE = r"[\s,]*(?:and|&)?[\s,]*"
YEARS = r"((?:20\d\d(?:" + WORD_RE + r")?)+)"
BATCH_RES = [re.compile(p, re.I) for p in (
    r"takes\s+batch(?:es)?\s*:?\s*" + YEARS,
    r"batch(?:es)?\s*(?:of\s*|:\s*)?" + YEARS,
    YEARS + r"\s*(?:batch|pass-?outs?|graduates)\b",
    r"graduating\s+(?:in|by)\s+" + YEARS,
    r"class\s+of\s+" + YEARS,
    r"pass(?:ing)?[- ]?out\s+(?:year\s+)?(?:of\s+|in\s+)?" + YEARS,
    r"(?:expected\s+to\s+)?graduate\s+(?:in|by)\s+" + YEARS)]
ENG_RE = re.compile(r"engineering\s+(?:student|graduate|degree|background|discipline|stream)|b\.?\s?tech|\bb\.?e\.?\b|\bm\.?\s?tech|"
                    r"computer\s+science|information\s+technology|electronics|electrical|\bcse?\b|\bece\b|\beee\b|engineering\s+students", re.I)
TECH_ROLE_RE = re.compile(r"software|\bsde\b|developer|engineer|data\s+(?:science|scientist|analy|engineer)|machine\s+learning|\bml\b|"
                          r"\bai\b|hardware|embedded|firmware|vlsi|devops|back-?end|front-?end|full[- ]?stack|cloud|cyber|security|"
                          r"python|java\b|robotics|systems|research\s+intern", re.I)


@dataclass
class Spec:
    fields: list
    min_monthly: float = 0.0
    strict: bool = True              # 'above 50,000' fails at exactly 50,000; 'at least' passes
    years: set = field(default_factory=set)
    kind: str = "generic"            # internship | job | generic
    sheet: str = ""


def spec_from_prompt(prompt):
    """The rule behind a job: the fields it wants, the money bar (per month), the batch years, internship or job."""
    low = prompt.lower()
    t = tasks.THRESH_RE.search(prompt)
    bar = 0.0
    if t:
        bar = monthly_inr(prompt[t.start(2):t.end() + 25]) or 0.0      # '6 LPA' asked for: compare per month
    return Spec(fields=tasks.requested_fields(prompt), min_monthly=bar,
                strict=not t or t.group(1).lower() not in ("at least", "minimum of"),
                years=set(tasks.YEAR_RE.findall(prompt)),
                kind="internship" if "intern" in low else "job" if re.search(r"\bjobs?\b|opening|vacanc|position", low) else "generic",
                sheet=tasks.sheet_name(prompt))


def applies(prompt):
    """True for 'find postings into a sheet' requests that give a money bar or a year (everything else keeps the agent loop)."""
    spec = spec_from_prompt(prompt)
    return bool(tasks.SHEET_RE.search(prompt) and re.search(r"intern|job|posting|opening|vacanc|position", prompt, re.I)
                and (spec.min_monthly or spec.years) and len(spec.fields) >= 3)


# ---------------------------------------------------------------- rules (plan section 5)
def monthly_inr(text):
    """Pay in a text as rupees per month, or None when it holds no figure. '1L' 100000, '₹1,00,000' 100000, '6-8 LPA' 50000
    (a range counts at its LOWER end, as tasks.parse_amount does), '₹ 8,000 - 15,000 /month' 8000."""
    text = tasks.money_text(text)
    amount = tasks.parse_amount(text)
    if amount is None:
        return None
    return amount / 12 if tasks.YEARLY_RE.search(text) and not tasks.MONTHLY_RE.search(text) else amount


def yearly_to_monthly(value, unit):
    """Structured pay (JSON-LD baseSalary): MONTH/YEAR/HOUR... -> per month. Only MONTH and YEAR are trusted, else None."""
    unit = (unit or "").upper()
    return float(value) if unit == "MONTH" else float(value) / 12 if unit == "YEAR" else None


def meets_bar(monthly, spec):
    return monthly is not None and (monthly > spec.min_monthly if spec.strict else monthly >= spec.min_monthly)


def batch_years(text):
    """Years a posting says it takes, from explicit phrases only ('Takes batch 2026, 2027 and 2028', '2028 batch', 'graduating
    in 2028'). A bare list of years (a sidebar) gives nothing. A range 'A-B' gives its two ends, never the years between:
    shortcut, an unclear range is not guessed at."""
    found = set()
    for rx in BATCH_RES:
        for m in rx.finditer(text or ""):
            found |= set(re.findall(r"20\d\d", m.group(1)))
    return found


def is_engineering(title, text):
    return bool(TECH_ROLE_RE.search(title or "") or ENG_RE.search(text or ""))


def still_open(deadline, today=None):
    """True when the deadline (a date or an ISO string) is today or later; no deadline counts as open."""
    if not deadline:
        return True
    if isinstance(deadline, str):
        try:
            deadline = datetime.date.fromisoformat(deadline[:10])
        except ValueError:
            return True
    return deadline >= (today or datetime.date.today())


def rule_problem(c, spec, today=None):
    """Why a candidate fails the task's rules ('' when it passes). Order = how close a near-miss is, worst first."""
    if c.get("_monthly") is None:
        return "stipend not stated as a figure"
    if not meets_bar(c["_monthly"], spec):
        return f"stipend {c['_monthly']:,.0f}/month is not {'above' if spec.strict else 'at least'} {spec.min_monthly:,.0f}"
    if spec.years and not spec.years & set(c.get("_years") or ()):
        return f"batch not stated as {', '.join(sorted(spec.years))}" + (f" (says {', '.join(sorted(c['_years']))})" if c.get("_years") else "")
    if not still_open(c.get("_deadline"), today):
        return f"deadline {c['_deadline']} has passed"
    if not is_engineering(c.get("_title", ""), c.get("_text", "")):
        return "not an engineering role (no engineering mention)"
    return ""


# ---------------------------------------------------------------- fetching
def http_get(url):
    """The page text. One retry: this laptop's DNS drops out for a second now and then."""
    import httpx
    for attempt in (0, 1):
        try:
            r = httpx.get(url, follow_redirects=True, timeout=20, headers=BROWSER_HEADERS)
            r.raise_for_status()
            return r.text
        except (httpx.TransportError, OSError):
            if attempt:
                raise
            time.sleep(2)


class Fetcher:
    """get(url) with a 6 h disk cache and at most PER_DOMAIN requests at once to one website. ``get`` and ``clock`` are
    injectable so tests need no network."""

    def __init__(self, get=http_get, clock=time.time, per_domain=PER_DOMAIN):
        self.get, self.clock, self.per_domain = get, clock, per_domain
        self.gates, self.lock, self.pages, self.stop = {}, threading.Lock(), 0, threading.Event()

    def __call__(self, url):
        if self.stop.is_set():                      # the round is over: let the sources still working end quickly
            raise RuntimeError("round over")
        cache =forge_home() / "harvest_cache" / (hashlib.sha1(url.encode()).hexdigest() + ".txt")
        try:
            if self.clock() - cache.stat().st_mtime < CACHE_TTL:
                return cache.read_text(encoding="utf-8")
        except OSError:
            pass
        with self.lock:
            gate = self.gates.setdefault(urlparse(url).netloc, threading.Semaphore(self.per_domain))
        with gate:
            text = self.get(url)
        with self.lock:
            self.pages += 1
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(text, encoding="utf-8")
        except OSError:
            pass
        return text


def parallel(fn, items, workers=6):
    """fn over items in threads, in order; an item that raises gives None (a dead page never fails the round)."""
    def safe(x):
        try:
            return fn(x)
        except Exception:  # noqa: BLE001
            return None
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(safe, items))


# ---------------------------------------------------------------- candidates
FIELD_KEYS = (("company", r"company|organi[sz]ation|employer"), ("role", r"role|title|position|job"), ("location", r"location|city|place"),
              ("stipend", r"stipend|salary|pay|ctc"), ("duration", r"duration|period"), ("eligibility", r"eligib|batch|who can"),
              ("skills", r"skill"), ("deadline", r"deadline|last date|apply by|closes"), ("link", r"link|url|apply"))


def candidate(spec, source, url, monthly=None, years=(), deadline=None, evidence="", text="", **info):
    """One posting as a dict: a value for each field the task asked for, plus _url, _source, _monthly (per month), _years,
    _deadline, _evidence (the line that shows the batch), _title, _company and _text (what the engineering rule reads)."""
    info = {"deadline": deadline, "link": url, **info}
    key = lambda f: next((k for k, rx in FIELD_KEYS if re.search(rx, f, re.I)), "")
    c = {f: " ".join(str(info.get(key(f)) or "Not stated").split()) for f in spec.fields}
    c.update(_url=url, _source=source, _monthly=monthly, _years=set(years), _deadline=deadline, _evidence=evidence,
             _title=info.get("role", ""), _company=info.get("company", ""), _text=text)
    return c


def repeat_key(c):
    """'company|role', lower case: two postings of one role compare equal whatever their address."""
    return f"{c['_company']}|{c['_title']}".lower()


def seen_before(c, seen):
    return norm_url(c["_url"]) in seen or repeat_key(c) in seen


def as_answer(c, spec):
    """The 'ITEM: name' + 'Field: value' lines tasks.add_item and tasks.content_problem read."""
    name = re.split(r"\s+[|–—]\s+", c["_title"])[0]                  # 'Intern (Pune) | ₹50,000/month' -> 'Intern (Pune)'
    name = name if name.lower().startswith(c["_company"].lower()) else f"{c['_company']} {name}"
    return f"ITEM: {name.strip()}\n" + "\n".join(f"{f}: {c[f]}" for f in spec.fields) + "\n"


# ---------------------------------------------------------------- source: Unstop public API
UNSTOP = "https://unstop.com/api/public/opportunity/search-result?opportunity={kind}&page={page}&per_page=30&oppstatus=open{term}"


def unstop_years(e):
    """Years in an Unstop eligibility object. 'all' says nothing, so it adds none."""
    years = {str(y) for k in ("studentPassoutYearsSelected", "fresherPassoutYearsSelected") for y in e.get(k) or [] if str(y).isdigit()}

    def walk(o):
        for k, v in o.items() if isinstance(o, dict) else enumerate(o) if isinstance(o, list) else ():
            if k == "passoutYear":
                years.update(str(y) for y in v if str(y).isdigit())
            else:
                walk(v)
    walk(e)
    return years


def unstop_api(spec, fetch, pages=5, term="", emit=lambda c: None):
    """Open internships/jobs from Unstop's public JSON API, one candidate per item (pay and batch are in the data).
    ``emit`` gets each candidate as soon as its page is read."""
    out = []
    for page in range(1, pages + 1):
        data = json.loads(fetch(UNSTOP.format(kind="jobs" if spec.kind == "job" else "internships", page=page,
                                              term=f"&searchTerm={term}" if term else "")))["data"]
        for it in data.get("data") or []:
            job, reg = it.get("jobDetail") or {}, it.get("regnRequirements") or {}
            e = json.loads(reg.get("eligibility") or "{}")
            lo, hi = job.get("min_salary"), job.get("max_salary")
            per = {"monthly": 1, "yearly": 12}.get(job.get("pay_in"))
            paid = bool(lo) and per and job.get("paid_unpaid") != "unpaid" and not job.get("not_disclosed")
            unit = "month" if per == 1 else "year"
            years = unstop_years(e)
            groups = [f["name"] for f in it.get("filters") or [] if f.get("type") == "eligible"]
            eng = ["Engineering Students"] if e.get("engineering") else []
            out.append(candidate(
                spec, "unstop", it.get("seo_url") or urljoin("https://unstop.com/", it.get("public_url", "")),
                monthly=lo / per if paid else None, years=years, deadline=(reg.get("end_regn_dt") or "")[:10] or None,
                evidence=f"passout years {', '.join(sorted(years))}" if years else "",
                text=" ".join(groups + eng), role=it.get("title", ""), company=(it.get("organisation") or {}).get("name", ""),
                location=", ".join(l.get("city", "") for l in it.get("locations") or []) or job.get("type", ""),
                stipend=(f"₹{lo:,} - {hi:,} per {unit}" if hi and hi != lo else f"₹{lo:,} per {unit}") if paid else "Not stated",
                eligibility=(f"Batch {', '.join(sorted(years))}" if years else "Batch not stated") + (f"; {', '.join(groups + eng)}" if groups + eng else ""),
                skills=", ".join(s.get("skill_name") or s.get("skill") or "" for s in it.get("required_skills") or [])))
            emit(out[-1])
        if page >= int(data.get("last_page") or 1):
            break
    return out


# ---------------------------------------------------------------- source: schema.org JobPosting (talentd, many career sites)
LD_RE = re.compile(r"""<script[^>]*application/ld\+json[^>]*>(.*?)</script>""", re.S | re.I)
DURATION_RE = re.compile(r"\b(\d+\s*(?:-\s*\d+\s*)?(?:months?|weeks?))\b", re.I)
SALARY_LINE_RE = re.compile(r"(?m)^\s*Salary\s+(\S.*)$")
DEGREE_LINE_RE = re.compile(r"(?m)^\s*Degree\s+(\S.*)$")


def job_postings(page):
    """Every schema.org JobPosting in a page: a plain object, a list, or inside @graph."""
    out, stack = [], []
    for raw in LD_RE.findall(page):
        try:
            stack.append(json.loads(raw))
        except ValueError:
            continue
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack += x
        elif isinstance(x, dict):
            t = x.get("@type")
            if t == "JobPosting" or isinstance(t, list) and "JobPosting" in t:
                out.append(x)
            if x.get("@graph"):
                stack.append(x["@graph"])
    return out


def ld_pay(sal):
    """(per-month figure or None, text) from a baseSalary. Only INR amounts in MONTH or YEAR are trusted."""
    if not isinstance(sal, dict) or sal.get("currency") not in (None, "INR"):
        return None, ""
    v = sal.get("value")
    lo, hi, unit = (v.get("minValue", v.get("value")), v.get("maxValue"), v.get("unitText")) if isinstance(v, dict) else (v, None, sal.get("unitText"))
    try:
        monthly = yearly_to_monthly(float(lo), unit)
        per = "month" if str(unit).upper() == "MONTH" else "year"
        return monthly, f"₹{float(lo):,.0f}" + (f" - {float(hi):,.0f}" if hi and hi != lo else "") + f" per {per}"
    except (TypeError, ValueError):
        return None, ""


def jsonld_posting(page, url, spec, source="jsonld"):
    """Candidates from a page's JobPosting data. The batch is not in that data, so it is read from the visible text (and the
    description) by phrase. The Stipend cell uses the page's own wording when it has a 'Salary ...' line, because the final
    check re-opens the link and looks for that figure."""
    visible = html_to_text(page)
    out = []
    for jp in job_postings(page):
        desc = html_to_text(jp.get("description") or "")
        both = visible + "\n" + desc
        years = batch_years(both)
        monthly, pay = ld_pay(jp.get("baseSalary"))
        shown, degree = SALARY_LINE_RE.search(visible), DEGREE_LINE_RE.search(visible)
        org, where, skills = jp.get("hiringOrganization"), jp.get("jobLocation"), jp.get("skills")
        locs = [(l.get("address") or {}).get("addressLocality", "") for l in where if isinstance(l, dict)] if isinstance(where, list) else []
        out.append(candidate(
            spec, source, jp.get("url") or url, monthly=monthly, years=years, deadline=(jp.get("validThrough") or "")[:10] or None,
            evidence=next((ln.strip()[:120] for ln in both.splitlines() if batch_years(ln)), ""),
            text=" ".join([degree.group(1) if degree else "", desc[:1500]]), role=jp.get("title", ""),
            company=org.get("name", "") if isinstance(org, dict) else str(org or ""), location=", ".join(l for l in locs if l),
            stipend=shown.group(1) if shown else pay or "Not stated", duration=(DURATION_RE.search(both) or [None, "Not stated"])[1],
            eligibility=(f"Batch {', '.join(sorted(years))}" if years else "Batch not stated") + (f"; {degree.group(1)}" if degree else ""),
            skills=", ".join(skills) if isinstance(skills, list) else skills or ""))
    return out


# ---------------------------------------------------------------- source: talentd.in
TALENTD = "https://www.talentd.in"
CATEGORY_RE = re.compile(r"(-jobs|^freshers|^internships|^skills|^tags|^companies|^jobs-in-.*)$")


def talentd(spec, fetch, seen=frozenset(), emit=lambda c: None):
    """talentd's internship list (and the freshers list for jobs): open each posting and read its JobPosting data.
    ``emit`` gets each candidate as soon as its posting is read, so the first row does not wait for the whole crawl."""
    urls = []
    for listing in ("/jobs/internships",) + (("/jobs/freshers",) if spec.kind == "job" else ()):
        for slug in re.findall(r"""href=["']/jobs/([^"'#?]+)""", fetch(TALENTD + listing)):
            url = f"{TALENTD}/jobs/{slug}"
            if not CATEGORY_RE.search(slug) and url not in urls and norm_url(url) not in seen:
                urls.append(url)
    def one(url):
        found = jsonld_posting(fetch(url), url, spec, "talentd")
        for c in found:
            emit(c)
        return found
    return [c for found in parallel(one, urls) if found for c in found]


# ---------------------------------------------------------------- tier 2: code-made searches, single posting pages
MAX_SEARCH, MAX_EXTRACT = 6, 3       # searches and model calls per round
DEFAULT_SITES = ("talentd.in", "unstop.com", "internshala.com", "campusdrive.in")
NO_SCRAPE = ("linkedin", "indeed", "glassdoor", "github")      # login walls / not about jobs (plan section 9)
NOT_POSTING_RE = re.compile(r"/job-category/|/category/|/tag/|/blog/|/page/\d|/batch/|/jobs/(?:batch|\d{4}-)|/search\b", re.I)
POSTING_RES = [re.compile(p, re.I) for p in (r"/internship/detail/[^/?#]+", r"unstop\.com/(?:internships|jobs)/[^/?#]+-\d{5,}",
                                             r"/job/[^/?#]+", r"/careers?/[^?#]*\d{4,}")]
JOBS_SLUG_RE = re.compile(r"/jobs/([^/?#]+)", re.I)


def next_queries(spec, prompt, used, n=MAX_SEARCH):
    """The next ``n`` web searches for this task that were not run before, built from the rule and the sites it names."""
    low = prompt.lower()
    sites = list(DEFAULT_SITES) + [d for k, d in tasks.SITES.items() if k in low and k not in NO_SCRAPE and d not in DEFAULT_SITES]
    noun = "internship" if spec.kind == "internship" else "job opening"
    word = "intern" if spec.kind == "internship" else "job"
    out = []
    for y in sorted(spec.years) or [""]:
        out += [f'"{y} batch" {word} stipend site:{s}'.replace('"" ', "") for s in sites]
        out += [f'"graduating in {y}" software {word} India stipend', f'"{y} batch" {noun} careers', f'"batch of {y}" engineering {noun} stipend per month',
                f'"{y} passout" {noun} stipend', f'"takes batch" {y} {word} site:talentd.in', f'"{y} graduates" {noun} salary per month']
        out += [f'"{y} batch" {r} {word} stipend per month' for r in ("software", "data science", "embedded", "machine learning", "electronics")]
    done = {u.lower() for u in used}
    fresh = []
    for q in out:
        if q.lower() not in done and q not in fresh:
            fresh.append(q)
    return fresh[:n]


def is_posting_url(url):
    """True for the address of ONE posting; false for category, batch-list, search and blog pages (job 20 opened such a list 120 times)."""
    if NOT_POSTING_RE.search(url):
        return False
    m = JOBS_SLUG_RE.search(url)
    if m and m.group(1).count("-") >= 3 and not CATEGORY_RE.search(m.group(1)):
        return True
    return any(rx.search(url) for rx in POSTING_RES)


def ddgs_urls(query):
    """Result addresses for a search, through the toolbox's web_search (which retries a dropped connection)."""
    from .tools import Toolbox
    return re.findall(r"(?m)^(https?://\S+)$", Toolbox(tasks.folder()).web_search(query))


def lazy_parallel(fn, items, workers=6):
    """Like parallel, but results come out one by one as they are ready (in order), and stopping early does not wait."""
    ex = ThreadPoolExecutor(workers)

    def safe(x):
        try:
            return fn(x)
        except Exception:  # noqa: BLE001
            return None
    try:
        yield from ex.map(safe, items)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def internshala_posting(page, url, spec):
    """Internshala's detail page has no JobPosting data and its card class names change, so read the labelled lines:
    Stipend, Duration, APPLY BY. It never states a batch, so the year only counts if the text says it."""
    visible = html_to_text(page)
    pay = re.search(r"Stipend\s*\n\s*(₹[^\n]{1,40})", visible)
    title = re.search(r"(?is)<title[^>]*>\s*(.*?)\s+at\s+(.*?)\s*(?:\||-\s*Internshala)?\s*</title>", page)
    if not (pay and title):
        return []
    by = re.search(r"APPLY BY\s*\n\s*(\d{1,2})\s+(\w{3})\w*'?\s*(\d{2})", visible)
    deadline = f"20{by.group(3)}-{MONTHS.get(by.group(2).lower()[:3], 1):02d}-{int(by.group(1)):02d}" if by else None
    field_after = lambda label: (re.search(label + r"\s*\n\s*([^\n]+)", visible) or [None, ""])[1].strip()
    years = batch_years(visible)
    return [candidate(spec, "internshala", url, monthly=monthly_inr(pay.group(1)), years=years, deadline=deadline,
                      evidence=next((ln.strip()[:120] for ln in visible.splitlines() if batch_years(ln)), ""), text=title.group(1) + " " + visible[:3000],
                      role=title.group(1).strip(), company=title.group(2).strip(), stipend=pay.group(1), duration=field_after("Duration"),
                      location=(re.search(r"([^\n]+)\n\s*Start Date", visible) or [None, ""])[1].strip(),
                      eligibility=f"Batch {', '.join(sorted(years))}" if years else "Batch not stated")]


# The model reads one page and fills this form. Checked on Ollama 0.40 with forge-open on 2026-10-30: both the native /api/chat
# `format` and the OpenAI-compatible `response_format: json_schema` return the schema's JSON. The compatible route is used because
# the native one needs num_ctx in `options`, and a num_ctx different from the server's makes Ollama reload the model (252 s).
STR = {"type": ["string", "null"]}
EXTRACT_SCHEMA = {"type": "object", "additionalProperties": False,
                  "properties": {k: STR for k in ("company", "role", "location", "stipend_text", "duration", "degrees", "skills", "deadline")},
                  "required": ["company", "role", "location", "stipend_text", "duration", "degrees", "skills", "deadline"]}
EXTRACT_SYSTEM = ("You read ONE job or internship posting and copy facts from it into JSON. Copy the words exactly as the page writes "
                  "them (stipend_text is the pay as written, for example '₹50K a month'; deadline is YYYY-MM-DD). Use null for anything "
                  "the page does not state. Never guess.")
PAY_WORD_RE = re.compile(r"stipend|salary|ctc|compensation|₹|\brs\.?\s*\d|\binr\b|\blpa\b", re.I)


def trim_page(text, limit=4000):
    """At most ``limit`` characters: the start, plus the stretches around the first mention of pay and of the batch."""
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    if len(text) <= limit:
        return text
    parts, used = [text[:limit // 4]], limit // 4
    for rx in (PAY_WORD_RE, re.compile(r"batch|graduat|pass-?out|class of", re.I)):
        m = rx.search(text, limit // 4)
        if m:
            start = max(limit // 4, m.start() - 300)
            parts.append(text[start:start + limit * 3 // 8])
            used += limit * 3 // 8
    return "\n...\n".join(parts)[:limit]


def looks_promising(text, spec):
    """A cheap look before spending a model call: the batch year is stated by a phrase and the page talks about pay."""
    return bool(PAY_WORD_RE.search(text)) and (not spec.years or bool(spec.years & batch_years(text)))


def llm_ask(llm, system=None, schema=None, max_tokens=400):
    """ask(page_text) -> the model's JSON text, through the governor (so it waits for games and low RAM like every other reply).
    ``system`` and ``schema`` default to the posting form; research.py passes its own."""
    system, schema = system or EXTRACT_SYSTEM, schema or EXTRACT_SCHEMA
    import httpx
    gov = getattr(llm, "governor", None)

    def ask(page_text):
        while gov and (reason := gov.busy_reason()):
            if getattr(llm, "on_pause", None):
                llm.on_pause(reason)
            llm.waited = getattr(llm, "waited", 0.0) + gov.wait_for_room(reason)
        url, model = (gov.url, gov.model) if gov else (llm.base_url, llm.model)
        r = httpx.post(f"{url.rstrip('/')}/chat/completions", timeout=600, json={
            "model": model, "temperature": 0, "max_tokens": max_tokens, "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": page_text}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "posting", "schema": schema, "strict": True}},
            "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none"})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    return ask


def extract_candidate(visible, url, spec, ask, source="search"):
    """One model call on one page. Anything off (not JSON, no role or company, no pay figure, a stipend text that is not on the
    page) drops the page: the call is never retried."""
    try:
        data = json.loads(ask(trim_page(visible)))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or not (data.get("role") and data.get("company")):
        return None
    pay = str(data.get("stipend_text") or "")
    flat = lambda s: re.sub(r"\s+", " ", s).lower()
    monthly = monthly_inr(pay)
    if monthly is None or flat(pay) not in flat(visible):
        return None
    years, deadline = batch_years(visible), data.get("deadline")
    return candidate(spec, source, url, monthly=monthly, years=years, deadline=deadline if re.fullmatch(r"\d{4}-\d\d-\d\d", str(deadline)) else None,
                     evidence=next((ln.strip()[:120] for ln in visible.splitlines() if batch_years(ln)), ""),
                     text=" ".join(str(data.get(k) or "") for k in ("degrees", "skills")) + " " + visible[:1500], role=data["role"],
                     company=data["company"], location=data.get("location"), stipend=pay, duration=data.get("duration"),
                     eligibility=(f"Batch {', '.join(sorted(years))}" if years else "Batch not stated") + (f"; {data['degrees']}" if data.get("degrees") else ""),
                     skills=data.get("skills"))


def tier2(ctx):
    """Searches built by code, filtered to single-posting addresses, opened in parallel. A page with JobPosting data (or an
    Internshala page) is read by code; other pages that pass the cheap look go to the model, at most MAX_EXTRACT per round."""
    used = ctx.task.setdefault("harvest_queries", [])
    queries = next_queries(ctx.spec, ctx.task["prompt"], used)
    if not queries:
        ctx.note("tier 2: every search for this task has been run before")
        return
    used += queries
    tasks.stats_of(ctx.task)["searches"] += len(queries)
    urls = []
    for found in parallel(ctx.search, queries, workers=PER_DOMAIN):
        urls += [u for u in found or [] if is_posting_url(u) and norm_url(u) not in ctx.seen and u not in urls]
    ctx.note(f"tier 2: {len(queries)} searches, {len(urls)} posting pages")
    later = []
    for item in lazy_parallel(lambda u: (u, ctx.fetch(u)), urls):
        if not item:
            continue
        url, page = item
        found = jsonld_posting(page, url, ctx.spec, "search") or (internshala_posting(page, url, ctx.spec) if "internshala.com/internship/detail" in url else [])
        if found:
            yield from found
            continue
        visible = html_to_text(page)
        if len(visible) < 80:
            ctx.js_pages.append(url)                 # drawn by JavaScript: tier 3 renders it
        elif looks_promising(visible, ctx.spec):
            later.append((url, visible))
    if not ctx.ask:
        ctx.note(f"tier 2: {len(later)} pages need the model, which is not available here")
        return
    for url, visible in later[:MAX_EXTRACT]:
        ctx.note(f"tier 2: asking the model about {url}")
        c = extract_candidate(visible, url, ctx.spec, ctx.ask)
        if c:
            yield c


# ---------------------------------------------------------------- tier 3: pages only a browser can read
MAX_RENDER, MAX_EXTRACT_JS, MIN_RENDER_S = 5, 2, 40


def tier3(ctx):
    """Pages tier 2 found empty (drawn by JavaScript) are rendered in headless Chromium, one at a time, then go through the
    same cheap look and the same form-filler (at most MAX_EXTRACT_JS model calls). Skipped when too little time is left."""
    asked = 0
    for url in [u for u in ctx.js_pages if norm_url(u) not in ctx.seen][:MAX_RENDER]:
        if ctx.left() < MIN_RENDER_S:
            ctx.note("tier 3: not enough time left to render pages")
            return
        text = ctx.render(url)
        tasks.stats_of(ctx.task)["pages"] += 1
        if not text:
            ctx.note(f"tier 3: {url} would not render")
        elif looks_promising(text, ctx.spec) and ctx.ask and asked < MAX_EXTRACT_JS:
            asked += 1
            ctx.note(f"tier 3: asking the model about {url}")
            c = extract_candidate(text, url, ctx.spec, ctx.ask, "rendered")
            if c:
                yield c


# ---------------------------------------------------------------- a round
MAX_NEAR, SHOW_NEAR = 30, 5          # near-misses kept in the task / shown in the report
RETRY_LATER = "did not open"         # a link that failed to open is not a verdict on the posting


@dataclass
class Ctx:
    """What a stage (one tier of sources) gets: the rule, the fetcher, what is already judged, the log, the time left, the
    task, a web search, and ``ask`` (the model, or None). ``js_pages`` collects pages that only a browser can read."""
    spec: Spec
    fetch: object
    seen: set
    note: object
    left: object                     # () -> seconds of budget left
    task: dict = None
    search: object = None
    ask: object = None
    render: object = None
    today: object = None
    js_pages: list = field(default_factory=list)


def tier1(ctx):
    """The sources that need no model: Unstop's API and talentd, in parallel; whichever answers first is read first.
    A source that fails is logged and skipped."""
    jobs = {"unstop": lambda emit: unstop_api(ctx.spec, ctx.fetch, emit=emit),
            "talentd": lambda emit: talentd(ctx.spec, ctx.fetch, ctx.seen, emit)}
    q, END = queue.Queue(), object()

    def work(name, fn):
        try:
            ctx.note(f"source {name}: {len(fn(q.put))} postings")
        except Exception as e:  # noqa: BLE001 - a dead source never fails the round
            ctx.note(f"source {name} failed: {type(e).__name__}: {str(e)[:100]}")
        q.put(END)
    for name, fn in jobs.items():
        threading.Thread(target=work, args=(name, fn), daemon=True).start()
    running = len(jobs)
    while running:
        try:
            c = q.get(timeout=1.0)
        except queue.Empty:
            if ctx.left() <= 0:
                ctx.note("a source was still working when the time budget ran out")
                return
            continue
        if c is END:
            running -= 1
        else:
            yield c


STAGES = [tier1, tier2, tier3]


def closeness(c, spec):
    """Sort key for near-misses, closest first: a figure within 20% of the bar and the year stated comes first."""
    year_ok = not spec.years or bool(spec.years & set(c["_years"]))
    return [0 if (c["_monthly"] or 0) >= 0.8 * spec.min_monthly and year_ok else 1, -(c["_monthly"] or 0)]


def keep_near_miss(task, c, spec, why):
    near = task.setdefault("near_misses", {})
    near[c["_url"]] = {"company": c["_company"], "role": c["_title"][:80], "stipend": c.get("Stipend", ""),
                       "batch": ", ".join(sorted(c["_years"])) or "not stated", "link": c["_url"], "why": why, "rank": closeness(c, spec)}
    for url in sorted(near, key=lambda u: near[u]["rank"])[MAX_NEAR:]:
        del near[url]


def report_near_misses(task, results_dir, log, seconds, write=True):
    """Nothing met the rule: say so, and list the closest postings, in the job log and (when ``write``) in the notes file."""
    rows = sorted(task.get("near_misses", {}).values(), key=lambda r: r["rank"])[:SHOW_NEAR]
    log(f"No posting met the rule this round ({seconds:.0f} s). Closest: " + ("; ".join(
        f"{r['company']} {r['role']} ({r['stipend']}, batch {r['batch']}): {r['why']}" for r in rows) or "nothing was found"))
    if not write:
        return
    out = tasks.doc_base(task, results_dir).with_suffix(".md")
    out.parent.mkdir(parents=True, exist_ok=True)
    table = "".join(f"| {r['company']} | {r['role']} | {r['stipend']} | {r['batch']} | {r['why']} | {r['link']} |\n" for r in rows)
    with open(out, "a", encoding="utf-8") as f:
        f.write(f"\n## No posting met the rule ({time.strftime('%Y-%m-%d %H:%M')})\n\n" +
                (f"Closest {len(rows)}:\n\n| Company | Role | Stipend | Batch | Why it failed | Link |\n|---|---|---|---|---|---|\n{table}" if rows
                 else "No postings were found at all.\n"))
    task["result_file"] = str(out)


def run_round(task, results_dir, log, llm=None, budget_s=600, fetch=None, clock=time.monotonic, today=None,
              between=lambda: None, check=None, stages=None, search=None, ask=None, render=None):
    """One round of a repeating posting hunt: read the sources, judge every new candidate by the rules, file the first that
    passes (one per round, as the agent path does) or report the closest misses when the budget runs out (the caller counts
    the working time). ``between`` is
    called before each candidate (it raises to cancel or step aside); ``check`` is the final test (tasks.content_problem)."""
    spec, fetch, check = spec_from_prompt(task["prompt"]), fetch or Fetcher(), check or tasks.content_problem
    stats = tasks.stats_of(task)
    stats["rounds"] += 1
    started, pages0 = clock(), fetch.pages
    fetch.stop.clear()
    seen = set(task.get("harvest_seen", [])) | {norm_url(u) for u in task.get("links", [])}
    ctx = Ctx(spec, fetch, seen, log, lambda: budget_s - (clock() - started), task, search or ddgs_urls, ask or (llm_ask(llm) if llm else None),
               render or render_with_browser, today)
    log(f"harvest round {stats['rounds']} (budget {budget_s} s)")
    filed, out_of_time, judged = None, False, 0
    try:
        for stage in stages or STAGES:
            for c in stage(ctx):
                if ctx.left() <= 0:
                    out_of_time = True
                    break
                between()
                if seen_before(c, seen):
                    continue
                judged += 1
                answer = as_answer(c, spec)
                why = rule_problem(c, spec, today) or check(task, answer, results_dir)
                tasks.note_reason(task, why)
                if why:
                    if RETRY_LATER not in why:
                        seen.update((norm_url(c["_url"]), repeat_key(c)))
                    keep_near_miss(task, c, spec, why)
                    continue
                tasks.add_item(task, answer, results_dir)
                seen.update((norm_url(c["_url"]), repeat_key(c)))
                filed = c
                stats.setdefault("per_item_s", []).append(round(clock() - started, 1))
                log(f"item {len(task['items'])} saved: {task['items'][-1]} (first row after {stats['per_item_s'][-1]:.0f} s)")
                break
            if filed or out_of_time:
                break
    finally:
        fetch.stop.set()                                   # sources still crawling stop at their next page
        stats["pages"] += fetch.pages - pages0
        task["harvest_seen"] = sorted(seen)[-5000:]
    if out_of_time:
        log("time budget used")
    if not filed:
        report_near_misses(task, results_dir, log, clock() - started, write=judged > 0)   # a quiet round adds nothing to the notes
    return filed
