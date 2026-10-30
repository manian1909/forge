"""Offline tests for assistant/harvest.py: fixtures from tests/fixtures/harvest, a fake fetch, a fake clock, a tmp FORGE_HOME."""

import datetime
from pathlib import Path

import pytest

from assistant import harvest

FIX = Path(__file__).parent / "fixtures" / "harvest"
JOB20 = ("Find ONE internship posting for engineering students of the 2028 batch where the stated stipend is a number above "
         "₹50,000 per month. Search company career pages and job boards (Internshala, Wellfound, Unstop, company /careers pages), "
         "then open the posting itself. Give these details as lines: Company, Role, Location, Stipend, Duration, Eligibility, "
         "Skills, Deadline, Link. Only use a posting if its stipend is a figure above ₹50,000 and it is open to the 2028 batch; "
         "if either is missing or unclear, skip it and pick another. create an excel sheet and save all entries in it ,name the "
         "sheet as interns.")
TODAY = datetime.date(2026, 10, 29)


def test_spec_from_job20_prompt():
    s = harvest.spec_from_prompt(JOB20)
    assert s.fields == ["Company", "Role", "Location", "Stipend", "Duration", "Eligibility", "Skills", "Deadline", "Link"]
    assert (s.min_monthly, s.strict, s.years, s.kind, s.sheet) == (50000, True, {"2028"}, "internship", "interns")
    assert harvest.applies(JOB20)


def test_applies_leaves_other_jobs_alone():
    assert not harvest.applies("Find ONE good python library each round. Give these details as lines: Name, Stars, Link. Save it in an excel sheet.")
    assert not harvest.applies("Find an internship posting above 50000 per month")                    # no sheet asked for


def test_at_least_is_not_strict_and_lpa_bar_is_per_month():
    s = harvest.spec_from_prompt(JOB20.replace("above ₹50,000 per month", "at least ₹50,000 per month"))
    assert not s.strict and harvest.meets_bar(50000, s)
    assert harvest.spec_from_prompt("jobs with a salary above 6 LPA into an excel sheet. details as lines: A, B, C").min_monthly == 50000


@pytest.mark.parametrize("text,want", [
    ("₹1L/month", 100000), ("₹1,00,000 per month", 100000), ("1 Lakh a month", 100000), ("6-8 LPA", 50000), ("6 - 8 LPA", 50000),
    ("₹ 8,000 - 15,000 /month", 8000), ("₹50,000/month", 50000), ("3.5 LPA", 3.5e5 / 12), ("12 lakhs per annum", 100000),
    ("Not disclosed", None), ("Best in industry", None), ("", None)])
def test_monthly_inr(text, want):
    got = harvest.monthly_inr(text)
    assert got == pytest.approx(want) if want is not None else got is None


def test_six_to_eight_lpa_fails_above_50000():
    s = harvest.spec_from_prompt(JOB20)
    assert not harvest.meets_bar(harvest.monthly_inr("6-8 LPA"), s)         # exactly 50,000 is not above
    assert harvest.meets_bar(harvest.monthly_inr("₹1L/month"), s)
    assert harvest.yearly_to_monthly(1200000, "YEAR") == 100000 and harvest.yearly_to_monthly(5, "HOUR") is None


@pytest.mark.parametrize("text,want", [
    ("Takes batch 2026, 2027, 2028 and 2029 Your batch?", {"2026", "2027", "2028", "2029"}),
    ("Takes batch 2025, 2026 Your batch? Full time", {"2025", "2026"}),
    ("open to the 2028 batch", {"2028"}), ("Batch: 2028", {"2028"}), ("graduating in 2028", {"2028"}), ("class of 2028", {"2028"}),
    ("passout year 2028", {"2028"}), ("expected to graduate in 2028", {"2028"}),
    ("2025 2026 2027 2028 2029", set()),                                  # a sidebar of years says nothing
    ("Posted in 2028 by the team", set()), ("", set())])
def test_batch_years(text, want):
    assert harvest.batch_years(text) == want


def test_engineering_and_open():
    assert harvest.is_engineering("Software Engineer Intern", "") and harvest.is_engineering("Intern", "B.Tech students only")
    assert not harvest.is_engineering("UX Design Intern", "portfolio, Figma, user research")
    assert harvest.is_engineering("UX Design Intern", "Currently enrolled in a B.Des, M.Des, B.Tech or M.Tech degree")   # owner: eligibility is enough
    assert not harvest.is_engineering("Non Voice Data Entry Specialist", "typing speed")
    assert harvest.still_open("2026-10-29T00:00:00Z", TODAY) and not harvest.still_open("2026-10-28", TODAY)
    assert harvest.still_open(None, TODAY)


def test_rule_problem_orders_checks():
    s = harvest.spec_from_prompt(JOB20)
    ok = {"_monthly": 100000, "_years": {"2028"}, "_title": "SDE Intern", "_text": "", "_deadline": "2026-11-27"}
    assert harvest.rule_problem(ok, s, TODAY) == ""
    assert "not stated as a figure" in harvest.rule_problem({**ok, "_monthly": None}, s, TODAY)
    assert "not above 50,000" in harvest.rule_problem({**ok, "_monthly": 50000}, s, TODAY)
    assert "batch not stated" in harvest.rule_problem({**ok, "_years": set()}, s, TODAY)
    assert "says 2026" in harvest.rule_problem({**ok, "_years": {"2026"}}, s, TODAY)
    assert "passed" in harvest.rule_problem({**ok, "_deadline": "2026-01-01"}, s, TODAY)
    assert "not an engineering" in harvest.rule_problem({**ok, "_title": "UX Design Intern"}, s, TODAY)


def test_existing_checks_now_read_lakh_and_trailing_unit_ranges():
    from assistant import tasks
    assert tasks.parse_amount("₹1L–1.5L a month") == 100000 and tasks.parse_amount("₹6–9 LPA") == 600000
    assert tasks.parse_amount("₹50K a month") == 50000 and tasks.parse_amount("₹ 8,000 - 15,000 /month") == 8000
