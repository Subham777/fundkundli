import datetime as dt
from types import SimpleNamespace

import duckdb

from pipeline import quality

D = dt.date
AS_OF, TODAY = D(2026, 12, 4), D(2026, 12, 5)


def scheme(**kw):
    base = {"structure": "Open Ended", "option": "growth", "nav": 10.0, "nav_date": AS_OF}
    return SimpleNamespace(**{**base, **kw})


def reason(s, special=False):
    return quality.exclusion_reason(s, AS_OF, TODAY, 7, special)


def test_exclusion_reasons():
    assert reason(scheme()) is None
    assert reason(scheme(structure="Close Ended")) == "not_open_ended"
    assert reason(scheme(option="income")) == "not_growth"
    assert reason(scheme(nav=None)) == "no_nav"
    assert reason(scheme(nav_date=D(2027, 1, 1))) == "future"
    # Saturday's file carries liquid funds' Sunday NAV: that is real, not a typo.
    assert reason(scheme(nav_date=D(2026, 12, 6))) is None
    assert reason(scheme(nav_date=D(2026, 11, 1))) == "stale"
    assert reason(scheme(), special=True) == "special"
    assert set(quality.REASONS) == {"not_open_ended", "not_growth", "no_nav", "future", "stale", "special"}


def test_history_profile_finds_bad_rows(tmp_path):
    p = tmp_path / "nav.parquet"
    duckdb.sql(f"""COPY (SELECT * FROM (VALUES (1, DATE '2013-01-01', 10.0), (1, DATE '2013-01-01', 10.1),
                   (1, DATE '2014-01-02', 0.0), (2, DATE '2030-01-01', 5.0)) t(code, d, nav)) TO '{p}' (FORMAT parquet)""")
    h = quality.history_profile(p, TODAY)
    assert (h["rows"], h["funds"], h["duplicates"], h["bad_nav"], h["future"]) == (4, 2, 1, 1, 1)
    assert h["by_year"] == [(2013, 2), (2014, 1), (2030, 1)]


def test_checks_pass_and_warn():
    q = {"as_of": AS_OF, "built": TODAY, "recent_navs": 100, "series": 100, "odd_returns": [],
         "universe": {"kept": 100}, "costs": {"ter": 95, "aum": 80},
         "history": {"rows": 10, "duplicates": 0, "bad_nav": 0, "future": 0}}
    checks = {c.name: c for c in quality.run_checks(q)}
    assert sum(c.ok for c in checks.values()) == len(checks) - 1
    assert not checks["Fund sizes matched"].ok
    q["built"] = AS_OF + dt.timedelta(days=9)
    assert not quality.run_checks(q)[0].ok
