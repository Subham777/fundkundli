"""Data quality: what each step of the nightly build kept, dropped and fixed, and the checks it ran.

The numbers feed the /data-quality/ page and data/quality.json. Everything here is measured on tonight's data;
nothing is typed in by hand.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

import duckdb

# Why a scheme in AMFI's daily file is left out, in the order the build tests them.
REASONS = {
    "not_open_ended": "Closed-ended and interval schemes",
    "not_growth": "IDCW (dividend) options: their NAV leaves out the payouts",
    "no_nav": "No NAV or no date",
    "future": "NAV dated more than {forward_days} days ahead (a typo in the file)",
    "stale": "No NAV in the last {active_days} days (wound up, merged or paused)",
    "special": "Special classes: segregated, unclaimed, institutional, retail, bonus and discontinued plans",
}

# Liquid and overnight funds declare weekend and holiday NAVs in advance: on a Saturday the file already carries
# Sunday's NAV. Dates up to this many days ahead are real; further out they are typos.
FORWARD_DAYS = 4
GAP_DAYS = 10            # a gap longer than this between two NAVs is worth flagging (holidays are shorter)
MAX_AGE_DAYS = 4         # the latest NAV may be this many days older than the build (weekend plus a holiday)
RETURN_BOUNDS = (-0.8, 2.0)   # a one-year return outside this range is almost certainly bad data


def exclusion_reason(s, as_of: dt.date, today: dt.date, active_days: int, special: bool) -> str | None:
    """The REASONS key that keeps scheme s out of the universe, or None if it is in."""
    if s.structure != "Open Ended":
        return "not_open_ended"
    if s.option != "growth":
        return "not_growth"
    if not s.nav or not s.nav_date:
        return "no_nav"
    if s.nav_date > today + dt.timedelta(days=FORWARD_DAYS):
        return "future"
    if s.nav_date < as_of - dt.timedelta(days=active_days):
        return "stale"
    if special:
        return "special"
    return None


def history_profile(parquet: Path, today: dt.date, codes: list[int] | None = None) -> dict:
    """Counts straight from the stored NAV history (only the given funds, if codes is set): size, span, and rows
    that should never be there."""
    latest_ok = today + dt.timedelta(days=FORWARD_DAYS)
    con = duckdb.connect()
    src = f"'{parquet}'"
    if codes is not None:
        con.execute("CREATE TABLE universe (code INTEGER)")
        con.executemany("INSERT INTO universe VALUES (?)", [(c,) for c in codes])
        src = f"(SELECT * FROM '{parquet}' WHERE code IN (SELECT code FROM universe))"
    rows, funds, first, last, keys, bad, future = con.execute(f"""
        SELECT count(*), count(DISTINCT code), min(d), max(d), count(DISTINCT (code, d)),
               count(*) FILTER (WHERE nav IS NULL OR nav <= 0), count(*) FILTER (WHERE d > DATE '{latest_ok.isoformat()}')
        FROM {src}""").fetchone()
    by_year = con.execute(f"SELECT year(d), count(*) FROM {src} GROUP BY 1 ORDER BY 1").fetchall()
    return {"rows": rows, "funds": funds, "first": first, "last": last, "duplicates": rows - keys,
            "bad_nav": bad, "future": future, "by_year": by_year}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def run_checks(q: dict) -> list[Check]:
    """Pass/warn checks over the collected numbers. A warning does not stop the build: the page shows it."""
    h, u, c = q["history"], q["universe"], q["costs"]
    age = (q["built"] - q["as_of"]).days
    recent = q["recent_navs"] / u["kept"] if u["kept"] else 0
    lo, hi = RETURN_BOUNDS
    odd = q["odd_returns"]
    return [
        Check("Data is fresh", age <= MAX_AGE_DAYS,
              f"Latest NAV is {age} day{'s' * (age != 1)} older than the build (limit {MAX_AGE_DAYS})."),
        Check("Almost every fund reported recently", recent >= 0.95,
              f"{q['recent_navs']:,} of {u['kept']:,} funds ({recent:.1%}) have a NAV within {MAX_AGE_DAYS} days of the "
              f"latest, {q['as_of']:%d %b %Y}. Liquid funds publish at weekends too, so the latest date can be a Saturday."),
        Check("Every fund has a history", q["series"] == u["kept"],
              f"{q['series']:,} NAV series written for {u['kept']:,} funds."),
        Check("One NAV per fund per day", h["duplicates"] == 0,
              f"{h['duplicates']:,} duplicate (fund, day) rows in {h['rows']:,}."),
        Check("No zero or negative NAVs", h["bad_nav"] == 0, f"{h['bad_nav']:,} rows with a NAV of zero or below."),
        Check("No dates in the future", h["future"] == 0, f"{h['future']:,} rows dated more than {FORWARD_DAYS} days after the build."),
        Check("One-year returns look possible", not odd,
              f"{len(odd)} fund{'s' * (len(odd) != 1)} outside {lo:.0%} to +{hi:.0%}"
              + (": " + ", ".join(odd[:5]) if odd else ".")),
        Check("Expense ratios matched", c["ter"] / u["kept"] >= 0.9 if u["kept"] else False,
              f"{c['ter']:,} of {u['kept']:,} funds ({c['ter'] / max(u['kept'], 1):.1%}); target 90%."),
        Check("Fund sizes matched", c["aum"] / u["kept"] >= 0.9 if u["kept"] else False,
              f"{c['aum']:,} of {u['kept']:,} funds ({c['aum'] / max(u['kept'], 1):.1%}); target 90%."),
    ] + continuity_checks(q) + dbt_checks(q.get("dbt"))


RETURNS_DROP = 0.97   # fewer funds with a 1-year return than this share of the previous build's is a warning


def continuity_checks(q: dict) -> list[Check]:
    """Checks against the previous build: history must never shrink, and returns must not vanish."""
    out = []
    loaded = q.get("loaded") or {}
    if loaded.get("previous_rows"):
        k = loaded.get("shrunk", 0)
        out.append(Check("No fund lost history", k == 0,
                         f"{k:,} fund{'s' * (k != 1)} hold fewer stored NAVs than after the previous build. "
                         f"{loaded.get('retained_funds', 0):,} funds outside tonight's list keep their history in "
                         "case they return."))
    prev, now = q.get("previous"), q.get("with_1y")
    if prev and prev.get("with1y") and now is not None:
        share = now / prev["with1y"]
        out.append(Check("Returns didn't vanish", share >= RETURNS_DROP,
                         f"{now:,} funds have a 1-year return, against {prev['with1y']:,} on {prev['built']} "
                         f"({share - 1:+.1%}; a fall of more than {1 - RETURNS_DROP:.0%} warns)."))
    return out


def dbt_checks(d: dict | None) -> list[Check]:
    """The dbt layer's own tests, as one check (none when dbt didn't run)."""
    if not d:
        return []
    detail = (f"{d['models']} models built; {d['passed']} of {d['tests']} dbt tests pass, including SQL returns "
              "reconciled with the Python pipeline's for every fund")
    return [Check("dbt models and tests", not d["failed"] and d["tests"] > 0,
                  detail + (f". Failed: {', '.join(d['failed'])}." if d["failed"] else "."))]


# ---------------------------------------------------------------- history across builds

HISTORY_KEEP = 400   # builds kept in the trend file, a little over a year of nightly runs


def history_record(q: dict) -> dict:
    """One build's numbers, compact enough to keep a year of them."""
    h, u, cl, c, t = q["history"], q["universe"], q["cleaning"], q["costs"], q["timing"]
    loaded = q.get("loaded") or {}
    previous = loaded.get("previous_rows") or 0
    return {"built": q["built"].isoformat(), "asOf": q["as_of"].isoformat(), "funds": u["kept"], "rows": h["rows"],
            "newRows": loaded["rows"] - previous if previous else None, "corrected": loaded.get("corrected"),
            "spikes": cl["spikes"], "splits": cl["splits"], "ter": c["ter"], "aum": c["aum"],
            "with1y": q.get("with_1y"), "passed": sum(x.ok for x in q["checks"]), "checks": len(q["checks"]),
            "failed": [x.name for x in q["checks"] if not x.ok], "seconds": round(t["total"], 1)}


def update_history(path: Path, record: dict) -> list[dict]:
    """Add tonight's record to the JSON-lines file (a rebuild on the same day replaces that day's record) and
    return the trend, oldest first."""
    rows = []
    if path.exists():
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r.get("built") != record["built"]] + [record]
    rows.sort(key=lambda r: r["built"])
    rows = rows[-HISTORY_KEEP:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
    return rows


def last_record(path: Path, before: dt.date) -> dict | None:
    """The latest saved record from a build before the given day, to compare tonight against."""
    if not path.exists():
        return None
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r.get("built", "") < before.isoformat()]
    return max(rows, key=lambda r: r["built"]) if rows else None


def alert_text(q: dict) -> str | None:
    """Body for the GitHub issue opened when a check fails, or None when every check passes."""
    failed = [x for x in q["checks"] if not x["ok"]]
    if not failed:
        return None
    head = (f"The nightly build on {q['built']} (NAVs to {q['as_of']}) published with "
            f"{len(failed)} failing data check{'s' * (len(failed) != 1)}:")
    lines = [head, ""]
    lines += [f"- **{x['name']}**: {x['detail']}" for x in failed]
    lines += ["", "The site was still deployed. Details: /data-quality/ and data/quality.json."]
    return "\n".join(lines)
