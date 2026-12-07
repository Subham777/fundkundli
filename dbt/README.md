# dbt project: Fund Kundli's SQL models

Runs on DuckDB inside the nightly build (`pipeline/warehouse.py` calls `dbt build`). Python detects corrections
(one-day spikes, unit splits and consolidations), because that needs a walk along each fund's series; dbt applies
them in SQL and builds the analytical tables.

| Layer | Models | Materialised |
|---|---|---|
| sources | `nav`, `adjustments`, `funds` (Parquet files in `data/`) | external |
| staging | `stg_nav`, `stg_adjustments`, `stg_funds` | views |
| intermediate | `int_nav_clean`: spikes dropped, splits and consolidations back-adjusted | table |
| marts | `dim_fund`, `fct_fund_returns`, `mart_category_stats`, `mart_direct_vs_regular` | tables |

Tests (27): keys (unique, not null), relationships and accepted values, plus four SQL tests in `tests/`: one NAV
per fund per day, positive NAVs, every fund has returns, and `assert_returns_reconcile_with_python`, which fails if
dbt's trailing returns and the Python pipeline's differ by more than 1e-7 for any fund.

Published nightly: docs and lineage at `/dbt/`, marts as Parquet under `/data/marts/`, test results on
`/data-quality/`.

Run it by hand after a build (which writes the Parquet inputs):

    pip install -e ".[dbt]"
    dbt build --project-dir dbt --profiles-dir dbt
