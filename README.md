# FX Desk scanner (backend)

**Before you upload these files, run `migration-2.sql` in Supabase (SQL Editor). The new scanner writes columns that only exist after it.**

The scanner watches the market all day, Monday to Friday, and sends signals. It only reads prices and never trades.
Pick ONE place to run it:

## Keeping it free (important)
GitHub gives unlimited free minutes to PUBLIC repositories, but only about 2,000 a month to PRIVATE ones. The timetable in `.github/workflows/scanner.yml` (every 5 minutes, all weekday) uses about 6,300 minutes a month. So pick one:
- **Make the scanner repository PUBLIC** (repo Settings, General, bottom of the page, Change visibility). Your keys stay safe because they live in Actions secrets, not in the files. The strategy code becomes visible to everyone.
- **Or keep it private** and change the schedule line to `"*/15 6-20 * * 1-5"` (every 15 minutes, 7am to 9pm Nigeria time). That uses about 1,300 minutes and fits. Five-minute signals will then be seen late or missed.

## A0. GitHub Actions (FREE: best for your testing month)
Costs nothing. GitHub runs `python worker.py --once` for you on a timer: every 5 minutes from 1pm to 5pm Nigeria time (Monday to Friday), and once an hour the rest of the day. That fits inside GitHub's free minutes for a private repository.
1. Put these files in a private GitHub repository. The folder `.github/workflows/scanner.yml` must be included. If a drag-and-drop upload skips it, use Add file > Create new file, type the name `.github/workflows/scanner.yml`, and paste the file's text.
2. In the repository: Settings > Secrets and variables > Actions > New repository secret. Add `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` (and optionally `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).
3. Open the Actions tab, pick "scanner", press **Run workflow**. The first run tests every strategy and takes a few minutes. Open the run to read its log.
4. On your website, Home, press **Start scanner**. Until you do, every run stops straight away.
The scanner also publishes an untested watch lane: setups from strategies that have NOT passed the test yet, marked Untested watch (approved=false) and hidden on the site until Show untested watch is tapped, so you have something to watch and measure. Approved signals publish 07:00-21:00 UTC, max 10 a day (a discipline ceiling, not a quota: quality gates decide how many actually drop), 1 open per pair, after passing the rating bar (train PF 1.05, exam PF 1.15, overall PF 1.1, min 25 exam trades, 1 probation pass). Watch uses the same 07:00-21:00 UTC session as approved, and news never blocks either lane (high-impact events are info only), with economic dedupe, cooldown, max 10 watch signals a day and 1 open per pair, and it never auto-trades or uses approved cap slots. It is ON by default; set `WATCH_LANE` to `no` in the scanner environment to turn it off (legacy `SEND_UNAPPROVED=no` also turns it off).
Good to know: GitHub can start scheduled runs a few minutes late, and sometimes skips one, so a 5-minute signal can arrive late. If Yahoo ever blocks GitHub's servers, run the scanner on your own PC instead (section B).

## A. Railway (paid, about $5 a month)
1. Put these files in a new PRIVATE GitHub repository (on github.com: New repository, then "uploading an existing file", then drag in everything from this folder).
2. railway.com: sign in with GitHub, New Project, Deploy from GitHub repo, pick that repository.
3. Open the service's Variables tab and add:
   - `SUPABASE_URL` = your Supabase Project URL
   - `SUPABASE_SERVICE_KEY` = the service_role key (secret: only ever type it into Railway, never into the website or GitHub)
   - `FEED` = `yahoo`
   - optional: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (run `python telegram_setup.py` on your PC to find them)
4. It deploys and starts by itself (`railway.json` already says how). Open the Logs tab. You should see "Scanner started in ONLINE (Supabase) mode".
5. On your website, Home, press Start scanner.
Cost: Railway's docs list a one-time $5 trial credit, then a free plan with $1 of credit a month, then Hobby at $5 a month. An always-on scanner needs roughly the Hobby plan. A card may be required.

## A2. Render (works too, costs a little more)
1. Same private GitHub repository as above.
2. render.com: New, then **Background Worker** (NOT Web Service, which expects a website and sleeps when idle).
3. Pick the repository. Runtime Python. Build command `pip install -r requirements.txt`. Start command `python worker.py`. Instance type **Starter** (about $7 a month; the Free type sleeps and cannot keep a scanner running).
4. Environment variables: the same three as Railway (`SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `FEED=yahoo`).
5. Create, then watch the Logs. Or use New > Blueprint, which reads `render.yaml` and asks you for the two secret values.

## A3. Render CRON JOB (runs every minute, usually the cheapest)
Use this instead of a Background Worker if you want Render to start the scanner by itself every minute.
1. render.com: New, then **Cron Job**. Pick the repository. Runtime Python.
2. Build command: `pip install -r requirements.txt`
3. **Command: `python worker.py --once`**   Schedule: `* * * * *`
4. Environment variables: `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `FEED=yahoo`, and `PYTHON_VERSION=3.11.9`.
5. The first run tests every strategy and takes a few minutes; later runs reuse the saved results and finish in seconds. A run only looks at the market in the 3 minutes after a candle closes, so most runs just report "alive" and stop. Duplicate signals are blocked by the database.
6. Do NOT use the plain command `python worker.py` in a cron job. That version never finishes.

## B. Your own PC, no website (LOCAL mode)
Leave SUPABASE_URL empty. Run `pip install -r requirements.txt`, then `python telegram_setup.py`, then double-click `start-scanner.bat`. Signals go to Telegram and to the `data` folder (`signals.csv` opens in Excel). The PC must stay on.

## C. A Windows or Linux server
See the steps further down.

---

Do this AFTER the database (supabase-setup.sql) and the website are set up.

## What is here
- `worker.py`: the SCANNER. It watches the market and sends signals to the website. It only reads prices and never trades.
- `test_*.py`: checks that the code works.
- `bot.py`, `engine.py`, `broker.py`: the trading bot. It needs MT5, so it runs on a Windows PC, not on this VPS. Members and you get it from the website (Profile > Bot access).

## Setup on a WINDOWS VPS (no MT5 needed to start)
1. Install Python 3.11 or newer from python.org. On the first screen, tick "Add python.exe to PATH".
2. Copy `fx-desk-backend.zip` to the VPS (copy and paste works through Remote Desktop). Right-click it, Extract All, for example into `C:\fxdesk`.
3. Open the `fx-desk-backend` folder, click the address bar at the top, type `cmd` and press Enter. A black window opens in that folder.
4. In the black window run: `pip install -r requirements.txt`
5. Make a copy of `.env.example` and name it `.env`. Open it with Notepad and fill in `SUPABASE_URL` and `SUPABASE_SERVICE_KEY`. Leave `FEED=yahoo`.
6. In the black window run: `python test_scanner.py` (it should end with "all scanner tests passed").
7. Double-click `start-scanner.bat`. A window opens and keeps the scanner running. Leave it open.
8. On the website: Home > Start scanner. The first start backtests everything and takes a few minutes.

### Keeping it running
- When you leave the VPS, close Remote Desktop with the X at the top (Disconnect). Never choose Sign out or Shut down, because that stops the scanner.
- To start it by itself after a reboot: open Task Scheduler > Create Basic Task > trigger "When the computer starts" > action "Start a program" > pick `start-scanner.bat`. Tick "Run whether user is logged on or not".

## Setup on a LINUX VPS (copy and paste these in your terminal, one block at a time)
Upload `fx-desk-backend.zip` to the VPS first (WinSCP, or the SFTP tab in Termius), into `/opt/fxdesk`. Then:

    sudo apt update && sudo apt install -y python3-venv unzip
    cd /opt/fxdesk && unzip -o fx-desk-backend.zip
    cd fx-desk-backend
    python3 -m venv venv
    venv/bin/pip install -r requirements.txt

Create your settings file and fill it in (nano: arrows to move, Ctrl+O then Enter to save, Ctrl+X to exit):

    cp .env.example .env
    nano .env

Check everything works (it should end with "all scanner tests passed"):

    venv/bin/python test_scanner.py

Start it as a service that keeps running when you close the terminal, and restarts itself after a reboot:

    sudo cp fx-scanner.service /etc/systemd/system/
    sudo systemctl enable --now fx-scanner

Watch it run (Ctrl+C stops watching, NOT the scanner):

    sudo journalctl -u fx-scanner -f

Then on the website: Home > Start scanner. The first start backtests everything and takes a few minutes.

## Good to know
- The service key in `.env` is secret. It only lives on your VPS.
- Prices come from Yahoo Finance (free). They are close to your broker's, but not identical, so treat entries as approximate and use the distances to the stop and targets.
- Yahoo only gives about 2 months of 5-minute and 15-minute history and 2 years of 1-hour history. So fewer combinations pass the test at first, mostly 1-hour ones. That is the safety check being strict, not a fault.
- To update: upload the new zip, run `unzip -o`, then `sudo systemctl restart fx-scanner`.

---

## What this version includes

**Pairs scanned (8):** EURUSD, USDCHF, USDCAD, USDJPY, AUDUSD, GBPUSD, NZDUSD, XAUUSD (gold).
Cross pairs such as EURJPY and GBPJPY are not included yet: their profit is in a second currency, and the dollar sizing does not convert it.

**Strategies (4):**
- Trend pullback: higher-timeframe trend, then a pullback to the 50 EMA.
- Structure retest: a swing break followed by a retest of that level.
- EMA cross scalp: fast 9/21 EMA cross in the direction of the trend.
- Fair value gap: a three-candle gap that price returns into, traded with the trend.

**Stop sizing (account_risk.py):** every stop is sized to a dollar budget, so one stop-out cannot wipe a small account.
- `ACCOUNT_USD` (default 10) and `RISK_PCT` (default 10) set the budget: $1 per trade by default.
- The stop is measured at 0.01 lots. If it costs more than the budget, it is pulled in.
- If it cannot be pulled in without going below half a candle, the signal is skipped.

**Timeframe agreement:** each signal records whether its higher timeframe, and the one above it, agree with the signal.

**AI (ai_client.py):** one client for any OpenAI-style provider. Set `AI_PROVIDER` (nvidia, mistral or custom), `AI_API_KEY`, `AI_MODEL` and, for custom providers, `AI_BASE_URL`.

**Scalper (scalper.py):** cluster scalper that runs on any MT5 broker through broker.py. Not yet connected to the live loop.

**Saving signals:** if a newer column is missing from the database, the signal still saves without it, and a warning says which migration to run.

## Database migrations (run in order in Supabase, all safe to repeat)
`migration-2.sql`, `migration-3.sql`, `migration-4.sql`, `migration-5.sql`, `migration-8.sql`, `migration-9.sql`, `migration-10.sql`, `migration-11.sql` (delivery plan: `signals.delivery` jsonb + MAE/hold profile on `strategy_stats`; until it runs, signals save without the plan and the scanner logs a warning).
