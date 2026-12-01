# All-market prediction arbitrage: venues, universe, recommendation

Checked 2026-12-01. Universe pulled 19:52 UTC from each venue's public endpoints by `scripts/universe_survey.py`. Results are in `docs/research/universe/`: `universe_summary.json`, plus `universe_raw.jsonl.gz` with one row per market. Earlier sports-only research is in 01 to 04 and SUMMARY.md. Facts below are from official pages unless marked "third-party" or "unconfirmed". This is research, not legal or tax advice.

## 1. Venue facts

| | Kalshi | Polymarket US | ForecastEx | PredictIt |
|---|---|---|---|---|
| Regulator | CFTC DCM + DCO | CFTC DCM; Polymarket Clearing | CFTC DCM + DCO, an IBKR affiliate ([forecastex.com](https://forecastex.com/data)) | Ran under a CFTC no-action letter ([CFTC 25-20](https://www.cftc.gov/csl/25-20/download)). DCM status unconfirmed: third-party sites disagree |
| Public market data | Yes, no account: REST `/events`, `/markets`, batch `/markets/orderbooks`, `/markets/trades` | Yes, no account: gateway `/v2/leagues/*/events`, `/v1/markets`, `/v1/markets/{slug}/book` and `/bbo`, `/settlement` | **End-of-day only**, no account: CSVs at `forecastex.com/api/download?type=prices|pairs|summary&date=YYYYMMDD`. Pairs (trades) refresh every 10 minutes, prices are daily closes ([data page](https://forecastex.com/data)). Live bid/ask needs an IBKR account (TWS API: `secType OPT`, `exchange FORECASTX`) ([IBKR API](https://www.interactivebrokers.com/campus/ibkr-api-page/event-trading/)) | Yes, no account: `GET /api/marketdata/all/` (all markets, last/best prices, no depth) |
| Trading API | Yes (signed REST and FIX). Demo exchange exists | Yes (signed REST v2). No sandbox | Only through an IBKR account (TWS / Web API) | None found |
| Rate limits | Signed: Basic tier 200 read tokens/s (10 per request, so 20 req/s), write 100 tokens/s; higher tiers up to 12,000/s. Public unauthenticated calls use a separate, unpublished per-IP limit ([rate limits](https://docs.kalshi.com/getting_started/rate_limits)) | Documented 25 req/s per IP shared across the retail API ([rate limits](https://docs.polymarket.us/api-reference/rate-limits.md)). **Measured from this container:** `/book` and `/bbo` return 429 on most calls even at 1 every 2 to 3 s. The listings were fine at 1/s | Static S3 files; no stated limit | `X-Rate-Limit-Limit-Minute: 5` (response header, measured) |
| Taker fee | ceil(0.07 x C x P x (1-P) x multiplier). Per-series `fee_type` / `fee_multiplier` from `GET /series` (17,266 series; table below). The fee schedule PDF returned 429 | API taker 0.0695 x C x p x (1-p), banker's rounding, **same in every category**; app tiers 0.11 to 0.0695. 70% API taker rebate through 2026-12-31 ([fees](https://docs.polymarket.us/fees)) | $0.01 per contract each side; IBKR commission $0.00 ([IBKR pricing](https://www.interactivebrokers.com/en/pricing/commissions-events.php)) | 10% of profit on each winning or sold-at-profit share (per share, not netted), plus 5% on withdrawals (third-party summaries of [support articles](https://predictit.freshdesk.com/support/solutions/articles/5000516383-what-are-your-fees-)) |
| Maker fee | 0.0175 x C x P x (1-P) only on `quadratic_with_maker_fees` series; otherwise 0 | 0, plus a tiered maker rebate up to about 15% of the standard fee | $0.01 per contract | Same as taker |
| Position limits | Per-market limits in each contract's terms (not pulled here; fee PDF and rulebook were rate-limited). Treat as unconfirmed | App: $1,000,000 per market buy ([trading limits](https://docs.polymarket.us/learn/trading/access-and-limits/trading-limits.md)); no per-market position cap found | Not found in public pages (unconfirmed) | **$3,500 per contract per participant** ([terms](https://www.predictit.org/terms-and-conditions)) |
| Settlement | $1/$0 on net positions; "typically shortly after expiration," and may wait for data sources or manual review. Some markets pay early via settlement floors ([settlement](https://docs.kalshi.com/getting_started/market_settlement)) | $1/$0 by Polymarket Clearing after resolution; "alternative settlement" per market rules ([settlement](https://docs.polymarket.us/learn/markets/contract-settlement.md)) | $1/$0 at expiration ([FAQ](https://forecastex.com/faq)) | $1/$0 at market close |
| Cash and interest | **3.50% APY on cash and open positions**, variable, with an average monthly balance of $250 or more; accrues daily on portfolio value at 12am ET ([help](https://help.kalshi.com/en/articles/13823847-apy-on-kalshi)) | Segregated customer account ([docs](https://docs.polymarket.us/learn/faq/money-safety.md)); **no interest found** in the docs | **3.38% APY "incentive coupon"** on the market value of positions, paid monthly; set at the IBKR Pro USD benchmark minus 50 bps ([IBKR](https://www.interactivebrokers.com/predictionmarkets/en/home.php)) | No interest found |
| Collateral | Fully collateralized | Portfolio margin: **mutually exclusive collateral return** lowers margin for offsetting shorts within one event ([docs](https://docs.polymarket.us/market-structure/mutually-exclusive-collateral-return.md)) | Fully collateralized | Fully collateralized. Linked markets have no netting of the fee |

Kalshi fees by category, from `GET /series`, as fee_type | multiplier: series count. Full table in `universe/kalshi_series_fees.json`.

| Category | Taker x1, no maker fee | Taker x1 + maker fee | Other |
|---|---|---|---|
| Elections / Politics / World | 5,459 | 0 | 9 fee-free (multiplier 0) |
| Economics | 921 | 10 | 3 fee-free |
| Financials / Companies / Commodities | 1,882 | 13 | |
| Crypto | 302 | 2 | 2 fee-free |
| Climate and Weather | 550 | 0 | |
| Entertainment / Mentions / Social / Culture | 3,208 | 7 | |
| Sports | 4,222 | 106 | 19 at multiplier 0.5 |

Consequence: outside sports, Kalshi makers pay nothing on almost every series, and Polymarket US makers earn a rebate. **A maker leg costs nothing on either venue.** The taker leg costs about 1.7 to 1.75 cents per contract at p = 0.5 on either venue.

**Hurdle rate inputs** (section 5 of the brief): 3-month T-bill 4.35% bond-equivalent ([FRED DGS3MO](https://fred.stlouisfed.org/series/DGS3MO), 2026-11-27; discount basis 4.17%). Kalshi 3.50%, ForecastEx 3.38%, Polymarket US 0%. The default hurdle is the higher of the two, 4.35%.

Note: capital locked in a Kalshi or ForecastEx position still earns that venue's rate, so the true opportunity cost there is about 0.85 to 1.0 points. The engine uses the stricter hurdle as asked; this point is shown next to it.

## 2. Consumer apps: route to another book, or independent?

| App | Where orders go | Add as a source? |
|---|---|---|
| Coinbase | Kalshi (third-party reviews; Coinbase help page returned 403) | No: Kalshi's book |
| Webull | Kalshi (third-party) | No |
| Robinhood | Robinhood Derivatives LLC, an FCM ([robinhood.com](https://robinhood.com/us/en/prediction-markets/)). An FCM is a broker, not an exchange. Third-party reports say it routes to Kalshi, ForecastEx, Rothera and OG.com | No: brokered access to other books |
| Interactive Brokers (ForecastTrader / Prediction Markets) | ForecastEx, Kalshi and CME event contracts ([IBKR pricing](https://www.interactivebrokers.com/en/pricing/commissions-events.php)) | No for IBKR itself. ForecastEx is a separate exchange (below) |
| Crypto.com | Crypto.com Derivatives North America (CDNA), "a CFTC-regulated exchange" ([crypto.com](https://crypto.com/us/prediction)) | **Independent book**, but no public market-data or trading API was found (research 03). Excluded until one exists |
| DraftKings, FanDuel, Underdog, PrizePicks, Fanatics | Not verified: their pages were not reachable from here. Third-party reports name CME, Railbird and others | Excluded. Mostly sports, and no public API was found |

## 3. Open market universe (2026-12-01 19:52 UTC)

**By category** (markets; Kalshi markets are the contracts inside 19,008 events):

| Category | Kalshi | Polymarket US | ForecastEx | PredictIt |
|---|---|---|---|---|
| Politics | 32,910 | 3,251 | 730 | 601 |
| Economics | 4,747 | 530 | 2,429 | 0 |
| Finance | 19,914 | 209 | 445 | 0 |
| Crypto | 4,788 | 1,445 | 104 | 0 |
| Weather | 1,687 | 291 | 1,392 | 0 |
| Culture | 12,525 | 3,100 | 0 | 0 |
| Sports | 85,453 | 55,105 | 0 | 0 |
| Other | 1,351 | 236 | 3,498 (no product category in 30 days of summaries) | 0 |
| **Total** | **163,375** | **64,167** | **8,598** | **601** (163 markets) |

**By time until settlement** (Kalshi uses expected expiration; Polymarket US uses `endDate`, which for sports is a backstop about 2 weeks after the game; ForecastEx uses expiration; PredictIt `dateEnd` is mostly blank):

| | <1d | 1-7d | 7-30d | 30-90d | 90-365d | >1y | unknown |
|---|---|---|---|---|---|---|---|
| Kalshi | 26,907 | 25,575 | 17,491 | 35,521 | 34,013 | 23,868 | 0 |
| Polymarket US | 841 | 2,763 | 46,101 | 9,388 | 4,260 | 814 | 0 |
| ForecastEx | 899 | 579 | 1,739 | 2,639 | 1,550 | 1,192 | 0 |
| PredictIt | 9 | 9 | 5 | 47 | 13 | 27 | 491 |

Per category and bucket for every venue: `universe_summary.json` → `by_category_and_time`.

**Mutually exclusive sets** (Strategy C): Kalshi flags `mutually_exclusive` on events. Count of ME events with at least 2 outcomes: politics 6,870, sports 3,688, culture 280, economics 131, weather 102, crypto 31, finance 28, other 24. Polymarket US groups outcomes under events and documents ME collateral return. PredictIt groups linked contracts per market (163 markets).

## 4. What this means for arbitrage

- **Cross-venue overlap is largest in politics, crypto, culture and economics.** Kalshi has an order of magnitude more non-sports markets than Polymarket US (about 78k vs 9k), so Polymarket US non-sports is the binding side of any pair.
- **Duration is the main economic variable.** Most non-sports markets settle 30 days to over a year out. A 2% edge locked for 180 days is about 4% annualized, under the 4.35% hurdle. Short-dated non-sports sets (daily crypto and index ranges, weather, monthly economic releases) are where an edge can clear the hurdle.
- **Fees are lower per trade outside sports for makers.** Maker legs are free on both main venues, so maker-taker (B) and single-venue sets (C) become more interesting than in sports.
- **Rules mismatch risk is higher outside sports.** Different resolution sources, time zones, "by" vs "on" deadlines, and fair-price clauses. Hence the match review queue.
- **PredictIt fees kill most arbs.** 10% of profit on the winning share, plus 5% to withdraw, plus a $3,500 cap per contract. At p = 0.50 the profit fee is 5 cents per $1 of payout, more than a typical 2 to 3 cent edge. It is useful as a price signal, not as a leg.
- **ForecastEx prices are end-of-day closes.** They cannot be used for live arbitrage without an IBKR account and its API, which is out of scope (no automated trading outside Kalshi and Polymarket US). They are useful for matching and for flagging large, persistent dislocations.

## 5. Recommendation

| Venue | Data source | Trade (paper) | Why |
|---|---|---|---|
| Kalshi | Yes | Yes | Public data, documented trading API, demo exchange, 3.5% APY on positions |
| Polymarket US | Yes | Yes | Public data, documented trading API, free maker legs. `/book` is heavily rate-limited, so use listings and fetch depth only for candidates |
| ForecastEx | Yes, read-only (daily CSV and 10-minute pairs) | No | No live public quotes; trading needs IBKR |
| PredictIt | Yes, read-only (5 requests/minute) | No | No trading API, fee structure, $3,500 cap |
| Coinbase, Webull, Robinhood, IBKR | No | No | They route to the books above |
| Crypto.com CDNA | No (for now) | No | Independent book but no public API found |

Not verified, and needing follow-up: Kalshi per-market position limits (fee PDF and rulebook returned 429); PredictIt's current DCM status; ForecastEx position limits; whether Polymarket US pays any interest. Logged in BLOCKERS.md.
