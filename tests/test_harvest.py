"""Offline tests for assistant/harvest.py: fixtures from tests/fixtures/harvest, a fake fetch, a fake clock, a tmp FORGE_HOME."""

import datetime
import json
import threading
import time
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


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "forge"))
    return tmp_path


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


def fake_web(**pages):
    """A get() that serves the named fixtures by url; anything else is a 404-style error."""
    def get(url):
        for part, text in pages.items():
            if part in url:
                return text
        raise OSError(f"no fixture for {url}")
    return get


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


# ---------------------------------------------------------------- step 3: adapters
SPEC = harvest.spec_from_prompt(JOB20)


def test_unstop_api_reads_pay_years_and_deadline():
    fetch = harvest.Fetcher(get=fake_web(unstop=fixture("unstop_page.json")))
    got = harvest.unstop_api(SPEC, fetch, pages=1)
    assert len(got) == 5 and all(c["_source"] == "unstop" and c["_url"].startswith("https://unstop.com/") for c in got)
    flirk, primebulls = got[0], got[1]
    assert flirk["_years"] == {"2027", "2028"} and flirk["_monthly"] is None and flirk["Stipend"] == "Not stated"       # unpaid
    assert primebulls["_monthly"] == 8000 and primebulls["Stipend"] == "₹8,000 - 15,000 per month"
    assert primebulls["_years"] == set() and primebulls["_deadline"] == "2026-11-13"                                      # 'all' says nothing
    assert "Engineering Students" in flirk["Eligibility"]
    assert list(flirk)[:9] == SPEC.fields


def test_unstop_stops_at_the_last_page_and_a_yearly_figure_is_divided():
    data = json.loads(fixture("unstop_page.json"))
    data["data"]["last_page"] = 1
    it = data["data"]["data"][1]
    it["jobDetail"].update(pay_in="yearly", min_salary=1200000, max_salary=None)
    seen = []
    c = harvest.unstop_api(SPEC, harvest.Fetcher(get=lambda u: seen.append(u) or json.dumps(data)), pages=5)
    assert len(seen) == 1 and c[1]["_monthly"] == 100000 and c[1]["Stipend"] == "₹1,200,000 per year"


@pytest.mark.parametrize("name,monthly,years,problem", [
    ("talentd_google_ux.html", 100000, {"2026", "2027", "2028", "2029"}, ""),
    ("talentd_ea_50k.html", 50000, {"2026", "2027", "2028", "2029"}, "not above 50,000"),
    ("talentd_ibm_6_9lpa.html", 50000, {"2025", "2026"}, "not above 50,000"),
    ("talentd_honeywell_ai.html", 40000, {"2026", "2027", "2028", "2029"}, "not above 50,000")])
def test_jsonld_posting_on_talentd_fixtures(name, monthly, years, problem):
    (c,) = harvest.jsonld_posting(fixture(name), "https://www.talentd.in/jobs/x", SPEC, "talentd")
    assert (c["_monthly"], c["_years"]) == (monthly, years)
    assert problem in harvest.rule_problem(c, SPEC, datetime.date(2026, 10, 29)) if problem else harvest.rule_problem(c, SPEC, TODAY) == ""


def test_google_row_uses_the_pages_own_wording_for_pay():
    (c,) = harvest.jsonld_posting(fixture("talentd_google_ux.html"), "u", SPEC)
    assert c["Company"] == "Google" and c["Location"] == "Bengaluru" and c["Stipend"] == "₹1L–1.5L a month"
    assert c["Deadline"] == "2026-11-27" and "2028" in c["Eligibility"] and "Takes batch" in c["_evidence"]
    assert harvest.as_answer(c, SPEC).splitlines()[:2] == ["ITEM: Google Bengaluru Hiring UX Design Intern (Summer 2027)", "Company: Google"]


def test_pages_without_a_jobposting_give_nothing():
    for name in ("internshala_detail.html", "no_structure.html"):
        assert harvest.jsonld_posting(fixture(name), "u", SPEC) == []


def test_job_postings_finds_plain_list_and_graph_forms():
    jp = {"@type": "JobPosting", "title": "A"}
    page = lambda d: f'<script type="application/ld+json">{json.dumps(d)}</script>'
    assert harvest.job_postings(page(jp)) == harvest.job_postings(page([{"@type": "WebSite"}, jp])) ==         harvest.job_postings(page({"@graph": [{"@type": "Organization"}, jp]})) == [jp]
    assert harvest.job_postings('<script type="application/ld+json">{broken</script>') == []


def test_talentd_skips_category_links_and_a_dead_posting_does_not_fail_it():
    served = []
    posts = {"google-bengaluru-hiring-ux-design-intern-summer-2027-internship": "talentd_google_ux.html",
             "electronic-arts-hiring-software-engineer-intern-hyderabad-50-000-month": "talentd_ea_50k.html"}

    def get(url):
        served.append(url)
        if url.endswith("/jobs/internships"):
            return fixture("talentd_internships.html")
        slug = url.rsplit("/", 1)[1]
        if slug in posts:
            return fixture(posts[slug])
        raise OSError("dead")
    got = harvest.talentd(SPEC, harvest.Fetcher(get=get))
    assert sorted(c["_company"] for c in got) == ["Electronic Arts", "Google"]
    assert not any(u.endswith(("design-jobs", "/freshers", "jobs-in-pune", "/skills", "/tags")) for u in served)
    assert len(served) == 20                                                   # the list + 19 postings, every one tried once


def test_talentd_leaves_out_postings_already_seen():
    seen = {"talentd.in/jobs/electronic-arts-hiring-software-engineer-intern-hyderabad-50-000-month"}
    served = []
    harvest.talentd(SPEC, harvest.Fetcher(get=lambda u: served.append(u) or fixture("talentd_internships.html")), seen)
    assert not any("electronic-arts" in u for u in served)


def test_fetcher_caches_for_six_hours_and_limits_one_site_to_two_at_once():
    calls, now = [], [1000.0]
    f = harvest.Fetcher(get=lambda u: calls.append(u) or "x", clock=lambda: time.time() + now[0])
    f("https://a.test/1"), f("https://a.test/1")
    assert len(calls) == 1
    now[0] += harvest.CACHE_TTL + 5
    f("https://a.test/1")
    assert len(calls) == 2
    live, peak, lock = [0], [0], threading.Lock()

    def slow(url):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
        return "ok"
    g = harvest.Fetcher(get=slow)
    harvest.parallel(g, [f"https://b.test/{i}" for i in range(8)], workers=8)
    assert peak[0] <= harvest.PER_DOMAIN


def test_parallel_turns_an_exception_into_none():
    assert harvest.parallel(lambda x: 1 / x, [1, 0, 2]) == [1.0, None, 0.5]


# ---------------------------------------------------------------- step 4: run_round
from openpyxl import load_workbook

from assistant import tasks
from assistant.tools import html_to_text

POSTS = {"google-bengaluru-hiring-ux-design-intern-summer-2027-internship": "talentd_google_ux.html",
         "electronic-arts-hiring-software-engineer-intern-hyderabad-50-000-month": "talentd_ea_50k.html",
         "ibm-hiring-software-developer-in-bangalore-hybrid-role": "talentd_ibm_6_9lpa.html",
         "honeywell-is-hiring-ai-intern-bengaluru-40-000-month": "talentd_honeywell_ai.html"}


def web(only=None, unstop=True, tick=None):
    """A get() for the two tier-1 sources. ``only`` limits the talentd postings that exist; ``tick`` runs on each call."""
    one_page = json.loads(fixture("unstop_page.json"))
    one_page["data"]["last_page"] = 1

    def get(url):
        if tick:
            tick(url)
        if "unstop.com/api" in url:
            if not unstop:
                raise OSError("unstop is down")
            return json.dumps(one_page)
        if url.endswith("/jobs/internships"):
            return fixture("talentd_internships.html")
        slug = url.rsplit("/", 1)[1]
        if slug in POSTS and (only is None or slug in only):
            return fixture(POSTS[slug])
        raise OSError("dead page")
    return get


def new_task():
    return tasks.add(JOB20, regular=True)


def run(task, tmp, **kw):
    lines = []
    kw.setdefault("fetch", harvest.Fetcher(get=web()))
    kw.setdefault("today", TODAY)
    kw.setdefault("check", lambda t, a, d: "")
    kw.setdefault("search", lambda q: [])                  # tier 2 never touches the real web in a test
    kw.setdefault("render", lambda u: None)                # nor does tier 3 start a browser
    filed = harvest.run_round(task, tmp / "results", lines.append, **kw)
    return filed, lines


def sheet(task, tmp):
    path = tasks.doc_base(task, tmp / "results").with_suffix(".xlsx")
    ws = load_workbook(path).active
    return ws.title, [[c.value for c in r] for r in ws.iter_rows()]


def test_a_match_is_filed_as_one_row_in_a_sheet_called_interns(home):
    task = new_task()
    filed, lines = run(task, home)
    assert filed["_company"] == "Google" and task["items"] == ["Google Bengaluru Hiring UX Design Intern (Summer 2027)"]
    title, rows = sheet(task, home)
    assert title == "interns" and rows[0] == SPEC.fields and len(rows) == 2
    assert rows[1][:2] == ["Google", "Google Bengaluru Hiring UX Design Intern (Summer 2027) | Internship"]
    assert rows[1][3] == "₹1L–1.5L a month" and rows[1][8].endswith("summer-2027-internship")
    s = tasks.stats_of(task)
    assert s["filed"] == 1 and s["candidates"] >= 1 and len(s["per_item_s"]) == 1 and s["rounds"] == 1
    assert any("saved" in l for l in lines)


def test_the_same_round_again_files_nothing_new(home):
    task = new_task()
    run(task, home)
    filed, lines = run(task, home, fetch=harvest.Fetcher(get=web()))
    assert filed is None and len(task["items"]) == 1 and len(sheet(task, home)[1]) == 2
    assert any("No posting met the rule" in l for l in lines)
    assert task["harvest_seen"] and tasks.stats_of(task)["rounds"] == 2


def test_no_match_stops_at_the_budget_and_writes_the_near_miss_table(home):
    task = new_task()
    clock = [0.0]
    posts = [c for n in ("talentd_ea_50k", "talentd_ibm_6_9lpa", "talentd_honeywell_ai", "talentd_google_ux")
             for c in harvest.jsonld_posting(fixture(n + ".html"), "u", SPEC, "talentd")]

    def between():
        clock[0] += 100                               # each candidate costs 100 s on the fake clock

    filed, lines = run(task, home, budget_s=250, clock=lambda: clock[0], between=between, stages=[lambda ctx: iter(posts)])
    assert filed is None and task["items"] == []         # Google, the fourth, would match but the budget ended before it
    md = tasks.doc_base(task, home / "results").with_suffix(".md").read_text(encoding="utf-8")
    assert "No posting met the rule" in md and "| Company | Role | Stipend |" in md
    near = sorted(task["near_misses"].values(), key=lambda r: r["rank"])
    assert [r["company"] for r in near] == ["Electronic Arts", "Honeywell", "IBM"]      # 2028 stated and close to the bar comes first
    assert all("not above 50,000" in r["why"] for r in near)
    assert not tasks.doc_base(task, home / "results").with_suffix(".xlsx").exists()
    assert any("time budget used" in l for l in lines) and any("Closest: Electronic Arts" in l for l in lines)


def test_a_dead_source_does_not_fail_the_round(home):
    task = new_task()
    filed, lines = run(task, home, fetch=harvest.Fetcher(get=web(unstop=False)))
    assert filed["_company"] == "Google" and any("source unstop failed" in l for l in lines)


def test_every_source_dead_still_ends_with_a_report(home):
    task = new_task()

    def dead(url):
        raise OSError("offline")
    filed, lines = run(task, home, fetch=harvest.Fetcher(get=dead))
    assert filed is None and any("nothing was found" in l for l in lines)


def test_between_can_cancel_the_round(home):
    class Cancel(Exception):
        pass

    def between():
        raise Cancel()
    with pytest.raises(Cancel):
        run(new_task(), home, between=between)


def test_the_real_final_check_passes_google_and_catches_a_wrong_figure(home, monkeypatch):
    page = html_to_text(fixture("talentd_google_ux.html"))
    monkeypatch.setattr(tasks, "fetch_page", lambda url: page)
    task = new_task()
    filed, _ = run(task, home, check=tasks.content_problem)
    assert filed["_company"] == "Google"
    monkeypatch.setattr(tasks, "fetch_page", lambda url: "A posting. Batch 2028. Pay is hidden. " * 20)
    other = new_task()
    other["id"] += "-b"
    other["prompt"] = JOB20.replace("as interns", "as other")        # a different sheet from the first one's
    filed, lines = run(other, home, check=tasks.content_problem)
    assert filed is None and any("does not show the stipend" in r["why"] for r in other["near_misses"].values())


# ---------------------------------------------------------------- step 5: tier 2 + the model as a form-filler
def test_queries_are_never_repeated_across_rounds_and_follow_the_prompt():
    used, seen_all = [], []
    while True:
        qs = harvest.next_queries(SPEC, JOB20, used)
        if not qs:
            break
        assert len(qs) <= harvest.MAX_SEARCH and not set(qs) & set(seen_all)
        used += qs
        seen_all += qs
    assert len(seen_all) == len(set(seen_all)) > 12
    assert '"2028 batch" intern stipend site:talentd.in' in seen_all and any("site:wellfound.com" in q for q in seen_all)   # named in the prompt
    assert not any("linkedin" in q or "indeed" in q for q in seen_all)
    assert harvest.next_queries(SPEC, JOB20, [q.upper() for q in seen_all]) == []                                           # case does not matter


@pytest.mark.parametrize("url,ok", [
    ("https://www.talentd.in/jobs/google-bengaluru-hiring-ux-design-intern-summer-2027-internship", True),
    ("https://internshala.com/internship/detail/administration-internship-in-multiple-locations-at-pixels-density1791368283", True),
    ("https://unstop.com/internships/vlsi-design-internship-orbits-technologies-1783788", True),
    ("https://boards.example.com/job/12345-firmware-intern", True),
    ("https://acme.example/careers/open-roles/intern-2028-4471", True),
    ("https://thejobcompany.co.in/job-category/batch/2028", False),
    ("https://www.talentd.in/jobs/2028-batch", False), ("https://www.talentd.in/jobs/design-jobs", False),
    ("https://www.talentd.in/jobs/internships", False), ("https://www.talentd.in/jobs/jobs-in-pune", False),
    ("https://blog.example.com/blog/best-internships-2028", False), ("https://example.com/jobs/search?q=intern", False)])
def test_posting_url_filter(url, ok):
    assert harvest.is_posting_url(url) is ok


def test_internshala_page_is_read_by_labelled_lines():
    (c,) = harvest.internshala_posting(fixture("internshala_detail.html"), "https://internshala.com/internship/detail/x", SPEC)
    assert (c["Company"], c["Role"], c["Duration"], c["Location"]) == ("Pixels Density", "Administration Internship", "6 Months", "Ahmedabad, Gandhinagar")
    assert c["_monthly"] == 8000 and c["Stipend"] == "₹ 8,000 - 15,000 /month" and c["_deadline"] == "2026-11-06" and c["_years"] == set()
    assert harvest.internshala_posting(fixture("no_structure.html"), "u", SPEC) == []


PLAIN = ("<html><head><title>Firmware Intern at Acme Robotics</title></head><body><h1>Firmware Intern</h1><p>Acme Robotics, Pune.</p>"
         "<p>Stipend: ₹60,000 per month</p><p>B.Tech students of the 2028 batch can apply. Apply by 2026-12-01.</p></body></html>")


def ask_with(reply, calls=None):
    def ask(text):
        if calls is not None:
            calls.append(text)
        return reply if isinstance(reply, str) else json.dumps(reply)
    return ask


GOOD = {"company": "Acme Robotics", "role": "Firmware Intern", "location": "Pune", "stipend_text": "₹60,000 per month", "duration": None,
        "degrees": "B.Tech", "skills": "C, RTOS", "deadline": "2026-12-01"}


def test_extract_candidate_builds_a_candidate_from_the_form():
    c = harvest.extract_candidate(harvest.html_to_text(PLAIN), "https://acme.example/job/1", SPEC, ask_with(GOOD))
    assert (c["_monthly"], c["_years"], c["_deadline"], c["Company"], c["Duration"]) == (60000, {"2028"}, "2026-12-01", "Acme Robotics", "Not stated")
    assert harvest.rule_problem(c, SPEC, TODAY) == ""


@pytest.mark.parametrize("reply", [
    "this is not json", "[1, 2]", {**GOOD, "stipend_text": None}, {**GOOD, "stipend_text": "Competitive"},
    {**GOOD, "stipend_text": "₹90,000 per month"}, {**GOOD, "role": None}, {**GOOD, "company": ""}])
def test_junk_from_the_model_drops_the_page(reply):
    assert harvest.extract_candidate(harvest.html_to_text(PLAIN), "u", SPEC, ask_with(reply)) is None


def test_a_model_that_raises_drops_the_page_without_retrying():
    calls = []

    def ask(text):
        calls.append(1)
        raise OSError("server gone")
    assert harvest.extract_candidate("Stipend ₹60,000 per month 2028 batch", "u", SPEC, ask) is None and len(calls) == 1


def test_trim_page_keeps_the_pay_and_the_batch_inside_the_limit():
    text = "intro " * 700 + "Stipend is ₹75,000 per month. " + "filler " * 700 + "Open to the 2028 batch. " + "end " * 400
    out = harvest.trim_page(text)
    assert len(out) <= 4000 and "₹75,000" in out and "2028 batch" in out and out.startswith("intro")
    assert harvest.trim_page("short") == "short"


def test_llm_ask_waits_for_the_governor_then_posts_a_json_schema_form(monkeypatch):
    sent = {}

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "{}"}}]}
    monkeypatch.setattr("httpx.post", lambda url, **kw: sent.update(url=url, **kw) or Reply())

    class Gov:
        url, model, reasons, waits = "http://x:11434/v1", "forge-open", ["a game is running", None], []

        def busy_reason(self):
            return self.reasons.pop(0) if self.reasons else None

        def wait_for_room(self, reason):
            self.waits.append(reason)
            return 7.0
    llm = type("L", (), {"governor": Gov(), "waited": 0.0, "on_pause": None})()
    assert harvest.llm_ask(llm)("page text") == "{}"
    assert llm.governor.waits == ["a game is running"] and llm.waited == 7.0
    body = sent["json"]
    assert sent["url"] == "http://x:11434/v1/chat/completions" and body["model"] == "forge-open" and body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema" and body["response_format"]["json_schema"]["schema"] is harvest.EXTRACT_SCHEMA
    assert body["messages"][1]["content"] == "page text" and "options" not in body                 # no num_ctx: it would reload the model


def search_for(urls, log=None):
    def search(query):
        if log is not None:
            log.append(query)
        return urls
    return search


def web_for(pages):
    """A get() serving {url-part: html}; a url that is not listed fails."""
    return fake_web(**pages)


def test_tier2_reads_pages_by_code_first_and_asks_the_model_at_most_three_times():
    google = "https://www.talentd.in/jobs/google-bengaluru-hiring-ux-design-intern-summer-2027-internship"
    plain = [f"https://boards.example.com/job/{i}-firmware-intern" for i in range(5)]
    listing = "https://thejobcompany.co.in/job-category/batch/2028"
    pages = {"google-bengaluru": fixture("talentd_google_ux.html"), "boards.example.com": PLAIN}
    asked, opened = [], []
    fetch = harvest.Fetcher(get=lambda u: opened.append(u) or web_for(pages)(u))
    ctx = harvest.Ctx(SPEC, fetch, set(), lambda m: None, lambda: 600, new_task(), search_for([google, listing, *plain]), ask_with(GOOD, asked), today=TODAY)
    got = list(harvest.tier2(ctx))
    assert [c["_source"] for c in got] == ["search"] * 4 and got[0]["_company"] == "Google"
    assert len(asked) == harvest.MAX_EXTRACT and listing not in opened
    assert {c["_company"] for c in got[1:]} == {"Acme Robotics"}


def test_tier2_searches_something_new_each_round_and_needs_no_model_to_run():
    task, ran = new_task(), []
    for _ in range(2):
        ctx = harvest.Ctx(SPEC, harvest.Fetcher(get=web_for({})), set(), lambda m: None, lambda: 600, task, search_for([], ran), None, today=TODAY)
        assert list(harvest.tier2(ctx)) == []
    assert len(ran) == len(set(ran)) == 2 * harvest.MAX_SEARCH and tasks.stats_of(task)["searches"] == 2 * harvest.MAX_SEARCH


def test_a_round_with_tier2_files_a_match_found_by_search_and_counts_it(home):
    task = new_task()
    pages = {"boards.example.com": PLAIN}
    filed, lines = run(task, home, stages=[harvest.tier2], fetch=harvest.Fetcher(get=web_for(pages)), ask=ask_with(GOOD),
                       search=search_for(["https://boards.example.com/job/9-firmware-intern"]))
    assert filed["_company"] == "Acme Robotics" and task["items"] == ["Acme Robotics Firmware Intern"]
    assert tasks.stats_of(task)["searches"] == harvest.MAX_SEARCH


# ---------------------------------------------------------------- step 6: tier 3 (rendered pages)
def js_ctx(urls, render, ask=None, left=600, seen=()):
    return harvest.Ctx(SPEC, harvest.Fetcher(get=web_for({})), set(seen), lambda m: None, lambda: left, new_task(), None, ask, render, TODAY, list(urls))


def test_tier3_renders_js_pages_and_asks_the_model_only_for_promising_ones():
    texts = {"https://a.example/job/1": harvest.html_to_text(PLAIN), "https://a.example/job/2": None,
             "https://a.example/job/3": "A long page about nothing in particular. " * 30}
    asked = []
    ctx = js_ctx(texts, texts.get, ask_with(GOOD, asked))
    got = list(harvest.tier3(ctx))
    assert [(c["_source"], c["_company"]) for c in got] == [("rendered", "Acme Robotics")] and len(asked) == 1
    assert tasks.stats_of(ctx.task)["pages"] == 3


def test_tier3_caps_the_model_calls_and_pages():
    urls = [f"https://a.example/job/{i}" for i in range(9)]
    asked, rendered = [], []
    ctx = js_ctx(urls, lambda u: rendered.append(u) or harvest.html_to_text(PLAIN), ask_with(GOOD, asked))
    assert len(list(harvest.tier3(ctx))) == harvest.MAX_EXTRACT_JS and len(rendered) == harvest.MAX_RENDER


def test_tier3_does_nothing_when_little_time_is_left_or_a_page_is_already_judged():
    rendered = []
    assert list(harvest.tier3(js_ctx(["https://a.example/job/1"], lambda u: rendered.append(u), ask_with(GOOD), left=10))) == []
    assert list(harvest.tier3(js_ctx(["https://a.example/job/1"], lambda u: rendered.append(u), ask_with(GOOD), seen={"a.example/job/1"}))) == []
    assert rendered == []


def test_a_js_only_page_goes_from_tier2_to_tier3(home):
    task = new_task()
    shell = "<html><head><title>Jobs</title></head><body><div id='app'></div><script>boot()</script></body></html>"
    url = "https://spa.example.com/job/77-firmware-intern"
    filed, lines = run(task, home, stages=[harvest.tier2, harvest.tier3], fetch=harvest.Fetcher(get=web_for({"spa.example.com": shell})),
                       ask=ask_with(GOOD), search=search_for([url]), render=lambda u: harvest.html_to_text(PLAIN))
    assert filed["_source"] == "rendered" and filed["_url"] == url


# ---------------------------------------------------------------- step 7: wired into tasks.run_one
class WireAgent:
    """What run_one needs from an agent on the harvest path (the model is never driven, only handed to the form-filler)."""
    messages = []
    llm = type("L", (), {"waited": 0.0})()
    toolbox = type("T", (), {})()
    journal = None


def wire(monkeypatch, only=None, page_text=None):
    """No network: tier 1 serves the fixtures, searches find nothing, and the final check opens the Google fixture."""
    Real = harvest.Fetcher
    monkeypatch.setattr(harvest, "Fetcher", lambda: Real(get=web(only)))
    monkeypatch.setattr(harvest, "ddgs_urls", lambda q: [])
    monkeypatch.setattr(harvest, "render_with_browser", lambda u: None)
    monkeypatch.setattr(tasks, "fetch_page", lambda url: page_text or html_to_text(fixture("talentd_google_ux.html")))


def cancel_after(task, n, slept):
    def sleep(seconds):
        slept.append(seconds)
        if len(slept) >= n:
            tasks.cancel(task["id"])
    return sleep


def test_add_flags_only_repeating_posting_hunts():
    assert tasks.add(JOB20, regular=True)["harvest"] is True
    assert "harvest" not in tasks.add(JOB20, regular=True, harvest=False)                # the explicit opt-out
    assert "harvest" not in tasks.add(JOB20)                                       # a one-off request is not a repeating hunt
    assert tasks.add("find cool github projects into an excel sheet. Details as lines: Name, Stars, Link", regular=True)["harvest"] is False
    assert tasks.add("find ONE internship above 50000 a month for the 2028 batch", regular=True)["harvest"] is False     # no sheet asked for


def test_run_one_files_a_row_with_no_agent_loop_and_rests_a_minute(home, monkeypatch):
    wire(monkeypatch)
    task, slept, lines = new_task(), [], []
    done = tasks.run_one(task, WireAgent, None, lines.append, results_dir=home / "results", sleep=cancel_after(task, 2, slept))
    assert done["status"] == "cancelled" and done["items"] == ["Google Bengaluru Hiring UX Design Intern (Summer 2027)"]
    assert slept == [30, 30] and done["messages"] == []                              # REGULAR_GAP in two cancel-aware slices
    title, rows = sheet(done, home)
    assert title == "interns" and len(rows) == 2
    s = tasks.stats_of(done)
    assert s["rounds"] == 1 and s["filed"] == 1 and len(s["per_item_s"]) == 1 and s["active_s"] > 0
    assert any("item 1 saved" in l for l in lines)


def test_run_one_after_an_empty_round_waits_the_long_rest_and_keeps_the_misses(home, monkeypatch):
    wire(monkeypatch, only=("electronic-arts-hiring-software-engineer-intern-hyderabad-50-000-month",))
    task, slept = new_task(), []
    done = tasks.run_one(task, WireAgent, None, lambda m: None, results_dir=home / "results", sleep=cancel_after(task, 3, slept))
    assert done["items"] == [] and len(slept) == 3 and set(slept) == {30}
    assert any("not above 50,000" in r["why"] for r in done["near_misses"].values())
    text = tasks.describe(len(tasks.all_tasks()))
    assert "closest postings that did not qualify" in text and "Electronic Arts" in text


def test_describe_shows_how_long_a_row_took(home, monkeypatch):
    wire(monkeypatch)
    task = new_task()
    tasks.run_one(task, WireAgent, None, lambda m: None, results_dir=home / "results", sleep=cancel_after(task, 1, []))
    assert "seconds from the start of a round to its filed row:" in tasks.describe(len(tasks.all_tasks()))


def test_a_waiting_request_makes_the_harvest_job_step_aside(home, monkeypatch):
    wire(monkeypatch)
    task = new_task()
    tasks.add("what time is it")
    lines = []
    done = tasks.run_one(task, WireAgent, None, lines.append, results_dir=home / "results", sleep=lambda s: None)
    assert done["status"] == "queued" and done["items"] == [] and any("stepping aside" in l for l in lines)


def test_a_job_made_before_harvest_existed_keeps_the_agent_loop(home, monkeypatch):
    wire(monkeypatch)
    task = tasks.add(JOB20, regular=True, harvest=False)
    ran = []

    class Agent(WireAgent):
        def run(self, prompt, hints="", **kw):
            ran.append(prompt)
            tasks.cancel(task["id"])
            return "(nothing)", []
    tasks.run_one(task, Agent, None, lambda m: None, results_dir=home / "results", sleep=lambda s: None)
    assert ran and task["items"] == [] and "near_misses" not in task
