/* Fund Kundli front end. No dependencies.
 * SIP and XIRR maths mirror pipeline/series.py; keep the two in step. */
(() => {
  "use strict";
  const PAGE = JSON.parse(document.body.dataset.page || "{}");
  const BASE = PAGE.base || "/";
  const DAY = 86400000;
  const $ = (sel, el = document) => el.querySelector(sel);
  const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
  const h = (tag, attrs = {}, ...kids) => {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined) el.append(kid);
    return el;
  };

  // ------------------------------------------------------------------ formatting
  const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
  const inr = (x) => (x == null || !isFinite(x) ? "–" : inrFmt.format(Math.round(x) || 0));
  const pct = (x, signed = false) =>
    x == null || !isFinite(x) ? "–" : (signed && x > 0 ? "+" : "") + (x * 100).toFixed(1) + "%";
  const dayToDate = (d) => new Date(d * DAY);
  const fmtDay = (d, opts = { day: "numeric", month: "short", year: "numeric" }) =>
    dayToDate(d).toLocaleDateString("en-IN", { ...opts, timeZone: "UTC" });
  const isoToDay = (s) => { const [y, m, d] = s.split("-").map(Number); return Date.UTC(y, m - 1, d) / DAY; };
  const dayToIso = (d) => dayToDate(d).toISOString().slice(0, 10);
  const shortInr = (x) => {
    if (x >= 1e7) return "₹" + (x / 1e7).toFixed(x >= 1e8 ? 0 : 1) + " Cr";
    if (x >= 1e5) return "₹" + (x / 1e5).toFixed(x >= 1e6 ? 0 : 1) + " L";
    return inr(x);
  };

  // ------------------------------------------------------------------ data
  let fundsPromise = null;
  function loadFunds() {
    fundsPromise ??= fetch(BASE + "data/funds.json").then((r) => r.json()).then((j) => {
      const list = j.funds.map((row) => Object.fromEntries(j.fields.map((f, i) => [f, row[i]])));
      for (const f of list) f.hay = (f.name + " " + f.amc + " " + f.category).toLowerCase();
      return { asOf: j.asOf, list, byCode: new Map(list.map((f) => [f.code, f])) };
    });
    return fundsPromise;
  }

  const navCache = new Map();
  function loadNav(code) {
    if (!navCache.has(code)) {
      navCache.set(code, fetch(`${BASE}data/nav/${code}.json`).then((r) => {
        if (!r.ok) throw new Error("NAV history not found");
        return r.json();
      }).then(decodeNav));
    }
    return navCache.get(code);
  }

  function decodeNav(j) {
    const n = j.d.length, days = new Int32Array(n), navs = new Float64Array(n);
    let d = isoToDay(j.s), v = 0;
    for (let i = 0; i < n; i++) {
      d += j.d[i]; v += j.v[i];
      days[i] = d; navs[i] = v / j.k;
    }
    return { days, navs };
  }

  // first index with days[i] >= day
  function lowerBound(days, day) {
    let lo = 0, hi = days.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (days[mid] < day) lo = mid + 1; else hi = mid; }
    return lo;
  }
  const onOrBefore = (s, day) => { const i = lowerBound(s.days, day + 1) - 1; return i >= 0 ? i : null; };

  // ------------------------------------------------------------------ maths (mirrors series.py)
  function xirr(flows) {
    if (!flows.some((f) => f[1] > 0) || !flows.some((f) => f[1] < 0)) return null;
    const t0 = flows[0][0];
    const npv = (r) => flows.reduce((s, [d, a]) => s + a / Math.pow(1 + r, (d - t0) / 365), 0);
    let lo = -0.99, hi = 10, fLo = npv(lo), fHi = npv(hi);
    if (fLo * fHi > 0) return null;
    for (let i = 0; i < 200; i++) {
      const mid = (lo + hi) / 2, fMid = npv(mid);
      if (Math.abs(fMid) < 1e-7) break;
      if (fLo * fMid < 0) { hi = mid; fHi = fMid; } else { lo = mid; fLo = fMid; }
    }
    return (lo + hi) / 2;
  }

  /** Monthly SIP from startDay on the same day of month; buys at the first NAV on/after each date.
   *  Returns totals plus a monthly path for charting. lumpSum: invest `amount` once instead. */
  function simulate(s, amount, startDay, { lumpSum = false, endDay = null } = {}) {
    const end = endDay ?? s.days[s.days.length - 1];
    const start = dayToDate(startDay);
    const dom = start.getUTCDate();
    let units = 0, invested = 0;
    const flows = [], path = [];
    for (let k = 0; ; k++) {
      const y = start.getUTCFullYear(), m = start.getUTCMonth() + k;
      const last = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
      const day = Date.UTC(y, m, Math.min(dom, last)) / DAY;
      if (day > end) break;
      const i = lowerBound(s.days, day);
      // Skip a date with no NAV within a week (a gap in the data) rather than buy late. Mirrors series.py.
      if (i < s.days.length && s.days[i] <= end && s.days[i] - day <= 7 && (!lumpSum || k === 0)) {
        units += amount / s.navs[i];
        invested += amount;
        flows.push([s.days[i], -amount]);
      }
      const j = onOrBefore(s, day);
      if (j !== null && invested > 0) path.push([day, units * s.navs[j], invested]);
    }
    const e = onOrBefore(s, end);
    const value = e === null ? 0 : units * s.navs[e];
    if (flows.length && e !== null) {
      flows.push([s.days[e], value]);
      path.push([s.days[e], value, invested]);
    }
    const span = flows.length ? flows[flows.length - 1][0] - flows[0][0] : 0;
    return { invested, value, units, installments: flows.length - 1, xirr: span >= 1 ? xirr(flows) : null, span, path, endDay: e === null ? end : s.days[e] };
  }

  // ------------------------------------------------------------------ chart
  const COLORS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"];
  const SVGNS = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs = {}) => {
    const el = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    return el;
  };

  /** series: [{label, color, points: [[day, value], ...]}]; fmt formats y values for ticks/tooltip. */
  function lineChart(container, series, { fmt = (v) => v.toFixed(2), tipFmt = fmt } = {}) {
    container.replaceChildren();
    const pts = series.flatMap((s) => s.points);
    if (!pts.length) { container.append(h("p", { class: "muted" }, "Not enough data for this period.")); return; }
    const W = container.clientWidth || 600, H = 280;
    const pad = { l: 56, r: 12, t: 10, b: 24 };
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const [x, y] of pts) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    if (y0 === y1) { y0 -= 1; y1 += 1; }
    const span = y1 - y0, nonNeg = y0 >= 0; y0 -= span * 0.05; y1 += span * 0.05;
    if (nonNeg) y0 = Math.max(0, y0);
    const X = (x) => pad.l + ((x - x0) / Math.max(1, x1 - x0)) * (W - pad.l - pad.r);
    const Y = (y) => pad.t + (1 - (y - y0) / (y1 - y0)) * (H - pad.t - pad.b);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Line chart" });

    for (let i = 0; i <= 4; i++) {
      const v = y0 + ((y1 - y0) * i) / 4, y = Y(v);
      root.append(svg("line", { x1: pad.l, x2: W - pad.r, y1: y, y2: y, class: "axis" }));
      const t = svg("text", { x: pad.l - 6, y: y + 4, "text-anchor": "end", class: "tick" }); t.textContent = fmt(v); root.append(t);
    }
    const years = (x1 - x0) / 365;
    const tickCount = x1 - x0 < 2 ? 0 : Math.min(6, Math.max(2, Math.floor(W / 110)));
    for (let i = 0; i <= tickCount; i++) {
      const d = tickCount ? x0 + ((x1 - x0) * i) / tickCount : x0;
      const t = svg("text", { x: X(d), y: H - 6, "text-anchor": i === 0 ? "start" : i === tickCount ? "end" : "middle", class: "tick" });
      t.textContent = fmtDay(d, years > 2 ? { month: "short", year: "numeric" } : { day: "numeric", month: "short", year: "2-digit" });
      root.append(t);
    }
    for (const s of series) {
      if (!s.points.length) continue;
      // Thin out to ~1 point per pixel so long histories stay light.
      const step = Math.max(1, Math.floor(s.points.length / (W * 1.5)));
      let d = "";
      for (let i = 0; i < s.points.length; i += step) d += (d ? "L" : "M") + X(s.points[i][0]).toFixed(1) + "," + Y(s.points[i][1]).toFixed(1);
      const last = s.points[s.points.length - 1];
      d += "L" + X(last[0]).toFixed(1) + "," + Y(last[1]).toFixed(1);
      if (s.fill) {
        // Gradient area under the line, fading to transparent.
        const id = "g" + Math.random().toString(36).slice(2, 8);
        const grad = svg("linearGradient", { id, x1: 0, y1: 0, x2: 0, y2: 1 });
        grad.append(svg("stop", { offset: "0", style: `stop-color:${s.color};stop-opacity:.32` }),
          svg("stop", { offset: "1", style: `stop-color:${s.color};stop-opacity:0` }));
        const defs = svg("defs"); defs.append(grad); root.append(defs);
        const first = s.points[0];
        root.append(svg("path", { d: `${d}L${X(last[0]).toFixed(1)},${H - pad.b}L${X(first[0]).toFixed(1)},${H - pad.b}Z`, style: `fill:url(#${id})` }));
      }
      root.append(svg("path", { d, class: "line" + (s.dash ? "" : " glow"), style: `stroke:${s.color};color:${s.color}`, "stroke-dasharray": s.dash || "" }));
    }
    for (const s of series) s.xs = Int32Array.from(s.points, (p) => p[0]);
    const hover = svg("line", { y1: pad.t, y2: H - pad.b, class: "hover", visibility: "hidden" });
    root.append(hover);
    const dots = series.map((s) => { const c = svg("circle", { r: 4.5, class: "hover-dot", visibility: "hidden", style: `fill:${s.color}` }); root.append(c); return c; });
    container.append(root);
    const tip = h("div", { class: "tip", hidden: true });
    container.append(tip);
    if (series.length > 1) {
      container.append(h("div", { class: "legend" }, series.map((s) => h("span", {}, h("i", { style: `background:${s.color}` }), s.label))));
    }

    const move = (ev) => {
      const rect = root.getBoundingClientRect();
      const px = ((ev.touches ? ev.touches[0].clientX : ev.clientX) - rect.left) * (W / rect.width);
      const day = x0 + ((px - pad.l) / (W - pad.l - pad.r)) * (x1 - x0);
      if (day < x0 || day > x1) { hover.setAttribute("visibility", "hidden"); tip.hidden = true; return; }
      const rows = series.map((s) => {
        const i = Math.min(s.points.length - 1, lowerBound(s.xs, day));
        return s.points[i] ? [s, s.points[i]] : null;
      }).filter(Boolean);
      if (!rows.length) return;
      const at = rows[0][1][0];
      hover.setAttribute("x1", X(at)); hover.setAttribute("x2", X(at)); hover.setAttribute("visibility", "visible");
      series.forEach((s, k) => {
        const row = rows.find((r) => r[0] === s);
        if (!row) { dots[k].setAttribute("visibility", "hidden"); return; }
        dots[k].setAttribute("cx", X(row[1][0])); dots[k].setAttribute("cy", Y(row[1][1])); dots[k].setAttribute("visibility", "visible");
      });
      tip.replaceChildren(h("div", { class: "muted" }, fmtDay(at)),
        ...rows.map(([s, p]) => h("div", {}, series.length > 1 ? h("span", { style: `color:${s.color}` }, "● ") : null,
          (series.length > 1 ? s.label + ": " : "") + tipFmt(p[1], s, p))));
      tip.hidden = false;
      const left = (X(at) / W) * rect.width;
      tip.style.left = Math.min(Math.max(0, left + 12), rect.width - tip.offsetWidth) + "px";
      tip.style.top = "8px";
    };
    root.addEventListener("mousemove", move);
    root.addEventListener("touchmove", move, { passive: true });
    root.addEventListener("mouseleave", () => { hover.setAttribute("visibility", "hidden"); dots.forEach((c) => c.setAttribute("visibility", "hidden")); tip.hidden = true; });
  }

  const RANGES = [["1Y", 1], ["3Y", 3], ["5Y", 5], ["10Y", 10], ["Max", null]];
  function rangeButtons(container, initial, onPick) {
    container.replaceChildren(...RANGES.map(([label, years]) => h("button", {
      type: "button", "aria-pressed": String(label === initial),
      onclick: (e) => { $$("button", container).forEach((b) => b.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); onPick(years); },
    }, label)));
  }
  const yearsAgo = (day, years) => { const d = dayToDate(day); d.setUTCFullYear(d.getUTCFullYear() - years); return d.getTime() / DAY; };

  // ------------------------------------------------------------------ search
  function search(list, query, limit = 12) {
    const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return [];
    const out = [];
    for (const f of list) {
      if (!terms.every((t) => f.hay.includes(t))) continue;
      let score = 0;
      if (f.plan === "Direct") score += 2; else if (!f.plan) score += 1;
      if (f.name.toLowerCase().startsWith(terms[0])) score += 3;
      score -= f.name.length / 200;
      out.push([score, f]);
    }
    return out.sort((a, b) => b[0] - a[0]).slice(0, limit).map((x) => x[1]);
  }

  function initSearch(box, onPick) {
    const input = $("input", box), results = $(".results", box);
    let items = [], active = -1;
    const render = () => {
      results.replaceChildren(...items.map((f, i) => h("li", {
        role: "option", "aria-selected": String(i === active),
        onmousedown: (e) => { e.preventDefault(); choose(i); },
      }, h("div", {}, f.name), h("div", { class: "meta" }, `${f.category} · 1Y ${pct(f.r1)} · 5Y ${pct(f.r5)}`))));
    };
    const choose = (i) => { if (items[i]) { onPick(items[i]); input.value = ""; items = []; render(); } };
    input.addEventListener("input", async () => {
      const { list } = await loadFunds();
      items = search(list, input.value); active = items.length ? 0 : -1; render();
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { active = Math.min(items.length - 1, active + 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(0, active - 1); render(); e.preventDefault(); }
      else if (e.key === "Enter") { choose(active); e.preventDefault(); }
      else if (e.key === "Escape") { items = []; render(); }
    });
    input.addEventListener("blur", () => setTimeout(() => { items = []; render(); }, 150));
    input.addEventListener("focus", () => loadFunds());
  }

  const fundUrl = (f) => `${BASE}fund/${f.slug}/`;

  // ------------------------------------------------------------------ fund page widgets
  async function initFundChart(el) {
    const s = await loadNav(+el.dataset.code);
    const last = s.days[s.days.length - 1];
    const draw = (years) => {
      const from = years ? yearsAgo(last, years) : s.days[0];
      const i0 = lowerBound(s.days, from);
      const points = [];
      for (let i = i0; i < s.days.length; i++) points.push([s.days[i], s.navs[i]]);
      const base = points[0]?.[1];
      lineChart(el, [{ label: "NAV", color: COLORS[0], points, fill: true }], {
        fmt: (v) => "₹" + (v >= 1000 ? v.toFixed(0) : v.toFixed(v >= 100 ? 1 : 2)),
        tipFmt: (v) => `₹${v.toFixed(4)} (${pct(v / base - 1, true)})`,
      });
    };
    const ranges = $(".js-ranges");
    if (ranges) rangeButtons(ranges, "5Y", draw);
    draw(5);
    let t; addEventListener("resize", () => { clearTimeout(t); t = setTimeout(() => draw(currentYears(ranges)), 150); });
  }
  const currentYears = (ranges) => {
    const b = ranges && $$("button", ranges).find((x) => x.getAttribute("aria-pressed") === "true");
    return b ? RANGES.find((r) => r[0] === b.textContent)[1] : 5;
  };

  function numberField(label, value, attrs = {}) {
    const input = h("input", { type: "number", inputmode: "numeric", value, class: "form-control", ...attrs });
    return [h("div", { class: "field" }, h("label", { class: "form-label w-100" }, label, input)), input];
  }
  function dateField(label, value, min, max) {
    const input = h("input", { type: "month", value: value.slice(0, 7), min: min.slice(0, 7), max: max.slice(0, 7), class: "form-control" });
    return [h("div", { class: "field" }, h("label", { class: "form-label w-100" }, label, input)), input];
  }
  const stat = (label, value, cls = "") => h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "value " + cls }, value));
  const monthToDay = (v) => isoToDay(v + "-01");

  async function initSip(el) {
    const s = await loadNav(+el.dataset.code);
    const first = s.days[0], last = s.days[s.days.length - 1];
    const defStart = Math.max(first, yearsAgo(last, 5));
    let lump = false;
    const seg = h("div", { class: "seg", role: "group" },
      ["Monthly SIP", "One-time"].map((label, i) => h("button", {
        type: "button", "aria-pressed": String(i === 0),
        onclick: (e) => { lump = i === 1; $$("button", seg).forEach((b) => b.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); amtLabel.firstChild.textContent = lump ? "Amount (₹)" : "Monthly amount (₹)"; run(); },
      }, label)));
    const [amtField, amt] = numberField("Monthly amount (₹)", 10000, { min: 100, step: 500 });
    const amtLabel = $("label", amtField);
    const [startField, start] = dateField("Start month", dayToIso(defStart), dayToIso(first), dayToIso(last));
    const out = h("div"), chart = h("div", { class: "chart" });
    el.replaceChildren(seg, h("div", { class: "form" }, amtField, startField), out, chart);
    function run() {
      const a = +amt.value, sd = start.value ? Math.max(first, monthToDay(start.value)) : defStart;
      if (!(a > 0)) return;
      const r = simulate(s, a, sd, { lumpSum: lump });
      const gain = r.value - r.invested;
      out.replaceChildren(h("div", { class: "stats" },
        stat("Invested", inr(r.invested)),
        stat("Worth today", inr(r.value)),
        stat("Gain", inr(gain), gain >= 0 ? "good" : "bad"),
        r.span >= 365
          ? stat("Return a year (XIRR)", pct(r.xirr), (r.xirr ?? 0) >= 0 ? "good" : "bad")
          : stat("Total return", pct(r.invested ? gain / r.invested : null), gain >= 0 ? "good" : "bad")),
        h("p", { class: "muted small" }, lump
          ? `One-time investment on ${fmtDay(sd)}, valued on ${fmtDay(r.endDay)}.`
          : `${r.installments} monthly instalments from ${fmtDay(sd)} to ${fmtDay(r.endDay)}. Each buys at the first NAV on or after the SIP date.`));
      lineChart(chart, [
        { label: "Value", color: COLORS[0], fill: true, points: r.path.map((p) => [p[0], p[1]]) },
        { label: "Invested", color: "var(--muted)", dash: "4 4", points: r.path.map((p) => [p[0], p[2]]) },
      ], { fmt: shortInr, tipFmt: (v) => inr(v) });
    }
    amt.addEventListener("input", run); start.addEventListener("change", run);
    run();
  }

  async function initDirectVsRegular(el) {
    const [d, r, { byCode }] = await Promise.all([loadNav(+el.dataset.direct), loadNav(+el.dataset.regular), loadFunds()]);
    const first = Math.max(d.days[0], r.days[0]), last = Math.min(d.days[d.days.length - 1], r.days[r.days.length - 1]);
    const maxYears = Math.floor((last - first) / 365.25);
    if (maxYears < 1) { el.replaceChildren(); return; }
    const [amtField, amt] = numberField("Monthly SIP (₹)", 10000, { min: 100, step: 500 });
    const [yrField, yrs] = numberField("Years", Math.min(10, maxYears), { min: 1, max: maxYears });
    const out = h("div");
    el.replaceChildren(h("div", { class: "form" }, amtField, yrField), out);
    const run = () => {
      const a = +amt.value, y = Math.min(maxYears, Math.max(1, +yrs.value || 1));
      if (!(a > 0)) return;
      const start = Math.max(first, yearsAgo(last, y));
      const rd = simulate(d, a, start, { endDay: last }), rr = simulate(r, a, start, { endDay: last });
      const lost = rd.value - rr.value;
      const name = byCode.get(+el.dataset.direct)?.name.replace(/ - Direct Growth$/, "") ?? "this fund";
      const text = `A ${inr(a)}/month SIP in ${name} for the last ${y} years: direct plan ${inr(rd.value)}, regular plan ${inr(rr.value)}. The regular plan cost ${inr(lost)}.`;
      out.replaceChildren(
        h("div", { class: "stats" },
          stat("Direct plan", inr(rd.value)), stat("Regular plan", inr(rr.value)),
          stat("Cost of regular", inr(lost), lost > 0 ? "bad" : "good"),
          stat("Invested", inr(rd.invested))),
        h("p", { class: "callout" }, lost > 0
          ? h("span", {}, "Choosing the regular plan would have cost you ", h("strong", {}, inr(lost)), ` over ${y} years.`)
          : "Over this period the regular plan did not cost more."),
        shareButton(text));
    };
    amt.addEventListener("input", run); yrs.addEventListener("input", run);
    run();
  }

  function shareButton(text) {
    const btn = h("button", { class: "btn btn-grad share", type: "button" }, "Share this result");
    btn.addEventListener("click", async () => {
      const data = { title: document.title, text, url: location.href.split("#")[0] + "#direct-vs-regular" };
      try {
        if (navigator.share) await navigator.share(data);
        else { await navigator.clipboard.writeText(`${text} ${data.url}`); btn.textContent = "Copied to clipboard"; }
      } catch { /* user closed the share sheet */ }
    });
    return btn;
  }

  // ------------------------------------------------------------------ compare page
  async function initCompare(el) {
    const { byCode } = await loadFunds();
    const params = new URLSearchParams(location.search);
    let codes = (params.get("f") || "").split(",").map(Number).filter((c) => byCode.has(c)).slice(0, 4);
    let years = 5, monthly = 10000;
    const chips = h("div", { class: "chips" }), ranges = h("div", { class: "ranges" }), chart = h("div", { class: "chart" });
    const [amtField, amt] = numberField("Monthly SIP for the table (₹)", monthly, { min: 100, step: 500 });
    const table = h("div", { class: "table-wrap" });
    el.replaceChildren(chips, h("section", { class: "card" }, h("div", { class: "chart-head" }, h("h2", {}, "Growth of ₹100"), ranges), chart),
      h("section", { class: "card" }, h("h2", {}, "Returns and SIP results"), h("div", { class: "form" }, amtField), table));
    rangeButtons(ranges, "5Y", (y) => { years = y; draw(); });
    amt.addEventListener("input", () => { monthly = +amt.value; draw(); });
    initSearch($(".js-search"), (f) => { if (!codes.includes(f.code) && codes.length < 4) { codes.push(f.code); sync(); } });

    function sync() {
      const url = new URL(location.href);
      if (codes.length) url.searchParams.set("f", codes.join(",")); else url.searchParams.delete("f");
      history.replaceState(null, "", url);
      chips.replaceChildren(...codes.map((c, i) => h("span", { class: "chip" }, h("i", { style: `background:${COLORS[i]}` }),
        h("a", { href: fundUrl(byCode.get(c)) }, byCode.get(c).name),
        h("button", { type: "button", "aria-label": "Remove", onclick: () => { codes = codes.filter((x) => x !== c); sync(); } }, "×"))));
      draw();
    }

    async function draw() {
      if (!codes.length) { chart.replaceChildren(h("p", { class: "muted" }, "Search above to add funds.")); table.replaceChildren(); return; }
      const all = await Promise.all(codes.map(loadNav));
      const last = Math.min(...all.map((s) => s.days[s.days.length - 1]));
      const common = Math.max(...all.map((s) => s.days[0]));
      const from = years ? Math.max(common, yearsAgo(last, years)) : common;
      const series = all.map((s, i) => {
        const i0 = lowerBound(s.days, from), base = s.navs[i0], pts = [];
        for (let j = i0; j < s.days.length && s.days[j] <= last; j++) pts.push([s.days[j], (100 * s.navs[j]) / base]);
        return { label: byCode.get(codes[i]).name, color: COLORS[i], points: pts };
      });
      lineChart(chart, series, { fmt: (v) => "₹" + v.toFixed(0), tipFmt: (v) => "₹" + v.toFixed(1) });
      const sipYears = years ?? Math.floor((last - common) / 365.25);
      const sipStart = Math.max(common, yearsAgo(last, Math.max(1, sipYears)));
      const head = h("tr", {}, h("th", {}, "Fund"), ...["1Y", "3Y", "5Y", "10Y"].map((t) => h("th", { class: "num" }, t)),
        h("th", { class: "num" }, `SIP since ${fmtDay(sipStart, { month: "short", year: "numeric" })}`), h("th", { class: "num" }, "SIP XIRR"));
      const rows = codes.map((c, i) => {
        const f = byCode.get(c), r = simulate(all[i], monthly, sipStart, { endDay: last });
        return h("tr", {}, h("td", {}, h("span", { style: `color:${COLORS[i]}` }, "● "), h("a", { href: fundUrl(f) }, f.name)),
          ...[f.r1, f.r3, f.r5, f.r10].map((x) => h("td", { class: "num" }, pct(x))),
          h("td", { class: "num" }, inr(r.value)), h("td", { class: "num" }, r.span >= 365 ? pct(r.xirr) : "–"));
      });
      table.replaceChildren(h("table", { class: "table table-hover align-middle mb-0" }, h("thead", {}, head), h("tbody", {}, rows)));
    }
    sync();
  }

  // ------------------------------------------------------------------ category page
  function initSortable(table) {
    const ths = $$("thead th", table);
    const parse = (td) => { const t = td.textContent.replace(/[₹,%\s]/g, ""); const n = parseFloat(t); return isNaN(n) ? (t === "–" ? -Infinity : t.toLowerCase()) : n; };
    ths.forEach((th, col) => th.addEventListener("click", () => {
      const asc = th.getAttribute("aria-sort") === "descending";
      ths.forEach((x) => x.removeAttribute("aria-sort"));
      th.setAttribute("aria-sort", asc ? "ascending" : "descending");
      const body = $("tbody", table);
      const rows = $$("tr", body).sort((a, b) => {
        const x = parse(a.cells[col]), y = parse(b.cells[col]);
        const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
        return asc ? c : -c;
      });
      body.append(...rows);
    }));
  }
  function initFilter(input) {
    const rows = $$(".js-sortable tbody tr");
    input.addEventListener("input", () => {
      const q = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      for (const r of rows) {
        const name = (r.querySelector("a")?.closest("td") ?? r.cells[0]).textContent.toLowerCase();  // fund name + fund house
        r.hidden = !q.every((t) => name.includes(t));
      }
    });
  }

  // "/" focuses the search box, as on most modern sites.
  addEventListener("keydown", (e) => {
    const input = $(".js-search input");
    if (e.key === "/" && input && !/^(INPUT|TEXTAREA)$/.test(document.activeElement?.tagName)) { e.preventDefault(); input.focus(); }
  });

  // ------------------------------------------------------------------ Kundli AI chat
  // Talks to the assistant Worker (agent/) when the build sets PAGE.agent. The chat lives in sessionStorage only.
  const CHAT_KEY = "fk-chat";
  const SUGGEST = {
    fund: ["Explain this fund's returns", "Direct vs regular for this fund?", "₹10,000 SIP for 5 years here?"],
    any: ["Best 5-year small cap returns?", "What is XIRR?", "SIP or lump sum: which did better?"],
  };

  /** Tiny, safe markdown: escape everything, then allow **bold**, [links](https://...|/path), lists, paragraphs. */
  function renderMd(text) {
    const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
    const inline = (s) => esc(s)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\[([^\]]+)\]\((https:\/\/[^\s)"]+|\/[^\s)"]*)\)/g, (m, label, href) => {
        const local = href.startsWith("/") || href.startsWith(location.origin);
        return `<a href="${href}"${local ? "" : ' target="_blank" rel="noopener nofollow"'}>${label}</a>`;
      });
    const out = [];
    let list = null;
    for (const line of text.split("\n")) {
      const item = /^\s*(?:[-*•]|\d+[.)])\s+(.*)$/.exec(line);
      if (item) { (list ??= []).push(`<li>${inline(item[1])}</li>`); continue; }
      if (list) { out.push(`<ul>${list.join("")}</ul>`); list = null; }
      if (line.trim()) out.push(`<p>${inline(line)}</p>`);
    }
    if (list) out.push(`<ul>${list.join("")}</ul>`);
    return out.join("");
  }

  function initChat() {
    let history = [];
    try { history = JSON.parse(sessionStorage.getItem(CHAT_KEY) || "[]"); } catch { history = []; }
    const context = PAGE.page === "fund" ? { code: PAGE.code, name: PAGE.name } : null;
    const save = () => sessionStorage.setItem(CHAT_KEY, JSON.stringify(history));

    const log = h("div", { class: "chat-log", "aria-live": "polite" });
    const input = h("textarea", { class: "form-control", rows: "1", maxlength: "1500", placeholder: "Ask about any mutual fund…", "aria-label": "Message" });
    const send = h("button", { class: "btn btn-grad", type: "submit", "aria-label": "Send" }, "↑");
    const chips = h("div", { class: "chat-chips" });
    const form = h("form", { class: "chat-form" }, input, send);
    const reset = h("button", { class: "chat-x", type: "button", title: "New chat", "aria-label": "New chat" }, "↺");
    const close = h("button", { class: "chat-x", type: "button", title: "Close", "aria-label": "Close chat" }, "×");
    const panel = h("section", { class: "chat-panel", role: "dialog", "aria-label": "Kundli AI", hidden: true },
      h("header", {}, h("div", {}, h("strong", {}, "Kundli AI"), h("span", { class: "chat-beta" }, "beta")), h("div", {}, reset, close)),
      log, chips, form,
      h("p", { class: "chat-note" }, "AI answers from AMFI data. Can be wrong; not investment advice."));
    const fab = h("button", { class: "chat-fab", type: "button", "aria-label": "Ask Kundli AI" }, h("span", {}, "✦"), " Ask AI");
    document.body.append(fab, panel);

    const bubble = (role, text) => {
      const el = h("div", { class: `msg msg-${role}` });
      if (role === "assistant") el.innerHTML = renderMd(text); else el.textContent = text;
      log.append(el);
      log.scrollTop = log.scrollHeight;
      return el;
    };
    const drawChips = () => {
      chips.replaceChildren(...(history.length ? [] : (context ? SUGGEST.fund : SUGGEST.any).map((q) =>
        h("button", { class: "chip", type: "button", onclick: () => ask(q) }, q))));
    };
    const draw = () => {
      log.replaceChildren();
      bubble("assistant", context
        ? `Hi! Ask me anything about **${context.name}** or any other mutual fund. I use Fund Kundli's AMFI data.`
        : "Hi! I can look up any Indian mutual fund's returns, rank funds in a category, run SIP numbers and explain the jargon.");
      history.forEach((m) => bubble(m.role, m.content));
      drawChips();
    };

    let busy = false;
    async function ask(text) {
      text = text.trim();
      if (!text || busy) return;
      busy = true; send.disabled = true;
      history.push({ role: "user", content: text });
      save(); drawChips(); bubble("user", text);
      input.value = ""; input.style.height = "";
      const wait = bubble("assistant", "");
      wait.classList.add("msg-wait");
      wait.replaceChildren(h("span"), h("span"), h("span"));
      try {
        const r = await fetch(PAGE.agent, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ messages: history, context }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.reply) throw new Error(j.error || "The assistant is unavailable right now.");
        history.push({ role: "assistant", content: j.reply });
        save();
        wait.classList.remove("msg-wait");
        wait.innerHTML = renderMd(j.reply);
      } catch (e) {
        history.pop(); save();             // let the user retry the same question
        wait.className = "msg msg-error";
        wait.textContent = e instanceof TypeError ? "Couldn't reach the assistant. Check your connection." : e.message;
        input.value = text;
      } finally {
        busy = false; send.disabled = false;
        log.scrollTop = log.scrollHeight;
        input.focus();
      }
    }

    const toggle = (open) => {
      panel.hidden = !open; fab.hidden = open;
      if (open) { if (!log.childElementCount) draw(); input.focus(); }
    };
    fab.addEventListener("click", () => toggle(true));
    close.addEventListener("click", () => toggle(false));
    reset.addEventListener("click", () => { history = []; save(); draw(); input.focus(); });
    form.addEventListener("submit", (e) => { e.preventDefault(); ask(input.value); });
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(input.value); } });
    input.addEventListener("input", () => { input.style.height = ""; input.style.height = Math.min(input.scrollHeight, 120) + "px"; });
    panel.addEventListener("keydown", (e) => { if (e.key === "Escape") toggle(false); });
  }

  // ------------------------------------------------------------------ boot
  if (PAGE.agent) initChat();
  const guard = (fn) => (el) => fn(el).catch((e) => { el.replaceChildren(h("p", { class: "muted" }, "Could not load data: " + e.message)); console.error(e); });
  if (PAGE.page === "compare") guard(initCompare)($(".js-compare"));
  else $$(".js-search").forEach((box) => initSearch(box, (f) => { location.href = fundUrl(f); }));
  $$(".js-chart").forEach(guard(initFundChart));
  $$(".js-sip").forEach(guard(initSip));
  $$(".js-dvr").forEach(guard(initDirectVsRegular));
  $$(".js-sortable").forEach(initSortable);
  $$(".js-filter").forEach(initFilter);
})();
