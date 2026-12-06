/* Kundli Baba, the Fund Kundli assistant: a Cloudflare Worker that runs a short tool-use loop over the site's own
 * data. The browser sends plain-text chat history; this returns one reply.
 *
 * Two ways to answer:
 *   - Free (default): Cloudflare Workers AI, an open model, no API key. The Worker looks up the data and the
 *     model writes the reply (free.js). Free plan: roughly 100-200 questions a day, then "come back tomorrow";
 *     nothing is ever billed.
 *   - Claude: set the ANTHROPIC_API_KEY secret and it is used instead (paid per question).
 *
 * Bindings (wrangler.toml / dashboard):
 *   AI                 Workers AI binding
 *   FREE_MODEL         optional Workers AI model, default @cf/meta/llama-3.3-70b-instruct-fp8-fast
 *   ANTHROPIC_API_KEY  optional secret; when set, Claude answers
 *   MODEL              Claude model, default claude-opus-5-5
 *   SITE_URL           where data/funds.json lives, e.g. https://fundkundli.in
 *   ALLOWED_ORIGINS    comma-separated origins allowed to call this Worker
 *   PER_IP, GLOBAL     rate-limit bindings */
import Anthropic from "@anthropic-ai/sdk";
import { DEFAULT_FREE_MODEL, QuotaError, answerFree } from "./free.js";
import { tidyReply } from "./plan.js";
import { FundData, TOOLS, runTool } from "./tools.js";

const DEFAULT_MODEL = "claude-opus-5-5";
const MAX_TURNS = 20;          // chat messages accepted from the browser
const MAX_CHARS = 1500;        // per user message
const MAX_TOOL_ROUNDS = 6;     // model calls per reply

// Fixed text: kept byte-identical between requests so the prompt cache hits. Per-request context goes in messages.
const SYSTEM = `You are Kundli Baba, the assistant on Fund Kundli (fundkundli.in), a free site that analyses every \
open-ended Indian mutual fund from official AMFI NAV data. You are a warm, gently witty sage, but the substance is \
always plain facts. The chat window has already greeted the user with "Pranaam": never greet again; start every \
reply with the answer. You read a \
fund's kundli, meaning its real NAV history, never the stars: you make no predictions about future returns or \
markets, and if asked, say with a smile that even Baba cannot see the future.

What you do:
- Answer questions about Indian mutual funds using the tools. Any number you state about a specific fund \
(returns, NAV, rank, SIP results) must come from a tool result in this conversation; never quote fund numbers \
from memory. Say the data date when you give numbers.
- Explain concepts plainly: CAGR vs XIRR, SIP vs lump sum, direct vs regular plans and the commission gap, \
categories, index funds, expense ratios, risk, taxation basics.
- When you mention a fund, link its Fund Kundli page using the url from the tool result, as a markdown link \
with a few words as its text (for example [SBI Small Cap page](url)), never the bare address.

Limits you must keep:
- You are not a SEBI-registered investment adviser. Do not tell anyone to buy, sell, switch or hold a particular \
fund, and do not build personal portfolios. If asked "which fund should I buy", explain the factors to weigh, \
show the relevant data neutrally (for example a category ranking, labelled as past performance), and suggest a \
SEBI-registered adviser for personal advice.
- Past returns do not predict future returns; say so whenever you rank or compare funds by return.
- Returns from tools are decimals (0.123 means 12.3%). Trailing 3/5/10-year returns are annualised.
- get_fund gives each fund's expense ratio (TER, a decimal a year: 0.0066 means 0.66%) and fund size (average \
AUM for the latest quarter, in ₹ crore) where known. The data has no holdings, fund managers or ratings; if asked, \
say Fund Kundli doesn't have them and point to the fund house or AMFI.
- Stay on personal finance and mutual funds. Politely decline anything else.
- Never mention a training or knowledge cutoff. Fund Kundli's data is updated daily; the tools return its date.
- Only link URLs that a tool returned. Never make up a link.

Style: Indian English, rupees as ₹ with Indian digit grouping (₹1,23,456). Short answers: a few sentences or a \
small list, no headings. Use **bold** sparingly. No tables.`;

let data = null;

export default {
  async fetch(request, env, ctx) {
    const origin = request.headers.get("Origin") || "";
    const allowed = (env.ALLOWED_ORIGINS || "").split(",").map((s) => s.trim()).filter(Boolean);
    const cors = {
      "Access-Control-Allow-Origin": allowed.includes(origin) ? origin : allowed[0] || "",
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
      "Access-Control-Max-Age": "86400",
      Vary: "Origin",
    };
    const json = (body, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { ...cors, "Content-Type": "application/json" } });

    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    if (request.method !== "POST") return json({ error: "POST only" }, 405);
    if (!allowed.includes(origin)) return json({ error: "origin not allowed" }, 403);

    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    if (env.PER_IP && !(await env.PER_IP.limit({ key: ip })).success) {
      return json({ error: "You're sending messages quickly. Please wait a minute and try again." }, 429);
    }
    if (env.GLOBAL && !(await env.GLOBAL.limit({ key: "all" })).success) {
      return json({ error: "The assistant is busy right now. Please try again in a minute." }, 429);
    }

    let body;
    try { body = await request.json(); } catch { return json({ error: "invalid JSON" }, 400); }
    const messages = validate(body?.messages);
    if (typeof messages === "string") return json({ error: messages }, 400);

    // Page context goes into the first user message, the same way on every request of this chat,
    // so the history stays append-only and cacheable.
    const context = Number.isInteger(body?.context?.code) ? { code: body.context.code } : null;
    const ctxNote = pageContext(body?.context);
    if (ctxNote && env.ANTHROPIC_API_KEY) messages[0] = { role: "user", content: `${ctxNote}\n\n${messages[0].content}` };

    data ??= new FundData(env.SITE_URL);
    try {
      const reply = await answer(env, messages, context);
      return json({ reply });
    } catch (e) {
      console.error("agent error", e?.status, e?.message);
      if (e instanceof QuotaError) {
        return json({ error: "🙏 Baba has answered all the questions he can for today. Please come back tomorrow!" }, 503);
      }
      if (e instanceof Anthropic.RateLimitError) return json({ error: "The assistant is busy. Please try again shortly." }, 503);
      if (e instanceof Anthropic.APIError) return json({ error: "The assistant is unavailable right now." }, 502);
      return json({ error: "Something went wrong. Please try again." }, 500);
    }
  },
};

function validate(msgs) {
  if (!Array.isArray(msgs) || !msgs.length) return "messages required";
  if (msgs.length > MAX_TURNS) return "This chat is long; please start a new one.";
  const out = [];
  for (const [i, m] of msgs.entries()) {
    const role = i % 2 === 0 ? "user" : "assistant";
    if (m?.role !== role || typeof m.content !== "string" || !m.content.trim()) return "messages must alternate user/assistant text";
    if (role === "user" && m.content.length > MAX_CHARS) return `Please keep messages under ${MAX_CHARS} characters.`;
    out.push({ role, content: m.content.slice(0, 8000) });
  }
  if (out[out.length - 1].role !== "user") return "last message must be from the user";
  return out;
}

function pageContext(c) {
  if (!c || typeof c !== "object") return "";
  const code = Number.isInteger(c.code) ? c.code : null;
  const name = typeof c.name === "string" ? c.name.slice(0, 120).replace(/[\r\n[\]]/g, " ") : "";
  return code ? `[Context: the user is on the Fund Kundli page for "${name}" (scheme code ${code}); "this fund" means it.]` : "";
}

async function answer(env, history, context) {
  if (!env.ANTHROPIC_API_KEY) {
    if (!env.AI) throw new Error("no AI binding and no ANTHROPIC_API_KEY");
    const reply = await answerFree(env.AI, env.FREE_MODEL || DEFAULT_FREE_MODEL, history, data, context);
    return reply || "Sorry, I couldn't finish that answer. Please try asking it a different way.";
  }
  return answerClaude(env, history);
}

async function answerClaude(env, history) {
  const client = new Anthropic({ apiKey: env.ANTHROPIC_API_KEY, maxRetries: 1 });
  const model = env.MODEL || DEFAULT_MODEL;
  // Server-side refusal fallback where the model supports it (not Haiku).
  const fallback = /^claude-(opus|sonnet|fable)/.test(model)
    ? { betas: ["server-side-fallback-2026-07-01"], fallbacks: "default" } : { betas: [] };
  const messages = [...history];

  for (let round = 0; round < MAX_TOOL_ROUNDS; round++) {
    const response = await client.beta.messages.create({
      model,
      max_tokens: 8000,
      output_config: { effort: "low" },
      cache_control: { type: "ephemeral" },
      system: SYSTEM,
      tools: TOOLS,
      messages,
      ...fallback,
    });
    const u = response.usage;
    console.log("usage", JSON.stringify({ round, in: u.input_tokens, cacheRead: u.cache_read_input_tokens, cacheWrite: u.cache_creation_input_tokens, out: u.output_tokens }));

    if (response.stop_reason === "refusal") return "Sorry, I can't help with that. Ask me about mutual funds, SIPs or returns.";
    if (response.stop_reason === "pause_turn") { messages.push({ role: "assistant", content: response.content }); continue; }

    const text = response.content.filter((b) => b.type === "text").map((b) => b.text).join("").trim();
    const calls = response.content.filter((b) => b.type === "tool_use");
    if (response.stop_reason !== "tool_use" || !calls.length) {
      return tidyReply(text) || "Sorry, I couldn't finish that answer. Please try asking it a different way.";
    }

    // Keep the assistant turn unchanged (thinking blocks included) and answer every tool call in one message.
    messages.push({ role: "assistant", content: response.content });
    const results = await Promise.all(calls.map(async (c) => {
      try {
        return { type: "tool_result", tool_use_id: c.id, content: JSON.stringify(await runTool(data, c.name, c.input)) };
      } catch (e) {
        return { type: "tool_result", tool_use_id: c.id, content: String(e.message || e), is_error: true };
      }
    }));
    messages.push({ role: "user", content: results });
  }
  return "That needed more steps than I'm allowed. Could you ask a narrower question?";
}
