import datetime as dt

import pytest

from pipeline.gains import financial_year, fy_label, tax_class


@pytest.mark.parametrize(("asset", "category", "name", "want"), [
    ("Equity", "Flexi Cap Fund", "Parag Parikh Flexi Cap Fund - Direct Growth", "E"),
    ("Equity", "ELSS (Tax Saver)", "Axis ELSS Tax Saver Fund - Direct Growth", "E"),
    ("Equity", "Sectoral/Thematic", "ICICI Prudential US Bluechip Equity Fund - Direct Growth", "O"),
    ("Debt", "Liquid Fund", "HDFC Liquid Fund - Direct Growth", "D"),
    ("Hybrid", "Arbitrage Fund", "Kotak Arbitrage Fund - Direct Growth", "E"),
    ("Hybrid", "Balanced Advantage", "HDFC Balanced Advantage Fund - Direct Growth", "E?"),
    ("Hybrid", "Conservative Hybrid Fund", "SBI Conservative Hybrid Fund - Direct Growth", "D"),
    ("Hybrid", "Multi Asset Allocation", "ICICI Prudential Multi-Asset Fund - Direct Growth", "O?"),
    ("Index Fund", "Index Fund", "UTI Nifty 50 Index Fund - Direct Growth", "E"),
    ("Index Fund", "Index Fund", "HDFC Nifty G-Sec Jun 2027 Index Fund - Direct Growth", "D"),
    ("Index Fund", "Index Fund", "Motilal Oswal S&P 500 Index Fund - Direct Growth", "O"),
    ("ETF", "Gold ETF", "Nippon India ETF Gold BeES", "O"),
    ("ETF", "Other ETF", "BHARAT Bond ETF - April 2033 - Growth", "D"),
    ("ETF", "Other ETF", "Nippon India ETF Nifty 50 BeES - Direct Growth", "E"),
    ("Fund of Funds", "FoF Overseas", "Franklin India Feeder - Franklin U S Opportunities Fund", "O"),
    ("Fund of Funds", "FoF Domestic", "HDFC Gold ETF Fund of Fund - Direct Growth", "O"),
    ("Fund of Funds", "FoF Domestic", "Mirae Asset Nifty India Manufacturing ETF Fund of Fund - Direct Growth", "E?"),
    ("Fund of Funds", "FoF Domestic", "Nippon India Income Plus Arbitrage Omni Fund of Fund - Direct Growth", "O?"),
    ("Solution Oriented", "Retirement Fund", "HDFC Retirement Fund - Hybrid-Debt Plan - Direct Growth", "D?"),
    ("Solution Oriented", "Retirement Fund", "SBI Retirement Benefit Fund - Aggressive Plan - Direct Growth", "E?"),
])
def test_tax_class(asset, category, name, want):
    assert tax_class(asset, category, name) == want


def test_financial_year():
    assert financial_year(dt.date(2026, 12, 5)) == (dt.date(2026, 4, 1), dt.date(2027, 3, 31))
    assert financial_year(dt.date(2027, 3, 31)) == (dt.date(2026, 4, 1), dt.date(2027, 3, 31))
    assert fy_label(dt.date(2027, 4, 1)) == "2027-28"
