"""Formatting helpers shared by the site build and the guides."""
from __future__ import annotations

import html
import re


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def pct(x: float | None, signed: bool = False, digits: int = 1) -> str:
    if x is None:
        return "–"
    return f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"


def tone(x: float | None) -> str:
    """CSS class for a return: green up, red down."""
    if x is None:
        return ""
    return "up" if x > 0 else "down" if x < 0 else ""


def inr(x: float | None) -> str:
    """Indian digit grouping: 12,34,567."""
    if x is None:
        return "–"
    if round(x) < 0:
        return "-" + inr(-x)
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
