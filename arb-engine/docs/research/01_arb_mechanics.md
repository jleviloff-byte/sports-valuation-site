# 01: Arbitrage Mechanics

Checked: 2026-12-01

Scope: odds math, arb detection, stake sizing, why arbs exist and how long they last, risks, related strategies, and what this means for a scanner. Worked numbers were computed by hand for this doc. Source note: arxiv.org and princeton.edu could not be fetched directly from this environment, so figures from those papers come from search-indexed abstracts and summaries. Verify against the full text before quoting them externally.

---

## 1. Odds conversion, overround, arb detection

### Conversion formulas

| From | To decimal `d` | Implied probability `p` |
|---|---|---|
| American `+A` (A >= 100) | `d = 1 + A/100` | `p = 100 / (A + 100)` |
| American `-A` (A >= 100) | `d = 1 + 100/A` | `p = A / (A + 100)` |
| Decimal `d` | `d` | `p = 1/d` |
| Exchange / event contract price `c` (pays $1) | `d = 1/c` (before fees) | `p = c` |

Decimal back to American: if `d >= 2`, `A = +(d - 1) * 100`; if `d < 2`, `A = -100 / (d - 1)`.

Worked examples:
- `+150` gives `d = 2.50`, `p = 40.0%`.
- `-120` gives `d = 1 + 100/120 = 1.8333`, `p = 120/220 = 54.55%`.
- `-110` gives `d = 1.9091`, `p = 52.38%`.
- Kalshi-style YES at $0.47 gives `d = 2.1277` before fees, `p = 47%`.

### Overround, vig, hold

- **Overround** (booksum) `O = sum(1/d_i)` over all mutually exclusive outcomes. A fair book has `O = 1`.
- **Theoretical hold** (book's expected margin if action is balanced to equal payout) `= 1 - 1/O`.
- Industry pages often quote `O - 1` and call it hold ([Action Network hold calculator](https://www.actionnetwork.com/betting-calculators/hold-calculator), [Topend Sports](https://www.topendsports.com/sports-betting/tools/hold-calculator/)). The two differ slightly; be consistent in code.

Worked example, `-110 / -110`: `O = 0.5238 + 0.5238 = 1.0476`. Overround `4.76%`, theoretical hold `1 - 1/1.0476 = 4.55%`. Reduced juice `-105 / -105` gives roughly 2.4% hold ([deucescracked hold explainer](https://www.deucescracked.com/blog/sportsbook-hold-percentage-explained-vig-by-market-2026)). Player props commonly run 6 to 10% hold, main lines lower (same source).

**No-vig (fair) probability** for outcome i: `p_i_fair = (1/d_i) / O` (multiplicative method). Example: Pinnacle `-108 / -112` devigs to about `-110 / -110` ([SharpAPI no-vig explainer](https://sharpapi.io/learn/what-is-no-vig-odds)).

### Arb condition

Take the best available price for each outcome across all venues. An arb exists when

`S = sum_i (1 / d_i_best) < 1`, guaranteed return on total stake `= 1/S - 1`.

The outcomes must be mutually exclusive and exhaustive **under each venue's settlement rules** (see section 4).

**2-way worked example** (NBA moneyline, no draw):
- Book A: Team X `+110` (d = 2.10), `1/d = 0.47619`
- Book B: Team Y `+105` (d = 2.05), `1/d = 0.48780`
- `S = 0.96399 < 1`, so arb. Return `= 1/0.96399 - 1 = 3.74%`.

**3-way worked example** (soccer 1X2, 90 minutes):
- Home `2.60` at Book A (0.38462), Draw `3.60` at Book B (0.27778), Away `3.40` at Book C (0.29412)
- `S = 0.95651`, return `= 4.55%`.

These are illustrative. Vendor marketing says most real arbs pay 1 to 3% ([Rotowire / OddsJam promo](https://www.rotowire.com/news/oddsjams-arbitrage-betting-tool-finds-guaranteed-wins-claim-your-7-day-free-trial-now-111154)).

---

## 2. Stake sizing

### Equal payout across outcomes

With total budget `B`:

`stake_i = B * (1/d_i) / S`, payout on any outcome `= B / S`.

2-way example, `B = $1,000`:
- Stake X: `1000 * 0.47619 / 0.96399 = $493.97`, pays `493.97 * 2.10 = $1,037.34`
- Stake Y: `1000 * 0.48780 / 0.96399 = $506.03`, pays `506.03 * 2.05 = $1,037.36`
- Profit about **$37.35** either way.

3-way example, `B = $1,000`: stakes `$402.10 / $290.41 / $307.49`, payouts `$1,045.46 / $1,045.48 / $1,045.47`, profit about **$45.47**.

Variant: biasing stakes so one outcome breaks even and the others carry all the profit is legitimate, but it turns part of the position into a directional bet. Default to equal payout.

### Rounding

- **Sportsbooks** take stakes in cents (some round further, e.g. whole dollars on some promos). Rounding to the cent moves payouts by under a cent per dollar of odds; immaterial at normal sizes. Round each stake *down* to protect against overspending, then recompute the realized minimum payout and profit.
- **Exchanges / event contracts** trade integer contracts paying $1. Size by payout, not stake: choose contract count `N` (integer), then size the sportsbook leg as `N / d_book`. Fees also round. Kalshi's general taker fee is `ceil(0.07 * C * P * (1 - P))` to the next cent, with a lower maker rate and some markets on separate schedules ([next.io summary](https://next.io/prediction-markets/kalshi/fees/), [Kalshi fee schedule PDF](https://kalshi.com/docs/kalshi-fee-schedule.pdf)). Effective cost per contract is `P + fee/C`, so effective decimal odds `= 1 / (P + fee/C)`.

Worked hybrid example (fees per the general formula; confirm the current sports schedule before relying on it):
- Exchange: buy `N = 1,000` YES on Team X at $0.47. Fee `= ceil(0.07 * 1000 * 0.47 * 0.53) = ceil(17.437) = $17.44`. Cost `$487.44`. Effective `d = 2.0516`.
- Book: Team Y at `+100` (d = 2.00). Stake `1000 / 2.00 = $500.00`.
- `S = 0.48744 + 0.50000 = 0.98744`. Total outlay `$987.44`, payout `$1,000` either way, profit **$12.56 (1.27%)**.
- Note the per-order ceil: 1 contract at $0.47 pays a $0.02 fee (4.3% of price) instead of $0.0174 (3.7%). Small orders lose edge to rounding, so batch contracts into one order where possible.

### One leg capped

If leg k is capped at `cap_k < stake_k`, scale every leg by `f = cap_k / stake_k`. With several caps, use `f = min_k(cap_k / stake_k)`. Return percentage is unchanged; dollar profit scales by `f`.

Example: in the 2-way case Book A caps Team X at $200. `f = 200 / 493.97 = 0.4049`. Stake Y `= 506.03 * 0.4049 = $204.89`. Payouts `$420.00 / $420.02`, profit about **$15.11** on $404.89 outlay (same 3.74%). Caps are frequently the binding constraint, and limited accounts may be capped at a fraction of default (section 4).

---

## 3. Why arbs exist and how long they last

### Causes

- **Different bookmaker business models.** Grant, Oikonomidis, Bruce and Johnson (European Journal of Finance, 2018) split books into "position-takers" (move odds rarely, actively restrict informed bettors) and "book-balancers" (move odds actively, few restrictions). The price gap between the two creates arbs: they find 545 arbitrage portfolios, and about 50% require betting the favourite at a position-taking book, which is exactly the book that restricts winners ([EconPapers record](https://econpapers.repec.org/RePEc:taf:eurjfi:v:24:y:2018:i:18:p:1799-1816), [Nottingham repository](https://nottingham-repository.worktribe.com/output/919012/new-entry-strategic-diversity-and-efficiency-in-soccer-betting-markets-the-creation-and-suppression-of-arbitrage-opportunities)).
- **Stale lines / slow books.** Sharp books move first and recreational books lag. One data vendor claims recreational books can take 30 to 60 seconds to update, but this is not backed by published data ([SharpAPI arbitrage explainer](https://sharpapi.io/learn/sports-betting-arbitrage-explained)).
- **Sharp vs soft books.** Pinnacle runs about 1 to 3% overround and a volume model, and its no-vig line is widely used as the fair-odds benchmark ([SharpAPI](https://sharpapi.io/learn/what-is-no-vig-odds), [Complete Sports on Pinnacle's model](https://www.completesports.com/pinnacles-low-margin-business-model/)). Soft books shade lines toward recreational demand and manage risk by limiting accounts instead.
- **Bookmaker vs exchange markets.** Franck, Verbeek and Nüesch (2013) analyse arbs between bookmakers and the betting exchange and report 102 intra-market arbs where price gaps exceed commissions ([Univ. Fribourg PDF](https://unifr.ch/tim/en/assets/public/uploads/Publication%20list/2013/Franck_Verbeek_N%C3%BCesch_2013.pdf)).
- **Promo pricing.** Odds boosts, bonus bets and profit boosts deliberately post off-market prices. These are the most reliable source of "arbs" in US regulated books (section 5).

### Frequency and duration (published numbers)

| Source | Setting | Finding |
|---|---|---|
| Princeton senior thesis (2025) | US live moneylines, web-scraped | Arbs present in about **4.5% of scraped game time**, lasting about **13 seconds** under favorable conditions; geolocation (cannot bet in two states at once) makes them hard to exploit ([Princeton thesis record](https://theses-dissertations.princeton.edu/signposting/describedby/437f7731-67ad-4af7-a1e6-648c1d003d46)) |
| UZH bachelor thesis (Cambria) | European online pre-match | Mean arb duration **10.0 min** (Switzerland), **8.0 min** (Finland), about **6 to 7 min** in liberalized markets; Norway near 0. Cites prior work finding arbs in **fewer than 1 in 1,000 matches** ([UZH PDF](https://www.oec.uzh.ch/dam/jcr:190863d3-d0c0-4db6-9f19-59f20dfda7e0/BA%20Thesis%20Cambria.pdf)) |
| Univ. of Amsterdam MSc thesis (van der Sluijs, 2015) | European online | More competition is associated with **longer** arb duration ([Kansspelautoriteit PDF](https://kansspelautoriteit.nl/publish/pages/5547/scriptie_len_van_der_sluijs.pdf)) |
| EFMA 2015 paper | Online betting markets | Arbs arise daily and become **more frequent near the end of the betting period** ([EFMA 2015 PDF](https://efmaefm.org/0efmameetings/EFMA%20ANNUAL%20MEETINGS/2015-Amsterdam/papers/EFMA2015_0502_fullpaper.pdf)) |
| Vendor claims (OddsJam promo copy, others) | US books | Arbs close "in minutes, sometimes seconds," e.g. 90 seconds; 1 to 3% typical yield ([Rotowire / OddsJam](https://www.rotowire.com/news/oddsjams-arbitrage-betting-tool-finds-guaranteed-wins-claim-your-7-day-free-trial-now-111154)). Unaudited |

Takeaway: live arbs last seconds; pre-match arbs can last minutes, mostly in thinner markets. All academic numbers are theses or older European data; none is a peer-reviewed US measurement of duration.

---

## 4. Risks

- **Leg risk (execution).** Leg 1 fills, leg 2 moves, gets rejected or is cut to a lower max. Given 13-second live windows ([Princeton thesis](https://theses-dissertations.princeton.edu/signposting/describedby/437f7731-67ad-4af7-a1e6-648c1d003d46)), the residual is an unhedged directional position. Mitigation: place the harder (lower-limit, faster-moving, soft) leg first; pre-compute a fallback hedge price.
- **Palpable / obvious error voids.** DraftKings defines an obvious error as odds "materially different from those available in the general market"; BetMGM may void or resettle at the "correct price" ([OddsShopper](https://www.oddsshopper.com/articles/betting-101/why-did-my-bet-get-voided), [BetMGM MA house rules](https://massgaming.com/wp-content/uploads/BetMGM-House-Rules-1.10.25.pdf)). Caesars says it will not void for obvious error without regulator approval where required ([Caesars IL house rules](https://caesars.com/sportsbook-and-casino/il/support/house-rules/)). In one DraftKings case, 18 states allowed voiding while NJ and CT made the book pay ([Boston.com](https://www.boston.com/sports/sports-betting/2024/01/17/he-hit-three-monster-bets-and-then-the-sportsbook-wouldnt-pay/)). The fattest "arbs" are the ones most likely to be voided, leaving the other leg naked.
- **Settlement rule mismatch.** Tennis retirement is the textbook case: DraftKings full match (WTA) / first set (ATP), FanDuel and BetMGM one set, Caesars full match ([Action Network](https://www.actionnetwork.com/tennis/tennis-betting-rules-player-retires-rain-weather-delay)); Pinnacle voids if the first set is not completed ([Pinnacle help](https://pinnaclesports.freshdesk.com/support/solutions/articles/1000115722-how-is-retirement-or-disqualification-of-tennis-players-treated-)). One leg voids, the other settles: no longer an arb. Other common mismatches: soccer 90 minutes vs including extra time, NHL/NFL moneylines with vs without OT (2-way vs 3-way regulation), MLB listed-pitcher vs action, postponement windows (some books use 48-hour or one-week rules, same Action Network source), player props on DNP. Event contracts settle on their own rulebook, which may not match any sportsbook.
- **Capital lockup.** Stakes are tied up until settlement (futures: months). Annualize: a 2% arb settling in 2 hours is very different from a 2% futures arb settling in 6 months (about 4% annualized). Balances also fragment across many books, so idle cash drags realized return.
- **Account limiting ("gubbing").** Massachusetts Gaming Commission data: **0.64%** of MA accounts limited as of Dec 10, 2024; **57.6%** of limited bettors cut to 1 to 24% of the default max; BetMGM said it limits about 1% of MA patrons ([Covers](https://www.covers.com/industry/massachusetts-limiting-sports-betting-prediction-markets-exchanges-sharps-box-september-2025), [SBC Americas](https://sbcamericas.com/2025/09/30/mgc-data-limiting-bettors-ma/)). MA now requires books to notify limited bettors, effective June 1, 2026 ([Covers](https://www.covers.com/industry/massachusetts-bettors-could-soon-have-wagerning-limitations-explained-dec-18-2025)). Kaunitz et al. (2017) made about 8.5% on real-money value bets before bookmakers "severely limit[ed]" their accounts within weeks ([MIT Technology Review](https://www.technologyreview.com/2017/10/19/67760/the-secret-betting-strategy-that-beats-online-bookmakers/), [arXiv 1710.02824](https://arxiv.org/abs/1710.02824)). Arbing is easy to fingerprint (only betting stale off-market prices, odd stake amounts).
- **Geolocation.** US regulated books require you to be physically in-state at bet time, so cross-state arbs are not executable by one person ([Princeton thesis](https://theses-dissertations.princeton.edu/signposting/describedby/437f7731-67ad-4af7-a1e6-648c1d003d46)). For a Chicago user, the venue set is Illinois-licensed books plus any CFTC-regulated event-contract exchanges available in Illinois.

---

## 5. Related strategies and how they differ

| Strategy | What it is | Risk-free? | Notes |
|---|---|---|---|
| **Arbitrage** | `S < 1` across venues; lock profit | Yes, if both legs settle under matching rules | Small (1 to 3%), short-lived, triggers limits |
| **Middle** | Bet both sides at different lines (e.g. Team A +10.5 and Team B -7.5) so both can win if result lands between ([Oregon Health Authority glossary](https://www.oregon.gov/oha/HSD/Problem-Gambling/Documents/Sports%20Gambling%20Terminology.pdf)) | No: usually a small loss if the middle misses, big win if it hits | Positive EV only when hit probability times payoff beats the combined vig; "more losing tickets than winners" ([SI](https://www.si.com/betting/2020/06/27/gambling-101-middle-betting)) |
| **Low-hold** | Both sides at best prices sum to a small positive hold (`S` slightly above 1, e.g. under 1 to 3%) ([deucescracked](https://www.deucescracked.com/blog/sportsbook-hold-percentage-explained-vig-by-market-2026)) | No: small guaranteed loss | Used to clear rollover / earn rewards cheaply, or to hedge promos |
| **+EV vs sharp line** | Bet any price better than the Pinnacle/Circa no-vig fair price ([SharpAPI](https://sharpapi.io/learn/what-is-no-vig-odds)) | No: positive expectation, real variance | Kaunitz et al. did this with bookmakers' own consensus: 8.5% real-money return, then limited ([MIT TR](https://www.technologyreview.com/2017/10/19/67760/the-secret-betting-strategy-that-beats-online-bookmakers/)). Beating the closing line correlates with limits being *raised* in MA data, oddly ([SBC Americas](https://sbcamericas.com/2025/09/30/mgc-data-limiting-bettors-ma/)) |
| **Promo conversion / matched betting** | Hedge a bonus bet (stake not returned) on the opposite side to convert it to cash | Yes, for the locked portion | Good conversion is 70%+ of face value; about 70% at +200, about 52% at +110 ([Topend Sports bonus bet calculator](https://www.topendsports.com/sport/betting-tools/bonus-bet-calculator.htm), [Action Network](https://www.actionnetwork.com/education/bonus-bet-conversion)) |

### Where retail "arb" profit actually comes from

No source directly measures the split, so this is an inference, but the evidence points one way: **for a US retail bettor, durable profit comes from promo conversion first and +EV betting second; pure cross-book arbitrage is a minor, decaying source.**

- Pure arbs are rare (fewer than 1 in 1,000 matches in older European data), short (about 13 seconds live in US data), and about half sit at books that restrict informed bettors ([UZH](https://www.oec.uzh.ch/dam/jcr:190863d3-d0c0-4db6-9f19-59f20dfda7e0/BA%20Thesis%20Cambria.pdf), [Princeton](https://theses-dissertations.princeton.edu/signposting/describedby/437f7731-67ad-4af7-a1e6-648c1d003d46), [Grant et al.](https://econpapers.repec.org/RePEc:taf:eurjfi:v:24:y:2018:i:18:p:1799-1816)).
- Promos are large and subsidized: promotional deductions typically eliminate about a third of a state's taxable GGR ([Bloomberg Tax](https://news.bloombergtax.com/antitrust/states-should-get-all-the-facts-before-subsidizing-free-bets)); Missouri books issued $560.5M in promo credits in the early months of launch ([Gambling Insider](https://www.gamblinginsider.com/?p=108030)). A $500 bonus bet converted at 70% is $350 locked, the same as a 3.5% arb on $10,000 of turnover.
- The trend is down: operators cut February 2026 acquisition and retention spend about 25% year over year across six states ([Casino.org](https://www.casino.org/news/sportsbooks-slashing-post-super-bowl-promo-spending/)), and matched-betting hourly rates are reported lower in 2026 than 2021 ([Topend Sports](https://www.topendsports.com/sport/betting-tools/bonus-bet-calculator.htm)).
- Many "arbs" a scanner flags at US books are boosted prices or stale soft lines, i.e. promo or +EV opportunities wearing an arb label.

---

## 6. Implications for the build

1. **Normalize everything to decimal odds net of fees**, with exchange fees modeled per order including ceil rounding; never compare raw contract prices to book odds.
2. **Encode settlement rules as data per venue x sport x market** (OT inclusion, retirement rule, listed pitcher, postponement window, DNP). Only pair legs whose rules make the outcomes exhaustive and mutually exclusive; otherwise flag "rule mismatch" instead of "arb."
3. **Timestamp every quote and enforce staleness thresholds** (seconds for live, minutes for pre-match). Show quote age next to every opportunity; drop live arbs older than about 10 seconds by default.
4. **Size by payout with caps and integer contracts**: compute `f = min(cap/stake)`, round book stakes down to cents and contract counts down to integers, then report realized worst-case profit, not theoretical.
5. **Flag palpable-error risk**: any leg priced far outside the no-vig consensus (e.g. more than X% from Pinnacle fair) should be marked "likely void" rather than ranked as the top arb.
6. **Rank by annualized return and capital lockup**, not raw percentage; include settlement time and venue balance fragmentation.
7. **Add promo conversion and +EV (vs sharp no-vig) modes** alongside pure arb, since that is where retail profit actually comes from; reuse the same devig and sizing engine.
8. **Restrict the venue set to what the user can legally hit from one location** (Illinois-licensed books plus available regulated exchanges) to avoid surfacing non-executable cross-state arbs.
