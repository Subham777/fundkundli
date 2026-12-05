from types import SimpleNamespace

import duckdb

from pipeline import warehouse


def test_summarize_counts_models_and_tests():
    results = {"elapsed_time": 3.2, "results": [
        {"unique_id": "model.fundkundli.stg_nav", "status": "success"},
        {"unique_id": "model.fundkundli.fct_fund_returns", "status": "error"},
        {"unique_id": "test.fundkundli.assert_nav_positive", "status": "pass"},
        {"unique_id": "test.fundkundli.unique_dim_fund_code.abc123", "status": "fail"},
    ]}
    s = warehouse.summarize(results)
    assert (s["models"], s["tests"], s["passed"]) == (1, 2, 1)
    assert s["failed"] == ["fct_fund_returns", "unique_dim_fund_code"]


def test_write_inputs(tmp_path):
    f = SimpleNamespace(
        s=SimpleNamespace(code=1, amc="ABC", asset_class="Equity", category="Flexi Cap Fund", plan="Direct"),
        name="ABC Flexi Cap", cat_slug="equity-flexi-cap-fund", pair=2, slug="abc-1", ter=0.006, aum=100.0,
        start=None, returns={1: 0.1, 3: None, 5: None, 10: None},
        cleaned={"spike_dates": ["2020-01-02"], "splits": [("2021-03-01", 10)], "consolidations": []})
    warehouse.write_inputs({1: f}, tmp_path)
    adj = duckdb.sql(f"SELECT kind, factor FROM '{tmp_path / 'adjustments.parquet'}' ORDER BY nav_date").fetchall()
    assert adj == [("spike", None), ("split", 10)]
    assert duckdb.sql(f"SELECT name, py_return_1y FROM '{tmp_path / 'funds.parquet'}'").fetchall() == [("ABC Flexi Cap", 0.1)]
