# arb-engine

A research and paper-trading system for sports arbitrage across US sportsbooks (read-only), Kalshi, and Polymarket US. Built 2026-12-01.

**Short version:** it works, and it says the opportunity is not there. Read [`REPORT.md`](REPORT.md) and [`docs/research/SUMMARY.md`](docs/research/SUMMARY.md) before spending money.

## What was built

| Piece | Where | Notes |
|---|---|---|
| Research (4 reports + synthesis) | `docs/research/` | Arb math, Illinois books and fees, Kalshi and Polymarket US APIs, legal and tax. Sources inline. |
| Math library | `src/arb/math/` | Odds conversion, N-outcome `find_arb`, versioned fee models (Kalshi per-series, Polymarket US, Illinois per-book fees with stake exemptions), integer-contract sizing, depth walk, max profitable size. Property-tested with Hypothesis. |
| Venue connectors | `src/arb/venues/` | The Odds API (read-only, quota tracking, caching), Kalshi (public data + signed v2 order path), Polymarket US (public data + signed v2 order path). Token-bucket rate limits, backoff on 429/5xx. |
| Matching | `src/arb/matching/` | Team normalization (full pro tables + fuzzy college), time tolerance, confidence score, review queue, settlement-rule check (`RULES_MISMATCH` blocks automation). |
| Scanner | `src/arb/scanner/` | Polls, matches, detects, re-prices candidates on fresh full-depth books, logs every opportunity with persistence, logs near-miss distribution, emits manual bet slips, runs paper strategies. |
| Execution | `src/arb/execution/` | Paper, demo, live brokers. Strategy A (taker-taker, thinnest leg first, FOK, unwind on failure) and B (maker-taker with trade-through fills and fresh-book hedge). Prediction markets only. |
| Risk | `src/arb/risk/` | Live gating, per-arb cap, 24h exposure cap, kill switch (file + CLI + dashboard). |
| Dashboard | `src/arb/dashboard/` | Local only (127.0.0.1). Opportunities, bet slips, review queue, paper P&L chart, trade log, config, balances, kill switch. Works with zero keys. |
| Storage | `src/arb/storage/` | SQLite via SQLAlchemy. No secrets or payment data stored, ever. |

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

Scan live public data once (paper mode, Kalshi + Polymarket US):

```bash
.venv/bin/arb scan --once --paper
```

Scan continuously (every 45 seconds, for 2 hours):

```bash
.venv/bin/arb scan --loop --paper --interval 45 --duration 7200
```

Offline demo on recorded and synthetic fixtures (includes sportsbook legs and bet slips):

```bash
.venv/bin/arb scan --once --fixtures --paper
```

Dashboard at http://127.0.0.1:8765:

```bash
.venv/bin/arb dashboard
```

Other commands: `arb status` (config and live gating, no secrets), `arb kill` (engage kill switch and cancel all open orders), `arb kill --release`. Summarize a run: `python scripts/evidence_report.py data/arb.db`.

## Getting API keys

Keys go only in `.env` (gitignored). Never paste them anywhere else. Fund each venue directly on its own site; this tool never touches payment data.

- **The Odds API** (sportsbook odds): sign up at the-odds-api.com, copy the key into `ODDS_API_KEY`. Free tier is 500 credits/month; one call costs markets x regions credits (3 markets x 2 regions = 6). Polling 6 sports every 3 minutes all day needs the paid tiers.
- **Kalshi demo** (do this first): create an account at demo.kalshi.co, go to account settings, API keys, create a key. Save the private key file outside the repo (for example `~/.kalshi/demo.pem`). Set `KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY_PATH`, `KALSHI_ENV=demo`.
- **Kalshi production**: same flow on kalshi.com after KYC. Use a separate key file.
- **Polymarket US**: complete KYC in the app, then create a key at polymarket.us/developer. You get a Key ID and a Secret Key shown once. Set `POLYMARKET_US_KEY_ID` and `POLYMARKET_US_SECRET_KEY`. There is no sandbox.

## Modes

| `TRADING_MODE` | What happens |
|---|---|
| `paper` (default) | Simulated fills against live books. No orders sent anywhere. |
| `demo` | Kalshi orders go to the Kalshi demo exchange. Polymarket legs stay simulated (no sandbox exists). |
| `live` | Real orders on Kalshi and Polymarket US. Blocked unless every gate below passes; otherwise the engine falls back to paper and logs why. |

Sportsbook legs are never automated in any mode. They appear as manual bet slips in the dashboard.

## Going live (not recommended today)

Run paper mode for at least 2 weeks first, and only continue if strategy B shows a positive record with real fills and realistic hedge slippage. Then:

1. Run `demo` mode with Kalshi demo keys for a week. Confirm fees on fills match `KALSHI_V1.exchange_fee()` and that NO-side fill prices parse correctly (see BLOCKERS.md).
2. Put production keys in `.env`. Set `KALSHI_ENV=prod`.
3. Set small caps: `MAX_STAKE_PER_ARB=25`, `MAX_DAILY_EXPOSURE=100`, `MIN_NET_EDGE_PCT=1.0`.
4. Set `TRADING_MODE=live`.
5. Create the confirmation file by hand: `touch LIVE_CONFIRMED` in the `arb-engine/` folder. The engine never creates it.
6. Check gating: `.venv/bin/arb status` must show `"live_allowed": true`.
7. Start the scanner and the dashboard. Keep the dashboard open; the red KILL button cancels all open orders and halts. From a terminal: `.venv/bin/arb kill`.

Before any of this: check Illinois legal status (the federal injunction is on appeal), read the tax section of the research, and, after your 2027 start date, get written clearance from your employer's compliance team.

## Files

- `DECISIONS.md`: every judgment call made during the build.
- `BLOCKERS.md`: what could not be done and how to unblock it.
- `REPORT.md`: evidence run results and verdict.
- `fixtures/README.md`: which fixtures are real recordings and which are synthetic.
