// The free path: data lookup from the chat (plan.js) and the figure-checked answer (free.js), against a local
// build in ../dist and a scripted fake model (no Cloudflare account needed).
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { QuotaError, answerFree } from "../src/free.js";
import { checkFigures, dropGreeting, findFunds, gather, rankRequest, sipRequest, tidyLinks, tidyReply } from "../src/plan.js";
import { FundData } from "../src/tools.js";

const DIST = new URL("../../dist/", import.meta.url);
const local = async (url) => {
  const path = new URL(url.replace("https://example.test/", ""), DIST);
  return existsSync(path) ? { ok: true, status: 200, json: async () => JSON.parse(readFileSync(path, "utf8")) } : { ok: false, status: 404 };
};
const skip = !existsSync(new URL("data/funds.json", DIST)) && "no local build in dist/";
const data = new FundData("https://example.test", local);
const user = (content) => [{ role: "user", content }];
const cc = (content) => ({ choices: [{ message: { role: "assistant", content } }] });
const fakeAI = (replies) => {
  const calls = [];
  return { calls, run: async (model, params) => { calls.push(structuredClone(params)); return cc(replies[calls.length - 1] ?? replies.at(-1)); } };
};

test("finds funds the way people type them", { skip }, async () => {
  const { list } = await data.load();
  const one = (q) => findFunds(list, q)[0]?.name;
  assert.equal(one("How has Parag Parikh Flexi Cap direct done over 5 years?"), "Parag Parikh Flexi Cap Fund - Direct Growth");
  assert.equal(one("parag parikh flexicap"), "Parag Parikh Flexi Cap Fund - Direct Growth");
  assert.equal(one("sbi small cap regular plan"), "SBI Small Cap Fund - Regular Growth");
  assert.equal(one("10k SIP in SBI Small Cap Fund since 2020"), "SBI Small Cap Fund - Direct Growth");
  assert.equal(one("HDFC mid cap returns"), "HDFC Mid Cap Fund - Direct Growth");
  const two = findFunds(list, "compare parag parikh flexi cap and hdfc flexi cap").map((f) => f.name);
  assert.deepEqual(two.slice(0, 2).sort(), ["HDFC Flexi Cap Fund - Direct Growth", "Parag Parikh Flexi Cap Fund - Direct Growth"]);
  assert.deepEqual(findFunds(list, "what is xirr and how is it different from cagr"), []);
  assert.deepEqual(findFunds(list, "which small cap fund is best"), []);   // no fund house named
});

test("reads SIP requests", () => {
  assert.deepEqual(sipRequest("What would a 10000 rupees monthly SIP since January 2020 be worth?"),
    { amount: 10000, start: "2020-01", years: null, lump_sum: false });
  assert.deepEqual(sipRequest("₹5k a month for the last 3 years"), { amount: 5000, start: null, years: 3, lump_sum: false });
  assert.deepEqual(sipRequest("1 lakh lump sum in 2018"), { amount: 100000, start: "2018-01", years: null, lump_sum: true });
  assert.deepEqual(sipRequest("Rs 2,500 SIP from Mar 2021"), { amount: 2500, start: "2021-03", years: null, lump_sum: false });
  assert.equal(sipRequest("how has it done over 5 years?"), null);
});

test("reads ranking requests", () => {
  assert.deepEqual(rankRequest("Top 3 small cap funds by 5 year returns?"), { category: "Small Cap Fund", period: "5y", limit: 3, plan: "Direct" });
  assert.deepEqual(rankRequest("best performing ELSS over 10 years"), { category: "ELSS (Tax Saver)", period: "10y", limit: 5, plan: "Direct" });
  assert.equal(rankRequest("best large and mid cap funds")?.category, "Large & Mid Cap Fund");
  assert.equal(rankRequest("what is a small cap fund"), null);
});

test("figure check: only figures present in the data (or the user's words) pass", () => {
  const lines = ["Data as of 2026-12-04.", "FUND: X | returns a year: 5y 12.5% | SIP: invested ₹8,40,000, worth ₹14,89,779"];
  assert.ok(checkFigures("It returned 12.5% a year; ₹8,40,000 became ₹14,89,779.", lines, "10000 sip"));
  assert.ok(checkFigures("Your ₹10,000 monthly SIP...", lines, "10000 sip"));
  assert.ok(!checkFigures("It returned 19.2% a year.", lines, ""));
  assert.ok(!checkFigures("It is worth ₹15,20,000.", lines, ""));
});

test("gather: fund page, SIP and a follow-up question", { skip }, async () => {
  const g = await gather(data, user("₹10,000 SIP in SBI Small Cap since Jan 2020?"), null);
  assert.match(g.lines.join("\n"), /FUND: SBI Small Cap Fund - Direct Growth/);
  const costs = g.lines[1].match(/expense ratio (\d\.\d\d)% a year \| fund size (₹[\d,]+) crore/);
  assert.ok(costs, "FUND line carries expense ratio and fund size");
  assert.ok(checkFigures(`Its expense ratio is ${costs[1]}% and it manages ${costs[2]} crore.`, g.lines, ""));
  assert.match(g.lines.join("\n"), /SIP: ₹10,000 a month in SBI Small Cap Fund - Direct Growth from 2020-01-01 to .*invested ₹/);
  const page = await gather(data, user("Read this fund's kundli"), { code: 122639 });
  assert.match(page.lines[1], /^FUND: Parag Parikh Flexi Cap Fund - Direct Growth/);
  const follow = await gather(data, [...user("How is HDFC Mid Cap doing?"), { role: "assistant", content: "..." }, ...user("and over 10 years?")], null);
  assert.match(follow.lines[1], /^FUND: HDFC Mid Cap Fund - Direct Growth/);
  const top = await gather(data, user("Top 3 small cap funds by 5 year returns?"), null);
  assert.equal(top.lines.filter((l) => /^\d\. /.test(l)).length, 3);
  assert.deepEqual((await gather(data, user("What is XIRR?"), null)).lines, []);
});

test("a correct reply goes through; the model sees DATA in the last user message", { skip }, async () => {
  const g = await gather(data, user("parag parikh flexi cap 5 year return"), null);
  const r5 = g.lines[1].match(/5y (\d+\.\d%)/)[1];
  const ai = fakeAI([`Pranaam! Over 5 years it returned ${r5} a year.`]);
  const reply = await answerFree(ai, "m", user("parag parikh flexi cap 5 year return"), data, null);
  assert.match(reply, new RegExp(r5.replace(".", "\\.")));
  assert.match(reply, /^Over 5 years/, "the repeated greeting is removed");
  assert.equal(ai.calls.length, 1);
  assert.match(ai.calls[0].messages.at(-1).content, /DATA \(the only source/);
  assert.equal(ai.calls[0].tools, undefined);
});

test("a made-up figure is retried once, then replaced by a summary of the data", { skip }, async () => {
  const ai = fakeAI(["It returned 99.9% a year!", "Still 99.9%."]);
  const reply = await answerFree(ai, "m", user("parag parikh flexi cap 5 year return"), data, null);
  assert.equal(ai.calls.length, 2);
  assert.doesNotMatch(reply, /99\.9/);
  assert.match(reply, /Here is what the data says[\s\S]*Parag Parikh Flexi Cap Fund - Direct Growth[\s\S]*\[open its page\]\(https:\/\/example\.test\/fund\//);
});

test("concept questions pass; fund figures with no data are refused", { skip }, async () => {
  assert.match(await answerFree(fakeAI(["XIRR is the annualised return across dated cash flows."]), "m", user("What is XIRR?"), data, null), /annualised/);
  const reply = await answerFree(fakeAI(["Axis Bluechip Fund returned 14% a year."]), "m", user("tell me about some fund"), data, null);
  assert.match(reply, /won't guess/);
});

test("daily allowance used up -> QuotaError", { skip }, async () => {
  const ai = { run: async () => { throw new Error("4006: you have used up your daily free allocation of 10,000 neurons"); } };
  await assert.rejects(answerFree(ai, "m", user("hi"), data, null), QuotaError);
});

test("dropGreeting removes only an opening greeting", () => {
  assert.equal(dropGreeting("Pranaam, the expense ratio is 0.68%."), "The expense ratio is 0.68%.");
  assert.equal(dropGreeting("🙏 Pranaam! Here it is."), "Here it is.");
  assert.equal(dropGreeting("Pranaam ji — SIP means monthly investing."), "SIP means monthly investing.");
  assert.equal(dropGreeting("Namaste, dear seeker. XIRR is..."), "XIRR is...");
  assert.equal(dropGreeting("A SIP is a monthly investment. Pranaam."), "A SIP is a monthly investment. Pranaam.");
  assert.equal(dropGreeting("Pranaam"), "Pranaam");
});

test("tidyLinks: links read as words, never a raw address", () => {
  const u = "https://fundkundli.in/fund/sbi-small-cap-fund-direct-growth-125497/";
  assert.equal(tidyLinks(`Details at [${u}](${u}).`), `Details at [fund page](${u}).`);
  assert.equal(tidyLinks(`Details at ${u}.`), `Details at [fund page](${u}).`);
  assert.equal(tidyLinks(`See <${u}>`), `See [fund page](${u})`);
  assert.equal(tidyLinks("Ranking: https://fundkundli.in/category/equity-small-cap/"),
    "Ranking: [category page](https://fundkundli.in/category/equity-small-cap/)");
  assert.equal(tidyLinks(`More on its [Page](${u}).`), `More on its [fund page](${u}).`);
  assert.equal(tidyLinks(`Click [here](${u}).`), `Click [fund page](${u}).`);
  const good = `See the [SBI Small Cap page](${u}).`;
  assert.equal(tidyLinks(good), good);   // a worded link is left alone
  assert.equal(tidyLinks("No links here, 12.9% a year."), "No links here, 12.9% a year.");
  assert.equal(tidyReply(`Pranaam! It is at ${u}`), `It is at [fund page](${u})`);
});
