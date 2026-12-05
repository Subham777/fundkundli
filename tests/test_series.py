import datetime as dt

import pytest

from pipeline.series import clean_series, sip, trailing_return, xirr

D = dt.date


def daily(start: dt.date, navs: list[float]) -> tuple[list[dt.date], list[float]]:
    return [start + dt.timedelta(days=i) for i in range(len(navs))], navs


def test_spike_removed():
    d, v = daily(D(2024, 1, 1), [10, 10.1, 101, 10.2, 10.3])
    _d2, v2, rep = clean_series(d, v)
    assert v2 == [10, 10.1, 10.2, 10.3]
    assert rep.spikes_removed == 1


def test_real_crash_kept():
    # A 45% fall that does not bounce back is real (e.g. a sector crash), not an error.
    d, v = daily(D(2020, 3, 1), [100, 55, 54, 56])
    _, v2, rep = clean_series(d, v)
    assert v2 == [100, 55, 54, 56] and rep.spikes_removed == 0 and not rep.splits_adjusted


def test_split_back_adjusted():
    d, v = daily(D(2024, 1, 1), [500.0, 510.0, 51.5, 52.0])  # 10-for-1 split on day 3
    _, v2, rep = clean_series(d, v, etf=True)
    assert v2 == pytest.approx([50.0, 51.0, 51.5, 52.0])
    assert rep.splits_adjusted == [(D(2024, 1, 3), 10)]


def test_face_value_change_in_fund():
    d, v = daily(D(2022, 11, 25), [2411.1586, 2411.5787, 24.1242, 24.1273])  # liquid fund: ₹1000 -> ₹10 face value
    _, v2, rep = clean_series(d, v)
    assert rep.splits_adjusted == [(D(2022, 11, 27), 100)] and v2[0] == pytest.approx(24.111586)


def test_halving_in_non_etf_is_a_real_loss():
    # A credit fund writing off a bond can halve overnight; that must not be "adjusted" away.
    d, v = daily(D(2020, 4, 22), [7.3375, 7.3408, 3.6542, 3.6497])
    _, v2, rep = clean_series(d, v)
    assert v2 == [7.3375, 7.3408, 3.6542, 3.6497] and not rep.splits_adjusted
    _, _, rep_etf = clean_series(d, v, etf=True)
    assert rep_etf.splits_adjusted  # an ETF with the same jump is a 2-for-1 split


def test_etf_split_on_a_volatile_day():
    # Groww Silver ETF, 6 Feb 2026: a 10-for-1 split on a day silver itself fell ~4% (ratio 0.0962, not 0.1).
    d, v = daily(D(2026, 2, 4), [245.0, 244.6, 23.52, 23.6])
    _, v2, rep = clean_series(d, v, etf=True)
    assert rep.splits_adjusted == [(D(2026, 2, 6), 10)]
    assert v2[1] == pytest.approx(24.46)


def test_no_split_across_data_gap():
    d = [D(2014, 1, 1), D(2014, 1, 2), D(2020, 1, 1), D(2020, 1, 2)]
    _, v2, rep = clean_series(d, [100.0, 101.0, 50.0, 50.5], etf=True)
    assert v2 == [100.0, 101.0, 50.0, 50.5] and not rep.splits_adjusted


def test_trailing_return_cagr():
    d = [D(2021, 12, 3), D(2024, 12, 3)]
    v = [100.0, 133.1]
    assert trailing_return(d, v, 3) == pytest.approx(0.10)
    assert trailing_return(d, v, 5) is None  # not enough history


def test_trailing_return_needs_nearby_start():
    d = [D(2021, 10, 1), D(2024, 12, 3)]  # nearest start NAV is two months off
    assert trailing_return(d, [100.0, 130.0], 3) is None


def test_xirr_simple():
    assert xirr([(D(2020, 1, 1), -1000), (D(2021, 1, 1), 1100)]) == pytest.approx(0.0997, abs=1e-3)


def test_sip_flat_nav():
    d = [D(2024, 1, 1) + dt.timedelta(days=i) for i in range(366)]
    r = sip(d, [10.0] * len(d), 1000, D(2024, 1, 5))
    assert r.installments == 12
    assert r.invested == 12000 and r.value == pytest.approx(12000)
    assert r.xirr == pytest.approx(0, abs=1e-6)


def test_sip_buys_next_nav_after_holiday():
    d = [D(2024, 1, 1), D(2024, 1, 8), D(2024, 2, 1)]  # no NAV on 5 Jan: buys on 8 Jan
    r = sip(d, [10.0, 20.0, 40.0], 1000, D(2024, 1, 5), end=D(2024, 2, 1))
    assert r.installments == 1 and r.units == pytest.approx(50)
    assert r.value == pytest.approx(2000)


def test_sip_skips_months_with_no_nav_nearby():
    d = [D(2020, 1, 1), D(2024, 1, 1)]  # four-year gap in the data
    r = sip(d, [10.0, 20.0], 1000, D(2020, 1, 1), end=D(2024, 1, 1))
    assert r.installments == 2  # Jan 2020 and Jan 2024 only; nothing bought late at the 2024 NAV


def test_consolidation_forward_adjusted():
    # 10-to-1 consolidation (face value ₹100 -> ₹1000) on day 3: the NAV jumps tenfold and stays there
    d, v = daily(D(2022, 8, 15), [116.40, 116.42, 1164.4, 1164.6])
    _, v2, rep = clean_series(d, v)
    assert rep.consolidations_adjusted == [(D(2022, 8, 17), 10)] and not rep.splits_adjusted
    assert v2[0] == pytest.approx(1164.0) and v2[2] == 1164.4


def test_real_rally_is_not_a_consolidation():
    d, v = daily(D(2024, 1, 1), [10.0, 10.1, 20.3, 20.4])   # doubled, not 10x: left alone
    _, v2, rep = clean_series(d, v)
    assert v2 == [10.0, 10.1, 20.3, 20.4] and not rep.consolidations_adjusted
