"""Download NAV data from AMFI (Association of Mutual Funds in India).

Public sources:
  * NAVAll.txt: latest NAV of every scheme, grouped under category headers.
  * NAV history report: every NAV between two dates (at most ~90 days per request).
  * Costs (optional extras, see pipeline/costs.py): the daily total expense ratio (TER) of every scheme, one Excel file
    per month, and the latest quarter's average AUM of every plan.

Downloads are polite (one request at a time, a pause between requests), resumable
(a chunk already on disk is skipped) and atomic (written to a temp file, then renamed).

Usage:
  python -m pipeline.fetch latest
  python -m pipeline.fetch history --since 2013-01-01
  python -m pipeline.fetch costs
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

LATEST_URL = "https://www.amfiindia.com/spages/NAVAll.txt"
HISTORY_URL = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?frmdt={start}&todt={end}"
USER_AGENT = "fundkundli/0.1 (open-source data pipeline)"

DATA_DIR = Path(os.environ.get("MF_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
RAW_DIR = DATA_DIR / "raw"
HISTORY_DIR = RAW_DIR / "history"
TER_URL = ("https://www.amfiindia.com/api/populate-te-rdata-revised?MF_ID=All&Month={month}&strCat=-1&strType=-1"
           "&excel=true")
AAUM_URL = "https://www.amfiindia.com/api/average-aum-schemewise?strType=Categorywise&MF_ID=0"
COSTS_DIR = RAW_DIR / "costs"
CHUNK_DAYS = 90
PAUSE_SECONDS = 3


def _amfi_date(d: dt.date) -> str:
    return d.strftime("%d-%b-%Y")


def download(url: str, dest: Path, *, retries: int = 4, timeout: int = 600) -> int:
    """Download url to dest (gzip-compressed if dest ends in .gz). Returns bytes downloaded."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
            if not body.strip():
                raise OSError("empty response")
            opener = gzip.open if dest.suffix == ".gz" else open
            with opener(tmp, "wb") as f:
                f.write(body)
            tmp.replace(dest)
            return len(body)
        except Exception as exc:  # network errors, timeouts, empty bodies
            if attempt == retries:
                raise
            wait = 10 * attempt
            print(f"  attempt {attempt} failed ({exc}); retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    return 0


def history_chunks(since: dt.date, until: dt.date, days: int = CHUNK_DAYS) -> list[tuple[dt.date, dt.date]]:
    """Split [since, until] into consecutive windows of at most `days` days."""
    chunks = []
    start = since
    while start <= until:
        end = min(start + dt.timedelta(days=days - 1), until)
        chunks.append((start, end))
        start = end + dt.timedelta(days=1)
    return chunks


def chunk_path(start: dt.date, end: dt.date) -> Path:
    return HISTORY_DIR / f"{start.isoformat()}_{end.isoformat()}.txt.gz"


def fetch_latest() -> Path:
    dest = RAW_DIR / "NAVAll.txt"
    n = download(LATEST_URL, dest, timeout=120)
    print(f"latest: {n / 1e6:.1f} MB -> {dest}")
    return dest


def fetch_history(since: dt.date, until: dt.date) -> None:
    chunks = history_chunks(since, until)
    for i, (start, end) in enumerate(chunks, 1):
        dest = chunk_path(start, end)
        # A chunk that ends before today never changes, so keep it. The newest one is refreshed.
        if dest.exists() and end < until:
            continue
        t0 = time.time()
        url = HISTORY_URL.format(start=_amfi_date(start), end=_amfi_date(end))
        n = download(url, dest)
        print(f"[{i}/{len(chunks)}] {start} .. {end}: {n / 1e6:.0f} MB in {time.time() - t0:.0f}s", flush=True)
        time.sleep(PAUSE_SECONDS)


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())


def fetch_costs(today: dt.date) -> None:
    """Expense ratios for this month and last (the newest day of each scheme wins), and the latest quarter's AUM."""
    first = today.replace(day=1)
    for d in (first, (first - dt.timedelta(days=1)).replace(day=1)):
        month = f"{d:%m-%Y}"
        n = download(TER_URL.format(month=month), COSTS_DIR / f"ter-{month}.xlsx", timeout=300)
        print(f"expense ratios {month}: {n / 1e6:.1f} MB")
        time.sleep(PAUSE_SECONDS)
    # Average AUM is published quarterly, a few weeks after the quarter: take the newest period of the newest
    # financial year that has one.
    years = get_json(AAUM_URL)["data"]
    for fy in years[:2]:
        periods = get_json(f"{AAUM_URL}&fyId={fy['id']}").get("data", {}).get("periods") or []
        if periods:
            data = get_json(f"{AAUM_URL}&fyId={fy['id']}&periodId={periods[0]['id']}")
            dest = COSTS_DIR / "aaum.json"
            tmp = dest.with_suffix(".part")
            tmp.write_text(json.dumps({"period": periods[0]["period"], "data": data["data"]}))
            tmp.replace(dest)
            print(f"average AUM {periods[0]['period']}: {sum(len(g['schemes']) for g in data['data'])} plans")
            return
        time.sleep(PAUSE_SECONDS)
    print("average AUM: no period published", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("latest", help="download today's NAVAll.txt")
    h = sub.add_parser("history", help="download NAV history in 90-day chunks")
    h.add_argument("--since", type=dt.date.fromisoformat, default=dt.date(2013, 1, 1))
    h.add_argument("--until", type=dt.date.fromisoformat, default=dt.date.today() - dt.timedelta(days=1))
    sub.add_parser("costs", help="download expense ratios and average AUM")
    args = p.parse_args(argv)
    if args.cmd == "latest":
        fetch_latest()
    elif args.cmd == "costs":
        COSTS_DIR.mkdir(parents=True, exist_ok=True)
        fetch_costs(dt.date.today())
    else:
        fetch_history(args.since, args.until)


if __name__ == "__main__":
    main()
