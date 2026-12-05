import datetime as dt
from types import SimpleNamespace

import pytest

from pipeline import versus as vs


def daily(start: dt.date, end: dt.date, nav_of):
    dates, navs, d = [], [], start
    while d <= end:
        if d.weekday() < 5:
            dates.append(d)
            navs.append(nav_of(d))
        d += dt.timedelta(days=1)
    return dates, navs


def test_short_name():
    assert vs.short_name("ICICI Prudential Large Cap Fund (erstwhile Bluechip Fund) - Direct Growth") == \
        "ICICI Prudential Large Cap Fund"
    assert vs.short_name("UTI - Flexi Cap Fund. - Direct Growth") == "UTI Flexi Cap Fund"
    assert vs.short_name("ICICI Prudential Flexi Cap fund - Direct Growth") == "ICICI Prudential Flexi Cap Fund"
    assert vs.short_name("Quant Small Cap Fund - Growth") == "Quant Small Cap Fund"


def test_calendar_returns_and_ytd():
    # NAV 100 through 2023, 110 through 2024, 121 in 2025 so far.
    dates, navs = daily(dt.date(2022, 12, 1), dt.date(2025, 3, 3),
                        lambda d: {2022: 100, 2023: 100, 2024: 110}.get(d.year, 121))
    out = vs.calendar_returns(dates, navs, dt.date(2025, 3, 3), years=5)
    assert set(out) == {2023, 2024, 2025}   # 2022 has no NAV at the end of 2021
    assert out[2023] == pytest.approx(0.0)
    assert out[2024] == pytest.approx(0.10)
    assert out[2025] == pytest.approx(0.10)


def test_rolling_returns_need_both_ends():
    dates, navs = daily(dt.date(2020, 1, 1), dt.date(2024, 6, 30), lambda d: 100 * 1.1 ** ((d - dt.date(2020, 1, 1)).days / 365.25))
    ends = vs.month_ends(dt.date(2022, 1, 1), dt.date(2024, 6, 30))
    out = vs.rolling_returns(dates, navs, ends, years=3)
    assert min(out) >= dt.date(2023, 1, 31)  # earlier ends have no NAV three years back
    assert all(r == pytest.approx(0.1, abs=0.002) for r in out.values())


def test_max_drawdown_and_recovery():
    def nav(d):
        if d < dt.date(2023, 3, 1):
            return 100
        if d < dt.date(2023, 6, 1):
            return 70
        return 100 if d < dt.date(2023, 9, 1) else 105
    dates, navs = daily(dt.date(2023, 1, 2), dt.date(2023, 12, 29), nav)
    dd = vs.max_drawdown(dates, navs, dt.date(2023, 1, 1))
    assert dd.depth == pytest.approx(-0.30)
    assert dd.trough == dt.date(2023, 3, 1)
    assert dd.recovered == dt.date(2023, 6, 1)


def test_max_drawdown_not_recovered():
    dates, navs = daily(dt.date(2023, 1, 2), dt.date(2023, 6, 30), lambda d: 100 if d.month < 3 else 80)
    assert vs.max_drawdown(dates, navs, dt.date(2023, 1, 1)).recovered is None


def test_volatility_needs_two_years():
    dates, navs = daily(dt.date(2023, 1, 2), dt.date(2023, 12, 29), lambda d: 100 + d.month)
    assert vs.volatility(dates, navs, vs.month_ends(dt.date(2023, 1, 1), dt.date(2023, 12, 31))) is None


def fund(code, amc, cat="Flexi Cap Fund", r3=0.1, r5=0.1, plan="Direct"):
    s = SimpleNamespace(code=code, amc=amc, asset_class="Equity", category=cat, plan=plan)
    return SimpleNamespace(s=s, name=f"{amc.split()[0]} {cat} - Direct Growth", cat_slug="flexi",
                           returns={3: r3, 5: r5})


def test_pick_funds_popular_then_top_performers():
    funds = {1: fund(1, "PPFAS Mutual Fund", r5=0.12), 2: fund(2, "HDFC Mutual Fund", r5=0.18),
             3: fund(3, "Tiny Mutual Fund", r5=0.20), 4: fund(4, "Other Mutual Fund", r5=0.05),
             5: fund(5, "SBI Mutual Fund", r3=None), 6: fund(6, "HDFC Mutual Fund", plan="Regular")}
    chosen = vs.pick_funds(funds)["flexi"]
    codes = [f.s.code for f in chosen]
    assert codes[:2] == [1, 2]          # popular fund houses first, in POPULAR_AMCS order
    assert 3 in codes                    # a top performer from a small house
    assert 5 not in codes and 6 not in codes   # under 3 years of history; regular plan
