# Evidence report: Kalshi vs Polymarket US, paper mode

Run: 2026-12-01, 15:25 to 18:24 UTC (9:25am to 12:24pm CT), 2.98 hours, live public data, paper mode, no keys. Data: `data/evidence.db` (gitignored); summaries in `docs/evidence/`.

## Verdict (provisional)

| Strategy | Verdict | Why |
|---|---|---|
| 1. Sportsbook to sportsbook | **NO-GO** | Illinois taxes gross winnings at 4.95% with no loss offset. After tax it loses money even at a 2% edge (docs/research/04). Unchanged by this run. |
| 2. Sportsbook to prediction market | **NO-GO** | Same tax problem, plus gains and losses fall in different tax buckets, and the two sides settle postponements and NFL ties differently. Unchanged by this run. |
| 3a. Kalshi to Polymarket US, taker-taker (A) | **NO-GO before games start. Unproven during games.** | Before games, the best cross-venue edge after fees was -1.5% (NHL) and -2.1% (NBA) in 4,030 samples. During games: one college game showed a 5.1% edge after fees for one scan and produced +$5.16. The next attempt on the same game lost $3.04 when leg 2 missed. That is n = 2. |
| 3b. Kalshi to Polymarket US, maker-taker (B) | **Paper only.** | 0 fills on 483 resting quotes. A replay against Kalshi's real trade prints confirms 0 fills for the Kalshi-side quotes (see section 5). |

**This verdict is provisional.** The run happened during morning and midday hours in Chicago, with no NBA or NHL games in progress. It also ran on the old paper engine. Two things must happen before the verdict on 3a and 3b counts:

1. A second run from 6 to 11pm CT on a heavy NBA and NHL slate, using the new paper engine and ledger.
2. A test of Strategy B on the Kalshi demo exchange, which needs a demo key (blocker 2).

## 1. Run setup

| Item | Value |
|---|---|
| Venues | Kalshi (public REST) and Polymarket US (public gateway). No sportsbook data, because there is no Odds API key. |
| Leagues seen | NCAAB 87 games, NBA 19, NHL 12 (118 distinct games; median 116 matched per cycle) |
| Scan interval | `--interval 45`: a 45s sleep plus about 36s of scanning. The median cycle was **81s** (range 51 to 133s), giving 130 cycles. |
| Measurement limit | **Any opportunity that lasted less than one cycle (about 81s) cannot be measured.** It shows up as "seen once" or is missed entirely. Published duration for live US arbs is about 13s (docs/research/01 §3). Sub-minute arbs are therefore undercounted, and nothing here says how long they last. |
| Sizing | $100 cap per arb, $2,000 daily exposure, 0.5% minimum net edge |
| Fees | Kalshi taker ceil(0.07 x C x P x (1-P)); the per-series multiplier is 1 for NCAAB, NBA and NHL game markets. Polymarket US API taker 0.0695 x C x p x (1-p). The 70% Polymarket rebate (through 2026-12-31) is not counted. |
| Engine | The run started before the section 2 fixes. It used FOK taker legs, fees at the venue default, no liquidity consumption for the first hour, and the old maker rule (section 5). |

## 2. Opportunities per hour, by venue pair and sport

An "opportunity" is a game where the best cross-venue top-of-book prices summed to less than $1.00, re-priced on fresh full-depth books. The DB also has 10 rows where the sum was exactly $1.00 and float noise produced a +1e-16 edge. They are excluded below, and the scanner now ignores them.

| Venue pair | Sport | Gross > 0 | Per hour | Net > 0 after fees | Per hour |
|---|---|---|---|---|---|
| kalshi+polymarket_us | NBA | 2 | 0.67 | 0 | 0 |
| kalshi+polymarket_us | NHL | 2 | 0.67 | 0 | 0 |
| kalshi+polymarket_us | NCAAB | 3 | 1.01 | 2 (1 game, 1 scan) | 0.67 |
| **Total** | | **7** | **2.35** | **2** | **0.67** |

The two net-positive rows are one event: Southern Indiana @ West Georgia, in play, at 16:24 UTC. The rows are two equivalent Kalshi tickers against the same Polymarket market.

## 3. Distributions

**Near-miss distribution.** These are all 15,098 game-by-scan samples. Each one records the best cross-venue sum at top of book.

| Gross margin (1 - sum) | Samples | | Net margin after taker fees | Samples |
|---|---|---|---|---|
| <= -3% | 3,842 | | <= -5% | 3,526 |
| (-3%, -2%] | 1,288 | | (-5%, -4%] | 3,453 |
| (-2%, -1%] | 6,996 | | (-4%, -3%] | 4,666 |
| (-1%, 0%] | 2,852 | | (-3%, -2%] | 1,933 |
| (0%, +1%] | 103 | | (-2%, -1%] | 1,483 |
| (+1%, +2%] | 9 | | (-1%, 0%] | 23 |
| > +2% | 8 | | > 0% | **14** |

| League | Samples | Median gross | Median net | Gross > 0 | Best net |
|---|---|---|---|---|---|
| NBA | 2,470 | -1.0% | -3.6% | 3.1% of samples | -2.1% |
| NHL | 1,560 | -1.0% | -4.3% | 1.2% | -1.5% |
| NCAAB | 11,068 | -1.0% | -3.9% | 0.2% | +3.9% |

All 14 net-positive samples come from the same in-play NCAAB game, spread over 80 minutes. Fresh full books confirmed the edge only once. In the other 13 cycles the edge was gone by the time the full books came back, a few seconds after the listing quote.

**Edge after fees, size, and duration of the 7 real opportunities:**

| Statistic | All 7 (gross > 0) | Net-positive (2 rows, 1 event) |
|---|---|---|
| Gross edge | 1.0% (x4), 2.0%, 7.5% (x2) | 7.5% |
| Net edge at $100 | -2.7, -2.8, -2.9, -3.0, -11.6, +5.1, +5.1% | +5.1% |
| Max profitable size | $0 for the 5 net-negative rows | 31,153 and 38,161 contracts of payout in one book snapshot |
| Duration, median | 430s | under 81s (one cycle; cannot be measured) |
| Duration, p90 | 5,566s | under 81s |

Durations are last seen minus first seen, plus one cycle. The long-lived rows are pre-game NBA and NHL markets sitting at a 1% gross edge, which is about -2.7% after fees. Those are stable non-arbs, not opportunities that someone missed.

## 4. Paper P&L: Strategy A vs B

| | A taker-taker | B maker-taker |
|---|---|---|
| Attempts | 2 | 483 resting quotes |
| Filled | 1 hedged pair; 1 leg-2 miss, unwound | 0 |
| Capital deployed | $119.97 | $0 |
| Fees | $3.34 | $0 |
| Realized P&L | **+$2.12** (+$5.16 and -$3.04) | **$0** |

**Was the +$5.16 trade valid?** Yes.

- **Not hit by the double-fill bug.** It was the first paper fill on both books: Kalshi NO on West Georgia at $0.16 and Polymarket US short at $0.77, 107 contracts each, filled within 50ms of the 16:24:20 book fetch. The double-fill bug could only affect a later trade on the same level. The later trade (16:24:31) was rejected on a fresh book, so it took no liquidity twice.
- **Fees check out.** Kalshi charged ceil(0.07 x 107 x 0.16 x 0.84) = $1.01, and the NCAAB multiplier is 1. Polymarket charged $1.32.
- **Settled and confirmed.** West Georgia won. Kalshi finalized West Georgia YES at 18:03 UTC, and the Polymarket settlement price was 0 for the long side (Southern Indiana). The Polymarket short paid $107, the Kalshi NO paid $0, so net = 107 - 99.51 - 2.33 = **+$5.16**. Both venues settled the game the same way.

**Caveats on that trade:**

- The paper engine filled both legs at the snapshot prices with no latency.
- Eleven seconds later, the same Polymarket level was gone.
- The second trade shows the risk directly. Kalshi filled, Polymarket missed, and selling the Kalshi leg back at the bid cost $3.04 including fees.
- **A real taker-taker attempt on an in-play edge fails on leg 2 about as often as it fills.** The sample size for that claim is 2.

No re-run of this P&L with the new engine is possible, because the run did not store book snapshots (the new ledger does). The two trades are kept as recorded.

## 5. How maker fills were simulated, and what the zero means

**During the run (old rule):**

- Once per cycle (about every 81s), the engine fetched the maker venue's book for each resting quote.
- It counted a fill if the best ask on our side was at or below our bid price, ignoring queue position. It then hedged with an IOC taker on the other venue.
- Quotes expired after 300s, so each quote got about 3 or 4 checks.

**Simulator limits during the run:**

- It sampled only once a cycle and did not use trade prints.
- 496 Polymarket `/book` fetches returned 429. A rate-limited fetch meant no check for that quote in that cycle.
- 272 of the 483 quotes rested on Polymarket, where those checks were most often skipped.

**Is zero the market or the simulator?** I replayed the 202 Kalshi-side quotes placed before 18:21 UTC against Kalshi's public trade history (`docs/evidence/maker_backtest_kalshi.json`):

| Kalshi-side quotes | 202 |
|---|---|
| Quotes where no seller of our side traded at all during the 5 minutes | 179 (89%) |
| Quotes where a seller traded, nearest print vs our bid | 1 to 4 cents above (median 3 cents), never at or through our price |
| Fills under the new rule (prints at or through our price) | **0** |

The quotes that locked at least 0.5% after fees sat **below** the current best bid. For example, our NO bid on Western Kentucky was $0.20 while the market bid was $0.24. Before games start, these markets trade a few times an hour. **For Kalshi-side quotes, zero fills reflects the market, not the simulator.**

For the 272 Polymarket-side quotes, the answer is not knowable from this run. There is no public trade feed, and many book checks were rate-limited.

**New rule (from section 2, now in the code).** We sit at the back of the queue. A fill needs one of:

- a trade print through our price;
- a print at our price after the displayed queue ahead of us has traded;
- the ask moving strictly through our price.

This rule is stricter than the old one, so it would not have produced fills either. In the dashboard, maker fills are labeled "simulated, conservative".

## 6. Projected monthly profit (range; n = 2)

**Sample size: n = 2 trades from 1 game in 1 scan.** This is not an estimate. It shows how wide the range is when the only evidence is one event.

Assumptions:

- The rate of in-play edges stays at what this run saw: 1 event per 2.98 hours.
- There are 240 live-sports hours a month (8 hours a day).
- Size per arb is 4% of bankroll, so $100, $400 or $1,000.
- P&L scales with size. The 31k-contract snapshot suggests depth is not the constraint at $1,000.
- Strategy B adds nothing.

| Bankroll | Per-arb size | Low: both attempts leg out and unwind | Observed mix (+$2.12 per 2.98h) | High: both attempts fill |
|---|---|---|---|---|
| $2,500 | $100 | -$490 / month | +$171 / month | +$831 / month |
| $10,000 | $400 | -$1,959 / month | +$683 / month | +$3,325 / month |
| $25,000 | $1,000 | -$4,897 / month | +$1,707 / month | +$8,311 / month |

The sign is unknown. Bankroll is not what limits profit: how often edges appear, the leg-2 fill rate and in-play latency are. One whole category is untested: NBA and NHL games in progress, which is where the volume is.

Both legs are on exchanges, so gains and losses land in the same tax bucket. Tax treatment of event contracts is still unsettled (docs/research/04).

## 7. What would change the verdict

- **Evening run (6 to 11pm CT), new engine and ledger.** Taker-taker becomes worth demo testing if NBA or NHL in-play edges after fees appear more than a few times a night, last longer than one cycle at 30s polling, and Strategy A hedges more often than it unwinds. Command: `.venv/bin/arb run --paper --dashboard --interval 30 --duration 18000`, then `.venv/bin/arb settle` the next day.
- **Kalshi demo test of Strategy B.** Real queue position and real fills, which no public data can simulate.
- **WebSocket feeds.** Needed to measure arbs that last under a minute; this needs keys.

## Blockers and what Josh needs to do

1. **No Odds API key.** Sportsbook paths are tested on synthetic fixtures only. Get a key at the-odds-api.com and set `ODDS_API_KEY` in `.env`. This is low priority given the tax finding.
2. **No Kalshi demo key.** DEMO mode, real demo fills, and Strategy B against a real queue are untested, and DEMO maker-fill polling is not built yet. Create a demo account at demo.kalshi.co, generate an API key, and save the private key outside the repo. Then set `KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY_PATH`, `KALSHI_ENV=demo` and `TRADING_MODE=demo`.
3. **Polymarket US has no sandbox.** Authenticated trading is tested on mocks only, and live orders are locked in code (`LIVE_TRADING_ENABLED = False`). Nothing to do now. Before any live use, confirm the order response shape with one minimum-size order.
4. **Kalshi fee coefficients are unverified** (0.07 and 0.0175, and how the multiplier combines). Compare `average_fee_paid` on the first demo fills with the model.
5. **Network access was intermittent at the start of the build.** It resolved itself. If it recurs, run the tool on your laptop.
6. **No WebSockets, and no Polymarket public trade prints.** Durations are measured only to one poll cycle, and Polymarket maker fills can only use the book-through rule. Add keys, then implement the venue WebSocket subscriptions.
7. **The verdict is provisional.** Run the new paper engine through a 6 to 11pm CT heavy slate, and test Strategy B on Kalshi demo after blocker 2.
