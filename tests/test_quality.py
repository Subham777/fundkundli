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


def test_history_file_keeps_one_record_per_day(tmp_path):
    path = tmp_path / "quality-history.jsonl"
    quality.update_history(path, {"built": "2026-12-05", "funds": 3735})
    quality.update_history(path, {"built": "2026-12-04", "funds": 3947})
    rows = quality.update_history(path, {"built": "2026-12-05", "funds": 3949})   # same-day rebuild replaces
    assert [(r["built"], r["funds"]) for r in rows] == [("2026-12-04", 3947), ("2026-12-05", 3949)]
    assert len(path.read_text().splitlines()) == 2


def test_history_record_and_alert():
    q = {"built": TODAY, "as_of": AS_OF, "universe": {"kept": 100}, "costs": {"ter": 99, "aum": 98},
         "history": {"rows": 1000}, "cleaning": {"spikes": 1, "splits": 2}, "timing": {"total": 9.87},
         "loaded": {"rows": 1010, "previous_rows": 1000, "corrected": 3},   # history (tonight's funds) is smaller
         "checks": [quality.Check("A", True, "fine"), quality.Check("B", False, "3 bad rows.")]}
    r = quality.history_record(q)
    assert (r["newRows"], r["corrected"], r["passed"], r["failed"], r["seconds"]) == (10, 3, 1, ["B"], 9.9)
    as_json = {"built": "2026-12-05", "as_of": "2026-12-04",
               "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in q["checks"]]}
    text = quality.alert_text(as_json)
    assert "1 failing data check:" in text and "- **B**: 3 bad rows." in text
    as_json["checks"][1]["ok"] = True
    assert quality.alert_text(as_json) is None


def test_continuity_checks():
    q = {"loaded": {"previous_rows": 100, "shrunk": 214, "retained_funds": 0},
         "previous": {"built": "2026-12-04", "with1y": 3495}, "with_1y": 3299}
    lost, vanished = quality.continuity_checks(q)
    assert not lost.ok and "214 funds hold fewer" in lost.detail
    assert not vanished.ok and "-5.6%" in vanished.detail
    q = {"loaded": {"previous_rows": 100, "shrunk": 0}, "previous": {"built": "2026-12-04", "with1y": 3495}, "with_1y": 3490}
    assert all(c.ok for c in quality.continuity_checks(q))
    assert quality.continuity_checks({"loaded": {}}) == []     # first build: nothing to compare


def test_last_record_skips_today(tmp_path):
    path = tmp_path / "h.jsonl"
    path.write_text('{"built": "2026-12-03"}\n{"built": "2026-12-04"}\n{"built": "2026-12-05"}\n')
    assert quality.last_record(path, D(2026, 12, 5))["built"] == "2026-12-04"
    assert quality.last_record(tmp_path / "missing.jsonl", D(2026, 12, 5)) is None
