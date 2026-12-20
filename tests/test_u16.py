"""The local engineering cases (evals/u16): each grader fails the workspace as given and passes the reference solution."""
import time

import pytest

from evals.u16.cases import CASES
from evals.u16.prepare import grade, prepare


@pytest.mark.parametrize("name", list(CASES))
def test_case_is_solvable_and_not_solved(name, tmp_path):
    started = time.monotonic()
    before = tmp_path / "before"
    before.mkdir()
    original = prepare(name, before)
    assert not all(grade(name, before, original).values())
    after = tmp_path / "after"
    after.mkdir()
    original = prepare(name, after)
    CASES[name].solve(after)
    checks = grade(name, after, original)
    assert all(checks.values()), checks
    assert time.monotonic() - started < 120


def test_the_same_seed_gives_the_same_files(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    for name in ("logs", "configs"):
        assert {k: v for k, v in prepare(name, a).items() if k != "git"} == {k: v for k, v in prepare(name, b).items() if k != "git"}


def test_the_slow_query_itself_is_not_fast_enough(tmp_path):
    original = prepare("sqlspeed", tmp_path)
    (tmp_path / "fast.sql").write_text(CASES["sqlspeed"].SLOW)
    checks = grade("sqlspeed", tmp_path, original)
    assert checks["db_untouched"] and not checks["fast_enough"]
