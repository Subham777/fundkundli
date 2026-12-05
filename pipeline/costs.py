"""Expense ratios and fund size, from AMFI's published disclosures (downloaded by `pipeline.fetch costs`).

* Total expense ratio (TER): fund houses report it daily for every scheme, separately for the regular and the direct
  plan. AMFI's monthly Excel file names schemes without plan or option, so a fund is matched on its scheme name
  (normalised) and the newest day wins.
* Fund size: average AUM over the latest quarter, per plan and option, keyed by AMFI code. A fund's size is its
  scheme's total across every plan and option (direct, regular, growth, IDCW), the way fund houses quote it.

Both are optional: when the files are missing (AMFI down), pages simply leave them out.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_EXCEL_EPOCH = dt.date(1899, 12, 30)
# Columns of AMFI's TER sheet (0-based): scheme name, category, date, regular total TER, direct total TER.
_NAME, _CAT, _DATE, _REG_TER, _DIR_TER = 1, 3, 4, 9, 14
_PLAN_WORDS = re.compile(
    r"\b(direct|regular|plan|option|growth|idcw|dividend|payout|pay ?out|re-?investment|reinvest|transfer|sweep|"
    r"daily|weekly|fortnightly|monthly|quarterly|half ?yearly|annual|yearly|bonus|unclaimed|retail|institutional|"
    r"the|fund|scheme|of|and)\b")


def norm(name: str) -> str:
    """Scheme name without plan and option words: 'Parag Parikh Flexi Cap Fund - Direct Plan - Growth' and
    'Parag Parikh Flexi Cap Fund' both become 'parag parikh flexi cap'."""
    s = name.lower().replace("&", " and ")
    s = re.sub(r"\((erstwhile|formerly)[^)]*\)", " ", s)
    s = _PLAN_WORDS.sub(" ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def read_xlsx_rows(path: Path):
    """Rows of the first sheet as lists of cell text. AMFI writes inline strings, so no shared-strings table."""
    with zipfile.ZipFile(path) as z, z.open("xl/worksheets/sheet1.xml") as f:
        for _, el in ET.iterparse(f):
            if el.tag == _NS + "row":
                cells = []
                for c in el.findall(_NS + "c"):
                    v = c.findtext(_NS + "v")
                    cells.append(v if v is not None else c.findtext(f"{_NS}is/{_NS}t"))
                el.clear()
                yield cells


def load_ter(paths: list[Path]) -> dict[str, tuple[dt.date, float | None, float | None]]:
    """norm(scheme name) -> (date, regular TER, direct TER) on the newest day reported, TERs as fractions."""
    out: dict[str, tuple] = {}
    for path in paths:
        rows = read_xlsx_rows(path)
        header = next(rows, None)
        if not header or "TER" not in (header[_REG_TER] or "") or "TER" not in (header[_DIR_TER] or ""):
            raise ValueError(f"{path.name}: unexpected columns {header}")
        for r in rows:
            if len(r) <= _DIR_TER or not r[_NAME] or not r[_DATE]:
                continue
            try:
                day = _EXCEL_EPOCH + dt.timedelta(days=int(float(r[_DATE])))
            except ValueError:
                continue
            key = norm(r[_NAME])
            if key not in out or day >= out[key][0]:
                out[key] = (day, _ter(r[_REG_TER]), _ter(r[_DIR_TER]))
    return out


def _ter(cell: str | None) -> float | None:
    try:
        x = float(cell)
    except (TypeError, ValueError):
        return None
    return x / 100 if 0 < x < 5 else None   # 0 means "no such plan"; above 5% is a typo


def ter_of(f, ter: dict) -> float | None:
    """The expense ratio of this fund's plan. Funds with one plan (most ETFs) report it under either column."""
    hit = ter.get(norm(f.s.name))
    if not hit:
        return None
    _, reg, direct = hit
    if f.pair is None:
        return (direct or reg) if f.s.plan == "Direct" else (reg or direct)
    return direct if f.s.plan == "Direct" else reg


class Sizes:
    """Scheme sizes in ₹ crore. AMFI reports ₹ lakh per plan and option; the plans of one scheme share a fund house,
    an AMFI category and a name once plan and option words are removed. A few fund houses name their direct and
    regular plans differently, so size_of() also joins a fund's group with its paired plan's group."""

    def __init__(self, group: dict[int, tuple], total: dict[tuple, float]):
        self.group, self.total = group, total

    def size_of(self, code: int, pair: int | None = None) -> float | None:
        groups = {self.group[c] for c in (code, pair) if c in self.group}
        return sum(self.total[g] for g in groups) if code in self.group else None


def load_aum(path: Path) -> tuple[str, Sizes]:
    """(quarter, sizes) from the average-AUM file."""
    j = json.loads(path.read_text())
    groups: dict[tuple, list[tuple[int, float]]] = defaultdict(list)
    for g in j["data"]:
        for s in g["schemes"]:
            lakh = sum(v for v in (s.get("AverageAumForTheMonth") or {}).values() if isinstance(v, (int, float)))
            groups[(g["Mfname"], g["SchemeCat_Desc"], norm(s["SchemeNAVName"]))].append((int(s["AMFI_Code"]), lakh))
    group = {code: key for key, members in groups.items() for code, _ in members}
    total = {key: sum(v for _, v in members) / 100 for key, members in groups.items()}
    return j["period"], Sizes(group, total)


def load_costs(costs_dir: Path) -> tuple[dict, str | None, Sizes]:
    """(TER table, AUM quarter, sizes); empty when the files are missing or unreadable."""
    ter, period, aum = {}, None, Sizes({}, {})
    files = sorted(costs_dir.glob("ter-*.xlsx"))
    try:
        ter = load_ter(files) if files else {}
    except Exception as exc:  # noqa: BLE001 -- a changed file format must not break the nightly build
        print(f"expense ratios skipped: {exc}")
    if (costs_dir / "aaum.json").exists():
        try:
            period, aum = load_aum(costs_dir / "aaum.json")
        except Exception as exc:  # noqa: BLE001
            print(f"fund size skipped: {exc}")
    return ter, period, aum


def crore(x: float | None) -> str:
    """₹ crore with Indian grouping: 147234.5 -> '₹1,47,235 Cr'; small funds keep a decimal."""
    if x is None:
        return "–"
    if x < 100:
        return f"₹{x:.1f} Cr"
    n = str(round(x))
    head, tail = n[:-3], n[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail]) + " Cr"
