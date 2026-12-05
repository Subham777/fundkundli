"""'Best funds' pages: the top funds of each category by trailing return, rebuilt every night.

Ranking is deliberately simple and stated on the page: direct and single-plan growth options with enough history,
sorted by 5-year return (3-year where too few funds are 5 years old). Every sentence is generated from the numbers,
so the text never contradicts the table. Categories that mix unlike funds (sectoral/thematic, index funds tracking
different indices, ETFs, funds of funds) are not ranked against each other.
"""
from __future__ import annotations

import re
import statistics
from collections import defaultdict
from dataclasses import dataclass

from pipeline.fmt import slugify

RANKED_ASSETS = ("Equity", "Hybrid", "Debt", "Solution Oriented")
SKIP_CATEGORIES = {"Sectoral/Thematic"}
MIN_FUNDS = 5
TOP_N = 10


@dataclass
class BestList:
    slug: str           # e.g. "large-cap-funds", served at best/<slug>/
    name: str           # e.g. "Large Cap Funds"
    asset: str
    category: str
    cat_slug: str
    period: int         # years the ranking uses
    pool: list          # every eligible fund, best first
    universe: int       # direct and single-plan funds in the category, including those too young to rank

    @property
    def top(self) -> list:
        return self.pool[:TOP_N]

    def median(self, years: int) -> float | None:
        xs = [f.returns[years] for f in self.pool if f.returns.get(years) is not None]
        return statistics.median(xs) if len(xs) >= 3 else None


def plural_name(category: str) -> str:
    """'Large Cap Fund' -> 'Large Cap Funds'; 'Banking and PSU' -> 'Banking and PSU Funds'."""
    return re.sub(r"\s+Funds?$", "", category) + " Funds"


def best_lists(funds: dict) -> list[BestList]:
    groups: dict[str, list] = defaultdict(list)
    for f in funds.values():
        if f.s.asset_class in RANKED_ASSETS and f.s.category not in SKIP_CATEGORIES and f.s.plan != "Regular":
            groups[f.cat_slug].append(f)
    out, seen = [], set()
    for cat_slug, members in groups.items():
        period = next((y for y in (5, 3) if sum(f.returns.get(y) is not None for f in members) >= MIN_FUNDS), None)
        if period is None:
            continue
        pool = sorted((f for f in members if f.returns.get(period) is not None),
                      key=lambda f: (-f.returns[period], -(f.returns.get(3) or -9), f.name))
        s = members[0].s
        name = plural_name(s.category)
        slug = slugify(name.replace("'", ""))
        if slug in seen:  # same category name under two asset classes
            slug = slugify(f"{s.asset_class} {name}")
        seen.add(slug)
        out.append(BestList(slug, name, s.asset_class, s.category, cat_slug, period, pool, len(members)))
    order = {a: i for i, a in enumerate(RANKED_ASSETS)}
    return sorted(out, key=lambda b: (order[b.asset], -len(b.pool), b.name))
