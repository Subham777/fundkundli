// Parser tests on synthetic statements laid out like CAMS/KFintech CAS text. Run: node --test tests/js/
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { parseCas, isoDate } = require("../../web/static/cas.js");

const DETAILED = `
Consolidated Account Statement
01-Jan-2020 To 03-Dec-2026
Folio No: 1234567 / 89 PAN: XXXXX0000X KYC: OK PAN: OK
K157D-Kotak Flexicap Fund - Direct Plan - Growth - ISIN: INF174K01LS2(Advisor: DIRECT) Registrar : CAMS
Opening Unit Balance: 0.000
05-Jan-2021 Purchase - SIP 10,000.00 250.000 40.0000 250.000
05-Jan-2021 *** Stamp Duty *** 0.50
05-Feb-2022 Purchase - SIP 10,000.00 200.000 50.0000 450.000
10-Mar-2024 Redemption (6,000.00) (100.000) 60.0000 350.000
Closing Unit Balance: 350.000 NAV on 03-Dec-2026: INR 80.0000 Total Cost Value: 15,000.00 Market Value on 03-Dec-2026: INR 28,000.00
Folio No: 7654321 PAN: XXXXX0000X
B123-SBI Small Cap Fund - Regular Plan - Growth ISIN: INF200K01RJ1(Advisor: ARN-0000) Registrar : CAMS
Opening Unit Balance: 120.000
02-Jan-2025 Purchase 5,000.00 50.000 100.0000 170.000
Closing Unit Balance: 170.000 NAV on 03-Dec-2026: INR 110.0000 Total Cost Value: 14,000.00 Market Value on 03-Dec-2026: INR 18,700.00
Folio No: 1111111 PAN: XXXXX0000X
X9-Some Closed Fund - Growth ISIN: INF999X01AB1(Advisor: DIRECT) Registrar : KFINTECH
Opening Unit Balance: 10.000
01-Jan-2023 Redemption (1,000.00) (10.000) 100.0000 0.000
Closing Unit Balance: 0.000 NAV on 03-Dec-2026: INR 120.0000 Total Cost Value: 0.00 Market Value on 03-Dec-2026: INR 0.00
`.split("\n");

test("detailed CAS: balances, values, transactions and completeness", () => {
  const { holdings, asOf } = parseCas(DETAILED);
  assert.equal(asOf, "2026-12-03");
  assert.deepEqual(holdings.map((h) => h.isin), ["INF174K01LS2", "INF200K01RJ1"]);   // redeemed folio skipped
  const [kotak, sbi] = holdings;
  assert.equal(kotak.name, "Kotak Flexicap Fund - Direct Plan - Growth");
  assert.equal(kotak.units, 350);
  assert.equal(kotak.value, 28000);
  assert.equal(kotak.cost, 15000);
  assert.deepEqual(kotak.txns, [["2021-01-05", 10000, 250], ["2022-02-05", 10000, 200], ["2024-03-10", -6000, -100]]);
  assert.equal(kotak.complete, true);
  assert.equal(sbi.complete, false, "opening balance means the history is partial");
  assert.equal(sbi.value, 18700);
});

test("same scheme in two folios is added up", () => {
  const twice = DETAILED.slice(0, 11).concat(DETAILED.slice(3, 11));
  const { holdings } = parseCas(twice);
  assert.equal(holdings.length, 1);
  assert.equal(holdings[0].units, 700);
  assert.equal(holdings[0].value, 56000);
  assert.equal(holdings[0].txns.length, 6);
});

test("a block whose value does not match units x NAV is dropped", () => {
  const bad = DETAILED.map((l) => l.replace("INR 28,000.00", "INR 99,000.00"));
  assert.deepEqual(parseCas(bad).holdings.map((h) => h.isin), ["INF200K01RJ1"]);
});

test("summary and depository layouts: one holding per line", () => {
  const lines = [
    "Folio No. ISIN Scheme Cost Value Unit Balance NAV Date NAV Market Value Registrar",
    "1234567/89 INF174K01LS2 K157D-Kotak Flexicap Fund - Direct Growth 15,000.00 350.000 03-Dec-2026 80.0000 28,000.00 CAMS",
    "INF209K01YY7 ADITYA BIRLA SL LIQUID FUND - DIRECT GROWTH 12.345 400.1234 4,939.52",
    "Total 32,939.52",
  ];
  const { holdings, asOf } = parseCas(lines);
  assert.equal(holdings.length, 2);
  assert.deepEqual([holdings[0].cost, holdings[0].units, holdings[0].nav, holdings[0].value], [15000, 350, 80, 28000]);
  assert.equal(holdings[0].navDate, "2026-12-03");
  assert.equal(holdings[1].units, 12.345);
  assert.equal(holdings[1].cost, null);
  assert.equal(asOf, "2026-12-03");
});

test("text with no holdings gives an empty result", () => {
  assert.deepEqual(parseCas(["Bank statement", "01-Jan-2026 UPI payment 500.00"]).holdings, []);
  assert.equal(isoDate("bad"), null);
});
