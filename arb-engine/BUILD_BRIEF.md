# ARB ENGINE: Autonomous Build Brief (as received 2026-12-01)

Arbitrage research and trading system for Josh (MBA finance student, Chicago, IL). Built autonomously, end to end.

## 0. Operating rules
1. Never ask questions. Log ambiguous calls in `DECISIONS.md`.
2. When blocked, log to `BLOCKERS.md` and move on, using mocks or fixtures.
3. No real money moves. Default mode `paper`. No live orders, no accounts, no credentials, no deposits or withdrawals.
4. Official APIs only for execution (Kalshi, Polymarket US). Sportsbooks are read-only data. No scrapers, browser automation, login flows, geolocation spoofing, CAPTCHA solving, or bot-detection evasion.
5. No payment data anywhere. API keys only in `.env` (gitignored). Never log, print, or persist a secret.
6. Commit after every completed phase.
7. Verify endpoints, auth, fees, and rate limits against current official docs. Record doc URL and date checked.
8. Research cap ~45 minutes. A working, tested, honest system beats an impressive unfinished one.
9. Docs: direct, concise, data-driven. No em dashes. No filler.

## Phases
1. Setup: Python 3.11+, httpx, pydantic v2, sqlite, FastAPI dashboard, pytest + hypothesis, ruff, python-dotenv. `.env.example` keys: ODDS_API_KEY, KALSHI_API_KEY_ID, KALSHI_PRIVATE_KEY_PATH, KALSHI_ENV=demo, POLYMARKET_US_KEY_ID, POLYMARKET_US_SECRET_KEY, TRADING_MODE=paper, MAX_STAKE_PER_ARB, MAX_DAILY_EXPOSURE, MIN_NET_EDGE_PCT.
2. Research (4 parallel agents): A arb mechanics, B Illinois sportsbooks and data providers, C prediction market APIs, D legal and tax. `SUMMARY.md` ends with a GO / MANUAL-ONLY / NO-GO verdict for book-book, book-PM, and Kalshi-Polymarket US arb.
3. Math library: conversions, `find_arb`, versioned fee models, integer-contract sizing, depth walk, property tests.
4. Venue connectors: The Odds API (read-only, quota tracking, caching), Kalshi (public data, demo trading), Polymarket US (public data, trading code tested on mocks). Shared pydantic schema, fixtures, token bucket rate limits, backoff.
5. Matching: team normalization, time tolerance, market-type matching, confidence score with review queue, resolution-rule check that blocks automation on mismatch.
6. Scanner: async polling, SQLite logging with persistence tracking, CLI `arb scan --once|--loop|--paper`.
7. Execution (prediction markets only): paper, demo, live modes. Live requires TRADING_MODE=live, a `LIVE_CONFIRMED` file, stake cap, daily cap, kill switch. Strategies A (taker-taker, thin leg first, IOC/FOK, unwind on failure) and B (maker-taker). Sportsbook legs produce manual bet slips only.
8. Dashboard on 127.0.0.1: opportunities, bet slips, review queue, paper P&L, balances, config, kill switch. Works with zero keys.
9. Evidence run (30+ minutes paper mode on live data) and `REPORT.md`.
10. Finish: pytest green, ruff clean, README, final commit, blockers listed at end of REPORT.md.
