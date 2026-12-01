# 02: Sportsbooks, Illinois Fees, Limits, and Odds Data

Checked: 2026-12-01

Method note: this session's network blocked direct fetches of igb.illinois.gov, lrb.ilga.gov, the-odds-api.com, covers.com and actionnetwork.com. Facts below come from search-result extracts of those pages and secondary reporting. Items marked **[verify]** should be confirmed against the primary page before money is at risk.

---

## 1. Sportsbooks live online in Illinois

Ten online/mobile brands are licensed and operating in Illinois as of November 2026 ([RotoWire, Nov 2026](https://www.rotowire.com/betting/illinois); [JustGamblers](https://justgamblers.com/illinois/sports-betting/); [IllinoisBet](https://www.illinoisbet.com/)):

| Brand | Odds API key (likely) | Notes |
|---|---|---|
| DraftKings | `draftkings` | per-bet fee (see 3) |
| FanDuel | `fanduel` | per-bet fee (see 3) |
| BetMGM | `betmgm` | $2.50 minimum bet instead of fee |
| Caesars | `williamhill_us` | $0.25 fee |
| Fanatics | `fanatics` | $0.25 fee |
| bet365 | not in Odds API US regions [verify] | $0.25 fee on bets under $10 |
| BetRivers | `betrivers` | raised minimum bet ([Deadspin](https://deadspin.com/legal-betting/fanduel-reinstates-50-cent-betting-fee-for-illinois-customers/)) |
| Hard Rock Bet | `hardrockbet` (us2) | $2 minimum bet |
| theScore Bet (formerly ESPN Bet) | `espnbet` (us2) [verify key renamed] | ESPN Bet rebranded to theScore Bet on 2025-12-01 ([CDC Gaming](https://cdcgaming.com/brief/a-new-dawn-for-penn-espn-bet-is-replaced-with-thescore-bet/)) |
| Circa Sports | not covered by Odds API [verify] | |

- Official list: IGB "Authorized Operating Sportsbooks" page, [igb.illinois.gov/sports-wagering/sports-authorized-operating-sportsbooks.html](https://igb.illinois.gov/sports-wagering/sports-authorized-operating-sportsbooks.html). An IGB June 2026 release counted "13 active and approved sportsbooks" (retail + online) ([IGB June 2026 release PDF](https://www.illinois.gov/content/dam/soi/en/web/illinois/iisnewsattachments/32616-061226-r-gaming-board-meeting-june-2026-final.pdf.pdf)).
- Offshore sites (BetOnline, Bovada, MyBookie) appear in The Odds API "us" region but are **not** licensed in Illinois. Exclude them from the engine.
- Prediction markets/exchanges (Novig, Polymarket US, ProphetX, Kalshi) are a separate category and not IGB-licensed sportsbooks; The Odds API exposes some under region `us_ex` ([search extract of Odds API v4 docs](https://the-odds-api.com/liveapi/guides/v4/)).

## 2. Bet-placement APIs and ToS on automation

**No US-licensed sportsbook offers a public bet-placement API.** FanDuel "does not publish a public developer REST API" for its sportsbook and DraftKings "does not offer a public API for developers" for betting ([SharpAPI developer guide](https://sharpapi.io/learn/what-is-a-sportsbook-api); [Apidog](https://apidog.com/blog/draftkings-api)). Unofficial endpoints exist but are undocumented and can break ([jaebradley/draftkings_client](https://github.com/jaebradley/draftkings_client)). Commercial odds APIs are read-only. Implication: execution must be manual (human taps the bet slip).

ToS findings:

| Book | Automation language | Arbitrage / promo language |
|---|---|---|
| DraftKings | "DraftKings players are humans, not bots! The use of automation tools such as browser scripts or bots is prohibited." ([DK Fair Play](https://www.draftkings.com/fantasy-fair-play-commitment)). Sportsbook ToU prohibited conduct includes using bots, scripts or programs, "including automatically placing bets or wagers" ([DK Sportsbook ToU, MI version](https://sportsbook.draftkings.com/legal/mi-terms-of-use)) | Reserves right to limit stakes/accounts at discretion (same ToU) [verify IL text] |
| FanDuel | State T&Cs forbid using automated programs to place bets on any part of the site ([FanDuel T&C](https://sportsbook.fanduel.com/terms)); Alberta version also bans "artificial intelligence or player-assistance software" ([FanDuel AB](https://ab.sportsbook.fanduel.ca/terms)) | Max/min stakes "set by FanDuel" per selection; winnings above limits not paid ([FanDuel T&C](https://sportsbook.fanduel.com/terms)) |
| BetMGM | Bots/automated systems "to gamble or exploit" are grounds for action; promotions "can be restricted on an individual Account basis at any time" ([BetMGM UK terms](https://www.betmgm.co.uk/terms); US text not retrieved [verify]) | BetMGM reportedly shares data with other books to flag arb accounts and watches "unusual stake amounts" ([BetHQ](https://www.bethq.com/articles/betmgm-account-restricted-or-suspended/), secondary) |
| Caesars | "The patron agrees not to use any form of bots or artificial intelligence (AI) patrons during online sessions." Unfair practices include "the use of BOTs, AI, multiple account use" ([Caesars T&C](https://www.caesars.com/sportsbook-and-casino/support/terms-and-conditions-privacy)) | Not found in extracts |
| Fanatics | Promo terms prohibit "automated systems or bots" for referral sharing ([Fanatics promo ALL_1406](https://sportsbook.fanatics.com/promo-terms/2024/Acquisition/ALL_1406.pdf)); bet-placement bot clause not found in extracts [verify ToS] | House Rules ([MD](https://sportsbook.fanatics.com/legal/md/house-rules)) not retrieved in full |
| theScore Bet (ex-ESPN Bet) | Not retrieved [verify]; PENN migrated ESPN Bet accounts to theScore Bet 2025-12-01 ([CDC Gaming](https://cdcgaming.com/brief/a-new-dawn-for-penn-espn-bet-is-replaced-with-thescore-bet/)) | Not retrieved |

Takeaways: arbitrage itself is legal and rarely named explicitly in US ToS; books handle it with discretionary limits. Automated placement is explicitly banned at DK, FD, Caesars, and BetMGM (UK). Design the engine as alert-only with human execution.

## 3. Illinois per-wager tax and pass-through fees

### 3a. State tax (operator-paid)

- Statute: [230 ILCS 45/25-90](https://lrb.ilga.gov/legislation/ilcs/documents/023000450K25-90.htm). Effective **2025-07-01**. **$0.25 per wager for the first 20,000,000 annual combined Tier 1 and Tier 2 wagers; $0.50 per wager above 20,000,000**, counted per licensee, regardless of outcome. Counter is per fiscal year (July to June) per the statute wording ([Daily Herald](https://www.dailyherald.com/?p=1334744); [Covers](https://www.covers.com/industry/illinois-sba-new-sports-betting-tax-per-bet-passed-june-2025)). This stacks on the graduated revenue tax.
- Repeal attempt HB 5143 (2026) died in committee / missed the April 17 crossover deadline; the per-wager tax remains in effect ([LegalOnlineSportsbooks, Jun 2026](https://www.legalonlinesportsbooks.com/news/illinois-sports-betting-tax-stack-hb-5143-chicago-municipal-06-04-2026/); [Gambling Insider](https://www.gamblinginsider.com/news/110781/illinois-repeal-per-bet-tax-wagers-decline-hb5143)). FY2027 budget text not checked [verify].
- FD and DK alone remitted >$50M in per-wager tax by April 2026 (same source).

### 3b. Bettor-facing fees and minimums (current best info)

| Book | Fee per bet | Exemptions | Status / dates |
|---|---|---|---|
| FanDuel | **$0.50** | Bonus-bet wagers, **straights ≥ $25**, **parlays ≥ $10** exempt | Started 2025-09-01; paused April 2026 (through ~2026-06-19); **reinstated 2026-10-07** ([Covers, Oct 2026](https://www.covers.com/industry/fan-duel-illinois-per-bet-fee-is-back-and-casual-bettors-take-the-hit-oct-7-2026); [Yogonet](https://www.yogonet.com/international/news/2026/10/09/126777-fanduel-reinstates-50cent-transaction-fee-on-qualifying-illinois-bets-to-cover-perwager-tax); [SBC Americas, pause](https://sbcamericas.com/2026/04/10/fanduel-eliminates-per-wager-illinois/)) |
| DraftKings | **$0.50** (some reports $0.25/$0.50 tracking DK's tax tier) | **Singles ≥ $50**, parlays ≥ $10, bonus-bet tokens, Silver tier+ loyalty exempt | Effective 2025-09-01 ([Legal Sports Report](https://www.legalsportsreport.com/235628/draftkings-joins-fanduel-with-illinois-sports-betting-fee/); [Intergame](https://www.intergameonline.com/igaming/draftkings-joins-fanduel-in-charging-illinois-wagering-transaction-fee)). No 2026 change found [verify] |
| Caesars | $0.25 | none found | Aug 2025 ([Covers](https://www.covers.com/industry/caesars-sportsbook-illinois-per-bet-tax-sports-betting-august-2025)) |
| Fanatics | $0.25 | none found | 2025 ([LSR operator table](https://www.legalsportsreport.com/240624/illinois-sports-betting-minimum-fee-details-for-each-operator/)) |
| bet365 | $0.25 | only on bets < $10 | 2025 (same LSR table) |
| BetMGM | no fee | $2.50 minimum bet | July 2025 ([LSR](https://www.legalsportsreport.com/237804/betmgm-hard-rock-bet-set-il-sports-betting-minimums/)) |
| Hard Rock Bet | no fee | $2 minimum bet | July 2025 (same) |
| BetRivers | no fee | raised minimum | ([Deadspin](https://deadspin.com/legal-betting/fanduel-reinstates-50-cent-betting-fee-for-illinois-customers/)) |

### 3c. Impact on a two-leg arb (fee = $0.50 per charged leg)

Gross profit = total stake x arb edge. Fee scenarios: one leg at a $0.50 book ($0.50) or both legs ($1.00). Net edge = net profit / total stake.

| Total stake | Arb edge | Gross | Fee (1 leg) | Net (1 leg) | Net edge (1 leg) | Fee (2 legs) | Net (2 legs) | Net edge (2 legs) |
|---|---|---|---|---|---|---|---|---|
| $50 | 1% | $0.50 | $0.50 | $0.00 | 0.00% | $1.00 | -$0.50 | -1.00% |
| $50 | 2% | $1.00 | $0.50 | $0.50 | 1.00% | $1.00 | $0.00 | 0.00% |
| $50 | 3% | $1.50 | $0.50 | $1.00 | 2.00% | $1.00 | $0.50 | 1.00% |
| $100 | 1% | $1.00 | $0.50 | $0.50 | 0.50% | $1.00 | $0.00 | 0.00% |
| $100 | 2% | $2.00 | $0.50 | $1.50 | 1.50% | $1.00 | $1.00 | 1.00% |
| $100 | 3% | $3.00 | $0.50 | $2.50 | 2.50% | $1.00 | $2.00 | 2.00% |
| $250 | 1% | $2.50 | $0.50 | $2.00 | 0.80% | $1.00 | $1.50 | 0.60% |
| $250 | 2% | $5.00 | $0.50 | $4.50 | 1.80% | $1.00 | $4.00 | 1.60% |
| $250 | 3% | $7.50 | $0.50 | $7.00 | 2.80% | $1.00 | $6.50 | 2.60% |
| $500 | 1% | $5.00 | $0.50 | $4.50 | 0.90% | $1.00 | $4.00 | 0.80% |
| $500 | 2% | $10.00 | $0.50 | $9.50 | 1.90% | $1.00 | $9.00 | 1.80% |
| $500 | 3% | $15.00 | $0.50 | $14.50 | 2.90% | $1.00 | $14.00 | 2.80% |

Break-even arb edge with both legs charged = $1.00 / stake: 2.0% at $50, 1.0% at $100, 0.4% at $250, 0.2% at $500.

Exemptions change this materially (engine rule):
- FanDuel leg ≥ $25 straight: fee $0. DraftKings leg ≥ $50 single: fee $0 (if 2025 policy still holds).
- So a $100+ total-stake arb typically pays $0 at FD and $0 at DK if the DK leg is ≥ $50. Fees bite mainly at small stakes, i.e. the $50 row above is the realistic worst case.
- Engine should compute fee per leg: `fee(book, stake, bet_type)` with these thresholds, plus $0.25 flat at Caesars/Fanatics, and $0.25 at bet365 under $10.

## 4. Account limiting

- Hard data (Massachusetts Gaming Commission, Dec 2024 to Sep 2025): **0.64%** of MA sports betting accounts were limited; **57.6%** of limited bettors were cut to 1-24% of the default max bet, **12.7%** to under 1% of default max ([Yahoo Sports](https://sports.yahoo.com/articles/massachusetts-bettors-could-soon-wagering-181900695.html); [SBC Americas](https://sbcamericas.com/2025/09/30/mgc-data-limiting-bettors-ma/)). Limiting correlated with consistently beating the closing line ([Yogonet](https://www.yogonet.com/international/news/2025/10/03/115648-massachusetts-regulators-probe-sportsbook-limits-on-winning-bettors-rewards-for-losers)).
- MA rule effective 2026-06-01: operators must notify limited customers within 48 hours with an individualized reason ([Gaming Intelligence](https://www.gamingintelligence.com/sectors/betting/231532-massachusetts-first-to-require-sportsbooks-to-justify-account-limits-on-winning-bettors/); [SCCG, Jun 2026](https://sccgmanagement.com/sccg-articles/2026/06/02/massachusetts-becomes-first-state-mandate-specific/)). Illinois has no equivalent rule found.
- Timing: no rigorous public data. Vendor/blog estimates conflict, e.g. BetMGM 1-4 weeks, FanDuel 2-4 months of heavy activity ([Avo](https://www.avo.bet/articles/how-to-avoid-sportsbook-limits); [ClawArbs](https://clawarbs.com/blog/best-sportsbooks-arbitrage-betting/)), treat as anecdotal.
- What limits look like: max stake cut heavily "often to the point of it no longer being viable" ([Wikipedia: Arbitrage betting](https://en.wikipedia.org/wiki/Arbitrage_betting)); typical reports are stake caps of a few dollars, removal from promotions/boosts, and closure in some cases ([Avo](https://www.avo.bet/articles/is-arbitrage-betting-legal)). BetMGM flags odd stake sizes (e.g. $103.47) ([BetHQ](https://www.bethq.com/articles/betmgm-account-restricted-or-suspended/)).
- Planning assumption: each IL account is a depleting asset; budget for limits within weeks to a few months per book, round stakes, and track per-book max-bet over time.

## 5. Odds data providers

| Provider | Pricing | Latency | IL-relevant books | Notes |
|---|---|---|---|---|
| **The Odds API** | Free 500 credits/mo; 20K $30; 100K $59; 5M $119; 15M $249 ([sportsapis.dev review 2026](https://sportsapis.dev/apis/the-odds-api); [the-odds-api.com](https://the-odds-api.com/)) [verify current] | Pre-match max ~60s-2min, in-play ~40s ([Bets API page](https://the-odds-api.com/sports-odds-data/bets-api.html); [TheRundown compare](https://therundown.io/compare/the-odds-api)) | us: DK, FD, BetMGM, Caesars (`williamhill_us`), BetRivers, Fanatics [verify]; us2: Hard Rock, ESPN Bet/theScore, Bally, Fliff ([Bookmaker APIs](https://the-odds-api.com/sports-odds-data/bookmaker-apis.html)) | REST polling, simple, cheap |
| OpticOdds | No public price; reports range from $299 entry to ~$5,000/mo per sport ([SportsGameOdds compare](https://sportsgameodds.com/compare/opticodds), competitor) | Streaming, sub-second claimed | Broad US incl. bet365, Circa | Enterprise; overkill for solo |
| OddsJam API | No public API price; reportedly runs on OpticOdds infra ([SportsGameOdds](https://sportsgameodds.com/blog/optic-odds-vs-sports-game-odds)) | same as Optic | broad | Consumer tool $79-$499/mo has built-in arb screen |
| SportsGameOdds | Free (10 req/min, 2,500 objects/mo); paid ~$99-$499/mo ([SGO pricing](https://sportsgameodds.com/pricing)) | WebSocket on higher tiers | most US books | Per-object pricing |
| TheRundown | Tiered ([pricing](https://therundown.io/pricing/api)) | claims sub-second | major US books | Alternative |
| OddsPapi | Larger free tier claimed ([OddsPapi](https://oddspapi.io/blog/best-odds-apis-2026-comparison/)) | n/a | 300+ books | Less-established |

**Recommendation for a solo budget user: The Odds API**, starting on 20K ($30) for development and moving to 100K ($59) or 5M ($119) for live scanning. Reasons: transparent pricing, covers 8 of the 10 IL books, documented REST v4, per-call cost visible in headers. Its 40s-2min refresh is slow for true arbs (most close in seconds to minutes), so treat signals as "check now" alerts and confirm on the book's app before betting.

### The Odds API v4 reference

Doc: https://the-odds-api.com/liveapi/guides/v4/ (fetch blocked in this session; shapes below from search extracts plus the published v4 spec [verify on first live call]).

Endpoints:
- `GET https://api.the-odds-api.com/v4/sports?apiKey=KEY` (list sports; **costs 0 credits** ([v4 docs](https://the-odds-api.com/liveapi/guides/v4/)))
- `GET https://api.the-odds-api.com/v4/sports/{sport}/odds?apiKey=KEY&regions=us,us2&markets=h2h,spreads,totals&oddsFormat=american&dateFormat=iso`
  - `regions`: `us`, `us2`, `us_dfs`, `us_ex`, `uk`, `eu`, `au` (comma-separated)
  - `markets`: `h2h`, `spreads`, `totals` (featured); `outrights`; player props via the per-event endpoint
  - `oddsFormat`: `decimal` (default) or `american`
  - `bookmakers`: comma list (e.g. `draftkings,fanduel,betmgm`); overrides `regions`. Each group of up to 10 bookmakers counts as 1 region for cost [verify]
  - optional: `dateFormat` (`iso`/`unix`), `eventIds`, `commenceTimeFrom`, `commenceTimeTo`
- `GET /v4/sports/{sport}/events/{eventId}/odds` (per-event, any market incl. props)

Response (array of events):
```json
[
  {
    "id": "e912304de2b2ce35b473ce2ecd3d1502",
    "sport_key": "americanfootball_nfl",
    "sport_title": "NFL",
    "commence_time": "2026-12-06T18:00:00Z",
    "home_team": "Chicago Bears",
    "away_team": "Green Bay Packers",
    "bookmakers": [
      {
        "key": "draftkings",
        "title": "DraftKings",
        "last_update": "2026-12-01T15:02:11Z",
        "markets": [
          {
            "key": "spreads",
            "last_update": "2026-12-01T15:02:11Z",
            "outcomes": [
              { "name": "Chicago Bears", "price": -110, "point": 2.5 },
              { "name": "Green Bay Packers", "price": -110, "point": -2.5 }
            ]
          }
        ]
      }
    ]
  }
]
```
`point` is present only for spreads/totals; totals outcomes are named `Over`/`Under`.

Quota headers on every response ([v4 docs](https://the-odds-api.com/liveapi/guides/v4/)):
- `x-requests-remaining`: credits left this period
- `x-requests-used`: credits used this period
- `x-requests-last`: cost of the last call

Sport keys: NFL `americanfootball_nfl`, NCAAF `americanfootball_ncaaf`, NBA `basketball_nba`, NCAAB `basketball_ncaab`, NHL `icehockey_nhl`, MLB `baseball_mlb` ([NFL page](https://the-odds-api.com/sports/nfl-odds.html); [NBA page](https://the-odds-api.com/sports/nba-odds.html); others per v4 sports list [verify via /v4/sports]).

**Credit cost formula (odds endpoint):** `cost = (number of markets) x (number of regions)` ([v4 docs](https://the-odds-api.com/liveapi/guides/v4/); [docs.rs client](https://docs.rs/the-odds-api/0.2.0/src/the_odds_api/client.rs.html)). Historical odds: 10 x markets x regions ([sportsapis.dev](https://sportsapis.dev/apis/the-odds-api), secondary).

Budget math: 3 markets x 2 regions (`us,us2`) = 6 credits/call. Polling one sport every 60s for 24h = 1,440 calls = 8,640 credits/day, about 259K/month, so above the 100K tier. Practical plan: poll only sports with games in the next ~24h, every 2-5 min pre-game, using the `bookmakers` param restricted to the 8 IL books (counts as 1 region), giving 3 credits/call; 6 sports x every 3 min x 16 h/day is about 1,920 calls/day, 5,760 credits/day, about 173K/month, which fits the 5M ($119) tier with large headroom.
