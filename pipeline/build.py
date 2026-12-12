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
import bisect
import datetime as dt
import gzip
import hashlib
import html
import json
import re
import shutil
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from pipeline import amfi, warehouse
from pipeline.best import TOP_N, BestList, best_lists, plural_name
from pipeline.calculators import Calculator, build_calculators, calc_widget, category_rates
from pipeline.costs import crore, load_costs, ter_of
from pipeline.fetch import DATA_DIR, HISTORY_DIR, RAW_DIR
from pipeline.fmt import esc, inr, pct, slugify, tone
from pipeline.gains import RULES as TAX_RULES
from pipeline.gains import financial_year, fy_label, tax_class
from pipeline.newsletter import build_issue as build_newsletter
from pipeline.newsletter import email_html, web_html
from pipeline.quality import (
    FORWARD_DAYS,
    GAP_DAYS,
    MAX_AGE_DAYS,
    REASONS,
    RETURN_BOUNDS,
    exclusion_reason,
    history_profile,
    history_record,
    last_record,
    run_checks,
    update_history,
)
from pipeline.series import MAX_GAP_DAYS, add_years, clean_series, sip, trailing_return
from pipeline.versus import RISK_YEARS, ROLL_YEARS, Versus, build_versus, nav_file_reader

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DIST = ROOT / "dist"
SCHEME_NAMES = ROOT / "pipeline" / "scheme_names.txt.gz"   # full AMFI names saved before AMFI dropped them
SITE_NAME = "Fund Kundli"
CONTACT_EMAIL = "fundkundli@gmail.com"
OWNER_NAME = "Subham Saurabh"
OWNER_LINKEDIN = "https://www.linkedin.com/in/subham-saurabh77/"   # full profile URL; the About page links the name when set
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
    change1d: float | None = None
    cleaned: dict = field(default_factory=dict)
    ter: float | None = None          # total expense ratio of this plan, a fraction (0.0068 = 0.68%)
    aum: float | None = None          # scheme size, ₹ crore (average AUM over the latest quarter)
    ter_peer: tuple[float, float, float] | None = None  # (median TER of same-plan peers, share costlier, share cheaper)

    @property
    def name(self) -> str:
        return amfi.display_name(self.s)


# ---------------------------------------------------------------- universe and pairs

def today_ist() -> dt.date:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).date()


def select_universe(schemes: list[amfi.Scheme], dropped: Counter | None = None) -> dict[int, Fund]:
    """Active open-ended growth plans. dropped, if given, counts the schemes left out by quality.REASONS key."""
    # as_of is the latest date that has arrived. Liquid funds' advance weekend NAVs may be dated after it (see
    # quality.FORWARD_DAYS); dates further ahead are typos and are ignored.
    today = today_ist()
    dated = [s.nav_date for s in schemes if s.nav_date and s.nav_date <= today]
    as_of = max(dated)
    funds: dict[int, Fund] = {}
    for s in schemes:
        reason = exclusion_reason(s, as_of, today, ACTIVE_DAYS, amfi.is_special_class(s))
        if reason:
            if dropped is not None:
                dropped[reason] += 1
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

def load_history(funds: dict[int, Fund], parquet: Path) -> dict:
    """Merge the saved history with tonight's downloads.

    The saved history is never pruned to tonight's universe: a fund that drops out for a night (a bad file, a rule
    that misfires) keeps its years of history and gets it back when it returns. Readers filter to the universe.
    Returns row counts, how many saved NAVs AMFI has since changed (late corrections: the newer value wins), and how
    many funds now hold fewer NAVs than before (should always be 0)."""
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
    previous_rows = corrected = 0
    if parquet.exists():
        previous_rows, corrected = con.execute(f"""
            WITH newer AS (
                SELECT code, d, arg_max(nav, src) AS nav FROM (
                    SELECT code, nav, d, 1 AS src FROM ({history}) h
                    UNION ALL SELECT code, nav, d, 2 AS src FROM latest)
                WHERE nav > 0 AND d IS NOT NULL GROUP BY code, d)
            SELECT (SELECT count(*) FROM '{parquet}'),
                   (SELECT count(*) FROM '{parquet}' p JOIN newer n USING (code, d) WHERE abs(p.nav - n.nav) > 1e-6)
        """).fetchone()
    cutoff = (today_ist() + dt.timedelta(days=FORWARD_DAYS)).isoformat()
    if parquet.exists():
        con.execute(f"CREATE TABLE before AS SELECT code, count(*) AS n FROM '{parquet}' GROUP BY code")
    else:
        con.execute("CREATE TABLE before (code INTEGER, n BIGINT)")
    tmp = parquet.with_suffix(".tmp.parquet")
    con.execute(f"""
        COPY (
            SELECT code, d, arg_max(nav, src) AS nav FROM (   -- newest source wins for each (code, day)
                SELECT code, nav, d, 0 AS src FROM ({previous}) p        -- every fund ever kept, never pruned
                WHERE nav > 0 AND d IS NOT NULL AND d <= DATE '{cutoff}'
                UNION ALL
                SELECT code, nav, d, 1 AS src FROM ({history}) h         -- raw history: tonight's universe only
                WHERE code IN (SELECT code FROM universe) AND nav > 0 AND d IS NOT NULL AND d <= DATE '{cutoff}'
                UNION ALL
                SELECT code, nav, d, 2 AS src FROM latest
            )
            GROUP BY code, d
            ORDER BY code, d
        ) TO '{tmp}' (FORMAT parquet, COMPRESSION zstd)""")
    rows, universe_rows, retained = con.execute(f"""
        SELECT count(*), count(*) FILTER (WHERE code IN (SELECT code FROM universe)),
               count(DISTINCT code) FILTER (WHERE code NOT IN (SELECT code FROM universe))
        FROM '{tmp}'""").fetchone()
    shrunk = con.execute(f"""
        SELECT count(*) FROM before b
        LEFT JOIN (SELECT code, count(*) AS n FROM '{tmp}' GROUP BY code) a USING (code)
        WHERE coalesce(a.n, 0) < b.n""").fetchone()[0]
    tmp.replace(parquet)
    return {"rows": rows, "universe_rows": universe_rows, "retained_funds": retained, "shrunk": shrunk,
            "previous_rows": previous_rows, "corrected": corrected}


def iter_series(parquet: Path, codes):
    """Each fund's (code, dates, navs) for the given codes: the stored history also keeps funds outside tonight's universe."""
    con = duckdb.connect()
    con.execute("CREATE TABLE universe (code INTEGER)")
    con.executemany("INSERT INTO universe VALUES (?)", [(c,) for c in codes])
    cur = con.execute(f"SELECT code, d, nav FROM '{parquet}' WHERE code IN (SELECT code FROM universe) ORDER BY code, d")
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
    stats = {"spikes": 0, "splits": 0, "funds": 0, "spike_funds": 0, "gap_funds": 0}
    sip_start = add_years(as_of, -SIP_YEARS)
    for code, dates, navs in iter_series(parquet, funds):
        f = funds[code]
        dates, navs, rep = clean_series(dates, navs, etf=f.s.asset_class == "ETF" or "ETF" in f.s.category)
        stats["spikes"] += rep.spikes_removed
        stats["splits"] += len(rep.splits_adjusted) + len(rep.consolidations_adjusted)
        stats["funds"] += 1
        stats["spike_funds"] += rep.spikes_removed > 0
        stats["gap_funds"] += any((b - a).days > GAP_DAYS for a, b in zip(dates, dates[1:]))
        f.cleaned = {"spikes": rep.spikes_removed, "spike_dates": [d.isoformat() for d in rep.spike_dates], "splits": [(d.isoformat(), k) for d, k in rep.splits_adjusted],
                     "consolidations": [(d.isoformat(), k) for d, k in rep.consolidations_adjusted]}
        f.start = dates[0]
        if len(navs) > 1 and (dates[-1] - dates[-2]).days <= MAX_GAP_DAYS:
            f.change1d = navs[-1] / navs[-2] - 1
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


def ter_peers(funds: dict[int, Fund]) -> None:
    """For each fund with an expense ratio: the category median among the same plan type, and the share of those
    peers that cost more."""
    peers: dict[tuple, list[float]] = defaultdict(list)
    for f in funds.values():
        if f.ter is not None:
            peers[(f.cat_slug, f.s.plan or "")].append(f.ter)
    for f in funds.values():
        xs = peers.get((f.cat_slug, f.s.plan or ""), [])
        if f.ter is not None and len(xs) >= 5:
            n = len(xs) - 1
            f.ter_peer = (statistics.median(xs), sum(x > f.ter for x in xs) / n, sum(x < f.ter for x in xs) / n)


def median_of(xs) -> float | None:
    """Median of the values that exist, or None."""
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def wrap_words(text: str, width: int, lines: int = 2) -> list[str]:
    """Split text into at most `lines` lines of about `width` characters, for SVG labels."""
    out: list[str] = []
    for word in text.split():
        if out and len(out[-1]) + 1 + len(word) <= width:
            out[-1] += " " + word
        else:
            out.append(word)
    if len(out) > lines:
        out = out[:lines - 1] + [" ".join(out[lines - 1:])]
        if len(out[-1]) > width + 2:
            out[-1] = out[-1][:width].rstrip() + "…"
    return out


HERO_YEARS = 10


def hero_sip(funds: dict[int, Fund], series, as_of: dt.date) -> dict | None:
    """The home page's picture: ₹10,000 a month for 10 years in the biggest flexi cap fund (direct plan), month by
    month, with the same buying rules as series.sip()."""
    pool = [f for f in funds.values() if f.s.category == "Flexi Cap Fund" and f.s.plan == "Direct"
            and f.returns.get(HERO_YEARS) is not None]
    if not pool:
        return None
    f = max(pool, key=lambda f: (f.aum or 0, f.returns[HERO_YEARS]))
    dates, navs = series(f.s.code)
    start = add_years(as_of, -HERO_YEARS).replace(day=1)
    result = sip(dates, navs, SIP_MONTHLY, start, end=as_of)
    if result.installments < HERO_YEARS * 12 - 2 or result.xirr is None:
        return None
    points, units, invested = [], 0.0, 0.0
    y, m = start.year, start.month
    while (day := dt.date(y, m, 1)) <= as_of:
        i = bisect.bisect_left(dates, day)
        if i < len(dates) and (dates[i] - day).days <= MAX_GAP_DAYS:
            units += SIP_MONTHLY / navs[i]
            invested += SIP_MONTHLY
            points.append((day, units * navs[i], invested))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    points.append((as_of, result.value, result.invested))
    return {"fund": f, "start": start, "years": HERO_YEARS, "value": result.value, "invested": result.invested,
            "xirr": result.xirr, "points": points}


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

class Renderer:
    def __init__(self, base: str, site_url: str | None, as_of: dt.date, adsense: str | None = None,
                 agent_url: str | None = None):
        self.adsense = adsense
        self.agent_url = agent_url
        self.base = base if base.endswith("/") else base + "/"
        self.site_url = site_url.rstrip("/") if site_url else None
        self.as_of = as_of
        self.best_by_cat: dict[str, BestList] = {}  # set by build() before pages that link to the lists
        self.partners: list[dict] = []
        self.aum_period: str | None = None   # e.g. "July - September 2026", the quarter fund sizes average over
        self.newsletter_form: str | None = None  # Brevo sign-up form URL; none = no sign-up forms  # broker referral links from web/partners.json; none = no boxes
        self.layout = (WEB_DIR / "layout.html").read_text()
        # Cache-busting tag for CSS/JS URLs: GitHub Pages caches files for 10 minutes, and an old app.js
        # paired with new HTML (or the reverse) breaks pages right after a deploy.
        digest = hashlib.sha256()
        for f in sorted((WEB_DIR / "static").rglob("*")):
            if f.is_file():
                digest.update(f.read_bytes())
        self.version = digest.hexdigest()[:10]

    def url(self, path: str) -> str:
        return self.base + path.lstrip("/")

    def page(self, path: str, title: str, description: str, body: str, page_type: str, extra: dict | None = None) -> str:
        canonical = f'<link rel="canonical" href="{esc(self.site_url + self.url(path))}">' if self.site_url else ""
        if page_type == "404":  # served with status 200 at /404.html: keep it out of search results
            canonical = '<meta name="robots" content="noindex">'
        data = {"base": self.base, "page": page_type, "asOf": self.as_of.isoformat(), **(extra or {})}
        if self.agent_url:
            data["agent"] = self.agent_url
        out = self.layout
        for key, value in {
            "{{title}}": esc(title),
            "{{description}}": esc(description),
            "{{canonical}}": canonical,
            "{{base}}": esc(self.base),
            "{{v}}": self.version,
            "{{site_name}}": esc(SITE_NAME),
            "{{contact}}": esc(CONTACT_EMAIL),
            "{{as_of}}": self.as_of.strftime("%d %b %Y"),
            "{{year}}": str(self.as_of.year),
            "{{page_data}}": esc(json.dumps(data)),
            "{{head_extra}}": self.head_extra(),
            # One sign-up form per page: the footer form only where the page has none of its own.
            "{{newsletter}}": "" if "js-subscribe" in body else self.subscribe_form("foot"),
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
        chat = ""
        if self.agent_url:
            chat = """
<h2>Kundli Baba chat</h2>
<p>If you use the Kundli Baba chat assistant, the messages you type, the chat so far and the fund page you are on
are sent to our server (a Cloudflare Worker), which passes them to an AI model to write a reply: Cloudflare Workers
AI, or Anthropic's Claude if we switch to it. Your IP address is used briefly to limit how many messages one
visitor can send. We do not store chats; the conversation is kept only in your browser tab and is cleared when you
close it. Don't type personal details such as your PAN, bank or folio numbers into the chat.</p>"""
        newsletter = ""
        if self.newsletter_form:
            newsletter = """
<h2>Weekly email</h2>
<p>If you subscribe to the weekly email, your email address is stored by our email provider, Brevo (Sendinblue SAS),
to send it to you. You confirm your address once, and every email has an unsubscribe link. Brevo may record whether
an email was opened or a link clicked. We don't share your address with anyone else.</p>"""
        referrals = ""
        if self.partners:
            referrals = f"""
<h2>Referral links</h2>
<p>Some pages link to investment platforms ({esc(", ".join(p["name"] for p in self.partners))}) with a referral code.
If you open an account through one of these links, the platform may pay {SITE_NAME} a fee and may record that you came
from this site. You pay nothing extra, and these links never affect the data, returns or rankings shown here.</p>"""
        body = f"""
<h1>Privacy policy</h1>
<p class="muted">Last updated {self.as_of:%d %B %Y}</p>
<h2>What we collect</h2>
<p>{SITE_NAME} has no accounts and no sign-up. Searches, calculator inputs and comparisons run entirely in your
browser; they are never sent to us (the optional AI chat is the exception, described below). The portfolio
check-up reads your account statement inside your browser and never uploads it; the funds and amounts it finds are
saved only in your browser's local storage until you clear them. The site is served by GitHub Pages, which may keep standard server logs
(such as IP address and browser type) for security, as described in
<a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement" rel="nofollow">
GitHub's privacy statement</a>.</p>
{chat}
{newsletter}
{ads}
{referrals}
<h2>Data sources</h2>
<p>Fund data comes from the Association of Mutual Funds in India (AMFI). We do not collect data about your
investments.</p>
<h2>Contact</h2>
<p>Questions about this policy: <a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>.</p>"""
        return self.page("privacy/", f"Privacy policy | {SITE_NAME}",
                         (f"How {SITE_NAME} handles your data: your portfolio stays in your browser, "
                          "what cookies ads use and how to opt out."), body, "privacy")

    def subscribe_form(self, where: str) -> str:
        """Email sign-up posting to the Brevo form (double opt-in: Brevo emails a confirmation link)."""
        if not self.newsletter_form:
            return ""
        return f"""
<form class="subscribe subscribe-{where} js-subscribe" action="{esc(self.newsletter_form)}" method="post" novalidate>
  <div class="subscribe-copy"><strong>Fund Kundli weekly</strong><span>How funds moved this week, category leaders and
  one useful tool. Free, every Saturday. Unsubscribe any time.</span></div>
  <div class="subscribe-row">
    <input class="form-control" type="email" name="EMAIL" required placeholder="you@example.com" aria-label="Email address" autocomplete="email">
    <input type="text" name="email_address_check" value="" tabindex="-1" autocomplete="off" aria-hidden="true" class="hp">
    <input type="hidden" name="locale" value="en">
    <button class="btn btn-grad" type="submit">Subscribe</button>
  </div>
  <p class="subscribe-msg small mb-0" aria-live="polite"></p>
</form>"""

    def newsletter_page(self, issue) -> str:
        latest = ""
        if issue:
            latest = f"""
<section class="card">
  <div class="card-head"><h2>This week's issue</h2><span class="muted small">NAVs to {issue.as_of:%d %b %Y}</span></div>
  <p class="lead mt-0">{esc(issue.subject)}</p>
  <article class="prose issue">{web_html(issue)}</article>
</section>"""
        body = f"""
<header class="page-head">
  <h1>Fund Kundli <span class="grad">weekly</span></h1>
  <p class="lead">One short email every Saturday: how each fund category moved, the biggest movers, the current
  category leaders and one tool worth trying. Every number comes from official AMFI data.</p>
</header>
{self.subscribe_form("page") or '<p class="callout">Sign-ups open soon. Meanwhile, this page shows each week’s issue.</p>'}
{latest}
<p class="note">Free. We use Brevo to send the email; you confirm your address once, and every email has an
unsubscribe link. We never share your address.</p>"""
        return self.page("newsletter/", f"Weekly mutual fund newsletter | {SITE_NAME}",
                         "A free weekly email on Indian mutual funds: category moves, biggest movers and category "
                         "leaders, from official AMFI data.", body, "newsletter")

    def partner_box(self, heading: str, text: str) -> str:
        """Referral links to platforms that sell direct plans, with the disclosure beside them.
        Kept off best-funds pages so a paid link never sits next to a ranking."""
        if not self.partners:
            return ""
        links = []
        for p in self.partners:
            note = f"<span>{esc(p['note'])}</span>" if p.get("note") else ""
            links.append(f"<a class='partner' href='{esc(p['url'])}' target='_blank' rel='sponsored noopener'>"
                         f"<strong>{esc(p['name'])}</strong>{note}</a>")
        links = "".join(links)
        return f"""
<section class="card partners" data-nosnippet>
  <div class="card-head"><h2>{heading}</h2></div>
  <p class="muted">{text}</p>
  <div class="partner-row">{links}</div>
  <p class="note mb-0">Referral links: {SITE_NAME} may earn a fee if you open an account through them, at no cost to you.
  It never affects the data, returns or rankings on this site.</p>
</section>"""

    def about(self, n_funds: int) -> str:
        owner = (f'<a href="{OWNER_LINKEDIN}" rel="noopener" target="_blank">{OWNER_NAME}</a>'
                 if OWNER_LINKEDIN else OWNER_NAME)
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
<p>Every night's checks, and everything the build left out or corrected, are on the
<a href="{self.url('data-quality/')}">data quality report</a>.</p>
<h2>Not investment advice</h2>
<p>{SITE_NAME} is an independent project, not affiliated with AMFI, SEBI or any fund house, and not a SEBI-registered
adviser. Past returns do not predict future returns. Talk to a registered adviser before you invest.</p>
<h2>Who runs it</h2>
<p>{SITE_NAME} is built and run by {owner}, as an independent project.</p>
<h2>Contact</h2>
<p>Found a wrong number, or want a feature? Write to <a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>.</p>"""
        return self.page("about/", f"About {SITE_NAME}", f"How {SITE_NAME} calculates fund returns and where the data comes from.",
                         body, "about")

    def contact(self) -> str:
        body = f"""
<h1>Contact us</h1>
<p class="lead">Found a wrong number, want a feature, or have a question about the site? Write to us.</p>
<div class="contact-card">
  <div class="contact-label">Email</div>
  <a class="contact-email" href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>
  <div><a class="btn btn-grad" href="mailto:{CONTACT_EMAIL}?subject={SITE_NAME}">Email us</a></div>
</div>
<p class="text-muted mt-4">We read every message. We can't give personal investment
advice: for that, talk to a SEBI-registered adviser.</p>"""
        return self.page("contact/", f"Contact {SITE_NAME}",
                         (f"How to reach {SITE_NAME}: email {CONTACT_EMAIL} to report a data error, suggest a feature "
                         "or ask about the site."),
                         body, "contact")

    @staticmethod
    def trend_chart(title: str, trend: list[dict], key: str, unit: str, fmt=lambda v: f"{v:,}", line: bool = False) -> str:
        """One measure across builds, newest on the right, hover for the value. Counts per build are bars from zero;
        a level (line=True) is a line on a tight scale, so a 5% drop shows."""
        pts = [(r["built"], r[key]) for r in trend if r.get(key) is not None]
        if not pts:
            return ""
        w, h, top = 300, 80, max(v for _, v in pts) or 1
        slot = min(w / len(pts), 22)
        bw = max(slot - 2, slot * 0.6)
        x0 = w - slot * len(pts)
        bars = []
        if line:
            lo, hi = min(v for _, v in pts), max(v for _, v in pts)
            pad = max((hi - lo) * 0.15, hi * 0.002, 1)
            lo, hi = lo - pad, hi + pad

            def xy(i, v):
                return x0 + (i + 0.5) * slot, 4 + (h - 8) * (1 - (v - lo) / (hi - lo))
            path = " ".join(f"{'M' if i == 0 else 'L'}{xy(i, v)[0]:.1f},{xy(i, v)[1]:.1f}" for i, (_, v) in enumerate(pts))
            bars.append(f"<path class='qt-line' d='{path}' vector-effect='non-scaling-stroke'/>")
            for i, (day, v) in enumerate(pts):
                x, y = xy(i, v)
                label = f"{dt.date.fromisoformat(day):%d %b %Y}: {fmt(v)} {unit}"
                bars.append(f"<g><rect class='qt-hit' x='{x0 + i * slot:.1f}' y='0' width='{slot:.1f}' height='{h}'/>"
                            f"<line class='qt-dot' x1='{x:.1f}' x2='{x:.1f}' y1='{y:.1f}' y2='{y:.1f}' vector-effect='non-scaling-stroke'/>"
                            f"<title>{esc(label)}</title></g>")
        for i, (day, v) in enumerate([] if line else pts):
            bh = max(v / top * (h - 4), 1.5 if v else 0)
            x, y = x0 + i * slot + (slot - bw) / 2, h - bh
            label = f"{dt.date.fromisoformat(day):%d %b %Y}: {fmt(v)} {unit}"
            bars.append(f"<g><rect class='qt-hit' x='{x0 + i * slot:.1f}' y='0' width='{slot:.1f}' height='{h}'/>"
                        f"<path class='qt-bar' d='M{x:.1f},{h} V{y + min(2, bh / 2):.1f} q0,-{min(2, bh / 2):.1f} {min(2, bw / 2):.1f},-{min(2, bh / 2):.1f} "
                        f"H{x + bw - min(2, bw / 2):.1f} q{min(2, bw / 2):.1f},0 {min(2, bw / 2):.1f},{min(2, bh / 2):.1f} V{h} Z'/>"
                        f"<title>{esc(label)}</title></g>")
        first, last = dt.date.fromisoformat(pts[0][0]), dt.date.fromisoformat(pts[-1][0])
        base = "" if line else f"<line class='qt-base' x1='0' x2='{w}' y1='{h + .5}' y2='{h + .5}'/>"
        return f"""
<figure class="qt">
  <figcaption><span>{esc(title)}</span><strong class="mono">{fmt(pts[-1][1])}</strong></figcaption>
  <svg viewBox="0 0 {w} {h + 1}" preserveAspectRatio="none" role="img" aria-label="{esc(title)}, last {len(pts)} builds">{base}{"".join(bars)}</svg>
  <div class="qt-axis"><span>{first:%d %b}</span><span>{last:%d %b}</span></div>
</figure>"""

    def trend_section(self, trend: list[dict]) -> str:
        if len(trend) < 2:
            start = dt.date.fromisoformat(trend[0]["built"]) if trend else self.as_of
            return f"""
<section class="card">
<div class="card-head"><h2>Trend</h2></div>
<p class="muted mb-0">Every build saves these numbers to a history file, starting {start:%d %b %Y}. Charts of funds,
new NAV rows, AMFI's late corrections and build time appear here after the next nightly build. If a check fails, the
build opens a GitHub issue automatically and closes it when the checks pass again.</p>
</section>"""
        charts = "".join([
            self.trend_chart("Funds on the site", trend, "funds", "funds", line=True),
            self.trend_chart("New NAV rows per build", trend, "newRows", "rows"),
            self.trend_chart("NAVs corrected by AMFI after publishing", trend, "corrected", "corrections"),
            self.trend_chart("Build time", trend, "seconds", "seconds", fmt=lambda v: f"{v:.0f}s"),
        ])
        recent = trend[-14:][::-1]

        def cell(v):
            return "–" if v is None else f"{v:,}"
        rows = "".join(
            f"<tr><td class='mono'>{dt.date.fromisoformat(r['built']):%d %b %Y}</td>"
            f"<td><span class='qc {'qc-ok' if not r['failed'] else 'qc-warn'}'>{r['passed']}/{r['checks']}</span>"
            + (f" <span class='muted small'>{esc(', '.join(r['failed']))}</span>" if r["failed"] else "") + "</td>"
            f"<td class='num'>{r['funds']:,}</td><td class='num'>{cell(r.get('newRows'))}</td>"
            f"<td class='num'>{cell(r.get('corrected'))}</td><td class='num'>{r['seconds']:.0f}s</td></tr>" for r in recent)
        return f"""
<section class="card">
<div class="card-head"><h2>Trend</h2><span class="muted small">{len(trend)} builds since {dt.date.fromisoformat(trend[0]['built']):%d %b %Y}</span></div>
<p class="muted">Each build saves these numbers to a history file. A failing check opens a GitHub issue automatically,
which is closed again when the checks pass. Hover a chart for each build's value.</p>
<div class="qtrend">{charts}</div>
<div class="table-wrap mt-3"><table class="table align-middle mb-0"><thead><tr><th>Build</th><th>Checks</th><th class='num'>Funds</th>
<th class='num'>New rows</th><th class='num'>AMFI corrections</th><th class='num'>Time</th></tr></thead><tbody>{rows}</tbody></table></div>
</section>"""

    def quality_page(self, q: dict, funds: dict[int, Fund], trend: list[dict] | None = None) -> str:
        h, u, cl, c = q["history"], q["universe"], q["cleaning"], q["costs"]
        checks = q["checks"]
        passed = sum(x.ok for x in checks)
        n = u["kept"]

        def tile(label: str, value: str, sub: str) -> str:
            return (f"<div class='col-6 col-lg-3'><div class='kpi h-100'><div class='kpi-label'>{label}</div>"
                    f"<div class='kpi-value'>{value}</div><div class='kpi-sub'>{sub}</div></div></div>")

        tiles = "".join([
            tile("Checks passed", f"{passed} of {len(checks)}", "Run on every nightly build"),
            tile("NAV rows", f"{h['rows'] / 1e6:.2f}M", f"{h['first']:%b %Y} to {h['last']:%d %b %Y}"),
            tile("Funds", f"{n:,}", f"from {u['amfi']:,} schemes in AMFI's file"),
            tile("Fixes applied", f"{cl['spikes'] + cl['splits']:,}", f"{cl['spikes']:,} spikes, {cl['splits']:,} splits and consolidations"),
        ])

        check_rows = "".join(
            f"<tr><td><span class='qc {'qc-ok' if x.ok else 'qc-warn'}'>{'Pass' if x.ok else 'Warn'}</span></td>"
            f"<td><strong>{esc(x.name)}</strong><div class='muted small'>{esc(x.detail)}</div></td></tr>" for x in checks)

        funnel = [f"<tr><td>Schemes in AMFI's daily NAV file</td><td class='num'>{u['amfi']:,}</td></tr>"]
        for key, label in REASONS.items():
            k = u["dropped"].get(key, 0)
            if k:
                funnel.append(f"<tr><td class='qf-out'>− {esc(label.format(active_days=ACTIVE_DAYS, forward_days=FORWARD_DAYS))}</td>"
                              f"<td class='num'>−{k:,}</td></tr>")
        funnel.append(f"<tr class='qf-total'><td>Funds on this site</td><td class='num'>{n:,}</td></tr>")

        top = max(k for _, k in h["by_year"]) if h["by_year"] else 1
        year_rows = "".join(
            f"<tr><td>{y}</td><td class='qbar-cell'><span class='qbar' style='width:{k / top * 100:.1f}%'></span></td>"
            f"<td class='num'>{k:,}</td></tr>" for y, k in h["by_year"])

        events = []
        for f in funds.values():
            for kind, key in (("Split", "splits"), ("Consolidation", "consolidations")):
                for d, k in f.cleaned.get(key, []):
                    events.append((d, f, kind, k))
        events.sort(key=lambda e: (e[0], e[1].name), reverse=True)
        event_rows = "".join(
            f"<tr><td class='mono'>{dt.date.fromisoformat(d):%d %b %Y}</td><td><a href='{self.url(f'fund/{f.slug}/')}'>{esc(f.name)}</a> <span class='muted small mono'>#{f.s.code}</span></td>"
            f"<td>{kind}</td><td class='num'>{k:,}-to-1</td></tr>" for d, f, kind, k in events)
        events_html = (f"""
<div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Date</th><th>Fund</th><th>Event</th><th class='num'>Ratio</th></tr></thead>
<tbody>{event_rows}</tbody></table></div>""" if events else "<p class='muted'>No splits or consolidations found.</p>")

        sp = q["spans"]
        corrected = (q.get("loaded") or {}).get("corrected")
        late = f": tonight AMFI had changed <strong>{corrected:,}</strong> NAVs it had already published" if corrected else ""
        cost_period = f" (average for {esc(c['aum_period'])})" if c.get("aum_period") else ""
        t = q["timing"]
        dbt_html = ""
        if q.get("dbt"):
            d = q["dbt"]
            marts = "".join(
                f"<tr><td><a href='{self.url(f'data/marts/{m}.parquet')}' class='mono'>{m}</a></td><td class='num'>{k:,}</td></tr>"
                for m, k in d.get("marts", {}).items())
            dbt_html = f"""
<section class="card">
<div class="card-head"><h2>SQL models (dbt)</h2><span class="muted small">{d['models']} models · {d['passed']} of {d['tests']} tests pass · {d['seconds']:.0f}s</span></div>
<p class="muted">Python finds the corrections, because that means walking along each fund's series. A dbt project then
applies them in SQL (DuckDB) and builds the analytical tables in layers: <strong>staging</strong> (the stored data,
renamed), <strong>intermediate</strong> (NAVs with corrections applied) and <strong>marts</strong> (returns, category
statistics, direct against regular). Its tests check keys, relationships and allowed values, and one reconciles
dbt's returns with the Python pipeline's for every fund: two independent implementations that must agree to within a
hundred-thousandth of a percentage point.</p>
<p class="muted"><a href="{self.url('dbt/')}">Browse the models, tests and lineage graph (dbt docs)</a>. The marts are
published as Parquet files:</p>
<div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Table</th><th class='num'>Rows</th></tr></thead><tbody>{marts}</tbody></table></div>
</section>"""
        body = f"""
<div class="page-head">
<h1>Data quality report</h1>
<p class="lead">What tonight's build loaded, left out and corrected, and the checks it ran before publishing. Every
number here is measured on the data behind the site, NAVs to {q['as_of']:%d %b %Y}, and the page is rebuilt every night.</p>
</div>
<div class="row g-3 kpis mb-4">{tiles}</div>
{self.trend_section(trend or [])}

<section class="card">
<div class="card-head"><h2>Checks</h2><span class="muted small">Built {q['built']:%d %b %Y}</span></div>
<div class="table-wrap"><table class="table align-middle mb-0 qc-table"><tbody>{check_rows}</tbody></table></div>
</section>

{dbt_html}
<section class="card">
<div class="card-head"><h2>From AMFI's file to the site</h2></div>
<p class="muted">AMFI's file lists every plan and option of every scheme. Only plans an investor can still buy and
whose NAV shows the full return are kept: open-ended growth plans with a NAV in the last {ACTIVE_DAYS} days.</p>
<div class="table-wrap"><table class="table align-middle mb-0 qf"><tbody>{"".join(funnel)}</tbody></table></div>
<p class="muted small mt-3 mb-0">{u['pairs']:,} schemes have both a direct and a regular plan, paired so each fund page can
show what the regular plan costs. Groups that can't be paired with certainty are left unpaired, never guessed.</p>
</section>

<section class="card">
<div class="card-head"><h2>NAV history</h2><span class="muted small">{h['rows']:,} rows · {h['funds']:,} funds</span></div>
<p class="muted">Daily NAVs back to January 2013, when direct plans started. Each night the last 30 days are read again
so late corrections from AMFI replace the old values; when two sources give a NAV for the same fund and day, the newest
wins{late}. {sp[1]:,} funds have at least a year of history, {sp[5]:,} at least 5 years and {sp[10]:,} at least 10.</p>
<div class="table-wrap qyears"><table class="table align-middle mb-0"><thead><tr><th>Year</th><th></th><th class='num'>NAV rows</th></tr></thead>
<tbody>{year_rows}</tbody></table></div>
</section>

<section class="card">
<div class="card-head"><h2>Corrections</h2></div>
<ul>
<li><strong>{cl['spikes']:,} one-day spikes removed</strong> in {cl['spike_funds']:,} funds: a NAV that jumps or drops by
40% or more and comes straight back the next day is a typing error, not a market move.</li>
<li><strong>{cl['splits']:,} unit splits and consolidations adjusted</strong>: when a fund splits its units (the NAV
falls to a tenth, a hundredth or a thousandth overnight) or consolidates them (the NAV jumps by the same factors), the
earlier NAVs are rescaled so returns measure the investment, not the number of units. Each one is listed below.</li>
<li><strong>{cl['gap_funds']:,} funds have a gap of more than {GAP_DAYS} days</strong> somewhere in their history. No
values are invented for the gap; a return is only quoted when there is a NAV within {MAX_GAP_DAYS} days of its start date.</li>
</ul>
{events_html}
</section>

<section class="card">
<div class="card-head"><h2>Matching costs and sizes</h2></div>
<p class="muted mb-0">Expense ratios and fund sizes come from separate AMFI files that name schemes differently from the NAV
file. Names are normalised (plan and option words removed) and matched, and sizes are joined across a scheme's direct
and regular plans. Expense ratios were matched for <strong>{c['ter']:,} of {n:,}</strong> funds
({c['ter'] / max(n, 1):.1%}), and fund sizes for <strong>{c['aum']:,}</strong> ({c['aum'] / max(n, 1):.1%}){cost_period}.
A fund that can't be matched shows no figure rather than a guess.</p>
</section>

<p class="muted small">Tonight's build read the history in {t['history']:.0f}s, cleaned and analysed every fund in
{t['analyse']:.0f}s, and took {t['total']:.0f}s in all up to this page. The same numbers are published as
<a href="{self.url('data/quality.json')}">data/quality.json</a>. Spot a problem? <a href="{self.url('contact/')}">Tell us</a>.</p>"""
        return self.page("data-quality/", f"Data quality report · {SITE_NAME}",
                         f"How {SITE_NAME} checks and cleans AMFI's NAV data every night: checks run, schemes left out, "
                         "splits and errors corrected.", body, "data-quality")

    # ------------------------------------------------------------ shared bits

    def chip(self, text: str, cls: str = "") -> str:
        return f"<span class='chip {cls}'>{esc(text)}</span>"

    def kpi_tiles(self, f: Fund) -> str:
        tiles = []
        for y in PERIODS:
            r, rank = f.returns.get(y), f.ranks.get(y)
            sub = f"Rank {rank[0]} of {rank[1]}" if rank else "Not enough history"
            tiles.append(f"<div class='col-6 col-md-4 col-xl-2'><div class='kpi h-100'><div class='kpi-label'>{y}Y return</div>"
                         f"<div class='kpi-value {tone(r)}'>{pct(r)}</div><div class='kpi-sub'>{sub}</div></div></div>")
        if f.ter is not None:
            sub = f"Category median {pct(f.ter_peer[0], digits=2)}" if f.ter_peer else "A year, taken from the NAV"
            tiles.append(f"<div class='col-6 col-md-4 col-xl-2'><div class='kpi h-100'><div class='kpi-label'>Expense ratio</div>"
                         f"<div class='kpi-value'>{pct(f.ter, digits=2)}</div><div class='kpi-sub'>{sub}</div></div></div>")
        if f.aum is not None:
            tiles.append(f"<div class='col-6 col-md-4 col-xl-2'><div class='kpi h-100'><div class='kpi-label'>Fund size</div>"
                         f"<div class='kpi-value kpi-size'>{crore(f.aum)}</div><div class='kpi-sub'>Average, {esc(self.short_quarter())}</div></div></div>")
        return "<div class='row g-3 kpis'>" + "".join(tiles) + "</div>"

    def short_quarter(self) -> str:
        """'July - September 2026' -> 'Jul–Sep 2026'."""
        m = re.fullmatch(r"(\w{3})\w* - (\w{3})\w* (\d{4})", self.aum_period or "")
        return f"{m[1]}–{m[2]} {m[3]}" if m else (self.aum_period or "")

    def cost_paragraph(self, f: Fund, pair: Fund | None) -> str:
        """One paragraph on what the fund costs, for the fund page."""
        if f.ter is None:
            return ""
        s = f"{esc(f.name)} charges <strong>{pct(f.ter, digits=2)}</strong> a year (total expense ratio), taken out of the NAV"
        if f.ter_peer:
            med, costlier, cheaper = f.ter_peer
            plan = (f.s.plan or "single-plan").lower()
            s += f", against a median of {pct(med, digits=2)} for {plan} plans in the {esc(f.s.category)} category"
            if costlier >= 0.995:
                s += ": the lowest of them all"
            elif cheaper >= 0.995:
                s += ": the highest of them all"
            else:
                s += (f": cheaper than {costlier:.0%} of them" if f.ter <= med
                      else f": costlier than {cheaper:.0%} of them")
        s += "."
        if pair and pair.ter is not None and f.ter is not None and f.s.plan in ("Direct", "Regular"):
            d, r = (f, pair) if f.s.plan == "Direct" else (pair, f)
            if r.ter > d.ter:
                s += (f" The regular plan costs {pct(r.ter, digits=2)}, {(r.ter - d.ter) * 100:.2f} points more a year "
                      f"than the direct plan's {pct(d.ter, digits=2)}: on ₹10 lakh that is about "
                      f"{inr((r.ter - d.ter) * 1_000_000)} a year, before compounding.")
        if f.aum is not None:
            s += f" The fund manages about {crore(f.aum)} across all its plans (average for {esc(self.short_quarter())})."
        return f"<section class='card'><div class='card-head'><h2>Costs and size</h2></div><p class='muted mb-0'>{s}</p></section>"

    # ---------------------------------------------------------------- fund kundli
    # A North Indian birth chart: a square, its two diagonals and the diamond joining the side midpoints make 12
    # houses, numbered anticlockwise from the top centre. Each house holds a real number that fits its meaning.
    KUNDLI_SPOTS = ((180, 92), (90, 30), (38, 90), (90, 180), (38, 270), (90, 332),
                    (180, 270), (270, 332), (322, 270), (270, 180), (322, 90), (270, 30))
    KUNDLI_SIDES = (3, 5, 9, 11)   # narrow side houses: the meaning goes above, its detail below the value

    def kundli_houses(self, f: Fund, pair: Fund | None) -> list[tuple[str, list[str], str]]:
        """(house meaning, value lines, tone class) for the 12 houses, house 1 first."""
        def ret(y):
            r = f.returns.get(y)
            return [pct(r)] if r is not None else ["–"], tone(r) if r is not None else ""

        rank_y = next((y for y in (3, 5, 1) if f.ranks.get(y)), None)
        rank = [f"#{f.ranks[rank_y][0]} of {f.ranks[rank_y][1]}", f"{rank_y}Y"] if rank_y else ["–"]
        if f.start and f.start > dt.date(2013, 1, 15):
            age = [f"{(self.as_of - f.start).days / 365.25:.1f} yrs"]
        else:
            age = [f"{self.as_of.year - 2013}+ yrs"]
        twin = (f"{pair.s.plan} plan" if pair and pair.s.plan else "None")
        cat = re.sub(r"\s+Fund$", "", f.s.category or "–")
        r1, t1 = ret(1)
        r5, t5 = ret(5)
        r10, t10 = ret(10)
        today = ([pct(f.change1d, signed=True, digits=2)], tone(f.change1d)) if f.change1d is not None else (["–"], "")
        sip_val = [inr(f.sip5)] if f.sip5 is not None else ["–"]
        return [
            ("Lagna · self", wrap_words(cat, 15), "k-strong"),
            ("Wealth · size", [crore(f.aum)] if f.aum is not None else ["–"], ""),
            ("Courage · 1Y", r1, t1),
            ("Home · AMC", wrap_words(re.sub(r"\s+Mutual Fund$", "", f.s.amc or "–"), 13), ""),
            ("Progeny · SIP", sip_val, ""),
            ("Rivals · rank", rank, ""),
            ("Partner · twin", [twin], ""),
            ("Longevity", age, ""),
            ("Fortune · 10Y", r10, t10),
            ("Career · 5Y", r5, t5),
            ("Gains · today", today[0], today[1]),
            ("Losses · TER", [pct(f.ter, digits=2)] if f.ter is not None else ["–"], ""),
        ]

    def kundli_svg(self, houses: list[tuple[str, list[str], str]], label: str) -> str:
        parts = []
        for n, ((x, y), (meaning, lines, cls)) in enumerate(zip(self.KUNDLI_SPOTS, houses), start=1):
            big = n in (1, 4, 7, 10)
            detail = ""
            if n in self.KUNDLI_SIDES and " · " in meaning:
                meaning, detail = meaning.split(" · ", 1)
            top = y - (9 if len(lines) > 1 or detail else 3) - (4 if big else 0)
            parts.append(f'<text class="k-num" x="{x}" y="{top - 13}">{n}</text>' if big else "")
            parts.append(f'<text class="k-label" x="{x}" y="{top}">{esc(meaning)}</text>')
            for i, line in enumerate(lines):
                parts.append(f'<text class="k-val {"k-big " if big else ""}{cls}" x="{x}" y="{top + 16 + i * 15}">'
                             f'{esc(line)}</text>')
            if detail:
                parts.append(f'<text class="k-label" x="{x}" y="{top + 16 + len(lines) * 15 - 1}">{esc(detail)}</text>')
        return f"""<svg class="kundli" viewBox="-4 -4 368 368" role="img" aria-label="{esc(label)}">
<defs><linearGradient id="kg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0891b2"/><stop offset=".55" stop-color="#6366f1"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs>
<rect class="k-bg" x="0" y="0" width="360" height="360" rx="6"/>
<path class="k-diamond" d="M180 0L360 180L180 360L0 180Z"/>
<path class="k-lines" d="M0 0H360V360H0Z M0 0L360 360 M360 0L0 360 M180 0L360 180L180 360L0 180Z"/>
{"".join(parts)}</svg>"""

    def kundli_reading(self, f: Fund) -> list[str]:
        """Plain-English lines read off the chart, each from a real number."""
        out = []
        y = next((y for y in (5, 3) if f.ranks.get(y)), None)
        if y:
            pos, n = f.ranks[y]
            if n >= 8 and pos <= max(1, n // 4):
                out.append(f"<strong>Strong career.</strong> Ranks {pos} of {n} in its category on {y}-year return.")
            elif n >= 8 and pos > n - n // 4:
                out.append(f"<strong>Weak career.</strong> Ranks {pos} of {n} in its category on {y}-year return.")
            else:
                out.append(f"<strong>Steady career.</strong> Ranks {pos} of {n} in its category on {y}-year return.")
        if f.ter is not None and f.ter_peer:
            med, costlier, cheaper = f.ter_peer
            if f.ter <= med:
                out.append(f"<strong>Light on losses.</strong> Its {pct(f.ter, digits=2)} expense ratio is cheaper than "
                           f"{costlier:.0%} of similar plans.")
            else:
                out.append(f"<strong>Heavy on losses.</strong> Its {pct(f.ter, digits=2)} expense ratio is costlier than "
                           f"{cheaper:.0%} of similar plans.")
        if f.start and f.start > dt.date(2013, 1, 15):
            yrs = (self.as_of - f.start).days / 365.25
            if yrs < 3:
                out.append(f"<strong>Young chart.</strong> Only {yrs:.1f} years of NAVs, so judge it with care.")
            else:
                out.append(f"<strong>Proven life.</strong> {yrs:.0f} years of NAV history.")
        else:
            out.append("<strong>Long life.</strong> NAV history from 2013, through more than one market fall.")
        if f.s.plan == "Regular":
            out.append("<strong>A costly partner.</strong> This regular plan pays a distributor every year; "
                       "its direct twin holds the same investments for less.")
        return out

    def kundli_card(self, f: Fund, pair: Fund | None) -> str:
        return self.kundli_section("Fund", self.kundli_houses(f, pair), self.kundli_reading(f),
                                   f"Fund kundli for {f.name}", "Its numbers, laid out like a birth chart")

    def kundli_section(self, who: str, houses, reading: list[str], label: str, sub: str) -> str:
        items = "".join(f"<li>{line}</li>" for line in reading)
        return f"""
<section class="card kundli-card" id="kundli">
  <div class="card-head"><h2>{who} <span class="grad">kundli</span></h2><span class="muted small">{sub}</span></div>
  <div class="kundli-wrap">{self.kundli_svg(houses, label)}
  <div class="kundli-reading"><div class="eyebrow mb-2">The reading</div><ul>{items}</ul>
  <p class="note mb-0">The chart is for fun; the numbers are real, from AMFI data to {self.as_of:%d %b %Y}. Past returns
  don't predict future ones, and no planet moves a NAV.</p></div></div>
</section>"""

    @staticmethod
    def regular_gap(group: list[Fund], by_code: dict[int, Fund]) -> float | None:
        """Median extra expense ratio of the regular plans over their direct twins, for the direct plans in group."""
        return median_of(by_code[f.pair].ter - f.ter for f in group
                         if f.s.plan == "Direct" and f.pair in by_code and f.ter is not None
                         and by_code[f.pair].ter is not None)

    def group_houses(self, group: list[Fund], by_code: dict[int, Fund], lagna: list[str], rivals: list[str]):
        """The 12 houses for a group of funds (a category, or a top-10 list): medians, so each fund counts once."""
        med = median_of

        def ret(y):
            r = med(f.returns.get(y) for f in group)
            return ([pct(r)] if r is not None else ["–"]), tone(r)

        gap = self.regular_gap(group, by_code)
        size = sum(f.aum for f in group if f.aum)
        sip_m = med(f.sip5 for f in group)
        ter_m = med(f.ter for f in group)
        today = med(f.change1d for f in group)
        amcs = len({f.s.amc for f in group})
        old = sum(f.returns.get(10) is not None for f in group)
        r1, t1 = ret(1)
        r5, t5 = ret(5)
        r10, t10 = ret(10)
        return [
            ("Lagna · self", lagna, "k-strong"),
            ("Wealth · size", [crore(size)] if size else ["–"], ""),
            ("Courage · 1Y", r1, t1),
            ("Home · AMCs", [f"{amcs} fund", "houses"] if amcs != 1 else ["1 fund house"], ""),
            ("Progeny · SIP", [inr(sip_m)] if sip_m is not None else ["–"], ""),
            ("Rivals · funds", rivals, ""),
            ("Partner · regular", [f"+{gap * 100:.2f}% a year"] if gap is not None else ["No regular plans"], ""),
            ("Longevity", [f"{old} of {len(group)}", "have 10 yrs"], ""),
            ("Fortune · 10Y", r10, t10),
            ("Career · 5Y", r5, t5),
            ("Gains · today", [pct(today, signed=True, digits=2)] if today is not None else ["–"], tone(today)),
            ("Losses · TER", [pct(ter_m, digits=2)] if ter_m is not None else ["–"], ""),
        ]

    def best_kundli(self, b: BestList, funds: dict[int, Fund]) -> str:
        """The top-10 list as one chart, read against the whole category."""
        top, pool, P = b.top, b.pool, b.period
        if len(top) < 3:
            return ""
        med = median_of
        cat = re.sub(r"\s+Fund$", "", b.category or "–")
        houses = self.group_houses(top, funds, [f"Top {len(top)}"] + wrap_words(cat, 15, lines=1),
                                   [f"Top {len(top)}", f"of {len(pool)}"])
        reading = []
        t, c = med(f.returns[P] for f in top), med(f.returns[P] for f in pool)
        if t is not None and c is not None:
            reading.append(f"<strong>Their edge.</strong> The top {len(top)} returned a median {pct(t)} a year over "
                           f"{P} years, {(t - c) * 100:.1f} points above the median of all {len(pool)} ranked funds "
                           f"({pct(c)}).")
        c1 = med(f.returns.get(1) for f in pool)
        still = [f for f in top if f.returns.get(1) is not None]
        if c1 is not None and len(still) >= 3:
            k = sum(f.returns[1] > c1 for f in still)
            verdict = ("all are still ahead" if k == len(still) else "most are still ahead" if k * 3 >= len(still) * 2 else
                       "the lead has faded" if k * 3 < len(still) else "the picture is mixed")
            reading.append(f"<strong>This year's transit.</strong> {k} of {len(still)} beat the category median over "
                           f"the last 12 months: {verdict}.")
        tt, ct = med(f.ter for f in top), med(f.ter for f in pool)
        if tt is not None and ct is not None:
            if pct(tt, digits=2) == pct(ct, digits=2):
                reading.append(f"<strong>Even losses.</strong> Their median expense ratio is {pct(tt, digits=2)}, the "
                               "same as the category's: they lead without being cheaper.")
            else:
                word, head = ("cheaper", "Light on losses.") if tt < ct else ("costlier", "Heavier on losses.")
                reading.append(f"<strong>{head}</strong> Their median expense ratio is {pct(tt, digits=2)}, {word} "
                               f"than the category's {pct(ct, digits=2)}.")
        ts, cs = med(f.aum for f in top), med(f.aum for f in pool)
        if ts is not None and cs is not None:
            reading.append(f"<strong>Wealth.</strong> The median fund here manages {crore(ts)}, against {crore(cs)} "
                           f"for the category: the leaders are {'bigger' if ts > cs else 'smaller'} than most.")
        houses_n = defaultdict(int)
        for f in top:
            houses_n[f.s.amc] += 1
        amc, n = max(houses_n.items(), key=lambda kv: kv[1])
        if n >= 2:
            house = esc(re.sub(r"\s+Mutual Fund$", "", amc))
            reading.append(f"<strong>A strong house.</strong> {house} has {n} of the "
                           f"top {len(top)}.")
        else:
            reading.append(f"<strong>No ruling house.</strong> The top {len(top)} come from {len(houses_n)} different "
                           "fund houses.")
        return self.kundli_section(f"Top {len(top)}", houses, reading, f"Kundli of the top {len(top)} {b.name}",
                                   "The leaders as one chart, read against the category")

    def category_kundli(self, shown: list[Fund], members: list[Fund]) -> str:
        """The category's chart: medians over its direct and single-plan funds, so each fund counts once."""
        med = median_of
        by_code = {f.s.code: f for f in members}
        gap = self.regular_gap(shown, by_code)
        ter_m = med(f.ter for f in shown)
        cat = re.sub(r"\s+Fund$", "", shown[0].s.category or "–")
        houses = self.group_houses(shown, by_code, wrap_words(cat, 15), [f"{len(shown)} funds"])

        reading = []
        y = 5 if sum(f.returns.get(5) is not None for f in shown) >= 4 else 3
        ranked = sorted((f for f in shown if f.returns.get(y) is not None), key=lambda f: -f.returns[y])
        if ranked:
            top = ranked[0]
            reading.append(f"<strong>The leader.</strong> <a href='{self.url(f'fund/{top.slug}/')}'>{esc(top.name)}</a> "
                           f"returned {pct(top.returns[y])} a year over {y} years, against a median of "
                           f"{pct(med(f.returns[y] for f in ranked))}.")
        if len(ranked) >= 8:
            # The middle half (25th to 75th percentile), so a few dead plans with frozen NAVs can't stretch it.
            lo, _, hi = statistics.quantiles([f.returns[y] for f in ranked], n=4)
            spread = (hi - lo) * 100
            verdict = ("Picking the fund matters a lot here." if spread >= 3 else
                       "The choice of fund matters less than its cost here." if spread < 1 else
                       "Picking the fund matters.")
            reading.append(f"<strong>The spread.</strong> Over {y} years the middle half of funds returned between "
                           f"{pct(lo)} and {pct(hi)} a year, a gap of {spread:.1f} points. {verdict}")
        priced = [f for f in shown if f.ter is not None]
        if priced and ter_m is not None:
            cheap = min(priced, key=lambda f: f.ter)
            reading.append(f"<strong>Losses.</strong> The median expense ratio is {pct(ter_m, digits=2)}; the cheapest is "
                           f"<a href='{self.url(f'fund/{cheap.slug}/')}'>{esc(cheap.name)}</a> at {pct(cheap.ter, digits=2)}.")
        if gap is not None:
            reading.append(f"<strong>A costly partner.</strong> Regular plans here charge a median {gap * 100:.2f} points "
                           f"a year more than their direct twins, for the same investments.")
        young = len(shown) - sum(f.returns.get(5) is not None for f in shown)
        if young * 2 > len(shown):
            reading.append(f"<strong>A young sky.</strong> {young} of {len(shown)} funds have under 5 years of history, "
                           "so long-term comparisons are thin.")
        return self.kundli_section("Category", houses, reading, f"Category kundli for {shown[0].s.category}",
                                   "The whole category, laid out like a birth chart")

    def fund_page(self, f: Fund, funds: dict[int, Fund], vs: list[Versus] | None = None) -> str:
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
<section class="card glow-card" id="direct-vs-regular">
  <div class="card-head"><h2>Direct vs regular</h2><a class="link-arrow" href="{self.url(f'fund/{pair.slug}/')}">See the {other} plan</a></div>
  <p class="muted">{gap_txt}Both plans hold the same investments. The regular plan pays the distributor a commission
  every year, taken out of your returns.</p>
  <div class="js-dvr" data-direct="{d.s.code}" data-regular="{r.s.code}"></div>
</section>"""
        notes = []
        if f.start and f.start > dt.date(2013, 1, 15):
            notes.append(f"NAV history starts {f.start:%d %b %Y}.")
        if f.cleaned.get("splits"):
            notes.append("Earlier NAVs are adjusted for unit splits on "
                         + ", ".join(f"{d} ({k}-for-1)" for d, k in f.cleaned["splits"]) + ".")
        if f.cleaned.get("consolidations"):
            notes.append("Earlier NAVs are adjusted for unit consolidations on "
                         + ", ".join(f"{d} ({k}-to-1)" for d, k in f.cleaned["consolidations"]) + ".")
        notes_html = f"<p class='note'>{' '.join(notes)}</p>" if notes else ""
        change = ""
        if f.change1d is not None:
            change = f"<span class='delta {tone(f.change1d)}'>{pct(f.change1d, signed=True, digits=2)} today</span>"
        sip_html = ""
        if f.sip5 is not None:
            sip_html = f"""
<section class="card banner">
  <div class="banner-label">{inr(SIP_MONTHLY)}/month for the last {SIP_YEARS} years</div>
  <div class="banner-row"><span class="banner-big grad">{inr(f.sip5)}</span>
  <span class="muted">from {inr(f.sip5_invested)} invested</span></div>
</section>"""
        chips = "".join(self.chip(t) for t in (s.amc, s.category, f"{s.plan} plan" if s.plan else "Single plan"))
        if s.plan == "Regular" and pair:
            partner_html = self.partner_box("Switch to the direct plan",
                                            "The direct plan of this fund holds the same investments without the "
                                            "distributor's commission. You can buy it on these platforms.")
        else:
            partner_html = self.partner_box("Invest in this fund", "Buy direct plans, with no distributor "
                                            "commission, on these platforms.")
        own = any(s.code in (v.a.fund.s.code, v.b.fund.s.code) for v in vs or [])
        vs_pills = self.versus_links(vs or [], s.code if own else f.pair)
        vs_html = (f"<section><div class='section-head'><h2>Head to head</h2></div>{vs_pills}</section>"
                   if vs_pills else "")
        best = self.best_by_cat.get(f.cat_slug)
        best_link = (f" <a href='{self.url(f'best/{best.slug}/')}'>See the top {esc(best.name.lower())} by "
                     f"{best.period}-year return</a>.") if best else ""
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a><span>/</span><a href="{self.url(f'category/{f.cat_slug}/')}">{esc(s.category)}</a></nav>
<header class="fund-hero">
  <div class="chips">{chips}</div>
  <h1>{esc(f.name)}</h1>
  <div class="nav-line"><span class="nav-big mono">₹{s.nav:,.4f}</span>{change}
  <span class="muted small">NAV · {s.nav_date:%d %b %Y}</span></div>
  {self.kpi_tiles(f)}
</header>
{self.kundli_card(f, pair)}
{sip_html}
{self.cost_paragraph(f, pair)}
<section class="card">
  <div class="card-head"><h2>NAV history</h2><div class="ranges js-ranges"></div></div>
  <div class="js-chart chart" data-code="{s.code}"></div>
  {notes_html}
</section>
<section class="card"><div class="card-head"><h2>SIP calculator</h2></div><div class="js-sip" data-code="{s.code}"></div></section>
{pair_html}
{partner_html}
<section class="cta d-flex justify-content-between align-items-center flex-wrap gap-3">
  <div><h2>How does it stack up?</h2><p class="muted">Put it next to up to three other funds.</p></div>
  <a class="btn btn-grad btn-lg" href="{self.url(f'compare/?f={s.code}')}">Compare funds</a>
</section>
{vs_html}
<p class="note">Returns over 1 year are yearly averages (CAGR). Ranks compare {esc(s.plan or 'single-plan').lower()} plans in the same category.{best_link}</p>
"""
        title = (f"{f.name}: NAV, returns, expense ratio and SIP calculator" if f.ter is not None
                 else f"{f.name}: NAV, returns and SIP calculator")
        r1, r5 = f.returns.get(1), f.returns.get(5)
        costs = (f" Expense ratio {pct(f.ter, digits=2)}." if f.ter is not None else "") + \
                (f" Fund size {crore(f.aum)}." if f.aum is not None else "")
        desc = (f"{f.name} ({s.category}). NAV ₹{s.nav:,.2f} on {s.nav_date:%d %b %Y}. 1-year return {pct(r1)}, "
                f"5-year {pct(r5)} a year.{costs} Free SIP calculator from official AMFI data.")
        return self.page(f"fund/{f.slug}/", title, desc, body, "fund",
                         {"code": s.code, "name": f.name, "pair": f.pair})

    def category_page(self, slug: str, members: list[Fund], vs: list[Versus] | None = None) -> str:
        first = members[0].s
        best = self.best_by_cat.get(slug)
        best_link = (f"<a class='link-arrow' href='{self.url(f'best/{best.slug}/')}'>Top 10 {esc(best.name.lower())}, "
                     "with notes on each</a>") if best else ""
        shown = [f for f in members if f.s.plan != "Regular"]
        shown.sort(key=lambda f: (f.returns.get(5) is None, -(f.returns.get(5) or 0), -(f.returns.get(3) or 0)))
        rows = "".join(
            f"<tr><td class='num muted'>{i}</td><td><a href='{self.url(f'fund/{f.slug}/')}'>{esc(f.name)}</a>"
            f"<div class='sub'>{esc(f.s.amc)}</div></td>"
            + "".join(f"<td class='num {tone(f.returns.get(y))}'>{pct(f.returns.get(y))}</td>" for y in PERIODS)
            + f"<td class='num'>{inr(f.sip5)}</td><td class='num'>{pct(f.ter, digits=2)}</td><td class='num'>{crore(f.aum)}</td></tr>"
            for i, f in enumerate(shown, 1))
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a><span>/</span>{esc(first.asset_class)}</nav>
<header class="page-head">
  <div class="chips">{self.chip(first.asset_class)}{self.chip(f"{len(shown)} funds")}</div>
  <h1>{esc(first.category)} <span class="grad">funds</span></h1>
  <p class="lead">Direct and single-plan funds ranked by 5-year return. The last column is what
  {inr(SIP_MONTHLY)}/month for {SIP_YEARS} years ({inr(SIP_MONTHLY * 12 * SIP_YEARS)} invested) is worth today.</p>
  {best_link}
</header>
{self.category_kundli(shown, members) if shown else ""}
<input class="form-control filter js-filter" type="search" placeholder="Filter by fund or fund house" aria-label="Filter funds">
<div class="table-wrap"><table class="table table-hover align-middle mb-0 rank js-sortable"><thead><tr><th class='num'>#</th><th>Fund</th>
{''.join(f"<th class='num'>{y}Y</th>" for y in PERIODS)}<th class='num'>{SIP_YEARS}Y SIP value</th><th class='num'>Expense ratio</th><th class='num'>Fund size</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<p class="note">Past returns do not predict future returns. Click a column to sort; sort by expense ratio to find the
cheapest funds. Fund size is the scheme's average AUM over {esc(self.aum_period or 'the latest quarter')}, all plans together.</p>"""
        if vs:
            body += f"<section><div class='section-head'><h2>Head to head</h2></div>{self.versus_links(vs)}</section>"
        title = f"{first.category} mutual funds ranked by returns ({self.as_of:%b %Y})"
        desc = f"All {len(shown)} {first.category} funds in India ranked by 1, 3, 5 and 10-year returns, from AMFI data."
        return self.page(f"category/{slug}/", title, desc, body, "category")

    def home(self, categories: dict[str, list[Fund]], gap: dict | None, funds: dict[int, Fund],
             guides: list | None = None, calcs: list[Calculator] | None = None, lists: list[BestList] | None = None,
             issue=None, versus: list[Versus] | None = None, hero: dict | None = None) -> str:
        n_funds = len(funds)
        gap_value = f"{gap['median'] * 100:.2f}%" if gap else "–"
        fy_end = financial_year(self.as_of)[1]

        # ---- hero: search on the left, a real SIP result on the right
        by_name = {f.name.lower(): f for f in funds.values()}
        popular = [by_name.get(n) for n in (
            "parag parikh flexi cap fund - direct growth", "hdfc mid cap fund - direct growth",
            "sbi small cap fund - direct growth", "uti nifty 50 index fund - direct growth",
            "nippon india small cap fund - direct growth")]
        popular_html = "".join(f"<a class='pill' href='{self.url(f'fund/{f.slug}/')}'>{esc(f.s.name)}</a>"
                               for f in popular if f)
        hero_card = self.hero_3d(hero) if hero else ""

        # ---- this week, by category (from the newsletter's numbers)
        pulse = ""
        moves = getattr(issue, "moves", None) or {}
        if moves:
            items = "".join(f"<span class='pulse-item'>{esc(k)} <b class='{tone(v)}'>{pct(v, signed=True, digits=2)}</b></span>"
                            for k, v in moves.items())
            pulse = (f"<section class='pulse' aria-label='This week by category'><span class='pulse-label'>This week</span>"
                     f"<div class='pulse-track'><div class='pulse-items'>{items}<span aria-hidden='true' class='pulse-dup'>{items}</span></div></div>"
                     "</section>")

        # ---- headline numbers
        aum_total = sum(f.aum for f in funds.values() if f.aum and f.s.plan != "Regular")
        aum_txt = f"₹{aum_total / 100_000:.0f} lakh Cr" if aum_total > 100_000 else crore(aum_total) if aum_total else None
        stats = [(f"{n_funds:,}", "funds, every one open-ended scheme"), (f"{self.as_of.year - 2013}+ yrs", "of daily NAVs, cleaned")]
        if aum_txt:
            stats.append((aum_txt, f"of investors' money, {esc(self.short_quarter())}"))
        stats.append((gap_value, "a year: what regular plans cost"))
        stats_html = "".join(f"<div><span class='mono stat-big'>{v}</span><span class='muted small'>{t}</span></div>"
                             for v, t in stats)

        # ---- tools
        h2h = ""
        if versus:
            v = next((x for x in versus if x.slug == "hdfc-flexi-cap-fund-vs-parag-parikh-flexi-cap-fund"), versus[0])
            P = 5 if v.a.fund.returns.get(5) is not None and v.b.fund.returns.get(5) is not None else 3
            h2h = f"""
  <a class="tool tool-h2h" href="{self.url(f'compare/{v.slug}/')}">
    <div class="tool-top"><span class="tool-tag">Head to head</span><span class="tool-count">{len(versus)} matchups</span></div>
    <h3>Which fund is better? Two at a time.</h3>
    <div class="mini-vs" aria-hidden="true">
      <div><span>{esc(v.a.name)}</span><b class="mono">{pct(v.a.fund.returns[P])}</b></div>
      <i>vs</i>
      <div><span>{esc(v.b.name)}</span><b class="mono">{pct(v.b.fund.returns[P])}</b></div>
    </div>
    <p class="muted">{P}-year returns, then rolling returns, calendar years, worst falls and the same SIP in both.</p>
  </a>"""
        calc_chips = "".join(f"<span>{esc(c.name.replace(' calculator', ''))}</span>" for c in (calcs or []))
        tools = f"""
<section class="tools">
  <div class="section-head"><h2>Tools that use <span class="grad">your</span> numbers</h2></div>
  <div class="tool-grid">
  <a class="tool tool-wide" href="{self.url('portfolio/')}">
    <div class="tool-top"><span class="tool-tag">Portfolio check-up</span><span class="tool-count">Private: runs in your browser</span></div>
    <h3>Drop in your CAS. See what your funds really earned.</h3>
    <div class="mini-portfolio" aria-hidden="true">
      <div class="mp-row"><span>XIRR</span><i style="--w:72%"></i></div>
      <div class="mp-row"><span>Commission</span><i class="warn" style="--w:34%"></i></div>
      <div class="mp-row"><span>Overlap</span><i class="warn" style="--w:48%"></i></div>
      <div class="mp-row"><span>Laggards</span><i style="--w:22%"></i></div>
    </div>
    <p class="muted">Your real yearly return, what regular plans cost you in rupees, where the money sits and red flags.</p>
    <span class="btn btn-grad">Start the check-up</span>
  </a>
  <a class="tool tool-tax" href="{self.url('capital-gains/')}">
    <div class="tool-top"><span class="tool-tag">Capital gains</span><span class="tool-new">New</span></div>
    <h3>₹1.25 lakh of gains is tax-free this year. Use it.</h3>
    <div class="mini-tax" aria-hidden="true"><b class="mono">₹1,25,000</b><span>tax-free allowance, {self.fy_short()}</span>
      <div class="mini-bar"><i></i></div><small>Book it before {fy_end:%d %b %Y}</small></div>
    <p class="muted">Gains booked this year, the tax on them, and exactly which units to sell to harvest the rest.</p>
  </a>
  {h2h}
  <a class="tool tool-calc" href="{self.url('calculators/')}">
    <div class="tool-top"><span class="tool-tag">Calculators</span><span class="tool-count">Checked against real funds</span></div>
    <h3>Plan a SIP, a goal or a monthly income.</h3>
    <div class="mini-chips" aria-hidden="true">{calc_chips}</div>
    <p class="muted">Every assumed return is shown next to what real funds in each category actually delivered.</p>
  </a>
  </div>
</section>"""

        gap_html = ""
        if gap:
            gap_html = f"""
<section class="card glow-card split">
 <div class="row align-items-center g-4">
  <div class="col-lg-8">
    <div class="eyebrow">The hidden cost</div>
    <h2 class="big-h2">Regular plans quietly cost you <span class="grad">{gap_value} a year</span></h2>
    <p class="muted">Across {gap['pairs']} equity, hybrid and index funds, that's the median gap between the regular and
    direct plan of the same fund over {gap['years']} years. On a long SIP, it adds up to lakhs. Open any fund to see your number.</p>
  </div>
  <div class="col-lg-4 gap-visual" aria-hidden="true"><div class="ring"><span class="mono">{gap_value}</span><small>per year</small></div></div>
 </div>
</section>"""

        # ---- leaders and best lists
        leaders = []
        for cat in ("Large Cap Fund", "Flexi Cap Fund", "Mid Cap Fund", "Small Cap Fund", "ELSS (Tax Saver)", "Value Fund"):
            best = next((b for b in (lists or []) if b.category == cat and b.asset == "Equity"), None)
            pool = [f for f in funds.values() if f.s.asset_class == "Equity" and f.s.category == cat
                    and f.s.plan == "Direct" and f.returns.get(5) is not None]
            if pool:
                top = max(pool, key=lambda f: f.returns[5])
                href = self.url(f"best/{best.slug}/") if best else self.url(f"fund/{top.slug}/")
                leaders.append(f"""<div class="col"><a class="leader h-100" href="{href}">
  <div class="leader-cat">{esc(cat)}</div><div class="leader-name">{esc(top.s.name)}</div>
  <div class="leader-ret {tone(top.returns[5])}">{pct(top.returns[5])}<span> / yr over 5Y</span></div></a></div>""")
        best_pills = "".join(f"<a class='pill' href='{self.url(f'best/{b.slug}/')}'>{esc(b.name)}</a>"
                             for b in (lists or []) if b.asset in ("Equity", "Hybrid"))
        leaders_html = f"""
<section>
  <div class="section-head"><h2>Category leaders</h2><a class="link-arrow" href="{self.url('best/')}">Top 10 in every category</a></div>
  <p class="muted">The best 5-year return among direct plans, recalculated every night.</p>
  <div class="row row-cols-1 row-cols-sm-2 row-cols-lg-3 g-3 mt-1 leaders">{''.join(leaders)}</div>
  <div class="pills mt-3">{best_pills}</div>
</section>"""

        vs_html = ""
        if versus:
            picks = [v for v in versus if v.category in ("Flexi Cap Fund", "Small Cap Fund", "Mid Cap Fund", "Large Cap Fund")
                     and {v.a.fund.s.amc, v.b.fund.s.amc} & {"PPFAS Mutual Fund", "HDFC Mutual Fund", "SBI Mutual Fund",
                                                             "ICICI Prudential Mutual Fund", "Nippon India Mutual Fund"}][:10]
            vs_html = f"""
<section>
  <div class="section-head"><h2>Popular head-to-heads</h2><a class="link-arrow" href="{self.url('compare/')}">All {len(versus)}</a></div>
  {self.versus_links(picks)}
</section>"""

        trust = """
<section class="trust">
  <div class="section-head"><h2>Why people trust the numbers</h2></div>
  <div class="trust-grid">
    <div><b>Official AMFI data</b><p class="muted">Every NAV since 2013 from the industry body, cleaned of data-entry
    errors and unit splits, refreshed every night.</p></div>
    <div><b>Nothing is sponsored</b><p class="muted">No fund house pays for a ranking. Every list is a formula on the data,
    written on the page.</p></div>
    <div><b>Private by design</b><p class="muted">Statements are read inside your browser. No sign-up, no app, nothing
    uploaded.</p></div>
    <div><b>Shows its working</b><p class="muted">Returns, ranks and calculators explain how they're worked out, so you
    can check them.</p></div>
  </div>
</section>"""

        guides_html = ""
        if guides:
            cards = "".join(f"<div class='col-md-6 col-lg-4'><a class='card feature h-100' "
                            f"href='{self.url(f'guides/{g.slug}/')}'><div class='eyebrow mb-2'>Guide</div>"
                            f"<h3>{esc(g.title)}</h3><p class='muted'>{esc(g.summary)}</p></a></div>"
                            for g in guides[:3])
            guides_html = f"""
<section>
  <div class="section-head"><h2>Learn from the data</h2><a class="link-arrow" href="{self.url('guides/')}">All guides</a></div>
  <div class="row g-3 mt-1">{cards}</div>
</section>"""

        # ---- every category, the big groups open
        by_asset: dict[str, list[tuple[str, list[Fund]]]] = defaultdict(list)
        for slug, members in categories.items():
            by_asset[members[0].s.asset_class].append((slug, members))
        order = ["Equity", "Hybrid", "Debt", "Index Fund", "ETF", "Fund of Funds", "Solution Oriented", "Other"]
        blocks = []
        for asset in sorted(by_asset, key=lambda a: order.index(a) if a in order else 99):
            links = "".join(f"<a class='pill' href='{self.url(f'category/{slug}/')}'>{esc(m[0].s.category)}"
                            f"<span>{len(m)}</span></a>"
                            for slug, m in sorted(by_asset[asset], key=lambda x: x[1][0].s.category))
            n = sum(len(m) for _, m in by_asset[asset])
            blocks.append(f"<details class='cat-group'{' open' if asset in ('Equity', 'Hybrid') else ''}>"
                          f"<summary><span>{esc(asset)}</span><span class='muted small'>{n:,} funds</span></summary>"
                          f"<div class='pills'>{links}</div></details>")

        body = f"""
<section class="hero hero-center">
  <div class="eyebrow live"><span class="dot"></span>Live · NAVs updated {self.as_of:%d %b %Y}</div>
  <h1 aria-label="Every Indian mutual fund, decoded.">Every Indian <span class="hl" aria-hidden="true">mutual&nbsp;fund<svg class="hl-line" viewBox="0 0 300 18" preserveAspectRatio="none"><defs><linearGradient id="hlg" x1="0" x2="1"><stop offset="0" stop-color="#0891b2"/><stop offset=".55" stop-color="#6366f1"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs><path d="M3 12 C 60 4, 140 3, 200 7 S 280 13, 297 6" pathLength="1"/></svg></span>,<br> <span class="grad js-decode" aria-hidden="true">decoded.</span></h1>
  <p class="lead">Compare returns, costs and SIP growth for all&nbsp;{n_funds:,}&nbsp;funds, then check your own portfolio and
  capital gains.</p>
  <ul class="hero-trust">
    <li>Official AMFI data, updated daily</li>
    <li>Your portfolio never leaves your browser</li>
    <li>Free, no sign-up</li>
  </ul>
  <div class="search js-search"><svg class="search-icon" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>
    <input class="form-control form-control-lg" type="search" placeholder="Search any fund, e.g. Parag Parikh Flexi Cap" aria-label="Search funds" autocomplete="off">
    <kbd data-nosnippet>/</kbd><ul class="results" role="listbox"></ul></div>
  <div class="popular"><span class="muted small">Popular</span>{popular_html}</div>
</section>
{self.galaxy()}
{pulse}
<section class="stats-row stats-wide">{stats_html}</section>
<section class="statement"><p class="js-scrub">{n_funds:,} funds. Every daily NAV since January 2013. Cleaned, checked
and rebuilt every night, with every check <a href="{self.url('data-quality/')}">published</a>.</p></section>
{self.real_result(hero_card)}
{tools}
{self.skyline(categories)}
{gap_html}
{leaders_html}
{vs_html}
{trust}
{self.subscribe_form("home")}
{guides_html}
<section>
  <div class="section-head"><h2>Browse every category</h2></div>
  <div class="cat-groups">{''.join(blocks)}</div>
</section>"""
        home = (self.site_url or "") + self.url("")
        # Site name and logo for Google results: WebSite gives the name (and the one-word spelling people type),
        # Organization the logo, which must be a crawlable raster image of at least 112x112.
        site_schema = json.dumps([
            {"@context": "https://schema.org", "@type": "WebSite", "name": SITE_NAME,
             "alternateName": ["FundKundli", "fundkundli.in"], "url": home},
            {"@context": "https://schema.org", "@type": "Organization", "name": SITE_NAME, "url": home,
             "logo": home + "static/icon-512.png", "email": CONTACT_EMAIL},
        ]).replace("</", "<\\/")
        body += f'\n<script type="application/ld+json">{site_schema}</script>'
        return self.page("", f"{SITE_NAME}: returns, SIP calculator and direct vs regular for every Indian mutual fund",
                         f"Free analysis of {n_funds:,} Indian mutual funds from official AMFI NAV data: returns, "
                         "expense ratios, SIP results, comparisons, a portfolio check-up and capital gains.", body, "home")

    def fy_short(self) -> str:
        return f"FY {fy_label(self.as_of)}"

    def galaxy(self) -> str:
        """Every fund with five years of history as a 3D chart (web/galaxy/galaxy.js, three.js). The section pins while
        its captions scroll past: the cloud forms, then the camera swings round as each axis is explained. Without
        WebGL or JavaScript the captions still read as a short explanation with a link to the rankings."""
        steps = [
            ("<span class='gx-count'>About 1,000</span> funds. One universe.",
             "Every direct plan with five years of history, placed by what it returned, what it costs and how big it is."),
            ("Up is return.", "The higher a fund sits, the more it returned a year over the last five years."),
            ("Right is cost.", "Further right charges a higher expense ratio. The corner worth looking for is high and to the left."),
            ("Nearer is bigger.", ("Fund size runs front to back, and bigger funds are bigger spheres. Drag to turn it, "
                                   "point at one to read it, and click to open the fund.")),
        ]
        step_html = "".join(f"<div class='gx-step'><div class='gx-card'><h2>{t}</h2><p>{d}</p></div></div>" for t, d in steps)
        legend = "".join(f"<button type='button' aria-pressed='true' style='--c:{c}'><i></i>{name} <span class='gx-n'></span></button>"
                         for name, c in (("Equity", "#257de0"), ("Debt", "#f47230"), ("Hybrid &amp; other", "#00b894")))
        return f"""
<section class="galaxy js-galaxy" aria-label="Every fund with five years of history, as a 3D chart">
  <div class="gx-stage">
    <canvas class="gx-canvas" aria-hidden="true"></canvas>
    <div class="gx-labels" aria-hidden="true"></div>
    <div class="gx-tip" hidden></div>
    <div class="gx-legend" aria-label="Show or hide a kind of fund">{legend}</div>
    <p class="gx-nogl-note muted small">Your browser can't draw the 3D chart. <a href="{self.url('best/')}">See every category ranked</a>.</p>
  </div>
  <div class="gx-steps">{step_html}</div>
</section>"""

    def real_result(self, card: str) -> str:
        """The 3D SIP result card in its own feature row: copy on the left, the card turning on the right."""
        if not card:
            return ""
        return f"""
<section class="feature-row">
  <div class="feature-copy">
    <div class="eyebrow">Real result, not a projection</div>
    <h2 class="display-h2">See what a SIP <span class="grad">really</span> made.</h2>
    <p class="lead">Every fund page runs a real monthly SIP through every actual NAV since the fund began, so you see
    what investors really ended up with, not a straight-line guess.</p>
    <a class="link-arrow" href="{self.url('calculators/')}">Try it on any fund</a>
  </div>
  {card}
</section>"""

    def hero_3d(self, hero: dict) -> str:
        """The hero card set in 3D: tilted toward the search, a kundli chart glowing behind it, two figures floating
        in front. app.js turns it with the pointer; without JavaScript or with reduced motion it rests at its angle."""
        months = round(hero["invested"] / SIP_MONTHLY)
        return f"""
 <div class="hero-3d js-tilt3d">
  <div class="h3d">
   <div class="h3d-back" aria-hidden="true"></div>
   {self.hero_card(hero)}
   <div class="h3d-chip h3d-chip-a" aria-hidden="true"><small>XIRR</small><b class="mono up">{pct(hero['xirr'])}</b></div>
   <div class="h3d-chip h3d-chip-b" aria-hidden="true"><small>{months} monthly SIPs</small><b class="mono">{hero['value'] / hero['invested']:.1f}x</b></div>
  </div>
 </div>"""

    def skyline(self, categories: dict[str, list[Fund]]) -> str:
        """Equity categories as 3D columns on a tilted floor: each column's height is the median 5-year return of the
        category's direct plans (from zero, so heights compare honestly). Drag turns it; each column links to its category."""
        cols = []
        for slug, members in categories.items():
            first = members[0].s
            if first.asset_class != "Equity" or first.category == "Sectoral/Thematic":
                continue
            pool = [f for f in members if f.s.plan == "Direct" and f.returns.get(5) is not None]
            if len(pool) < 10:      # too few funds for a median to say much
                continue
            best = max(pool, key=lambda f: f.returns[5])
            cols.append((statistics.median(f.returns[5] for f in pool), first.category, slug, len(pool), best))
        if len(cols) < 3:
            return ""
        cols.sort(key=lambda c: c[0])
        short = lambda name: name.replace(" (Tax Saver)", "").removesuffix(" Fund")
        step, size = 84, 58
        width = step * len(cols) + 40
        items, rows = [], []
        for i, (med, name, slug, n, best) in enumerate(cols):
            x = 20 + i * step + (step - size) // 2
            label = f"{name}: median {pct(med)} a year over 5 years, {n} direct plans"
            items.append(
                f"<a class='sky-col' href='{self.url(f'category/{slug}/')}' style='--x:{x}px;--h:{max(med, 0) * 1000:.0f}px;--d:{i * 70}ms' "
                f"aria-label='{esc(label)}' data-name='{esc(name)}' data-med='{pct(med)}' data-n='{n}' "
                f"data-best='{esc(best.s.name)}' data-best-url='{self.url(f'fund/{best.slug}/')}' data-best-r='{pct(best.returns[5])}'>"
                f"<span class='ff'><b>{pct(med)}</b></span><span class='fl'></span><span class='fr'></span></a>"
                f"<span class='sky-lab' style='--x:{x}px' aria-hidden='true'>{esc(short(name))}</span>")
            rows.append(f"<tr><td><a href='{self.url(f'category/{slug}/')}'>{esc(name)}</a></td><td class='num'>{pct(med)}</td>"
                        f"<td class='num'>{n}</td><td><a href='{self.url(f'fund/{best.slug}/')}'>{esc(best.s.name)}</a> "
                        f"<span class='mono'>{pct(best.returns[5])}</span></td></tr>")
        med, name, slug, n, best = cols[-1]
        return f"""
<section class="sky">
  <div class="section-head"><h2>Equity categories, in 3D</h2><span class="muted small">Drag or swipe to turn it</span></div>
  <p class="muted">Each column is the median 5-year return of a category's direct plans, worked out from every NAV.
  Point at one for its best fund; open it for the full list.</p>
  <div class="sky-wrap">
    <div class="sky-stage js-sky"><div class="sky-fit"><div class="sky-plane" style="--w:{width}px">{''.join(items)}</div></div></div>
    <div class="sky-read" aria-live="polite">
      <div class="eyebrow">Median return, 5 years</div>
      <div class="sky-name" data-k="name">{esc(name)}</div>
      <div class="sky-big"><b class="mono grad" data-k="med">{pct(med)}</b> a year</div>
      <p class="muted small">Across <span data-k="n">{n}</span> direct plans. Best:
      <a data-k="best" href="{self.url(f'fund/{best.slug}/')}">{esc(best.s.name)}</a> at <span class="mono" data-k="best-r">{pct(best.returns[5])}</span> a year.</p>
      <a class="link-arrow" data-k="cat" href="{self.url(f'category/{slug}/')}">Open the category</a>
    </div>
  </div>
  <details class="sky-table"><summary>Show as a table</summary>
    <div class="table-responsive"><table class="table"><thead><tr><th>Category</th><th class="num">Median 5Y</th><th class="num">Direct plans</th><th>Best over 5 years</th></tr></thead>
    <tbody>{''.join(reversed(rows))}</tbody></table></div></details>
</section>"""

    def hero_card(self, hero: dict) -> str:
        """A real result as the hero's picture: ₹10,000 a month in a well-known fund for 10 years, drawn as an SVG."""
        f, pts = hero["fund"], hero["points"]
        w, h, pad = 420, 170, 6
        top = max(p[1] for p in pts) * 1.04
        x = lambda i: pad + (w - 2 * pad) * i / (len(pts) - 1)
        y = lambda v: h - pad - (h - 2 * pad) * v / top
        value = " ".join(f"{x(i):.1f},{y(p[1]):.1f}" for i, p in enumerate(pts))
        invested = " ".join(f"{x(i):.1f},{y(p[2]):.1f}" for i, p in enumerate(pts))
        area = f"M{x(0):.1f},{h - pad} L" + value.replace(" ", " L") + f" L{x(len(pts) - 1):.1f},{h - pad} Z"
        gain = hero["value"] / hero["invested"]
        return f"""
 <a class="hero-card" href="{self.url(f'fund/{f.slug}/')}" aria-label="{esc(f.name)}: SIP result">
  <div class="hc-head"><span class="eyebrow">Real result, not a projection</span><span class="hc-years mono">{hero['years']}Y</span></div>
  <div class="hc-title">{inr(SIP_MONTHLY)} a month in <strong>{esc(f.s.name)}</strong> since {hero['start']:%b %Y}</div>
  <div class="hc-nums">
    <div><span class="muted small">Worth today</span><b class="mono grad">{inr(hero['value'])}</b></div>
    <div><span class="muted small">Invested</span><b class="mono">{inr(hero['invested'])}</b></div>
    <div><span class="muted small">XIRR</span><b class="mono up">{pct(hero['xirr'])}</b></div>
  </div>
  <svg class="hc-chart" viewBox="0 0 {w} {h}" preserveAspectRatio="none" aria-hidden="true">
    <defs><linearGradient id="hcfill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0891b2" stop-opacity=".35"/><stop offset="1" stop-color="#0891b2" stop-opacity="0"/></linearGradient>
    <linearGradient id="hcline" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#0891b2"/><stop offset=".6" stop-color="#6366f1"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs>
    <path class="hc-area" d="{area}" fill="url(#hcfill)"/>
    <polyline class="hc-invested" points="{invested}" fill="none"/>
    <polyline class="hc-value" points="{value}" fill="none" stroke="url(#hcline)" pathLength="1"/>
  </svg>
  <div class="hc-foot"><span><i class="lg-value"></i>Value</span><span><i class="lg-invested"></i>Invested</span>
  <span class="muted">{gain:.1f}x your money · from every actual NAV</span></div>
 </a>"""

    def guide_page(self, g, guides: list) -> str:
        others = "".join(f"<div class='col-md-6'><a class='card feature h-100' href='{self.url(f'guides/{o.slug}/')}'>"
                         f"<h3>{esc(o.title)}</h3><p class='muted'>{esc(o.summary)}</p></a></div>"
                         for o in guides if o.slug != g.slug)
        schema = json.dumps({
            "@context": "https://schema.org", "@type": "Article", "headline": g.title, "description": g.description,
            "dateModified": self.as_of.isoformat(), "author": {"@type": "Organization", "name": SITE_NAME},
            "publisher": {"@type": "Organization", "name": SITE_NAME}}).replace("</", "<\\/")
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a><span>/</span><a href="{self.url('guides/')}">Guides</a></nav>
<article class="prose">
  <header class="page-head">
    <div class="chips">{self.chip("Guide")}{self.chip(f"Data updated {self.as_of:%d %b %Y}")}</div>
    <h1>{esc(g.title)}</h1>
    <p class="lead">{esc(g.summary)}</p>
  </header>
  {g.body}
  <p class="note">All figures are calculated from official AMFI NAV data and refresh every night. Past returns do not
  predict future returns. This is general information, not investment advice.</p>
</article>
<section><div class="section-head"><h2>More guides</h2></div><div class="row g-3">{others}</div></section>
<script type="application/ld+json">{schema}</script>"""
        return self.page(f"guides/{g.slug}/", f"{g.title} | {SITE_NAME}", g.description, body, "guide")

    def guides_index(self, guides: list) -> str:
        cards = "".join(f"<div class='col-md-6'><a class='card feature h-100' href='{self.url(f'guides/{g.slug}/')}'>"
                        f"<div class='eyebrow mb-2'>Guide</div><h3>{esc(g.title)}</h3>"
                        f"<p class='muted'>{esc(g.summary)}</p></a></div>" for g in guides)
        body = f"""
<header class="page-head">
  <h1>Mutual fund <span class="grad">guides</span></h1>
  <p class="lead">Plain-English answers to the questions every investor asks, with every number calculated from
  official AMFI data and refreshed nightly.</p>
</header>
<div class="row g-3 mt-2">{cards}</div>"""
        return self.page("guides/", f"Mutual fund guides | {SITE_NAME}",
                         "Data-driven guides to Indian mutual funds: direct vs regular, SIP vs lump sum, index vs "
                         "active funds, XIRR and fund categories.", body, "guides")

    # ------------------------------------------------------------ best funds

    def best_page(self, b: BestList, lists: list[BestList], funds: dict[int, Fund]) -> str:
        P, month = b.period, f"{self.as_of:%B %Y}"
        top, med = b.top, b.median(P)
        fund_url = lambda f: self.url(f"fund/{f.slug}/")
        by3 = sorted((f for f in b.pool if f.returns.get(3) is not None), key=lambda f: -f.returns[3])
        rank3 = {f.s.code: i for i, f in enumerate(by3, 1)}

        summary = "".join(f"<li><a href='{fund_url(f)}'>{esc(f.name)}</a>: <strong class='{tone(f.returns[P])}'>"
                          f"{pct(f.returns[P])}</strong> a year</li>" for f in top[:3])
        rows = "".join(
            f"<tr><td class='num muted'>{i}</td><td><a href='{fund_url(f)}'>{esc(f.name)}</a>"
            f"<div class='sub'>{esc(f.s.amc)}</div></td>"
            + "".join(f"<td class='num {tone(f.returns.get(y))}{' strong' if y == P else ''}'>{pct(f.returns.get(y))}</td>"
                      for y in PERIODS)
            + f"<td class='num'>{inr(f.sip5)}</td><td class='num'>{pct(f.ter, digits=2)}</td></tr>"
            for i, f in enumerate(top, 1))

        profiles = []
        for i, f in enumerate(top[:5], 1):
            r = f.returns[P]
            first = f"It returned <strong>{pct(r)}</strong> a year over the last {P} years"
            if med is not None:
                d = r - med
                first += f", {abs(d) * 100:.1f} points {'above' if d >= 0 else 'below'} the category median of {pct(med)}"
            lines = [first + "."]
            if P != 3 and f.returns.get(3) is not None:
                lines.append(f"Over 3 years it returned {pct(f.returns[3])} a year, ranking {rank3[f.s.code]} of "
                             f"{len(by3)} on that period.")
            if f.returns.get(10) is not None:
                lines.append(f"Over 10 years: {pct(f.returns[10])} a year.")
            if f.returns.get(1) is not None:
                lines.append(f"In the last 12 months: {pct(f.returns[1])}.")
            if f.sip5 is not None:
                lines.append(f"A {inr(SIP_MONTHLY)} monthly SIP for the last {SIP_YEARS} years "
                             f"({inr(f.sip5_invested)} invested) would be worth <strong>{inr(f.sip5)}</strong> today.")
            if f.ter is not None:
                size = f" and manages {crore(f.aum)}" if f.aum is not None else ""
                lines.append(f"It charges {pct(f.ter, digits=2)} a year{size}.")
            reg = funds.get(f.pair) if f.pair else None
            if reg and reg.returns.get(P) is not None:
                g = r - reg.returns[P]
                if g > 0:
                    lines.append(f"Its regular plan returned {pct(reg.returns[P])} a year over the same {P} years, "
                                 f"{g * 100:.2f} points less, the cost of its higher expense ratio.")
            profiles.append(f"<h3>{i}. <a href='{fund_url(f)}'>{esc(f.name)}</a></h3><p>{' '.join(lines)}</p>")

        facts = []
        if len(b.pool) >= 2:
            hi, lo = b.pool[0].returns[P], b.pool[-1].returns[P]
            facts.append(f"Over {P} years the best fund returned {pct(hi)} a year and the weakest {pct(lo)}: a gap of "
                         f"{(hi - lo) * 100:.1f} points a year between funds that share a category.")
        if P == 5 and len(by3) >= TOP_N:
            top3y = {f.s.code for f in by3[:TOP_N]}
            k = sum(f.s.code in top3y for f in top)
            facts.append(f"{k} of these {len(top)} funds are also in the top {TOP_N} over 3 years.")
        gaps = [f.returns[P] - funds[f.pair].returns[P] for f in b.pool
                if f.pair in funds and funds[f.pair].returns.get(P) is not None]
        gap_txt = ""
        if len(gaps) >= 3:
            gm = statistics.median(gaps)
            gap_txt = (f"Across {len(gaps)} funds here that have both plans, the direct plan beat the regular plan by a "
                       f"median {gm * 100:.2f} points a year over {P} years.")
            facts.append(gap_txt)
        meds = [(y, b.median(y)) for y in PERIODS]
        med_txt = ", ".join(f"{y}Y {pct(m)}" for y, m in meds if m is not None)
        if med_txt:
            facts.append(f"Category median returns: {med_txt}.")
        facts_html = "".join(f"<li>{x}</li>" for x in facts)

        names3 = ", ".join(f"{esc(f.name)} ({pct(f.returns[P])})" for f in top[:3])
        qa = [
            (f"Which {b.name.lower()} have given the highest returns?",
             f"Ranked by {P}-year return to {self.as_of:%d %b %Y}, the top {esc(b.name.lower())} are {names3}. "
             "Past returns don't predict future returns, so also look at consistency over other periods, costs and "
             "the fund's risk before you choose."),
            (f"How many {b.name.lower()} are there?",
             f"There are {b.universe} direct and single-plan {esc(b.name.lower())} in AMFI's data. {len(b.pool)} of "
             f"them have the {P} years of history needed to be ranked here."),
            ("Should I just pick the top fund?",
             "Not on returns alone. Funds that top one period often slip in the next, and the order changes as markets "
             "move. Check how a fund did over 3, 5 and 10 years, compare it with its peers, and match the category to "
             "your goal and how long you will stay invested. A SEBI-registered adviser can help."),
        ]
        if gap_txt:
            qa.append(("Direct or regular plan?",
                       gap_txt + " Both plans hold the same investments; the regular plan pays a yearly commission to "
                       f"the distributor. See <a href='{self.url('guides/direct-vs-regular-plans/')}'>direct vs regular "
                       "plans</a>."))
        faq = "".join(f"<h3>{q}</h3><p>{a}</p>" for q, a in qa)

        siblings = "".join(f"<a class='pill' href='{self.url(f'best/{o.slug}/')}'>{esc(o.name)}</a>"
                           for o in lists if o.asset == b.asset and o.slug != b.slug)
        compare = ",".join(str(f.s.code) for f in top[:3])
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a><span>/</span><a href="{self.url('best/')}">Best funds</a></nav>
<header class="page-head">
  <div class="chips">{self.chip(b.asset)}{self.chip(f"{len(b.pool)} funds ranked")}{self.chip(f"Updated {self.as_of:%d %b %Y}")}</div>
  <h1>Best {esc(b.name.replace(" Funds", ""))} <span class="grad">funds</span> ({month})</h1>
  <p class="lead">The top {len(top)} {esc(b.name.lower())} in India by {P}-year return, out of {len(b.pool)} direct and
  single-plan funds with {P} years of history. Ranked from official AMFI NAVs and refreshed every night.</p>
</header>
<section class="card glow-card">
  <div class="eyebrow mb-2">Top 3 by {P}-year return</div>
  <ol class="top3">{summary}</ol>
  <div class="d-flex flex-wrap gap-2 mt-3">
    <a class="btn btn-grad" href="{self.url(f'compare/?f={compare}')}">Compare the top 3</a>
    <a class="btn btn-outline-light" href="{self.url(f'category/{b.cat_slug}/')}">All {b.universe} funds in this category</a>
  </div>
</section>
<div class="table-wrap"><table class="table table-hover align-middle mb-0 rank js-sortable"><thead><tr><th class='num'>#</th><th>Fund</th>
{''.join(f"<th class='num'>{y}Y</th>" for y in PERIODS)}<th class='num'>{SIP_YEARS}Y SIP value</th><th class='num'>Expense ratio</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<p class="note">Yearly returns (CAGR) of the growth option. Ranked by the {P}Y column. The last column is what
{inr(SIP_MONTHLY)}/month for {SIP_YEARS} years ({inr(SIP_MONTHLY * 12 * SIP_YEARS)} invested) is worth today.</p>
{self.best_kundli(b, funds)}
<article class="prose">
  <h2>The top {len(profiles)}, fund by fund</h2>
  {''.join(profiles)}
  <h2>The category at a glance</h2>
  <ul>{facts_html}</ul>
  <h2>How this list is made</h2>
  <p>Every fund in AMFI's {esc(b.category)} category with a direct or single plan and at least {P} years of NAV
  history is ranked by its {P}-year return, the yearly average (CAGR) from the NAV {P} years ago to the latest NAV
  ({self.as_of:%d %b %Y}). Regular plans are left out because they hold the same investments as the direct plan at a
  higher cost. Nothing is paid for, and no fund house is favoured: the list is rebuilt from the data every night.</p>
  <h2>Questions</h2>
  {faq}
  <p class="note">Past returns do not predict future returns. This list is information, not a recommendation to buy;
  mutual fund investments are subject to market risks.</p>
</article>
<section><div class="section-head"><h2>More {esc(b.asset.lower())} lists</h2></div><div class="pills">{siblings}</div></section>"""
        title = f"Best {b.name} in India ({month}): Top {len(top)} by {P}-Year Return"
        desc = (f"Top {len(top)} {b.name.lower()} ranked by {P}-year return from official AMFI data, updated "
                f"{self.as_of:%d %b %Y}. #1: {top[0].name} at {pct(top[0].returns[P])} a year.")
        return self.page(f"best/{b.slug}/", title, desc, body, "best")

    def best_index(self, lists: list[BestList]) -> str:
        groups = defaultdict(list)
        for b in lists:
            groups[b.asset].append(b)
        blocks = []
        for asset, bs in groups.items():
            cards = "".join(
                f"<div class='col'><a class='leader h-100' href='{self.url(f'best/{b.slug}/')}'>"
                f"<div class='leader-cat'>{esc(b.name)}</div><div class='leader-name'>{esc(b.top[0].s.name)}</div>"
                f"<div class='leader-ret {tone(b.top[0].returns[b.period])}'>{pct(b.top[0].returns[b.period])}"
                f"<span> / yr over {b.period}Y</span></div></a></div>" for b in bs)
            blocks.append(f"<section><div class='section-head'><h2>{esc(asset)}</h2></div>"
                          f"<div class='row row-cols-1 row-cols-sm-2 row-cols-lg-3 g-3 mt-1 leaders'>{cards}</div></section>")
        body = f"""
<header class="page-head">
  <h1>Best mutual funds by <span class="grad">category</span></h1>
  <p class="lead">The top 10 funds of {len(lists)} categories, ranked by trailing return from official AMFI NAVs and
  refreshed every night. Each card shows the current #1.</p>
</header>
{''.join(blocks)}
<p class="note">Sectoral and thematic funds, index funds, ETFs and funds of funds are not ranked, because funds in those
groups track different markets and can't be compared on return alone. Past returns do not predict future returns.</p>"""
        return self.page("best/", f"Best Mutual Funds in India ({self.as_of:%B %Y}): top funds in every category",
                         f"Top mutual funds in {len(lists)} categories, ranked by return from official AMFI data and "
                         "updated every night.", body, "best-index")

    # ------------------------------------------------------------ calculators

    def calculator_page(self, c: Calculator, calcs: list[Calculator]) -> str:
        others = "".join(f"<div class='col-md-6'><a class='card feature h-100' href='{self.url(f'calculators/{o.slug}/')}'>"
                         f"<h3>{esc(o.name)}</h3><p class='muted'>{esc(o.lead)}</p></a></div>"
                         for o in calcs if o.slug != c.slug)
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a><span>/</span><a href="{self.url('calculators/')}">Calculators</a></nav>
<header class="page-head">
  <div class="chips">{self.chip("Calculator")}{self.chip("Free, no sign-up")}</div>
  <h1>{esc(c.h1)}</h1>
  <p class="lead">{esc(c.lead)}</p>
</header>
<section class="card">{calc_widget(c)}</section>
{self.partner_box("Start a SIP in a direct plan", "Direct plans skip the distributor's commission, so more of your money stays invested. You can start one on these platforms.")}
<article class="prose">
  {c.body}
  <p class="note">Projections at a fixed yearly return, for illustration only. Real returns vary and are not
  guaranteed. This is not investment advice.</p>
</article>
<section><div class="section-head"><h2>More calculators</h2></div><div class="row g-3">{others}</div></section>"""
        return self.page(f"calculators/{c.slug}/", c.title, c.description, body, "calculator")

    def calculators_index(self, calcs: list[Calculator]) -> str:
        cards = "".join(f"<div class='col-md-6'><a class='card feature h-100' href='{self.url(f'calculators/{c.slug}/')}'>"
                        f"<div class='eyebrow mb-2'>Calculator</div><h3>{esc(c.name)}</h3>"
                        f"<p class='muted'>{esc(c.lead)}</p></a></div>" for c in calcs)
        body = f"""
<header class="page-head">
  <h1>Mutual fund <span class="grad">calculators</span></h1>
  <p class="lead">Plan a SIP, a lump sum, a monthly income or a goal. Each calculator shows what real funds returned,
  so you can pick a realistic rate. To replay a SIP on a fund's actual NAVs, open any fund page.</p>
</header>
<div class="row g-3 mt-2">{cards}</div>"""
        return self.page("calculators/", f"Mutual Fund Calculators: SIP, step-up, lump sum, SWP, goal | {SITE_NAME}",
                         "Free mutual fund calculators: SIP, step-up SIP, lump sum, SWP and goal planner, with real "
                         "category returns from AMFI data.", body, "calculators")

    def portfolio(self) -> str:
        body = f"""
<header class="page-head">
  <div class="chips">{self.chip("Free")}{self.chip("Private: nothing is uploaded")}</div>
  <h1>Portfolio <span class="grad">check-up</span></h1>
  <p class="lead">See what your mutual funds are really worth, what regular plans cost you in commission, where your
  money sits, and which funds have lagged their category.</p>
</header>
<section class="card glow-card" id="import">
  <div class="card-head"><h2>Import your statement</h2></div>
  <p class="muted">Use the Consolidated Account Statement (CAS) PDF from CAMS or KFintech. It lists every fund you
  hold, across all fund houses. The file is read inside your browser and never sent anywhere.</p>
  <div class="js-portfolio-import"></div>
  {self.cas_howto()}
</section>
<section class="card">
  <div class="card-head"><h2>Or add funds by hand</h2></div>
  <div class="search js-search" data-mode="add"><svg class="search-icon" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>
    <input class="form-control" type="search" placeholder="Search a fund you hold" aria-label="Add a fund" autocomplete="off"><ul class="results" role="listbox"></ul></div>
</section>
<div class="js-portfolio"></div>
<section class="cta d-flex justify-content-between align-items-center flex-wrap gap-3">
  <div><h2>Capital gains and tax harvesting</h2><p class="muted">The same statement shows the gains you've booked this
  year, the tax on them, and how much you can still book tax-free.</p></div>
  <a class="btn btn-grad btn-lg" href="{self.url('capital-gains/')}">Check my capital gains</a>
</section>
{self.partner_box("Switch regular plans to direct", "If you hold regular plans, you can buy the direct plan of the same fund on these platforms and stop paying commission on new money.")}
<article class="prose">
  <h2>What this check-up does</h2>
  <ul>
    <li><strong>Value and XIRR.</strong> Current value from the latest NAV, and your real yearly return (XIRR) from
    every purchase and redemption in the statement.</li>
    <li><strong>Cost of regular plans.</strong> For each regular plan, the gap between its return and the direct
    plan of the same fund over 3 years, turned into rupees a year on your holding.</li>
    <li><strong>Where your money is.</strong> Split by asset class, category and fund house.</li>
    <li><strong>Red flags.</strong> Several funds in one category, funds in the bottom quarter of their category
    over 3 and 5 years, and too much with one fund house.</li>
  </ul>
  <h2>Your privacy</h2>
  <p>The statement is opened and read by code running in your browser; it is never uploaded to {SITE_NAME} or anyone
  else. Your PAN, name, email and folio numbers are not read or kept. The funds and amounts are saved in this browser
  only, so the check-up is still here when you come back; <em>Clear portfolio</em> deletes them.</p>
  <p class="note">This check-up is information, not investment advice. Past returns do not predict future returns.</p>
</article>
<script defer src="{self.url('static/cas.js')}?v={self.version}"></script>
<script defer src="{self.url('static/casimport.js')}?v={self.version}"></script>
<script defer src="{self.url('static/portfolio.js')}?v={self.version}"></script>"""
        return self.page("portfolio/", f"Mutual Fund Portfolio Analyser: XIRR, commission and overlap check | {SITE_NAME}",
                         "Free mutual fund portfolio check-up: import your CAMS or KFintech CAS and see XIRR, the "
                         "commission regular plans cost you, allocation and red flags. Runs in your browser.",
                         body, "portfolio")

    # ------------------------------------------------------------ head-to-head pages

    def versus_links(self, vs: list[Versus], code: int | None = None) -> str:
        """Pills linking to matchups (those of one fund when code is given)."""
        pills = []
        for v in vs:
            if code is None:
                text = f"{v.a.name} vs {v.b.name}"
            elif code in (v.a.fund.s.code, v.b.fund.s.code):
                text = "vs " + (v.b.name if v.a.fund.s.code == code else v.a.name)
            else:
                continue
            pills.append(f"<a class='pill' href='{self.url(f'compare/{v.slug}/')}'>{esc(text)}</a>")
        return f"<div class='pills'>{''.join(pills)}</div>" if pills else ""

    def versus_page(self, v: Versus, same_cat: list[Versus]) -> str:
        A, B = v.a, v.b
        fa, fb = A.fund, B.fund
        an, bn = esc(A.name), esc(B.name)
        P = 5 if fa.returns.get(5) is not None and fb.returns.get(5) is not None else 3
        month = f"{self.as_of:%B %Y}"

        # Scorecard: (measure, A text, B text, A value, B value, higher is better)
        kind = plural_name(v.category).lower()   # "flexi cap funds"
        # Scorecard rows: (measure, A text, B text, A value, B value, higher is better, what leading on it means)
        score = [(f"{P}-year return (a year)", pct(fa.returns[P]), pct(fb.returns[P]), fa.returns[P], fb.returns[P],
                  True, f"{P}-year return")]
        n_roll, a_roll = len(v.roll_dates), v.a_roll_wins
        if n_roll >= 12:
            score.append((f"Rolling {ROLL_YEARS}-year periods won", f"{a_roll} of {n_roll}", f"{n_roll - a_roll} of {n_roll}",
                          a_roll, n_roll - a_roll, True, "consistency"))
        full_years = [y for y in v.years if y < self.as_of.year]
        a_cal = sum(A.calendar[y] > B.calendar[y] for y in full_years)
        if len(full_years) >= 2:
            score.append(("Calendar years ahead", f"{a_cal} of {len(full_years)}",
                          f"{len(full_years) - a_cal} of {len(full_years)}", a_cal, len(full_years) - a_cal, True,
                          "calendar years"))
        if A.drawdown and B.drawdown:
            score.append((f"Worst fall, last {RISK_YEARS} years", pct(A.drawdown.depth), pct(B.drawdown.depth),
                          A.drawdown.depth, B.drawdown.depth, True, "a smaller worst fall"))
        if A.vol is not None and B.vol is not None:
            score.append((f"Volatility, last {RISK_YEARS} years", pct(A.vol), pct(B.vol), A.vol, B.vol, False,
                          "lower volatility"))
        if fa.sip5 is not None and fb.sip5 is not None:
            score.append((f"{inr(SIP_MONTHLY)}/month SIP for {SIP_YEARS} years", inr(fa.sip5), inr(fb.sip5),
                          fa.sip5, fb.sip5, True, "the SIP result"))
        if fa.ter is not None and fb.ter is not None:
            score.append(("Expense ratio (a year)", pct(fa.ter, digits=2), pct(fb.ter, digits=2), fa.ter, fb.ter, False,
                          "lower costs"))

        def ahead(x, y, higher):
            if round(x, 4) == round(y, 4):
                return None
            return (x > y) == higher

        def join(xs):
            return " and ".join(xs) if len(xs) < 3 else ", ".join(xs[:-1]) + " and " + xs[-1]

        rows, a_on, b_on = [], [], []
        for label, at, bt, x, y, higher, phrase in score:
            w = ahead(x, y, higher)
            if w is not None:
                (a_on if w else b_on).append(phrase)
            rows.append(f"<tr><td>{esc(label)}</td><td class='num{' strong up' if w is True else ''}'>{at}</td>"
                        f"<td class='num{' strong up' if w is False else ''}'>{bt}</td>"
                        f"<td>{an if w is True else bn if w is False else 'Level'}</td></tr>")
        if len(a_on) == len(b_on):
            verdict = (f"Neither fund comes out clearly ahead: {an} leads on {join(a_on) or 'nothing'}, "
                       f"{bn} on {join(b_on) or 'nothing'}.")
        else:
            lead, lead_on, lag, lag_on = (an, a_on, bn, b_on) if len(a_on) > len(b_on) else (bn, b_on, an, a_on)
            verdict = (f"On the record so far, <strong>{lead}</strong> leads on {len(lead_on)} of {len(score)} measures: "
                       f"{join(lead_on)}." + (f" {lag} leads on {join(lag_on)}." if lag_on else ""))

        # Trailing returns with category ranks
        def rank(f, y):
            r = f.ranks.get(y)
            return f"<div class='sub'>#{r[0]} of {r[1]}</div>" if r else ""
        ret_rows = "".join(
            f"<tr><td>{y} year{'s' if y > 1 else ''}</td>"
            + "".join(f"<td class='num {tone(f.returns.get(y))}'>{pct(f.returns.get(y))}{rank(f, y)}</td>" for f in (fa, fb))
            + "</tr>" for y in PERIODS)
        if fa.ter is not None and fb.ter is not None:
            ret_rows += ("<tr><td>Expense ratio</td>" + "".join(
                f"<td class='num'>{pct(f.ter, digits=2)}</td>" for f in (fa, fb)) + "</tr>")
        if fa.aum is not None and fb.aum is not None:
            ret_rows += ("<tr><td>Fund size</td>" + "".join(f"<td class='num'>{crore(f.aum)}</td>" for f in (fa, fb)) + "</tr>")

        # Calendar years
        cal_html = ""
        if v.years:
            cal_rows = "".join(
                f"<tr><td>{y}{f' (to {self.as_of:%d %b})' if y == self.as_of.year else ''}</td>"
                + "".join(f"<td class='num {tone(s.calendar[y])}{' strong' if s.calendar[y] == max(A.calendar[y], B.calendar[y]) and y < self.as_of.year else ''}'>{pct(s.calendar[y])}</td>"
                          for s in (A, B)) + "</tr>"
                for y in reversed(v.years))
            best_y = max(full_years, key=lambda y: max(A.calendar[y], B.calendar[y]), default=None)
            worst_y = min(full_years, key=lambda y: min(A.calendar[y], B.calendar[y]), default=None)
            cal_txt = ""
            if full_years:
                cal_txt = (f"{an} did better in {a_cal} of the {len(full_years)} full calendar years both funds were "
                           f"running, {bn} in {len(full_years) - a_cal}.")
                if worst_y is not None and min(A.calendar[worst_y], B.calendar[worst_y]) < 0:
                    cal_txt += (f" In the weakest year, {worst_y}, {an} returned {pct(A.calendar[worst_y])} and {bn} "
                                f"{pct(B.calendar[worst_y])}.")
                if best_y is not None:
                    cal_txt += (f" In the strongest, {best_y}, {an} returned {pct(A.calendar[best_y])} and {bn} "
                                f"{pct(B.calendar[best_y])}.")
            cal_html = f"""
<h2>Year by year</h2>
<p>{cal_txt}</p>
<div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Year</th><th class='num'>{an}</th><th class='num'>{bn}</th></tr></thead>
<tbody>{cal_rows}</tbody></table></div>"""

        # Rolling returns
        roll_html = ""
        if n_roll >= 12:
            ar, br = [A.rolling[d] for d in v.roll_dates], [B.rolling[d] for d in v.roll_dates]
            first, last = v.roll_dates[0], v.roll_dates[-1]
            share = a_roll / n_roll
            lead = an if share > 0.5 else bn
            roll_html = f"""
<h2>Consistency: rolling {ROLL_YEARS}-year returns</h2>
<p>A single trailing return depends heavily on the start date. Rolling returns check every start date: for each month
end from {first:%b %Y} to {last:%b %Y}, the yearly return over the {ROLL_YEARS} years before it. {an} beat {bn} in
<strong>{a_roll} of these {n_roll}</strong> periods ({share:.0%}){f', so {lead} was ahead more often' if abs(share - .5) >= .1 else ', roughly an even split'}.</p>
<div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Rolling {ROLL_YEARS}-year return</th><th class='num'>{an}</th><th class='num'>{bn}</th></tr></thead><tbody>
<tr><td>Median</td><td class='num'>{pct(statistics.median(ar))}</td><td class='num'>{pct(statistics.median(br))}</td></tr>
<tr><td>Best</td><td class='num up'>{pct(max(ar))}</td><td class='num up'>{pct(max(br))}</td></tr>
<tr><td>Worst</td><td class='num {tone(min(ar))}'>{pct(min(ar))}</td><td class='num {tone(min(br))}'>{pct(min(br))}</td></tr>
<tr><td>Periods below 0%</td><td class='num'>{sum(x < 0 for x in ar)}</td><td class='num'>{sum(x < 0 for x in br)}</td></tr>
</tbody></table></div>"""

        # Risk
        risk = []
        for s in (A, B):
            d = s.drawdown
            if d and d.depth < 0:
                rec = (f"was back at its old high by {d.recovered:%d %b %Y}" if d.recovered
                       else "has not yet climbed back to that high")
                risk.append(f"{esc(s.name)}'s worst fall in the last {RISK_YEARS} years was <strong>{pct(d.depth)}</strong>, "
                            f"from {d.peak:%d %b %Y} to {d.trough:%d %b %Y}; it {rec}.")
        if A.vol is not None and B.vol is not None:
            calmer = an if A.vol < B.vol else bn
            risk.append(f"Month to month, {calmer} moved less: volatility of {pct(min(A.vol, B.vol))} a year against "
                        f"{pct(max(A.vol, B.vol))}.")
        risk_html = ("<h2>Risk: falls and swings</h2><p>" + " ".join(risk) + "</p>") if risk else ""

        sip_html = ""
        if fa.sip5 is not None and fb.sip5 is not None:
            diff = abs(fa.sip5 - fb.sip5)
            more = an if fa.sip5 > fb.sip5 else bn
            sip_html = (f"<h2>The same SIP in both</h2><p>{inr(SIP_MONTHLY)} a month for the last {SIP_YEARS} years "
                        f"({inr(fa.sip5_invested)} invested) is worth <strong>{inr(fa.sip5)}</strong> in {an} and "
                        f"<strong>{inr(fb.sip5)}</strong> in {bn} today: {inr(diff)} more in {more}. Try other amounts "
                        f"and dates on each fund's page.</p>")

        best = self.best_by_cat.get(v.cat_slug)
        best_txt = (f" See the <a href='{self.url(f'best/{best.slug}/')}'>top 10 {esc(best.name.lower())}</a> for how "
                    "they rank against the whole category.") if best else ""
        qa = [(f"Which is better, {an} or {bn}?",
               f"{verdict} Which suits you depends on your goal, how long you will stay invested and how much of a fall "
               "you can sit through; past returns don't predict future returns."),
              ("Which has given higher returns?",
               f"Over {P} years to {self.as_of:%d %b %Y}, {an} returned {pct(fa.returns[P])} a year and {bn} "
               f"{pct(fb.returns[P])}.")]
        if A.drawdown and B.drawdown and A.vol is not None and B.vol is not None:
            qa.append(("Which is riskier?",
                       f"In the last {RISK_YEARS} years {an} fell as much as {pct(-A.drawdown.depth)} from a high and {bn} "
                       f"{pct(-B.drawdown.depth)}; their volatility was {pct(A.vol)} and {pct(B.vol)} a year."))
        qa.append(("Can I hold both?",
                   f"You can, but both are {esc(kind)}, so they buy from the same pool of stocks "
                   "and often hold many of the same companies. Two funds in one category add little "
                   "diversification; the <a href='" + self.url('portfolio/') + "'>portfolio check-up</a> flags this."))
        faq = "".join(f"<h3>{q}</h3><p>{a}</p>" for q, a in qa)
        schema = json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": html.unescape(q),
             "acceptedAnswer": {"@type": "Answer", "text": re.sub(r"<[^>]+>", "", html.unescape(a))}} for q, a in qa]})

        others = self.versus_links([o for o in same_cat if o.slug != v.slug])
        more = (f"<section><div class='section-head'><h2>More {esc(kind.removesuffix(' funds'))} comparisons</h2></div>"
                f"{others}</section>") if others else ""
        body = f"""
<nav class="crumbs"><a href="{self.url('')}">Home</a><span>/</span><a href="{self.url('compare/')}">Compare</a><span>/</span><a href="{self.url(f'category/{v.cat_slug}/')}">{esc(v.category)}</a></nav>
<header class="page-head">
  <div class="chips">{self.chip(v.category)}{self.chip(f"Updated {self.as_of:%d %b %Y}")}</div>
  <h1>{an} <span class="grad">vs</span> {bn}</h1>
  <p class="lead">Two {esc(kind)}, direct growth plans, compared on returns, consistency, risk and
  the same SIP. Every figure is worked out from official AMFI NAVs to {self.as_of:%d %b %Y} and refreshed every night.</p>
</header>
<section class="card glow-card">
  <div class="eyebrow mb-2">The short answer</div>
  <p class="mb-3">{verdict}</p>
  <div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Measure</th><th class='num'>{an}</th><th class='num'>{bn}</th><th>Ahead</th></tr></thead>
  <tbody>{''.join(rows)}</tbody></table></div>
</section>
<section class="card"><div class="js-vs" data-codes="{fa.s.code},{fb.s.code}" data-names="{an}|{bn}"></div></section>
<article class="prose">
  <h2>Returns</h2>
  <p>Yearly average returns (CAGR) to {self.as_of:%d %b %Y}, with each fund's rank among direct plans in the category,
  then what each fund charges and how much it manages.</p>
  <div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Period</th><th class='num'><a href="{self.url(f'fund/{fa.slug}/')}">{an}</a></th><th class='num'><a href="{self.url(f'fund/{fb.slug}/')}">{bn}</a></th></tr></thead>
  <tbody>{ret_rows}</tbody></table></div>
  {cal_html}
  {roll_html}
  {risk_html}
  {sip_html}
  <h2>Questions</h2>
  {faq}
  <h2>How this comparison is made</h2>
  <p>Both funds' direct growth NAVs come from AMFI, cleaned of data-entry errors and adjusted for unit splits.
  Calendar-year returns run from the last NAV of one year to the last NAV of the next. Rolling returns are measured at
  every month end. The worst fall is the largest drop from a high to a later low in the last {RISK_YEARS} years, and
  volatility is the annualised spread of monthly returns over the same years. Nothing here is paid for.{best_txt}</p>
  <p class="note">Past returns do not predict future returns. This comparison is information, not a recommendation to
  buy or sell; mutual fund investments are subject to market risks.</p>
</article>
<section class="cta d-flex justify-content-between align-items-center flex-wrap gap-3">
  <div><h2>Add more funds</h2><p class="muted">Put these two next to up to two others, with your own SIP amount.</p></div>
  <a class="btn btn-grad btn-lg" href="{self.url(f'compare/?f={fa.s.code},{fb.s.code}')}">Open in Compare</a>
</section>
{more}
<script type="application/ld+json">{schema}</script>"""
        r_a, r_b = pct(fa.returns[P]), pct(fb.returns[P])
        title = f"{A.name} vs {B.name}: Returns, Risk and SIP Compared ({month})"
        desc = (f"{A.name} vs {B.name}: {P}-year return {r_a} vs {r_b} a year, rolling returns, worst fall and the "
                f"same SIP in both, from official AMFI data updated {self.as_of:%d %b %Y}.")
        return self.page(f"compare/{v.slug}/", title, desc, body, "versus")

    def cas_howto(self) -> str:
        return """<details class="howto">
    <summary>How to get your CAS (free, takes 2 minutes)</summary>
    <ol>
      <li>Go to <a href="https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement" rel="nofollow noopener" target="_blank">CAMS → Consolidated Account Statement</a>
      (or the CAS page on <a href="https://mfs.kfintech.com/investor/General/ConsolidatedAccountStatement" rel="nofollow noopener" target="_blank">KFintech</a>).</li>
      <li>Choose <strong>Detailed</strong> (it includes transactions, needed for XIRR and capital gains) and the period
      <strong>Specific period</strong> from your first investment to today.</li>
      <li>Enter the email registered with your folios and choose a password for the PDF.</li>
      <li>The statement arrives by email in a few minutes. Open it here with that password.</li>
    </ol>
  </details>"""

    def gains_page(self) -> str:
        R, fy = TAX_RULES, fy_label(self.as_of)
        fy_end = financial_year(self.as_of)[1]
        ex, eq_lt, eq_st, o_lt = inr(R["exemption"]), pct(R["eqLtRate"]), pct(R["eqStRate"], digits=0), pct(R["otherLtRate"])
        lakh = f"₹{R['exemption'] / 100_000:g} lakh"
        saving = R["exemption"] * R["eqLtRate"] * (1 + R["cess"])
        qa = [
            (f"Are long-term gains up to {lakh} tax-free every year?",
             f"Yes. In {fy} the first {ex} of long-term gains from equity funds and listed shares together is exempt; "
             f"gains above it are taxed at {eq_lt} plus cess. The allowance is per person, per year, and an unused "
             "part does not carry forward, which is why booking gains each year (tax-gain harvesting) saves tax."),
            ("How is a SIP taxed?",
             "Every SIP instalment is a separate purchase with its own date. When you sell, the oldest units go first, "
             f"so instalments older than {R['eqLtMonths']} months are long-term and newer ones short-term. The table "
             "above shows when your next instalments turn long-term."),
            ("Is switching from a regular plan to a direct plan taxable?",
             "Yes. A switch is a sale of the regular plan and a purchase of the direct plan, so any gain on the units "
             "switched is taxed. Switching units that are already long-term, within the yearly allowance, keeps the "
             "tax at zero."),
            ("Can I buy the same fund back straight after selling?",
             "Nothing in the Income-tax Act stops you buying back right away, and that is how gain harvesting works. "
             f"The new units start a fresh {R['eqLtMonths']}-month holding period, and stamp duty of 0.005% applies "
             "on the purchase."),
            ("What is grandfathering?",
             "Long-term gains on equity funds were tax-free until 31 January 2018. For units bought on or before that "
             "day, the cost used for tax is the higher of what you paid and the NAV on 31 January 2018 (but not more "
             "than the sale value), so gains made before then stay untaxed. The calculator applies this from the "
             "NAV history."),
            ("How are debt funds taxed now?",
             "Debt funds that put more than 65% of their money in bonds and money-market instruments (\"specified "
             "mutual funds\") bought on or after 1 April 2023 have no long-term rate: every gain is added to your "
             f"income and taxed at your slab rate. Units bought before that turn long-term after "
             f"{R['otherLtMonths']} months and are taxed at {o_lt}."),
        ]
        faq = "".join(f"<h3>{q}</h3><p>{a}</p>" for q, a in qa)
        schema = json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in qa]})
        body = f"""
<header class="page-head">
  <div class="chips">{self.chip("Free")}{self.chip(f"FY {fy} rules")}{self.chip("Private: nothing is uploaded")}</div>
  <h1>Capital gains <span class="grad">& tax harvesting</span></h1>
  <p class="lead">Import your CAS and see the mutual fund gains you've booked in {fy}, the tax on them, how much of
  the {lakh} tax-free allowance is left, and exactly which units to sell before 31 March to use it.</p>
</header>
<section class="card glow-card" id="import">
  <div class="card-head"><h2>Import your statement</h2></div>
  <p class="muted">Use the <strong>detailed</strong> Consolidated Account Statement (CAS) PDF from CAMS or KFintech,
  covering the period from your first investment. Gains are worked out purchase by purchase, so the statement needs
  every transaction. The file is read inside your browser and never sent anywhere.</p>
  <div class="js-gains-import"></div>
  {self.cas_howto()}
</section>
<div class="js-gains"></div>
<article class="prose">
  <h2>Tax on mutual fund gains in {fy}</h2>
  <div class="table-wrap"><table class="table align-middle mb-0"><thead><tr><th>Fund type</th><th>Long-term after</th>
  <th>Long-term gains</th><th>Short-term gains</th></tr></thead><tbody>
  <tr><td><strong>Equity-oriented</strong><div class="sub">65%+ in Indian shares: equity and ELSS funds, index funds and ETFs on Indian indices, arbitrage, aggressive hybrid</div></td>
  <td>{R['eqLtMonths']} months</td><td>{eq_lt} above {ex} a year</td><td>{eq_st}</td></tr>
  <tr><td><strong>Debt, bought on or after 1 Apr 2023</strong><div class="sub">More than 65% in bonds and money-market instruments</div></td>
  <td>Never</td><td>–</td><td>Your slab rate</td></tr>
  <tr><td><strong>Debt, bought before 1 Apr 2023</strong></td><td>{R['otherLtMonths']} months</td><td>{o_lt}</td><td>Your slab rate</td></tr>
  <tr><td><strong>Everything else</strong><div class="sub">Gold and silver funds, international funds, most multi-asset funds and funds of funds</div></td>
  <td>{R['otherLtMonths']} months</td><td>{o_lt}</td><td>Your slab rate</td></tr>
  </tbody></table></div>
  <p class="note">Plus {pct(R['cess'], digits=0)} health and education cess on the tax, and surcharge at higher incomes.
  Rates as set by the Finance (No. 2) Act 2024 for sales from 23 July 2024, unchanged for {fy}.</p>

  <h2>What is tax-gain harvesting?</h2>
  <p>The first {ex} of long-term equity gains each year is tax-free, but only if you actually book them, and an unused
  allowance is lost on 31 March. Harvesting means selling units with long-term gains up to the allowance and buying
  the same fund straight back. Your money stays invested in the same fund, but its cost is now higher, so the gain
  that will be taxed later is smaller.</p>
  <p>Booking the full {ex} every year saves up to <strong>{inr(saving)}</strong> of tax per year ({eq_lt} plus cess),
  on gains you would otherwise pay tax on when you finally sell. The calculator above finds the units to sell:
  sales always take the oldest units first, so it works through each fund's oldest purchases, stops before units
  that are still short-term, at a loss or in an ELSS lock-in, and starts with the funds that book the most gain
  for the least money moved.</p>
  <p>Do it a few working days before {fy_end:%d %B %Y}: a redemption counts on the date its NAV is applied.</p>

  <h2>How the calculator works</h2>
  <ul>
    <li><strong>First in, first out.</strong> Every redemption in your statement is matched to your oldest units, as
    the law requires, to split gains into short- and long-term.</li>
    <li><strong>This year's gains</strong> are the sales dated from 1 April. Short-term losses are set off against any
    gains and long-term losses only against long-term gains; then the {ex} allowance comes off equity long-term gains.</li>
    <li><strong>Grandfathering</strong> for equity units bought by 31 January 2018 uses that day's NAV from our data.</li>
    <li><strong>ELSS</strong> units stay locked for 3 years from each purchase, so they are never suggested for sale early.</li>
    <li><strong>Tax type.</strong> Each fund's type comes from its category and name. Hybrid funds and funds of funds
    vary, so check those against the fund's factsheet and change the type in the table if needed.</li>
  </ul>
  <h2>Questions</h2>
  {faq}
  <p class="note">An estimate to help you plan, not tax advice. It leaves out surcharge, exit loads and gains outside
  mutual funds unless you enter them. The capital gains statement from CAMS or KFintech is the figure to use when you
  file; check with a chartered accountant for anything unusual. Rules last reviewed {dt.date.fromisoformat(R['reviewed'] + '-01'):%B %Y}.</p>
</article>
<script type="application/ld+json">{schema}</script>
<script defer src="{self.url('static/cas.js')}?v={self.version}"></script>
<script defer src="{self.url('static/gains.js')}?v={self.version}"></script>
<script defer src="{self.url('static/casimport.js')}?v={self.version}"></script>
<script defer src="{self.url('static/gains-page.js')}?v={self.version}"></script>"""
        return self.page("capital-gains/", f"Mutual Fund Capital Gains Tax Calculator & Tax Harvesting (FY {fy}) | {SITE_NAME}",
                         f"Free capital gains calculator for mutual funds, FY {fy}: import your CAS to see LTCG and STCG, "
                         f"the tax, the {lakh} exemption left and which units to sell to harvest it. Runs in your browser.",
                         body, "gains", {"tax": TAX_RULES})

    def compare(self, vs: list[Versus] | None = None) -> str:
        groups: dict[str, list[Versus]] = defaultdict(list)
        for v in vs or []:
            groups[v.category].append(v)
        popular = "".join(f"<section><div class='section-head'><h2>{esc(cat)}</h2></div>{self.versus_links(items)}</section>"
                          for cat, items in groups.items())
        if popular:
            popular = ("<section class='mt-4'><div class='section-head'><h2>Popular head-to-heads</h2></div>"
                       "<p class='muted'>Two funds at a time, with rolling returns, calendar years, worst falls and the "
                       f"same SIP, rebuilt from the data every night.</p></section>{popular}")
        body = """
<header class="page-head">
  <h1>Compare <span class="grad">funds</span></h1>
  <p class="lead">Add up to four funds. The chart shows how ₹100 grew in each from the same start date.</p>
</header>
<div class="search js-search" data-mode="add"><svg class="search-icon" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>
  <input class="form-control form-control-lg" type="search" placeholder="Add a fund" aria-label="Add a fund" autocomplete="off"><ul class="results" role="listbox"></ul></div>
<div class="js-compare"></div>""" + popular
        return self.page("compare/", f"Compare mutual funds | {SITE_NAME}",
                         ("Compare returns, risk, costs and SIP results of Indian mutual funds side by side, "
                          "direct plans and regular plans."), body, "compare")


def isin_map(schemes: list[amfi.Scheme], funds: dict[int, Fund]) -> dict[str, list[int]]:
    """ISIN -> [code of a fund on the site, 1 if that is the holding itself, 0 if it is the growth option of the
    same scheme and plan (for IDCW holdings, whose own NAV the site doesn't track)]. Used to read statements."""
    growth = {(f.s.amc.lower(), amfi._norm(f.s.name), f.s.plan): code for code, f in funds.items()}
    out: dict[str, list[int]] = {}
    for s in schemes:
        if s.code in funds:
            target = [s.code, 1]
        elif (code := growth.get((s.amc.lower(), amfi._norm(s.name), s.plan))) is not None:
            target = [code, 0]
        else:
            continue
        for isin in s.extra.get("isins", []):
            out.setdefault(isin, target)
    return out


def load_partners(path: Path) -> list[dict]:
    """Broker referral links: [{"name": "...", "url": "https://...", "note": "optional short line"}]."""
    if not path.exists():
        return []
    partners = json.loads(path.read_text())
    for p in partners:
        if not (isinstance(p.get("name"), str) and p["name"].strip()):
            raise ValueError(f"{path}: every partner needs a name: {p}")
        if not re.fullmatch(r"https://[^\s'\"<>]+", p.get("url", "")):
            raise ValueError(f"{path}: {p['name']} needs an https:// url")
    return partners


def quality_json(q: dict) -> str:
    """The data-quality numbers for machines: dates as ISO strings, checks as objects."""
    def plain(v):
        if isinstance(v, dt.date):
            return v.isoformat()
        if isinstance(v, dict):
            return {str(k): plain(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [plain(x) for x in v]
        if hasattr(v, "ok"):
            return {"name": v.name, "ok": v.ok, "detail": v.detail}
        return round(v, 2) if isinstance(v, float) else v
    return json.dumps(plain(q), indent=1)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(base: str, site_url: str | None, adsense: str | None = None, agent_url: str | None = None,
          newsletter_form: str | None = None) -> None:
    t0 = time.time()
    schemes = amfi.parse_latest((RAW_DIR / "NAVAll.txt").read_text(encoding="utf-8"))
    # Full names expose unclaimed, IDCW and legacy plans that NAVAll's bare names hide. AMFI stopped publishing them
    # in December 2026, so a saved copy (from history downloads up to 3 Dec 2026) comes first; a downloaded chunk's
    # name replaces it only when it says more than the bare name.
    with gzip.open(SCHEME_NAMES, "rt", encoding="utf-8") as fh:
        names = amfi.parse_history_names(fh.read())
    chunks = sorted(HISTORY_DIR.glob("*.txt.gz"))
    if chunks:
        bare = {s.code: amfi.bare_key(s.name) for s in schemes}
        with gzip.open(chunks[-1], "rt", encoding="utf-8", errors="replace") as fh:
            names.update({c: v for c, v in amfi.parse_history_names(fh.read()).items()
                          if amfi.bare_key(v[0]) != bare.get(c)})
    fixed = amfi.apply_history_names(schemes, names)
    print(f"full names: {fixed} schemes corrected ({len(names)} names known)")
    dropped: Counter = Counter()
    funds = select_universe(schemes, dropped)
    # The latest day that has arrived; liquid funds' advance weekend NAVs don't move it forward.
    as_of = max((f.s.nav_date for f in funds.values() if f.s.nav_date <= today_ist()),
                default=max(f.s.nav_date for f in funds.values()))
    pairs = pair_plans(funds)
    print(f"universe: {len(funds)} funds, {pairs} direct/regular pairs, NAVs as of {as_of}")
    ter, aum_period, sizes = load_costs(RAW_DIR / "costs")
    for f in funds.values():
        f.ter, f.aum = ter_of(f, ter), sizes.size_of(f.s.code, f.pair)
    ter_peers(funds)
    print(f"costs: expense ratio for {sum(f.ter is not None for f in funds.values())} funds, "
          f"size for {sum(f.aum is not None for f in funds.values())} ({aum_period or 'no AUM file'})")

    parquet = DATA_DIR / "nav.parquet"
    loaded = load_history(funds, parquet)
    print(f"history: {loaded['rows']:,} NAV rows -> {parquet} ({loaded['universe_rows']:,} for tonight's funds, "
          f"{loaded['retained_funds']:,} funds kept outside it), {loaded['corrected']:,} late corrections, "
          f"{loaded['shrunk']:,} funds lost rows ({time.time() - t0:.0f}s)")
    t_history = time.time() - t0

    if DIST.exists():
        shutil.rmtree(DIST)
    shutil.copytree(WEB_DIR / "static", DIST / "static")
    shutil.copy(WEB_DIR / "favicon.ico", DIST / "favicon.ico")  # crawlers ask for /favicon.ico at the root
    t1 = time.time()
    stats = analyse(funds, parquet, DIST / "data" / "nav", as_of)
    t_analyse = time.time() - t1
    print(f"cleaning: {stats['spikes']} spikes removed, {stats['splits']} unit splits adjusted")
    rank_in_category(funds)
    gap = direct_regular_gap(funds)
    dbt_summary = warehouse.run(funds, DATA_DIR, DIST)
    if dbt_summary:
        print(f"dbt: {dbt_summary['models']} models, {dbt_summary['passed']} of {dbt_summary['tests']} tests pass "
              f"({dbt_summary['seconds']}s)" + (f"; failed: {', '.join(dbt_summary['failed'])}" if dbt_summary["failed"] else ""))

    fields = ["code", "name", "amc", "asset", "category", "plan", "pair", "nav", "navDate",
              "r1", "r3", "r5", "r10", "start", "slug", "cat", "tax", "ter", "aum"]
    rows_out = [[f.s.code, f.name, f.s.amc, f.s.asset_class, f.s.category, f.s.plan, f.pair, f.s.nav,
                 f.s.nav_date.isoformat(), *[None if f.returns.get(y) is None else round(f.returns[y], 5)
                                             for y in PERIODS],
                 f.start.isoformat() if f.start else None, f.slug, f.cat_slug,
                 tax_class(f.s.asset_class, f.s.category, f.name),
                 None if f.ter is None else round(f.ter, 5), None if f.aum is None else round(f.aum)]
                for f in sorted(funds.values(), key=lambda f: f.name)]
    write(DIST / "data" / "isin.json", json.dumps(isin_map(schemes, funds), separators=(",", ":")))
    write(DIST / "data" / "funds.json", json.dumps({"asOf": as_of.isoformat(), "fields": fields, "funds": rows_out},
                                                    separators=(",", ":")))

    r = Renderer(base, site_url, as_of, adsense, agent_url)
    r.aum_period = aum_period
    r.newsletter_form = newsletter_form
    r.partners = load_partners(WEB_DIR / "partners.json")
    print(f"referral partners: {len(r.partners)}")
    lists = best_lists(funds)
    r.best_by_cat = {b.cat_slug: b for b in lists}
    versus = build_versus(funds, as_of, nav_file_reader(DIST / "data" / "nav"))
    vs_by_code: dict[int, list[Versus]] = defaultdict(list)
    vs_by_cat: dict[str, list[Versus]] = defaultdict(list)
    for v in versus:
        vs_by_cat[v.cat_slug].append(v)
        for side in (v.a, v.b):
            vs_by_code[side.fund.s.code].append(v)
    for v in versus:
        write(DIST / "compare" / v.slug / "index.html", r.versus_page(v, vs_by_cat[v.cat_slug]))
    print(f"head-to-head pages: {len(versus)}")
    categories: dict[str, list[Fund]] = defaultdict(list)
    for f in funds.values():
        categories[f.cat_slug].append(f)
        # A regular plan links to its direct plan's matchups.
        write(DIST / "fund" / f.slug / "index.html", r.fund_page(f, funds, vs_by_code.get(f.s.code) or vs_by_code.get(f.pair)))
    for slug, members in categories.items():
        write(DIST / "category" / slug / "index.html", r.category_page(slug, members, vs_by_cat.get(slug)))
    from pipeline.guides import build_guides
    guides = build_guides(funds, as_of, r.url, parquet)
    for g in guides:
        write(DIST / "guides" / g.slug / "index.html", r.guide_page(g, guides))
    write(DIST / "guides" / "index.html", r.guides_index(guides))
    print(f"guides: {len(guides)} written")
    for b in lists:
        write(DIST / "best" / b.slug / "index.html", r.best_page(b, lists, funds))
    write(DIST / "best" / "index.html", r.best_index(lists))
    rates = category_rates(funds, r.url, {b.cat_slug: r.url(f"best/{b.slug}/") for b in lists}, as_of)
    calcs = build_calculators(rates, r.url)
    for c in calcs:
        write(DIST / "calculators" / c.slug / "index.html", r.calculator_page(c, calcs))
    write(DIST / "calculators" / "index.html", r.calculators_index(calcs))
    print(f"best lists: {len(lists)}, calculators: {len(calcs)}")
    write(DIST / "compare" / "index.html", r.compare(versus))
    write(DIST / "portfolio" / "index.html", r.portfolio())
    write(DIST / "capital-gains" / "index.html", r.gains_page())
    features = ([(c.name, f"calculators/{c.slug}/", c.lead) for c in calcs]
                + [("Portfolio check-up", "portfolio/", "Import your CAS and see your XIRR and what regular plans cost you."),
                   ("Capital gains and tax harvesting", "capital-gains/",
                    "See the gains you've booked this year and how much you can still book tax-free before 31 March.")]
                + [(g.title, f"guides/{g.slug}/", g.summary) for g in guides])
    issue = build_newsletter(funds, lists, gap, as_of, parquet, r.url, features)
    hero = hero_sip(funds, nav_file_reader(DIST / "data" / "nav"), as_of)
    write(DIST / "index.html", r.home(categories, gap, funds, guides, calcs, lists, issue, versus, hero))
    write(DIST / "newsletter" / "index.html", r.newsletter_page(issue))
    if issue and site_url:
        write(DIST / "newsletter" / "latest" / "email.html", email_html(issue, r.site_url, r.url))
        write(DIST / "newsletter" / "latest" / "meta.json", json.dumps(
            {"asOf": issue.as_of.isoformat(), "subject": issue.subject, "preview": issue.preview}))
    print(f"newsletter: {issue.subject if issue else 'skipped (not enough data)'}")
    write(DIST / "privacy" / "index.html", r.privacy())
    write(DIST / "about" / "index.html", r.about(len(funds)))
    write(DIST / "contact" / "index.html", r.contact())
    lo, hi = RETURN_BOUNDS
    q = {"as_of": as_of, "built": today_ist(),
         "universe": {"amfi": len(schemes), "kept": len(funds), "dropped": dict(dropped), "pairs": pairs},
         "history": history_profile(parquet, today_ist(), list(funds)), "loaded": loaded, "dbt": dbt_summary,
         "previous": last_record(DATA_DIR / "quality-history.jsonl", today_ist()),
         "with_1y": sum(f.returns.get(1) is not None for f in funds.values()), "cleaning": stats, "series": stats["funds"],
         "recent_navs": sum(f.s.nav_date >= as_of - dt.timedelta(days=MAX_AGE_DAYS) for f in funds.values()),
         "odd_returns": [f.name for f in funds.values() if f.returns.get(1) is not None and not lo <= f.returns[1] <= hi],
         "costs": {"ter": sum(f.ter is not None for f in funds.values()), "aum": sum(f.aum is not None for f in funds.values()),
                   "aum_period": aum_period},
         "spans": {y: sum(f.start is not None and f.start <= add_years(as_of, -y) for f in funds.values()) for y in (1, 5, 10)},
         "timing": {"history": t_history, "analyse": t_analyse, "total": time.time() - t0}}
    q["checks"] = run_checks(q)
    trend = update_history(DATA_DIR / "quality-history.jsonl", history_record(q))
    write(DIST / "data" / "quality-history.json", json.dumps(trend, separators=(",", ":")))
    write(DIST / "data-quality" / "index.html", r.quality_page(q, funds, trend))
    write(DIST / "data" / "quality.json", quality_json(q))
    print(f"data quality: {sum(c.ok for c in q['checks'])} of {len(q['checks'])} checks pass")
    if adsense:
        # ads.txt must sit at the domain root, so ads need the site served at "/" on its own domain.
        write(DIST / "ads.txt", f"google.com, {adsense.removeprefix('ca-')}, DIRECT, f08c47fec0942fa0\n")
    write(DIST / "404.html", r.page("404.html", "Page not found", "", "<h1>Page not found</h1><p><a href='"
                                    + r.url("") + "'>Go to the home page</a></p>", "404"))
    if site_url:
        urls = ([r.url(""), r.url("best/"), r.url("calculators/"), r.url("portfolio/"), r.url("capital-gains/"), r.url("newsletter/"), r.url("compare/"), r.url("guides/"), r.url("about/"),
                 r.url("contact/"), r.url("data-quality/"), r.url("privacy/")]
                + [r.url(f"best/{b.slug}/") for b in lists] + [r.url(f"calculators/{c.slug}/") for c in calcs]
                + [r.url(f"guides/{g.slug}/") for g in guides] + [r.url(f"compare/{v.slug}/") for v in versus])
        urls += [r.url(f"category/{s}/") for s in categories] + [r.url(f"fund/{f.slug}/") for f in funds.values()]
        write(DIST / "sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n'
              '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
              + "".join(f"<url><loc>{esc(r.site_url + u)}</loc><lastmod>{as_of}</lastmod></url>" for u in urls)
              + "</urlset>\n")
        write(DIST / "robots.txt", f"User-agent: *\nAllow: /\nSitemap: {r.site_url}{r.url('sitemap.xml')}\n")
    write(DIST / "data" / "build.json", json.dumps({"asOf": as_of.isoformat(), "funds": len(funds), "pairs": pairs,
                                                     "navRows": loaded["universe_rows"], "cleaning": stats, "directRegularGap": gap,
                                                     "builtAt": dt.datetime.now(dt.timezone.utc).isoformat()}))
    if gap:
        print(f"direct vs regular: median 5y gap {gap['median'] * 100:.2f}%/yr across {gap['pairs']} pairs")
    print(f"built {len(funds)} fund pages, {len(categories)} category pages in {time.time() - t0:.0f}s -> {DIST}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default="/", help="URL path the site is served under, e.g. /fundkundli/")
    p.add_argument("--site-url", help="public origin, e.g. https://example.com (enables sitemap and canonical links)")
    p.add_argument("--adsense", help="AdSense publisher ID, e.g. ca-pub-1234567890123456 (adds Auto ads and ads.txt)")
    p.add_argument("--agent-url", help="URL of the deployed assistant Worker (agent/); adds the chat widget")
    p.add_argument("--newsletter-form", help="Brevo sign-up form URL (https://...sibforms.com/serve/...); adds sign-up forms")
    args = p.parse_args(argv)
    if args.adsense and not re.fullmatch(r"ca-pub-\d{10,20}", args.adsense):
        p.error("--adsense must look like ca-pub-1234567890123456")
    if args.agent_url and not re.fullmatch(r"https://[\w.-]+(/[\w./-]*)?|http://127\.0\.0\.1:\d+/?", args.agent_url):
        p.error("--agent-url must be an https:// URL")
    if args.newsletter_form and not re.fullmatch(r"https://[\w-]+\.sibforms\.com/serve/[\w=-]+", args.newsletter_form):
        p.error("--newsletter-form must be a Brevo form URL like https://xxxx.sibforms.com/serve/MUIF...")
    build(args.base, args.site_url or None, args.adsense or None, args.agent_url or None, args.newsletter_form or None)


if __name__ == "__main__":
    main()
