/* Tools the assistant can call. They read the public data files the site already publishes
 * (data/funds.json and data/nav/<code>.json), so the agent sees exactly what the site shows.
 * SIP and XIRR maths mirror web/static/app.js and pipeline/series.py; keep the three in step. */

const DAY = 86400000;
const PERIODS = { "1y": "r1", "3y": "r3", "5y": "r5", "10y": "r10" };
const FUNDS_TTL = 30 * 60 * 1000;

export class FundData {
  constructor(siteUrl, fetcher = fetch) {
    this.site = siteUrl.replace(/\/$/, "");
    this.fetch = (url) => fetcher(url);   // call fetch unbound: Workers throws "Illegal invocation" otherwise
    this.funds = null;
    this.loadedAt = 0;
    this.nav = new Map();
  }

  async load() {
    if (this.funds && Date.now() - this.loadedAt < FUNDS_TTL) return this.funds;
    const r = await this.fetch(`${this.site}/data/funds.json`);
    if (!r.ok) throw new Error(`funds.json: HTTP ${r.status}`);
    const j = await r.json();
    const list = j.funds.map((row) => Object.fromEntries(j.fields.map((f, i) => [f, row[i]])));
    for (const f of list) f.hay = `${f.name} ${f.amc} ${f.category}`.toLowerCase();
    this.funds = { asOf: j.asOf, list, byCode: new Map(list.map((f) => [f.code, f])) };
    this.loadedAt = Date.now();
    this.nav.clear();
    return this.funds;
  }

  async series(code) {
    if (!this.nav.has(code)) {
      if (this.nav.size > 200) this.nav.clear();
      const r = await this.fetch(`${this.site}/data/nav/${code}.json`);
      if (!r.ok) throw new Error(`no NAV history for scheme ${code}`);
      this.nav.set(code, decodeNav(await r.json()));
    }
    return this.nav.get(code);
  }

  url(f) {
    return `${this.site}/fund/${f.slug}/`;
  }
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

const isoToDay = (s) => { const [y, m, d] = s.split("-").map(Number); return Date.UTC(y, m - 1, d) / DAY; };
const dayToIso = (d) => new Date(d * DAY).toISOString().slice(0, 10);
const round = (x, n = 4) => (x == null || !isFinite(x) ? null : Math.round(x * 10 ** n) / 10 ** n);

function lowerBound(days, day) {
  let lo = 0, hi = days.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (days[mid] < day) lo = mid + 1; else hi = mid; }
  return lo;
}
const onOrBefore = (s, day) => { const i = lowerBound(s.days, day + 1) - 1; return i >= 0 ? i : null; };

export function xirr(flows) {
  if (!flows.some((f) => f[1] > 0) || !flows.some((f) => f[1] < 0)) return null;
  const t0 = flows[0][0];
  const npv = (r) => flows.reduce((s, [d, a]) => s + a / Math.pow(1 + r, (d - t0) / 365), 0);
  let lo = -0.99, hi = 10, fLo = npv(lo);
  if (fLo * npv(hi) > 0) return null;
  for (let i = 0; i < 200; i++) {
    const mid = (lo + hi) / 2, fMid = npv(mid);
    if (Math.abs(fMid) < 1e-7) break;
    if (fLo * fMid < 0) hi = mid; else { lo = mid; fLo = fMid; }
  }
  return (lo + hi) / 2;
}

/** Monthly SIP (or one lump sum) from startDay; buys at the first NAV on/after each date and skips a
 *  month with no NAV within 7 days, exactly as the site's calculator does. */
export function simulate(s, amount, startDay, { lumpSum = false, endDay = null } = {}) {
  const end = endDay ?? s.days[s.days.length - 1];
  const start = new Date(startDay * DAY);
  const dom = start.getUTCDate();
  let units = 0, invested = 0;
  const flows = [];
  for (let k = 0; ; k++) {
    const y = start.getUTCFullYear(), m = start.getUTCMonth() + k;
    const last = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
    const day = Date.UTC(y, m, Math.min(dom, last)) / DAY;
    if (day > end || (lumpSum && k > 0)) break;
    const i = lowerBound(s.days, day);
    if (i < s.days.length && s.days[i] <= end && s.days[i] - day <= 7) {
      units += amount / s.navs[i];
      invested += amount;
      flows.push([s.days[i], -amount]);
    }
  }
  const e = onOrBefore(s, end);
  const value = e === null ? 0 : units * s.navs[e];
  if (flows.length && e !== null) flows.push([s.days[e], value]);
  const span = flows.length ? flows[flows.length - 1][0] - flows[0][0] : 0;
  return { invested, value, installments: Math.max(flows.length - 1, 0), xirr: span >= 365 ? xirr(flows) : null, span };
}

// ---------------------------------------------------------------- tool definitions

export const TOOLS = [
  {
    name: "search_funds",
    description:
      "Find mutual fund schemes by name, fund house or category words, e.g. 'parag parikh flexi', " +
      "'hdfc small cap', 'nifty 50 index'. Returns matching schemes with trailing returns (annualised, as " +
      "decimals: 0.123 = 12.3% a year). Use it when the user is unsure which fund they mean.",
    input_schema: {
      type: "object",
      properties: {
        query: { type: "string", description: "Words to match against fund name, fund house and category." },
        limit: { type: "integer", description: "Maximum results, 1-15. Default 8." },
      },
      required: ["query"],
    },
  },
  {
    name: "get_fund",
    description:
      "Full facts for one scheme: category, plan (Direct/Regular), latest NAV, trailing 1/3/5/10-year returns " +
      "(annualised decimals), its rank in its category for each period, expense ratio (TER, a decimal a year) and " +
      "fund size (average AUM in ₹ crore, latest quarter) where known, the returns of its Direct/Regular twin, " +
      "and its page URL on Fund Kundli. Pass the fund's name as the user wrote it; the best match is used.",
    input_schema: {
      type: "object",
      properties: { fund: { type: "string", description: "Fund name, e.g. 'Parag Parikh Flexi Cap Direct', or a scheme code from a tool result." } },
      required: ["fund"],
    },
  },
  {
    name: "top_funds",
    description:
      "Rank the schemes of one category by trailing return. With no category, lists every category name and how " +
      "many schemes it has. Past rank is not a prediction; say so when you use it.",
    input_schema: {
      type: "object",
      properties: {
        category: { type: "string", description: "Category name or words from it, e.g. 'Small Cap Fund', 'ELSS'." },
        period: { type: "string", enum: ["1y", "3y", "5y", "10y"], description: "Return period. Default 5y." },
        plan: { type: "string", enum: ["Direct", "Regular"], description: "Plan to rank. Default Direct." },
        limit: { type: "integer", description: "How many schemes to return, 1-20. Default 10." },
      },
      required: [],
    },
  },
  {
    name: "sip_calculator",
    description:
      "Replay a monthly SIP (or a one-time lump sum) in one scheme on its real historical NAVs, the same way the " +
      "site's calculator does. Returns amount invested, value at the latest NAV, number of instalments and XIRR " +
      "(annualised; null for spans under a year).",
    input_schema: {
      type: "object",
      properties: {
        fund: { type: "string", description: "Fund name as the user wrote it, or a scheme code from a tool result." },
        amount: { type: "number", description: "Rupees per month (or the one-time amount if lump_sum)." },
        start: { type: "string", description: "Start month as YYYY-MM. Default: 5 years before the latest NAV." },
        lump_sum: { type: "boolean", description: "Invest the amount once at the start instead of monthly." },
      },
      required: ["fund", "amount"],
    },
  },
];

function brief(f) {
  return { code: f.code, name: f.name, category: f.category, plan: f.plan, r1: f.r1, r3: f.r3, r5: f.r5, r10: f.r10 };
}

function search(list, query, limit) {
  const terms = String(query).toLowerCase().split(/\s+/).filter(Boolean);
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

const clampInt = (x, lo, hi, dflt) => (Number.isInteger(x) ? Math.min(hi, Math.max(lo, x)) : dflt);

function rankIn(list, f, key) {
  if (f[key] == null) return null;
  const peers = list.filter((g) => g.category === f.category && g.plan === f.plan && g[key] != null);
  return { rank: 1 + peers.filter((g) => g[key] > f[key]).length, of: peers.length };
}

/** A fund from a name (best search match, Direct plan preferred unless "regular" is asked for) or a scheme code. */
function resolveFund(db, ref) {
  const raw = String(ref ?? "").trim();
  if (/^\d+$/.test(raw)) return db.byCode.get(Number(raw)) ?? null;
  if (!raw) return null;
  const words = raw.toLowerCase().replace(/[^a-z0-9& ]+/g, " ").replace(/\b(fund|growth|plan|option|scheme)\b/g, " ");
  const hits = search(db.list, words, 20);
  const wantRegular = /\bregular\b/.test(words);
  return hits.find((f) => (wantRegular ? f.plan === "Regular" : f.plan !== "Regular")) ?? hits[0] ?? null;
}

/** Runs one tool call. Returns a JSON-serialisable result; throws Error with a message for bad input. */
export async function runTool(data, name, input) {
  const db = await data.load();
  input = input && typeof input === "object" ? input : {};
  switch (name) {
    case "search_funds": {
      if (typeof input.query !== "string" || !input.query.trim()) throw new Error("query is required");
      const hits = search(db.list, input.query, clampInt(input.limit, 1, 15, 8));
      return { dataAsOf: db.asOf, results: hits.map(brief), note: hits.length ? undefined : "No match. Try fewer or different words." };
    }
    case "get_fund": {
      const f = resolveFund(db, input.fund ?? input.code);
      if (!f) throw new Error(`no fund matches '${input.fund ?? input.code}'; try search_funds with fewer words`);
      const twin = f.pair ? db.byCode.get(f.pair) : null;
      const ranks = Object.fromEntries(Object.entries(PERIODS).map(([p, k]) => [p, rankIn(db.list, f, k)]));
      return {
        dataAsOf: db.asOf, code: f.code, name: f.name, fundHouse: f.amc, assetClass: f.asset, category: f.category,
        plan: f.plan, nav: f.nav, navDate: f.navDate, historyStarts: f.start,
        returns: { "1y": f.r1, "3y": f.r3, "5y": f.r5, "10y": f.r10 }, rankInCategory: ranks,
        expenseRatio: f.ter ?? null, aumCrore: f.aum ?? null,
        twin: twin ? { ...brief(twin), url: data.url(twin) } : null, url: data.url(f),
      };
    }
    case "top_funds": {
      if (!input.category) {
        const counts = {};
        for (const f of db.list) counts[f.category] = (counts[f.category] || 0) + 1;
        return { categories: Object.entries(counts).sort().map(([category, schemes]) => ({ category, schemes })) };
      }
      const want = String(input.category).toLowerCase();
      const names = [...new Set(db.list.map((f) => f.category))];
      const cat = names.find((c) => c.toLowerCase() === want) ||
        names.find((c) => want.split(/\s+/).every((t) => c.toLowerCase().includes(t)));
      if (!cat) throw new Error(`unknown category '${input.category}'; call top_funds with no category to list them`);
      const period = PERIODS[input.period] ? input.period : "5y", key = PERIODS[period];
      const plan = input.plan === "Regular" ? "Regular" : "Direct";
      const peers = db.list.filter((f) => f.category === cat && (f.plan === plan || !f.plan) && f[key] != null)
        .sort((a, b) => b[key] - a[key]);
      return {
        dataAsOf: db.asOf, category: cat, period, plan, schemesWithThisHistory: peers.length,
        top: peers.slice(0, clampInt(input.limit, 1, 20, 10)).map((f) => ({ ...brief(f), url: data.url(f) })),
      };
    }
    case "sip_calculator": {
      const f = resolveFund(db, input.fund ?? input.code);
      if (!f) throw new Error(`no fund matches '${input.fund ?? input.code}'; try search_funds with fewer words`);
      const amount = Number(input.amount);
      if (!(amount >= 100 && amount <= 1e9)) throw new Error("amount must be between 100 and 1,000,000,000 rupees");
      const s = await data.series(f.code);
      const lastDay = s.days[s.days.length - 1];
      let startDay;
      if (input.start) {
        const m = /^(\d{4})-(\d{2})$/.exec(String(input.start));
        if (!m) throw new Error("start must look like YYYY-MM");
        startDay = Date.UTC(+m[1], +m[2] - 1, 1) / DAY;
      } else {
        const d = new Date(lastDay * DAY);
        startDay = Date.UTC(d.getUTCFullYear() - 5, d.getUTCMonth(), d.getUTCDate()) / DAY;
      }
      if (startDay < s.days[0]) {
        return { error: `NAV history for this scheme starts ${dayToIso(s.days[0])}; pick a later start.` };
      }
      if (startDay >= lastDay) throw new Error("start must be before the latest NAV date");
      const r = simulate(s, amount, startDay, { lumpSum: !!input.lump_sum });
      return {
        scheme: f.name, mode: input.lump_sum ? "lump sum" : "monthly SIP", amount, from: dayToIso(startDay),
        to: dayToIso(lastDay), installments: r.installments, invested: Math.round(r.invested),
        value: Math.round(r.value), gain: Math.round(r.value - r.invested), xirr: round(r.xirr),
        totalReturn: round(r.invested ? r.value / r.invested - 1 : null), url: data.url(f),
      };
    }
    default:
      throw new Error(`unknown tool ${name}`);
  }
}
