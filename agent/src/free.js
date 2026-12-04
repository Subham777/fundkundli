/* Free answers from Cloudflare Workers AI (open models, no API key). On the Workers Free plan usage is capped at a
 * daily allowance of 10,000 Neurons; past it, calls fail with an error and nothing is billed. */
import { TOOLS, runTool } from "./tools.js";

export const DEFAULT_FREE_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
const MAX_ROUNDS = 4;
const MAX_TOKENS = 700;
const TOOL_NAMES = new Set(TOOLS.map((t) => t.name));
const AI_TOOLS = TOOLS.map((t) => ({ name: t.name, description: t.description, parameters: t.input_schema }));

export class QuotaError extends Error {}

/** Tool calls come back in more than one shape depending on the model; return [{id, name, args}]. */
export function normaliseCalls(out) {
  let raw = Array.isArray(out?.tool_calls) ? out.tool_calls : [];
  // Llama models sometimes write the call as JSON text instead of filling tool_calls.
  if (!raw.length && typeof out?.response === "string") {
    const m = out.response.trim().match(/^\{[\s\S]*\}$/);
    if (m) {
      try {
        const j = JSON.parse(m[0]);
        if (TOOL_NAMES.has(j.name)) raw = [j];
      } catch { /* plain text answer */ }
    }
  }
  return raw.map((c) => {
    const name = c.name ?? c.function?.name;
    let args = c.arguments ?? c.function?.arguments ?? c.parameters ?? {};
    if (typeof args === "string") { try { args = JSON.parse(args); } catch { args = {}; } }
    return { id: c.id, name, args };
  }).filter((c) => TOOL_NAMES.has(c.name));
}

const text = (out) => (typeof out?.response === "string" ? out.response.trim() : "");

async function run(ai, model, params) {
  try {
    return await ai.run(model, params);
  } catch (e) {
    const msg = String(e?.message || e);
    if (/neuron|quota|daily|limit|exceeded|4006|capacity/i.test(msg)) throw new QuotaError(msg);
    throw e;
  }
}

/** Tool loop: the model asks for data, we run the tool, until it writes an answer. */
export async function answerFree(ai, model, system, history, data) {
  const messages = [{ role: "system", content: system }, ...history];
  for (let round = 0; round < MAX_ROUNDS; round++) {
    const out = await run(ai, model, { messages, tools: AI_TOOLS, max_tokens: MAX_TOKENS });
    const calls = normaliseCalls(out);
    if (!calls.length) return text(out) || null;
    messages.push({ role: "assistant", content: JSON.stringify(calls.map((c) => ({ name: c.name, arguments: c.args }))) });
    for (const c of calls.slice(0, 4)) {
      let result;
      try { result = await runTool(data, c.name, c.args); } catch (e) { result = { error: String(e.message || e) }; }
      messages.push({ role: "tool", name: c.name, ...(c.id ? { tool_call_id: c.id } : {}), content: JSON.stringify(result) });
    }
  }
  // Out of rounds: ask for an answer from what has been gathered, with no tools offered.
  const out = await run(ai, model, { messages, max_tokens: MAX_TOKENS });
  return text(out) || null;
}
