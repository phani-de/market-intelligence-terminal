# Market Intelligence Terminal

A local, private intelligence terminal for the Indian stock market. It watches
NSE and BSE announcements and Telegram news channels you authorise, works out
which companies each story is about, scores how much it matters to **your**
holdings and watchlists (P1 to P4) separately from which way it points
(sentiment), and writes a nine-field report with a free local AI model.

Everything runs on your Windows laptop. Nothing is sent to a paid service. The
Telegram account reader is strictly read-only, will use a separate Telegram
account (never your personal one), and stays off until you approve it (see
[SECURITY.md](SECURITY.md)).

If another app already uses the port, start with `--port`, for example
`python -m mit.cli serve --mock --port 8060`; the terminal says so if a port is taken.

> Status (1 Jan 2027): mock mode and the full pipeline are tested; live NSE and
> public-channel reading reuse the stock-intel prototype's fetchers. BSE
> refused automated requests in earlier tests, so it is off by default.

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
python -m mit.cli serve                # live: NSE + the channels you switch on
```

Then in the dashboard:

1. **Settings & Integrations**: switch on the public Telegram channels you want read
   (they are read through the public t.me preview, with no account). All are off
   at first.
2. **My Holdings**: add your positions (symbol, optional quantity and price). No broker is connected.
3. **My Watchlists**: create lists and add symbols.

New stories arrive every 60 seconds (`MIT_POLL_SECONDS`), and the page updates by itself.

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
answer that isn't in the source text makes that field "Unclear"; it never
reports a market reaction because no price source is connected; a single
Telegram channel can never be "Officially confirmed".

## What you see

| Section | What it shows |
| --- | --- |
| Live Market News | Every story, newest first, with time (IST), priority, sentiment, source reliability, companies and source; filters by priority, source and text |
| Breaking Alerts | Unseen P1-P3 alerts. One per story; a story alerts again only if its priority rises or an exchange filing confirms it |
| My Holdings | News per holding. High or Critical news on a holding is P1, Medium is P2 |
| My Watchlists | Medium or higher news on watchlist stocks is P2 |
| All-Market Opportunities | High or Critical news on other companies (P3) |
| AI Research Assistant | Questions answered from stored news only, with the items used |
| Company Intelligence | A company's news history and research memory |
| Market Overview | Empty until you authorise a market data source; never simulated numbers |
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
mit/analysis/     company -> NSE symbol mapping, rule scorer, duplicate detection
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

88 tests: Telegram safety (every Telethon request type, private chats, disguised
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
