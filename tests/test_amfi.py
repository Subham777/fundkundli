import datetime as dt

from pipeline import amfi
from pipeline.build import Fund, encode_series, inr, pair_plans, select_universe, slugify

SAMPLE = """Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\r
 \r
Open Ended Schemes(Equity Schemes - ELSS- Tax Saver Fund)\r
 \r
Axis Mutual Fund\r
 \r
1001;INF000A01;-;Axis ELSS Tax Saver Fund;Direct Plan;Growth Option;100.5;03-Dec-2026\r
1002;INF000A02;-;Axis ELSS Tax Saver Fund;Regular Plan;Growth Option;90.25;03-Dec-2026\r
1003;INF000A03;INF000A04;Axis ELSS Tax Saver Fund;Direct Plan;IDCW Option;20.1;03-Dec-2026\r
1004;INF000A05;-;Axis ELSS Tax Saver Fund;Direct Plan;Unclaimed Redemption Plan Growth;10.0;03-Dec-2026\r
1005;INF000A06;-;Axis Old Fund;Direct Plan;Growth Option;10.0;02-Jul-2018\r
Open Ended Schemes(Other Scheme - Other  ETFs)\r
Kotak Mahindra Mutual Fund\r
2001;INF000B01;-;Kotak Nifty 50 ETF;;;250.0;03-Dec-2026\r
Close Ended Schemes(Income)\r
HDFC Mutual Fund\r
3001;INF000C01;-;HDFC FMP 1133D;Regular Plan;Growth;12.0;03-Dec-2026\r
"""


def test_parse_latest_fields():
    s = {x.code: x for x in amfi.parse_latest(SAMPLE)}
    assert len(s) == 7
    d = s[1001]
    assert (d.amc, d.structure, d.asset_class, d.category) == ("Axis Mutual Fund", "Open Ended", "Equity", "ELSS (Tax Saver)")
    assert (d.plan, d.option, d.nav, d.nav_date) == ("Direct", "growth", 100.5, dt.date(2026, 12, 3))
    assert s[1003].option == "income"
    etf = s[2001]
    assert (etf.asset_class, etf.category, etf.plan, etf.option) == ("ETF", "Other ETF", None, "growth")
    assert s[3001].structure == "Close Ended"


def test_universe_and_pairs():
    funds = select_universe(amfi.parse_latest(SAMPLE))
    # IDCW, unclaimed-redemption, stale (2018) and close-ended schemes are left out.
    assert sorted(funds) == [1001, 1002, 2001]
    assert pair_plans(funds) == 1
    assert funds[1001].pair == 1002 and funds[1002].pair == 1001 and funds[2001].pair is None


def test_ambiguous_pairs_left_unpaired():
    text = SAMPLE.replace("1002;INF000A02;-;Axis ELSS Tax Saver Fund;Regular Plan;Growth Option;90.25;03-Dec-2026",
                          "1002;INF000A02;-;Axis ELSS Tax Saver Fund;Regular Plan;Growth Option;90.25;03-Dec-2026\r\n"
                          "1006;INF000A07;-;Axis ELSS Tax Saver Fund;Regular Plan;Growth Option;91.0;03-Dec-2026")
    funds = select_universe(amfi.parse_latest(text))
    assert pair_plans(funds) == 0


def test_category_spellings_merge():
    assert amfi.normalize_category("Equity Scheme - ELSS") == ("Equity", "ELSS (Tax Saver)")
    assert amfi.normalize_category("Equity Schemes - Thematic Fund") == ("Equity", "Sectoral/Thematic")
    assert amfi.normalize_category("Hybrid Schemes - Balanced Advantage Fund/ Dynamic Asset Allocation") == \
        ("Hybrid", "Balanced Advantage")
    assert amfi.normalize_category("Index Funds - Equity Funds") == ("Index Fund", "Equity Index Fund")


def test_encode_series_roundtrip():
    dates = [dt.date(2024, 1, 1), dt.date(2024, 1, 2), dt.date(2024, 1, 5)]
    navs = [10.1234, 10.2, 9.9999]
    e = encode_series(dates, navs)
    day, v, out = dt.date.fromisoformat(e["s"]), 0, []
    for dd, dv in zip(e["d"], e["v"]):
        day += dt.timedelta(days=dd)
        v += dv
        out.append((day, v / e["k"]))
    assert out == list(zip(dates, navs))


def test_helpers():
    assert inr(12345678) == "₹1,23,45,678" and inr(999) == "₹999" and inr(100000) == "₹1,00,000"
    assert inr(-148158) == "-₹1,48,158" and inr(-0.4) == "₹0"
    assert slugify("Axis ELSS Tax Saver Fund - Direct Growth") == "axis-elss-tax-saver-fund-direct-growth"
    assert Fund  # imported for type use in other tests


def test_tidy_case():
    assert amfi.tidy_case("SBI SMALL CAP FUND") == "SBI Small Cap Fund"
    assert amfi.tidy_case("BANK OF INDIA LARGE & MID CAP FUND") == "Bank Of India Large & Mid Cap Fund"
    assert amfi.tidy_case("HDFC NIFTY PRIVATE BANK ETF") == "HDFC Nifty Private Bank ETF"
    assert amfi.tidy_case("Parag Parikh Flexi Cap Fund") == "Parag Parikh Flexi Cap Fund"  # mixed case untouched


def test_bare_name_with_reinvest_isin_is_idcw():
    # AMFI lists some IDCW plans under the bare fund name; the reinvestment ISIN gives them away
    assert amfi.infer_option("", "Motilal Oswal Liquid Fund", reinvest_isin=True) == "income"
    assert amfi.infer_option("", "Motilal Oswal Liquid Fund") == "growth"            # single-option scheme
    assert amfi.infer_option("", "Axis Liquid Fund - Direct Growth", reinvest_isin=True) == "growth"


def test_discontinued_plan_left_out():
    # UTI's legacy "Discontinued Growth" options share the live plan's name: they must not appear as a second fund.
    text = SAMPLE.replace("1005;INF000A06;", "1007;INF000A08;-;Axis ELSS Tax Saver Fund;Regular Plan;Discontinued Growth;"
                          "80.0;03-Dec-2026\r\n1005;INF000A06;")
    funds = select_universe(amfi.parse_latest(text))
    assert sorted(funds) == [1001, 1002, 2001]
    assert pair_plans(funds) == 1 and funds[1002].pair == 1001


def test_history_names_expose_hidden_plans():
    # NAVAll.txt gives only the bare name for these; the history report's full NAV Name tells the truth.
    daily = SAMPLE + (
        "Open Ended Schemes(Debt Scheme - Liquid Fund)\r\nMotilal Oswal Mutual Fund\r\n"
        "4001;-;-;Motilal Oswal Liquid Fund;;;10.0;03-Dec-2026\r\n"
        "4002;INF000D02;INF000D03;HDFC Gilt Fund;Regular Plan;Growth Option;12.1;03-Dec-2026\r\n"
        "4003;INF000D04;-;PGIM India Arbitrage Fund;;;21.4;03-Dec-2026\r\n"
        "4004;INF000D05;-;Axis Children's Fund;Direct Plan;Growth Option;31.6;03-Dec-2026\r\n"
        "4005;INF000D06;-;ICICI Dividend Yield Equity Fund;Direct Plan;Growth;50.0;03-Dec-2026\r\n")
    history = (
        "Scheme Code;NAV Name;Plan;Option;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Date\n"
        "4001;Motilal Oswal Liquid Fund - Unclaimed Redemption - Greater than 3 years;;;;;10.0;02-Dec-2026\n"
        "4002;HDFC Gilt Fund - IDCW Plan;Regular Plan;Growth Option;INF000D02;INF000D03;12.0;02-Dec-2026\n"
        "4003;PGIM India Arbitrage Fund - Direct Plan - Growth;;;INF000D04;;21.3;02-Dec-2026\n"
        "4004;Axis Children's Fund - Lock in - Direct Growth;Direct Plan;Growth Option;INF000D05;;31.5;02-Dec-2026\n"
        "4005;ICICI Dividend Yield Equity Fund - Direct Plan - Growth;Direct Plan;Growth;INF000D06;;49.9;02-Dec-2026\n")
    schemes = amfi.parse_latest(daily)
    assert amfi.apply_history_names(schemes, amfi.parse_history_names(history)) == 4
    funds = select_universe(schemes)
    assert 4001 not in funds and 4002 not in funds              # unclaimed and IDCW plans left out
    assert funds[4003].s.plan == "Direct"
    assert funds[4004].s.name == "Axis Children's Fund (Lock-in)"
    assert funds[4005].s.option == "growth"                     # "Dividend Yield" is a strategy, not a payout


def test_history_names_hide_legacy_plans():
    daily = ("Open Ended Schemes(Debt Scheme - Liquid Fund)\r\nInvesco Mutual Fund\r\n"
             "5001;INF000E01;-;Invesco India Liquid Fund;Regular Plan;Growth;3917.7;03-Dec-2026\r\n"
             "5002;INF000E02;-;Invesco India Liquid Fund;Regular Plan;Growth;3444.8;03-Dec-2026\r\n"
             "5003;INF000E03;-;Invesco India Liquid Fund;Direct Plan;Growth;3500.0;03-Dec-2026\r\n"
             "5004;INF000E04;-;SBI Gilt Fund;Regular Plan;Growth;60.0;03-Dec-2026\r\n"
             "5005;INF000E05;-;ABSL Global Excellence FoF;Regular Plan;Growth;30.0;03-Dec-2026\r\n"
             "5006;INF000E06;-;ABSL Global Excellence FoF;Direct Plan;Growth;32.0;03-Dec-2026\r\n")
    history = ("5001;Invesco India Liquid Fund - Growth;Regular Plan;Growth;;;3917.0;02-Dec-2026\n"
               "5002;Invesco India Liquid Fund - Regular - Growth;Regular Plan;Growth;;;3444.0;02-Dec-2026\n"
               "5003;Invesco India Liquid Fund - Direct Plan - Growth;Direct Plan;Growth;;;3499.0;02-Dec-2026\n"
               "5004;SBI GILT FUND - GROWTH - PF (Regular) Option;Regular Plan;Growth;;;59.0;02-Dec-2026\n"
               "5005;ABSL Global Excellence FoF - Retail Plan - Regular Plan - Growth;;;;;29.9;02-Dec-2026\n"
               "5006;ABSL Global Excellence FoF - Retail Plan - Direct Plan - Growth;;;;;31.9;02-Dec-2026\n")
    schemes = amfi.parse_latest(daily)
    amfi.apply_history_names(schemes, amfi.parse_history_names(history))
    funds = select_universe(schemes)
    assert sorted(funds) == [5002, 5003, 5005, 5006]     # unlabelled pre-2013 plan and PF option left out
