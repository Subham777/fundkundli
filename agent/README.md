# Kundli AI: the Fund Kundli assistant

A Cloudflare Worker that answers questions about Indian mutual funds. Claude
(`claude-opus-5-5` by default) answers from four tools that read the site's own published data
(`data/funds.json` and `data/nav/<code>.json`):

| Tool | What it does |
|---|---|
| `search_funds` | Find schemes by name, fund house or category |
| `get_fund` | Returns, category rank, NAV and the Direct/Regular twin of one scheme |
| `top_funds` | Rank a category by 1/3/5/10-year return, or list categories |
| `sip_calculator` | Replay a monthly SIP or lump sum on real NAVs (same maths as the site) |

The API key stays in the Worker. The browser sends only the chat text. Chats aren't stored anywhere.

## Safeguards

- **Not an adviser.** The system prompt forbids buy/sell/hold advice, requires tool data for every number, and
  adds a past-performance caveat to rankings.
- **Rate limits.** 6 messages per minute per IP address, and 40 per minute across the whole site
  (`wrangler.toml`).
- **Input limits.** Up to 20 chat messages, 1,500 characters per user message, and 6 model calls per reply.
- **Origin check.** Only `ALLOWED_ORIGINS` gets a reply.
- **Spending cap.** Also set a monthly spend limit in the Anthropic Console. It is the hard cap.

## Deploy

```bash
cd agent
npm install
npx wrangler login                          # free Cloudflare account
npx wrangler secret put ANTHROPIC_API_KEY   # paste the key when asked
npx wrangler deploy                         # prints https://fundkundli-agent.<you>.workers.dev
```

Then set the repository variable `AGENT_URL` to that URL and re-run the "Daily build" workflow. The chat
button appears on every page. If `AGENT_URL` is unset, the site has no chat.

## Develop

```bash
cp .dev.vars.example .dev.vars   # add your key
npm run dev                      # Worker on http://127.0.0.1:8787
npm test                         # tool tests against a local build in ../dist
# in the repo root:
python -m pipeline.build --agent-url http://127.0.0.1:8787/
python -m http.server 8001 --directory dist
```

## Cost

Each answer typically makes 2–3 model calls. The system prompt and tools are cached.

| `MODEL` | Approximate cost per question |
|---|---|
| `claude-opus-5-5` (default) | $0.03–0.08 |
| `claude-haiku-5-5` | Under $0.005 |

To switch models, change `MODEL` in `wrangler.toml` and redeploy. Logs (`npx wrangler tail`) print token usage
for each call.
