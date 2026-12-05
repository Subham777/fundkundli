import datetime as dt
from types import SimpleNamespace

import pytest

from pipeline import calculators as c
from pipeline.best import MIN_FUNDS, best_lists, plural_name


def test_sip_matches_closed_form():
    inv, val = c.sip_value(10_000, 0.12, 10)
    i = c.monthly_rate(0.12)
    assert inv == 1_200_000
    assert val == pytest.approx(10_000 * ((1 + i) ** 120 - 1) / i * (1 + i))
    assert val == pytest.approx(10_000 * c.annuity_factor(0.12, 10))


def test_zero_rate_and_step_up():
    assert c.sip_value(1000, 0, 2) == (24_000, pytest.approx(24_000))
    inv, _ = c.sip_value(1000, 0, 2, step_up=0.10)  # 12 x 1000 then 12 x 1100
    assert inv == pytest.approx(25_200)
    assert c.annuity_factor(0, 3) == 36


def test_lumpsum_monthly_and_yearly_compounding_agree():
    assert c.lumpsum_value(100_000, 0.12, 10) == pytest.approx(100_000 * (1 + c.monthly_rate(0.12)) ** 120)


def test_swp_runs_out_and_keeps_intact():
    r = c.swp(120_000, 10_000, 0, 5)
    assert r.months_lasted == 12 and r.withdrawn == pytest.approx(120_000) and r.balance == 0
    i = c.monthly_rate(0.08)
    keep = c.swp(5_000_000, 5_000_000 * i / (1 + i), 0.08, 30)
    assert keep.months_lasted is None and keep.balance == pytest.approx(5_000_000)


def test_goal_inverts_sip():
    future, need, once = c.goal(10_000_000, 0.12, 15)
    assert future == 10_000_000
    assert c.sip_value(need, 0.12, 15)[1] == pytest.approx(future)
    assert c.lumpsum_value(once, 0.12, 15) == pytest.approx(future)
    assert c.goal(100, 0.1, 10, inflation=0.06)[0] == pytest.approx(100 * 1.06 ** 10)


def test_duration_and_short_inr():
    assert c.duration(0) == "0 mo" and c.duration(13) == "1 yr 1 mo" and c.duration(24) == "2 yr"
    assert c.short_inr(5_000_000) == "₹50 L" and c.short_inr(12_500_000) == "₹1.25 Cr" and c.short_inr(999) == "₹999"


def fund(code, cat, plan, r5=None, r3=None, asset="Equity"):
    s = SimpleNamespace(code=code, asset_class=asset, category=cat, plan=plan, name=f"F{code}", amc="A",
                        nav=10.0, nav_date=dt.date(2026, 1, 1))
    return SimpleNamespace(s=s, name=f"F{code}", cat_slug=cat.lower().replace(" ", "-"), returns={5: r5, 3: r3},
                           pair=None)


def test_best_lists_rank_direct_by_5y_and_fall_back_to_3y():
    funds = {}
    for k in range(MIN_FUNDS):
        funds[k] = fund(k, "Large Cap Fund", "Direct", r5=0.10 + k / 100, r3=0.1)
    funds[99] = fund(99, "Large Cap Fund", "Regular", r5=0.5)          # regular plans never ranked
    for k in range(100, 100 + MIN_FUNDS):
        funds[k] = fund(k, "Mid Cap Fund", "Direct", r3=0.2 + k / 1000)  # too young for 5Y
    funds[200] = fund(200, "Sectoral/Thematic", "Direct", r5=0.3)        # skipped category
    lists = {b.slug: b for b in best_lists(funds)}
    assert set(lists) == {"large-cap-funds", "mid-cap-funds"}
    lc = lists["large-cap-funds"]
    assert lc.period == 5 and [f.s.code for f in lc.top] == [4, 3, 2, 1, 0]
    assert lists["mid-cap-funds"].period == 3
    assert plural_name("Banking and PSU") == "Banking and PSU Funds"
