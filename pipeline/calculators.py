"""Calculator pages: SIP, step-up SIP, lump sum, SWP and goal planner.

The calculators run in the browser (web/static/app.js, initCalc). The maths here mirrors that code so every page
ships with its default result, a worked example and ready-made tables, readable without JavaScript and by search
engines. Keep the two in step.

All projections assume one fixed yearly return, compounded monthly at the equivalent monthly rate
(1 + r) ** (1/12) - 1, with each SIP instalment invested at the start of its month.
"""
from __future__ import annotations

import json
import math
import statistics
from collections.abc import Callable
from dataclasses import dataclass

from pipeline.fmt import esc, inr, pct

# ---------------------------------------------------------------- maths (mirrored in app.js)

def monthly_rate(rate: float) -> float:
    return (1 + rate) ** (1 / 12) - 1


def sip_value(amount: float, rate: float, years: int, step_up: float = 0.0) -> tuple[float, float]:
    """(invested, value) of a monthly SIP; with step_up the instalment rises by that fraction every 12 months."""
    i, value, invested = monthly_rate(rate), 0.0, 0.0
    for k in range(years * 12):
        p = amount * (1 + step_up) ** (k // 12)
        value = (value + p) * (1 + i)
        invested += p
    return invested, value


def lumpsum_value(amount: float, rate: float, years: int) -> float:
    return amount * (1 + rate) ** years


@dataclass
class SwpResult:
    withdrawn: float
    balance: float
    months_lasted: int | None  # full monthly withdrawals made before the money ran out; None if it never did
    last_withdrawal: float


def swp(corpus: float, withdrawal: float, rate: float, years: int, step_up: float = 0.0) -> SwpResult:
    """Withdraw at the start of each month; what is left grows for the month. Withdrawals rise by step_up yearly."""
    i, balance, out, w = monthly_rate(rate), corpus, 0.0, withdrawal
    for k in range(years * 12):
        w = withdrawal * (1 + step_up) ** (k // 12)
        if balance < w:
            return SwpResult(out + balance, 0.0, k, w)
        balance = (balance - w) * (1 + i)
        out += w
    return SwpResult(out, balance, None, w)


def annuity_factor(rate: float, years: int) -> float:
    """Value at the end of `years` of ₹1 invested at the start of every month."""
    i, n = monthly_rate(rate), years * 12
    return n if i == 0 else ((1 + i) ** n - 1) / i * (1 + i)


def goal(target: float, rate: float, years: int, inflation: float = 0.0) -> tuple[float, float, float]:
    """(future target, monthly SIP needed, one-time amount needed today)."""
    future = target * (1 + inflation) ** years
    return future, future / annuity_factor(rate, years), future / (1 + rate) ** years


def duration(months: int) -> str:
    y, m = divmod(months, 12)
    parts = ([f"{y} yr"] if y else []) + ([f"{m} mo"] if m else [])
    return " ".join(parts) or "0 mo"


# ---------------------------------------------------------------- page pieces

def stats_html(items: list[tuple[str, str, str]]) -> str:
    """Same markup as the stat() helper in app.js, so the script swaps in its result without a jump."""
    return "<div class='stats'>" + "".join(
        f"<div class='stat'><div class='label'>{esc(label)}</div><div class='value {cls}'>{esc(value)}</div></div>"
        for label, value, cls in items) + "</div>"


def table(head: list[str], rows: list[list[str]], caption: str = "") -> str:
    th = "".join(f"<th class='num'>{h}</th>" if i else f"<th>{h}</th>" for i, h in enumerate(head))
    body = "".join("<tr>" + "".join(f"<td class='num'>{c}</td>" if i else f"<td>{c}</td>" for i, c in enumerate(r))
                   + "</tr>" for r in rows)
    cap = f"<p class='note mt-0'>{caption}</p>" if caption else ""
    return (f"<div class='table-wrap my-3'><table class='table table-hover align-middle mb-0'><thead><tr>{th}</tr>"
            f"</thead><tbody>{body}</tbody></table></div>{cap}")


def short_inr(x: float) -> str:
    def trim(v: str) -> str:
        return v.rstrip("0").rstrip(".") if "." in v else v
    if x >= 1e7:
        return f"₹{trim(f'{x / 1e7:.2f}')} Cr"
    if x >= 1e5:
        return f"₹{trim(f'{x / 1e5:.1f}')} L"
    return inr(x)


def faq(items: list[tuple[str, str]]) -> str:
    return "<h2>Questions</h2>" + "".join(f"<h3>{esc(q)}</h3><p>{a}</p>" for q, a in items)


# Categories shown in the "what return should I assume" table, in this order.
RATE_CATEGORIES = (
    ("Equity", "Large Cap Fund"), ("Equity", "Flexi Cap Fund"), ("Equity", "Mid Cap Fund"),
    ("Equity", "Small Cap Fund"), ("Equity", "ELSS (Tax Saver)"), ("Hybrid", "Aggressive Hybrid Fund"),
    ("Hybrid", "Balanced Advantage"), ("Debt", "Corporate Bond Fund"), ("Debt", "Liquid Fund"),
)


@dataclass
class Rates:
    """Median past returns of direct and single-plan funds, per category, from the site's own data."""
    rows: list[tuple[str, str, int, float | None, float | None, float | None]]  # name, href, n, med5, med10, best5
    as_of: object = None

    def median(self, category: str, years: int) -> float | None:
        for name, _, _, m5, m10, _ in self.rows:
            if name == category:
                return m5 if years == 5 else m10
        return None


def category_rates(funds: dict, url: Callable[[str], str], best_href: dict[str, str], as_of) -> Rates:
    rows = []
    for asset, cat in RATE_CATEGORIES:
        pool = [f for f in funds.values() if f.s.asset_class == asset and f.s.category == cat and f.s.plan != "Regular"]
        r5 = [f.returns[5] for f in pool if f.returns.get(5) is not None]
        r10 = [f.returns[10] for f in pool if f.returns.get(10) is not None]
        if len(r5) < 3:
            continue
        href = best_href.get(pool[0].cat_slug) or url(f"category/{pool[0].cat_slug}/")
        rows.append((cat, href, len(r5), statistics.median(r5),
                     statistics.median(r10) if len(r10) >= 3 else None, max(r5)))
    return Rates(rows, as_of)


def rates_section(rates: Rates, as_of) -> str:
    if not rates.rows:
        return ""
    rows = [[f"<a href='{esc(href)}'>{esc(name)}</a>", str(n), pct(m5), pct(m10), pct(b5)]
            for name, href, n, m5, m10, b5 in rates.rows]
    return f"""
<h2>What return should you assume?</h2>
<p>A projection is only as good as the rate you put in. Here is what direct-plan funds actually returned a year, from
official AMFI NAVs up to {as_of:%d %b %Y}. The median is the middle fund of the category, a fairer guide than the
top performer.</p>
{table(["Category", "Funds with 5Y", "Median 5Y", "Median 10Y", "Best 5Y"], rows,
       "Yearly returns (CAGR) of direct and single-plan growth options. Past returns do not predict future returns.")}"""


def rate_hint(rates: Rates) -> str:
    """One sentence on what a 12% assumption means against real data, or nothing if the data is missing."""
    lc, fc = rates.median("Large Cap Fund", 10), rates.median("Flexi Cap Fund", 10)
    if lc is None or fc is None:
        return ""
    return (f" Over the last 10 years the median large cap fund returned <strong>{pct(lc)}</strong> a year and the "
            f"median flexi cap fund <strong>{pct(fc)}</strong>, so test a few rates rather than trust one.")


# ---------------------------------------------------------------- the calculators

@dataclass
class Calculator:
    slug: str
    kind: str          # app.js CALCS key
    name: str          # short name for cards and links
    title: str
    description: str
    h1: str
    lead: str
    defaults: dict
    result: str        # default result, server-rendered
    body: str          # explanation, tables and questions


def _sip(rates: Rates, url) -> Calculator:
    d = {"amount": 10000, "rate": 12, "years": 10}
    inv, val = sip_value(d["amount"], d["rate"] / 100, d["years"])
    result = stats_html([("Invested", inr(inv), ""), ("Expected value", inr(val), ""), ("Gain", inr(val - inv), "good")])
    years = (5, 10, 15, 20, 25, 30)
    rates_ = (0.08, 0.10, 0.12, 0.15)
    grid = [[f"{y} years ({short_inr(d['amount'] * 12 * y)} invested)"]
            + [short_inr(sip_value(d["amount"], r, y)[1]) for r in rates_] for y in years]
    i = monthly_rate(0.12)
    body = f"""
<h2>How the SIP calculator works</h2>
<p>Each monthly instalment is invested at the start of the month and grows at the monthly rate equivalent to your
yearly return: at 12% a year that is {pct(i, digits=3)} a month, since (1 + {pct(i, digits=3)})<sup>12</sup> = 1.12.
Add up what every instalment grows to and you get the future value:</p>
<p class="mono">Value = P × [(1 + i)<sup>n</sup> − 1] / i × (1 + i)</p>
<p>where P is the monthly amount, i the monthly rate and n the number of months.</p>
<h3>Worked example</h3>
<p>{inr(d['amount'])} a month for {d['years']} years is {d['years'] * 12} instalments, {inr(inv)} in all. At 12% a year it
grows to about <strong>{inr(val)}</strong>, so {inr(val - inv)} of the final amount is growth.</p>
<h2>{inr(d['amount'])} a month: what it can grow to</h2>
{table(["Period", "8%", "10%", "12%", "15%"], grid, "Expected value at each fixed yearly return. L = lakh, Cr = crore.")}
{rates_section(rates, rates.as_of)}
<h2>See what a real fund's SIP made</h2>
<p>A fixed rate is a smooth line; real NAVs rise and fall, and when you buy matters. Every fund page on Fund Kundli
has a SIP calculator that buys at the actual NAV of each month since 2013, so you can see what a SIP in that fund
really returned. <a href="{url('')}">Search any fund</a> or start from the <a href="{url('best/')}">best funds in each
category</a>.</p>
{faq([
    ("Is the SIP calculator's result guaranteed?",
     "No. It shows what a SIP grows to if the fund earns the same return every year. Mutual fund returns vary year "
     "to year, so treat the result as one scenario and try a lower rate too."),
    ("What return should I enter?",
     "Use a rate in line with what the kind of fund you are choosing has actually delivered: the table above has the "
     "median for each main category." + rate_hint(rates)),
    ("Does it include expense ratio, exit load and tax?",
     "Fund returns are reported after the expense ratio, so a rate based on past returns already allows for it. Exit "
     "loads and tax on gains when you redeem are not included."),
    ("How is this different from the SIP calculator on a fund page?",
     "This page projects the future at a rate you choose. The calculator on each fund page looks back: it replays "
     "your SIP on the fund's real daily NAVs and gives the actual XIRR."),
])}"""
    return Calculator("sip-calculator", "sip", "SIP calculator", "SIP Calculator: monthly SIP returns and maturity value",
                      "Free SIP calculator: see what a monthly SIP grows to at any return, with real category returns "
                      "from AMFI data to help you pick a realistic rate.",
                      "SIP calculator", "Work out what a monthly SIP grows to, and check your assumption against what "
                      "real funds returned.", d, result, body)


def _step_up(rates: Rates, url) -> Calculator:
    d = {"amount": 10000, "stepUp": 10, "rate": 12, "years": 15}
    inv, val = sip_value(d["amount"], d["rate"] / 100, d["years"], d["stepUp"] / 100)
    flat_inv, flat_val = sip_value(d["amount"], d["rate"] / 100, d["years"])
    last = d["amount"] * (1 + d["stepUp"] / 100) ** (d["years"] - 1)
    result = stats_html([("Invested", inr(inv), ""), ("Expected value", inr(val), ""), ("Gain", inr(val - inv), "good"),
                         ("Final monthly SIP", inr(last), "")])
    rows = []
    for y in (10, 15, 20, 25):
        row = [f"{y} years"]
        for s in (0, 0.05, 0.10):
            row.append(short_inr(sip_value(d["amount"], 0.12, y, s)[1]))
        rows.append(row)
    body = f"""
<h2>What is a step-up SIP?</h2>
<p>A step-up (or top-up) SIP raises your monthly instalment by a fixed percentage every year, usually in line with
your pay rise. Most fund houses and investment apps let you set this up when you start a SIP. Because the extra money
goes in every year, a step-up SIP can grow far more than a flat one for the same starting amount.</p>
<h3>Worked example</h3>
<p>Start at {inr(d['amount'])} a month and raise it by {d['stepUp']}% each year for {d['years']} years. By the last year
you invest {inr(last)} a month, and {inr(inv)} in all. At 12% a year that grows to about <strong>{inr(val)}</strong>.
A flat {inr(d['amount'])} SIP over the same {d['years']} years would invest {inr(flat_inv)} and reach {inr(flat_val)}.</p>
<h2>Flat vs step-up: {inr(d['amount'])} a month at 12%</h2>
{table(["Period", "Flat SIP", "5% step-up", "10% step-up"], [r for r in rows],
       "Expected value with the instalment raised once every 12 months. L = lakh, Cr = crore.")}
{rates_section(rates, rates.as_of)}
{faq([
    ("How does the step-up work in this calculator?",
     "Your instalment stays the same for 12 months, then rises by the step-up percentage, and so on every year. Each "
     "instalment is invested at the start of its month and grows at the monthly rate equivalent to your yearly return."),
    ("What step-up percentage should I choose?",
     "Pick a rise you can keep up: many people match it to their expected yearly pay rise, often 5% to 10%. Even 5% "
     "makes a large difference over 20 years, as the table shows."),
    ("Is a step-up SIP the same as a top-up SIP?",
     "Yes. Fund houses use both names for a SIP whose amount rises automatically every year, by a fixed amount or a "
     "percentage."),
])}"""
    return Calculator("step-up-sip-calculator", "stepup", "Step-up SIP calculator",
                      "Step-up SIP Calculator: yearly top-up SIP returns",
                      "Free step-up SIP calculator: see what a SIP that rises every year grows to, compared with a flat "
                      "SIP.", "Step-up SIP calculator",
                      "See what a SIP that grows with your salary is worth, next to a flat SIP.", d, result, body)


def _lumpsum(rates: Rates, url) -> Calculator:
    d = {"amount": 100000, "rate": 12, "years": 10}
    val = lumpsum_value(d["amount"], d["rate"] / 100, d["years"])
    result = stats_html([("Invested", inr(d["amount"]), ""), ("Expected value", inr(val), ""),
                         ("Gain", inr(val - d["amount"]), "good"), ("Grows by", f"{val / d['amount']:.2f}x", "")])
    rows = [[f"{y} years"] + [short_inr(lumpsum_value(d["amount"], r, y)) for r in (0.08, 0.10, 0.12, 0.15)]
            for y in (3, 5, 10, 15, 20, 25)]
    double = math.log(2) / math.log(1.12)
    body = f"""
<h2>How the lump sum calculator works</h2>
<p>A one-time investment compounds once a year at your expected return:</p>
<p class="mono">Value = P × (1 + r)<sup>years</sup></p>
<h3>Worked example</h3>
<p>{inr(d['amount'])} invested once at 12% a year becomes about <strong>{inr(val)}</strong> after {d['years']} years,
{val / d['amount']:.2f} times the money. At 12% money doubles in about {double:.1f} years (the "rule of 72" gives
72 ÷ 12 = 6).</p>
<h2>{inr(d['amount'])} invested once: what it can grow to</h2>
{table(["Period", "8%", "10%", "12%", "15%"], rows, "Expected value at each fixed yearly return. L = lakh, Cr = crore.")}
{rates_section(rates, rates.as_of)}
<h2>Lump sum or SIP?</h2>
<p>Investing a large sum at once puts all of it to work sooner; a SIP spreads your purchases out, so you don't put
everything in just before a fall. Our guide
<a href="{url('guides/sip-vs-lump-sum/')}">SIP vs lump sum</a> tests both on real NAV history.</p>
{faq([
    ("Is the result guaranteed?",
     "No. It assumes the same return every year. Real returns vary, so a lump sum can be worth less than you put in "
     "over short periods, especially in equity funds."),
    ("How long does it take to double my money?",
     "Divide 72 by the yearly return for a quick estimate: about 9 years at 8%, 7.2 years at 10% and 6 years at 12%."),
    ("Does it include tax?",
     "No. The calculator shows the value before tax on gains and before any exit load when you redeem."),
])}"""
    return Calculator("lumpsum-calculator", "lumpsum", "Lump sum calculator",
                      "Lump Sum Calculator: one-time mutual fund investment returns",
                      "Free lump sum calculator: see what a one-time mutual fund investment grows to at any return, "
                      "with real category returns from AMFI data.", "Lump sum calculator",
                      "See what a one-time investment grows to, and how long it takes to double.", d, result, body)


def _swp(rates: Rates, url) -> Calculator:
    d = {"corpus": 5000000, "withdrawal": 30000, "stepUp": 0, "rate": 8, "years": 25}

    def lasts(r: SwpResult, years: int) -> str:
        return f"All {years} years" if r.months_lasted is None else duration(r.months_lasted)

    r = swp(d["corpus"], d["withdrawal"], d["rate"] / 100, d["years"], d["stepUp"] / 100)
    result = stats_html([("Total withdrawn", inr(r.withdrawn), ""), ("Balance left", inr(r.balance), ""),
                         ("Money lasts", lasts(r, d["years"]), "good" if r.months_lasted is None else "bad")])
    rows = []
    for w in (20000, 30000, 40000, 50000):
        row = [f"{inr(w)} a month"]
        for rate in (0.06, 0.08, 0.10):
            x = swp(d["corpus"], w, rate, 40)
            row.append("40+ years" if x.months_lasted is None else duration(x.months_lasted))
        rows.append(row)
    rs = swp(d["corpus"], d["withdrawal"], d["rate"] / 100, d["years"], 0.05)
    i = monthly_rate(d["rate"] / 100)
    intact = d["corpus"] * i / (1 + i)  # withdrawn at the start of the month, so the rest earns i and refills it
    body = f"""
<h2>What is an SWP?</h2>
<p>A systematic withdrawal plan (SWP) sells units of your mutual fund every month and pays the money to your bank
account. What you leave invested keeps earning, so a corpus can pay you for many years, which is why SWPs are popular
for retirement income.</p>
<h3>Worked example</h3>
<p>From {short_inr(d['corpus'])} earning 8% a year, withdrawing {inr(d['withdrawal'])} a month for {d['years']} years
pays out {inr(r.withdrawn)} and still leaves about <strong>{inr(r.balance)}</strong>. Raise the withdrawal by 5% a year to
keep up with inflation, though, and the money
{"still lasts all " + str(d['years']) + " years" if rs.months_lasted is None else "runs out after " + duration(rs.months_lasted)}.</p>
<h2>How long does {short_inr(d['corpus'])} last?</h2>
{table(["Monthly withdrawal", "6% return", "8% return", "10% return"], rows,
       "Flat withdrawals taken at the start of each month; the rest grows at the yearly return shown.")}
{rates_section(rates, rates.as_of)}
{faq([
    ("How does this SWP calculator work?",
     "Each month the withdrawal is taken first, then what is left grows for the month at the monthly rate equivalent "
     "to your yearly return. If you add a yearly increase, the withdrawal rises once every 12 months."),
    ("How much can I withdraw without running out?",
     f"If you withdraw no more than the corpus earns, it never runs out. At {d['rate']}% a year a corpus earns about "
     f"{pct(i, digits=2)} a month, so from {short_inr(d['corpus'])} about {inr(intact)} a month keeps it intact in "
     "this model. Real returns vary, so keep a margin, especially in equity funds."),
    ("Is an SWP taxed?",
     "Each withdrawal is a redemption of units, so tax applies to the gain part of every withdrawal, not to the whole "
     "amount. This calculator does not include tax."),
    ("Which funds suit an SWP?",
     "Many investors use hybrid or debt funds for steadier withdrawals. The table above shows what those categories "
     "returned; see the <a href='" + url('best/') + "'>best funds in each category</a>."),
])}"""
    return Calculator("swp-calculator", "swp", "SWP calculator",
                      "SWP Calculator: systematic withdrawal plan and how long your money lasts",
                      "Free SWP calculator: see how long a mutual fund corpus lasts with monthly withdrawals, with an "
                      "optional yearly increase.", "SWP calculator",
                      "Plan a monthly income from a mutual fund corpus and see how long it lasts.", d, result, body)


def _goal(rates: Rates, url) -> Calculator:
    d = {"target": 10000000, "years": 15, "rate": 12, "inflation": 0}
    future, need, once = goal(d["target"], d["rate"] / 100, d["years"], d["inflation"] / 100)
    result = stats_html([("Target", inr(future), ""), ("Monthly SIP needed", inr(need), "good"),
                         ("Or invest today", inr(once), ""), ("Total SIP invested", inr(need * d["years"] * 12), "")])
    rows = [[f"{y} years"] + [inr(goal(d["target"], r, y)[1]) for r in (0.10, 0.12, 0.15)] for y in (10, 15, 20, 25, 30)]
    inf_future, inf_need, _ = goal(d["target"], d["rate"] / 100, d["years"], 0.06)
    body = f"""
<h2>How much SIP do you need for ₹1 crore?</h2>
<p>At 12% a year, reaching ₹1 crore in {d['years']} years takes a SIP of about <strong>{inr(need)}</strong> a month,
{inr(need * d['years'] * 12)} invested in all. If you have the money now, about {inr(once)} invested once would get there
too.</p>
{table(["Time to goal", "10% return", "12% return", "15% return"], rows, "Monthly SIP needed to reach ₹1 crore.")}
<h2>Don't forget inflation</h2>
<p>A goal priced in today's rupees will cost more later. If something costs ₹1 crore today and prices rise 6% a year,
it costs about {short_inr(inf_future)} in {d['years']} years, and the SIP needed rises to {inr(inf_need)} a month. Enter an
inflation rate above to plan in today's money.</p>
<h2>How the goal calculator works</h2>
<p>It works the SIP calculator backwards: the monthly SIP needed is the target divided by what ₹1 a month grows to
over the period, with each instalment invested at the start of the month.</p>
<p class="mono">SIP = Target ÷ ([(1 + i)<sup>n</sup> − 1] / i × (1 + i))</p>
{rates_section(rates, rates.as_of)}
{faq([
    ("What return should I assume for a long-term goal?",
     "Equity funds suit goals ten or more years away; the table above shows their median past returns." + rate_hint(rates)),
    ("What if I already have some savings for the goal?",
     "Work out what your savings will grow to with the <a href='" + url('calculators/lumpsum-calculator/') + "'>lump sum "
     "calculator</a>, subtract it from the target, and enter the rest here."),
    ("Can I start smaller and increase my SIP later?",
     "Yes. A SIP that rises every year needs a lower first instalment; try the <a href='"
     + url('calculators/step-up-sip-calculator/') + "'>step-up SIP calculator</a>."),
])}"""
    return Calculator("goal-calculator", "goal", "Goal SIP calculator",
                      "Goal SIP Calculator: how much SIP for ₹1 crore or any target",
                      "Free goal calculator: find the monthly SIP or one-time investment you need to reach ₹1 crore or "
                      "any goal, adjusted for inflation.", "Goal SIP calculator",
                      "Find the monthly SIP you need to reach a target amount by a date.", d, result, body)


def build_calculators(rates: Rates, url: Callable[[str], str]) -> list[Calculator]:
    return [make(rates, url) for make in (_sip, _step_up, _lumpsum, _swp, _goal)]


def calc_widget(c: Calculator) -> str:
    return (f"<div class='js-calc' data-calc='{c.kind}' data-defaults='{esc(json.dumps(c.defaults))}'>"
            f"{c.result}</div>")
