# Evidence report, paper mode

Two runs. Part 1 is the all-markets run (every category, four venues). Part 2 is the earlier sports-only run.

# Part 1: All-markets run, 2026-12-01 to 2026-12-02

## Verdict

| Category | Strategy | Verdict | Why |
|---|---|---|---|
| Crypto | A (cross-venue) | **NO-GO for now** | 32 opportunities survived match review in 4.1 hours. Median net edge 0.31%. The 22 that beat the hurdle would have made $30 in total on $2,108 of capital. The resolution sources (Kalshi uses a CF Benchmarks index; Polymarket US's source is unconfirmed) still need checking by hand. |
| Economics (gas, diesel, CPI) | A | **NO-GO for now; worth a manual look** | 23 survived. Median net edge 0.8% over a median 37 days to settlement, which is 7.4% annualized against a 4.35% hurdle. The 16 that beat the hurdle would have made $17 on $1,281. The edge is real on paper but small, and the capital is locked for over a month. |
| Politics, culture, finance, weather | A | **NO-GO** | 2,231 positive-edge pairs were found and none survived match review. Every one was MISMATCH or UNSURE: different questions that look alike. |
| All categories | C (single-venue exhaustive set) | **NO-GO** | 2,432 exhaustive Kalshi sets were checked every cycle. Three had a positive edge after fees, all sports, at 0.1% (18 cents in total). Kalshi prices its sets tightly. |
| All categories | B (maker-taker) | **Not tested** | B only runs on approved pairs, and no pair was approved during the run (see blockers). |
| Sports | A and B | **Unchanged: provisional** | See Part 2. The sports scanner ran alongside this run; its ledger is in the paper P&L table below. |

**The run is short, and every number below should be read as indicative.** It covered 4.1 hours of live data, not the 24 hours asked for (see "Run coverage"). The automated match review also had a false-match bug during the run. It was fixed afterwards, and all numbers below use the fixed classifier.

## Run coverage

- Wall clock: 2026-12-01 20:45 UTC to 2026-12-02 04:51 UTC (8.1 h). Covered: **4.1 h** (sum of gaps under 10 minutes between logged refreshes and polls).
- Gaps:
  - 20:54 to 00:51 UTC: the first launch ran as a detached process and was killed when the cloud session went idle.
  - 02:51 UTC: a 2-hour background leg hit its limit; the next leg started 13 seconds later.
  - 04:51 UTC: the second leg hit the same limit. The environment does not allow restarting a background task that has already used the maximum timeout, so the run ended there (blocker 10).
- Cadence:
  - Market universe refreshed every 30 minutes (9 times per venue).
  - Prices polled every 90 seconds (162 polls each on Kalshi and Polymarket US).
  - The sports scanner kept its 15-second period.
- Rate limits:
  - Kalshi: 107 HTTP 429s on 4,575 requests (2.3%).
  - Polymarket US: 0 on 3,526.
  - PredictIt: 0 on 9.
  - ForecastEx: 0 on 279.
- Universe at the end:

  | Venue | Open markets |
  |---|---|
  | Kalshi | 164,599 |
  | ForecastEx | 9,357 |
  | Polymarket US | 8,618 |
  | PredictIt | 601 |

## Two bugs found while reading the data, both fixed

1. **The automated match review rated look-alike markets as EXACT or EQUIVALENT.** The rules diff compared thresholds, deadlines, time zones and sources, but not *what* was measured. Of the 196 opportunities that survived review during the run, 141 were false. Examples:
   - BTC at 4pm ET against BTC at 5pm ET.
   - California gasoline against US diesel.
   - US gas against New Jersey gas.
   - Monthly high against year-end price.
   - Core CPI against headline CPI. This one showed a 200% "edge".

   Fix: the diff now reads a scope from each title (geography, commodity, aggregation such as high/low/end, period, and clock time), and any conflict is a MISMATCH. Re-running it on the stored pairs gave:

   | | Before | After |
   |---|---|---|
   | EXACT | 925 | 788 |
   | EQUIVALENT | 347 | 233 |
   | MISMATCH | 3,998 | 4,323 |

   No money was at risk: nothing trades until Josh approves a pair, and none were approved. This is the reason the human approval step exists. The survivors below were each read by eye; the remaining doubt is the resolution source on the crypto pairs.
2. **Persistence was not measurable from the stored rows.** The sports scanner shares the opportunities table and marked every all-markets row inactive every 15 seconds, so each 90-second cycle wrote a new row (424,371 rows for 5,080 distinct opportunities). Fix: the scanner only touches its own rows (regression test added). The report now collapses rows by opportunity key. "Observed" below is the number of cycles showing a positive edge times 90 seconds: total time visible, not necessarily continuous.

## Opportunities by category and strategy

"Found" counts distinct opportunities (same legs) with a positive net edge after fees at the best size within the $100 per-arb budget, at least once. "Survived" means an EXACT or EQUIVALENT pair (A) or a confirmed exhaustive set (C). Edges are the median over each opportunity's observations. Annualized is simple: net edge × 365 / days to settlement.

| Category | Strat | Found | Per hour | Survived (during run) | Survived (fixed) | Beat hurdle |
|---|---|---|---|---|---|---|
| crypto | A | 2,507 | 607 | 101 | 32 | 22 |
| economics | A | 339 | 82 | 95 | 23 | 16 |
| politics | A | 490 | 119 | 0 | 0 | 0 |
| culture | A | 1,366 | 331 | 0 | 0 | 0 |
| finance | A | 186 | 45 | 0 | 0 | 0 |
| weather | A | 189 | 46 | 0 | 0 | 0 |
| sports | C | 3 | 0.7 | 3 | 3 | 3 |

Survivors, after the fix:

| Category | Strat | Median net edge | p90 | Max | Median days | Annualized median | Annualized p90 | Capital per arb (median) | Capital, all beat-hurdle | Profit, all beat-hurdle | Observed median / p90 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| crypto | A | 0.31% | 3.8% | 7.3% | 2.8 | 14% | >1,000% (hourly markets) | $99.77 | $2,108 | $30.15 | 13 min / 4.0 h |
| economics | A | 0.80% | 2.3% | 5.8% | 37 | 7.4% | 24% | $99.26 | $1,281 | $16.83 | 17 min / 2.0 h |
| sports | C | 0.11% | 0.13% | 0.14% | 0.55 | 66% | 108% | $26.97 | $137 | $0.18 | 50 min / 1.4 h |

- Hurdle: 4.35%, the 3-month T-bill (FRED DGS3MO). That beats Kalshi's 3.50% interest rate, so the T-bill sets the hurdle.
- "Capital" counts cash locked on both venues.
- "Profit, all beat-hurdle" assumes each opportunity is taken once at its budget-capped size. It is an upper bound for 4.1 hours: it ignores latency, the second leg missing, and the fact that many opportunities share a leg.
- Where the edges were:
  - Crypto: hourly and daily BTC and ETH strikes where Polymarket US and Kalshi print at the same hour, and the year-end BTC ranges.
  - Economics: AAA gas and diesel: US monthly high and low, US yearly high and low, California yearly high, US and Alaska diesel monthly, and weekly US gas.
- Held for review (edge above 10%):
  - 70 pairs were flagged during the run.
  - After the fix, none of the survivors had an edge above 10%. Every large edge was a false match. That supports the rule that a large edge means the match is wrong.

## Paper P&L

- **All-markets engine: $0, no trades.** Strategy A and B trade only approved pairs, and no pair was approved. Strategy C never cleared the minimum edge.
- **Sports scanner,** run alongside on the same ledger:

  | League | Strat | Trades | Settled | Failed (leg missed, unwound) | Realized | Fees | Still open (cost) |
  |---|---|---|---|---|---|---|---|
  | NBA | A | 15 | 1 | 14 | +$1.30 | $2.86 | $0 |
  | NBA | B | 27 | 1 | 24 | -$2.42 | $1.39 | 2 trades |
  | NCAAB | A | 56 | 3 | 53 | +$2.95 | $9.50 | $0 |
  | NCAAB | B | 72 | 10 (+4 unwound, 2 hedged) | 56 | +$58.50 | $28.13 | $187.80 |
  | NHL | A | 7 | 0 | 7 | $0 | $0 | $0 |
  | NHL | B | 15 | 1 | 13 | +$7.29 | $1.96 | $36.99 |

  Realized: +$67.62 on 192 attempts. "Failed" trades did not complete; any loss from unwinding a filled leg is included in realized. The B numbers rest on the simulated maker-fill rule (Part 2, section 5) and are not evidence that maker quotes fill.

## Settlement disagreements (the key number)

**0 of 16** cross-venue trades settled differently on the two venues. All 16 were sports games settled within hours. No long-dated non-sports position was ever opened, so this run gives **no evidence** on whether Kalshi and Polymarket US settle economics or crypto markets the same way. That question stays open until approved pairs trade and settle.

## What would change these verdicts

1. A full 24-hour (better, 7-day) run on a machine that stays up, with the fixed matcher, so edges are measured on clean pairs from the start.
2. Josh reviewing the 55 surviving pairs in the queue, and approving the gas and diesel pairs and the same-hour BTC and ETH pairs whose sources match. Strategy A and B then trade on paper and produce settlements.
3. Confirming Polymarket US's crypto resolution source against Kalshi's CF Benchmarks index.
4. Economics is the closest to GO. At about 3 points over the hurdle on about $1,300 of deployable capital, it is worth about $40 a year. It would need ten times the depth to matter.

Data: `data/allmarkets.db`, `data/allmarkets_ledger.db` (gitignored). Summary: `docs/evidence/allmarkets_summary.json`, from `scripts/allmarkets_report.py`.

# Part 2: Sports run, Kalshi vs Polymarket US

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

- **Evening run (6 to 11pm CT), new engine and ledger.** Taker-taker becomes worth demo testing if NBA or NHL in-play edges after fees appear more than a few times a night, last longer than one cycle at 30s polling, and Strategy A hedges more often than it unwinds. Command: `.venv/bin/arb run --paper --dashboard --duration 18000`, then `.venv/bin/arb settle` the next day.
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
