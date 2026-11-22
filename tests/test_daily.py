import datetime as dt

from assistant import daily


def test_runs_only_once_a_day():
    d = dt.date(2026, 11, 22)
    assert daily.due(d) and daily.claim("self_check", d)
    assert not daily.claim("self_check", d) and not daily.due(d)
    assert daily.claim("self_check", d + dt.timedelta(days=1))


def test_each_day_gets_new_training_cases_never_the_exam():
    from bench.stress import build_cases
    a, b = daily.todays_cases(today=dt.date(2026, 11, 22)), daily.todays_cases(today=dt.date(2026, 11, 23))
    assert len(a) == daily.CASES_PER_DAY and {c["id"] for c in a}.isdisjoint(c["id"] for c in b)
    exam = {c["prompt"].lower() for c in build_cases()}
    assert not exam & {c["prompt"].lower() for c in a}
