// Capital gains engine tests. Run: node --test tests/js/*.test.js
const { test } = require("node:test");
const assert = require("node:assert/strict");
const G = require("../../web/static/gains.js");

const R = { eqStRate: 0.2, eqLtRate: 0.125, eqLtMonths: 12, exemption: 125000, otherLtRate: 0.125, otherLtMonths: 24,
  debtCutoff: "2023-04-01", grandfather: "2018-01-31", elssLockMonths: 36, cess: 0.04 };
const near = (a, b, tol = 0.01) => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);

test("addMonths clamps to the month's end", () => {
  assert.equal(G.addMonths("2025-01-31", 1), "2025-02-28");
  assert.equal(G.addMonths("2024-02-29", 12), "2025-02-28");
  assert.equal(G.addMonths("2025-11-15", 3), "2026-02-15");
});

test("long-term means held for more than 12 months (equity) or 24 months (other)", () => {
  assert.equal(G.bucketOf("E", "2025-01-10", "2026-01-10", R), "eqST");
  assert.equal(G.bucketOf("E", "2025-01-10", "2026-01-11", R), "eqLT");
  assert.equal(G.bucketOf("O", "2024-01-10", "2026-01-10", R), "slab");
  assert.equal(G.bucketOf("O", "2024-01-10", "2026-01-11", R), "otherLT");
  assert.equal(G.bucketOf("D", "2023-04-01", "2030-01-01", R), "slab");    // specified fund bought since Apr 2023
  assert.equal(G.bucketOf("D", "2022-01-01", "2026-01-01", R), "otherLT");
  assert.equal(G.longFrom("E", "2025-01-10", R), "2026-01-11");
  assert.equal(G.longFrom("D", "2024-01-10", R), null);
});

test("FIFO matches a sale to the oldest units", () => {
  const { open, sold, ok } = G.fifo([
    ["2022-01-01", 1000, 100], ["2023-01-01", 2000, 100], ["2024-06-01", -3000, -150],
  ]);
  assert.ok(ok);
  assert.equal(sold.length, 2);
  assert.deepEqual(sold.map((s) => [s.buyDate, s.units]), [["2022-01-01", 100], ["2023-01-01", 50]]);
  near(sold[0].cost, 1000); near(sold[0].proceeds, 2000);
  near(sold[1].cost, 1000); near(sold[1].proceeds, 1000);
  assert.equal(open.length, 1);
  near(open[0].units, 50); near(open[0].cost, 1000);
});

test("FIFO flags a sale with nothing to match", () => {
  assert.equal(G.fifo([["2024-01-01", -500, -10]]).ok, false);
});

test("grandfathering: cost is at least the 31 Jan 2018 NAV, capped at the sale value", () => {
  near(G.taxCost("E", "2017-05-01", 100, 1000, 3000, 20, R), 2000);   // FMV 2000 > cost 1000
  near(G.taxCost("E", "2017-05-01", 100, 1000, 1500, 20, R), 1500);   // capped at sale value
  near(G.taxCost("E", "2018-02-01", 100, 1000, 3000, 20, R), 1000);   // bought after the cut-off
  near(G.taxCost("O", "2017-05-01", 100, 1000, 3000, 20, R), 1000);   // equity only
});

test("analyseHolding: realised and open lots, ELSS lock-in", () => {
  const a = G.analyseHolding({
    cls: "E", elss: true, price: 30, today: "2026-12-05", fmv: null,
    txns: [["2022-06-01", 1000, 100], ["2025-06-01", 2000, 100], ["2026-05-01", -2500, -100]],
  }, R);
  assert.equal(a.realised.length, 1);
  assert.equal(a.realised[0].bucket, "eqLT");
  near(a.realised[0].gain, 1500);
  assert.equal(a.lots.length, 1);
  assert.equal(a.lots[0].bucket, "eqLT");   // held 18 months: long-term, but ELSS units stay locked for 3 years
  assert.equal(a.lots[0].locked, true);
  near(a.lots[0].gain, 1000);
});

test("taxOn: set-off order, exemption and cess", () => {
  // 2 lakh equity LTCG, 50k short-term loss: loss comes off the 20% gains first; none here, so off slab, then eqLT.
  const t = G.taxOn({ eqST: -50000, eqLT: 200000, otherLT: 0, slab: 0 }, { slab: 0.3 }, R);
  near(t.net.eqLT, 150000);
  near(t.exempt, 125000);
  near(t.tax, 25000 * 0.125 * 1.04);
  // Long-term loss can't touch short-term gains.
  const u = G.taxOn({ eqST: 10000, eqLT: -30000, otherLT: 0, slab: 0 }, { slab: 0.3 }, R);
  near(u.tax, 10000 * 0.2 * 1.04);
  near(u.lossCarried, 30000);
  // Shares already used part of the exemption.
  const v = G.taxOn({ eqST: 0, eqLT: 100000, otherLT: 0, slab: 0 }, { otherEqLt: 50000 }, R);
  near(v.exempt, 75000);
  near(v.tax, 25000 * 0.125 * 1.04);
});

test("harvest fills the budget from the oldest long-term lots, best gain-per-rupee first", () => {
  const lot = (gain, value, extra = {}) => ({ bucket: "eqLT", locked: false, units: value / 10, value, gain, ...extra });
  const plan = G.harvest([
    { id: "a", price: 10, lots: [lot(20000, 100000), lot(50000, 100000, { bucket: "eqST" })] },
    { id: "b", price: 10, lots: [lot(60000, 100000), lot(60000, 100000)] },
    { id: "c", price: 10, lots: [lot(90000, 100000, { locked: true })] },
  ], 130000);
  assert.deepEqual(plan.map((p) => p.id), ["b", "a"]);   // b: 60% gain per rupee, a: 20%; c is locked
  near(plan[0].gain, 120000);
  near(plan[0].units, 20000);
  near(plan[1].gain, 10000);                               // a sells half its oldest lot, never the short-term one
  near(plan[1].units, 5000);
});

test("financialYear", () => {
  assert.deepEqual(G.financialYear("2026-12-05"), { start: "2026-04-01", end: "2027-03-31", label: "2026-27" });
  assert.deepEqual(G.financialYear("2027-02-01"), { start: "2026-04-01", end: "2027-03-31", label: "2026-27" });
});
