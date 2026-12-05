/* Portfolio check-up. Reads a CAS PDF in the browser (pdf.js + cas.js) or takes funds added by hand, then checks the
 * holdings against the site's data: value, XIRR, cost of regular plans, allocation and red flags.
 * Nothing is uploaded. Holdings are kept in localStorage (STORE) so the page remembers them; "Clear" removes them. */
(() => {
  "use strict";
  const FK = window.FK;
  if (!FK || FK.PAGE.page !== "portfolio") return;
  const { BASE, $, h, inr, pct, fmtDay, isoToDay, loadFunds, initSearch, xirr, stat, swapStats, fundUrl } = FK;
  const STORE = "fk-portfolio-v1";
  const ASSUMED = 0.10, HORIZON = 10;   // for "what the regular-plan gap adds up to"

  // holding: {id, source: "cas"|"manual", isin, code, exact, name, units, value, valueDate, cost, txns, complete}
  let holdings = [];
  try { holdings = JSON.parse(localStorage.getItem(STORE) || "[]"); } catch { holdings = []; }
  const save = () => { try { localStorage.setItem(STORE, JSON.stringify(holdings)); } catch { /* private mode */ } };

  // ------------------------------------------------------------------ reading the PDF
  let pdfjs = null;
  async function pdfLib() {
    if (!pdfjs) {
      pdfjs = await import(`${BASE}static/vendor/pdfjs/pdf.min.mjs`);
      pdfjs.GlobalWorkerOptions.workerSrc = `${BASE}static/vendor/pdfjs/pdf.worker.min.mjs`;
    }
    return pdfjs;
  }

  /** The PDF's text as printed lines: items on the same baseline, left to right. */
  async function pdfLines(data, password) {
    const lib = await pdfLib();
    const task = lib.getDocument({ data, password, isEvalSupported: false });
    const doc = await task.promise;
    const lines = [];
    try {
      for (let p = 1; p <= doc.numPages; p++) {
        const page = await doc.getPage(p);
        const { items } = await page.getTextContent();
        const rows = [];
        for (const it of items) {
          if (!it.str || !it.str.trim()) continue;
          const x = it.transform[4], y = it.transform[5];
          let row = rows.find((r) => Math.abs(r.y - y) < 2.5);
          if (!row) rows.push((row = { y, parts: [] }));
          row.parts.push([x, it.str]);
        }
        rows.sort((a, b) => b.y - a.y);
        for (const r of rows) lines.push(r.parts.sort((a, b) => a[0] - b[0]).map((q) => q[1]).join(" "));
        page.cleanup();
      }
    } finally {
      await task.destroy();
    }
    return lines;
  }

  let isinPromise = null;
  const isinMap = () => (isinPromise ??= fetch(`${BASE}data/isin.json`).then((r) => r.json()));

  function initImport(el) {
    const file = h("input", { type: "file", accept: "application/pdf,.pdf", class: "form-control", "aria-label": "CAS PDF file" });
    const pwd = h("input", { type: "password", class: "form-control", placeholder: "PDF password", autocomplete: "off", "aria-label": "PDF password" });
    const go = h("button", { type: "button", class: "btn btn-grad" }, "Read statement");
    const msg = h("p", { class: "muted small mb-0 mt-2", "aria-live": "polite" });
    el.replaceChildren(h("div", { class: "import-row" }, file, pwd, go), msg);
    const run = async () => {
      const f = file.files[0];
      if (!f) { msg.textContent = "Choose your CAS PDF first."; return; }
      go.disabled = true; msg.textContent = "Reading your statement…";
      try {
        const lines = await pdfLines(new Uint8Array(await f.arrayBuffer()), pwd.value);
        const { holdings: found, asOf } = window.FKCas.parseCas(lines);
        if (!found.length) throw new Error("No fund holdings found in this PDF. Use the Consolidated Account Statement from CAMS or KFintech.");
        const map = await isinMap();
        holdings = holdings.filter((x) => x.source !== "cas");           // a new statement replaces the last one
        for (const c of found) {
          const [code, exact] = map[c.isin] || [null, 0];
          holdings.push({ id: c.isin, source: "cas", isin: c.isin, code, exact: !!exact, name: c.name, units: c.units,
            value: c.value, valueDate: c.navDate, cost: c.cost, txns: c.txns, complete: c.complete });
        }
        save();
        pwd.value = "";
        msg.textContent = `Found ${found.length} fund${found.length === 1 ? "" : "s"}${asOf ? `, valued on ${fmtDay(isoToDay(asOf))}` : ""}.`;
        await render();
        $(".js-portfolio").scrollIntoView({ behavior: "smooth", block: "start" });
      } catch (e) {
        msg.textContent = e && e.name === "PasswordException"
          ? (e.code === 2 ? "That password didn't open the PDF. Check it and try again." : "This PDF is locked: enter the password you chose when you requested it.")
          : (e && e.message) || "Couldn't read this PDF.";
      } finally {
        go.disabled = false;
      }
    };
    go.addEventListener("click", run);
    pwd.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); run(); } });
  }

  // ------------------------------------------------------------------ analysis
  const peerCache = new Map();
  /** Rank of f's return over `key` among funds of the same category and plan type: {rank, n, median}. */
  function peerRank(list, f, key) {
    if (!f || f[key] == null) return null;
    const id = `${f.cat}|${f.plan || ""}|${key}`;
    if (!peerCache.has(id)) {
      peerCache.set(id, list.filter((g) => g.cat === f.cat && (g.plan || "") === (f.plan || "") && g[key] != null)
        .map((g) => g[key]).sort((a, b) => b - a));
    }
    const vals = peerCache.get(id);
    if (vals.length < 4) return null;
    return { rank: vals.findIndex((v) => v <= f[key]) + 1, n: vals.length, median: vals[Math.floor((vals.length - 1) / 2)] };
  }
  const quarter = (r) => (!r ? "–" : ["Top quarter", "2nd quarter", "3rd quarter", "Bottom quarter"][Math.min(3, Math.floor(((r.rank - 1) / r.n) * 4))]);
  const bottom = (r) => r && (r.rank - 1) / r.n >= 0.75;

  function flowsOf(x) {
    const flows = x.txns.map(([d, amt]) => [isoToDay(d), -amt]);
    flows.push([isoToDay(x.valueDate), x.value]);
    return flows.sort((a, b) => a[0] - b[0]);
  }

  function enrich(x, byCode) {
    const f = x.code != null ? byCode.get(x.code) : null;
    let value = x.value || 0, valueDate = x.valueDate;
    if (f && x.exact && x.units) { value = x.units * f.nav; valueDate = f.navDate; }   // revalue at today's NAV
    return { ...x, f, value, valueDate };
  }

  function bars(title, entries, total) {
    entries.sort((a, b) => b[1] - a[1]);
    return h("div", { class: "alloc" }, h("h3", {}, title), entries.slice(0, 8).map(([label, v]) => h("div", { class: "alloc-row" },
      h("span", { class: "alloc-label" }, label),
      h("span", { class: "alloc-bar" }, h("i", { style: `width:${((v / total) * 100).toFixed(1)}%` })),
      h("span", { class: "alloc-pct mono" }, pct(v / total)))));
  }
  const sumBy = (rows, key) => {
    const m = new Map();
    for (const r of rows) m.set(key(r), (m.get(key(r)) || 0) + r.value);
    return [...m.entries()];
  };

  async function render() {
    const root = $(".js-portfolio");
    if (!holdings.length) { root.replaceChildren(); return; }
    const { byCode, list } = await loadFunds();
    const rows = holdings.map((x) => enrich(x, byCode));
    const total = rows.reduce((s, r) => s + r.value, 0);

    // ---- summary
    const withCost = rows.filter((r) => r.cost != null && r.cost > 0);
    const invested = withCost.reduce((s, r) => s + r.cost, 0), costValue = withCost.reduce((s, r) => s + r.value, 0);
    const full = rows.filter((r) => r.source === "cas" && r.complete && r.txns?.length && r.valueDate);
    const x = full.length ? xirr(full.flatMap(flowsOf).sort((a, b) => a[0] - b[0])) : null;
    const partial = withCost.length < rows.length;
    const summary = h("div", { class: "stats" },
      stat("Value today", inr(total)),
      stat(partial ? `Invested (${withCost.length} of ${rows.length} funds)` : "Invested", withCost.length ? inr(invested) : "–"),
      stat("Gain", withCost.length ? inr(costValue - invested) : "–", costValue - invested >= 0 ? "good" : "bad"),
      stat(full.length && full.length < rows.length ? `XIRR (${full.length} of ${rows.length} funds)` : "XIRR", x == null ? "–" : pct(x), (x ?? 0) >= 0 ? "good" : "bad"));
    const xirrNote = full.length < rows.filter((r) => r.source === "cas").length
      ? h("p", { class: "muted small" }, "XIRR needs every transaction since your first purchase. For funds bought before the statement's start date, request a CAS from your first investment to today.")
      : null;

    // ---- holdings table
    const tbody = h("tbody");
    for (const r of rows) {
      const r3 = peerRank(list, r.f, "r3");
      const own = r.complete && r.txns?.length && r.valueDate ? xirr(flowsOf(r)) : null;
      const gain = r.cost != null && r.cost > 0 ? r.value - r.cost : null;
      const name = r.f
        ? h("a", { href: fundUrl(r.f) }, r.f.name + (r.exact ? "" : " (growth option shown)"))
        : h("span", {}, r.name || r.isin);
      const sub = r.f ? `${r.f.category} · ${r.f.amc}` : "Not in our data: value from your statement";
      let valueCell = inr(r.value), gainCell = gain == null ? "–" : inr(gain);
      if (r.source === "manual") {
        const v = h("input", { type: "number", min: 0, step: 1000, value: r.value || "", class: "form-control form-control-sm", "aria-label": "Current value (₹)", placeholder: "Value ₹" });
        const c = h("input", { type: "number", min: 0, step: 1000, value: r.cost || "", class: "form-control form-control-sm", "aria-label": "Amount invested (₹)", placeholder: "Invested ₹" });
        const hold = holdings.find((y) => y.id === r.id);
        v.addEventListener("change", () => { hold.value = +v.value || 0; hold.valueDate = r.f?.navDate; save(); render(); });
        c.addEventListener("change", () => { hold.cost = +c.value || null; save(); render(); });
        valueCell = v; gainCell = h("span", {}, c, gain == null ? null : h("small", { class: gain >= 0 ? "good" : "bad" }, inr(gain)));
      }
      tbody.append(h("tr", {},
        h("td", {}, name, h("div", { class: "sub" }, sub)),
        h("td", { class: "num" }, valueCell),
        h("td", { class: "num" }, total ? pct(r.value / total) : "–"),
        h("td", { class: "num " + (gain == null ? "" : gain >= 0 ? "good" : "bad") }, gainCell),
        h("td", { class: "num" }, own == null ? "–" : pct(own)),
        h("td", { class: "num" }, pct(r.f?.r3)),
        h("td", { class: "num small" }, quarter(r3)),
        h("td", {}, h("button", { type: "button", class: "chat-x", "aria-label": "Remove", title: "Remove",
          onclick: () => { holdings = holdings.filter((y) => y.id !== r.id); save(); render(); } }, "×"))));
    }
    const table = h("div", { class: "table-wrap" }, h("table", { class: "table table-hover align-middle mb-0 holdings" },
      h("thead", {}, h("tr", {}, ["Fund", "Value", "Share", "Gain", "XIRR", "3Y return", "3Y rank in category", ""].map((t, i) =>
        h("th", { class: i && i < 7 ? "num" : "" }, t)))), tbody));
    const asOf = rows.map((r) => r.valueDate).filter(Boolean).sort().pop();

    // ---- cost of regular plans
    const costs = [];
    for (const r of rows) {
      if (!r.f || r.f.plan !== "Regular" || !r.f.pair || !r.value) continue;
      const d = byCode.get(r.f.pair);
      if (!d) continue;
      const gap = [["r3", 3], ["r5", 5], ["r1", 1]].map(([k, y]) => (d[k] != null && r.f[k] != null ? [d[k] - r.f[k], y] : null)).find(Boolean);
      if (!gap || gap[0] <= 0) continue;
      costs.push({ r, d, gap: gap[0], years: gap[1], yearly: r.value * gap[0],
        later: r.value * (Math.pow(1 + ASSUMED + gap[0], HORIZON) - Math.pow(1 + ASSUMED, HORIZON)) });
    }
    let costHtml = null;
    if (costs.length) {
      const yearly = costs.reduce((s, c) => s + c.yearly, 0), later = costs.reduce((s, c) => s + c.later, 0);
      costHtml = h("section", { class: "card glow-card", id: "regular" },
        h("div", { class: "card-head" }, h("h2", {}, "What your regular plans cost")),
        h("p", { class: "callout" }, "Your regular plans cost you about ", h("strong", {}, inr(yearly)), " a year in lower returns. Over ",
          `${HORIZON} years that adds up to about `, h("strong", {}, inr(later)), "."),
        h("div", { class: "table-wrap" }, h("table", { class: "table align-middle mb-0" },
          h("thead", {}, h("tr", {}, ["Regular plan", "Value", "Gap a year", "Cost this year", `Over ${HORIZON} years`, ""].map((t, i) => h("th", { class: i && i < 5 ? "num" : "" }, t)))),
          h("tbody", {}, costs.map((c) => h("tr", {},
            h("td", {}, c.r.f.name), h("td", { class: "num" }, inr(c.r.value)),
            h("td", { class: "num" }, `${(c.gap * 100).toFixed(2)}%`), h("td", { class: "num bad" }, inr(c.yearly)),
            h("td", { class: "num bad" }, inr(c.later)), h("td", {}, h("a", { href: fundUrl(c.d) }, "Direct plan →"))))))),
        h("p", { class: "note" }, `The gap is how much less the regular plan returned a year than the direct plan of the same fund (over 3 years where available). `
          + `"Over ${HORIZON} years" assumes ${pct(ASSUMED, false)} a year growth. Moving money you already hold means selling the regular plan, which can mean capital gains tax and an exit load; `
          + "many investors simply point new SIPs at the direct plan."));
    }

    // ---- allocation
    const known = rows.filter((r) => r.f);
    const alloc = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Where your money is")),
      h("div", { class: "alloc-grid" },
        bars("Asset class", sumBy(rows, (r) => r.f?.asset || "Not in our data"), total),
        bars("Fund house", sumBy(rows, (r) => r.f?.amc || "Not in our data"), total),
        bars("Category", sumBy(rows, (r) => r.f?.category || "Not in our data"), total)));

    // ---- red flags
    const flags = [];
    const byCat = new Map();
    for (const r of known) byCat.set(r.f.cat, [...(byCat.get(r.f.cat) || []), r]);
    for (const group of byCat.values()) {
      if (group.length < 2 || group[0].f.asset === "Debt") continue;
      flags.push(["warn", `You hold ${group.length} ${group[0].f.category.replace(/\s+Funds?$/, "")} funds (${group.map((r) => r.f.name.replace(/ - (Direct|Regular).*$/, "")).join(", ")}). Funds in one category often own many of the same stocks, so extra funds there add little diversification.`]);
    }
    for (const r of known) {
      const a = peerRank(list, r.f, "r3"), b = peerRank(list, r.f, "r5");
      if (bottom(a) && bottom(b)) {
        flags.push(["warn", `${r.f.name} has been in the bottom quarter of its category over both 3 years (${a.rank} of ${a.n}) and 5 years (${b.rank} of ${b.n}).`]);
      }
    }
    const amcs = sumBy(known, (r) => r.f.amc).sort((p, q) => q[1] - p[1]);
    if (known.length >= 3 && amcs.length && amcs[0][1] / total > 0.5) {
      flags.push(["warn", `${pct(amcs[0][1] / total)} of your money is with one fund house, ${amcs[0][0]}.`]);
    }
    if (rows.length > 12) flags.push(["warn", `You hold ${rows.length} funds. Past a handful, more funds rarely add diversification and make the portfolio harder to track.`]);
    if (costs.length) flags.push(["warn", `${costs.length} of your funds ${costs.length === 1 ? "is a regular plan" : "are regular plans"}, costing about ${inr(costs.reduce((s, c) => s + c.yearly, 0))} a year (see above).`]);
    const missing = rows.filter((r) => !r.f);
    if (missing.length) flags.push(["info", `${missing.length} holding${missing.length === 1 ? " isn't" : "s aren't"} in our data (for example closed schemes or ETFs), so ${missing.length === 1 ? "it is" : "they are"} counted at the value in your statement only.`]);
    if (!flags.some((f) => f[0] === "warn")) flags.push(["ok", "No red flags: no repeated categories, no persistent laggards and no regular plans with a cost gap."]);
    const flagsHtml = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Check-up")),
      h("ul", { class: "flags" }, flags.map(([kind, text]) => h("li", { class: kind }, text))));

    const clear = h("button", { type: "button", class: "btn btn-outline-light btn-sm" }, "Clear portfolio");
    clear.addEventListener("click", () => { holdings = []; save(); render(); });
    const head = h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h2", {}, "Your portfolio"), clear),
      h("div"), xirrNote, table,
      h("p", { class: "note" }, `${asOf ? `Values as of ${fmtDay(isoToDay(asOf))}. ` : ""}Ranks compare each fund with others of the same category and plan type. Saved in this browser only.`));
    root.replaceChildren(...[head, costHtml, flagsHtml, alloc].filter(Boolean));
    swapStats(head.children[1], summary);
  }

  initImport($(".js-portfolio-import"));
  initSearch($(".js-search"), (f) => {
    if (!holdings.some((x) => x.code === f.code)) {
      holdings.push({ id: `m${f.code}`, source: "manual", code: f.code, exact: true, name: f.name, units: null, value: 0, valueDate: f.navDate, cost: null, txns: [] });
      save();
    }
    render().then(() => $(".holdings tbody tr:last-child input")?.focus());
  });
  render().catch((e) => console.error(e));
})();
