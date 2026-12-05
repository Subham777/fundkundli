"""Capital gains: tax rules for the current financial year, and which rules apply to each fund.

The calculator itself runs in the browser (web/static/gains.js), on the visitor's own CAS. This module gives it two
things: RULES (passed to the page) and a tax class per fund (in data/funds.json):

  E  equity-oriented: at least 65% in Indian equity (equity, ELSS, index funds and ETFs on Indian shares,
     arbitrage, aggressive hybrid, equity savings; balanced advantage usually). Long-term after 12 months.
  D  "specified" fund: more than 65% in debt and money-market instruments. Bought on or after 1 Apr 2023: every
     gain is added to income and taxed at the slab rate. Bought earlier: long-term after 24 months.
  O  everything else (gold and silver, international, multi-asset, most funds of funds): long-term after 24 months,
     taxed at 12.5% with no exemption; short-term at the slab rate.

A trailing "?" marks a guess from the category and name (fund mandates vary); the page lets the visitor change it.

Sources checked Dec 2026: Finance (No. 2) Act 2024 rates (effective 23 Jul 2024), unchanged by the 2025 and 2026
budgets; the specified-fund definition as amended from FY 2025-26 (section 50AA; s. 76 of the Income-tax Act 2025).
REVIEW THESE EVERY BUDGET.
"""
from __future__ import annotations

import datetime as dt
import re

RULES = {
    "eqStRate": 0.20,          # equity short-term (held 12 months or less)
    "eqLtRate": 0.125,         # equity long-term, above the yearly exemption
    "eqLtMonths": 12,
    "exemption": 125_000,      # yearly, shared by all listed shares and equity funds
    "otherLtRate": 0.125,      # non-equity long-term, no indexation, no exemption
    "otherLtMonths": 24,
    "debtCutoff": "2023-04-01",   # specified funds bought on/after this: always slab rate
    "grandfather": "2018-01-31",  # equity bought on or before: cost is at least the NAV on this day
    "elssLockMonths": 36,
    "cess": 0.04,
    "reviewed": "2026-12",
}

_DEBT = re.compile(r"\b(debt|bond|gilt|g-?sec|sdl|ibx|liquid|money market|overnight|treasury|t-?bill|1d rate|"
                   r"target maturity|aaa|corporate|income generation|conservative|savings plan|hybrid-debt|"
                   r"debt plan|constant maturity)\b", re.IGNORECASE)
_INTL = re.compile(r"\b(international|global|world|overseas|us|u\.s\.|nasdaq|s&p 500|nyse|fang\+?|china|japan|"
                   r"taiwan|hang seng|emerging markets?|europe|asia)\b", re.IGNORECASE)
_METAL = re.compile(r"\b(gold|silver|precious)\b", re.IGNORECASE)
_EQUITY_HYBRID = {"Arbitrage Fund": "E", "Aggressive Hybrid Fund": "E", "Equity Savings": "E",
                  "Balanced Advantage": "E?", "Dynamic Asset Allocation": "E?", "Conservative Hybrid Fund": "D",
                  "Multi Asset Allocation": "O?", "Balanced Hybrid Fund": "O?"}


def _passive(name: str) -> str:
    """Index funds and ETFs: what the name says they track."""
    if _METAL.search(name):
        return "O"
    if _DEBT.search(name):
        return "D"
    if _INTL.search(name):
        return "O"
    return "E"


def tax_class(asset: str, category: str, name: str) -> str:
    if asset == "Equity":
        return "O" if _INTL.search(name) else "E"
    if asset == "Debt":
        return "D"
    if asset == "Hybrid":
        return _EQUITY_HYBRID.get(category, "O?")
    if asset in ("Index Fund", "ETF"):
        if category in ("Debt Index Fund", "Debt ETF"):
            return "D"
        if category in ("Gold ETF", "Silver ETF", "ETFs investing overseas"):
            return "O"
        if category in ("Hybrid Index Fund", "Hybrid ETF"):
            return "O?"
        return _passive(name)
    if asset == "Fund of Funds":
        if category == "FoF Overseas" or _INTL.search(name) or _METAL.search(name):
            return "O"
        if "arbitrage" in name.lower() or "multi" in name.lower():
            return "O?"
        if _DEBT.search(name):
            return "D?"
        # A fund of funds that keeps 90%+ in Indian equity ETFs counts as equity-oriented.
        return "E?" if "etf" in name.lower() else "O?"
    if asset == "Solution Oriented":
        return "D?" if _DEBT.search(name) else "E?"
    return "O?"


def financial_year(day: dt.date) -> tuple[dt.date, dt.date]:
    start = dt.date(day.year if day.month >= 4 else day.year - 1, 4, 1)
    return start, dt.date(start.year + 1, 3, 31)


def fy_label(day: dt.date) -> str:
    s, e = financial_year(day)
    return f"{s.year}-{str(e.year)[2:]}"
