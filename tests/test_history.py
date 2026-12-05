from types import SimpleNamespace

import duckdb

from pipeline import build


def fund(code, nav, day):
    return SimpleNamespace(s=SimpleNamespace(code=code, nav=nav, nav_date=day))


def test_saved_history_survives_a_night_out_of_the_universe(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "HISTORY_DIR", tmp_path / "none")   # no raw history files tonight
    today = build.today_ist()
    p = tmp_path / "nav.parquet"
    duckdb.sql(f"""COPY (SELECT * FROM (VALUES (1, DATE '2015-01-01', 10.0), (1, DATE '2016-01-01', 11.0),
                   (2, DATE '2015-01-01', 20.0)) t(code, d, nav)) TO '{p}' (FORMAT parquet)""")
    # Tonight only fund 2 is in the universe (fund 1 dropped out for a night).
    loaded = build.load_history({2: fund(2, 21.0, today)}, p)
    stored = duckdb.sql(f"SELECT code, count(*) FROM '{p}' GROUP BY code ORDER BY code").fetchall()
    assert stored == [(1, 2), (2, 2)]                      # fund 1's years are still there
    assert (loaded["universe_rows"], loaded["retained_funds"], loaded["shrunk"]) == (2, 1, 0)
    # Readers see only tonight's funds.
    assert [c for c, _, _ in build.iter_series(p, [2])] == [2]
