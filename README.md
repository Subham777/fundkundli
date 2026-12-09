# Fund Kundli

**[fundkundli.in](https://fundkundli.in): free analysis of every Indian mutual fund, from official AMFI data.**

Search any of ~4,000 open-ended funds and see:

- **Returns** over 1, 3, 5 and 10 years, with the fund's rank in its category
- **SIP calculator** on real daily NAVs: pick an amount and a start month, get the value today and your XIRR
- **Direct vs regular**: what the regular plan's commission has actually cost on the same SIP
- **Expense ratio and fund size** of every fund, against its category median (`pipeline/costs.py`, from AMFI's daily
  TER disclosures and quarterly average AUM; `python -m pipeline.fetch costs`)
- **Compare** up to four funds on one chart and one table
- **Category rankings** for every SEBI category, with what a ₹10,000/month SIP over 5 years became
- **Capital gains and tax harvesting** (`/capital-gains/`): import a CAS to see gains booked this financial year, the
  estimated tax, the ₹1.25 lakh allowance left and which units to sell to use it, all in the browser
  (`web/static/gains.js`; tax rules in `pipeline/gains.py`, to be reviewed every Budget)
- **Head-to-head pages** (`compare/<a>-vs-<b>/`) for ~200 popular pairs: calendar-year and rolling 3-year
  returns, worst fall, volatility and the same SIP in both (`pipeline/versus.py`)

No sign-up. Everything runs in your browser on static files.

The homepage's 3D fund universe (every fund with five years of history, placed by return, cost and size) is
`web/galaxy/galaxy.js`, bundled with three.js into `web/static/galaxy.js`, which is committed. After changing the
source, rebuild it with `cd web/galaxy && npm install && npm run build`. `app.js` loads it only when the section
comes near, so the rest of the page never waits for it.

## How it works

```
AMFI NAVAll.txt (daily)  +  AMFI NAV history (90-day chunks since 2013, ~5 GB raw)
        │  pipeline/fetch.py   polite, resumable, atomic downloads
        ▼
pipeline/amfi.py         parse; normalise two parallel category taxonomies; infer missing plan/option;
                         keep active open-ended growth plans; pair each direct plan with its regular plan
        ▼
DuckDB                   read the gzipped history in place, keep the ~4,000 funds, de-duplicate
                         (newest source wins), merge with the previous build  ->  data/nav.parquet
        ▼
pipeline/series.py       per fund: drop one-day data-entry spikes, back-adjust unit splits,
                         trailing CAGR, 5-year SIP, category ranks
        ▼
dbt/ (dbt-duckdb)        staging -> int_nav_clean -> marts, 27 tests, including one that reconciles
                         SQL returns with Python's for every fund; docs at /dbt/, marts at /data/marts/
        ▼
pipeline/quality.py      11 checks on tonight's data and against last night's -> /data-quality/;
                         a failing check opens a GitHub issue (pipeline/alert.py)
        ▼
dist/                    funds.json (search index), nav/<code>.json (delta-encoded, ~5x smaller),
                         a pre-rendered HTML page per fund and per category, sitemap.xml
        ▼
GitHub Pages / any CDN   static files: a traffic spike costs nothing and cannot take the site down
```

The browser does the interactive maths (SIP, XIRR, comparisons) with the same rules as the Python
pipeline, so pages need no server.

### Design decisions

- **Static over a server.** Every page is pre-rendered (good for search engines and first paint) and
  every calculation runs client-side. Serving 1 user or 1 million costs the same.
- **Growth plans only.** IDCW (dividend) NAVs drop at every payout, so returns computed from them are
  wrong. The site only shows plans whose NAV reflects total return.
- **Never guess.** Where AMFI lists two direct plans with identical names, the pair is left unmatched
  rather than guessed. A SIP month with no NAV within a week is skipped rather than bought late, and
  a 5-year SIP figure is only quoted when every month could be bought.
- **Clean, but visibly.** Spikes and splits are fixed with simple, tested rules; split adjustments are
  shown on the fund page.
- **Incremental daily runs.** The cleaned history is saved as a release asset; each night only the
  latest NAVs and the last 30 days of history are downloaded (to pick up AMFI's corrections). Stored rows
  are never pruned: a fund that drops off the list for a night keeps its history, and a run whose history
  shrank is not saved.
- **Checked every night.** The [data quality report](https://fundkundli.in/data-quality/) shows what each
  step kept, dropped and fixed, the checks and their trend. Checks warn rather than block the deploy, and a
  failure opens a GitHub issue labelled `data-quality`, closed again once they pass.

## Run it locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,dbt]"     # dbt is optional: without it the site builds without the warehouse layer
python -m pipeline.fetch latest
python -m pipeline.fetch history --since 2013-01-01   # ~5 GB, about 1.5 hours the first time
python -m pipeline.build
python -m http.server 8000 --directory dist             # http://localhost:8000
pytest -q
```

For a quick look, fetch a shorter history (`--since 2024-01-01`); long-period returns will show "–".

## Deploy

1. Push to GitHub.
2. **Settings → Pages → Source: GitHub Actions.**
3. Run the **Daily update** workflow once (Actions tab → Run workflow). The first run backfills
   history (~1.5 h); later runs take a few minutes. It then runs every night at about 00:45 IST (GitHub can start scheduled runs late).

The site is served at `https://<user>.github.io/<repo>/` until you add a domain.

### Custom domain and ads

1. Buy a domain and point it at GitHub Pages
   ([GitHub's guide](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site)),
   then set it under **Settings → Pages → Custom domain** and tick **Enforce HTTPS**.
2. Under **Settings → Secrets and variables → Actions → Variables**, add:
   - `SITE_URL`: `https://your.domain`
   - `ADSENSE`: your AdSense publisher ID, `ca-pub-…` (once AdSense gives you one)
3. Re-run the **Daily update** workflow. Pages now load AdSense Auto ads, `ads.txt` is served at the domain
   root, and the privacy page explains the ad cookies. Choose ad placements in the AdSense dashboard.

Without `ADSENSE`, the site has no ads and no third-party scripts.

### Weekly email (optional, Brevo)

Every nightly build writes the week's issue from the data (`pipeline/newsletter.py`): `newsletter/latest/email.html`,
its `meta.json`, and a web version at `/newsletter/`. The **Weekly newsletter** workflow sends the latest issue to your
Brevo list every Saturday at 09:00 IST (`pipeline/send_newsletter.py`). It refuses data more than 4 days old and never
sends the same week twice.

1. In Brevo: **Contacts → Lists**, create a list and note its ID.
2. **Contacts → Forms**, create a sign-up form for that list with **double opt-in** on. Under *Share*, copy the form
   URL (`https://xxxx.sibforms.com/serve/...`).
3. **Senders, domains & dedicated IPs**: authenticate the `fundkundli.in` domain (DNS records in GoDaddy) and add a
   sender such as `newsletter@fundkundli.in`. Gmail addresses as senders get flagged as spam.
4. **SMTP & API → API keys**: create a key.
5. In GitHub, **Settings → Secrets and variables → Actions**: secret `BREVO_API_KEY`; variables `NEWSLETTER_FORM`
   (the form URL), `BREVO_LIST_ID`, `NEWSLETTER_SENDER_EMAIL`, optionally `NEWSLETTER_SENDER_NAME`.
6. Run **Daily update** (adds the sign-up forms), then run **Weekly newsletter** by hand with `test_to` set to your
   address to get a test email first. Add yourself as a contact in Brevo if the test doesn't arrive.

### Broker referral links (optional)

List your referral links in [web/partners.json](web/partners.json) and push:

```json
[
  {"name": "Platform name", "url": "https://your-referral-link", "note": "One short line, optional"}
]
```

Each link appears, with a disclosure, on every fund page ("Invest in this fund", or "Switch to the direct plan" on a
regular plan) and on every calculator page, and the privacy page names the platforms. Links carry
`rel="sponsored"`. They are kept off the best-funds pages on purpose, so a paid link never sits next to a ranking.
An empty list (`[]`) shows nothing.

## AI assistant (optional)

`agent/` is a Cloudflare Worker that adds **Kundli Baba**, a chat assistant. It uses free Cloudflare Workers AI (or Claude, optionally) with tools over the
site's own data: fund search, returns and ranks, category rankings, and SIP replays. Any API key stays on the
server. Deploy steps, safeguards and costs are in [agent/README.md](agent/README.md). To turn the chat button on,
set the `AGENT_URL` repository variable.

## Roadmap

- Portfolio overlap between funds (from fund houses' monthly portfolio disclosures)
- Fund manager history
- Daily raw snapshots of AMFI's files, and a change history of scheme details (renames, category moves, fees)

## Data and disclaimer

NAV data © AMFI, from [amfiindia.com](https://www.amfiindia.com). This is an independent project, not
affiliated with AMFI or any fund house. For information only, not investment advice. Past returns do
not guarantee future returns.

## License

MIT
