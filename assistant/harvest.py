"""Find postings for a repeating "put them in a sheet" job without a model driving the search.

Code picks the sources and checks every result against the task's rules; the model is only ever asked to fill in the
fields of ONE page, in a fixed JSON form. See PLAN_WEB_HARVEST.md.
"""

import datetime
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from . import tasks
from .session import forge_home
from .tools import BROWSER_HEADERS, html_to_text, norm_url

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
        self.gates, self.lock, self.pages = {}, threading.Lock(), 0

    def __call__(self, url):
        cache = forge_home() / "harvest_cache" / (hashlib.sha1(url.encode()).hexdigest() + ".txt")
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


def unstop_api(spec, fetch, pages=5, term=""):
    """Open internships/jobs from Unstop's public JSON API, one candidate per item (pay and batch are in the data)."""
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


def talentd(spec, fetch, seen=frozenset()):
    """talentd's internship list (and the freshers list for jobs): open each posting and read its JobPosting data."""
    urls = []
    for listing in ("/jobs/internships",) + (("/jobs/freshers",) if spec.kind == "job" else ()):
        for slug in re.findall(r"""href=["']/jobs/([^"'#?]+)""", fetch(TALENTD + listing)):
            url = f"{TALENTD}/jobs/{slug}"
            if not CATEGORY_RE.search(slug) and url not in urls and norm_url(url) not in seen:
                urls.append(url)
    pages = parallel(lambda u: (u, fetch(u)), urls)
    return [c for p in pages if p for c in jsonld_posting(p[1], p[0], spec, "talentd")]
