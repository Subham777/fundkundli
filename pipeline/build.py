"""Build the static site from downloaded AMFI files.

    raw NAVAll.txt + history chunks
      -> universe: active open-ended growth plans
      -> DuckDB: load ~5 GB of history, keep universe codes, de-duplicate -> data/nav.parquet
      -> per fund: clean (spikes, splits), trailing returns, 5-year SIP
      -> category ranks, direct/regular pairs
      -> dist/: data/funds.json, data/nav/<code>.json, a pre-rendered page per fund and category

Usage:  python -m pipeline.build [--base /] [--site-url https://example.com]
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import shutil
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from pipeline import amfi
from pipeline.fetch import DATA_DIR, HISTORY_DIR, RAW_DIR
from pipeline.series import add_years, clean_series, sip, trailing_return

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DIST = ROOT / "dist"
SITE_NAME = "Fund Kundli"
ACTIVE_DAYS = 7
NAV_SCALE = 10_000
PERIODS = (1, 3, 5, 10)
SIP_MONTHLY, SIP_YEARS = 10_000, 5


@dataclass
class Fund:
    s: amfi.Scheme
    slug: str
    cat_slug: str
    pair: int | None = None
    start: dt.date | None = None
    returns: dict[int, float | None] = field(default_factory=dict)
    ranks: dict[int, tuple[int, int]] = field(default_factory=dict)
    sip5: float | None = None
    sip5_invested: float | None = None
    cleaned: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return amfi.display_name(self.s)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ---------------------------------------------------------------- universe and pairs

def today_ist() -> dt.date:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).date()


def select_universe(schemes: list[amfi.Scheme]) -> dict[int, Fund]:
    # AMFI's file occasionally carries a NAV dated in the future (a typo); those rows are ignored.
    today = today_ist()
    dated = [s.nav_date for s in schemes if s.nav_date and s.nav_date <= today]
    as_of = max(dated)
    funds: dict[int, Fund] = {}
    for s in schemes:
        if (s.structure != "Open Ended" or s.option != "growth" or not s.nav or not s.nav_date
                or not as_of - dt.timedelta(days=ACTIVE_DAYS) <= s.nav_date <= as_of or amfi.is_special_class(s)):
            continue
        cat_slug = slugify(f"{s.asset_class} {s.category}")
        funds[s.code] = Fund(s=s, slug=f"{slugify(amfi.display_name(s))}-{s.code}", cat_slug=cat_slug)
    return funds


def pair_plans(funds: dict[int, Fund]) -> int:
    groups: dict[tuple, list[Fund]] = defaultdict(list)
    for f in funds.values():
        if f.s.plan:
            groups[amfi.pair_key(f.s)].append(f)
    n = 0
    for members in groups.values():
        direct = [f for f in members if f.s.plan == "Direct"]
        regular = [f for f in members if f.s.plan == "Regular"]
        if len(direct) == 1 and len(regular) == 1:  # ambiguous groups are left unpaired, never guessed
            direct[0].pair, regular[0].pair = regular[0].s.code, direct[0].s.code
            n += 1
    return n


# ---------------------------------------------------------------- history

def load_history(funds: dict[int, Fund], parquet: Path) -> int:
    con = duckdb.connect()
    con.execute("CREATE TABLE universe (code INTEGER)")
    con.executemany("INSERT INTO universe VALUES (?)", [(c,) for c in funds])
    con.execute("CREATE TABLE latest (code INTEGER, nav DOUBLE, d DATE)")
    con.executemany("INSERT INTO latest VALUES (?, ?, ?)",
                    [(c, f.s.nav, f.s.nav_date) for c, f in funds.items()])
    cols = "{" + ",".join(f"'c{i}':'VARCHAR'" for i in range(8)) + "}"
    files = sorted(str(p) for p in HISTORY_DIR.glob("*.txt.gz"))
    history = "SELECT NULL::INTEGER code, NULL::DOUBLE nav, NULL::DATE d WHERE false"
    if files:
        history = f"""
            SELECT TRY_CAST(c0 AS INTEGER) AS code, TRY_CAST(c6 AS DOUBLE) AS nav,
                   TRY_STRPTIME(c7, '%d-%b-%Y')::DATE AS d
            FROM read_csv({files!r}, delim=';', header=false, null_padding=true, ignore_errors=true,
                          quote='', escape='', columns={cols}, auto_detect=false)"""
    # The previous build's output is an input too, so a daily run only needs the last few weeks of raw history.
    previous = "SELECT NULL::INTEGER code, NULL::DOUBLE nav, NULL::DATE d WHERE false"
    if parquet.exists():
        previous = f"SELECT code, nav, d FROM '{parquet}'"
    parquet.parent.mkdir(parents=True, exist_ok=True)
    tmp = parquet.with_suffix(".tmp.parquet")
    con.execute(f"""
        COPY (
            SELECT code, d, arg_max(nav, src) AS nav FROM (   -- newest source wins for each (code, day)
                SELECT code, nav, d, src FROM (
                    SELECT code, nav, d, 0 AS src FROM ({previous}) p
                    UNION ALL
                    SELECT code, nav, d, 1 AS src FROM ({history}) h
                )
                WHERE code IN (SELECT code FROM universe) AND nav > 0 AND d IS NOT NULL
                  AND d <= DATE '{today_ist().isoformat()}'
                UNION ALL
                SELECT code, nav, d, 2 AS src FROM latest
            )
            GROUP BY code, d
            ORDER BY code, d
        ) TO '{tmp}' (FORMAT parquet, COMPRESSION zstd)""")
    tmp.replace(parquet)
    return con.execute(f"SELECT count(*) FROM '{parquet}'").fetchone()[0]


def iter_series(parquet: Path):
    con = duckdb.connect()
    cur = con.execute(f"SELECT code, d, nav FROM '{parquet}' ORDER BY code, d")
    code, dates, navs = None, [], []
    while rows := cur.fetchmany(200_000):
        for c, d, v in rows:
            if c != code:
                if code is not None:
                    yield code, dates, navs
                code, dates, navs = c, [], []
            dates.append(d)
            navs.append(v)
    if code is not None:
        yield code, dates, navs


def encode_series(dates: list[dt.date], navs: list[float]) -> dict:
    """Delta-encode: day gaps and NAV changes in 1/10000ths. ~5x smaller than plain JSON."""
    out_d, out_v, prev_d, prev_v = [], [], dates[0], 0
    for d, v in zip(dates, navs):
        iv = round(v * NAV_SCALE)
        out_d.append((d - prev_d).days)
        out_v.append(iv - prev_v)
        prev_d, prev_v = d, iv
    return {"s": dates[0].isoformat(), "k": NAV_SCALE, "d": out_d, "v": out_v}


def analyse(funds: dict[int, Fund], parquet: Path, nav_dir: Path, as_of: dt.date) -> dict:
    nav_dir.mkdir(parents=True, exist_ok=True)
    stats = {"spikes": 0, "splits": 0, "funds": 0}
    sip_start = add_years(as_of, -SIP_YEARS)
    for code, dates, navs in iter_series(parquet):
        f = funds[code]
        dates, navs, rep = clean_series(dates, navs, etf=f.s.asset_class == "ETF" or "ETF" in f.s.category)
        stats["spikes"] += rep.spikes_removed
        stats["splits"] += len(rep.splits_adjusted)
        stats["funds"] += 1
        f.cleaned = {"spikes": rep.spikes_removed, "splits": [(d.isoformat(), k) for d, k in rep.splits_adjusted]}
        f.start = dates[0]
        f.returns = {y: trailing_return(dates, navs, y) for y in PERIODS}
        if dates[0] <= sip_start + dt.timedelta(days=MAX_SIP_GAP):
            r = sip(dates, navs, SIP_MONTHLY, sip_start, end=as_of)
            if r.installments >= SIP_YEARS * 12:  # only quote it when every month could be bought
                f.sip5, f.sip5_invested = r.value, r.invested
        (nav_dir / f"{code}.json").write_text(json.dumps(encode_series(dates, navs), separators=(",", ":")))
    return stats


MAX_SIP_GAP = 7


def rank_in_category(funds: dict[int, Fund]) -> None:
    peers: dict[tuple, list[Fund]] = defaultdict(list)
    for f in funds.values():
        peers[(f.cat_slug, f.s.plan or "")].append(f)
    for group in peers.values():
        for y in PERIODS:
            ranked = sorted((f for f in group if f.returns.get(y) is not None), key=lambda f: -f.returns[y])
            for i, f in enumerate(ranked, 1):
                f.ranks[y] = (i, len(ranked))


def direct_regular_gap(funds: dict[int, Fund], years: int = 5) -> dict | None:
    gaps = []
    for f in funds.values():
        if f.s.plan == "Direct" and f.pair in funds:
            rd, rr = f.returns.get(years), funds[f.pair].returns.get(years)
            if rd is not None and rr is not None and f.s.asset_class in ("Equity", "Hybrid", "Index Fund"):
                gaps.append(rd - rr)
    if not gaps:
        return None
    return {"years": years, "pairs": len(gaps), "median": statistics.median(gaps)}


# ---------------------------------------------------------------- rendering

def pct(x: float | None, signed: bool = False) -> str:
    if x is None:
        return "–"
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def inr(x: float | None) -> str:
    """Indian digit grouping: 12,34,567."""
    if x is None:
        return "–"
    n = str(round(x))
    head, tail = n[:-3], n[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail]) if groups else "₹" + tail


def esc(x) -> str:
    return html.escape(str(x), quote=True)


class Renderer:
    def __init__(self, base: str, site_url: str | None, as_of: dt.date, adsense: str | None = None):
        self.adsense = adsense
        self.base = base if base.endswith("/") else base + "/"
        self.site_url = site_url.rstrip("/") if site_url else None
        self.as_of = as_of
        self.layout = (WEB_DIR / "layout.html").read_text()

    def url(self, path: str) -> str:
        return self.base + path.lstrip("/")

    def page(self, path: str, title: str, description: str, body: str, page_type: str, extra: dict | None = None) -> str:
        canonical = f'<link rel="canonical" href="{esc(self.site_url + self.url(path))}">' if self.site_url else ""
        data = {"base": self.base, "page": page_type, "asOf": self.as_of.isoformat(), **(extra or {})}
        out = self.layout
        for key, value in {
            "{{title}}": esc(title),
            "{{description}}": esc(description),
            "{{canonical}}": canonical,
            "{{base}}": esc(self.base),
            "{{site_name}}": esc(SITE_NAME),
            "{{as_of}}": self.as_of.strftime("%d %b %Y"),
            "{{page_data}}": esc(json.dumps(data)),
            "{{head_extra}}": self.head_extra(),
            "{{body}}": body,
        }.items():
            out = out.replace(key, value)
        return out

    def head_extra(self) -> str:
        if not self.adsense:
            return ""
        # AdSense Auto ads: Google chooses ad placements; manage them in the AdSense dashboard.
        return (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client='
                f'{esc(self.adsense)}" crossorigin="anonymous"></script>')

    def privacy(self) -> str:
        ads = ""
        if self.adsense:
            ads = """
<h2>Advertising</h2>
<p>This site shows ads served by Google AdSense. Google and its partners use cookies to show ads based on your
visits to this and other websites. You can turn off personalised ads in
<a href="https://adssettings.google.com" rel="nofollow">Google Ads Settings</a>, and read
<a href="https://policies.google.com/technologies/ads" rel="nofollow">how Google uses information from sites that
use its services</a>.</p>"""
        body = f"""
<h1>Privacy policy</h1>
<p class="muted">Last updated {self.as_of:%d %B %Y}</p>
<h2>What we collect</h2>
<p>{SITE_NAME} has no accounts and no sign-up. Searches, calculator inputs and comparisons run entirely in your
browser; they are never sent to us. The site is served by GitHub Pages, which may keep standard server logs
(such as IP address and browser type) for security, as described in
<a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement" rel="nofollow">
GitHub's privacy statement</a>.</p>
{ads}
<h2>Data sources</h2>
<p>Fund data comes from the Association of Mutual Funds in India (AMFI). We do not collect data about your
investments.</p>
<h2>Contact</h2>
<p>Questions about this policy: open an issue on the project's GitHub page.</p>"""
        return self.page("privacy/", f"Privacy policy | {SITE_NAME}", f"How {SITE_NAME} handles your data.", body, "privacy")

    def about(self, n_funds: int) -> str:
        body = f"""
<h1>About {SITE_NAME}</h1>
<p class="lead">{SITE_NAME} is a free tool for checking Indian mutual funds: returns, SIP results and the real
cost of regular plans, for {n_funds:,} funds.</p>
<h2>Where the numbers come from</h2>
<p>Every NAV comes from AMFI, the industry body that publishes the official daily NAV of every scheme. The site is
rebuilt every night with the latest NAVs, using history back to January 2013, when direct plans started.</p>
<h2>How returns are calculated</h2>
<ul>
<li>Only growth plans are shown. IDCW (dividend) plans pay money out, so their NAV understates the return.</li>
<li>Returns over more than a year are compound annual growth rates (CAGR) between the latest NAV and the NAV on
the same date years earlier.</li>
<li>SIP results buy units at the first NAV on or after each monthly date. The yearly return is the XIRR of
those payments.</li>
<li>Obvious data-entry errors (one-day spikes that reverse the next day) are removed, and NAVs before a unit
split are adjusted so returns reflect the investment, not the number of units.</li>
</ul>
<h2>Not investment advice</h2>
<p>{SITE_NAME} is an independent project, not affiliated with AMFI, SEBI or any fund house, and not a SEBI-registered
adviser. Past returns do not predict future returns. Talk to a registered adviser before you invest.</p>"""
        return self.page("about/", f"About {SITE_NAME}", f"How {SITE_NAME} calculates fund returns and where the data comes from.",
                         body, "about")

    def returns_table(self, f: Fund) -> str:
        rows = []
        for y in PERIODS:
            r = f.returns.get(y)
            rank = f.ranks.get(y)
            rank_txt = f"{rank[0]} of {rank[1]}" if rank else "–"
            rows.append(f"<tr><th>{y} year{'s' if y > 1 else ''}</th><td class='num'>{pct(r)}</td>"
                        f"<td class='num muted'>{rank_txt}</td></tr>")
        return ("<table class='returns'><thead><tr><th>Period</th><th class='num'>Per year</th>"
                "<th class='num'>Category rank</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>")

    def fund_page(self, f: Fund, funds: dict[int, Fund]) -> str:
        s = f.s
        pair = funds.get(f.pair) if f.pair else None
        pair_html = ""
        if pair:
            d, r = (f, pair) if s.plan == "Direct" else (pair, f)
            gap = (d.returns.get(5), r.returns.get(5))
            gap_txt = ""
            if None not in gap:
                gap_txt = (f"Over 5 years the direct plan returned <strong>{pct(gap[0])}</strong> a year and the "
                           f"regular plan <strong>{pct(gap[1])}</strong>. ")
            other = "direct" if s.plan == "Regular" else "regular"
            pair_html = f"""
<section class="card pair" id="direct-vs-regular">
  <h2>Direct vs regular plan</h2>
  <p>{gap_txt}Both plans hold the same investments. The regular plan pays a commission to the distributor every
  year, taken out of your returns.</p>
  <p><a href="{self.url(f'fund/{pair.slug}/')}">See the {other} plan →</a></p>
  <div class="js-dvr" data-direct="{d.s.code}" data-regular="{r.s.code}"></div>
</section>"""
        cleaned = ""
        if f.cleaned.get("splits"):
            cleaned = ("<p class='muted small'>Earlier NAVs are adjusted for unit splits on "
                       + ", ".join(f"{d} ({k}-for-1)" for d, k in f.cleaned["splits"]) + ".</p>")
        since = ""
        if f.start and f.start > dt.date(2013, 1, 15):
            since = f"<p class='muted small'>NAV history starts {f.start.strftime('%d %b %Y')}.</p>"
        sip_txt = ""
        if f.sip5 is not None:
            sip_txt = (f"<p class='lead'>{inr(SIP_MONTHLY)} a month in this fund for the last {SIP_YEARS} years "
                       f"({inr(f.sip5_invested)} invested) would be worth <strong>{inr(f.sip5)}</strong> today.</p>")
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a> › <a href="{self.url(f'category/{f.cat_slug}/')}">{esc(s.category)}</a></nav>
<header class="fund-head">
  <h1>{esc(f.name)}</h1>
  <p class="muted">{esc(s.amc)} · {esc(s.asset_class)} · {esc(s.category)}</p>
  <p class="nav-now"><span class="big">₹{s.nav:,.4f}</span> <span class="muted">NAV on {s.nav_date.strftime('%d %b %Y')}</span></p>
  {sip_txt}
</header>
<section class="card">
  <div class="chart-head"><h2>NAV history</h2><div class="ranges js-ranges"></div></div>
  <div class="js-chart chart" data-code="{s.code}"></div>
  {since}{cleaned}
</section>
<section class="card"><h2>Returns</h2>{self.returns_table(f)}
  <p class="muted small">Returns over 1 year are yearly averages (CAGR). Ranks compare {esc(s.plan or 'single-plan').lower()}
  plans in the same category.</p></section>
<section class="card"><h2>SIP calculator</h2><div class="js-sip" data-code="{s.code}"></div></section>
{pair_html}
<p><a class="button" href="{self.url(f'compare/?f={s.code}')}">Compare with other funds</a></p>
"""
        title = f"{f.name}: NAV, returns and SIP calculator"
        r1, r5 = f.returns.get(1), f.returns.get(5)
        desc = (f"{f.name} ({s.category}). NAV ₹{s.nav:,.2f} on {s.nav_date:%d %b %Y}. 1-year return {pct(r1)}, "
                f"5-year {pct(r5)} a year. Free SIP calculator from official AMFI data.")
        return self.page(f"fund/{f.slug}/", title, desc, body, "fund",
                         {"code": s.code, "name": f.name, "pair": f.pair})

    def category_page(self, slug: str, members: list[Fund]) -> str:
        first = members[0].s
        shown = [f for f in members if f.s.plan != "Regular"]
        shown.sort(key=lambda f: (f.returns.get(5) is None, -(f.returns.get(5) or 0), -(f.returns.get(3) or 0)))
        rows = "".join(
            f"<tr><td><a href='{self.url(f'fund/{f.slug}/')}'>{esc(f.name)}</a></td>"
            + "".join(f"<td class='num'>{pct(f.returns.get(y))}</td>" for y in PERIODS)
            + f"<td class='num'>{inr(f.sip5)}</td></tr>"
            for f in shown)
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a> › {esc(first.asset_class)}</nav>
<h1>{esc(first.category)} funds</h1>
<p class="lead">{len(shown)} direct and single-plan funds, sorted by 5-year return. The last column shows what
{inr(SIP_MONTHLY)} a month for {SIP_YEARS} years ({inr(SIP_MONTHLY * 12 * SIP_YEARS)} invested) would be worth today.</p>
<input class="filter js-filter" type="search" placeholder="Filter this list" aria-label="Filter funds">
<div class="table-wrap"><table class="rank js-sortable"><thead><tr><th>Fund</th>
{''.join(f"<th class='num'>{y}Y</th>" for y in PERIODS)}<th class='num'>{SIP_YEARS}Y SIP value</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<p class="muted small">Past returns do not predict future returns. Click a column to sort.</p>"""
        title = f"{first.category} mutual funds ranked by returns ({self.as_of:%b %Y})"
        desc = f"All {len(shown)} {first.category} funds in India ranked by 1, 3, 5 and 10-year returns, from AMFI data."
        return self.page(f"category/{slug}/", title, desc, body, "category")

    def home(self, categories: dict[str, list[Fund]], gap: dict | None, n_funds: int) -> str:
        by_asset: dict[str, list[tuple[str, list[Fund]]]] = defaultdict(list)
        for slug, members in categories.items():
            by_asset[members[0].s.asset_class].append((slug, members))
        order = ["Equity", "Hybrid", "Debt", "Index Fund", "ETF", "Fund of Funds", "Solution Oriented", "Other"]
        blocks = []
        for asset in sorted(by_asset, key=lambda a: order.index(a) if a in order else 99):
            links = "".join(f"<li><a href='{self.url(f'category/{slug}/')}'>{esc(m[0].s.category)}</a> "
                            f"<span class='muted'>{len(m)}</span></li>"
                            for slug, m in sorted(by_asset[asset], key=lambda x: x[1][0].s.category))
            blocks.append(f"<div class='cat-block'><h3>{esc(asset)}</h3><ul>{links}</ul></div>")
        gap_html = ""
        if gap:
            gap_html = f"""
<section class="card highlight">
  <h2>Regular plans cost you more than you think</h2>
  <p>Across {gap['pairs']} equity, hybrid and index funds, the regular plan returned a median
  <strong>{gap['median'] * 100:.2f}% a year less</strong> than the direct plan of the same fund over the last
  {gap['years']} years. Over decades that adds up to lakhs.</p>
  <p>Search for your fund to see exactly how much.</p>
</section>"""
        body = f"""
<section class="hero">
  <h1>Check any Indian mutual fund in seconds</h1>
  <p class="lead">Returns, SIP results and the true cost of regular plans for {n_funds:,} funds, from official
  AMFI data. Free, no sign-up.</p>
  <div class="search js-search"><input type="search" placeholder="Search a fund, e.g. Parag Parikh Flexi Cap"
    aria-label="Search funds" autocomplete="off"><ul class="results" role="listbox"></ul></div>
</section>
{gap_html}
<section><h2>Browse by category</h2><div class="cats">{''.join(blocks)}</div></section>
<section class="card"><h2>Compare funds side by side</h2>
<p>Put up to four funds on one chart and see what the same SIP would have earned in each.</p>
<p><a class="button" href="{self.url('compare/')}">Compare funds</a></p></section>"""
        return self.page("", f"{SITE_NAME}: returns, SIP calculator and direct vs regular for every Indian mutual fund",
                         f"Free analysis of {n_funds:,} Indian mutual funds from official AMFI NAV data.", body, "home")

    def compare(self) -> str:
        body = """
<h1>Compare mutual funds</h1>
<p class="lead">Add up to four funds. The chart shows ₹100 invested at the start of the period.</p>
<div class="search js-search" data-mode="add"><input type="search" placeholder="Add a fund" aria-label="Add a fund"
  autocomplete="off"><ul class="results" role="listbox"></ul></div>
<div class="js-compare"></div>"""
        return self.page("compare/", f"Compare mutual funds | {SITE_NAME}",
                         "Compare returns and SIP results of Indian mutual funds side by side.", body, "compare")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(base: str, site_url: str | None, adsense: str | None = None) -> None:
    t0 = time.time()
    schemes = amfi.parse_latest((RAW_DIR / "NAVAll.txt").read_text(encoding="utf-8"))
    funds = select_universe(schemes)
    as_of = max(f.s.nav_date for f in funds.values())
    pairs = pair_plans(funds)
    print(f"universe: {len(funds)} funds, {pairs} direct/regular pairs, NAVs as of {as_of}")

    parquet = DATA_DIR / "nav.parquet"
    rows = load_history(funds, parquet)
    print(f"history: {rows:,} NAV rows -> {parquet} ({time.time() - t0:.0f}s)")

    if DIST.exists():
        shutil.rmtree(DIST)
    shutil.copytree(WEB_DIR / "static", DIST / "static")
    stats = analyse(funds, parquet, DIST / "data" / "nav", as_of)
    print(f"cleaning: {stats['spikes']} spikes removed, {stats['splits']} unit splits adjusted")
    rank_in_category(funds)
    gap = direct_regular_gap(funds)

    fields = ["code", "name", "amc", "asset", "category", "plan", "pair", "nav", "navDate",
              "r1", "r3", "r5", "r10", "start", "slug", "cat"]
    rows_out = [[f.s.code, f.name, f.s.amc, f.s.asset_class, f.s.category, f.s.plan, f.pair, f.s.nav,
                 f.s.nav_date.isoformat(), *[None if f.returns.get(y) is None else round(f.returns[y], 5)
                                             for y in PERIODS],
                 f.start.isoformat() if f.start else None, f.slug, f.cat_slug]
                for f in sorted(funds.values(), key=lambda f: f.name)]
    write(DIST / "data" / "funds.json", json.dumps({"asOf": as_of.isoformat(), "fields": fields, "funds": rows_out},
                                                    separators=(",", ":")))

    r = Renderer(base, site_url, as_of, adsense)
    categories: dict[str, list[Fund]] = defaultdict(list)
    for f in funds.values():
        categories[f.cat_slug].append(f)
        write(DIST / "fund" / f.slug / "index.html", r.fund_page(f, funds))
    for slug, members in categories.items():
        write(DIST / "category" / slug / "index.html", r.category_page(slug, members))
    write(DIST / "index.html", r.home(categories, gap, len(funds)))
    write(DIST / "compare" / "index.html", r.compare())
    write(DIST / "privacy" / "index.html", r.privacy())
    write(DIST / "about" / "index.html", r.about(len(funds)))
    if adsense:
        # ads.txt must sit at the domain root, so ads need the site served at "/" on its own domain.
        write(DIST / "ads.txt", f"google.com, {adsense.removeprefix('ca-')}, DIRECT, f08c47fec0942fa0\n")
    write(DIST / "404.html", r.page("404.html", "Page not found", "", "<h1>Page not found</h1><p><a href='"
                                    + r.url("") + "'>Go to the home page</a></p>", "404"))
    if site_url:
        urls = [r.url(""), r.url("about/"), r.url("privacy/")] + [r.url(f"category/{s}/") for s in categories] + [r.url(f"fund/{f.slug}/") for f in funds.values()]
        write(DIST / "sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n'
              '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
              + "".join(f"<url><loc>{esc(r.site_url + u)}</loc><lastmod>{as_of}</lastmod></url>" for u in urls)
              + "</urlset>\n")
        write(DIST / "robots.txt", f"User-agent: *\nAllow: /\nSitemap: {r.site_url}{r.url('sitemap.xml')}\n")
    write(DIST / "data" / "build.json", json.dumps({"asOf": as_of.isoformat(), "funds": len(funds), "pairs": pairs,
                                                     "navRows": rows, "cleaning": stats, "directRegularGap": gap,
                                                     "builtAt": dt.datetime.now(dt.timezone.utc).isoformat()}))
    if gap:
        print(f"direct vs regular: median 5y gap {gap['median'] * 100:.2f}%/yr across {gap['pairs']} pairs")
    print(f"built {len(funds)} fund pages, {len(categories)} category pages in {time.time() - t0:.0f}s -> {DIST}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default="/", help="URL path the site is served under, e.g. /fundkundli/")
    p.add_argument("--site-url", help="public origin, e.g. https://example.com (enables sitemap and canonical links)")
    p.add_argument("--adsense", help="AdSense publisher ID, e.g. ca-pub-1234567890123456 (adds Auto ads and ads.txt)")
    args = p.parse_args(argv)
    if args.adsense and not re.fullmatch(r"ca-pub-\d{10,20}", args.adsense):
        p.error("--adsense must look like ca-pub-1234567890123456")
    build(args.base, args.site_url or None, args.adsense or None)


if __name__ == "__main__":
    main()
