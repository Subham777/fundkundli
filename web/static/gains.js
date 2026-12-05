/* Capital gains on mutual fund units, from the transactions in a CAS. No DOM, no network: runs in the browser
 * (capital-gains page) and in Node (tests/js). Rules come from pipeline/gains.py (RULES) via the page data.
 *
 * Units are sold first-in, first-out, as the law requires, so every sale is matched to the oldest units still held.
 * Each matched piece falls in one of four buckets:
 *   eqST     equity-oriented, held 12 months or less          20%
 *   eqLT     equity-oriented, held longer                     12.5% above the yearly exemption (₹1.25 lakh)
 *   otherLT  non-equity held over 24 months (and debt bought before Apr 2023)   12.5%
 *   slab     everything else: added to income, taxed at the investor's slab rate
 * Dates are ISO strings ("2026-12-05"), which compare correctly as strings.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.FKGains = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  const EPS = 1e-6;

  /** "2025-01-31" + 1 month -> "2025-02-28" (clamped to the month's last day). */
  function addMonths(iso, n) {
    const [y, m, d] = iso.split("-").map(Number);
    const t = y * 12 + (m - 1) + n, yy = Math.floor(t / 12), mm = t % 12;
    const last = new Date(Date.UTC(yy, mm + 1, 0)).getUTCDate();
    return `${yy}-${String(mm + 1).padStart(2, "0")}-${String(Math.min(d, last)).padStart(2, "0")}`;
  }
  /** Held for more than `months` months: sold after the same date `months` later. */
  const isLong = (buy, sell, months) => sell > addMonths(buy, months);

  function bucketOf(cls, buy, sell, R) {
    if (cls === "E") return isLong(buy, sell, R.eqLtMonths) ? "eqLT" : "eqST";
    if (cls === "D" && buy >= R.debtCutoff) return "slab";
    return isLong(buy, sell, R.otherLtMonths) ? "otherLT" : "slab";
  }
  /** The date the units bought on `buy` turn long-term, or null if they never do (debt bought since Apr 2023). */
  function longFrom(cls, buy, R) {
    if (cls === "D" && buy >= R.debtCutoff) return null;
    const end = addMonths(buy, cls === "E" ? R.eqLtMonths : R.otherLtMonths);
    const d = new Date(end + "T00:00:00Z");
    d.setUTCDate(d.getUTCDate() + 1);
    return d.toISOString().slice(0, 10);
  }

  /** Match sales to purchases, oldest first. txns: [[date, amount, units], ...] as cas.js gives them (sorted).
   * Returns {open: [{date, units, cost}], sold: [{date, buyDate, units, cost, proceeds}], ok}. ok is false when a
   * sale finds no units to match, which means the statement doesn't start at the first purchase. */
  function fifo(txns) {
    const open = [], sold = [];
    let ok = true;
    for (const [date, amount, units] of txns) {
      if (units > EPS) { open.push({ date, units, cost: Math.abs(amount) }); continue; }
      if (units > -EPS) continue;                                   // payouts carry no units
      let left = -units;
      const proceeds = Math.abs(amount);
      while (left > EPS && open.length) {
        const lot = open[0], take = Math.min(lot.units, left), cost = (lot.cost * take) / lot.units;
        sold.push({ date, buyDate: lot.date, units: take, cost, proceeds: (proceeds * take) / -units });
        lot.cost -= cost; lot.units -= take; left -= take;
        if (lot.units <= EPS) open.shift();
      }
      if (left > 0.001) ok = false;
    }
    return { open, sold, ok };
  }

  /** Cost for tax: equity bought on or before 31 Jan 2018 counts at least the NAV that day (capped at the sale value). */
  function taxCost(cls, buy, units, cost, saleValue, fmv, R) {
    if (cls !== "E" || buy > R.grandfather || !(fmv > 0)) return cost;
    return Math.max(cost, Math.min(fmv * units, saleValue));
  }

  /** One holding. h: {txns, cls, price, today, fmv (NAV on 31 Jan 2018), elss}. */
  function analyseHolding(h, R) {
    const { open, sold, ok } = fifo(h.txns);
    const realised = sold.map((s) => ({
      date: s.date, buyDate: s.buyDate, units: s.units, bucket: bucketOf(h.cls, s.buyDate, s.date, R),
      gain: s.proceeds - taxCost(h.cls, s.buyDate, s.units, s.cost, s.proceeds, h.fmv, R),
    }));
    const lots = open.map((l) => {
      const value = l.units * h.price;
      return {
        date: l.date, units: l.units, cost: l.cost, value,
        gain: value - taxCost(h.cls, l.date, l.units, l.cost, value, h.fmv, R),
        bucket: bucketOf(h.cls, l.date, h.today, R),
        longFrom: longFrom(h.cls, l.date, R),
        locked: !!h.elss && h.today <= addMonths(l.date, R.elssLockMonths),
      };
    });
    return { realised, lots, ok };
  }

  const BUCKETS = ["eqST", "eqLT", "otherLT", "slab"];
  function sumBuckets(items) {
    const b = { eqST: 0, eqLT: 0, otherLT: 0, slab: 0 };
    for (const x of items) b[x.bucket] += x.gain;
    return b;
  }

  /** Tax on a year's net gains per bucket. Short-term losses can be set off against any gain, long-term losses
   * only against long-term gains; then the exemption comes off equity long-term gains (less any already used on
   * shares, otherEqLt). slab: the investor's income-tax rate. Surcharge is not included. */
  function taxOn(buckets, { slab = 0.3, otherEqLt = 0 } = {}, R) {
    const g = { ...buckets };
    let st = 0, lt = 0;
    for (const k of ["eqST", "slab"]) if (g[k] < 0) { st -= g[k]; g[k] = 0; }
    for (const k of ["eqLT", "otherLT"]) if (g[k] < 0) { lt -= g[k]; g[k] = 0; }
    const apply = (loss, keys) => {
      for (const k of keys) { const x = Math.min(loss, g[k]); g[k] -= x; loss -= x; }
      return loss;
    };
    lt = apply(lt, ["otherLT", "eqLT"]);                             // eqLT last: it has the exemption
    const rate = { eqST: R.eqStRate, slab, otherLT: R.otherLtRate, eqLT: R.eqLtRate };
    st = apply(st, ["eqST", "slab", "otherLT"].sort((a, b) => rate[b] - rate[a]).concat("eqLT"));
    const allowance = Math.max(0, R.exemption - otherEqLt);
    const exempt = Math.min(g.eqLT, allowance);
    const tax = (g.eqST * R.eqStRate + (g.eqLT - exempt) * R.eqLtRate + g.otherLT * R.otherLtRate + g.slab * slab) * (1 + R.cess);
    return { tax, net: g, exempt, allowanceLeft: allowance - exempt, lossCarried: st + lt };
  }

  /** Tax-gain harvesting: realise up to `budget` of equity long-term gains, tax-free. Sales go oldest units first, so
   * a fund can only sell from its oldest lots until it reaches units that are short-term, locked (ELSS) or at a
   * loss. Funds with the most gain per rupee go first, so the least money is moved. funds: [{id, lots, price}]. */
  function harvest(funds, budget) {
    const cands = [];
    for (const f of funds) {
      const prefix = [];
      for (const l of f.lots) {
        if (l.locked || l.bucket !== "eqLT" || l.gain <= 0) break;
        prefix.push(l);
      }
      if (!prefix.length) continue;
      const gain = prefix.reduce((s, l) => s + l.gain, 0), value = prefix.reduce((s, l) => s + l.value, 0);
      cands.push({ f, prefix, ratio: gain / value });
    }
    cands.sort((a, b) => b.ratio - a.ratio);
    const plan = [];
    let left = budget;
    for (const { f, prefix } of cands) {
      if (left <= 1) break;
      let units = 0, gain = 0;
      for (const l of prefix) {
        if (left <= 1) break;
        const share = Math.min(1, left / l.gain);
        units += l.units * share; gain += l.gain * share; left -= l.gain * share;
      }
      plan.push({ id: f.id, units, amount: units * f.price, gain });
    }
    return plan;
  }

  /** "2026-12-05" -> {start: "2026-04-01", end: "2027-03-31", label: "2026-27"} */
  function financialYear(iso) {
    const [y, m] = iso.split("-").map(Number), s = m >= 4 ? y : y - 1;
    return { start: `${s}-04-01`, end: `${s + 1}-03-31`, label: `${s}-${String(s + 1).slice(2)}` };
  }

  return { addMonths, isLong, bucketOf, longFrom, fifo, taxCost, analyseHolding, sumBuckets, taxOn, harvest,
    financialYear, BUCKETS };
});
