# Fixtures

| Folder | Origin | Use as evidence? |
|---|---|---|
| `kalshi/` | Real public responses recorded 2026-12-01 ~15:20 UTC from `api.elections.kalshi.com/trade-api/v2` (`arb scan --record`). Orderbooks trimmed to the top 25 levels per side. | Yes, as a point-in-time snapshot |
| `polymarket_us/` | Real public responses recorded 2026-12-01 ~15:20 UTC from `gateway.polymarket.us`. Image, color, chat and provider-id keys stripped for size. Books trimmed to 25 levels. | Yes, as a point-in-time snapshot |
| `odds_api/` | **SYNTHETIC.** No Odds API key was available. Games and start times are copied from the real Polymarket US fixtures; every sportsbook price is randomly generated around the Polymarket price with 4 to 5% vig, and one book is deliberately mispriced on every fifth game so the book-leg code paths (bet slips, IL fees) have something to show. | **No** |

Nothing account-specific is stored. `arb scan --record` scrubs account keys before writing.
