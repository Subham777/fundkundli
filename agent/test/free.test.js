// The Workers AI tool loop, driven by a scripted fake model (no Cloudflare account needed).
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { QuotaError, answerFree, normaliseCalls } from "../src/free.js";
import { FundData } from "../src/tools.js";

const DIST = new URL("../../dist/", import.meta.url);
const local = async (url) => {
  const path = new URL(url.replace("https://example.test/", ""), DIST);
  return existsSync(path) ? { ok: true, status: 200, json: async () => JSON.parse(readFileSync(path, "utf8")) } : { ok: false, status: 404 };
};
const skip = !existsSync(new URL("data/funds.json", DIST)) && "no local build in dist/";

const fakeAI = (script) => {
  const calls = [];
  return { calls, run: async (model, params) => { calls.push(structuredClone(params)); return script(calls.length, params); } };
};

test("normaliseCalls handles flat, OpenAI-style and text-JSON tool calls", () => {
  assert.deepEqual(normaliseCalls({ tool_calls: [{ name: "get_fund", arguments: { code: 1 } }] }), [{ id: undefined, name: "get_fund", args: { code: 1 } }]);
  assert.deepEqual(normaliseCalls({ tool_calls: [{ id: "c1", type: "function", function: { name: "search_funds", arguments: '{"query":"axis"}' } }] }),
    [{ id: "c1", name: "search_funds", args: { query: "axis" } }]);
  assert.deepEqual(normaliseCalls({ response: '{"name": "search_funds", "parameters": {"query": "sbi small"}}' }),
    [{ id: undefined, name: "search_funds", args: { query: "sbi small" } }]);
  assert.deepEqual(normaliseCalls({ response: "Plain answer." }), []);
  assert.deepEqual(normaliseCalls({ tool_calls: [{ name: "rm_rf", arguments: {} }] }), []);  // unknown tools dropped
});

test("tool loop: search, then fund details, then an answer", { skip }, async () => {
  const data = new FundData("https://example.test", local);
  const ai = fakeAI((n, p) => {
    if (n === 1) return { response: null, tool_calls: [{ name: "search_funds", arguments: { query: "parag parikh flexi" } }] };
    if (n === 2) {
      const found = JSON.parse(p.messages.at(-1).content).results[0];
      return { tool_calls: [{ id: "x", type: "function", function: { name: "get_fund", arguments: JSON.stringify({ code: found.code }) } }] };
    }
    const fund = JSON.parse(p.messages.at(-1).content);
    return { response: `Pranaam! ${fund.name} returned ${(fund.returns["5y"] * 100).toFixed(1)}% a year over 5 years.` };
  });
  const reply = await answerFree(ai, "m", "SYS", [{ role: "user", content: "How has Parag Parikh Flexi Cap done?" }], data);
  assert.match(reply, /Parag Parikh Flexi Cap Fund - Direct Growth returned \d+\.\d% a year/);
  assert.equal(ai.calls.length, 3);
  assert.equal(ai.calls[0].messages[0].role, "system");
  assert.equal(ai.calls[2].messages.at(-1).role, "tool");
  assert.equal(ai.calls[2].messages.at(-1).tool_call_id, "x");
  assert.ok(ai.calls[0].tools.every((t) => t.name && t.parameters));
});

test("daily allowance used up -> QuotaError", async () => {
  const ai = { run: async () => { throw new Error("4006: you have used up your daily free allocation of 10,000 neurons"); } };
  await assert.rejects(answerFree(ai, "m", "SYS", [{ role: "user", content: "hi" }], null), QuotaError);
});

test("a tool error is reported back to the model, not thrown", { skip }, async () => {
  const data = new FundData("https://example.test", local);
  const ai = fakeAI((n, p) => n === 1
    ? { tool_calls: [{ name: "get_fund", arguments: { code: 1 } }] }
    : { response: JSON.parse(p.messages.at(-1).content).error });
  assert.match(await answerFree(ai, "m", "SYS", [{ role: "user", content: "fund 1?" }], data), /no scheme with code 1/);
});
