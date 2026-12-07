# Kundli Baba: the Fund Kundli assistant

A Cloudflare Worker that answers questions about Indian mutual funds from the site's own published data
(`data/funds.json` and `data/nav/<code>.json`), through four tools:

| Tool | What it does |
|---|---|
| `search_funds` | Find schemes by name, fund house or category |
| `get_fund` | One scheme's returns, rank in its category, NAV, expense ratio, fund size and Direct/Regular twin |
| `top_funds` | Rank a category by 1-, 3-, 5- or 10-year return, or list all categories |
| `sip_calculator` | Replay a monthly SIP or lump sum on real NAVs, with the same maths as the site |

## Which AI answers

**Free path.** Small open models call tools unreliably (they invent scheme codes or answer from memory), so on the
free path the Worker does the lookup itself (`src/plan.js`): it spots fund names, SIP requests and category
rankings in the question, runs the tools, and hands the results to the model as a DATA block. The model makes one
call and only writes the reply. Every % and ₹ figure in it is then checked against the DATA; a reply that fails is
retried once, then replaced by a plain summary of the data. A wrong number never reaches the screen. A format
note placed after the DATA asks for one figure per line; small models follow it far better than the system prompt.

Every reply, on either path, is tidied before it is shown (`tidyReply` in `src/plan.js`): the chat window greets
once, so a repeated opening "Pranaam" is dropped, and a link shown as a raw address becomes "fund page".

**Claude path.** Claude calls the four tools itself, so it handles open-ended and multi-step questions.

| | Free (default) | Claude (optional, paid) |
|---|---|---|
| Model | Cloudflare Workers AI, `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | `claude-opus-5-5` |
| Setup | Nothing: no API key | `npx wrangler secret put ANTHROPIC_API_KEY` |
| Cost | ₹0. The free plan includes 10,000 Neurons a day, roughly 100–200 questions. After that the chat says "come back tomorrow" until 05:30 IST. Nothing is billed. | About $0.03–0.08 per question |
| Quality | Good for one fund, a SIP, a category ranking or a concept; it can't chain lookups | Best |

To get more free questions a day with weaker answers, set `FREE_MODEL` to a smaller model such as
`@cf/meta/llama-3.1-8b-instruct-fp8-fast` (any chat model in the
[Workers AI catalogue](https://developers.cloudflare.com/workers-ai/models/) works; the figure check still applies).

To switch back from Claude to free, run `npx wrangler secret delete ANTHROPIC_API_KEY`.

## Safeguards

- **Not an adviser.** The system prompt forbids buy/sell/hold advice and any prediction. Every number must come
  from fund data (enforced by the figure check on the free path), and rankings carry a past-performance caveat.
- **Rate limits.** 6 messages per minute per IP address, and 20 per minute across the whole site
  (`wrangler.toml`).
- **Input limits.** Up to 20 chat messages, 1,500 characters per user message, and a few model calls per reply.
- **Origin check.** Only `ALLOWED_ORIGINS` gets a reply.

## Deploy

```bash
cd agent
npm install
npx wrangler login     # free Cloudflare account
npx wrangler deploy    # prints https://fundkundli-agent.<you>.workers.dev
```

Then set the repository variable `AGENT_URL` to that URL and re-run the "Daily update" workflow. The Kundli Baba
button appears on every page. If `AGENT_URL` is unset, the site has no chat.

## Develop

```bash
npm test                         # tool, lookup and figure-check tests against a local build in ../dist
cp .dev.vars.example .dev.vars   # local origin, plus an optional Claude key
npm run dev                      # Worker on http://127.0.0.1:8787. Workers AI calls use your account's allowance.
```

Logs (`npx wrangler tail`) show errors and, for Claude, the token usage of each call.
