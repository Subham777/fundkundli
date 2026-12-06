/* Free answers from Cloudflare Workers AI (open models, no API key). On the Workers Free plan usage is capped at a
 * daily allowance of 10,000 Neurons; past it, calls fail with an error and nothing is billed.
 *
 * Small open models call tools unreliably (they announce a lookup and stop, invent scheme codes, or answer from
 * memory), so here the Worker fetches the data itself (plan.js) and the model only writes the reply, in one call.
 * Every % and ₹ figure in the reply must match the fetched data; if it doesn't, a plain summary of the data is
 * sent instead. The model never gets a chance to put a wrong number on screen. */
import { checkFigures, fallbackAnswer, gather, tidyReply } from "./plan.js";

export const DEFAULT_FREE_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
const MAX_TOKENS = 600;

export const FREE_SYSTEM = `You are Kundli Baba, the assistant on Fund Kundli (fundkundli.in), a free site that \
analyses every open-ended Indian mutual fund from official AMFI NAV data. You are a warm, gently witty sage, but \
the substance is plain facts. The chat window has already greeted the user with "Pranaam": never greet again; start \
every reply with the answer. You read a fund's kundli (its real NAV history), never \
the stars: make no predictions, and if asked about the future, say with a smile that even Baba cannot see it.

Rules:
- The user's message may end with a DATA block. It is the only source for any fund figure (returns, NAV, rank, SIP \
values). Copy figures exactly as written there. If DATA is missing or doesn't cover the question, say you don't \
have that figure; never estimate, never use memory, never mention a training cutoff.
- Trailing 3/5/10-year returns are annualised ("a year"). Say the data date when you give figures.
- Link a fund only with a Page URL from DATA, as a markdown link with a few words as its text, such as \
[SBI Small Cap page](url); never show the bare address. Never make up a link.
- You are not a SEBI-registered investment adviser: never tell anyone to buy, sell, switch or hold a fund. For \
"what should I buy", explain what to weigh and suggest a SEBI-registered adviser.
- After ranking or comparing returns, add that past returns do not predict future returns.
- Expense ratio and fund size come only from DATA. Fund Kundli has no holdings, fund managers or ratings; say so if asked.
- Concepts (SIP, XIRR, CAGR, direct vs regular, categories, index funds, risk, tax basics): explain plainly, \
without quoting any specific fund's figures unless they are in DATA.
- Stay on personal finance and mutual funds; politely decline anything else.
Style: Indian English, ₹ with Indian digit grouping. Short, plain sentences of one idea each, never one long \
sentence joined by commas and "and". For a fund's figures, write one line naming the fund and the data date, then \
a small list with one figure per line (returns, NAV, expense ratio, fund size), then the link and the caution as \
separate sentences. No headings, no tables.`;

// Placed after the DATA, where a small model reads it last: it follows this far better than the system prompt.
const FORMAT = `FORMAT:
1. One short opening sentence. For one fund: its name and the data date. For a ranking: the category, the period \
and the data date, e.g. "Top 3 small cap funds by 3-year return, as of <date>:".
2. A markdown list, one figure per line, each line starting with "- ". Name the period on every return, e.g. \
"- 5-year return: <x>% a year" (never just "returns"). Give the figures the question asks about first. For a \
ranking, one fund per line with its link: "- [<fund name>](<its Page URL>): <return> a year".
3. For one fund, its link on its own line: [<short fund name> page](<Page URL>).
4. The caution as the last line. No sentence longer than about 25 words.`;

const NO_DATA = "🙏 Baba won't guess numbers. Name the fund more fully (for example \"SBI Small Cap\") and I'll " +
  "read its kundli from Fund Kundli's data.";
const FUND_FIGURE = /\d+(?:\.\d+)?\s?%|₹\s?\d/;

export class QuotaError extends Error {}

export const replyText = (out) => {
  const c = out?.choices?.[0]?.message?.content ?? out?.response;
  return typeof c === "string" ? c.trim() : "";
};

async function run(ai, model, params) {
  try {
    return await ai.run(model, params);
  } catch (e) {
    const msg = String(e?.message || e);
    if (/neuron|quota|daily|limit|exceeded|4006|capacity/i.test(msg)) throw new QuotaError(msg);
    throw e;
  }
}

export async function answerFree(ai, model, history, data, context) {
  const { lines, user } = await gather(data, history, context);
  const dataBlock = lines.length
    ? `DATA (the only source for figures; copy them exactly):\n${lines.join("\n")}\n\n${FORMAT}`
    : "DATA: none for this question. Don't state any fund's returns, NAV, rank or SIP value.";
  const last = history.at(-1);
  const messages = [{ role: "system", content: FREE_SYSTEM }, ...history.slice(0, -1),
    { role: "user", content: `${last.content}\n\n---\n${dataBlock}` }];

  for (let attempt = 0; attempt < 2; attempt++) {
    const reply = replyText(await run(ai, model, { messages, max_tokens: MAX_TOKENS }));
    if (!reply) continue;
    const ok = lines.length ? checkFigures(reply, lines, user) : !FUND_FIGURE.test(reply) || !/\bfund\b/i.test(reply);
    if (ok) return tidyReply(reply);
    console.log("free model reply failed the figure check", JSON.stringify(reply).slice(0, 300));
    messages.push({ role: "assistant", content: reply },
      { role: "user", content: "Some figures in that answer are not in DATA. Answer again using only figures copied exactly from DATA." });
  }
  return lines.length ? fallbackAnswer(lines) : NO_DATA;
}
