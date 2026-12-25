# Currency Bot

A self-hosted Telegram bot for monitoring currency exchange rates, collecting long-term historical statistics, tracking personal exchange goals and portfolio P&L, and receiving market alerts.

## Features

- **24/7 Multi-Source Monitoring:** Polls public Telegram channels (without a userbot, e.g. `@obmen24Lviv`), Minfin auction & bank pages, and arbitrary static websites via pluggable providers (`sources.json` + `/sources`, `/add`, `/remove`).
- **New-Series USD Offset:** Automatically calculates new-series USD buy/sell rates with a configurable per-user offset (`/offset 0.10` or `/offset 0.10 0.15`).
- **Smart Exchange Goals (`/goal`, `/goals`):** Track target sell/buy prices (e.g. `/goal sell EUR 50` or `/goal buy USD_NEW 44.8`) with live distance-to-goal display, continuous follow-up alerts when rates improve further, and a one-tap close button.
- **Quick Inline Calculator:** Send plain messages like `1000 eur`, `500$`, or `50000 uah` directly in chat (or `/calc`) to convert amounts and compare against active goals.
- **Long-Term Statistics & Charts (`/stats`, `/chart`):** Two-step interactive currency -> period picker supporting `24h`, `7d`, `30d`, `6m`, `1y`, `2y`, `3y`, `all`, and arbitrary periods (`45d`, `18m`, `5y`), with dark-themed PNG charts rendered in memory.
- **Market Analysis (`/analyze USD|EUR|PLN`):** Combines local cash rates, exchanger spread, official NBU rate & 7d/30d trajectory (`bank.gov.ua`), cash-to-NBU premium, global `EUR/USD` cross-rate, live Ukrainian financial RSS headlines, and optional Gemini AI synthesis (`GEMINI_API_KEY`).
- **Portfolio Tracker (`/bag`):** Record holdings and entry prices (`/bag add 1000 EUR 47.50`) to track current UAH value and unrealized P&L.
- **Automated Alerts & Digests:**
  - Sharp step move (`±0.5%`) and cumulative daily move (`±1.0%`) alerts (`/alerts`)
  - 7-day & 30-day high/low extremum alerts (`/extremum`)
  - Scheduled morning/evening digests (`/digest on 09:00 19:30`)
- **Automated Backups, Logs & CSV Export:**
  - Safe online gzipped SQLite WAL backups (`data/backups/rates-YYYY-MM-DD_HHMM.db.gz`, 30-day retention) with automatic daily Telegram delivery to `ADMIN_CHAT_IDS` and on-demand `/backup`
  - Midnight-rotating file logs (`data/logs/currency_bot.log`, 30-day retention)
  - Excel-friendly UTF-8 BOM CSV export (`/export`)

## Project Structure

```text
currency-bot/
├── Dockerfile
├── docker-compose.yml
├── sources.json               # Seed data sources (Telegram, Minfin, websites)
├── .env.example               # Environment variable reference
├── src/currency_bot/
│   ├── __main__.py            # Entrypoint for `python -m currency_bot`
│   ├── main.py                # Bot runner, polling worker, backup & digest scheduler
│   ├── config.py              # Environment & seed source loader
│   ├── models.py              # Dataclasses for sources, rates, goals, portfolio, alerts
│   ├── storage.py             # SQLite persistence, auto-migrations, backups, CSV export
│   ├── parser.py              # Telegram channel post parser
│   ├── providers/             # Modular source providers (telegram, minfin, website)
│   ├── alerts.py              # Step, daily, extremum, and smart goal alert engine
│   ├── analytics.py           # NBU API + RSS news + optional Gemini market analysis
│   ├── calculator.py          # Natural-language currency calculator
│   ├── charts.py              # Matplotlib PNG chart renderer
│   ├── formatting.py          # Telegram HTML message formatters
│   └── handlers.py            # aiogram routers, commands, and inline keyboards
└── tests/                     # pytest unit test suite
```

## Quick Start (Docker — Recommended for Server)

```bash
# 1. Clone or copy the project onto your server
cd currency-bot

# 2. Configure environment variables
cp .env.example .env
nano .env   # Set BOT_TOKEN and ADMIN_CHAT_IDS (find your ID via /whoami)

# 3. Build and start in background
docker compose up -d --build

# 4. View live logs
docker compose logs -f
```

Persistent SQLite database, daily backups, and rotating logs are mounted in `./data`:
- `./data/rates.db`
- `./data/backups/rates-YYYY-MM-DD_HHMM.db.gz`
- `./data/logs/currency_bot.log`

## Local Development (Windows / Linux)

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\pip install -e ".[dev]"
# Linux:   ./.venv/bin/pip install -e ".[dev]"

cp .env.example .env
# Edit .env and set BOT_TOKEN & ADMIN_CHAT_IDS

# Run bot
python -m currency_bot

# Run test suite
pytest -v
```

## Bot Commands

| Command | Description |
|---|---|
| `/rate [source_id]` | Current exchange rates (all sources or detailed view) |
| `/goal <sell\|buy> <CCY> <rate> [note]` | Create a smart exchange goal (also accepts `здати` / `купити`) |
| `/goals` | View active goals and distance remaining |
| `/analyze [USD\|EUR\|PLN]` | Market analysis (NBU, spread, EUR/USD, news) |
| `/bag [add <amt> <CCY> <rate>]` | Portfolio holdings and live P&L |
| `/calc <amount> <CCY>` | Exchange calculator (or send `1000 eur` directly in chat) |
| `/stats [CCY] [period]` | Statistics (`1d`, `7d`, `30d`, `6m`, `1y`, `2y`, `3y`, `all`) |
| `/chart [CCY] [period]` | Render PNG rate chart |
| `/history [CCY] [N]` | Recent rate changes |
| `/digest [on\|off\|now\|HH:MM ...]` | Configure daily morning/evening summaries |
| `/offset [buy] [sell]` | Configure new-series USD offset |
| `/alerts [on\|off\|step% daily%]` | Configure sharp move alerts |
| `/extremum [on\|off]` | Toggle 7-day / 30-day high-low alerts |
| `/export [CCY]` | Download historical rates as CSV |
| `/backup` *(admin)* | Create and download a SQLite database backup |
| `/sources`, `/add`, `/remove` *(admin)* | Manage monitored channels and websites |
| `/compare [CCY]` | Compare rates across all enabled sources |
| `/whoami` | Show your Telegram chat ID and role |
| `/settings`, `/help` | View settings and command help |
