"""Parse AMFI's NAVAll.txt and tidy the fields we rely on.

NAVAll.txt is a semicolon-separated file interleaved with header lines:

    Open Ended Schemes(Equity Scheme - Large Cap Fund)      <- category header
    Axis Mutual Fund                                        <- fund house (AMC) header
    120465;INF846K01EW2;-;Axis Large Cap Fund;Direct Plan;Growth Option;61.23;03-Dec-2026

Plan and option columns are sometimes blank, in which case the scheme name or
option text is the only hint. Category names exist in two parallel spellings
(old "Equity Scheme - X" and new "Equity Schemes - X"); we merge only spellings
that clearly mean the same category and keep AMFI's wording otherwise.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

_CATEGORY_RE = re.compile(r"^(Open Ended|Close Ended|Interval Fund)\s+Schemes?\s*\((.*)\)\s*$", re.IGNORECASE)

# Group (left of " - ") -> asset class shown to users.
_ASSET_CLASS = [
    (re.compile(r"^equity", re.IGNORECASE), "Equity"),
    (re.compile(r"^(debt|income)", re.IGNORECASE), "Debt"),
    (re.compile(r"^hybrid", re.IGNORECASE), "Hybrid"),
    (re.compile(r"^index", re.IGNORECASE), "Index Fund"),
    (re.compile(r"^exchange traded", re.IGNORECASE), "ETF"),
    (re.compile(r"(fund of funds|fof)", re.IGNORECASE), "Fund of Funds"),
    (re.compile(r"^(solution|children|life cycle)", re.IGNORECASE), "Solution Oriented"),
]

# Sub-category spellings that mean the same thing -> one canonical name.
_CATEGORY_ALIASES = [
    (re.compile(r"^elss", re.IGNORECASE), "ELSS (Tax Saver)"),
    (re.compile(r"^sectoral", re.IGNORECASE), "Sectoral/Thematic"),
    (re.compile(r"^thematic", re.IGNORECASE), "Sectoral/Thematic"),
    (re.compile(r"^banking and psu", re.IGNORECASE), "Banking and PSU"),
    (re.compile(r"^(dynamic asset allocation|balanced advantage)", re.IGNORECASE), "Balanced Advantage"),
    (re.compile(r"^equity savings", re.IGNORECASE), "Equity Savings"),
    (re.compile(r"^multi asset allocation", re.IGNORECASE), "Multi Asset Allocation"),
    (re.compile(r"^children", re.IGNORECASE), "Children's Fund"),
    (re.compile(r"^(fof overseas|fund of funds investing overseas)", re.IGNORECASE), "FoF Overseas"),
    (re.compile(r"^(fof domestic|fund of funds scheme \(domestic\))", re.IGNORECASE), "FoF Domestic"),
    (re.compile(r"other\s+etfs?$", re.IGNORECASE), "Other ETF"),
    (re.compile(r"^equity funds$", re.IGNORECASE), "Equity Index Fund"),
    (re.compile(r"^debt funds$", re.IGNORECASE), "Debt Index Fund"),
    (re.compile(r"^hybrid fund$", re.IGNORECASE), "Hybrid Index Fund"),
    (re.compile(r"^index funds$", re.IGNORECASE), "Index Fund"),
]

# Share classes that are not open to new investors; hidden from the site. "Discontinued" marks legacy
# options (UTI keeps several) that would otherwise appear as a second fund with the same name.
SPECIAL_CLASS = re.compile(r"unclaimed|provident fund|segregated|institutional|\bretail\b|bonus|discontinued", re.IGNORECASE)

_INCOME_WORDS = re.compile(r"idcw|dividend|bonus|payout|re-?investment|income distribution", re.IGNORECASE)
_GROWTH_WORD = re.compile(r"growth|cumulative", re.IGNORECASE)
_DIRECT_WORD = re.compile(r"\bdirect\b", re.IGNORECASE)
_REGULAR_WORD = re.compile(r"\bregular\b", re.IGNORECASE)
_SPACES = re.compile(r"\s+")


@dataclass
class Scheme:
    code: int
    name: str            # scheme name without plan/option, e.g. "Axis Large Cap Fund"
    amc: str
    structure: str       # "Open Ended", "Close Ended" or "Interval Fund"
    asset_class: str
    category: str
    plan: str | None     # "Direct", "Regular" or None (single-plan schemes such as most ETFs)
    option: str          # "growth" or "income" (IDCW/dividend/bonus)
    option_label: str
    isin: str | None
    nav: float | None
    nav_date: dt.date | None
    extra: dict = field(default_factory=dict)


def parse_amfi_date(s: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(s.strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


_KEEP_UPPER = {"SBI", "HDFC", "ICICI", "UTI", "LIC", "DSP", "IDFC", "HSBC", "PGIM", "ITI", "JM", "BOI", "ETF", "ETFS",
               "ELSS", "PSU", "ESG", "BSE", "NSE", "US", "FOF", "IT", "MNC", "IDCW", "AMC", "CPSE", "WOC", "NJ", "SIP",
               "MF", "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII"}


def tidy_case(name: str) -> str:
    """'SBI SMALL CAP FUND' -> 'SBI Small Cap Fund'. Names already in mixed case are left alone."""
    letters = [c for c in name if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.9:
        return name

    def word(w: str) -> str:
        if re.sub(r"[^A-Za-z]", "", w).upper() in _KEEP_UPPER:
            return w.upper()
        return "-".join(part[:1].upper() + part[1:].lower() for part in w.split("-"))

    return " ".join(word(w) for w in name.split(" "))


def clean(s: str) -> str:
    return _SPACES.sub(" ", s.replace("’", "'")).strip()


def normalize_category(header_inner: str) -> tuple[str, str]:
    """'Equity Schemes - ELSS- Tax Saver Fund' -> ('Equity', 'ELSS (Tax Saver)')."""
    inner = clean(header_inner)
    group, _, sub = inner.partition(" - ")
    group, sub = group.strip(" *"), (sub or group).strip(" *")
    asset = next((label for rx, label in _ASSET_CLASS if rx.search(group)), "Other")
    if asset == "Other" and re.search(r"\betfs?\b", sub, re.IGNORECASE):
        asset = "ETF"
    if asset == "Other" and re.search(r"index fund", sub, re.IGNORECASE):
        asset = "Index Fund"
    if asset == "Other" and re.search(r"fof", sub, re.IGNORECASE):
        asset = "Fund of Funds"
    category = next((label for rx, label in _CATEGORY_ALIASES if rx.search(sub)), sub)
    return asset, category


def infer_plan(plan_col: str, option_col: str, name: str) -> str | None:
    for text in (plan_col, option_col, name):
        if _DIRECT_WORD.search(text):
            return "Direct"
        if _REGULAR_WORD.search(text):
            return "Regular"
    return None


def infer_option(option_col: str, name: str, reinvest_isin: bool = False) -> str:
    """'growth' when the NAV includes all returns, 'income' when payouts are taken out of it."""
    text = option_col or name
    if _INCOME_WORDS.search(text):
        return "income"
    if _GROWTH_WORD.search(text):
        return "growth"
    if not option_col:
        # No option word anywhere. AMFI lists some IDCW plans under the bare fund name; they give themselves
        # away with a dividend-reinvestment ISIN (the file's third column), which growth plans don't have.
        # Otherwise it is a single-option scheme (ETFs, many index funds).
        return "income" if reinvest_isin else "growth"
    return "income"


def parse_latest(text: str) -> list[Scheme]:
    schemes: list[Scheme] = []
    structure, asset, category, amc = "", "Other", "", ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ";" not in line:
            m = _CATEGORY_RE.match(line)
            if m:
                structure = " ".join(w.capitalize() for w in m.group(1).split())
                structure = "Interval Fund" if structure.startswith("Interval") else structure
                asset, category = normalize_category(m.group(2))
            else:
                amc = clean(line)
            continue
        parts = line.split(";")
        if len(parts) != 8 or not parts[0].strip().isdigit():
            continue  # column header or malformed row
        code, isin1, isin2, name, plan_col, option_col, nav, date = (p.strip() for p in parts)
        try:
            nav_val: float | None = float(nav)
        except ValueError:
            nav_val = None
        isin = next((i for i in (isin1, isin2) if i and i != "-"), None)
        schemes.append(Scheme(
            code=int(code),
            name=tidy_case(clean(name)),
            amc=amc,
            structure=structure,
            asset_class=asset,
            category=category,
            plan=infer_plan(plan_col, option_col, name),
            option=infer_option(option_col, name, reinvest_isin=bool(isin2) and isin2 != "-"),
            option_label=clean(option_col),
            isin=isin,
            nav=nav_val if nav_val and nav_val > 0 else None,
            nav_date=parse_amfi_date(date),
            extra={"isins": [i for i in (isin1, isin2) if i and i != "-"]},
        ))
    return schemes


def display_name(s: Scheme) -> str:
    """Name shown to users: 'Axis Large Cap Fund - Direct Growth'."""
    parts = [s.plan] if s.plan else []
    parts.append("Growth" if s.option == "growth" else (s.option_label or "IDCW"))
    return f"{s.name} - {' '.join(parts)}"


def _norm(text: str) -> str:
    text = _DIRECT_WORD.sub("", text)
    text = _REGULAR_WORD.sub("", text)
    text = re.sub(r"\b(plan|option|growth)\b", "", text, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def pair_key(s: Scheme) -> tuple[str, str, str]:
    """Direct and regular plans of the same scheme share this key."""
    return (s.amc.lower(), _norm(s.name), _norm(s.option_label))


def is_special_class(s: Scheme) -> bool:
    full = s.extra.get("full_name", "")
    if s.extra.get("retail_only"):
        full = _RETAIL.sub("", full)
    return bool(SPECIAL_CLASS.search(s.name) or SPECIAL_CLASS.search(s.option_label)
                or SPECIAL_CLASS.search(full) or s.extra.get("legacy"))


# ---------------------------------------------------------------- full names from the history report
# NAVAll.txt often gives only the bare scheme name ("Motilal Oswal Liquid Fund") with blank plan and option
# columns, so an unclaimed-redemption plan, an IDCW plan or a legacy retail plan looks like an ordinary growth
# plan. The NAV history report's "NAV Name" column keeps the full name ("... - Unclaimed Redemption - Greater
# than 3 years"), which settles it. Display names stay NAVAll's: they carry renames the history name may lag.
_HIST_INCOME = re.compile(r"idcw|dividend(?!\s+yield)|payout|re-?invest|income distribution", re.IGNORECASE)
_LOCK_IN = re.compile(r"\b(no\s+)?lock[\s-]*in\b", re.IGNORECASE)
# Closed legacy share classes that only the full name reveals: provident-fund options and "Plan B"/"Plan C".
_RETAIL = re.compile(r"\bretail\b", re.IGNORECASE)
_LEGACY = re.compile(r"\bPF\b|\bplan\s+[b-d]\b", re.IGNORECASE)


def bare_key(name: str) -> str:
    """Letters and digits only, lower case: compares names across AMFI's spellings."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def parse_history_names(text: str) -> dict[int, tuple[str, str, str]]:
    """code -> (NAV Name, plan column, option column), the last row of each code winning."""
    names: dict[int, tuple[str, str, str]] = {}
    for line in text.splitlines():
        parts = line.split(";")
        if len(parts) == 8 and parts[0].strip().isdigit():
            names[int(parts[0])] = (clean(parts[1]), clean(parts[2]), clean(parts[3]))
    return names


def apply_history_names(schemes: list[Scheme], names: dict[int, tuple[str, str, str]]) -> int:
    """Correct schemes whose NAVAll row hides what the full history name tells. Returns how many changed."""
    changed = 0
    for s in schemes:
        if s.code not in names:
            continue
        full, plan_col, option_col = names[s.code]
        before = (s.option, s.plan, s.name)
        s.extra["full_name"] = full
        if s.option == "growth" and _HIST_INCOME.search(full) and not _GROWTH_WORD.search(full):
            s.option = "income"
        if s.plan is None:
            s.plan = infer_plan(plan_col, option_col, full)
        lock = _LOCK_IN.search(full)
        if lock and not _LOCK_IN.search(s.name):
            s.name = f"{s.name} ({'No Lock-in' if lock.group(1) else 'Lock-in'})"
        if _LEGACY.search(full):
            s.extra["legacy"] = True
        changed += before != (s.option, s.plan, s.name) or bool(SPECIAL_CLASS.search(full)) or "legacy" in s.extra
    # "Retail" in a full name marks a closed legacy plan only when the scheme has other plans: some schemes (ABSL
    # Global Excellence FoF) carry it in every live plan's name.
    others = {(s.amc, s.name) for s in schemes
              if "full_name" in s.extra and s.option == "growth" and not _RETAIL.search(s.extra["full_name"])}
    for s in schemes:
        if _RETAIL.search(s.extra.get("full_name", "")) and (s.amc, s.name) not in others:
            s.extra["retail_only"] = True
    # A pre-2013 plan sits beside the current one under the same name, plan and option, its full name lacking the
    # plan word ("Invesco India Liquid Fund - Growth" next to "... - Regular - Growth"). Keep the labelled one.
    groups: dict[tuple, list[Scheme]] = {}
    for s in schemes:
        if "full_name" in s.extra and s.option == "growth":
            groups.setdefault((s.amc, s.name, s.plan, s.structure), []).append(s)
    for members in groups.values():
        labelled = [s for s in members if infer_plan("", "", s.extra["full_name"])]
        if labelled and len(labelled) < len(members):
            for s in members:
                if s not in labelled and not s.extra.get("legacy"):
                    s.extra["legacy"] = True
                    changed += 1
    return changed
