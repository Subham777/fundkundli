"""Open a GitHub issue when tonight's data checks fail; close it when they pass again.

Run by .github/workflows/daily.yml after the build, with GH_TOKEN set. One open issue at a time, labelled
data-quality: a failing night adds a comment to it rather than opening another.

Usage:  python -m pipeline.alert [--quality dist/data/quality.json] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from pipeline.quality import alert_text

LABEL = "data-quality"
TITLE = "Data quality checks failing"


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout.strip()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--quality", default="dist/data/quality.json")
    p.add_argument("--dry-run", action="store_true", help="print what would happen and change nothing")
    args = p.parse_args(argv)

    q = json.loads(Path(args.quality).read_text())
    body = alert_text(q)
    if args.dry_run:
        print(body or "all checks pass: nothing to report")
        return
    open_issues = json.loads(gh("issue", "list", "--label", LABEL, "--state", "open", "--json", "number"))
    number = str(open_issues[0]["number"]) if open_issues else None
    if body:
        if number:
            gh("issue", "comment", number, "--body", body)
            print(f"checks failing: commented on issue #{number}")
        else:
            gh("label", "create", LABEL, "--color", "fbbf24", "--description", "Nightly data checks", "--force")
            url = gh("issue", "create", "--title", TITLE, "--label", LABEL, "--body", body)
            print(f"checks failing: opened {url}")
    elif number:
        gh("issue", "close", number, "--comment", f"All checks pass again on the {q['built']} build.")
        print(f"checks pass: closed issue #{number}")
    else:
        print("checks pass: nothing to report")


if __name__ == "__main__":
    main()
