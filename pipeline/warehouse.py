"""The dbt layer: hand tonight's data to the dbt project in dbt/, run it, and publish what it produced.

Python detects the corrections (spikes, splits, consolidations: pipeline.series), because that needs a walk along
each fund's series. dbt applies them in SQL and builds the analytical models on top, with tests, including one that
reconciles dbt's returns against the Python pipeline's for every fund.

    data/nav.parquet          NAV history as stored (built by pipeline.build.load_history)
    data/adjustments.parquet  one row per correction:  code, nav_date, kind (spike/split/consolidation), factor
    data/funds.parquet        one row per fund: details, costs and the Python pipeline's returns
      -> dbt build  -> data/warehouse.duckdb, docs at /dbt/, small marts as Parquet under /data/marts/

dbt is optional: if it isn't installed the site builds without this layer. Set DBT to the dbt executable to choose one.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "dbt"
MARTS = ("dim_fund", "fct_fund_returns", "mart_category_stats", "mart_direct_vs_regular")


def write_inputs(funds: dict, data_dir: Path) -> None:
    """The two small tables dbt needs besides the NAV history."""
    adjustments, rows = [], []
    for f in funds.values():
        c = f.cleaned or {}
        adjustments += [(f.s.code, d, "spike", None) for d in c.get("spike_dates", [])]
        adjustments += [(f.s.code, d, "split", k) for d, k in c.get("splits", [])]
        adjustments += [(f.s.code, d, "consolidation", k) for d, k in c.get("consolidations", [])]
        rows.append((f.s.code, f.name, f.s.amc, f.s.asset_class, f.s.category, f.cat_slug, f.s.plan, f.pair, f.slug,
                     f.ter, f.aum, f.start, *(f.returns.get(y) for y in (1, 3, 5, 10))))
    con = duckdb.connect()
    con.execute("CREATE TABLE adjustments (code INTEGER, nav_date DATE, kind VARCHAR, factor INTEGER)")
    if adjustments:
        con.executemany("INSERT INTO adjustments VALUES (?, ?, ?, ?)", adjustments)
    con.execute("""CREATE TABLE funds (code INTEGER, name VARCHAR, amc VARCHAR, asset_class VARCHAR, category VARCHAR,
        category_slug VARCHAR, plan VARCHAR, pair_code INTEGER, slug VARCHAR, ter DOUBLE, aum_crore DOUBLE,
        first_nav_date DATE, py_return_1y DOUBLE, py_return_3y DOUBLE, py_return_5y DOUBLE, py_return_10y DOUBLE)""")
    con.executemany("INSERT INTO funds VALUES (" + ", ".join("?" * 16) + ")", rows)
    for table in ("adjustments", "funds"):
        con.execute(f"COPY {table} TO '{data_dir / (table + '.parquet')}' (FORMAT parquet)")


def summarize(run_results: dict) -> dict:
    """Counts from dbt's target/run_results.json: models built, tests passed, and what failed."""
    models = tests = passed = 0
    failed = []
    for r in run_results.get("results", []):
        kind = r["unique_id"].split(".")[0]
        if kind == "model":
            models += r["status"] == "success"
            if r["status"] != "success":
                failed.append(r["unique_id"].split(".")[-1])
        elif kind == "test":
            tests += 1
            passed += r["status"] == "pass"
            if r["status"] != "pass":
                failed.append(r["unique_id"].split(".")[2])
    return {"models": models, "tests": tests, "passed": passed, "failed": failed,
            "seconds": round(run_results.get("elapsed_time", 0), 1)}


def run(funds: dict, data_dir: Path, dist: Path) -> dict | None:
    """Run dbt and publish its docs and marts. Returns summarize()'s counts, or None if dbt isn't available."""
    dbt = os.environ.get("DBT") or shutil.which("dbt")
    if not dbt:
        print("dbt: not installed, skipped")
        return None
    write_inputs(funds, data_dir)
    args = ["--project-dir", str(PROJECT), "--profiles-dir", str(PROJECT)]
    results = PROJECT / "target" / "run_results.json"
    results.unlink(missing_ok=True)   # never read last night's results
    t0 = time.time()
    build = subprocess.run([dbt, "build", *args], check=False, cwd=ROOT, capture_output=True, text=True)
    if not results.exists():
        print(build.stdout[-3000:], build.stderr[-2000:])
        raise RuntimeError("dbt build produced no run_results.json")
    summary = summarize(json.loads(results.read_text()))
    summary["seconds"] = round(time.time() - t0, 1)   # dbt's own elapsed_time covers only part of the run
    if build.returncode:
        print(build.stdout[-3000:])
    docs = subprocess.run([dbt, "docs", "generate", "--static", *args], check=False, cwd=ROOT, capture_output=True, text=True)
    if docs.returncode == 0 and (PROJECT / "target" / "static_index.html").exists():
        (dist / "dbt").mkdir(parents=True, exist_ok=True)
        shutil.copy(PROJECT / "target" / "static_index.html", dist / "dbt" / "index.html")
    con = duckdb.connect(str(data_dir / "warehouse.duckdb"), read_only=True)
    (dist / "data" / "marts").mkdir(parents=True, exist_ok=True)
    summary["marts"] = {}
    for mart in MARTS:
        try:
            summary["marts"][mart] = con.execute(f"SELECT count(*) FROM main.{mart}").fetchone()[0]
            con.execute(f"COPY (SELECT * FROM main.{mart}) TO '{dist / 'data' / 'marts' / (mart + '.parquet')}' (FORMAT parquet)")
        except duckdb.Error as e:   # a model that failed to build: the test summary already says so
            print(f"dbt: could not export {mart}: {e}")
    return summary
