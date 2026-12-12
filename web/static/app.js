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

  // ------------------------------------------------------------------ motion helpers
  const REDUCE = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const NUM_RE = /\d[\d,]*(?:\.\d+)?/;
  const easeOut = (t) => 1 - Math.pow(1 - t, 3);

  /** Rolls the number inside `to` (e.g. "₹8,42,743", "13.0%") up from the number inside `from` (or 0). */
  function roll(el, to, from = null, ms = 700) {
    const b = to.match(NUM_RE);
    if (REDUCE || !b) { el.textContent = to; return; }
    const a = from && from.match(NUM_RE);
    const parse = (text, m) => parseFloat(m[0].replace(/,/g, "")) * (/[-−]/.test(text.slice(0, m.index)) ? -1 : 1);
    const x1 = parse(to, b), x0 = a ? parse(from, a) : 0;
    if (x0 === x1) { el.textContent = to; return; }
    const dec = (b[0].split(".")[1] || "").length, grouped = b[0].includes(",");
    const pre = to.slice(0, b.index).replace(/[-−]/, ""), post = to.slice(b.index + b[0].length);
    const fmt = (v) => (v < 0 ? "-" : "") + pre + (grouped
      ? Math.abs(v).toLocaleString("en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec })
      : Math.abs(v).toFixed(dec)) + post;
    const t0 = performance.now(), token = (el._roll = (el._roll || 0) + 1);
    const step = (now) => {
      if (el._roll !== token) return;                      // a newer roll took over
      const t = Math.min(1, (now - t0) / ms);
      el.textContent = t < 1 ? fmt(x0 + (x1 - x0) * easeOut(t)) : to;
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  /** Calls fn once el is at least partly on screen (immediately if IntersectionObserver is missing). */
  function whenVisible(el, fn) {
    if (!("IntersectionObserver" in window)) return fn();
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) { io.disconnect(); fn(); }
    }, { rootMargin: "0px 0px -10% 0px" });
    io.observe(el);
  }

  /** Replace a results block, rolling each stat value from its previous number and flashing the ones that changed. */
  function swapStats(out, ...kids) {
    const prev = new Map($$(".stat", out).map((s) => [$(".label", s).textContent, $(".value", s).textContent]));
    out.replaceChildren(...kids);
    for (const s of $$(".stat", out)) {
      const v = $(".value", s), label = $(".label", s).textContent, to = v.textContent, from = prev.get(label);
      if (from === to) continue;
      if (from) roll(v, to, from, 450); else whenVisible(v, () => roll(v, to, null, 900));
      if (from && !REDUCE) { s.classList.remove("bump"); void s.offsetWidth; s.classList.add("bump"); }
    }
  }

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
  /** Run the shooting-star draw: each line is drawn by its comet, which fades out and bursts at the end. */
  function shoot(root, lines, comets, dur = 1500) {
    const ease = (t) => t < .5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2;
    const L = new Map(lines.map((p) => [p, p.getTotalLength()]));
    for (const p of lines) { const l = L.get(p); p.style.strokeDasharray = `${l} ${l}`; p.style.strokeDashoffset = l; }
    for (const c of comets) for (const [t, len] of c.tails) t.style.strokeDasharray = `${len} ${L.get(c.p) * 2 + len}`;
    const t0 = performance.now();
    const step = (now) => {
      if (!root.isConnected) return;                 // redrawn (new range, resize) before the star landed
      const k = Math.min(1, (now - t0) / dur), e = ease(k);
      for (const p of lines) p.style.strokeDashoffset = L.get(p) * (1 - e);
      for (const c of comets) {
        const pos = L.get(c.p) * e, pt = c.p.getPointAtLength(pos);
        for (const el of [c.head, c.halo]) { el.setAttribute("cx", pt.x.toFixed(1)); el.setAttribute("cy", pt.y.toFixed(1)); }
        for (const [t, len] of c.tails) t.style.strokeDashoffset = len - pos;
        c.g.style.opacity = k < .9 ? 1 : (1 - k) / .1;
        // Stardust shed behind the head: tiny sparks that drift off and fade.
        if (k < .92 && now - (c.lastSpark || 0) > 28) {
          c.lastSpark = now;
          const a = Math.random() * Math.PI * 2, d = 6 + Math.random() * 14;
          const spark = svg("circle", { cx: pt.x.toFixed(1), cy: pt.y.toFixed(1), r: (.8 + Math.random() * 1.6).toFixed(1), class: "comet-spark",
            style: `${c.g.getAttribute("style")};--dx:${(Math.cos(a) * d).toFixed(1)}px;--dy:${(Math.sin(a) * d + 6).toFixed(1)}px` });
          root.append(spark);
          spark.addEventListener("animationend", () => spark.remove());
        }
      }
      if (k < 1) return requestAnimationFrame(step);
      for (const p of lines) { p.style.strokeDasharray = p.style.strokeDashoffset = ""; p.classList.remove("star-line"); }
      for (const c of comets) {
        const end = c.p.getPointAtLength(L.get(c.p));
        const burst = svg("circle", { cx: end.x.toFixed(1), cy: end.y.toFixed(1), r: 5, class: "comet-burst", style: c.g.getAttribute("style") });
        c.g.replaceWith(burst);
        burst.addEventListener("animationend", () => burst.remove());
      }
    };
    requestAnimationFrame(step);
  }

  function lineChart(container, series, { fmt = (v) => v.toFixed(2), tipFmt = fmt, quiet = false } = {}) {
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
    // Data goes in one group so it can be revealed left to right behind a scanning line.
    const plot = svg("g", { class: "plot" }), ends = [];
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
        plot.append(svg("path", { d: `${d}L${X(last[0]).toFixed(1)},${H - pad.b}L${X(first[0]).toFixed(1)},${H - pad.b}Z`, style: `fill:url(#${id})` }));
      }
      plot.append(svg("path", { d, class: "line" + (s.dash ? "" : " glow"), style: `stroke:${s.color};color:${s.color}`, "stroke-dasharray": s.dash || "" }));
      if (!s.dash) ends.push(svg("circle", { cx: X(last[0]), cy: Y(last[1]), r: 4, class: "endpoint", style: `fill:${s.color};color:${s.color}` }));
    }
    root.append(plot, ...ends);
    // Animate a fresh draw, but not every redraw while someone is typing into a calculator.
    const now = performance.now();
    if (!REDUCE && !quiet && now - (container._drawnAt || -1e9) > 600) {
      root.classList.add("anim", "wait");
      // Shooting star: a comet flies along each solid line, drawing it, then bursts on the latest value.
      const lines = $$("path.glow", plot);
      lines.forEach((p) => p.classList.add("star-line"));
      const comets = lines.slice(0, 3).map((p) => {
        const g = svg("g", { class: "comet", style: `color:${p.style.stroke}` });
        const tails = [[230, 9, ""], [110, 4.6, ""], [40, 2.6, "#fff"]].map(([len, w, col]) => {
          const t = svg("path", { d: p.getAttribute("d"), class: "comet-tail", style: `stroke-width:${w}px${col ? `;stroke:${col}` : ""}` });
          g.append(t); return [t, len];
        });
        const halo = svg("circle", { r: 15, class: "comet-halo" }), head = svg("circle", { r: 4.4, class: "comet-head" });
        g.append(halo, head);
        return { p, g, tails, halo, head };
      });
      root.append(...comets.map((c) => c.g));
      whenVisible(root, () => { root.classList.remove("wait"); shoot(root, lines, comets); });
    }
    container._drawnAt = now;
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
      // Pick on click. Cancelling pointerdown keeps focus in the input, so blur doesn't close the list first;
      // picking on pointerdown instead would hide the list mid-tap and let the click land on the page beneath.
      results.replaceChildren(...items.map((f, i) => h("li", {
        role: "option", "aria-selected": String(i === active), style: `--i:${i}`,
        onpointerdown: (e) => e.preventDefault(), onmousedown: (e) => e.preventDefault(),
        onclick: () => choose(i),
      }, h("div", {}, f.name), h("div", { class: "meta" }, `${f.category} · 1Y ${pct(f.r1)} · 5Y ${pct(f.r5)}`))));
    };
    const mark = () => $$("li", results).forEach((li, i) => {
      li.setAttribute("aria-selected", String(i === active));
      if (i === active) li.scrollIntoView({ block: "nearest" });
    });
    const choose = (i) => { if (items[i]) { onPick(items[i]); input.value = ""; items = []; render(); } };
    input.addEventListener("input", async () => {
      const { list } = await loadFunds();
      items = search(list, input.value); active = items.length ? 0 : -1; render();
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { active = Math.min(items.length - 1, active + 1); mark(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(0, active - 1); mark(); e.preventDefault(); }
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
    const draw = (years, quiet = false) => {
      const from = years ? yearsAgo(last, years) : s.days[0];
      const i0 = lowerBound(s.days, from);
      const points = [];
      for (let i = i0; i < s.days.length; i++) points.push([s.days[i], s.navs[i]]);
      const base = points[0]?.[1];
      lineChart(el, [{ label: "NAV", color: COLORS[0], points, fill: true }], {
        fmt: (v) => "₹" + (v >= 1000 ? v.toFixed(0) : v.toFixed(v >= 100 ? 1 : 2)),
        tipFmt: (v) => `₹${v.toFixed(4)} (${pct(v / base - 1, true)})`, quiet,
      });
    };
    const ranges = $(".js-ranges");
    if (ranges) rangeButtons(ranges, "5Y", draw);
    draw(5);
    let t; addEventListener("resize", () => { clearTimeout(t); t = setTimeout(() => draw(currentYears(ranges), true), 150); });
  }
  const currentYears = (ranges) => {
    const b = ranges && $$("button", ranges).find((x) => x.getAttribute("aria-pressed") === "true");
    return b ? RANGES.find((r) => r[0] === b.textContent)[1] : 5;
  };

  function numberField(label, value, attrs = {}) {
    const input = h("input", { type: "number", inputmode: "numeric", value, class: "form-control", ...attrs });
    return [h("div", { class: "field" }, h("label", { class: "form-label w-100" }, label, input)), input];
  }
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  /** Month + year dropdowns. <input type="month"> is a plain text box in desktop Safari and Firefox, so it isn't used.
   *  Returns [field, picker]; picker.value is "YYYY-MM" and picker.selects are the two <select>s. */
  function monthField(label, value, min, max) {
    const [vy, vm] = value.split("-").map(Number), y0 = +min.slice(0, 4), y1 = +max.slice(0, 4);
    const month = h("select", { class: "form-select", "aria-label": `${label}: month` },
      MONTHS.map((m, i) => h("option", { value: i + 1, selected: i + 1 === vm }, m)));
    const year = h("select", { class: "form-select", "aria-label": `${label}: year` },
      Array.from({ length: y1 - y0 + 1 }, (_, k) => y1 - k).map((y) => h("option", { value: y, selected: y === vy }, String(y))));
    const field = h("div", { class: "field" }, h("span", { class: "form-label d-block" }, label), h("div", { class: "month-pick" }, month, year));
    return [field, { get value() { return `${year.value}-${String(month.value).padStart(2, "0")}`; }, selects: [month, year] }];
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
    const [startField, start] = monthField("Start month", dayToIso(defStart), dayToIso(first), dayToIso(last));
    const out = h("div"), chart = h("div", { class: "chart" });
    el.replaceChildren(seg, h("div", { class: "form" }, amtField, startField), out, chart);
    function run(quiet = false) {
      const a = +amt.value;
      if (!(a > 0)) return;
      const sd = Math.max(first, monthToDay(start.value));
      if (!(sd < last)) {
        swapStats(out, h("p", { class: "muted" }, `Pick a start month before ${fmtDay(last, { month: "short", year: "numeric" })}.`));
        chart.replaceChildren();
        return;
      }
      const r = simulate(s, a, sd, { lumpSum: lump });
      const gain = r.value - r.invested;
      swapStats(out, h("div", { class: "stats" },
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
      ], { fmt: shortInr, tipFmt: (v) => inr(v), quiet });
    }
    amt.addEventListener("input", () => run(true));
    start.selects.forEach((sel) => sel.addEventListener("change", () => run()));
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
      swapStats(out,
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
  // One-click starting points for an empty compare page: exact scheme names (Direct plan). A preset whose
  // schemes can't all be found (renamed or merged) shows whatever is left, and is hidden below two.
  const PRESETS = [
    ["Flexi cap giants", ["Parag Parikh Flexi Cap Fund", "HDFC Flexi Cap Fund", "Kotak Flexi Cap Fund"]],
    ["Small cap leaders", ["Nippon India Small Cap Fund", "SBI Small Cap Fund", "Axis Small Cap Fund"]],
    ["Index vs active: large cap", ["UTI Nifty 50 Index Fund", "ICICI Prudential Large Cap Fund (erstwhile Bluechip Fund)", "SBI Large Cap Fund"]],
    ["Index vs active: mid cap", ["Kotak Nifty Midcap 150 Index Fund", "HDFC Mid Cap Fund"]],
  ];

  async function initCompare(el) {
    const { byCode, list } = await loadFunds();
    const params = new URLSearchParams(location.search);
    let codes = (params.get("f") || "").split(",").map(Number).filter((c) => byCode.has(c)).slice(0, 4);
    let years = 5, monthly = 10000;
    const chips = h("div", { class: "chips" }), ranges = h("div", { class: "ranges" }), chart = h("div", { class: "chart" });
    const [amtField, amt] = numberField("Monthly SIP for the table (₹)", monthly, { min: 100, step: 500 });
    const table = h("div", { class: "table-wrap" });
    const presets = h("div", { class: "presets" });
    const chartCard = h("section", { class: "card" }, h("div", { class: "chart-head" }, h("h2", {}, "Growth of ₹100"), ranges), chart);
    const tableCard = h("section", { class: "card" }, h("h2", {}, "Returns and SIP results"), h("div", { class: "form" }, amtField), table);
    el.replaceChildren(chips, presets, chartCard, tableCard);
    rangeButtons(ranges, "5Y", (y) => { years = y; draw(); });
    amt.addEventListener("input", () => { monthly = +amt.value; draw(true); });
    const searchBox = $(".js-search");
    const note = h("p", { class: "muted small mt-2 mb-0", "aria-live": "polite" });
    searchBox.append(note);
    initSearch(searchBox, (f) => {
      if (codes.includes(f.code)) { note.textContent = `${f.name} is already in the comparison.`; return; }
      if (codes.length >= 4) { note.textContent = "You can compare up to four funds. Remove one to add another."; return; }
      note.textContent = "";
      codes.push(f.code); sync(f.code);
    });

    // Presets: resolve each query to its best Direct-plan match.
    const byName = new Map(list.map((f) => [f.name, f.code]));
    const resolve = (names) => names.map((n) => byName.get(`${n} - Direct Growth`)).filter(Boolean);
    presets.append(h("div", { class: "presets-head" }, h("span", { class: "eyebrow" }, "Try a matchup")),
      h("div", { class: "presets-grid" }, PRESETS.map(([title, qs]) => {
        const picks = resolve(qs);
        if (picks.length < 2) return null;
        return h("button", { type: "button", class: "preset", onclick: () => { codes = picks.slice(0, 4); sync(...codes); } },
          h("strong", {}, title), h("span", {}, picks.map((c) => byCode.get(c).name.replace(/ - Direct.*$/, "").replace(/ \(erstwhile.*\)/, "").replace(/ Fund$/, "")).join(" vs ")));
      })));

    function sync(...added) {
      const url = new URL(location.href);
      if (codes.length) url.searchParams.set("f", codes.join(",")); else url.searchParams.delete("f");
      history.replaceState(null, "", url);
      chips.replaceChildren(...codes.map((c, i) => h("span", { class: "chip" + (added.includes(c) ? " pop" : "") }, h("i", { style: `background:${COLORS[i]}` }),
        h("a", { href: fundUrl(byCode.get(c)) }, byCode.get(c).name),
        h("button", { type: "button", "aria-label": "Remove", onclick: () => { codes = codes.filter((x) => x !== c); sync(); } }, "×"))));
      const empty = !codes.length;
      presets.hidden = !empty; chartCard.hidden = empty; tableCard.hidden = empty;
      draw();
    }

    async function draw(quiet = false) {
      if (!codes.length) { chart.replaceChildren(); table.replaceChildren(); return; }
      const all = await Promise.all(codes.map(loadNav));
      const last = Math.min(...all.map((s) => s.days[s.days.length - 1]));
      const common = Math.max(...all.map((s) => s.days[0]));
      const from = years ? Math.max(common, yearsAgo(last, years)) : common;
      const series = all.map((s, i) => {
        const i0 = lowerBound(s.days, from), base = s.navs[i0], pts = [];
        for (let j = i0; j < s.days.length && s.days[j] <= last; j++) pts.push([s.days[j], (100 * s.navs[j]) / base]);
        return { label: byCode.get(codes[i]).name, color: COLORS[i], points: pts };
      });
      lineChart(chart, series, { fmt: (v) => "₹" + v.toFixed(0), tipFmt: (v) => "₹" + v.toFixed(1), quiet });
      const sipYears = years ?? Math.floor((last - common) / 365.25);
      const sipStart = Math.max(common, yearsAgo(last, Math.max(1, sipYears)));
      const head = h("tr", {}, h("th", {}, "Fund"), ...["1Y", "3Y", "5Y", "10Y", "Expense ratio"].map((t) => h("th", { class: "num" }, t)),
        h("th", { class: "num" }, `SIP since ${fmtDay(sipStart, { month: "short", year: "numeric" })}`), h("th", { class: "num" }, "SIP XIRR"));
      const rows = codes.map((c, i) => {
        const f = byCode.get(c), r = simulate(all[i], monthly, sipStart, { endDay: last });
        return h("tr", { style: `--i:${i}` }, h("td", {}, h("span", { style: `color:${COLORS[i]}` }, "● "), h("a", { href: fundUrl(f) }, f.name)),
          ...[f.r1, f.r3, f.r5, f.r10].map((x) => h("td", { class: "num" }, pct(x))),
          h("td", { class: "num" }, f.ter == null ? "–" : (f.ter * 100).toFixed(2) + "%"),
          h("td", { class: "num" }, inr(r.value)), h("td", { class: "num" }, r.span >= 365 ? pct(r.xirr) : "–"));
      });
      const prev = new Map($$("tbody td.num", table).map((td, k) => [k, td.textContent]));
      table.replaceChildren(h("table", { class: "table table-hover align-middle mb-0" + (quiet ? "" : " rows-in") }, h("thead", {}, head), h("tbody", {}, rows)));
      if (quiet) $$("tbody td.num", table).forEach((td, k) => { if (prev.get(k) !== td.textContent) roll(td, td.textContent, prev.get(k), 400); });
    }
    sync();
  }

  // ------------------------------------------------------------------ head-to-head pages
  // Growth of ₹100 in two funds from the same start date; the rest of the page is pre-rendered.
  async function initVs(el) {
    const codes = el.dataset.codes.split(",").map(Number), names = el.dataset.names.split("|");
    const ranges = h("div", { class: "ranges" }), chart = h("div", { class: "chart" });
    el.replaceChildren(h("div", { class: "chart-head" }, h("h2", {}, "Growth of ₹100"), ranges), chart);
    const all = await Promise.all(codes.map(loadNav));
    let years = 5;
    const draw = (quiet = false) => {
      const last = Math.min(...all.map((s) => s.days[s.days.length - 1]));
      const common = Math.max(...all.map((s) => s.days[0]));
      const from = years ? Math.max(common, yearsAgo(last, years)) : common;
      const series = all.map((s, i) => {
        const i0 = lowerBound(s.days, from), base = s.navs[i0], pts = [];
        for (let j = i0; j < s.days.length && s.days[j] <= last; j++) pts.push([s.days[j], (100 * s.navs[j]) / base]);
        return { label: names[i], color: COLORS[i], points: pts };
      });
      lineChart(chart, series, { fmt: (v) => "₹" + v.toFixed(0), tipFmt: (v) => "₹" + v.toFixed(1), quiet });
    };
    rangeButtons(ranges, "5Y", (y) => { years = y; draw(true); });
    draw();
  }

  // ------------------------------------------------------------------ newsletter sign-up
  // Posts to the Brevo form with isAjax=1 (without it Brevo drops the sign-up). Brevo then emails a confirmation
  // link (double opt-in). If the request is blocked, fall back to a normal form post in a new tab.
  function initSubscribe(form) {
    const msg = $(".subscribe-msg", form), btn = $("button", form), email = $("input[type=email]", form);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value.trim())) { msg.textContent = "Enter a valid email address."; email.focus(); return; }
      if ($(".hp", form).value) return;                  // bots fill the hidden field
      btn.disabled = true; msg.textContent = "Subscribing…";
      try {
        const r = await fetch(form.action + (form.action.includes("?") ? "&" : "?") + "isAjax=1", {
          method: "POST", body: new URLSearchParams(new FormData(form)),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || j.success === false) throw new Error(j.message || "failed");
        form.classList.add("done");
        msg.textContent = "Almost done: check your inbox and click the link to confirm.";
        email.value = "";
      } catch (err) {
        if (err instanceof TypeError) { form.target = "_blank"; form.submit(); msg.textContent = "Finish signing up in the new tab."; }
        else msg.textContent = "That didn't work. Check the address and try again.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  // ------------------------------------------------------------------ calculator pages
  // Fixed-rate projections. Mirrors pipeline/calculators.py (which renders the default result); keep the two in step.
  const monthlyRate = (r) => Math.pow(1 + r, 1 / 12) - 1;
  const duration = (months) => {
    const y = Math.floor(months / 12), m = months % 12;
    return [y ? `${y} yr` : "", m ? `${m} mo` : ""].filter(Boolean).join(" ") || "0 mo";
  };
  /** Monthly SIP path: [[month, value, invested], ...]; instalment rises by stepUp every 12 months. */
  function projectSip(amount, rate, years, stepUp = 0) {
    const i = monthlyRate(rate), path = [[0, 0, 0]];
    let value = 0, invested = 0;
    for (let k = 0; k < years * 12; k++) {
      const p = amount * Math.pow(1 + stepUp, Math.floor(k / 12));
      value = (value + p) * (1 + i); invested += p;
      path.push([k + 1, value, invested]);
    }
    return { value, invested, path };
  }
  function annuityFactor(rate, years) {
    const i = monthlyRate(rate), n = years * 12;
    return i === 0 ? n : ((Math.pow(1 + i, n) - 1) / i) * (1 + i);
  }

  // Each calculator: its inputs [key, label, attrs] and a run() that returns stats, chart lines and a note.
  const CALCS = {
    sip: {
      fields: [["amount", "Monthly SIP (₹)", { min: 100, step: 500 }], ["rate", "Expected return a year (%)", { min: 0, max: 50, step: 0.5 }], ["years", "Years", { min: 1, max: 50 }]],
      run({ amount, rate, years }) {
        const r = projectSip(amount, rate, years);
        return {
          stats: [["Invested", inr(r.invested)], ["Expected value", inr(r.value)], ["Gain", inr(r.value - r.invested), "good"]],
          lines: [["Value", r.path.map((p) => [p[0], p[1]])], ["Invested", r.path.map((p) => [p[0], p[2]])]],
        };
      },
    },
    stepup: {
      fields: [["amount", "Starting monthly SIP (₹)", { min: 100, step: 500 }], ["stepUp", "Increase every year (%)", { min: 0, max: 100, step: 1 }],
        ["rate", "Expected return a year (%)", { min: 0, max: 50, step: 0.5 }], ["years", "Years", { min: 1, max: 50 }]],
      run({ amount, stepUp, rate, years }) {
        const r = projectSip(amount, rate, years, stepUp), flat = projectSip(amount, rate, years);
        return {
          stats: [["Invested", inr(r.invested)], ["Expected value", inr(r.value)], ["Gain", inr(r.value - r.invested), "good"],
            ["Final monthly SIP", inr(amount * Math.pow(1 + stepUp, years - 1))]],
          lines: [["Step-up SIP", r.path.map((p) => [p[0], p[1]])], ["Invested", r.path.map((p) => [p[0], p[2]])]],
          note: `A flat ${inr(amount)} SIP would invest ${inr(flat.invested)} and reach ${inr(flat.value)}.`,
        };
      },
    },
    lumpsum: {
      fields: [["amount", "One-time investment (₹)", { min: 100, step: 1000 }], ["rate", "Expected return a year (%)", { min: 0, max: 50, step: 0.5 }], ["years", "Years", { min: 1, max: 50 }]],
      run({ amount, rate, years }) {
        const i = monthlyRate(rate), path = [];
        for (let k = 0; k <= years * 12; k++) path.push([k, amount * Math.pow(1 + i, k)]);
        const value = amount * Math.pow(1 + rate, years);
        return {
          stats: [["Invested", inr(amount)], ["Expected value", inr(value)], ["Gain", inr(value - amount), "good"], ["Grows by", (value / amount).toFixed(2) + "x"]],
          lines: [["Value", path], ["Invested", path.map((p) => [p[0], amount])]],
        };
      },
    },
    swp: {
      fields: [["corpus", "Starting corpus (₹)", { min: 1000, step: 100000 }], ["withdrawal", "Monthly withdrawal (₹)", { min: 0, step: 1000 }],
        ["stepUp", "Increase withdrawal every year (%)", { min: 0, max: 50, step: 1 }], ["rate", "Expected return a year (%)", { min: 0, max: 50, step: 0.5 }], ["years", "Years", { min: 1, max: 50 }]],
      run({ corpus, withdrawal, stepUp, rate, years }) {
        const i = monthlyRate(rate), bal = [[0, corpus]], out = [[0, 0]];
        let balance = corpus, withdrawn = 0, lasted = null;
        for (let k = 0; k < years * 12; k++) {
          const w = withdrawal * Math.pow(1 + stepUp, Math.floor(k / 12));
          if (balance < w) { withdrawn += balance; balance = 0; lasted = k; bal.push([k + 1, 0]); out.push([k + 1, withdrawn]); break; }
          balance = (balance - w) * (1 + i); withdrawn += w;
          bal.push([k + 1, balance]); out.push([k + 1, withdrawn]);
        }
        return {
          stats: [["Total withdrawn", inr(withdrawn)], ["Balance left", inr(balance)],
            ["Money lasts", lasted === null ? `All ${years} years` : duration(lasted), lasted === null ? "good" : "bad"]],
          lines: [["Balance", bal], ["Withdrawn so far", out]],
        };
      },
    },
    goal: {
      fields: [["target", "Target amount (₹)", { min: 1000, step: 100000 }], ["years", "Years to goal", { min: 1, max: 50 }],
        ["rate", "Expected return a year (%)", { min: 0, max: 50, step: 0.5 }], ["inflation", "Inflation a year (%)", { min: 0, max: 20, step: 0.5 }]],
      run({ target, years, rate, inflation }) {
        const future = target * Math.pow(1 + inflation, years), need = future / annuityFactor(rate, years);
        const r = projectSip(need, rate, years);
        return {
          stats: [["Target", inr(future)], ["Monthly SIP needed", inr(need), "good"], ["Or invest today", inr(future / Math.pow(1 + rate, years))],
            ["Total SIP invested", inr(need * years * 12)]],
          lines: [["Value", r.path.map((p) => [p[0], p[1]])], ["Invested", r.path.map((p) => [p[0], p[2]])]],
          note: inflation > 0 ? `${inr(target)} in today's money is ${inr(future)} after ${years} years of ${(inflation * 100).toFixed(1)}% inflation.` : null,
        };
      },
    },
  };
  const PERCENT_KEYS = new Set(["rate", "stepUp", "inflation"]);

  async function initCalc(el) {
    const spec = CALCS[el.dataset.calc];
    if (!spec) return;
    const defaults = JSON.parse(el.dataset.defaults || "{}");
    const inputs = {}, fields = spec.fields.map(([key, label, attrs]) => {
      const [field, input] = numberField(label, defaults[key], { ...attrs, inputmode: PERCENT_KEYS.has(key) ? "decimal" : "numeric" });
      inputs[key] = input;
      return field;
    });
    const out = h("div"), chart = h("div", { class: "chart" });
    out.append(...el.childNodes);             // keep the server-rendered result until the first run replaces it
    el.replaceChildren(h("div", { class: "form" }, fields), out, chart);
    // Month 0 is the first of next month; the chart's dates are only there to label the years.
    const a = dayToDate(isoToDay(PAGE.asOf || dayToIso(Date.now() / DAY)));
    const monthDay = (k) => Date.UTC(a.getUTCFullYear(), a.getUTCMonth() + 1 + k, 1) / DAY;
    function run(quiet = false) {
      const v = {};
      for (const [key, , attrs] of spec.fields) {
        let x = +inputs[key].value;
        if (!isFinite(x) || inputs[key].value === "") return;
        x = Math.min(attrs.max ?? Infinity, Math.max(attrs.min ?? 0, x));
        v[key] = key === "years" ? Math.round(x) : PERCENT_KEYS.has(key) ? x / 100 : x;
      }
      const r = spec.run(v);
      swapStats(out, h("div", { class: "stats" }, r.stats.map(([label, value, cls]) => stat(label, value, cls || ""))),
        ...(r.note ? [h("p", { class: "muted small" }, r.note)] : []));
      lineChart(chart, r.lines.map(([label, pts], k) => ({
        label, color: k ? "var(--muted)" : COLORS[0], fill: !k, dash: k ? "4 4" : null,
        points: pts.map(([m, y]) => [monthDay(m), y]),
      })), { fmt: shortInr, tipFmt: (y) => inr(y), quiet });
    }
    Object.values(inputs).forEach((i) => i.addEventListener("input", () => run(true)));
    let t; addEventListener("resize", () => { clearTimeout(t); t = setTimeout(() => run(true), 150); });
    run();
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

  // ------------------------------------------------------------------ Kundli Baba chat
  // Talks to the assistant Worker (agent/) when the build sets PAGE.agent. The chat lives in sessionStorage only.
  const CHAT_KEY = "fk-chat";
  const SUGGEST = {
    fund: ["Read this fund's kundli", "Direct vs regular here?", "₹10,000 SIP for 5 years?"],
    any: ["Top small caps over 5 years?", "What is XIRR?", "Is a regular plan worth it?"],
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
    const avatar = (cls) => h("img", { class: cls, src: `${BASE}static/baba.svg`, alt: "", width: 40, height: 40 });
    const panel = h("section", { class: "chat-panel", role: "dialog", "aria-label": "Kundli Baba", hidden: true },
      h("header", {}, h("div", { class: "chat-title" }, avatar("chat-avatar"),
        h("div", {}, h("strong", {}, "Kundli Baba"), h("small", {}, "Reads a fund's kundli, not the stars"))),
        h("div", {}, reset, close)),
      log, chips, form,
      h("p", { class: "chat-note" }, "AI answers from AMFI data. Can be wrong; not investment advice."));
    const fab = h("button", { class: "chat-fab", type: "button", "aria-label": "Ask Kundli Baba", title: "Ask Kundli Baba" },
      h("img", { src: `${BASE}static/baba-sitting.svg`, alt: "", width: 84, height: 84 }),
      h("span", { class: "fab-tip" }, "Ask Baba"));
    document.body.append(fab, panel);

    const bubble = (role, text) => {
      const el = h("div", { class: `msg msg-${role}` });
      if (role === "assistant") el.innerHTML = renderMd(text); else el.textContent = text;
      log.append(role === "user" ? el : h("div", { class: "msg-row" }, avatar("msg-avatar"), el));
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
        ? `🙏 Pranaam! Shall I read the kundli of **${context.name}**? Ask about its returns, its SIP history, or how it compares.`
        : "🙏 Pranaam! I am Kundli Baba. I read a fund's kundli (its real NAV history), not the stars. Ask me about any Indian mutual fund, SIPs or the jargon.");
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

  // ------------------------------------------------------------------ page motion
  // Scroll reveals, cursor spotlight on cards, press ripples and count-ups. All skipped for reduced motion.
  function initMotion() {
    if (REDUCE) return;
    document.documentElement.classList.add("motion");

    // Reveal blocks as they scroll in, staggered among siblings.
    const targets = $$("main .card, main .kpi, main .banner, main .section-head, main .stats-row, main .pills, main .hero > *, main > h1, main > .lead");
    const io = new IntersectionObserver((entries) => entries.forEach((e) => {
      if (!e.isIntersecting) return;
      const el = e.target;
      el.classList.add("in"); io.unobserve(el);
      // Once it has landed, drop the reveal styles so the block's own hover effects take over again.
      const done = () => { el.classList.remove("reveal", "in"); el.style.removeProperty("--d"); };
      el.addEventListener("transitionend", (t) => { if (t.target === el && t.propertyName === "transform") done(); });
      setTimeout(done, 1600);
    }), { rootMargin: "0px 0px -6% 0px" });
    const order = new Map();
    // Cards in a grid fan in: left-hand ones swing in from the left, right-hand ones from the right.
    const side = targets.map((el) => {
      const r = el.getBoundingClientRect(), p = el.parentNode.getBoundingClientRect?.();
      if (!p || r.width > p.width * .7) return 0;
      const s = (r.left + r.width / 2 - (p.left + p.width / 2)) / (p.width / 2);
      return Math.abs(s) < .2 ? 0 : Math.max(-1, Math.min(1, s));
    });
    targets.forEach((el, i) => {
      const n = order.get(el.parentNode) ?? 0; order.set(el.parentNode, n + 1);
      el.style.setProperty("--d", `${Math.min(n, 6) * 70}ms`);
      if (side[i]) el.style.setProperty("--sx", side[i].toFixed(2));
      el.classList.add("reveal"); io.observe(el);
    });

    // Statement paragraphs light up word by word as they scroll through the screen.
    for (const p of $$(".js-scrub")) {
      const words = [];
      const split = (node) => {
        for (const n of [...node.childNodes]) {
          if (n.nodeType === 1) { split(n); continue; }
          const parts = n.textContent.split(/(\s+)/);
          n.replaceWith(...parts.map((w) => /^\s*$/.test(w) ? w : (words.push(h("span", { class: "sw" }, w)), words[words.length - 1])));
        }
      };
      split(p);
      p.classList.add("scrubbing");
      let raf = 0;
      const update = () => {
        raf = 0;
        const r = p.getBoundingClientRect(), vh = innerHeight;
        const k = Math.max(0, Math.min(1, (vh * .85 - r.top) / (vh * .85 - vh * .35 + r.height * .4)));
        const lit = Math.round(k * words.length);
        words.forEach((w, i) => w.classList.toggle("lit", i < lit));
      };
      addEventListener("scroll", () => { raf ||= requestAnimationFrame(update); }, { passive: true });
      update();
    }

    // Headings rise into place word by word, each word swinging up from below its baseline.
    // Styled pieces (a gradient word, an icon) move as one unit.
    const heads = $$("main h1, main h2").filter((el) => !el.closest(".hero-center, .gx-stage, .chat, .js-chart")
      && !el.querySelector("a, button, input, .w") && el.textContent.trim().split(/\s+/).length <= 14);
    for (const el of heads) {
      const units = [];
      for (const n of [...el.childNodes]) {
        if (n.nodeType === 3) units.push(...n.textContent.split(/(\s+)/).filter(Boolean));
        else if (n.nodeType === 1) units.push(n);
      }
      let i = 0;
      el.replaceChildren(...units.map((u) => typeof u === "string" && !u.trim() ? " "
        : h("span", { class: "w" }, h("span", { style: `--i:${i++}` }, u))));
      el.classList.toggle("reveal", false);
      el.classList.add("words");
      whenVisible(el, () => el.classList.add("words-in"));
    }

    // Bars grow from zero the first time they scroll into view.
    for (const bar of $$(".alloc-bar i, .mini-bar i, .qbar")) {
      bar.classList.add("grow");
      // Watch the track: a bar squeezed to zero width never counts as visible.
      whenVisible(bar.parentElement, () => requestAnimationFrame(() => bar.classList.add("grown")));
    }

    // Headline numbers count up the first time they appear.
    for (const el of $$(".kpi-value, .banner-big, .stat-big")) {
      const to = el.textContent.trim();
      if (NUM_RE.test(to)) whenVisible(el, () => roll(el, to, null, 1100));
    }

    // Spotlight that follows the cursor across cards (pointer devices only).
    if (matchMedia("(hover: hover)").matches) {
      let raf = 0, last = null;
      addEventListener("pointermove", (e) => {
        last = e;
        raf ||= requestAnimationFrame(() => {
          raf = 0;
          const card = last.target.closest?.(".card, .kpi, .stat, .preset");
          if (!card) return;
          const r = card.getBoundingClientRect();
          card.style.setProperty("--mx", `${last.clientX - r.left}px`);
          card.style.setProperty("--my", `${last.clientY - r.top}px`);
        });
      }, { passive: true });
    }

    // Page headers: the colour field behind the title drifts with the pointer, a little depth without a 3D engine.
    if (matchMedia("(hover: hover)").matches) {
      for (const head of $$(".page-head:not(:has(.search)), .fund-hero")) {
        head.addEventListener("pointermove", (e) => {
          const r = head.getBoundingClientRect();
          head.style.setProperty("--px", ((e.clientX - r.left) / r.width - .5).toFixed(3));
          head.style.setProperty("--py", ((e.clientY - r.top) / r.height - .5).toFixed(3));
        }, { passive: true });
        head.addEventListener("pointerleave", () => { head.style.setProperty("--px", 0); head.style.setProperty("--py", 0); });
      }
      // Main call-to-action buttons lean toward the pointer.
      for (const btn of $$(".btn-grad")) {
        btn.addEventListener("pointermove", (e) => {
          const r = btn.getBoundingClientRect();
          const dx = (e.clientX - r.left - r.width / 2) / r.width, dy = (e.clientY - r.top - r.height / 2) / r.height;
          btn.style.transform = `translate(${(dx * 8).toFixed(1)}px, ${(dy * 6).toFixed(1)}px) perspective(400px) rotateY(${(dx * 10).toFixed(1)}deg) rotateX(${(-dy * 10).toFixed(1)}deg)`;
        }, { passive: true });
        btn.addEventListener("pointerleave", () => { btn.style.transform = ""; });
      }
    }

    // Ripple from the press point on buttons, chips and range toggles.
    addEventListener("pointerdown", (e) => {
      const el = e.target.closest?.(".btn, .seg button, .ranges button, .chip, .pill, .preset, .nav-link");
      if (!el || e.button > 0) return;
      const r = el.getBoundingClientRect(), size = Math.max(r.width, r.height) * 2.2;
      const dot = h("span", { class: "ripple", style: `width:${size}px;height:${size}px;left:${e.clientX - r.left - size / 2}px;top:${e.clientY - r.top - size / 2}px` });
      el.append(dot);
      dot.addEventListener("animationend", () => dot.remove());
    }, { passive: true });
  }

  // ------------------------------------------------------------------ home in 3D
  // The hero card leans toward the pointer. Pointer devices only; reduced motion keeps its resting angle.
  function initTilt3d(box) {
    const model = box.querySelector(".h3d");
    if (REDUCE || !model || !matchMedia("(hover: hover)").matches) return;
    const hero = box.closest(".hero, .feature-row") || box;
    let raf = 0, last = null;
    hero.addEventListener("pointermove", (e) => {
      last = e;
      raf ||= requestAnimationFrame(() => {
        raf = 0;
        const r = box.getBoundingClientRect();
        const nx = Math.max(-1, Math.min(1, (last.clientX - r.left - r.width / 2) / (r.width / 1.2)));
        const ny = Math.max(-1, Math.min(1, (last.clientY - r.top - r.height / 2) / (r.height / 1.2)));
        model.classList.add("live");
        model.style.setProperty("--ry", `${-13 + nx * 11}deg`);
        model.style.setProperty("--rx", `${7 - ny * 8}deg`);
      });
    }, { passive: true });
    hero.addEventListener("pointerleave", () => {
      model.classList.remove("live");
      model.style.removeProperty("--ry");
      model.style.removeProperty("--rx");
    });
  }

  // The 3D fund universe: three.js and the scene load only as the section comes near, so the page shows first.
  const SCRIPT_V = (document.currentScript && new URL(document.currentScript.src).search) || "";
  function initGalaxy(section) {
    const go = async () => {
      try {
        const [{ mountGalaxy }, data] = await Promise.all([import(`${BASE}static/galaxy.js${SCRIPT_V}`), loadFunds()]);
        const crore = (x) => "₹" + Math.round(x).toLocaleString("en-IN") + " Cr";
        const pct2 = (x) => (x * 100).toFixed(2) + "%";
        mountGalaxy($(".gx-stage", section), { funds: data.list, fundUrl, reduce: REDUCE, fmt: { pct, pct2, crore } });
      } catch (e) {
        section.classList.add("gx-nogl");
        console.error(e);
      }
    };
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { io.disconnect(); go(); } }, { rootMargin: "800px 0px" });
    io.observe(section);
  }

  // Equity categories as 3D columns: drag (or swipe sideways) to turn the floor, point at a column to read it.
  function initSky(stage) {
    const section = stage.closest(".sky"), plane = $(".sky-plane", stage), fit = $(".sky-fit", stage);
    const read = $(".sky-read", section), cols = $$(".sky-col", plane);
    const BASE_RX = 58, BASE_RZ = -18;
    let rx = BASE_RX, rz = BASE_RZ, idle = !REDUCE, visible = false, down = null, dragged = false;
    const setRot = () => { plane.style.setProperty("--rx", `${rx}deg`); plane.style.setProperty("--rz", `${rz}deg`); };

    // Scale the model to the stage, so it fits from a phone to a desktop.
    const W = parseFloat(plane.style.getPropertyValue("--w")) || 800;
    const fitTo = () => {
      const s = Math.min(1, Math.max(.38, stage.clientWidth / (W + (stage.clientWidth < 700 ? 30 : 120))));
      fit.style.setProperty("--s", s);
      stage.style.height = `${Math.round(390 * s + 40)}px`;
    };
    new ResizeObserver(fitTo).observe(stage);

    // The readout follows the column you point at or focus.
    const show = (col) => {
      cols.forEach((c) => c.classList.toggle("on", c === col));
      const d = col.dataset, k = (n) => $(`[data-k="${n}"]`, read);
      k("name").textContent = d.name;
      k("n").textContent = d.n;
      k("best").textContent = d.best;
      k("best").href = d.bestUrl;
      k("best-r").textContent = d.bestR;
      k("cat").href = col.getAttribute("href");
      roll(k("med"), d.med, k("med").textContent, 400);
    };
    cols.forEach((c) => {
      c.addEventListener("pointerenter", () => { if (!down) show(c); });
      c.addEventListener("focus", () => show(c));
    });
    if (cols.length) cols[cols.length - 1].classList.add("on");

    // Drag to turn. A drag is not a click on the column under it.
    stage.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; dragged = false; });
    addEventListener("pointermove", (e) => {
      if (!down) return;
      const dx = e.clientX - down[0], dy = e.clientY - down[1];
      if (!dragged && Math.hypot(dx, dy) < 5) return;
      dragged = true; idle = false;
      stage.classList.add("dragging");
      rz = Math.max(-60, Math.min(30, rz + dx * .3));
      if (e.pointerType !== "touch") rx = Math.max(30, Math.min(72, rx - dy * .2));
      down = [e.clientX, e.clientY];
      setRot();
    }, { passive: true });
    const up = () => { down = null; stage.classList.remove("dragging"); };
    addEventListener("pointerup", up);
    addEventListener("pointercancel", up);
    stage.addEventListener("click", (e) => { if (dragged) { e.preventDefault(); dragged = false; } }, true);
    stage.addEventListener("dblclick", () => { rx = BASE_RX; rz = BASE_RZ; setRot(); });

    // Grow the columns the first time they come into view; sway gently while on screen until someone drags.
    new IntersectionObserver(([e]) => {
      visible = e.isIntersecting;
      if (visible) section.classList.add("grown");
    }, { threshold: .25 }).observe(stage);
    if (REDUCE) return;
    const t0 = performance.now();
    const tick = (now) => {
      if (!idle) return;
      if (visible) { rz = BASE_RZ + Math.sin((now - t0) / 2600) * 7; setRot(); }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  // Cards on every page lean toward the pointer: tools, leaders, KPI tiles, link cards, compare presets, partners.
  function initCardTilt() {
    if (REDUCE || !matchMedia("(hover: hover)").matches) return;
    for (const card of $$(".tool, .leader, .kpi, a.card, .preset, .partner")) {
      card.classList.add("tilt");
      card.addEventListener("pointermove", (e) => {
        if (card.classList.contains("reveal")) return;      // still swinging into place
        card.classList.add("tilting");
        const r = card.getBoundingClientRect();
        const nx = (e.clientX - r.left) / r.width - .5, ny = (e.clientY - r.top) / r.height - .5;
        card.style.transform = `perspective(900px) rotateX(${(-ny * 6).toFixed(2)}deg) rotateY(${(nx * 7).toFixed(2)}deg) translateY(-3px)`;
      }, { passive: true });
      card.addEventListener("pointerleave", () => { card.style.transform = ""; card.classList.remove("tilting"); });
    }
  }

  // "decoded." starts as scrambled letters that settle left to right, like a cipher being cracked.
  function initDecode(el) {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const final = el.textContent, glyphs = "abcdefghknopqsuvxyz";
    el.style.width = el.getBoundingClientRect().width + "px";        // scrambled letters must not shift the line
    const start = performance.now() + 150, per = 90, spin = 380;
    const tick = (now) => {
      const t = now - start;
      let done = true, out = "";
      for (let i = 0; i < final.length; i++) {
        const settle = spin + i * per;
        if (t >= settle || final[i] === ".") out += final[i];
        else { done = false; out += glyphs[(Math.random() * glyphs.length) | 0]; }
      }
      el.textContent = out;
      if (done) { el.style.width = ""; return; }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  // ------------------------------------------------------------------ boot
  // Shared with page scripts loaded after this one (portfolio.js).
  window.FK = { PAGE, BASE, DAY, $, $$, h, inr, pct, shortInr, fmtDay, isoToDay, dayToIso, loadFunds, loadNav, initSearch, xirr,
    stat, swapStats, numberField, fundUrl, roll, whenVisible };
  initMotion();
  $$(".js-tilt3d").forEach(initTilt3d);
  $$(".js-sky").forEach(initSky);
  $$(".js-galaxy").forEach(initGalaxy);
  $$(".js-decode").forEach(initDecode);
  initCardTilt();
  if (PAGE.agent) initChat();
  const guard = (fn) => (el) => fn(el).catch((e) => { el.replaceChildren(h("p", { class: "muted" }, "Could not load data: " + e.message)); console.error(e); });
  if (PAGE.page === "compare") guard(initCompare)($(".js-compare"));
  else if (PAGE.page !== "portfolio") $$(".js-search").forEach((box) => initSearch(box, (f) => { location.href = fundUrl(f); }));
  $$(".js-chart").forEach(guard(initFundChart));
  $$(".js-sip").forEach(guard(initSip));
  $$(".js-dvr").forEach(guard(initDirectVsRegular));
  $$(".js-vs").forEach(guard(initVs));
  $$(".js-calc").forEach(guard(initCalc));
  $$(".js-subscribe").forEach(initSubscribe);
  $$(".js-sortable").forEach(initSortable);
  $$(".js-filter").forEach(initFilter);
})();
