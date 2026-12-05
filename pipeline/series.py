"""Clean a fund's NAV series and compute returns from it.

The browser runs the same SIP and XIRR maths (web/app.js); keep the two in step.
"""
from __future__ import annotations

import datetime as dt
from bisect import bisect_right
from dataclasses import dataclass, field

SPIKE = 1.4                   # one-day jump of 40%+ that reverses the next day is a data-entry error
# ETFs split units often and by any factor; other funds only change face value by round factors (e.g. ₹1000 -> ₹10).
# A real crash can look like a 2-for-1 split, so small factors are trusted for ETFs only.
ETF_SPLIT_FACTORS = (2, 3, 4, 5, 10, 20, 25, 50, 100)
ETF_SPLIT_TOLERANCE = 0.06    # within 6% of 1/k is a k-for-1 split: an ETF can move 3-4% on the split day itself
FUND_SPLIT_FACTORS = (10, 100, 1000)
FUND_SPLIT_TOLERANCE = 0.005
MAX_GAP_DAYS = 7              # a return needs a NAV within a week of its start date


@dataclass
class CleanReport:
    spikes_removed: int = 0
    spike_dates: list[dt.date] = field(default_factory=list)
    splits_adjusted: list[tuple[dt.date, int]] = field(default_factory=list)
    consolidations_adjusted: list[tuple[dt.date, int]] = field(default_factory=list)


def clean_series(dates: list[dt.date], navs: list[float], *, etf: bool = False
                 ) -> tuple[list[dt.date], list[float], CleanReport]:
    """Drop one-day spikes and back-adjust unit splits and consolidations. Input must be sorted by date."""
    factors, tolerance = (ETF_SPLIT_FACTORS, ETF_SPLIT_TOLERANCE) if etf else (FUND_SPLIT_FACTORS, FUND_SPLIT_TOLERANCE)
    report = CleanReport()
    d, v = list(dates), list(navs)

    # 1. One-day spikes: up (or down) by 40%+ and straight back the next day.
    keep = [True] * len(v)
    for i in range(1, len(v) - 1):
        up, back = v[i] / v[i - 1], v[i + 1] / v[i]
        jumped = (up > SPIKE and back < 1 / SPIKE) or (up < 1 / SPIKE and back > SPIKE)
        if jumped and abs(v[i + 1] / v[i - 1] - 1) < 0.1:
            keep[i] = False
            report.spikes_removed += 1
            report.spike_dates.append(d[i])
    d = [x for x, k in zip(d, keep) if k]
    v = [x for x, k in zip(v, keep) if k]

    # 2. Unit splits: NAV drops to ~1/k overnight and stays there. Scale earlier NAVs down by k
    #    so returns measure the investment, not the unit count.
    #    Consolidations are the mirror image (a face value raised, e.g. ₹100 -> ₹1000): NAV jumps to ~k times
    #    and stays there, so earlier NAVs are scaled up by k.
    for i in range(len(v) - 1, 0, -1):
        ratio = v[i] / v[i - 1]
        if 0.6 <= ratio <= 1 / 0.6 or (d[i] - d[i - 1]).days > MAX_GAP_DAYS:  # across a data gap, a jump may be real
            continue
        for k in factors:
            if ratio < 1 and abs(ratio * k - 1) <= tolerance:
                for j in range(i):
                    v[j] /= k
                report.splits_adjusted.append((d[i], k))
                break
            if ratio > 1 and abs(ratio / k - 1) <= tolerance:
                for j in range(i):
                    v[j] *= k
                report.consolidations_adjusted.append((d[i], k))
                break
    return d, v, report


def nav_on_or_before(dates: list[dt.date], navs: list[float], day: dt.date) -> tuple[dt.date, float] | None:
    i = bisect_right(dates, day) - 1
    if i < 0:
        return None
    return dates[i], navs[i]


def add_years(day: dt.date, years: int) -> dt.date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 Feb
        return day.replace(year=day.year + years, day=28)


def trailing_return(dates: list[dt.date], navs: list[float], years: int) -> float | None:
    """Compound annual growth rate over the last `years` years, or None if history is too short."""
    if not dates:
        return None
    end_date, end_nav = dates[-1], navs[-1]
    start = add_years(end_date, -years)
    hit = nav_on_or_before(dates, navs, start)
    if hit is None or (start - hit[0]).days > MAX_GAP_DAYS:
        return None
    return (end_nav / hit[1]) ** (1 / years) - 1


def xirr(flows: list[tuple[dt.date, float]], *, lo: float = -0.99, hi: float = 10.0) -> float | None:
    """Annualised rate r where sum(amount / (1+r)^(years since first flow)) == 0. Bisection: slow but sure."""
    if not flows or not any(a > 0 for _, a in flows) or not any(a < 0 for _, a in flows):
        return None
    t0 = flows[0][0]
    if (flows[-1][0] - t0).days < 1:
        return None  # no time has passed: any rate fits

    def npv(r: float) -> float:
        return sum(a / (1 + r) ** ((d - t0).days / 365.0) for d, a in flows)

    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7:
            break
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


@dataclass
class SipResult:
    invested: float
    value: float
    units: float
    installments: int
    xirr: float | None


def sip(dates: list[dt.date], navs: list[float], monthly: float, start: dt.date, end: dt.date | None = None,
        day_of_month: int | None = None) -> SipResult:
    """Invest `monthly` on the same day each month from `start`; buy at the first NAV on or after that day.

    An instalment with no NAV within a week of its date (a gap in the data) is skipped, not bought late."""
    end = end or dates[-1]
    dom = day_of_month or start.day
    units = invested = 0.0
    flows: list[tuple[dt.date, float]] = []
    y, m = start.year, start.month
    while True:
        last_day = (dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)).day
        day = dt.date(y, m, min(dom, last_day))
        if day > end:
            break
        i = bisect_right(dates, day - dt.timedelta(days=1))  # first NAV on or after `day`
        if i < len(dates) and dates[i] <= end and (dates[i] - day).days <= MAX_GAP_DAYS:
            units += monthly / navs[i]
            invested += monthly
            flows.append((dates[i], -monthly))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    end_hit = nav_on_or_before(dates, navs, end)
    value = units * end_hit[1] if end_hit else 0.0
    if flows and end_hit:
        flows.append((end_hit[0], value))
    return SipResult(invested, value, units, sum(1 for _, a in flows if a < 0), xirr(flows))
