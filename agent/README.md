# Kundli Baba: the Fund Kundli assistant

A Cloudflare Worker that answers questions about Indian mutual funds. The model answers using four tools that read
the site's own published data (`data/funds.json` and `data/nav/<code>.json`):

| Tool | What it does |
|---|---|
| `search_funds` | Find schemes by name, fund house or category |
| `get_fund` | One scheme's returns, rank in its category, NAV and Direct/Regular twin |
| `top_funds` | Rank a category by 1-, 3-, 5- or 10-year return, or list all categories |
| `sip_calculator` | Replay a monthly SIP or lump sum on real NAVs, with the same maths as the site |

## Which AI answers

| | Free (default) | Claude (optional, paid) |
|---|---|---|
| Model | Cloudflare Workers AI, `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | `claude-opus-5-5` |
| Setup | Nothing: no API key | `npx wrangler secret put ANTHROPIC_API_KEY` |
| Cost | ₹0. The free plan includes 10,000 Neurons a day, about 40–60 questions. After that the chat says "come back tomorrow" until 05:30 IST. Nothing is billed. | About $0.03–0.08 per question |
| Quality | Good on simple lookups; can stumble on multi-step questions | Best |

To get more free questions a day with weaker answers, set `FREE_MODEL` to a smaller model such as
`@cf/meta/llama-3.1-8b-instruct-fp8-fast`. Check that the model supports function calling in the
[Workers AI catalogue](https://developers.cloudflare.com/workers-ai/models/).

To switch back from Claude to free, run `npx wrangler secret delete ANTHROPIC_API_KEY`.

## Safeguards

- **Not an adviser.** The system prompt forbids buy/sell/hold advice and any prediction. Every number must come
  from tool data, and rankings carry a past-performance caveat.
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
npm test                         # tool and tool-loop tests against a local build in ../dist
cp .dev.vars.example .dev.vars   # local origin, plus an optional Claude key
npm run dev                      # Worker on http://127.0.0.1:8787. Workers AI calls use your account's allowance.
```

Logs (`npx wrangler tail`) show errors and, for Claude, the token usage of each call.
