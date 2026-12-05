"""The weekly email, written from the night's data.

Each nightly build writes the current issue: dist/newsletter/latest/email.html (inline-styled for email clients,
with Brevo's {{ unsubscribe }} link), meta.json (subject, preview text, date) and a web version on the newsletter
page. A weekly workflow sends whatever is latest (pipeline/send_newsletter.py), so the email always carries the
most recent NAVs. Every figure is computed here; nothing is written by hand week to week.
"""
from __future__ import annotations

import datetime as dt
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from pipeline.fmt import esc, pct

WEEK_CATEGORIES = (
    ("Equity", "Large Cap Fund", "Large caps"), ("Equity", "Flexi Cap Fund", "Flexi caps"),
    ("Equity", "Mid Cap Fund", "Mid caps"), ("Equity", "Small Cap Fund", "Small caps"),
    ("Equity", "ELSS (Tax Saver)", "ELSS"), ("Hybrid", "Aggressive Hybrid Fund", "Aggressive hybrid"),
    ("Hybrid", "Balanced Advantage", "Balanced advantage"), ("Debt", "Liquid Fund", "Liquid"),
)
LEADER_LISTS = ("large-cap-funds", "flexi-cap-funds", "mid-cap-funds", "small-cap-funds", "elss-tax-saver-funds")
MAX_WEEK_MOVE = 0.25  # bigger one-week moves are almost always a unit split in the raw NAVs, not a return


@dataclass
class Issue:
    as_of: dt.date
    subject: str
    preview: str
    sections: list[tuple[str, str]]   # (heading, inner HTML using only tags the email renderer styles)
    moves: dict[str, float] = field(default_factory=dict)   # category label -> median one-week return


def week_returns(parquet: Path, codes: list[int], as_of: dt.date) -> dict[int, float]:
    con = duckdb.connect()
    con.execute("CREATE TABLE u (code INTEGER)")
    con.executemany("INSERT INTO u VALUES (?)", [(c,) for c in codes])
    week_ago = as_of - dt.timedelta(days=7)
    rows = con.execute(f"""
        SELECT code,
               arg_max(nav, d) FILTER (WHERE d <= DATE '{as_of}'),
               max(d) FILTER (WHERE d <= DATE '{as_of}'),
               arg_max(nav, d) FILTER (WHERE d <= DATE '{week_ago}')
        FROM '{parquet}' WHERE code IN (SELECT code FROM u) AND d > DATE '{as_of - dt.timedelta(days=20)}'
        GROUP BY code""").fetchall()
    out = {}
    for code, now, last, then in rows:
        # Only funds priced in the last few days, so a stale NAV doesn't pass for a quiet week.
        if now and then and last and (as_of - last).days <= 4:
            r = now / then - 1
            if abs(r) <= MAX_WEEK_MOVE:
                out[code] = r
    return out


def build_issue(funds: dict, lists: list, gap: dict | None, as_of: dt.date, parquet: Path,
                url: Callable[[str], str], features: list[tuple[str, str, str]]) -> Issue | None:
    """features: (title, path, one line) for tools and guides; one is picked per week, in turn."""
    week = week_returns(parquet, list(funds), as_of)
    if len(week) < 100:
        return None
    link = lambda path, text: f"<a href='{url(path)}'>{esc(text)}</a>"  # noqa: E731
    sections: list[tuple[str, str]] = []

    cat_rows, moves = [], {}
    for asset, cat, label in WEEK_CATEGORIES:
        xs = [week[c] for c, f in funds.items() if f.s.asset_class == asset and f.s.category == cat
              and f.s.plan != "Regular" and c in week]
        if len(xs) >= 5:
            m = statistics.median(xs)
            moves[label] = m
            cat_slug = next(f.cat_slug for f in funds.values() if f.s.asset_class == asset and f.s.category == cat)
            cat_rows.append(f"<tr><td>{link(f'category/{cat_slug}/', label)}</td>"
                            f"<td class='num {'up' if m > 0 else 'down' if m < 0 else ''}'>{pct(m, signed=True, digits=2)}</td></tr>")
    if cat_rows:
        sections.append(("The week by category",
                         "<p>Median one-week return of direct plans in each category.</p>"
                         f"<table><tbody>{''.join(cat_rows)}</tbody></table>"))

    pool = [(week[c], f) for c, f in funds.items() if c in week and f.s.asset_class == "Equity"
            and f.s.category != "Sectoral/Thematic" and f.s.plan == "Direct"]
    if len(pool) >= 20:
        pool.sort(key=lambda x: -x[0])
        def item(r, f):
            return (f"<li>{link(f'fund/{f.slug}/', f.name)} <span class='{'up' if r > 0 else 'down'}'>"
                    f"{pct(r, signed=True, digits=2)}</span></li>")
        sections.append(("Biggest moves",
                         "<p>Diversified equity funds (direct plans) that rose and fell the most this week.</p>"
                         f"<h3>Up</h3><ul>{''.join(item(r, f) for r, f in pool[:3])}</ul>"
                         f"<h3>Down</h3><ul>{''.join(item(r, f) for r, f in pool[-3:][::-1])}</ul>"))

    by_slug = {b.slug: b for b in lists}
    leaders = [by_slug[s] for s in LEADER_LISTS if s in by_slug]
    if leaders:
        lis = "".join(f"<li>{link(f'best/{b.slug}/', b.name)}: {link(f'fund/{b.top[0].slug}/', b.top[0].s.name)}, "
                      f"<strong>{pct(b.top[0].returns[b.period])}</strong> a year over {b.period} years</li>"
                      for b in leaders)
        sections.append(("Category leaders", f"<p>The #1 fund in each category by long-term return.</p><ul>{lis}</ul>"
                         f"<p>{link('best/', 'See the top 10 in every category')}</p>"))

    if gap:
        sections.append(("Number of the week",
                         f"<p class='big'>{gap['median'] * 100:.2f}% a year</p>"
                         f"<p>The median amount by which regular plans trailed the direct plan of the same fund over "
                         f"{gap['years']} years, across {gap['pairs']} funds. Hold regular plans? The "
                         f"{link('portfolio/', 'portfolio check-up')} shows what they cost you in rupees.</p>"))

    if features:
        title, path, line = features[as_of.isocalendar()[1] % len(features)]
        sections.append(("Try this week", f"<p><strong>{link(path, title)}</strong>: {esc(line)}</p>"))

    # Subject: the two biggest category moves, so the inbox line itself says something.
    ranked = sorted(((k, v) for k, v in moves.items() if k != "Liquid"), key=lambda kv: -abs(kv[1]))[:2]
    move_txt = ", ".join(f"{k.lower() if k != 'ELSS' else k} {pct(v, signed=True)}" for k, v in ranked)
    subject = f"Fund Kundli weekly: {move_txt}" if move_txt else "Fund Kundli weekly"
    preview = f"How {len(week):,} mutual funds moved in the week to {as_of:%d %b %Y}, and the category leaders."
    return Issue(as_of, subject, preview, sections, moves)


# ---------------------------------------------------------------- email HTML

_EMAIL_CSS = {
    "a": "color:#0e7490;text-decoration:underline",
    "h2": "font:700 18px/1.3 Arial,Helvetica,sans-serif;color:#0b1220;margin:28px 0 8px",
    "h3": "font:700 13px/1.3 Arial,Helvetica,sans-serif;color:#475569;margin:14px 0 4px;text-transform:uppercase",
    "p": "font:15px/1.55 Arial,Helvetica,sans-serif;color:#1f2937;margin:0 0 10px",
    "li": "font:15px/1.55 Arial,Helvetica,sans-serif;color:#1f2937;margin:0 0 6px",
    "ul": "margin:0 0 10px;padding-left:20px",
    "table": "border-collapse:collapse;width:100%;margin:0 0 8px",
    "td": "font:15px/1.4 Arial,Helvetica,sans-serif;color:#1f2937;padding:7px 0;border-bottom:1px solid #e5e7eb",
}


def _inline(html: str) -> str:
    """Give each tag the inline style email clients need (most drop <style> blocks)."""
    out = html
    for tag, style in _EMAIL_CSS.items():
        out = out.replace(f"<{tag}>", f"<{tag} style='{style}'>").replace(f"<{tag} ", f"<{tag} style='{style}' ")
    out = out.replace("style='" + _EMAIL_CSS["td"] + "' class='num up'", f"style='{_EMAIL_CSS['td']};text-align:right;color:#047857;font-weight:700'")
    out = out.replace("style='" + _EMAIL_CSS["td"] + "' class='num down'", f"style='{_EMAIL_CSS['td']};text-align:right;color:#be123c;font-weight:700'")
    out = out.replace("style='" + _EMAIL_CSS["td"] + "' class='num '", f"style='{_EMAIL_CSS['td']};text-align:right'")
    out = out.replace("<span class='up'>", "<span style='color:#047857;font-weight:700'>")
    out = out.replace("<span class='down'>", "<span style='color:#be123c;font-weight:700'>")
    out = out.replace(f"<p style='{_EMAIL_CSS['p']}' class='big'>", "<p style='font:700 28px/1.2 Arial,Helvetica,sans-serif;color:#6d28d9;margin:0 0 6px'>")
    return out


def email_html(issue: Issue, site_url: str, url: Callable[[str], str]) -> str:
    body = "".join(f"<h2>{esc(h)}</h2>{inner}" for h, inner in issue.sections)
    home = site_url + url("")
    # Links in the email must be absolute.
    body = body.replace("href='/", f"href='{site_url}/")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{esc(issue.subject)}</title></head>
<body style="margin:0;padding:0;background:#f1f5f9">
<span style="display:none;max-height:0;overflow:hidden">{esc(issue.preview)}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f1f5f9"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;border-radius:12px">
<tr><td style="padding:22px 28px;background:#0a0e18;border-radius:12px 12px 0 0">
  <a href="{home}" style="font:700 20px Arial,Helvetica,sans-serif;color:#ffffff;text-decoration:none">Fund Kundli</a>
  <div style="font:13px Arial,Helvetica,sans-serif;color:#94a3b8;margin-top:4px">Weekly · NAVs to {issue.as_of:%d %b %Y}</div>
</td></tr>
<tr><td style="padding:14px 28px 0"><p style="font:13px/1.5 Arial,Helvetica,sans-serif;color:#475569;margin:0;padding:10px 14px;background:#f1f5f9;border-radius:8px">
  In the Promotions tab? Drag this email to <strong>Primary</strong> so you don't miss next week's issue.</p></td></tr>
<tr><td style="padding:8px 28px 24px">{_inline(body)}</td></tr>
<tr><td style="padding:18px 28px;background:#f8fafc;border-radius:0 0 12px 12px;font:12px/1.5 Arial,Helvetica,sans-serif;color:#64748b">
  Figures are calculated from official AMFI NAV data. Past returns do not predict future returns; this email is
  information, not investment advice. Mutual fund investments are subject to market risks.<br><br>
  You get this because you subscribed at <a href="{home}" style="color:#64748b">fundkundli.in</a>.
  <a href="{{{{ unsubscribe }}}}" style="color:#64748b">Unsubscribe</a>
</td></tr>
</table></td></tr></table>
</body></html>"""


def web_html(issue: Issue) -> str:
    return "".join(f"<h2>{esc(h)}</h2>{inner}" for h, inner in issue.sections)
