import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "data"))

import train_cases as T  # noqa: E402
from bench import stress as S  # noqa: E402


def test_training_cases_never_repeat_a_stress_prompt():
    bench = {c["prompt"].lower() for c in S.build_cases()}
    assert not bench & {c["prompt"].lower() for c in T.build_train_cases()}


def test_no_shared_names():
    for mine, theirs in [(T.SONGS, S.SONGS), (T.PEOPLE, S.PEOPLE), (T.PRODUCTS, S.PRODUCTS), (T.TOPICS, S.TOPICS),
                         ([f[0] for f in T.FUNCS], [f[0] for f in S.FUNCS]), ([s[0] for s in T.SITES], [s[0] for s in S.SITES])]:
        assert not {m.lower() for m in mine} & {t.lower() for t in theirs}


def test_every_case_has_checks_and_unique_ids():
    cs = T.build_train_cases()
    assert all(c["checks"] for c in cs)
    assert len({c["id"] for c in cs}) == len(cs)
