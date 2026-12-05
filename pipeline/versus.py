"""Head-to-head pages: one fund against another in the same category, at compare/<a>-vs-<b>/.

People search "fund A vs fund B" before they invest. Each page answers it from the NAVs alone: trailing returns,
calendar-year returns, how often one beat the other over rolling 3-year periods, the worst fall, volatility and the
same SIP in both. Pairs are drawn from the funds people are most likely to weigh in each category: the schemes of the
largest fund houses and the category's top performers. Every sentence is computed; nothing is written by hand.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import math
import re
import statistics
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pipeline.fmt import slugify
from pipeline.series import MAX_GAP_DAYS, add_years

VS_CATEGORIES = (
    ("Equity", "Flexi Cap Fund"), ("Equity", "Large Cap Fund"), ("Equity", "Mid Cap Fund"),
    ("Equity", "Small Cap Fund"), ("Equity", "Large & Mid Cap Fund"), ("Equity", "Multi Cap Fund"),
    ("Equity", "ELSS (Tax Saver)"), ("Equity", "Focused Fund"), ("Equity", "Value Fund"),
    ("Hybrid", "Aggressive Hybrid Fund"), ("Hybrid", "Balanced Advantage"), ("Hybrid", "Multi Asset Allocation"),
)
# Fund houses with the most invested money, roughly in order: their schemes are the ones most often compared.
POPULAR_AMCS = ("PPFAS", "HDFC", "ICICI Prudential", "SBI", "Nippon India", "Kotak Mahindra", "Axis",
                "Mirae Asset", "Motilal Oswal", "quant", "Aditya Birla Sun Life", "UTI")
N_POPULAR, N_TOP, MAX_FUNDS = 5, 3, 7
ROLL_YEARS = 3          # rolling-return window
ROLL_SPAN = 10          # look at rolling periods ending in the last 10 years
CAL_YEARS = 10          # calendar years shown
RISK_YEARS = 5          # window for drawdown and volatility


def short_name(display: str) -> str:
    """'ICICI Prudential Large Cap Fund (erstwhile Bluechip Fund) - Direct Growth' -> 'ICICI Prudential Large Cap Fund'."""
    name = re.sub(r"\s+-\s+(Direct|Regular)?\s*Growth$", "", display)
    name = re.sub(r"\s*\(erstwhile[^)]*\)", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\bfund\b", "Fund", name)  # AMFI writes "ICICI Prudential Flexi Cap fund"
    return re.sub(r"\s+", " ", name.replace(" - ", " ").rstrip(". ")).strip()


# ---------------------------------------------------------------- statistics of one series

def nav_at(dates: list[dt.date], navs: list[float], day: dt.date) -> float | None:
    """NAV on `day`, or the last one before it within a week; None across a gap or before the series starts."""
    i = bisect_right(dates, day) - 1
    if i < 0 or (day - dates[i]).days > MAX_GAP_DAYS:
        return None
    return navs[i]


def month_ends(start: dt.date, end: dt.date) -> list[dt.date]:
    out, y, m = [], start.year, start.month
    while True:
        last = dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)
        if last > end:
            break
        if last >= start:
            out.append(last)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def calendar_returns(dates, navs, as_of: dt.date, years: int = CAL_YEARS) -> dict[int, float]:
    """Return in each complete calendar year (Dec 31 to Dec 31), plus the year to date under as_of.year."""
    out = {}
    for y in range(as_of.year - years, as_of.year + 1):
        a = nav_at(dates, navs, dt.date(y - 1, 12, 31))
        b = navs[-1] if y == as_of.year else nav_at(dates, navs, dt.date(y, 12, 31))
        if a and b:
            out[y] = b / a - 1
    return out


def rolling_returns(dates, navs, ends: list[dt.date], years: int = ROLL_YEARS) -> dict[dt.date, float]:
    out = {}
    for d in ends:
        a, b = nav_at(dates, navs, add_years(d, -years)), nav_at(dates, navs, d)
        if a and b:
            out[d] = (b / a) ** (1 / years) - 1
    return out


@dataclass
class Drawdown:
    depth: float          # negative, e.g. -0.32
    peak: dt.date
    trough: dt.date
    recovered: dt.date | None   # first day back at the old peak, None if still below it


def max_drawdown(dates, navs, since: dt.date) -> Drawdown | None:
    i0 = bisect_right(dates, since - dt.timedelta(days=1))
    if i0 >= len(dates) - 1:
        return None
    best = Drawdown(0.0, dates[i0], dates[i0], dates[i0])
    peak_i = i0
    for i in range(i0, len(navs)):
        if navs[i] > navs[peak_i]:
            peak_i = i
        dd = navs[i] / navs[peak_i] - 1
        if dd < best.depth:
            best = Drawdown(dd, dates[peak_i], dates[i], None)
    if best.depth == 0:
        return best
    level = navs[bisect_right(dates, best.peak) - 1]
    j = bisect_right(dates, best.trough)
    best.recovered = next((dates[k] for k in range(j, len(navs)) if navs[k] >= level), None)
    return best


def volatility(dates, navs, ends: list[dt.date]) -> float | None:
    """Annualised standard deviation of month-end to month-end returns."""
    pts = [nav_at(dates, navs, d) for d in ends]
    rets = [b / a - 1 for a, b in itertools.pairwise(pts) if a and b]
    if len(rets) < 24:
        return None
    return statistics.stdev(rets) * math.sqrt(12)


# ---------------------------------------------------------------- one matchup

@dataclass
class Side:
    fund: object                 # build.Fund
    name: str                    # short name
    calendar: dict[int, float]
    rolling: dict[dt.date, float]
    drawdown: Drawdown | None
    vol: float | None


@dataclass
class Versus:
    slug: str
    category: str
    cat_slug: str
    a: Side
    b: Side
    roll_dates: list[dt.date] = field(default_factory=list)   # rolling periods both funds have

    @property
    def a_roll_wins(self) -> int:
        return sum(self.a.rolling[d] > self.b.rolling[d] for d in self.roll_dates)

    @property
    def years(self) -> list[int]:
        return sorted(set(self.a.calendar) & set(self.b.calendar))


def make_versus(fa, fb, series: Callable[[int], tuple[list, list]], as_of: dt.date) -> Versus:
    na, nb = short_name(fa.name), short_name(fb.name)
    if slugify(nb) < slugify(na):
        fa, fb, na, nb = fb, fa, nb, na
    ends = month_ends(add_years(as_of, -ROLL_SPAN), as_of)
    risk_from = add_years(as_of, -RISK_YEARS)
    risk_ends = [d for d in ends if d >= risk_from]
    sides = []
    for f, n in ((fa, na), (fb, nb)):
        dates, navs = series(f.s.code)
        sides.append(Side(f, n, calendar_returns(dates, navs, as_of), rolling_returns(dates, navs, ends),
                          max_drawdown(dates, navs, max(risk_from, dates[0])), volatility(dates, navs, risk_ends)))
    a, b = sides
    common = sorted(set(a.rolling) & set(b.rolling))
    return Versus(f"{slugify(na)}-vs-{slugify(nb)}", fa.s.category, fa.cat_slug, a, b, common)


# ---------------------------------------------------------------- which pairs

def pick_funds(funds: dict) -> dict[str, list]:
    """Per category: the schemes of the biggest fund houses, then the best 3-year performers, up to MAX_FUNDS.
    Only direct (or single) growth plans with at least 3 years of history."""
    out = {}
    for asset, cat in VS_CATEGORIES:
        pool = [f for f in funds.values() if f.s.asset_class == asset and f.s.category == cat
                and f.s.plan != "Regular" and f.returns.get(3) is not None]
        if len(pool) < 2:
            continue
        chosen = []
        for amc in POPULAR_AMCS:
            hit = sorted((f for f in pool if f.s.amc.lower().startswith(amc.lower())), key=lambda f: f.name)
            if hit and hit[0] not in chosen:
                chosen.append(hit[0])
            if len(chosen) >= N_POPULAR:
                break
        tops = sorted(pool, key=lambda f: (-(f.returns.get(5) or -9), -f.returns[3], f.name))[:N_TOP]
        chosen += [f for f in tops if f not in chosen]
        chosen = chosen[:MAX_FUNDS]
        out[pool[0].cat_slug] = chosen
    return out


def build_versus(funds: dict, as_of: dt.date, series: Callable[[int], tuple[list, list]]) -> list[Versus]:
    out, seen = [], set()
    for chosen in pick_funds(funds).values():
        for fa, fb in itertools.combinations(chosen, 2):
            v = make_versus(fa, fb, series, as_of)
            if v.slug not in seen:
                seen.add(v.slug)
                out.append(v)
    return out


def nav_file_reader(nav_dir: Path) -> Callable[[int], tuple[list, list]]:
    """Read back the cleaned series the build wrote to data/nav/<code>.json (see build.encode_series)."""
    def read(code: int) -> tuple[list, list]:
        j = json.loads((nav_dir / f"{code}.json").read_text())
        d, v, dates, navs = dt.date.fromisoformat(j["s"]), 0, [], []
        for dd, dv in zip(j["d"], j["v"]):
            d += dt.timedelta(days=dd)
            v += dv
            dates.append(d)
            navs.append(v / j["k"])
        return dates, navs
    return read
