// Runs the agent's tools against a locally built site (../dist). Build it first: python -m pipeline.build
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { FundData, runTool, xirr } from "../src/tools.js";

const DIST = new URL("../../dist/", import.meta.url);
const local = async (url) => {
  const path = new URL(url.replace("https://example.test/", ""), DIST);
  return existsSync(path)
    ? { ok: true, status: 200, json: async () => JSON.parse(readFileSync(path, "utf8")) }
    : { ok: false, status: 404 };
};
const data = new FundData("https://example.test", local);
const skip = !existsSync(new URL("data/funds.json", DIST)) && "no local build in dist/";

test("xirr of a simple doubling over one year", () => {
  assert.ok(Math.abs(xirr([[0, -100], [365, 200]]) - 1) < 1e-6);
});

test("search, get_fund, top_funds, sip_calculator", { skip }, async () => {
  const s = await runTool(data, "search_funds", { query: "parag parikh flexi" });
  const f = s.results[0];
  assert.match(f.name, /Parag Parikh Flexi Cap/i);
  assert.equal(f.plan, "Direct");

  const g = await runTool(data, "get_fund", { fund: "parag parikh flexi cap direct" });
  assert.equal(g.code, f.code);
  assert.ok(g.twin && g.twin.plan === "Regular");
  assert.ok(g.rankInCategory["5y"].rank >= 1);
  assert.match(g.url, /\/fund\/.+\/$/);
  assert.ok(g.expenseRatio > 0 && g.expenseRatio < 0.03, "expense ratio is a decimal a year");
  assert.ok(g.aumCrore > 100, "fund size in crore");

  const cats = await runTool(data, "top_funds", {});
  assert.ok(cats.categories.length > 20);
  const top = await runTool(data, "top_funds", { category: "small cap", period: "3y", limit: 5 });
  assert.equal(top.top.length, 5);
  assert.ok(top.top[0].r3 >= top.top[4].r3);

  const sip = await runTool(data, "sip_calculator", { fund: String(f.code), amount: 10000, start: "2020-01" });
  assert.ok(sip.invested > 0 && sip.value > 0 && sip.xirr > 0);
  console.log(JSON.stringify(sip));
  await assert.rejects(runTool(data, "get_fund", { fund: "1" }), /no fund matches/);
  const reg = await runTool(data, "get_fund", { fund: "Parag Parikh Flexi Cap Fund Regular Growth" });
  assert.equal(reg.plan, "Regular");
  assert.match((await runTool(data, "get_fund", { fund: "SBI Small Cap Fund" })).name, /^SBI Small Cap Fund - Direct/);
  await assert.rejects(runTool(data, "top_funds", { category: "zzz" }), /unknown category/);
});
