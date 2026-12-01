# Decisions

One line each: decision, then why.

- Built in `arb-engine/` inside the existing `sports-valuation-site` repo on branch `claude/relaxed-cerf-n5zd2h` instead of `git init` of a new repo: the session can only push to this repo and branch.
- `uv` venv with Python 3.13 (3.11+ required): already installed in the container.
- SQLAlchemy 2.0 Core/ORM instead of SQLModel: fewer moving parts, stable with pydantic v2.
- Exchange fees on multi-level fills are computed and rounded up per price level: conservative, never understates cost.
- Sizing targets equal gross payout per outcome; exchange legs use floor(payout) integer contracts; sportsbook stakes round up to the cent and payouts truncate to the cent: matches how venues settle.
- When any leg is capped (book limit, depth, per-arb cap), every leg scales down together: keeps the position hedged.
- Gross edge defined as 1/sum(1/d) - 1 (return on outlay), net edge as guaranteed profit / total cost including fees.
- No `.env` present, so the system runs in fixtures mode by default and shows a banner: no keys were available.
- IL sportsbook fees modeled per book with stake exemptions (FD $25+, DK $50+ exempt) per research 02; `FeeRegistry(ignore_exemptions=True)` restores the brief's flat $0.50 default for conservative runs.
- Kalshi orders use `POST /portfolio/events/orders` (v2, YES book only: buy NO@q = ask@(1-q)); legacy `/portfolio/orders` returns 410 per research 03.
- Kalshi fee multiplier and maker-fee flag are loaded per series from `GET /series/{ticker}` (MLB multiplier 0.5; NCAAWB/MLS no maker fee).
- Polymarket US fee modeled at the API taker rate 0.0695 with banker's rounding; the 70% API taker rebate (through 2026-12-31) is NOT netted: it is paid weekly and expires in a month.
- Polymarket US detection uses the per-side `quote` fields from the league events listing (one request per league); full books are fetched only for gross-positive candidates and for paper fills. Reason: the gateway `/book` endpoint returned 429 at 4 to 8 requests/s.
- Kalshi start time = `occurrence_datetime` minus 3h (3.5h for football): observed live, NBA MEM@PHI start 00:00Z vs occurrence 03:00Z.
- Pro team names on Kalshi resolved from the ticker suffix abbreviation (e.g. `-NYK`), since `yes_sub_title` is city-only ("Los Angeles C"). College names use fuzzy matching; anything below 0.90 confidence goes to the review queue and is never auto-traded.
- Rules check compares overtime, postponement handling, and (NFL only) tie handling. Discretionary fair-price and pre-game forfeit differences between Kalshi and Polymarket US are documented as tail risk, not compared: comparing them would block every pair, and both venues use a 48h window plus fair price. Book vs exchange pairs always mismatch (void vs fair price), which is correct.
- Strategy B paper fills use a trade-through rule (our resting bid fills only when a later book shows the ask at or below our price) and hedge at the fresh taker ask: conservative, captures adverse selection. Resting orders expire after 5 minutes. At most one resting maker per game and 5 new per cycle.
- Polling, not WebSockets: both venues' market WebSockets require authentication (no keys in this run). REST polling at 45s is enough to measure edge; persistence resolution is one cycle.
- Strategy A on the live run never triggered (no net-positive taker-taker arb), so A vs B comparison relies on B's paper record plus A's counterfactual (every gross arb seen was net negative).
- Polymarket US has no sandbox, so `demo` mode routes Kalshi orders to the Kalshi demo exchange and keeps Polymarket legs simulated; Polymarket orders are only sent in `live` mode.
- Odds API book prices are never mixed with live exchange prices: without a key the book connector is dropped from live scans. Synthetic book fixtures exist only for offline demos and tests.
- Paper broker subtracts liquidity it already took (per venue/market/side/price, 120s memory). The first evidence run started before this fix; in it two strategy-A trades hit the same Polymarket level within 10s (see REPORT.md).
- Paper only (2026-12-01 revision): `LIVE_TRADING_ENABLED = False` is a source constant in `src/arb/safety.py`, checked inside `KalshiConnector.place_order` (when pointed at prod), `PolymarketUSConnector.place_order` (always: no sandbox), `ConnectorBroker.place` (live) and `RiskManager.live_allowed`. A blocked attempt raises `LiveTradingLocked` before any network call and is logged to the Python log and `data/live_order_attempts.log`. Why: an env var or file can be flipped by accident; changing a reviewed source line cannot.
- `TRADING_MODE=live` now always resolves to PAPER while the lock is off. `TRADING_MODE=demo` resolves to DEMO only with a Kalshi key and `KALSHI_ENV=demo`, else PAPER. DEMO sends Kalshi orders to demo-api.kalshi.co and simulates Polymarket US legs; logs, ledger and dashboard label it DEMO.
- Cancels are not locked: they can only reduce risk, and the kill switch must always be able to send them.
