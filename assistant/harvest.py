"""Find postings for a repeating "put them in a sheet" job without a model driving the search.

Code picks the sources and checks every result against the task's rules; the model is only ever asked to fill in the
fields of ONE page, in a fixed JSON form. See PLAN_WEB_HARVEST.md.
"""

import datetime
import re
from dataclasses import dataclass, field

from . import tasks

LAKH_RE = re.compile(r"(\d)\s*L\b")                                                     # '1L' -> '1 lakh'
RANGE_RE = re.compile(r"(\d[\d,.]*)\s*(?:-|–|—|to)\s*(\d[\d,.]*)\s*(k|lakhs?|lacs?|lpa)\b", re.I)  # '6-8 LPA': the unit is on the 2nd number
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
    text = RANGE_RE.sub(lambda m: f"{m.group(1)} {m.group(3)} - {m.group(2)} {m.group(3)}", text or "")
    text = LAKH_RE.sub(r"\1 lakh", text)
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
