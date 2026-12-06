/* Data lookup for the free model. Small open models call tools unreliably, so the Worker decides what to fetch:
 * it spots fund names, SIP requests and category rankings in the chat, runs the same tools the site's maths use,
 * and renders the results as plain DATA lines. The model only writes the answer, and every figure in that answer
 * is then checked against the DATA (see checkFigures). */
import { runTool } from "./tools.js";

const pct = (x) => (x == null || !isFinite(x) ? "n/a" : `${(x * 100).toFixed(1)}%`);
const inr = (x) => `₹${Math.round(x).toLocaleString("en-IN")}`;
const shortName = (name) => name.replace(/ - (Direct|Regular).*$/, "").replace(/ \(erstwhile[^)]*\)/i, "");

/** Lower-case words, with "smallcap"/"midcap"/"flexicap" etc. split so they match scheme names either way. */
export function words(text) {
  return String(text).toLowerCase()
    .replace(/(small|mid|large|flexi|multi)\s?cap/g, "$1 cap")
    .replace(/[^a-z0-9&]+/g, " ").split(" ").filter(Boolean);
}

/** Funds named in `text`: every scheme whose distinctive name words mostly appear, brand word required. */
export function findFunds(list, text, max = 3) {
  const said = new Set(words(text));
  const wantRegular = said.has("regular");
  const scored = [];
  for (const f of list) {
    const toks = [...new Set(words(shortName(f.name)).filter((t) => t !== "fund"))];
    if (!toks.length || !said.has(toks[0])) continue;              // fund house / brand must be named
    const hit = toks.filter((t) => said.has(t)).length;
    if (hit < Math.min(2, toks.length) || hit / toks.length < 0.6) continue;
    const planOk = wantRegular ? f.plan === "Regular" : f.plan !== "Regular";
    scored.push([hit, hit / toks.length, planOk ? 1 : 0, -f.name.length, f]);
  }
  scored.sort((a, b) => b[0] - a[0] || b[1] - a[1] || b[2] - a[2] || b[3] - a[3]);
  const out = [], seen = new Set();
  for (const s of scored) {
    const f = s[4], key = shortName(f.name);
    if (seen.has(key)) continue;                                   // one plan per scheme
    seen.add(key); out.push(f);
    if (out.length === max) break;
  }
  return out;
}

const CATEGORY_WORDS = [
  [/large (and|&) mid cap/, "Large & Mid Cap Fund"], [/small cap/, "Small Cap Fund"], [/mid cap/, "Mid Cap Fund"],
  [/large cap|bluechip/, "Large Cap Fund"], [/flexi cap/, "Flexi Cap Fund"], [/multi cap/, "Multi Cap Fund"],
  [/elss|tax sav/, "ELSS (Tax Saver)"], [/focused/, "Focused Fund"], [/value fund/, "Value Fund"], [/contra/, "Contra Fund"],
  [/sectoral|thematic/, "Sectoral/Thematic"], [/index fund|index funds/, "Equity Index Fund"],
  [/balanced advantage/, "Balanced Advantage"], [/aggressive hybrid/, "Aggressive Hybrid Fund"],
  [/multi asset/, "Multi Asset Allocation"], [/arbitrage/, "Arbitrage Fund"], [/liquid/, "Liquid Fund"],
  [/gilt/, "Gilt Fund"], [/overnight/, "Overnight Fund"], [/gold etf/, "Gold ETF"], [/silver etf/, "Silver ETF"],
  [/corporate bond/, "Corporate Bond Fund"], [/money market/, "Money Market Fund"],
];

export function rankRequest(text) {
  const t = words(text).join(" ");
  if (!/\b(top|best|highest|leading|rank|ranking|ranked|performing|performer|performers|winners)\b/.test(t)) return null;
  const cat = CATEGORY_WORDS.find(([re]) => re.test(t))?.[1];
  if (!cat) return null;
  return { category: cat, period: period(t), limit: Math.min(10, Number(t.match(/\btop (\d+)\b/)?.[1]) || 5),
    plan: /\bregular\b/.test(t) ? "Regular" : "Direct" };
}

function period(t) {
  const y = Number(t.match(/\b(\d+)\s?(?:y|yr|yrs|year|years)\b/)?.[1]);
  return !y ? "5y" : y <= 1 ? "1y" : y <= 3 ? "3y" : y <= 5 ? "5y" : "10y";
}

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

/** "₹10,000 SIP since Jan 2020", "5k a month for 3 years", "1 lakh lump sum in 2018" -> tool input. */
export function sipRequest(text) {
  const t = String(text).toLowerCase();
  const lump = /lump ?sum|one[- ]?time|\bonce\b|invested? (?:₹|rs\.?|inr)?\s?\d[\d,]*(?:\s?(?:k|lakh|lac))?\s+(?:in|on) /.test(t) && !/\bsip\b|monthly|a month|per month|every month/.test(t);
  if (!lump && !/\bsip\b|monthly|a month|per month|every month|each month/.test(t)) return null;
  let amount = null;
  for (const m of t.matchAll(/(?:₹|rs\.?|inr)?\s?(\d[\d,]*(?:\.\d+)?)\s?(k|thousand|lakh|lakhs|lac|l)?\b(\s?(?:years?|yrs?|y|months?))?/g)) {
    if (m[3]) continue;                                            // "5 years", "6 months"
    let v = parseFloat(m[1].replace(/,/g, ""));
    if (!m[2] && v >= 1990 && v <= 2040) continue;                 // a year, not money
    if (m[2] === "k" || m[2] === "thousand") v *= 1e3; else if (m[2]) v *= 1e5;
    if (v >= 100) { amount = v; break; }
  }
  let start = null, years = null;
  const my = t.match(new RegExp(`\\b(${MONTHS.join("|")})[a-z]*\\.?\\s*(?:'|20)?(\\d{2})\\b`));
  const y4 = t.match(/\b(?:since|from|in|starting)\s+(?:(?:jan|january)\s+)?((?:19|20)\d{2})\b/);
  const back = t.match(/\b(?:for|last|past|over)\s+(?:the\s+)?(\d+)\s?(?:years?|yrs?)\b/);
  if (my) start = `20${my[2].slice(-2)}-${String(MONTHS.indexOf(my[1]) + 1).padStart(2, "0")}`;
  else if (y4) start = `${y4[1]}-01`;
  else if (back) years = Number(back[1]);
  return { amount: amount ?? 10000, start, years, lump_sum: lump };
}

const ymBack = (asOf, years) => { const [y, m] = asOf.split("-"); return `${Number(y) - years}-${m}`; };

/** Look up what the latest question needs. Returns { lines, user } where lines are the DATA given to the model. */
export async function gather(data, history, context) {
  const db = await data.load();
  const userTexts = history.filter((m) => m.role === "user").map((m) => m.content);
  const latest = userTexts.at(-1) ?? "";
  // Funds named now, else in earlier questions (for follow-ups like "and over 10 years?"), else this page's fund.
  let funds = findFunds(db.list, latest);
  for (let i = userTexts.length - 2; !funds.length && i >= 0; i--) funds = findFunds(db.list, userTexts[i], 1);
  if (!funds.length && context?.code && db.byCode.has(context.code)) funds = [db.byCode.get(context.code)];

  const lines = [`Data as of ${db.asOf} (latest NAVs from AMFI).`];
  const rank = rankRequest(latest);
  if (rank && !findFunds(db.list, latest).length) {
    try {
      const r = await runTool(data, "top_funds", rank);
      const key = { "1y": "r1", "3y": "r3", "5y": "r5", "10y": "r10" }[r.period];
      lines.push(`TOP ${r.category} funds (${r.plan} plans) by ${r.period} return a year, of ${r.schemesWithThisHistory} with that much history; past performance only:`);
      r.top.forEach((f, i) => lines.push(`${i + 1}. ${shortName(f.name)}: ${pct(f[key])} a year. Page: ${f.url}`));
    } catch (e) { lines.push(`Could not rank: ${e.message}`); }
  }

  const sip = sipRequest(latest);
  for (const [i, f] of funds.entries()) {
    const g = await runTool(data, "get_fund", { fund: String(f.code) });
    const r = g.rankInCategory, rk = (p) => (r[p] ? ` (rank ${r[p].rank} of ${r[p].of} in category)` : "");
    lines.push(`FUND: ${g.name} | ${g.category}, ${g.plan ?? "no plan"} plan | NAV ₹${g.nav} on ${g.navDate} | ` +
      `returns a year: 1y ${pct(g.returns["1y"])}${rk("1y")}, 3y ${pct(g.returns["3y"])}${rk("3y")}, ` +
      `5y ${pct(g.returns["5y"])}${rk("5y")}, 10y ${pct(g.returns["10y"])}${rk("10y")} | history since ${g.historyStarts}` +
      (g.expenseRatio != null ? ` | expense ratio ${(g.expenseRatio * 100).toFixed(2)}% a year` : "") +
      (g.aumCrore != null ? ` | fund size ${inr(g.aumCrore)} crore` : "") + ` | Page: ${g.url}`);
    if (g.twin) {
      lines.push(`  ${g.twin.plan} plan of the same scheme: 1y ${pct(g.twin.r1)}, 3y ${pct(g.twin.r3)}, 5y ${pct(g.twin.r5)}, ` +
        `10y ${pct(g.twin.r10)}. Page: ${g.twin.url}`);
    }
    if (sip && i === 0) {
      const start = sip.start ?? (sip.years ? ymBack(db.asOf, sip.years) : undefined);
      const s = await runTool(data, "sip_calculator", { fund: String(f.code), amount: sip.amount, start, lump_sum: sip.lump_sum });
      lines.push(s.error ? `SIP: ${s.error}` : `${sip.lump_sum ? "LUMP SUM" : "SIP"}: ${inr(s.amount)}${sip.lump_sum ? " once" : " a month"} in ${s.scheme} ` +
        `from ${s.from} to ${s.to}: ${s.installments} instalments, invested ${inr(s.invested)}, worth ${inr(s.value)}, ` +
        `gain ${inr(s.gain)}, ${s.xirr != null ? `XIRR ${pct(s.xirr)} a year` : `total return ${pct(s.totalReturn)}`}.`);
    }
  }
  return { lines: lines.length > 1 ? lines : [], user: userTexts.join(" ") };
}

const nums = (text, re) => [...String(text).matchAll(re)].map((m) => parseFloat(m[1].replace(/,/g, "")));
const PCT = /(-?\d+(?:\.\d+)?)\s?%/g;
const RUPEES = /₹\s?(\d[\d,]*(?:\.\d+)?)/g;

/** True when every % and ₹ figure in the reply appears in the DATA (or the user's own words). */
export function checkFigures(reply, lines, userText) {
  const src = lines.join("\n") + "\n" + userText;
  const okP = nums(src, PCT), okR = nums(src, RUPEES).concat(nums(userText, /(\d[\d,]{2,})/g));
  const pctOk = nums(reply, PCT).every((v) => okP.some((o) => Math.abs(o - v) <= 0.11));
  const inrOk = nums(reply, RUPEES).every((v) => okR.some((o) => Math.abs(o - v) <= Math.max(1, o * 0.005)));
  return pctOk && inrOk;
}

/** The chat window greets the user once; a reply that opens with "Pranaam" again has it removed. */
export function dropGreeting(text) {
  const out = String(text).replace(/^\s*(?:🙏\s*)?(?:pranaam|namaste|namaskar)\b(?:[\s,]+(?:ji|dear\s+\w+|my\s+\w+))?\s*[!,.:;—-]*\s*(?:🙏\s*)?/i, "");
  return out ? out[0].toUpperCase() + out.slice(1) : text;
}

const pageName = (url) => (/\/category\//.test(url) ? "category page" : /\/fund\//.test(url) ? "fund page" : "page");

/** Links read as words, never as a raw web address: [https://…](https://…) and bare URLs become [fund page](…). */
export function tidyLinks(text) {
  return String(text)
    .replace(/\[\s*(?:<?https?:\/\/[^\]]*|(?:its |the |this |fund )?(?:page|here|link|this|click here|url)\s*)\]\((https?:\/\/[^\s)]+)\)/gi,
      (m, url) => `[${pageName(url)}](${url})`)
    .replace(/(^|[^(\[\w/])<?(https?:\/\/[^\s)\]<>]*[^\s)\]<>.,;:!?'"])>?/g, (m, pre, url) => `${pre}[${pageName(url)}](${url})`);
}

/** Everything a reply goes through before it is shown. */
export const tidyReply = (text) => tidyLinks(dropGreeting(text));

/** A plain, always-correct answer made from the DATA, used when the model's reply doesn't check out. */
export function fallbackAnswer(lines) {
  const md = (l) => l.replace(/Page: (https?:\/\/\S+)/g, "[open its page]($1)");
  return ["Here is what the data says:", "", ...lines.slice(1).map((l) => `- ${md(l.trim())}`), "",
    "Past returns do not predict future returns."].join("\n");
}
