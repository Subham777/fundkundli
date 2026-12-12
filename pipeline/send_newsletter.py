"""Send the latest weekly issue to the Brevo list. Run by .github/workflows/newsletter.yml.

The issue is whatever the last nightly build published (newsletter/latest/ on the site), so the email carries the
latest NAVs. Safety checks: refuses data older than MAX_AGE_DAYS, refuses an issue that doesn't yet include the
latest Friday's NAVs (the nightly build can start hours late; the workflow tries again later), and never sends the
same week's campaign twice.

Environment: BREVO_API_KEY (secret), BREVO_LIST_ID, NEWSLETTER_SENDER_EMAIL (a sender verified in Brevo),
NEWSLETTER_SENDER_NAME (optional), NEWSLETTER_REPLY_TO (optional; default REPLY_TO).

Usage:  python -m pipeline.send_newsletter --site https://fundkundli.in [--test-to you@example.com] [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.brevo.com/v3"
MAX_AGE_DAYS = 4
REPLY_TO = "fundkundli@gmail.com"   # the sender's domain has no mailbox, so replies go here


def last_friday(today: dt.date) -> dt.date:
    """The latest Friday on or before today: the week a Saturday issue reports on ends there."""
    return today - dt.timedelta(days=(today.weekday() - 4) % 7)


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "fundkundli-newsletter"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def brevo(method: str, path: str, key: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"api-key": key, "accept": "application/json", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        sys.exit(f"Brevo {method} {path} failed: {e.code} {e.read().decode(errors='replace')[:500]}")
    return json.loads(raw) if raw else {}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--site", required=True, help="site origin, e.g. https://fundkundli.in")
    p.add_argument("--test-to", help="send only a test to this address (the list gets nothing)")
    p.add_argument("--dry-run", action="store_true", help="print what would be sent and stop")
    p.add_argument("--skip-early", action="store_true",
                   help="exit quietly (not as an error) when Friday's NAVs are not in yet: a later run will send")
    args = p.parse_args(argv)

    base = args.site.rstrip("/") + "/newsletter/latest/"
    meta = json.loads(fetch(base + "meta.json"))
    html = fetch(base + "email.html").decode()
    as_of = dt.date.fromisoformat(meta["asOf"])
    age = (dt.date.today() - as_of).days
    year, week, _ = as_of.isocalendar()
    name = f"Fund Kundli weekly {year}-W{week:02d}" + (" (test)" if args.test_to else "")
    print(f"issue: {meta['subject']!r}, NAVs to {as_of} ({age} days old), campaign {name!r}")
    if "{{ unsubscribe }}" not in html:
        sys.exit("the email has no unsubscribe link; not sending")
    if age > MAX_AGE_DAYS:
        sys.exit(f"the latest issue is {age} days old: has the nightly build stopped? Not sending stale data.")
    friday = last_friday(dt.date.today())
    if as_of < friday and not args.test_to:
        if args.skip_early:
            print(f"NAVs to {as_of}, before Friday {friday}: not sending yet; a later run will.")
            return
        sys.exit(f"the latest issue has NAVs to {as_of}, before Friday {friday}: tonight's build hasn't finished. "
                 "Not sending a week without its Friday; the later scheduled run will try again.")
    if args.dry_run:
        print(f"dry run: {len(html):,} bytes of HTML; nothing sent")
        return

    key = os.environ.get("BREVO_API_KEY") or sys.exit("BREVO_API_KEY is not set")
    sender = {"name": os.environ.get("NEWSLETTER_SENDER_NAME") or "Fund Kundli",
              "email": os.environ.get("NEWSLETTER_SENDER_EMAIL") or sys.exit("NEWSLETTER_SENDER_EMAIL is not set")}
    reply_to = os.environ.get("NEWSLETTER_REPLY_TO") or REPLY_TO
    list_id = int(os.environ.get("BREVO_LIST_ID") or sys.exit("BREVO_LIST_ID is not set"))

    recent = brevo("GET", "/emailCampaigns?type=classic&limit=50&offset=0&sort=desc", key).get("campaigns", [])
    if not args.test_to and any(c.get("name") == name and c.get("status") in ("sent", "queued", "in_process")
                                for c in recent):
        print(f"{name!r} was already sent; nothing to do")
        return
    campaign = brevo("POST", "/emailCampaigns", key, {
        "name": name, "subject": meta["subject"], "previewText": meta["preview"], "sender": sender,
        "replyTo": reply_to, "htmlContent": html, "recipients": {"listIds": [list_id]}})
    cid = campaign["id"]
    if args.test_to:
        brevo("POST", f"/emailCampaigns/{cid}/sendTest", key, {"emailTo": [args.test_to]})
        print(f"test sent to {args.test_to} (campaign {cid} stays a draft in Brevo)")
    else:
        brevo("POST", f"/emailCampaigns/{cid}/sendNow", key)
        print(f"campaign {cid} sent to list {list_id}")


if __name__ == "__main__":
    main()
