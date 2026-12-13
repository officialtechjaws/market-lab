# Market Lab: an NSE market dashboard you run on your own computer

A free, open-source dashboard for the Indian stock market. It runs on **your** computer, fetches **public**
data, and does every calculation locally. Nobody sends you tips:
you look at the market and decide for yourself.

> **Educational software, not investment advice.** The authors are not SEBI-registered investment advisers or
> research analysts. Patterns, backtests and research notes are produced by fixed rules from public data and may be
> wrong or delayed. Backtests are not promises: past results do not predict future returns. You are responsible for
> every trade you take.

![Smart Money: every F&O stock's move since the open, the strongest and weakest stocks, sectors and live tiles](docs/smart-money.jpg)

<table><tr>
<td width="50%"><img src="docs/swing-chart.png" alt="Daily chart with the swing rules' past signals, stop and target boxes, and the current setup"><br><sub><b>Charts:</b> past signals of the swing rules with stop/target boxes, and where today's setup stands</sub></td>
<td width="50%"><img src="docs/research-note.png" alt="Plain-language company note: business, results, valuation"><br><sub><b>Research note:</b> what the company does in plain words, quarterly results and valuation from NSE filings</sub></td>
</tr></table>

![Sector Map: which sectors are beating Nifty today](docs/sector-map.jpg)

⭐ **If this helps you, please star the repo.** It helps other traders find it.

## Quick start (no coding needed)

**You do not need Claude or any AI subscription.** No paid account of any kind. This is ordinary free software that runs on your own computer.

**What you need**
- Any Windows, Mac or Linux computer with an internet connection
- **Python** (free) from [python.org/downloads](https://www.python.org/downloads/)
  - On Windows, tick **"Add python.exe to PATH"** at the bottom of the installer
- About **1 GB** of free disk space, and **10-20 minutes** for the first setup

**Windows**
1. Click the green **Code** button at the top of this page, then **Download ZIP**
2. Right-click the ZIP file and choose **Extract All**
3. Open the **extracted** folder (not the ZIP itself) and double-click **`install.bat`**. The first run takes 10-20 minutes; keep the window open
   - If a blue **"Windows protected your PC"** box appears, click **More info**, then **Run anyway**. It shows for any script downloaded from the internet
   - If it says Python was not found, install Python from python.org with **"Add python.exe to PATH"** ticked, then run `install.bat` again
4. When it finishes, double-click **`run.bat`**. The dashboard opens in your browser at **http://localhost:8810**

**Mac**
1. Click **Code**, then **Download ZIP**, then double-click the ZIP to unpack it
2. Open **Terminal** (press Cmd+Space, type "Terminal") and run:
   ```bash
   cd ~/Downloads/market-lab-main
   bash install.sh
   ```
3. After that, start it any time with:
   ```bash
   cd ~/Downloads/market-lab-main && bash run.sh
   ```

The dashboard keeps running while the window (or Terminal) stays open, and prices update on their own.
To refresh the history and re-run the backtest, run `install.bat` (Windows) or `bash install.sh` (Mac) again.

## Live prices: free, or your own Angel One API

At the very top of the dashboard you choose where prices come from: **Free data** (delayed) or **your own Angel One API** (real-time). Click either one.

![The Live prices bar at the top of the dashboard: Free data or your own Angel One API](docs/live-prices-bar.jpg)

[![Watch the 2-minute tutorial: free data or your own Angel One API](docs/live-prices-tutorial.jpg)](docs/live-prices-tutorial.mp4)

▶ **[Watch the tutorial video (2 min)](docs/live-prices-tutorial.mp4)**

| | 1. Free public data (default) | 2. Your own Angel One SmartAPI |
|---|---|---|
| Account needed | None | An Angel One demat account (SmartAPI itself is free) |
| Where prices come from | [Yahoo Finance](https://finance.yahoo.com/) (charts, intraday candles) and the [NSE website](https://www.nseindia.com/) (quotes, index lists, filings) | Angel One's WebSocket feed, straight from the exchange |
| How fresh | Fetched every few seconds; can be a few seconds to a minute or more behind | Tick-by-tick, pushed to the page 4 times a second |
| Coverage | Everything on the page | About 500 stocks + Nifty, Bank Nifty, Fin Nifty, Midcap Select, Sensex on one connection |
| Limits | Public sites sometimes slow down or block heavy use | No Yahoo/NSE website limits |

**Benefits of using your own API:** real-time prices instead of delayed ones, Smart Money / Sector Map / charts move the
moment the price moves, today's 1-minute candles are built from real ticks, and nothing depends on public websites
that can slow down. The app only reads market data; it never places orders.

![The Live prices panel: free public data or your own Angel One API](docs/live-prices.jpg)

**How to get your Angel One keys (about 5 minutes)**
1. Log in at [smartapi.angelone.in](https://smartapi.angelone.in/) with your Angel One client code (sign up there once if asked).
2. Open **My Apps** → **Create an App** → choose **Market Feeds API**, any name, redirect URL `https://127.0.0.1`, save. Copy the **API key**.
3. Open [smartapi.angelone.in/enable-totp](https://smartapi.angelone.in/enable-totp), enter your client ID, PIN and the OTP, and copy the **text key shown under the QR code** (your TOTP secret).
4. In Market Lab, click **Your own Angel One API** at the top, paste the API key, client code, MPIN and TOTP secret, and click **Test & save**.

**Your keys are safe:** they are checked with a real Angel One login before anything is saved, and then stored only
on your computer in `data/settings.json`. They are sent to one place, Angel One's own login server; the page never
shows them again; the `data` folder is never uploaded to GitHub. Switch back to free data or delete your keys from the
same panel at any time.

## What's inside
- **Smart Money:** every F&O stock's move since the open, the waterfall of strongest and weakest stocks, sector chips,
  live tiles, and smart-money structure (break of structure, order blocks, fair-value gaps, liquidity sweeps).
- **Smart Money Replay:** pick any saved day and replay the tape minute by minute (Play, speed 1-8x, time slider).
  The 5-minute history grows every evening while the dashboard runs.
- **Sector Map:** which sectors are beating Nifty today, this week and this month; drill into a sector and its stocks.
- **Charts:** 1-minute to daily candles with the smart-money layers. Stock charts open on the daily view and show
  the swing rules' past signals with their stop and target boxes (you can switch this layer off).
- **Research note under every stock chart:** what the company does in plain words, results for the last quarters
  (from NSE filings), valuation against its sector, peers, which parts of the economy move it, and a strengths /
  weaknesses list built from the numbers.
- **Swing Lab:** a backtest of 23 swing strategies on 5 years of daily data **that you run yourself**, a radar of
  stocks whose pattern is forming, and what kind of stocks the rules worked best in, on your data.

## Install (once)
You need **Python 3.10 or newer** ([python.org/downloads](https://www.python.org/downloads/); on Windows tick
"Add Python to PATH").

**Mac / Linux**
```bash
git clone https://github.com/heysanjeevv/market-lab.git   # or: Code > Download ZIP
cd market-lab
bash install.sh
```

**Windows:** download the repository as ZIP (green *Code* button, *Download ZIP*), unzip it, and double-click
`install.bat`.

The installer creates a private Python environment inside the folder, installs four libraries (numpy, pandas,
tzdata, websocket-client), downloads about 5 years of daily prices for ~520 NSE stocks and indices, and runs the
backtest. It takes 10-20 minutes the first time.

## Run
- Mac / Linux: `bash run.sh`
- Windows: double-click `run.bat`

Then open **http://localhost:8810** (it opens by itself). Keep the window running while you use it.
Refresh the data and backtest any time with `.venv/bin/python -m lab.setup` (Windows: `.venv\Scripts\python -m lab.setup`).

## Data sources
NSE's public website (index members, quotes, company filings), Yahoo Finance (price history), Google News RSS
(headlines) and Wikipedia (company summaries), each fetched politely from your own computer for your own use. Optional: Angel One SmartAPI market data with **your own** keys (see Live prices above). Check each source's terms before using the data for anything else.

## Updating from an older version
Download the new ZIP, extract it, copy your old `data` folder into the new folder (keeps your history, backtest and
saved keys), then run `install.bat` (Windows) or `bash install.sh` (Mac) once: the new version needs one more library.

## AI Firm: backtesting + multi-agent trading for NSE (FYERS)

A FastAPI + Next.js app in `firm/` and `dashboard/`, built on top of Market Lab (which keeps working unchanged).

- **Backtesting**: write or upload a `Strategy(BaseStrategy)`; it runs in a locked sandbox on NSE data with Indian
  charges (STT, stamp duty, exchange, SEBI, GST), next-bar-open fills (no look-ahead), metrics, charts, a trade log
  with CSV export, run comparison, grid search and walk-forward.
- **Agents**: strategy agents and a Claude research agent only *propose* trades. A deterministic risk manager
  (daily loss limit, profit target on the total account, position/exposure/risk limits, market hours) decides
  REJECT / AUTO-APPROVE / ASK YOU. Only the execution agent calls the broker; every order is tagged with its agent id.
- **You stay in control**: approval queue in the dashboard and on Telegram (buttons), expired = rejected, a kill switch
  (dashboard, Telegram) that cancels everything, squares off and stops the agents, and a hash-chained audit log of every
  proposal, decision, approval and order.
- **Live dashboard**: real-time (WebSocket) overview, per-agent stats, orders/positions reconciled every minute,
  activity feed, phone layout.
- **Paper first**: paper broker by default. Live FYERS trading needs `MODE=live`, owner login (password + TOTP),
  the daily FYERS login, a saved backtest for every strategy, and a typed confirmation. A restart returns to paper.

### Quick start (your computer, paper)

```bash
cp .env.example .env            # set POSTGRES_PASSWORD
docker compose up -d --build    # postgres, redis, sandbox, api, dashboard
open http://localhost:3000      # API docs: http://localhost:8000/docs
```
Without Docker: `pip install -r requirements-firm.txt`, `uvicorn firm.api.main:app --port 8000` and
`cd dashboard && npm install && npm run dev` (SQLite in `data/firm.db`).

| Guide | |
|---|---|
| [docs/FIRM.md](docs/FIRM.md) | everything in the app, **how to write a strategy**, agents, Telegram setup |
| [docs/DEPLOY.md](docs/DEPLOY.md) | **VPS + static IP**, HTTPS, SEBI algo rules, FYERS app, daily routine, live checklist |
| [docs/demos/](docs/demos/) | what each build phase delivered, with screenshots and test results |

Tests: `pip install -e .[dev] && pytest` (Python 3.11+). Trading involves risk of loss; this software comes with no
warranty, and past backtest results do not predict future returns.

## License
MIT. See [LICENSE](LICENSE).
