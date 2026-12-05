/* Capital gains page: gains booked this financial year, the tax on them, what is still tax-free, and a tax-gain
 * harvesting plan, from the visitor's own CAS (read in the browser by casimport.js; the maths is in gains.js).
 * Rules (rates, holding periods) come from the page data, written by pipeline/gains.py. */
(() => {
  "use strict";
  const FK = window.FK, G = window.FKGains, IMPORT = window.FKImport;
  if (!FK || FK.PAGE.page !== "gains" || !G || !IMPORT) return;
  const { $, h, inr, pct, fmtDay, isoToDay, loadFunds, loadNav, stat, swapStats, fundUrl } = FK;
  const R = FK.PAGE.tax;
  const SETTINGS = "fk-gains-v1";
  const CLASS_LABEL = { E: "Equity", O: "Other (24 months)", D: "Debt" };
  const BUCKET_LABEL = { eqST: "Equity, short-term", eqLT: "Equity, long-term", otherLT: "Non-equity, long-term", slab: "Taxed at your slab rate" };

  let settings = { slab: 0.3, otherEqLt: 0, cls: {} };
  try { settings = { ...settings, ...JSON.parse(localStorage.getItem(SETTINGS) || "{}") }; } catch { /* keep defaults */ }
  const saveSettings = () => { try { localStorage.setItem(SETTINGS, JSON.stringify(settings)); } catch { /* private mode */ } };

  const pad = (n) => String(n).padStart(2, "0");
  const now = new Date();
  const TODAY = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  const FY = G.financialYear(TODAY);
  const day = (iso) => fmtDay(isoToDay(iso));
  const money = (x) => (x < 0 ? "−" : "") + inr(Math.abs(x));
  const tone = (x) => (x > 0.5 ? "good" : x < -0.5 ? "bad" : "");

  /** NAV on 31 Jan 2018 (or the last one in the week before), for grandfathering. */
  async function navOnGrandfatherDay(code) {
    const { days, navs } = await loadNav(code);
    const d = isoToDay(R.grandfather);
    let i = days.length - 1;
    while (i >= 0 && days[i] > d) i--;
    return i >= 0 && d - days[i] <= 7 ? navs[i] : null;
  }

  async function analyse(holdings) {
    const { byCode } = await loadFunds();
    const used = [], skipped = [];
    for (const x of holdings) {
      const f = x.code != null ? byCode.get(x.code) : null;
      const name = f ? f.name : x.name || x.isin;
      if (x.source !== "cas" || !x.complete || !x.txns?.length || !(x.units > 0)) { skipped.push({ x, f, name }); continue; }
      const guess = f?.tax || "E?";
      const cls = settings.cls[x.id] || guess[0];
      const price = f && x.exact ? f.nav : x.value / x.units;
      const priceDate = f && x.exact ? f.navDate : x.valueDate;
      const old = cls === "E" && x.txns.some((t) => t[0] <= R.grandfather);
      const fmv = old && f && x.exact ? await navOnGrandfatherDay(f.code).catch(() => null) : null;
      const elss = f?.category === "ELSS (Tax Saver)" || /\b(elss|tax saver|long term equity|tax ?saving)\b/i.test(name);
      const a = G.analyseHolding({ txns: x.txns, cls, price, today: TODAY, fmv, elss }, R);
      used.push({ x, f, name, cls, unsure: !settings.cls[x.id] && guess.endsWith("?"), price, priceDate, old, fmv, elss, ...a });
    }
    return { used, skipped };
  }

  function settingsForm() {
    const slab = h("select", { class: "form-select", "aria-label": "Your income-tax slab rate" },
      [0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3].map((r) => h("option", { value: r, selected: r === settings.slab ? "" : null }, `${Math.round(r * 100)}%`)));
    const other = h("input", { type: "number", min: 0, step: 1000, value: settings.otherEqLt || "", placeholder: "0", class: "form-control", inputmode: "numeric" });
    slab.addEventListener("change", () => { settings.slab = +slab.value; saveSettings(); render(); });
    other.addEventListener("change", () => { settings.otherEqLt = Math.max(0, +other.value || 0); saveSettings(); render(); });
    return h("div", { class: "form gains-settings" },
      h("div", { class: "field" }, h("label", { class: "form-label w-100" }, "Your income-tax slab", slab)),
      h("div", { class: "field" }, h("label", { class: "form-label w-100" }, `Long-term gains on shares or other accounts this year (₹)`, other)));
  }

  async function render() {
    const root = $(".js-gains");
    const holdings = IMPORT.load();
    if (!holdings.some((x) => x.source === "cas")) { root.replaceChildren(); return; }
    const { used, skipped } = await analyse(holdings);

    // ---- this financial year
    const booked = used.flatMap((u) => u.realised.filter((r) => r.date >= FY.start && r.date <= FY.end).map((r) => ({ ...r, u })));
    const bookedB = G.sumBuckets(booked);
    const taxNow = G.taxOn(bookedB, settings, R);
    const bookedTotal = booked.reduce((s, r) => s + r.gain, 0);

    // ---- harvest
    const plan = G.harvest(used.filter((u) => u.cls === "E").map((u) => ({ id: u.x.id, lots: u.lots, price: u.price })), taxNow.allowanceLeft);
    const harvested = plan.reduce((s, p) => s + p.gain, 0);
    const saved = harvested * R.eqLtRate * (1 + R.cess);

    // ---- everything sold today
    const openB = G.sumBuckets(used.flatMap((u) => u.lots));
    const allB = Object.fromEntries(G.BUCKETS.map((k) => [k, bookedB[k] + openB[k]]));
    const taxAll = G.taxOn(allB, settings, R);

    const stats = h("div", { class: "stats" },
      stat(`Gains booked in ${FY.label}`, money(bookedTotal), tone(bookedTotal)),
      stat("Estimated tax on them", inr(taxNow.tax)),
      stat("Tax-free equity LTCG left", inr(taxNow.allowanceLeft)),
      stat("You can harvest now", inr(harvested), harvested > 0 ? "good" : ""));

    // Harvest card
    const byId = new Map(used.map((u) => [u.x.id, u]));
    let harvestCard;
    if (plan.length) {
      harvestCard = h("section", { class: "card glow-card" },
        h("div", { class: "card-head" }, h("h2", {}, `Book ${inr(harvested)} of gains tax-free before ${day(FY.end)}`)),
        h("p", { class: "muted" }, `Sell these units and buy the same fund back. The gain counts against this year's ${inr(R.exemption)} allowance instead of being taxed later: about `,
          h("strong", {}, inr(saved)), ` less tax when you finally sell (${pct(R.eqLtRate)} plus cess).`),
        h("div", { class: "table-wrap" }, h("table", { class: "table align-middle mb-0" },
          h("thead", {}, h("tr", {}, ["Fund", "Units to sell", "About", "Long-term gain booked"].map((t, i) => h("th", { class: i ? "num" : "" }, t)))),
          h("tbody", {}, plan.map((p) => {
            const u = byId.get(p.id);
            return h("tr", {}, h("td", {}, u.f ? h("a", { href: fundUrl(u.f) }, u.name) : u.name),
              h("td", { class: "num mono" }, p.units.toFixed(3)), h("td", { class: "num" }, inr(p.amount)), h("td", { class: "num good" }, inr(p.gain)));
          })))),
        h("ul", { class: "flags mt-3" },
          h("li", { class: "info" }, "Sell by units, not by amount, so the oldest (long-term) units go. Redemptions count on the day the NAV is applied: finish a few working days before 31 March."),
          h("li", { class: "info" }, "Buying back starts a new 12-month clock on those units, and adds a small stamp duty (0.005%). Check the fund's exit load first; most charge none after a year."),
          h("li", { class: "info" }, `The ${inr(R.exemption)} allowance is shared with shares and other demat or folio holdings. Enter long-term gains from those above so they're counted.`)));
    } else {
      const why = taxNow.allowanceLeft <= 1
        ? `Your ${inr(R.exemption)} allowance for ${FY.label} is already used by gains you've booked.`
        : "None of your equity funds has long-term gains at the front of the queue: units are sold oldest first, and the oldest units are short-term, at a loss or still in an ELSS lock-in.";
      harvestCard = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Tax-gain harvesting")), h("p", { class: "muted mb-0" }, why));
    }

    // Holdings table
    const tbody = h("tbody");
    for (const u of used) {
      const sel = h("select", { class: "form-select form-select-sm", "aria-label": `Tax type of ${u.name}` },
        Object.entries(CLASS_LABEL).map(([k, v]) => h("option", { value: k, selected: k === u.cls ? "" : null }, v)));
      sel.addEventListener("change", () => { settings.cls[u.x.id] = sel.value; saveSettings(); render(); });
      const st = u.lots.filter((l) => l.bucket === "eqST" || l.bucket === "slab").reduce((s, l) => s + l.gain, 0);
      const lt = u.lots.filter((l) => l.bucket === "eqLT" || l.bucket === "otherLT").reduce((s, l) => s + l.gain, 0);
      const value = u.lots.reduce((s, l) => s + l.value, 0);
      const next = u.lots.find((l) => l.longFrom && l.longFrom > TODAY && (l.bucket === "eqST" || l.bucket === "slab"));
      const locked = u.lots.filter((l) => l.locked);
      const notes = [];
      if (next) notes.push(`${money(next.gain)} turns long-term on ${day(next.longFrom)}`);
      if (locked.length) notes.push(`${inr(locked.reduce((s, l) => s + l.value, 0))} locked in until ${day(G.addMonths(locked[locked.length - 1].date, R.elssLockMonths))}`);
      if (u.old && u.fmv) notes.push("cost includes the 31 Jan 2018 NAV (grandfathered)");
      if (u.old && !u.fmv) notes.push("bought before Feb 2018: grandfathering not applied, gain may be overstated");
      if (!u.ok) notes.push("a sale didn't match earlier purchases; figures may be off");
      tbody.append(h("tr", {},
        h("td", {}, u.f ? h("a", { href: fundUrl(u.f) }, u.name) : u.name,
          h("div", { class: "sub" }, notes.join(" · ") || (u.f ? u.f.category : ""))),
        h("td", {}, sel, u.unsure ? h("div", { class: "sub" }, "Our guess: check the fund's factsheet") : null),
        h("td", { class: "num" }, inr(value)),
        h("td", { class: `num ${tone(st)}` }, money(st)),
        h("td", { class: `num ${tone(lt)}` }, money(lt))));
    }
    const table = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Unrealised gains, fund by fund")),
      h("div", { class: "table-wrap" }, h("table", { class: "table align-middle mb-0 holdings" },
        h("thead", {}, h("tr", {}, ["Fund", "Tax type", "Value", "Short-term / slab", "Long-term"].map((t, i) => h("th", { class: i >= 2 ? "num" : "" }, t)))), tbody)),
      h("p", { class: "note" }, `Values at the latest NAV. Short-term gains on equity funds are taxed at ${pct(R.eqStRate, false)}; "slab" gains are added to your income. `
        + `If you sold everything today, the tax on this year's gains would come to about ${inr(taxAll.tax)}${taxAll.lossCarried > 1 ? `, with ${inr(taxAll.lossCarried)} of losses left to carry forward` : ""}.`));

    // Booked this year
    let bookedCard = null;
    if (booked.length) {
      const rate = { eqST: pct(R.eqStRate, false), eqLT: `${pct(R.eqLtRate)} above ${inr(R.exemption)}`, otherLT: pct(R.otherLtRate), slab: `${pct(settings.slab, false)} (your slab)` };
      bookedCard = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `Gains booked in ${FY.label}`)),
        h("div", { class: "table-wrap" }, h("table", { class: "table align-middle mb-0" },
          h("thead", {}, h("tr", {}, ["Type", "Gain", "Rate"].map((t, i) => h("th", { class: i === 1 ? "num" : "" }, t)))),
          h("tbody", {}, G.BUCKETS.filter((k) => Math.abs(bookedB[k]) > 0.5).map((k) => h("tr", {},
            h("td", {}, BUCKET_LABEL[k]), h("td", { class: `num ${tone(bookedB[k])}` }, money(bookedB[k])), h("td", {}, rate[k])))))),
        h("p", { class: "note" }, `Estimated tax ${inr(taxNow.tax)}, including ${pct(R.cess, false)} cess, after setting off losses`
          + `${taxNow.exempt > 0 ? ` and ${inr(taxNow.exempt)} of the ${inr(R.exemption)} allowance` : ""}. Surcharge is not included. Your capital gains statement from CAMS or KFintech is the figure to file.`));
    }

    const skippedNote = skipped.length ? h("p", { class: "note" },
      `Not included: ${skipped.map((s) => s.name).join(", ")}. Gains need every purchase since the first one: request a detailed CAS covering the period from your first investment to today.`) : null;
    const clear = h("button", { type: "button", class: "btn btn-outline-light btn-sm" }, "Clear statement");
    clear.addEventListener("click", () => { IMPORT.save([]); settings.cls = {}; saveSettings(); render(); });
    const head = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `Your capital gains, ${FY.label}`), clear),
      h("div"), settingsForm(), skippedNote);
    root.replaceChildren(head, harvestCard, table, bookedCard || "");
    swapStats(head.children[1], stats);
  }

  IMPORT.initImport($(".js-gains-import"), async () => {
    await render();
    $(".js-gains").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  render().catch((e) => { console.error(e); $(".js-gains").replaceChildren(h("p", { class: "muted" }, "Could not work out the gains: " + e.message)); });
})();
