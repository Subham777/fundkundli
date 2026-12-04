"""Long-form guides whose numbers are computed from the site's own NAV data at every build.

Every figure in a guide comes from the data; sentences that compare numbers are chosen by the data too
(for example "ahead" or "behind"), so a guide never states something the latest numbers contradict.
A guide whose data is missing is skipped rather than published half-empty.
"""
from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import duckdb

from pipeline.fmt import esc, inr, pct, tone
from pipeline.series import add_years, clean_series, nav_on_or_before, sip, xirr

POPULAR = (
    "parag parikh flexi cap fund - direct growth",
    "hdfc mid cap fund - direct growth",
    "sbi small cap fund - direct growth",
    "uti nifty 50 index fund - direct growth",
    "nippon india small cap fund - direct growth",
    "icici prudential large cap fund - direct growth",
)
SIP_AMOUNT = 10_000


@dataclass
class Guide:
    slug: str
    title: str
    description: str
    summary: str
    body: str


class Ctx:
    """What a guide needs: the funds, the as-of date, URLs and NAV series."""

    def __init__(self, funds: dict, as_of: dt.date, url: Callable[[str], str], parquet: Path):
        self.funds, self.as_of, self.url, self.parquet = funds, as_of, url, parquet
        self.by_name = {f.name.lower(): f for f in funds.values()}
        self._series: dict[int, tuple[list, list]] = {}

    def series(self, *codes: int) -> dict[int, tuple[list, list]]:
        missing = [c for c in codes if c not in self._series]
        if missing:
            rows = duckdb.connect().execute(
                f"SELECT code, d, nav FROM '{self.parquet}' WHERE code IN ({','.join(str(int(c)) for c in missing)}) "
                "ORDER BY code, d").fetchall()
            raw: dict[int, tuple[list, list]] = {}
            for c, d, v in rows:
                raw.setdefault(c, ([], []))
                raw[c][0].append(d)
                raw[c][1].append(v)
            for c, (d, v) in raw.items():
                f = self.funds[c]
                self._series[c] = clean_series(d, v, etf=f.s.asset_class == "ETF")[:2]
        return {c: self._series[c] for c in codes if c in self._series}

    def link(self, f, text: str | None = None) -> str:
        return f"<a href='{self.url(f'fund/{f.slug}/')}'>{esc(text or f.name)}</a>"

    def cat_link(self, f, text: str | None = None) -> str:
        return f"<a href='{self.url(f'category/{f.cat_slug}/')}'>{esc(text or f.s.category)}</a>"

    def popular(self) -> list:
        return [self.by_name[n] for n in POPULAR if n in self.by_name]

    def direct(self, asset: str, category: str) -> list:
        return [f for f in self.funds.values() if f.s.asset_class == asset and f.s.category == category
                and f.s.plan == "Direct"]

    def index_funds(self, pattern: str, exclude: str) -> list:
        rx, ex = re.compile(pattern, re.IGNORECASE), re.compile(exclude, re.IGNORECASE)
        return [f for f in self.funds.values() if f.s.plan == "Direct" and f.s.asset_class == "Index Fund"
                and rx.search(f.name) and not ex.search(f.name)]


def table(head: list[str], rows: list[list[str]], num_from: int = 1) -> str:
    th = "".join(f"<th class='num'>{h}</th>" if i >= num_from else f"<th>{h}</th>" for i, h in enumerate(head))
    body = "".join("<tr>" + "".join(f"<td class='num'>{c}</td>" if i >= num_from else f"<td>{c}</td>"
                                    for i, c in enumerate(r)) + "</tr>" for r in rows)
    return (f"<div class='table-wrap my-3'><table class='table table-hover align-middle mb-0'><thead><tr>{th}</tr>"
            f"</thead><tbody>{body}</tbody></table></div>")


def cat_label(category: str) -> str:
    """'Large Cap Fund' -> 'Large cap' (so text can say 'large cap funds' without repeating 'fund')."""
    base = re.sub(r"\s+Funds?$", "", category)
    return base[:1] + base[1:].lower() if not base.startswith("ELSS") else base


def median(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def share(k: int, n: int) -> str:
    return f"{k / n * 100:.0f}%" if n else "–"


def full_years(start: dt.date, as_of: dt.date) -> int:
    return (as_of - start).days // 366


# ---------------------------------------------------------------- 1. direct vs regular

def direct_vs_regular(ctx: Ctx) -> Guide | None:
    gaps: dict[str, list[float]] = defaultdict(list)
    for f in ctx.funds.values():
        if f.s.plan == "Direct" and f.pair in ctx.funds:
            rd, rr = f.returns.get(5), ctx.funds[f.pair].returns.get(5)
            if rd is not None and rr is not None:
                gaps[f.s.asset_class].append(rd - rr)
    gap_rows = [[esc(a), str(len(g)), pct(median(g), digits=2)]
                for a, g in sorted(gaps.items(), key=lambda kv: -len(kv[1])) if len(g) >= 5]
    equity = median(gaps.get("Equity", []))
    if equity is None or not gap_rows:
        return None

    sip_rows, costs = [], []
    for f in ctx.popular():
        if f.s.plan != "Direct" or f.pair not in ctx.funds:
            continue
        reg = ctx.funds[f.pair]
        s = ctx.series(f.s.code, reg.s.code)
        if len(s) < 2:
            continue
        (dd, dv), (rd_, rv) = s[f.s.code], s[reg.s.code]
        years = min(10, full_years(max(dd[0], rd_[0]), ctx.as_of))
        if years < 3:
            continue
        start = add_years(ctx.as_of, -years)
        a, b = sip(dd, dv, SIP_AMOUNT, start, end=ctx.as_of), sip(rd_, rv, SIP_AMOUNT, start, end=ctx.as_of)
        costs.append((a.value - b.value, f, years))
        sip_rows.append([ctx.link(f, f.s.name), str(years), inr(a.value), inr(b.value),
                         f"<span class='{tone(-(a.value - b.value))}'>{inr(a.value - b.value)}</span>"])

    def fv(rate: float, months: int = 240) -> float:
        m = (1 + rate) ** (1 / 12) - 1
        return sum(SIP_AMOUNT * (1 + m) ** (months - k) for k in range(months))

    hi, lo = fv(0.12), fv(0.12 - equity)
    debt = median(gaps.get("Debt", []))
    debt_txt = ""
    if debt is not None and debt < equity:
        debt_txt = (f" Debt funds show a smaller gap ({pct(debt, digits=2)}) because their commissions are lower, but "
                    "debt returns are lower too, so the commission still takes a large share of what you earn.")
    biggest = max(costs, key=lambda c: c[0]) if costs else None
    biggest_txt = ""
    if biggest and biggest[0] > 0:
        biggest_txt = (f" The biggest difference in this list is {ctx.link(biggest[1], biggest[1].s.name)}: over "
                       f"{biggest[2]} years the regular plan would have left you <strong>{inr(biggest[0])}</strong> "
                       "poorer for exactly the same investments.")
    body = f"""
<p>Almost every mutual fund in India comes in two versions: a <strong>direct plan</strong> and a <strong>regular
plan</strong>. They are the same fund. Same fund manager, same stocks or bonds, same everything, except one thing:
the regular plan pays a commission to the distributor or app that sold it to you, every year, for as long as you
stay invested. That commission is built into a higher expense ratio, so it comes out of your returns quietly.
You never see a bill.</p>
<p>SEBI made fund houses offer direct plans from January 2013, so we now have years of side-by-side NAV history to
measure the cost precisely. Here is what the official AMFI data shows.</p>

<h2>How big is the gap?</h2>
<p>For each fund that has both plans, we compared the yearly return (CAGR) of the direct and regular plan over the
last 5 years. The table shows the median gap for each type of fund.</p>
{table(["Fund type", "Fund pairs", "Median gap a year (5Y)"], gap_rows)}
<p>For equity funds the regular plan returned a median <strong>{pct(equity, digits=2)} a year less</strong> than the
direct plan of the same fund.{debt_txt}</p>

<h2>What that means for a real SIP</h2>
<p>Percentages hide the money. This table runs a {inr(SIP_AMOUNT)}/month SIP through both plans of some of the
most-searched funds, using every actual NAV, for up to 10 years (less if the fund is younger).</p>
{table(["Fund", "Years", "Direct plan today", "Regular plan today", "Extra cost of regular"], sip_rows)
 if sip_rows else ""}
<p>{biggest_txt}</p>

<h2>Why a small gap becomes a big number</h2>
<p>The commission is charged on your whole balance every year, not just on new money, and the money it takes can
no longer compound. As an illustration (not a forecast): {inr(SIP_AMOUNT)} a month for 20 years at 12% a year grows
to about <strong>{inr(hi)}</strong>. Take away the {pct(equity, digits=2)} median equity gap and the same SIP grows
to about <strong>{inr(lo)}</strong>, a difference of <strong>{inr(hi - lo)}</strong>.</p>

<h2>How to move to direct plans</h2>
<ul>
<li><strong>New investments:</strong> choose the plan marked "Direct" when you invest through the fund house's own
website or app, or through a platform that offers direct plans.</li>
<li><strong>Existing regular units:</strong> switching from regular to direct counts as selling and buying again.
You may pay an exit load if you are inside the exit-load period, and capital gains tax on the profit. A common
approach is to stop the regular SIP, start a direct SIP in the same fund, and move older units gradually, using the
yearly tax-free limit on long-term equity gains.</li>
<li><strong>Check your statement:</strong> your CAS statement from CAMS or KFintech names the plan of every
holding.</li>
</ul>

<h2>When a regular plan can make sense</h2>
<p>The commission pays for a service. If a distributor genuinely helps you choose funds, stay invested in bad years
and handle paperwork, that has value. The alternative is to pay a SEBI-registered investment adviser a visible fee
and invest in direct plans, so you know exactly what advice costs you.</p>
<p>To see the gap for any fund, search for it on <a href="{ctx.url('')}">Fund Kundli</a> and scroll to
"Direct vs regular" on its page.</p>"""
    return Guide(
        "direct-vs-regular-plans",
        "Direct vs regular mutual funds: what the commission really costs",
        f"Regular plans returned a median {pct(equity, digits=2)} a year less than direct plans over 5 years. "
        "See the real cost on popular SIPs, from official AMFI data.",
        f"Regular plans of equity funds returned a median {pct(equity, digits=2)} a year less. What that costs on a real SIP.",
        body)


# ---------------------------------------------------------------- 2. XIRR

def xirr_explained(ctx: Ctx) -> Guide | None:
    f = next((f for f in ctx.popular() if f.returns.get(5) is not None), None)
    if not f:
        return None
    d, v = ctx.series(f.s.code)[f.s.code]
    start = add_years(ctx.as_of, -5)
    r = sip(d, v, SIP_AMOUNT, start, end=ctx.as_of)
    if r.xirr is None:
        return None
    absolute = r.value / r.invested - 1
    lump_start = nav_on_or_before(d, v, start)
    lump_value = r.invested / lump_start[1] * v[-1] if lump_start else None
    ex = [(dt.date(2024, 1, 1), -10_000), (dt.date(2024, 4, 1), -10_000), (dt.date(2024, 7, 1), -10_000),
          (dt.date(2025, 1, 1), 33_000)]
    ex_x = xirr(ex)
    cagr = f.returns[5]
    body = f"""
<p>Your SIP app shows two numbers that look like returns: an absolute return ("+38%") and an
<strong>XIRR</strong> ("13% p.a."). They answer different questions, and mixing them up leads to bad decisions.
This guide explains what XIRR is, why SIPs need it, and how to read it, using a real fund.</p>

<h2>Why a simple percentage misleads for SIPs</h2>
<p>Take a {inr(SIP_AMOUNT)}/month SIP in {ctx.link(f)} for the last 5 years. Using every actual NAV:</p>
{table(["", "Value"], [["Invested", inr(r.invested)], ["Worth today", inr(r.value)],
                       ["Absolute return", pct(absolute)], ["XIRR (return a year)", pct(r.xirr)]])}
<p>The absolute return of {pct(absolute)} treats all {inr(r.invested)} as if it had been invested for the full five
years. It wasn't: the first instalment has been invested for five years, the last one for a few days. On average
your money has been invested for only about half the period. Dividing the gain by five years would understate the
real yearly return; ignoring time altogether makes it impossible to compare with an FD or another fund.</p>

<h2>What XIRR does</h2>
<p>XIRR gives each instalment its own date. It finds the single yearly rate that, applied to every payment for
exactly as long as it was invested, produces today's value. That makes it directly comparable with an FD rate or
a fund's CAGR.</p>
<p>A small example: you invest {inr(10_000)} on 1 January, 1 April and 1 July 2024, and the holding is worth
{inr(33_000)} on 1 January 2025. The absolute gain is 10%, but the money was invested for well under a year on
average, so the XIRR is <strong>{pct(ex_x)}</strong> a year.</p>

<h2>XIRR vs CAGR</h2>
<ul>
<li><strong>CAGR</strong> is the yearly growth of a single investment made on one date. A fund's "5-year return"
is a CAGR: {f.s.name} grew <strong>{pct(cagr)}</strong> a year over 5 years.</li>
<li><strong>XIRR</strong> is the yearly return of a series of investments, like a SIP: <strong>{pct(r.xirr)}</strong>
for the SIP above.</li>
</ul>
<p>They differ because a SIP buys at many different prices. {"If" if lump_value else ""}
{f"the same {inr(r.invested)} had been invested in one go five years ago, it would be worth about {inr(lump_value)} today. " if lump_value else ""}
A SIP's XIRR is higher than the fund's CAGR when prices dipped while you were buying, and lower when the market
rose early in the period, so neither number is "right": they measure different things.</p>

<h2>Three rules for reading XIRR</h2>
<ul>
<li><strong>Ignore XIRR for periods under a year.</strong> Annualising a few months of returns produces wild
numbers. Fund Kundli shows the total return instead until a year has passed.</li>
<li><strong>Compare like with like.</strong> Compare your SIP's XIRR with another SIP's XIRR or an FD rate, not
with a fund's lump-sum CAGR.</li>
<li><strong>Use the same dates.</strong> Two SIPs started at different times went through different markets.
The <a href="{ctx.url('compare/')}">compare tool</a> runs the same SIP through each fund from the same start.</li>
</ul>
<p>Try it on any fund: every fund page has a SIP calculator that shows invested amount, value today and XIRR from
real NAVs.</p>"""
    return Guide(
        "xirr-explained",
        "XIRR explained: how to read your SIP returns",
        "What XIRR means, why SIP returns need it, and how it differs from absolute return and CAGR, with a worked "
        "example from real NAV data.",
        f"Why a SIP showing {pct(absolute)} absolute return is really earning {pct(r.xirr)} a year.",
        body)


# ---------------------------------------------------------------- 3. active vs index

def active_vs_index(ctx: Ctx) -> Guide | None:
    nifty = ctx.index_funds(r"nifty 50 index fund", r"equal|next|value|arbitrage|momentum|quality")
    bench = {y: median([f.returns[y] for f in nifty if f.returns.get(y) is not None]) for y in (3, 5, 10)}
    if bench[5] is None:
        return None
    comparisons = [("Large Cap Fund", "Nifty 50", bench)]
    mid_idx = ctx.index_funds(r"midcap 150 index fund", r"quality|momentum|value|alpha|equal")
    mid_bench = {y: median([f.returns[y] for f in mid_idx if f.returns.get(y) is not None]) for y in (3, 5, 10)}
    if mid_bench[5] is not None and len([f for f in mid_idx if f.returns.get(5) is not None]) >= 2:
        comparisons.append(("Mid Cap Fund", "Nifty Midcap 150", mid_bench))

    sections, headline = [], None
    for category, index_name, bm in comparisons:
        funds = ctx.direct("Equity", category)
        rows = []
        for y in (3, 5, 10):
            pool = [f for f in funds if f.returns.get(y) is not None]
            if bm[y] is None or len(pool) < 5:
                continue
            beat = sum(1 for f in pool if f.returns[y] > bm[y])
            rows.append([f"{y} years", pct(bm[y]), str(len(pool)), str(beat), share(beat, len(pool))])
            if category == "Large Cap Fund" and y == 5:
                headline = (beat, len(pool))
        if rows:
            sections.append(f"<h3>{esc(cat_label(category))} funds vs {esc(index_name)} index funds</h3>"
                            + table(["Period", "Index funds' median return", "Active funds", "Beat the index",
                                     "Share"], rows))
    if not headline:
        return None
    beat, n = headline
    majority = beat * 2 < n
    why_won = "" if majority else (
        "<h2>Why active large cap funds did well here</h2>\n<p>Large cap funds may invest up to 20% outside the 100 "
        "largest companies, and can hold companies ranked 51 to 100, which are not in the Nifty 50. When mid-sized and "
        "the next-largest companies outperform the Nifty 50, as they did in much of this period, active large cap "
        "funds benefit even without exceptional stock picking.</p>")
    hard_heading = "Why large cap funds find it hard to win" if majority else "Why beating the index is still hard"
    nifty_5y = sorted((f for f in nifty if f.returns.get(5) is not None), key=lambda f: -f.returns[5])
    spread = ""
    if len(nifty_5y) >= 3:
        spread = (f"<p>Even index funds tracking the same Nifty 50 differ. Over 5 years the best one returned "
                  f"{pct(nifty_5y[0].returns[5])} a year ({ctx.link(nifty_5y[0], nifty_5y[0].s.name)}) and the weakest "
                  f"{pct(nifty_5y[-1].returns[5])} ({ctx.link(nifty_5y[-1], nifty_5y[-1].s.name)}). The difference comes "
                  "from expense ratios and tracking error, so compare index funds on cost and how closely they "
                  "follow the index.</p>")
    body = f"""
<p>An <strong>index fund</strong> simply buys every stock in an index, such as the Nifty 50, in the same
proportions, and charges a low fee for it. An <strong>active fund</strong> pays a fund manager to pick stocks and
try to beat the index, and charges more. The question every investor eventually asks: is the active manager worth
the extra fee?</p>
<p>We compared every direct-plan active fund with the median return of index funds that track the matching index,
using official AMFI NAVs. Index fund returns already include their own costs, so this is the comparison an investor
actually faces.</p>

<h2>The results</h2>
{''.join(sections)}
<p>Over 5 years, <strong>{beat} of {n} large cap funds ({share(beat, n)})</strong> beat the median Nifty 50 index
fund. {"In other words, most large cap funds did not justify their higher fees over this period." if majority
else "So over this period, most large cap funds did earn their higher fees. The margin varies widely between funds, "
     "and the longer periods in the table show how the picture changes with the time frame."}</p>
{why_won}
<h2>{hard_heading}</h2>
<ul>
<li><strong>Costs.</strong> An active fund has to beat the index by more than its extra expense ratio just to
break even with an index fund.</li>
<li><strong>A crowded market.</strong> The 100 largest Indian companies are studied by hundreds of analysts, so
there are few obvious bargains to find.</li>
<li><strong>Rules.</strong> SEBI requires large cap funds to keep at least 80% in the top 100 companies, which
leaves limited room to differ from the index.</li>
</ul>

<h2>What these numbers don't show</h2>
<ul>
<li><strong>Survivorship bias.</strong> Funds that were closed or merged into others are not in today's list.
They were usually the poor performers, so the real share of active funds that beat the index is likely
<em>lower</em> than shown.</li>
<li><strong>Past periods.</strong> A fund that beat the index over the last 5 years may not do it over the next 5.</li>
</ul>
{spread}
<p>Browse <a href="{ctx.url('category/index-fund-equity-index-fund/')}">equity index funds</a> or
<a href="{ctx.url('category/equity-large-cap-fund/')}">large cap funds</a>, or put an active fund and an index fund
side by side in the <a href="{ctx.url('compare/')}">compare tool</a>.</p>"""
    return Guide(
        "active-vs-index-funds",
        "Do index funds beat active funds? What Indian data says",
        f"Only {beat} of {n} large cap funds beat Nifty 50 index funds over 5 years. The full comparison from AMFI data."
        if majority else f"{beat} of {n} large cap funds beat Nifty 50 index funds over 5 years. The full comparison.",
        f"{beat} of {n} large cap funds beat the median Nifty 50 index fund over 5 years.",
        body)


# ---------------------------------------------------------------- 4. SIP vs lump sum

def sip_vs_lump_sum(ctx: Ctx) -> Guide | None:
    nifty = [f for f in ctx.index_funds(r"nifty 50 index fund", r"equal|next|value|arbitrage|momentum|quality")
             if f.start]
    if not nifty:
        return None
    f = min(nifty, key=lambda f: f.start)
    d, v = ctx.series(f.s.code)[f.s.code]
    first = dt.date(d[0].year + (d[0].month == 12), d[0].month % 12 + 1, 1)
    last_start = add_years(ctx.as_of, -5)
    results = []
    m = first
    while m <= last_start:
        end = add_years(m, 5)
        s = sip(d, v, SIP_AMOUNT, m, end=end)
        buy, sell = nav_on_or_before(d, v, m + dt.timedelta(days=6)), nav_on_or_before(d, v, end)
        if s.installments >= 60 and buy and sell and buy[0] >= m:
            lump = s.invested / buy[1] * sell[1]
            results.append((m, lump / s.value - 1))
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    if len(results) < 24:
        return None
    n = len(results)
    lump_wins = sum(1 for _, x in results if x > 0)
    med = median([x for _, x in results])
    best_sip = min(results, key=lambda r: r[1])
    best_lump = max(results, key=lambda r: r[1])
    total = SIP_AMOUNT * 60
    sip_wins = n - lump_wins
    if sip_wins:
        best_sip_row = [f"Best case for SIP (start {best_sip[0]:%b %Y})", f"SIP ahead by {pct(-best_sip[1])}"]
        sip_para = (f"The SIP wins when the market falls soon after you start: its later instalments buy cheaply. That "
                    f"is what happened for periods starting around {best_sip[0]:%B %Y}, when the SIP ended "
                    f"{pct(-best_sip[1])} ahead.")
        summary = f"Lump sum beat SIP in {share(lump_wins, n)} of {n} five-year periods. Here's when SIP wins."
    else:
        best_sip_row = [f"Closest the SIP came (start {best_sip[0]:%b %Y})", f"lump sum still ahead by {pct(best_sip[1])}"]
        sip_para = (f"In this data the SIP never came out ahead. The closest it came was for periods starting around "
                    f"{best_sip[0]:%B %Y}, when the market fell soon after the start and later instalments bought "
                    f"cheaply; even then the lump sum finished {pct(best_sip[1])} ahead. A SIP can still win when a "
                    "deep fall comes early and the market recovers late, which these years happened not to produce.")
        summary = f"Lump sum beat SIP in all {n} five-year periods since 2013. Why, and what it means for you."
    body = f"""
<p>You have a sum to invest, or a salary arriving every month. Should you invest everything at once (a
<strong>lump sum</strong>) or spread it out in a <strong>SIP</strong>? Opinions are everywhere. Here is what the
actual data says, using {ctx.link(f)}, one of the oldest Nifty 50 index funds, so the result reflects the market
rather than a fund manager's choices.</p>

<h2>How we tested it</h2>
<p>For every month from {results[0][0]:%B %Y} to {results[-1][0]:%B %Y} ({n} start dates), we compared two ways of
investing {inr(total)} over the next 5 years:</p>
<ul>
<li><strong>Lump sum:</strong> invest all {inr(total)} on the first day.</li>
<li><strong>SIP:</strong> invest {inr(SIP_AMOUNT)} on the same date every month for 60 months.</li>
</ul>
<p>Both are valued on the same day, 5 years after the start, using real NAVs.</p>

<h2>The results</h2>
{table(["", "Result"], [
        ["5-year periods tested", str(n)],
        ["Lump sum ended ahead", f"{lump_wins} times ({share(lump_wins, n)})"],
        ["SIP ended ahead", f"{sip_wins} times ({share(sip_wins, n)})"],
        ["Typical (median) difference",
         f"lump sum {'ahead' if med >= 0 else 'behind'} by {pct(abs(med))}"],
        best_sip_row,
        [f"Best case for lump sum (start {best_lump[0]:%b %Y})", f"lump sum ahead by {pct(best_lump[1])}"]])}

<h2>{"Why lump sum usually wins, and when it doesn't" if sip_wins else "Why lump sum won every time"}</h2>
<p>A lump sum puts all your money to work from day one. In a SIP, the average rupee waits about two and a half
years before it is invested. Because markets rise more often than they fall, money that is invested earlier
usually ends up ahead. That is why the lump sum won in {share(lump_wins, n) if sip_wins else "every one"} of these
periods.</p>
<p>{sip_para}</p>

<h2>So what should you do?</h2>
<ul>
<li><strong>Investing from your salary?</strong> Then this question doesn't really apply: a SIP simply invests money
as you earn it. Keep it going, especially when markets fall.</li>
<li><strong>Have a lump sum?</strong> History favours investing it sooner. If a fall right after investing would
make you panic and sell, spreading it over 6 to 12 months, for example with a systematic transfer plan (STP) from a
liquid fund, costs a little return on average but protects you from the worst timing.</li>
<li><strong>The worst option</strong> is usually keeping money idle while waiting for the "right" moment.</li>
</ul>
<p>Test any start date yourself with the SIP and one-time calculator on the
{ctx.link(f, f.s.name + " page")}.</p>"""
    return Guide(
        "sip-vs-lump-sum",
        f"SIP or lump sum? What {n} five-year periods of Nifty 50 data show",
        f"Lump sum beat SIP in {share(lump_wins, n)} of {n} five-year periods of Nifty 50 data. When SIP wins, and "
        "what to do with your money.",
        summary,
        body)


# ---------------------------------------------------------------- 5. categories

CATEGORY_NOTES = {
    "Large Cap Fund": "At least 80% in the 100 largest listed companies. Usually the steadiest equity category.",
    "Large & Mid Cap Fund": "At least 35% each in large and mid-sized companies.",
    "Flexi Cap Fund": "At least 65% in equity, any company size; the manager decides the mix.",
    "Multi Cap Fund": "At least 25% each in large, mid and small companies.",
    "Mid Cap Fund": "At least 65% in companies ranked 101 to 250 by size.",
    "Small Cap Fund": "At least 65% in companies ranked 251 and below. Biggest swings, up and down.",
    "ELSS (Tax Saver)": "Diversified equity with a 3-year lock-in; qualifies for the Section 80C deduction under the "
                        "old tax regime.",
    "Value Fund": "Follows a value strategy: buying companies that look cheap against their fundamentals.",
    "Focused Fund": "Holds at most 30 stocks.",
    "Contra Fund": "Follows a contrarian strategy: buying what is currently out of favour.",
    "Dividend Yield Fund": "Invests mainly in companies that pay high dividends.",
}


def categories_compared(ctx: Ctx) -> Guide | None:
    rows, stats = [], {}
    for cat in CATEGORY_NOTES:
        pool = [f for f in ctx.direct("Equity", cat) if f.returns.get(5) is not None]
        if len(pool) < 5:
            continue
        r5 = [f.returns[5] for f in pool]
        r1 = [f.returns[1] for f in ctx.direct("Equity", cat) if f.returns.get(1) is not None]
        stats[cat] = (median(r5), max(r5), min(r5), median(r1))
        rows.append([ctx.cat_link(pool[0], cat), str(len(pool)), f"<span class='{tone(median(r5))}'>{pct(median(r5))}</span>",
                     pct(max(r5)), pct(min(r5)), f"<span class='{tone(median(r1))}'>{pct(median(r1))}</span>"])
    if len(stats) < 4:
        return None
    best_cat = max(stats, key=lambda c: stats[c][0])
    worst_cat = min(stats, key=lambda c: stats[c][0])
    between = stats[best_cat][0] - stats[worst_cat][0]
    widest = max(stats, key=lambda c: stats[c][1] - stats[c][2])
    within = stats[widest][1] - stats[widest][2]
    insight = (f"The gap between the best and worst fund <em>inside</em> {esc(cat_label(widest).lower())} funds "
               f"({pct(within)} a year) is "
               f"bigger than the gap between the best and worst <em>categories</em> ({pct(between)} a year). Picking "
               "the right fund within a category mattered more than picking the category."
               if within > between else
               f"The gap between categories ({pct(between)} a year) was larger than the spread inside any single "
               "category, so the choice of category mattered most over this period.")
    notes = "".join(f"<li><strong>{esc(c)}:</strong> {esc(n)}</li>" for c, n in CATEGORY_NOTES.items() if c in stats)
    body = f"""
<p>SEBI sorts equity mutual funds into categories by what they may invest in: large, mid or small companies, a
mix, or a particular style. Choosing a category is the first decision most investors make. How much does it
actually matter? Here is every direct-plan equity fund with at least 5 years of history, grouped by category.</p>

<h2>Returns by category</h2>
{table(["Category", "Funds", "Median 5Y", "Best 5Y", "Worst 5Y", "Median 1Y"], rows)}
<p class="note">5-year figures are yearly averages (CAGR). Median 1Y is the typical return over the last 12 months
and shows how differently categories behave in the short run.</p>

<h2>What stands out</h2>
<ul>
<li>Over 5 years, <strong>{esc(cat_label(best_cat).lower())}</strong> funds had the highest median return
({pct(stats[best_cat][0])} a year) and <strong>{esc(cat_label(worst_cat).lower())}</strong> funds the lowest
({pct(stats[worst_cat][0])}).</li>
<li>{insight}</li>
<li>Higher long-term returns from smaller companies come with bigger falls. Compare the 1-year and 5-year columns:
a category's last 12 months can look very different from its 5-year record.</li>
</ul>

<h2>What each category means</h2>
<ul>{notes}</ul>

<h2>How to use this</h2>
<ul>
<li><strong>Match the category to your time horizon.</strong> Small and mid cap funds need many years to ride out
their deep falls; money needed within 3 years usually doesn't belong in equity at all.</li>
<li><strong>Don't chase last year's winner.</strong> The category that led over the past year rarely leads every
year.</li>
<li><strong>Within a category, check consistency and cost.</strong> Look at 3, 5 and 10-year ranks together, and
prefer the direct plan.</li>
</ul>
<p>Open any category above to see every fund ranked, or use the <a href="{ctx.url('compare/')}">compare tool</a>
to put funds from different categories on one chart.</p>"""
    return Guide(
        "fund-categories-compared",
        "Large, mid or small cap: how much does the category matter?",
        f"Median 5-year returns of every Indian equity fund category, best and worst funds in each, from AMFI data. "
        f"{cat_label(best_cat)} funds led with {pct(stats[best_cat][0])} a year.",
        f"{cat_label(best_cat)} funds led with a median {pct(stats[best_cat][0])} a year over 5 years. How the "
        "categories compare.",
        body)


def build_guides(funds: dict, as_of: dt.date, url: Callable[[str], str], parquet: Path) -> list[Guide]:
    ctx = Ctx(funds, as_of, url, parquet)
    guides = []
    for make in (direct_vs_regular, sip_vs_lump_sum, active_vs_index, xirr_explained, categories_compared):
        g = make(ctx)
        if g:
            guides.append(g)
        else:
            print(f"guide skipped (not enough data): {make.__name__}")
    return guides
