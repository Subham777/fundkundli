/* Reads holdings out of the text of a Consolidated Account Statement (CAS) from CAMS or KFintech.
 * Runs in the browser (portfolio page) and in Node (tests/js). No DOM, no network: the statement never leaves
 * the visitor's device. Input is the PDF's text as lines; output is holdings keyed by ISIN.
 *
 * Detailed CAS: each scheme block starts at a line with "ISIN:" and carries transactions, an opening and a
 * closing unit balance, the NAV and the market value. Summary CAS and depository (NSDL/CDSL) statements put a
 * holding on one line; there we look for three numbers where units x NAV = value. Every holding we return passes
 * that check, so a misread number is dropped rather than shown.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.FKCas = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  const ISIN_RE = /\b(IN[A-Z0-9]{10})\b/;
  const DATE = "(\\d{2}-[A-Za-z]{3}-\\d{4})";
  const NUM_RE = /\(?-?\d[\d,]*\.\d+\)?/g;           // decimals only: skips folio numbers, years and day counts
  const MONTHS = { jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11 };
  const SKIP_TXN = /stamp duty|\bstt\b|\btds\b|tax deducted|address|nominee|kyc|registration/i;
  const PAYOUT = /(dividend|idcw).*(paid|payout)|(paid|payout).*(dividend|idcw)/i;

  const num = (s) => {
    const neg = /^\(|^-|\)$/.test(s);
    const x = parseFloat(s.replace(/[(),-]/g, ""));
    return neg ? -x : x;
  };
  const numbers = (s) => (s.match(NUM_RE) || []).map(num);
  /** "03-Dec-2026" -> "2026-12-03", or null */
  function isoDate(s) {
    const m = /^(\d{2})-([A-Za-z]{3})-(\d{4})$/.exec(s);
    if (!m || !(m[2].toLowerCase() in MONTHS)) return null;
    return `${m[3]}-${String(MONTHS[m[2].toLowerCase()] + 1).padStart(2, "0")}-${m[1]}`;
  }
  const close = (a, b, tol) => Math.abs(a - b) <= tol * Math.max(Math.abs(a), Math.abs(b), 1);

  function cleanName(line, isin) {
    let s = line.slice(0, line.indexOf(isin)).replace(/[-–(\s]*ISIN\s*:?\s*$/i, "");
    s = s.replace(/^\s*[A-Z0-9]{2,8}-(?=\S)/, "");    // scheme code prefix such as "K157D-"
    s = s.replace(/\s*\(Advisor.*$/i, "").replace(/\s*Registrar\s*:.*$/i, "");
    return s.replace(/\s+/g, " ").replace(/[\s-]+$/, "").trim();
  }

  /** Three consecutive numbers with units x NAV = value (1%). Returns {cost, units, nav, value} or null. */
  function valuedTriple(ns) {
    for (let i = 0; i + 2 < ns.length; i++) {
      const [u, n, v] = [ns[i], ns[i + 1], ns[i + 2]];
      if (u > 0 && n > 0 && v > 0 && close(u * n, v, 0.01)) {
        const cost = i > 0 && ns[i - 1] > 0 ? ns[i - 1] : null;
        return { cost, units: u, nav: n, value: v };
      }
    }
    return null;
  }

  function parseBlock(lines, isin, startLine) {
    const text = lines.join("  ");
    const h = { isin, name: cleanName(startLine, isin), units: null, nav: null, navDate: null, value: null, cost: null,
      opening: null, txns: [] };
    const closing = /Closing Unit Balance\s*:?\s*([\d,]+\.\d+)/i.exec(text);
    if (closing) {
      h.units = num(closing[1]);
      const nav = new RegExp(`NAV on ${DATE}\\s*:?\\s*(?:INR|Rs\\.?|₹)?\\s*([\\d,]+\\.\\d+)`, "i").exec(text);
      const value = new RegExp(`(?:Market|Valuation) Value on ${DATE}\\s*:?\\s*(?:INR|Rs\\.?|₹)?\\s*([\\d,]+\\.\\d+)`, "i").exec(text);
      const cost = /(?:Total )?Cost Value\s*:?\s*(?:INR|Rs\.?|₹)?\s*([\d,]+\.\d+)/i.exec(text);
      const opening = /Opening Unit Balance\s*:?\s*([\d,]+\.\d+)/i.exec(text);
      if (nav) { h.navDate = isoDate(nav[1]); h.nav = num(nav[2]); }
      if (value) { h.value = num(value[2]); h.navDate = h.navDate || isoDate(value[1]); }
      if (cost) h.cost = num(cost[1]);
      if (opening) h.opening = num(opening[1]);
      if (h.value == null && h.nav) h.value = h.units * h.nav;
      if (h.nav && h.value != null && !close(h.units * h.nav, h.value, 0.01)) return null;   // misread: drop it
      for (const line of lines) {
        const m = new RegExp(`^\\s*${DATE}\\s+(.*)$`).exec(line);
        if (!m || SKIP_TXN.test(m[2])) continue;
        const day = isoDate(m[1]), ns = numbers(m[2]);
        if (!day || !ns.length) continue;
        if (ns.length >= 3 && ns[1] !== 0 && close(Math.abs(ns[1] * ns[2]), Math.abs(ns[0]), 0.05)) {
          // amount, units, NAV[, balance]: units < 0 is money out of the fund (redemption, switch out)
          h.txns.push([day, ns[1] < 0 ? -Math.abs(ns[0]) : Math.abs(ns[0]), ns[1]]);
        } else if (PAYOUT.test(m[2])) {
          h.txns.push([day, -Math.abs(ns[0]), 0]);                     // cash paid out to the investor
        }
      }
      return h;
    }
    // Summary or depository statement: the holding sits on the ISIN line (or the next one).
    const t = valuedTriple(numbers(lines.slice(0, 2).join("  ").slice(lines[0].indexOf(isin) + isin.length)));
    if (!t) return null;
    const d = new RegExp(DATE).exec(lines.slice(0, 2).join(" "));
    Object.assign(h, t, { navDate: d ? isoDate(d[1]) : null, txns: [] });
    return h;
  }

  /** lines: the statement's text, one string per printed line. */
  function parseCas(lines) {
    lines = lines.map((l) => String(l).replace(/\s+/g, " ").trim()).filter(Boolean);
    const starts = [];
    lines.forEach((l, i) => { if (ISIN_RE.test(l)) starts.push(i); });
    const byIsin = new Map();
    for (let k = 0; k < starts.length; k++) {
      const i = starts[k], isin = ISIN_RE.exec(lines[i])[1];
      const h = parseBlock(lines.slice(i, k + 1 < starts.length ? starts[k + 1] : lines.length), isin, lines[i]);
      if (!h || !(h.units > 0.0005)) continue;                         // fully redeemed folios are skipped
      const prev = byIsin.get(isin);
      if (!prev) { byIsin.set(isin, h); continue; }
      // The same scheme in two folios: add them up.
      prev.units += h.units; prev.value = (prev.value || 0) + (h.value || 0);
      prev.cost = prev.cost != null && h.cost != null ? prev.cost + h.cost : null;
      prev.opening = (prev.opening || 0) + (h.opening || 0);
      prev.txns.push(...h.txns);
      if (h.navDate && (!prev.navDate || h.navDate > prev.navDate)) prev.navDate = h.navDate;
    }
    const holdings = [...byIsin.values()];
    for (const h of holdings) {
      h.txns.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      // Transactions explain the balance only if the statement starts at the first purchase.
      const net = h.txns.reduce((s, t) => s + t[2], 0);
      h.complete = !(h.opening > 0.001) && h.txns.length > 0 && close(net, h.units, 0.005);
    }
    const dates = holdings.map((h) => h.navDate).filter(Boolean).sort();
    return { holdings, asOf: dates[dates.length - 1] || null };
  }

  return { parseCas, isoDate, valuedTriple };
});
