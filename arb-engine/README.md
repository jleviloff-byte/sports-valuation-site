# arb-engine

A research and paper-trading system for sports arbitrage across US sportsbooks (read-only), Kalshi, and Polymarket US. Built 2026-12-01.

**Short version:** it works, it is paper-only (live orders are locked in code), and the evidence so far says the opportunity is not there. The verdict is provisional until an evening run. Read [`REPORT.md`](REPORT.md) and [`docs/research/SUMMARY.md`](docs/research/SUMMARY.md) before spending money.

## What was built

| Piece | Where | Notes |
|---|---|---|
| Research (4 reports + synthesis) | `docs/research/` | Arb math, Illinois books and fees, Kalshi and Polymarket US APIs, legal and tax. Sources inline. |
| Math library | `src/arb/math/` | Odds conversion, N-outcome `find_arb`, versioned fee models (Kalshi per-series, Polymarket US, Illinois per-book fees with stake exemptions), integer-contract sizing, depth walk, max profitable size. Property-tested with Hypothesis. |
| Venue connectors | `src/arb/venues/` | The Odds API (read-only, quota tracking, caching), Kalshi (public data + signed v2 order path), Polymarket US (public data + signed v2 order path). Token-bucket rate limits, backoff on 429/5xx. |
| Matching | `src/arb/matching/` | Team normalization (full pro tables + fuzzy college), time tolerance, confidence score, review queue, settlement-rule check (`RULES_MISMATCH` blocks automation). |
| Scanner | `src/arb/scanner/` | Polls, matches, detects, re-prices candidates on fresh full-depth books, logs every opportunity with persistence, logs near-miss distribution, emits manual bet slips, runs paper strategies. |
| Execution | `src/arb/execution/` | Paper and DEMO brokers. Paper fills walk the live book, charge each market's real fee, fill partially, and use up the liquidity they take. Strategy A (taker-taker, thinnest leg first, IOC, unwind any shortfall at the bid) and B (maker-taker; maker fills are simulated conservatively from the back of the queue). Prediction markets only. |
| Live lock | `src/arb/safety.py` | `LIVE_TRADING_ENABLED = False` in code. Every function that sends a real-money order checks it, raises, and logs the attempt. |
| Ledger | `src/arb/ledger/` | Append-only SQLite at `data/ledger.db`: trades, legs (with the book snapshot used for each fill), cash entries, settlements, marks. Settlement job, mark to market at mid and bid, $10,000 paper bankroll. |
| Risk | `src/arb/risk/` | Mode gating, per-arb cap, open-exposure cap, kill switch (file + CLI + dashboard). |
| Dashboard | `src/arb/dashboard/` | Local only (127.0.0.1). PAPER/DEMO badge and lock status, blotter with leg detail, P&L ledger by strategy/sport/venue pair/day, charts, stats, opportunities, bet slips, review queue, CSV export. Refreshes every 5s. Works with zero keys. |
| Storage | `src/arb/storage/` | Scanner data in SQLite via SQLAlchemy. No secrets or payment data stored, ever. |

## 5-minute setup

```bash
cd arb-engine
```

```bash
uv venv -p 3.12 .venv && uv pip install -e ".[dev]"
```

```bash
cp .env.example .env
```

```bash
.venv/bin/pytest -q
```

No keys are needed to start. Kalshi and Polymarket US market data are public.

## Run it

Paper scanner plus dashboard, one command (Kalshi + Polymarket US public data, no keys):

```bash
.venv/bin/arb run --paper --dashboard
```

Open http://127.0.0.1:8765. Stop with Ctrl-C. By default it scans only games in progress or starting within 60 minutes; `--all-games` scans everything listed. Options: `--interval 15` (seconds between scan starts; default 15), `--duration 18000` (stop after 5 hours), `--port`. Every scan logs its cycle time, Polymarket 429s and stale-price rejections; the dashboard shows median and p90 cycle time.

Settle paper positions whose games have finished (the scanner also does this every 5 cycles):

```bash
.venv/bin/arb settle
```

One scan, printed as JSON:

```bash
.venv/bin/arb scan --once --paper
```

Offline demo on recorded and synthetic fixtures (includes sportsbook legs and bet slips):

```bash
.venv/bin/arb scan --once --fixtures --paper
```

Dashboard only, reading the existing ledger:

```bash
.venv/bin/arb dashboard
```

Other commands: `arb status` (config and gating, no secrets), `arb kill` (engage kill switch and cancel all open orders), `arb kill --release`. Summarize a scanner DB: `python scripts/evidence_report.py data/arb.db`.

The ledger lives at `data/ledger.db` (set `ARB_LEDGER` to move it). It is append-only: nothing is updated or deleted. To start a fresh paper account, point `ARB_LEDGER` at a new file. `PAPER_BANKROLL` sets the starting cash (default 10000).

## All markets (prediction-market arbitrage beyond sports)

Paper only. Kalshi and Polymarket US are traded on paper; PredictIt and ForecastEx are read-only data sources (docs/research/ALL_MARKETS.md).

Everything in one process: universe refresh every 30 minutes, prices for matched pairs and Strategy C candidates every 90 seconds, matching after each refresh, strategies A/B/C, the in-play sports scan, and the dashboard:

```bash
.venv/bin/arb run-all --paper --dashboard
```

Step by step instead:

```bash
.venv/bin/arb universe
```

```bash
.venv/bin/arb match
```

Then open http://127.0.0.1:8765/review (with `arb dashboard` or `arb run-all --dashboard` running). Each candidate pair shows both venues' rules side by side with a field-by-field diff (resolution source, deadline, point-in-time vs window, time zone, YES condition, ties, cancellations, delays, ambiguous outcomes) and a class: EXACT, EQUIVALENT, MISMATCH or UNSURE. Strategies A and B trade a pair only after you approve it, and only EXACT or EQUIVALENT pairs can be approved. Decisions are saved; a pair comes back only if a venue changes its rules text, or if an opportunity on it shows a net edge above 10% (treated as a likely mismatch). Set `ANTHROPIC_API_KEY` and `pip install -e ".[llm]"` to have Claude classify pairs as well.

Strategy C (single venue) buys every outcome of a set the rules confirm is exhaustive, when the YES asks sum below $1 or the NO asks below n - 1, after fees. Sets showing an edge above 10% are held on /review for you to confirm.

Every opportunity is ranked by annualized return and must beat the hurdle: `HURDLE_RATE` if set, else the higher of the 3-month T-bill (FRED) and the venue's interest rate on positions. Paper cash is pre-funded per venue (`PAPER_CASH_KALSHI`, `PAPER_CASH_POLYMARKET_US`); a trade is skipped if a venue cannot fund its legs.

24-hour evidence run and its summary:

```bash
scripts/evidence_allmarkets.sh 24
```

```bash
.venv/bin/python scripts/allmarkets_report.py
```

## Getting API keys

Keys go only in `.env` (gitignored). Never paste them anywhere else. Fund each venue directly on its own site; this tool never touches payment data.

- **The Odds API** (sportsbook odds): sign up at the-odds-api.com, copy the key into `ODDS_API_KEY`. Free tier is 500 credits/month; one call costs markets x regions credits (3 markets x 2 regions = 6). Polling 6 sports every 3 minutes all day needs the paid tiers.
- **Kalshi demo** (do this first): create an account at demo.kalshi.co, go to account settings, API keys, create a key. Save the private key file outside the repo (for example `~/.kalshi/demo.pem`). Set `KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY_PATH`, `KALSHI_ENV=demo`.
- **Kalshi production**: same flow on kalshi.com after KYC. Use a separate key file.
- **Polymarket US**: complete KYC in the app, then create a key at polymarket.us/developer. You get a Key ID and a Secret Key shown once. Set `POLYMARKET_US_KEY_ID` and `POLYMARKET_US_SECRET_KEY`. There is no sandbox.

## Modes

| `TRADING_MODE` | What happens |
|---|---|
| `paper` (default) | Simulated fills against live books. No orders sent anywhere. Labeled PAPER. |
| `demo` | Needs a Kalshi demo key and `KALSHI_ENV=demo`. Kalshi orders go to the Kalshi demo exchange (play money); Polymarket legs stay simulated (no sandbox exists). Labeled DEMO in logs, ledger and dashboard. Without a key it falls back to PAPER. |
| `live` | **Locked.** `LIVE_TRADING_ENABLED = False` in `src/arb/safety.py`, so `live` resolves to PAPER, and any code path that tries to send a real-money order raises `LiveTradingLocked` and is logged to `data/live_order_attempts.log`. |

Sportsbook legs are never automated in any mode. They appear as manual bet slips in the dashboard.

## Going live (not recommended; locked in code)

Live trading cannot be turned on with settings. It needs a reviewed code change. Before considering it:

1. Run paper mode for at least 2 weeks, including evening NBA and NHL slates, and only continue if the ledger shows a positive record after fees, unwinds and settlement.
2. Run `demo` mode with Kalshi demo keys for a week. Confirm fees on fills match `KALSHI_V1.exchange_fee()` and that NO-side fill prices parse correctly (see BLOCKERS.md).
3. Check Illinois legal status (the federal injunction is on appeal), read the tax section of the research, and, after your 2027 start date, get written clearance from your employer's compliance team.

Only then: change `LIVE_TRADING_ENABLED` to `True` in `src/arb/safety.py` in a separate, reviewed commit; put production keys in `.env` with `KALSHI_ENV=prod`; set small caps (`MAX_STAKE_PER_ARB=25`, `MAX_DAILY_EXPOSURE=100`, `MIN_NET_EDGE_PCT=1.0`); set `TRADING_MODE=live`; create `LIVE_CONFIRMED` by hand; confirm with `.venv/bin/arb status`; keep the dashboard open (the red KILL button cancels all open orders and halts; `.venv/bin/arb kill` from a terminal).

## Files

- `DECISIONS.md`: every judgment call made during the build.
- `BLOCKERS.md`: what could not be done and how to unblock it.
- `REPORT.md`: evidence run results and verdict.
- `fixtures/README.md`: which fixtures are real recordings and which are synthetic.
