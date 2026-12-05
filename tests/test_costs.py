import json
import zipfile
from types import SimpleNamespace

from pipeline import costs

HEADER = ["NSDL Scheme Code", "Scheme Name", "Scheme Type", "Scheme Category", "TER Date",
          "Regular Plan - Base Expense Ratio (BER) (%)", "x", "x", "x", "Regular Plan - Total TER (%)",
          "Direct Plan - Base Expense Ratio (BER) (%)", "x", "x", "x", "Direct Plan - Total TER (%)"]


def xlsx(path, rows):
    def cell(v):
        return f'<c t="str"><v>{v}</v></c>'
    sheet = ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
             + "".join("<row>" + "".join(cell(v) for v in r) + "</row>" for r in rows) + "</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)


def row(name, serial, reg, direct):
    return ["X", name, "Open Ended", "Equity Scheme - Flexi Cap Fund", serial, 0, 0, 0, 0, reg, 0, 0, 0, 0, direct]


def fund(name, plan, pair=None, code=1):
    return SimpleNamespace(s=SimpleNamespace(name=name, plan=plan, code=code), pair=pair)


def test_norm_drops_plan_and_option_words():
    assert costs.norm("Parag Parikh Flexi Cap Fund - Direct Plan - Growth") == costs.norm("Parag Parikh Flexi Cap Fund")
    assert costs.norm("HDFC Liquid Fund - IDCW Daily - Direct Plan") == "hdfc liquid"
    assert costs.norm("ICICI Prudential Large Cap Fund (erstwhile Bluechip Fund)") == "icici prudential large cap"


def test_load_ter_newest_day_wins(tmp_path):
    # 46327 = 1 Nov 2026, 46330 = 4 Nov 2026
    xlsx(tmp_path / "ter-11-2026.xlsx", [HEADER, row("ABC Flexi Cap Fund", "46330", "1.5", "0.6"),
                                          row("ABC Flexi Cap Fund", "46327", "1.9", "0.9"),
                                          row("ETF One", "46330", "0", "0.05")])
    ter = costs.load_ter([tmp_path / "ter-11-2026.xlsx"])
    day, reg, direct = ter["abc flexi cap"]
    assert str(day) == "2026-11-04" and reg == 0.015 and direct == 0.006
    assert costs.ter_of(fund("ABC Flexi Cap Fund", "Direct", pair=2), ter) == 0.006
    assert costs.ter_of(fund("ABC Flexi Cap Fund", "Regular", pair=1), ter) == 0.015
    assert costs.ter_of(fund("ETF One", "Direct"), ter) == 0.0005      # single plan
    assert costs.ter_of(fund("ETF One", None), ter) == 0.0005
    assert costs.ter_of(fund("Unknown Fund", "Direct"), ter) is None


def test_load_ter_rejects_changed_columns(tmp_path):
    xlsx(tmp_path / "ter-11-2026.xlsx", [["a"] * 15, row("ABC", "46330", "1", "1")])
    try:
        costs.load_ter([tmp_path / "ter-11-2026.xlsx"])
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_sizes_add_up_plans_and_join_pairs(tmp_path):
    aum = {"period": "July - September 2026", "data": [
        {"Mfname": "ABC Mutual Fund", "SchemeCat_Desc": "Flexi", "schemes": [
            {"SchemeNAVName": "ABC Flexi Cap Fund - Direct Plan - Growth", "AMFI_Code": 1,
             "AverageAumForTheMonth": {"A": 60000.0, "B": 0}},
            {"SchemeNAVName": "ABC Flexi Cap Fund - Regular Plan - IDCW Payout", "AMFI_Code": 3,
             "AverageAumForTheMonth": {"A": 10000.0, "B": 0}},
            {"SchemeNAVName": "ABC Flexicap Growth Regular", "AMFI_Code": 2,   # named differently
             "AverageAumForTheMonth": {"A": 30000.0, "B": 0}}]}]}
    (tmp_path / "aaum.json").write_text(json.dumps(aum))
    period, sizes = costs.load_aum(tmp_path / "aaum.json")
    assert period == "July - September 2026"
    assert sizes.size_of(1) == 700.0                  # ₹ lakh -> crore, direct growth + regular IDCW
    assert sizes.size_of(1, pair=2) == 1000.0         # joined with the regular plan's group
    assert sizes.size_of(2, pair=1) == 1000.0
    assert sizes.size_of(99) is None


def test_load_costs_missing_files(tmp_path):
    ter, period, sizes = costs.load_costs(tmp_path)
    assert ter == {} and period is None and sizes.size_of(1) is None


def test_crore():
    assert costs.crore(147064.4) == "₹1,47,064 Cr"
    assert costs.crore(950) == "₹950 Cr"
    assert costs.crore(42.25) == "₹42.2 Cr"
    assert costs.crore(None) == "–"
