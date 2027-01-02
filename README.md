# Market Intelligence Terminal

A local, private intelligence terminal for the Indian stock market. It watches
the Telegram news channels you authorise (and exchange announcements if you switch them on), works out
which companies each story is about, scores how much it matters to **your**
holdings and watchlists (P1 to P4) separately from which way it points
(sentiment), and writes a nine-field report with a free local AI model.

Everything runs on your Windows laptop. Your news and notes are not sent to any online service. The optional
Zerodha Kite connection asks Zerodha for prices, so Zerodha sees which symbols you follow. The
Telegram account reader is strictly read-only, will use a separate Telegram
account (never your personal one), and stays off until you approve it (see
[SECURITY.md](SECURITY.md)).

If another app already uses the port, start with `--port`, for example
`python -m mit.cli serve --mock --port 8060`; the terminal says so if a port is taken.

> Status (1 Jan 2027): mock mode and the full pipeline are tested; live NSE and
> public-channel reading reuse the stock-intel prototype's fetchers. BSE
> refused automated requests in earlier tests, so it is off by default. NSE is
> off by default too, because NSE's website terms prohibit automated collection.

## Quick start on Windows (PowerShell)

Python 3.10 or newer.

```powershell
git clone https://github.com/phani-de/market-intelligence-terminal.git
cd market-intelligence-terminal
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
python -m mit.cli serve --mock         # opens http://127.0.0.1:8050 with MOCK data
```

Mock mode replays saved NSE filings and saved public Telegram posts from 30-31
Dec 2026 through the real read-only reader, with two demo holdings (CUPID,
YESBANK) and a demo watchlist, in a separate `data/mock.db`. A striped MOCK DATA
banner is shown on every page. It never touches your real database.

## Live mode

```powershell
python -m mit.cli refresh-symbols      # NSE company list, once a day
python -m mit.cli serve                # live: only the sources you switch on
```

Then in the dashboard:

1. **Settings & Integrations**: switch on the public Telegram channels you want read
   (they are read through the public t.me preview, with no account). All are off
   at first, and so are NSE and BSE. Without an exchange source no story can be marked
   "Officially confirmed", and the industry of a company is not known.
2. **+ Add stock** (top of every page): search by company name or symbol, then add it to your holdings
   (optional quantity and price) or a watchlist. Zerodha Kite can fill in holdings and prices, read-only: see below. Full search needs `refresh-symbols`.

New stories arrive every 60 seconds (`MIT_POLL_SECONDS`), and the page updates by itself.

## Prices and holdings from Zerodha Kite (optional, read-only)

Needs a Zerodha account and a paid Kite Connect app (₹500 a month when checked on 1 Jan 2027).
The app can read prices, price history and your holdings. It refuses to send anything else, so it
can't place orders. Read the Kite part of SECURITY.md first.

1. At https://developers.kite.trade create an app on the **Connect** plan. Redirect URL:
   `http://127.0.0.1:8077/kite`. Leave the static IP setting empty.
2. Once: `python -m mit.kite.connect setup`, then type the API key and secret (typing stays hidden).
3. Every morning: `python -m mit.kite.connect login`, then log in on Zerodha's page. Zerodha ends each
   session at 6 AM the next day. A running dashboard notices the login by itself.

Zerodha's quantity and average price are shown instead of typed ones, which are kept.

## Free local AI (Ollama)

1. Install Ollama for Windows from https://ollama.com (free, open source).
2. In PowerShell: `ollama pull qwen2.5:7b` (a download of a few GB).
3. `python -m mit.cli check-ai` should say `available: True`.

With 8 GB of RAM a smaller model is kinder to the laptop:
`$env:MIT_OLLAMA_MODEL="qwen2.5:3b"` before `serve` (and `ollama pull qwen2.5:3b`).
Without a model the terminal still works: scoring, alerts and search run on
rules, and reports say the model isn't running.

The AI only writes reports for P1-P3 stories. Its guardrails: it sees only
stored text (never Telegram, the exchanges or a broker); any figure in its
answer that isn't in the source text makes that field "Unclear"; it
never links a price move to a story; a single
Telegram channel can never be "Officially confirmed".

## What you see

| Section | What it shows |
| --- | --- |
| Today | The opening page. First, what is new since you last pressed **Caught up**: your stocks, big market news, sectors, and a count of the rest, with one AI-written line for each of the five most important stories. Then the last 24 hours in short, news mood, the most important stories, news on your stocks, market-wide and industry news. Indices and India VIX come from Kite and stay empty without it |
| Live Market News | Every story, newest first, with time (IST), priority, sentiment, source reliability, companies and source; filters by priority, source and text |
| Breaking Alerts | Unseen alerts. News on your stocks (P1, P2) is listed story by story; other important market news (P3) is grouped into one alert. A story alerts again only if its priority rises or an exchange filing confirms it |
| My Stocks | Two subtabs, My Holdings and My Watchlist: a table of your stocks, what you need to know from the last 24 hours, and their news. Holdings: High or Critical news is P1, Medium is P2. Watchlist: Medium or higher is P2. Price, moves from 15 minutes to 1 month, and labels such as "New 1-year high" come from Kite and stay empty without it |
| My Stocks, several brokers | Shares at other brokers are added with **+ Add stock** (name the broker) or **Import from a broker** (a CSV file, or cells pasted from Excel). You check the list before it is saved. Quantities are added up and the average price is combined. **Paste many** fills a watchlist. Stocks only on BSE show BSE prices; add their company name once so their Telegram news is found |
| All-Market Opportunities | High or Critical news on other companies (P3) |
| Research Reports | Stock, rating, broker, price, target and upside found in PDF reports from your pinned channels or saved in `data\reports`, with a two-line summary; click a row for the full summary and the PDF. Summaries need the local AI |
| Screeners | Links to StockScans' ready-made screeners, sorted by purpose, and to the fundamentals and chart pages of your stocks. Links only: the app fetches and stores nothing from StockScans |
| AI Research Assistant | Questions answered from stored news only, with the items used |
| Company Intelligence | A company's news history and research memory |
| Market Overview | Nifty 50, Nifty Bank and India VIX from Kite; empty without it |
| Alert History | All alerts, searchable |
| Settings & Integrations | Sources, Telegram status, AI status, desktop notifications, audit log |

Click any story for its report: summary, affected companies and sectors,
sentiment, fundamental impact, potential trading impact (kept apart from any
observed reaction), importance, source reliability, AI confidence with
reasons, and what to watch next.

## How it fits together

```
mit/ingest/       NSE, BSE, public t.me preview fetchers
mit/telegram/     the sealed read-only account reader, its request guard, login tool, mock channels
mit/kite/         read-only Zerodha Kite: connection guard, login tool, prices, holdings, mock prices
mit/analysis/     company -> NSE symbol mapping, rule scorer, duplicate detection
mit/reports/      PDF and image text, stock calls in research reports, their summaries
mit/pipeline.py   store items, group them into stories, score P1-P4, raise alerts
mit/intel/        importance, sentiment, reliability, priority, timestamp checks
mit/ai/           model providers (Ollama, none, fake for tests), the six agents, assistant
mit/service.py    background polling and the AI queue
mit/api.py        FastAPI backend (127.0.0.1 only) and live updates
mit/web/          the dashboard (plain HTML, CSS, JavaScript)
mit/migrations/   numbered SQL migrations; an existing database is backed up before each upgrade
```

The architecture proposal and the security review are in the Claude Doc
"Market Intelligence Terminal: architecture proposal".

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest
```

266 tests: Telegram safety (every Telethon request type, private chats, disguised
requests and bypasses, allowlist, fail-closed drops, no secrets in logs,
.gitignore), local API protection, the
pipeline and P1-P4 rules, the AI guardrails with a fake model, migrations, the
API, and the rule scorer against hand-labelled sets from 30-31 Dec.

The tests never connect to the internet, and fail if Telethon is not installed.

## Settings (environment variables)

| Variable | Default | Meaning |
| --- | --- | --- |
| `MIT_PORT` | 8050 | Dashboard port (always 127.0.0.1); `--port` overrides it |
| `MIT_POLL_SECONDS` | 60 | Seconds between fetches in live mode |
| `MIT_AI_PROVIDER` | ollama | `ollama` or `none` |
| `MIT_OLLAMA_MODEL` | qwen2.5:7b | Any model you have pulled in Ollama |
| `MIT_USE_BSE` | off | `1` to try BSE (it refused automated requests in tests) |
| `MIT_PROXY` | none | HTTP proxy if your network cuts Python's connections |
| `MIT_TELEGRAM_ACCOUNT` | off | Only `approved`, after the SECURITY.md checklist, with the separate account |
