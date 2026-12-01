# 03: Prediction markets (Kalshi, Polymarket US, others)

Checked: 2026-12-01

How this was checked: the official docs were read in raw form (Kalshi's published OpenAPI 3.38.0 and AsyncAPI specs, plus the `.md` pages from `docs.kalshi.com` and `docs.polymarket.us`). Public endpoints were also called live on 2026-12-01 to confirm response shapes. Authenticated endpoints were **not** exercised because no keys were used. Anything marked "unverified" needs a check with real keys before money moves.

---

## 0. Changes to know about before writing code (several assumptions in the brief are outdated)

1. **The Kalshi legacy order writes are gone.** `POST /portfolio/orders`, `DELETE /portfolio/orders/{id}` and their amend/decrease/batch forms now return `410 Gone` with code `deprecated_v1_order_endpoint`. Create orders with `POST /portfolio/events/orders` and cancel them with `DELETE /portfolio/events/orders/{order_id}`. The new body uses `side: bid|ask` (YES book only) and `price` as a dollar string, and has no `action`, `yes_price` or `no_price` ([Kalshi OpenAPI, CreateOrderV2](https://docs.kalshi.com/openapi.yaml); [Create Order (V2)](https://docs.kalshi.com/api-reference/orders/create-order-v2)).
2. **Kalshi prices and counts are now fixed-point strings.** The orderbook is `orderbook_fp.yes_dollars` / `orderbook_fp.no_dollars`, with entries like `["0.6300","2.00"]`. Market fields are `yes_bid_dollars`, `yes_ask_dollars` and so on. The integer-cent fields `yes_bid` and `yes_ask` are no longer on the Market object (checked live on [GET /markets/{ticker}](https://api.elections.kalshi.com/trade-api/v2/markets/KXNBAGAME-26DEC06LACMIN-MIN)). Counts can be fractional, down to 0.01 ([FixedPointCount schema](https://docs.kalshi.com/openapi.yaml)).
3. **Kalshi now recommends Ed25519 keys.** RSA-PSS still works. Both key types use the same headers and the same pre-sign text ([API Keys](https://docs.kalshi.com/getting_started/api_keys)).
4. **Kalshi rate limits are token buckets,** not a flat requests-per-second figure ([Rate Limits](https://docs.kalshi.com/getting_started/rate_limits)).
5. **Kalshi lists two binary markets per game, one per team. Polymarket US lists one instrument per game,** with the first team in the slug as the long side and the second team as the short side ([Polymarket Orders overview](https://docs.polymarket.us/api-reference/orders/overview)). Cross-venue matching has to be built around this.

---

## 1. Kalshi

### 1.1 Hosts
| Use | URL | Source |
|---|---|---|
| Prod REST (primary) | `https://external-api.kalshi.com/trade-api/v2` | [OpenAPI servers](https://docs.kalshi.com/openapi.yaml) |
| Prod REST (shared, also supported) | `https://api.elections.kalshi.com/trade-api/v2` | [OpenAPI servers](https://docs.kalshi.com/openapi.yaml); returned 200 live on `/exchange/status` |
| Demo REST | `https://external-api.demo.kalshi.co/trade-api/v2` or `https://demo-api.kalshi.co/trade-api/v2` | [OpenAPI servers](https://docs.kalshi.com/openapi.yaml); `demo-api` returned 200 live |
| Prod WebSocket | `wss://external-api-ws.kalshi.com/trade-api/ws/v2` (in the spec); `wss://api.elections.kalshi.com/trade-api/ws/v2` also answers (an unauthenticated handshake returns 401) | [AsyncAPI servers](https://docs.kalshi.com/asyncapi.yaml) |
| Demo WebSocket | `wss://demo-api.kalshi.co/trade-api/ws/v2` (an unauthenticated handshake returns 401) | live probe |

### 1.2 Authentication
- Headers: `KALSHI-ACCESS-KEY` (the key id), `KALSHI-ACCESS-TIMESTAMP` (Unix **milliseconds**) and `KALSHI-ACCESS-SIGNATURE` (base64) ([OpenAPI securitySchemes](https://docs.kalshi.com/openapi.yaml)).
- Pre-sign text: `timestamp_ms + METHOD + path`. The path is the full path **including `/trade-api/v2`** and **excluding the query string**. Example: a request to `/trade-api/v2/portfolio/orders?limit=5` signs `/trade-api/v2/portfolio/orders` ([API Keys](https://docs.kalshi.com/getting_started/api_keys)). The docs do not include the body in the signed text.
- RSA keys: RSA-PSS with SHA-256, MGF1(SHA-256), `salt_length = PSS.DIGEST_LENGTH` (32 bytes). Ed25519 keys sign the text directly ([API Keys](https://docs.kalshi.com/getting_started/api_keys)).
- Clock skew: the timestamp must be within ±30 s of Kalshi's clock. Outside that window the request returns `401 header_timestamp_expired` ([API Keys](https://docs.kalshi.com/getting_started/api_keys)).
- WebSocket: send the same three headers on the handshake, signing `ts + "GET" + "/trade-api/ws/v2"`. The connection always needs authentication, even for public channels ([AsyncAPI root channel](https://docs.kalshi.com/asyncapi.yaml)).

### 1.3 Market data endpoints (public, no auth)
| Method / path | Key params | Notes |
|---|---|---|
| `GET /series` | `category` (for example `Sports`), `tags`, `include_volume`, `min_updated_ts` | Each series has `ticker`, `title`, `fee_type`, `fee_multiplier`, `settlement_sources`, `contract_terms_url` ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `GET /series/{series_ticker}` | | |
| `GET /events` | `limit` (max 200), `cursor`, `status` (`unopened`, `open`, `closed`, `settled`), `series_ticker`, `with_nested_markets`, `min_close_ts` | Excludes multivariate events ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `GET /events/{event_ticker}` | | |
| `GET /markets` | `limit` (default 100, max 1000), `cursor`, `event_ticker`, `series_ticker`, `status` (`unopened`, `open`, `paused`, `closed`, `settled`), `tickers` (comma list), `min_close_ts`, `max_close_ts`, `mve_filter` | Responses are cached and can lag by seconds. Stop paging when the returned `cursor` is empty. Deduplicate by `ticker` ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `GET /markets/{ticker}` | | Cached for a few seconds |
| `GET /markets/{ticker}/orderbook` | `depth` (0 means all levels, otherwise 1 to 100) | Bids only, for both YES and NO. Unknown tickers return 200 with empty arrays ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `GET /markets/orderbooks` | `tickers` (repeated, 1 to 100) | One book per ticker, in request order |

Gotcha: in the response, an open market has `"status": "active"`, even though the query filter value is `open` (checked live).

**Orderbook response (live, KXNBAGAME-26DEC06LACMIN-MIN, depth=3)** ([endpoint](https://api.elections.kalshi.com/trade-api/v2/markets/KXNBAGAME-26DEC06LACMIN-MIN/orderbook?depth=3)):
```json
{"orderbook_fp":{"no_dollars":[["0.2300","4.00"],["0.2400","6.00"],["0.2500","2.00"]],
                 "yes_dollars":[["0.6000","2.00"],["0.6200","4.00"],["0.6300","2.00"]]}}
```
- Each level is `[price_dollars_string, count_fp_string]`. Levels are sorted **ascending**, so the best bid is the **last** element ([OpenAPI GetMarketOrderbook](https://docs.kalshi.com/openapi.yaml)).
- The asks are implied. Best YES ask = `1 - best NO bid` (here 1 - 0.25 = 0.75, which matches `yes_ask_dollars` 0.7500). Best NO ask = `1 - best YES bid`.

**Market object (live, trimmed):**
```json
{"ticker":"KXNBAGAME-26DEC06LACMIN-MIN","event_ticker":"KXNBAGAME-26DEC06LACMIN",
 "title":"Minnesota wins","yes_sub_title":"Minnesota","status":"active",
 "yes_bid_dollars":"0.6300","yes_ask_dollars":"0.7500","no_bid_dollars":"0.2500",
 "close_time":"2026-12-09T00:00:00Z","expected_expiration_time":"2026-12-07T03:00:00Z",
 "latest_expiration_time":"2026-12-09T00:00:00Z","settlement_timer_seconds":45,
 "price_level_structure":"linear_cent",
 "price_ranges":[{"start":"0.0000","end":"1.0000","step":"0.0100"}],
 "can_close_early":true,"exchange_index":3,
 "rules_primary":"If Minnesota wins the Los Angeles C vs Minnesota Pro Basketball game originally scheduled for Dec 6, 2026, then the market resolves to Yes.",
 "rules_secondary":"If the ... game is postponed but begins within 48 hours ... remain open ... If the game is cancelled or not started within 48 hours ... resolve to a fair price."}
```
Other Market fields: `no_ask_dollars`, `yes_bid_size_fp`, `yes_ask_size_fp`, `last_price_dollars`, `volume_fp`, `volume_24h_fp`, `open_interest_fp`, `result`, `settlement_value_dollars`, `settlement_ts`, `occurrence_datetime`, `fee_waiver_expiration_time`, `early_close_condition` and `notional_value_dollars` ([OpenAPI Market schema](https://docs.kalshi.com/openapi.yaml)). `no_sub_title` is deprecated. Tick size comes from `price_ranges[].step` (0.01 on the game markets checked).

### 1.4 Portfolio and order endpoints (auth required)
| Method / path | Body or params | Response |
|---|---|---|
| `GET /portfolio/balance` | `subaccount`, `exchange_index` | `balance` (int cents), `balance_dollars`, `portfolio_value` (cents), `updated_ts` ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `POST /portfolio/events/orders` | see the body below | `201 {order_id, client_order_id, fill_count, remaining_count, average_fill_price, average_fee_paid, ts_ms}`. A 201 means the order was accepted. Check `remaining_count` to see whether it is resting ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `POST /portfolio/events/orders/batched` | `{orders:[...]}` | Not atomic. Each entry returns an `order_id` or an `error` |
| `DELETE /portfolio/events/orders/{order_id}` | query `market_ticker` (needed for auto-routing), `exchange_index` (`-1` means auto) | `{order_id, client_order_id, reduced_by, ts_ms}`. A cancel sent to the wrong shard returns 404 even though the order is still resting ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `DELETE /portfolio/events/orders` | `subaccount` | Cancels all resting orders (204) |
| `POST /portfolio/events/orders/{id}/amend`, `/decrease` | | |
| `GET /portfolio/orders` | `ticker`, `event_ticker`, `status` (`resting`, `canceled`, `executed`), `limit`, `cursor` | Reads only. Reads are asynchronous, so a brand-new order can briefly return 404 |
| `GET /portfolio/positions` | `ticker`, `event_ticker`, `count_filter` (`position`, `total_traded`), `limit`, `cursor` | `market_positions[]` with `ticker`, `position_fp` (signed: + is YES, - is NO), `market_exposure_dollars`, `realized_pnl_dollars`, `fees_paid_dollars` ([OpenAPI](https://docs.kalshi.com/openapi.yaml)) |
| `GET /portfolio/fills`, `GET /portfolio/settlements` | | |
| `GET /account/limits`, `GET /account/endpoint_costs` | | Your tier and the token costs |

**CreateOrderV2 body** ([OpenAPI CreateOrderV2Request](https://docs.kalshi.com/openapi.yaml)):
```json
{"ticker":"KXNBAGAME-26DEC06LACMIN-MIN","client_order_id":"uuid-or<=64 chars [A-Za-z0-9_-:+=/]",
 "side":"bid","count":"10.00","price":"0.5600",
 "time_in_force":"immediate_or_cancel","self_trade_prevention_type":"taker_at_cross",
 "post_only":false,"reduce_only":false,"cancel_order_on_pause":false}
```
- Required fields: `ticker`, `side`, `count`, `price`, `time_in_force`, `self_trade_prevention_type`.
- `side`: `bid` buys YES at `price`. `ask` sells YES, which is economically the same as buying NO at `1 - price`. **To buy NO at 0.25, send `side:"ask", price:"0.7500"`** ([BookSide schema](https://docs.kalshi.com/openapi.yaml)).
- `time_in_force`: `fill_or_kill`, `good_till_canceled` or `immediate_or_cancel`. For an expiring order, send GTC with `expiration_time` (Unix seconds). IOC cannot be combined with `expiration_time`. `reduce_only` requires IOC.
- `self_trade_prevention_type`: `taker_at_cross` or `maker`.
- `client_order_id` is optional. It must be unique per subaccount on that shard while the order is open, so use it as the idempotency key.

### 1.5 WebSocket
- Command format: `{"id":1,"cmd":"subscribe","params":{"channels":["orderbook_delta"],"market_tickers":["T1","T2"]}}`. Use `update_subscription` with `action` set to `add_markets`, `delete_markets` or `get_snapshot`, and `unsubscribe` with `sids` ([AsyncAPI](https://docs.kalshi.com/asyncapi.yaml)).
- `orderbook_delta` channel: sends an `orderbook_snapshot` first (`msg.yes_dollars_fp` / `msg.no_dollars_fp` as `[[price,count],...]`; a key is absent when that side is empty), then `orderbook_delta` messages (`msg.market_ticker`, `price_dollars`, `delta_fp`, `side` = `yes` or `no`, `clock`, `ts_ms`). Apply messages in `seq` order. On a gap, request `get_snapshot`. A market that has been determined gets an empty snapshot and is dropped. `update_interval_ms` can be 0 (real-time), 100 or 1000 (conflated) ([AsyncAPI](https://docs.kalshi.com/asyncapi.yaml)).
- `ticker` channel: price, volume and open interest, flushed about once per second. Other channels: `trade`, `fill`, `user_orders`, `market_positions`, `market_lifecycle_v2` ([AsyncAPI](https://docs.kalshi.com/asyncapi.yaml)).
- Concurrent connection limit: 200 for Basic, Advanced and Expert, 500 for Premier, 750 for Paragon and 1,000 for Prime and Prestige ([Rate Limits](https://docs.kalshi.com/getting_started/rate_limits)).

### 1.6 Rate limits ([Rate Limits](https://docs.kalshi.com/getting_started/rate_limits))
- Every authenticated request costs tokens. The default is 10 tokens; single cancels and `GET /portfolio/orders/{id}` cost 2. The tier budget is the bucket's refill rate in tokens per second. Read and Write buckets are separate.

| Tier | Read tok/s | Write tok/s | Orders/s at 10 tok |
|---|---|---|---|
| Basic | 200 | 100 | 10 |
| Advanced | 300 | 300 | 30 |
| Expert | 600 | 600 | 60 |
| Premier | 1,200 | 1,200 | 120 |
| Paragon | 2,400 | 2,400 | 240 |
| Prime | 4,800 | 4,800 | 480 |
| Prestige | 12,000 | 9,600 | 960 |

- Burst capacity: Write buckets above Basic, and Basic/Advanced Read buckets, hold 3 s of budget. The Basic Write bucket holds 1 s.
- `GET /portfolio/balance` has its own bucket: 1 request/s on Basic and Advanced, 5 requests/s on higher tiers.
- A 429 returns `{"error":{"code":"too_many_requests"}}` with `X-RateLimit-*` headers and no `Retry-After`. Batch requests cost the same per item.
- An auto-routed order write (`exchange_index` -1 or omitted) is billed to **every** shard's Write bucket. Pass the market's `exchange_index` to bill only that shard.

### 1.7 Fees
- Each series carries a `fee_type` and a `fee_multiplier`. `quadratic` follows the general trading-fee table. `quadratic_with_maker_fees` adds maker fees. `quadratic_with_combo_maker_fees` uses a maker multiplier of 0.5 instead of 0.25. `flat` follows a specific table ([OpenAPI Series.fee_type](https://docs.kalshi.com/openapi.yaml); [fee schedule PDF](https://kalshi.com/docs/kalshi-fee-schedule.pdf)).
- Taker fee: `roundup(0.07 × C × P × (1 − P))`. Maker fee, only on `quadratic_with_maker_fees` series: `roundup(0.0175 × C × P × (1 − P))`. P is in dollars ([fee schedule PDF](https://kalshi.com/docs/kalshi-fee-schedule.pdf); [OddsShopper summary](https://www.oddsshopper.com/articles/prediction-markets/kalshi-fee-schedule-by-market); [Kalshi help: market-specific fees](https://help.kalshi.com/getting-started/market-specific-fees)). Multiply by the series `fee_multiplier` ([OpenAPI](https://docs.kalshi.com/openapi.yaml)). How the multiplier combines with the coefficient is unverified, so confirm it against `average_fee_paid` on the first fills.
- Rounding as of the current docs: the model fee is rounded **up to $0.000001**, then a "rounding fee" aligns the balance to $0.01 for non-direct (retail) members or $0.0001 for direct members. A per-order accumulator rebates overpayment across fills ([Fee Rounding](https://docs.kalshi.com/getting_started/fee_rounding)). For a single fill on a retail account this behaves like ceil-to-cent. Across multiple fills it is slightly cheaper.
- Fee settings checked live on 2026-12-01 ([GET /series?category=Sports](https://api.elections.kalshi.com/trade-api/v2/series?category=Sports)):

| Series | Title | fee_type | mult | settlement_sources |
|---|---|---|---|---|
| KXNFLGAME | NFL Game | quadratic_with_maker_fees | 1 | the Governing League |
| KXNBAGAME | NBA Game | quadratic_with_maker_fees | 1 | ESPN, the Governing League |
| KXNHLGAME | NHL Game | quadratic_with_maker_fees | 1 | NHL, ESPN |
| KXMLBGAME | Professional Baseball Game | quadratic_with_maker_fees | 0.5 | ESPN, Fox Sports, the Governing League |
| KXNCAAFGAME | College Football Game | quadratic_with_maker_fees | 1 | NCAA via Kalshi, ESPN |
| KXNCAAMBGAME | Men's College Basketball Game | quadratic_with_maker_fees | 1 | ESPN, NCAA via Kalshi |
| KXNCAAWBGAME | Women's College Basketball Game | quadratic | 1 | ESPN, NCAA via Kalshi |
| KXNCAABGAME | College Basketball Game | quadratic | 1 | NCAA via Kalshi, ESPN |
| KXWNBAGAME | Women's Pro Basketball Game | quadratic_with_maker_fees | 1 | ESPN, the Governing League |
| KXMLSGAME | Major League Soccer Game | quadratic | 1 | MLS |
| KXEPLGAME | English Premier League Game | quadratic_with_maker_fees | 1 | ESPN, Fox Sports |
| KXUCLGAME | UEFA Champions League Game | quadratic_with_maker_fees | 1 | ESPN, Fox Sports |

- Upcoming fee changes: `GET /series/fee_changes` and `GET /events/fee_changes` (event-level overrides) ([OpenAPI](https://docs.kalshi.com/openapi.yaml)). Also check `fee_waiver_expiration_time` on each market.
- The Sports category has 4,346 series in total (live count). Game-winner tickers follow `KX<LEAGUE>GAME-<YYMONDD><AWAY><HOME>-<TEAM>`, for example `KXNFLGAME-26DEC14PITJAC-PIT` (observed live).

### 1.8 Settlement timing
- `close_time` / `latest_expiration_time` is a backstop about 2 to 3 days after the game. `expected_expiration_time` is about 3 h after the start. `can_close_early=true` with "close and expire after a winner is declared". Payout follows `settlement_timer_seconds` after determination (45 to 60 s on game markets) (live market data above; [Market Settlement](https://docs.kalshi.com/getting_started/market_settlement)).
- Settlement is on net positions. A simple yes/no settlement carries no fee ([Market Settlement](https://docs.kalshi.com/getting_started/market_settlement)).

---

## 2. Polymarket US (CFTC-regulated, polymarket.us)

### 2.1 Hosts ([Introduction](https://docs.polymarket.us/api-reference/introduction))
| Use | URL |
|---|---|
| Public market data (no auth) | `https://gateway.polymarket.us` |
| Authenticated trading, portfolio and account | `https://api.polymarket.us` |
| WebSocket for private updates (orders, positions, balance) | `wss://api.polymarket.us/v1/ws/private` |
| WebSocket for market data (book, BBO, trades), auth required | `wss://api.polymarket.us/v1/ws/markets` |

There is no documented sandbox for the retail API. The institutional "Trader guide" API (Private Key JWT, preprod environment) is a separate product, so do not mix it in ([llms.txt index](https://docs.polymarket.us/llms.txt)).

### 2.2 Authentication ([Authentication](https://docs.polymarket.us/api-reference/authentication))
- Create keys at polymarket.us/developer after KYC in the app. You get a Key ID (UUID) and a base64 Secret Key, which is shown only once.
- Headers: `X-PM-Access-Key` (key id), `X-PM-Timestamp` (Unix ms) and `X-PM-Signature`.
- Signature: `base64(Ed25519_sign(seed, f"{timestamp}{METHOD}{path}"))`. The seed is the first 32 bytes of the base64-decoded secret, which may be 32 or 64 bytes. The timestamp must be within 30 s of server time.
- The path **excludes the query string**. The official Python SDK signs `path` and sends query params separately ([polymarket-us-python client.py](https://github.com/Polymarket/polymarket-us-python/blob/main/polymarket_us/client.py), [auth.py](https://github.com/Polymarket/polymarket-us-python/blob/main/polymarket_us/auth.py); [unofficial Go SDK note](https://pkg.go.dev/github.com/jaracah/polymarket-us-go)).
- WebSocket: send the same headers on the handshake, signing `ts + "GET" + "/v1/ws/markets"` (or `/v1/ws/private`) ([WebSocket overview](https://docs.polymarket.us/api-reference/websocket/overview)).

### 2.3 Public endpoints (gateway)
| Method / path | Params / notes |
|---|---|
| `GET /v1/markets` | `limit`, `offset`, `active`, `closed`, `archived`, `slug`, `categories`, `sportsMarketTypes` (enum values such as `SPORTS_MARKET_TYPE_MONEYLINE`; the lowercase form returns an error), `gameId`, `startDateMin`/`Max`, `endDateMin`/`Max`, `tagIds` ([Get Markets](https://docs.polymarket.us/api-reference/markets/get-markets)). In a live test `sportsMarketTypes` did **not** filter, so filter client-side or use the league endpoint |
| `GET /v1/market/slug/{slug}` | Single market (returned 200 live) |
| `GET /v1/markets/{slug}/book` | Full book and stats ([Get Market Book](https://docs.polymarket.us/api-reference/markets/get-market-book)) |
| `GET /v1/markets/{slug}/bbo` | Best bid/offer, lightweight ([Get Market BBO](https://docs.polymarket.us/api-reference/markets/get-market-bbo)) |
| `GET /v1/markets/{slug}/settlement` | Settlement price |
| `GET /v2/leagues/{slug}/events` | `slug` such as `nba`, `nfl`, `nhl`, `cbb`, `cfb`, `mlb`. Params `limit`, `offset`, `type`, `section`. Returns `events[]`, each with nested `markets[]` ([Get Events By League Slug](https://docs.polymarket.us/api-reference/sports/get-events-by-league-slug)). This is the easiest way to enumerate today's games (checked live) |
| `GET /v1/events`, `/v1/series`, `/v1/search` | ([llms.txt index](https://docs.polymarket.us/llms.txt)) |

**Market object (live, `aec-nba-mem-phi-2026-12-01`, trimmed):**
```json
{"id":"2626016","slug":"aec-nba-mem-phi-2026-12-01","category":"sports",
 "sportsMarketType":"basketball_team_full_game_winner","sportsMarketTypeV2":"SPORTS_MARKET_TYPE_MONEYLINE",
 "question":"Who will win in the upcoming basketball event MEM Grizzlies vs PHI 76ers scheduled for December 2, 2026 at 12:00 AM UTC?",
 "description":"This market will settle to the winner of the MEM Grizzlies vs PHI 76ers professional basketball game scheduled for December 1, 2026 at 7:00PM ET ... Overtime is included if played. If the game is delayed, postponed, suspended or otherwise rescheduled to a date and time not within two days of the originally scheduled date and time, the market will settle to the last fair market price. Outcome sourced from the relevant governing body.",
 "gameStartTime":"...","endDate":"2026-12-16T00:00:00Z","active":true,"closed":false,
 "orderPriceMinTickSize":0.01,"minimumTradeQty":0.01,"feeCoefficient":0.11,
 "marketSides":[{"description":"Grizzlies","long":true,"team":{"abbreviation":"mem","ordering":"away",...}},
                {"description":"76ers","long":false,"team":{"abbreviation":"phi","ordering":"home",...}}]}
```
- Read the YES/long team from `marketSides[].long`. Do not infer it from home/away. NFL ticks can be `0.0025` (seen live on `aec-nfl-kc-lar-2026-12-03`), so always read `orderPriceMinTickSize`.
- `feeCoefficient` is 0.11, the app Tier 1 taker rate. API takers pay 0.0695 instead (see 2.6).

**BBO (live)** ([endpoint](https://gateway.polymarket.us/v1/markets/aec-nba-mem-phi-2026-12-01/bbo)):
```json
{"marketData":{"marketSlug":"aec-nba-mem-phi-2026-12-01",
 "bestBid":{"value":"0.3600","currency":"USD"},"bestAsk":{"value":"0.3700","currency":"USD"},
 "bidDepth":32,"askDepth":40,"bidShares":"530000","askShares":"510000",
 "lastTradePx":{"value":"0.3700","currency":"USD"},"currentPx":{"value":"0.3650","currency":"USD"},
 "longQuote":{"value":"0.3700","currency":"USD"},"shortQuote":{"value":"0.64","currency":"USD"},
 "openInterest":"106741.9100","sharesTraded":"174993.4700","state":"MARKET_STATE_OPEN"}}
```
**Book (live, trimmed)** ([endpoint](https://gateway.polymarket.us/v1/markets/aec-nba-mem-phi-2026-12-01/book)):
```json
{"marketData":{"marketSlug":"aec-nba-mem-phi-2026-12-01",
 "bids":[{"px":{"value":"0.3600","currency":"USD"},"qty":"68428.4700"},{"px":{"value":"0.3500","currency":"USD"},"qty":"134916.1800"}],
 "offers":[{"px":{"value":"0.3700","currency":"USD"},"qty":"..."}],
 "state":"MARKET_STATE_OPEN","stats":{...},"transactTime":"2026-12-01T..."}}
```
- Prices are decimal-dollar strings for the **YES/long** side. `bids` are sorted best-first (descending, as observed live). `offers` are YES asks. To get the short team: short ask = `1 - best YES bid`, and short bid = `1 - best YES ask`.
- Market states: `MARKET_STATE_OPEN`, `PREOPEN`, `SUSPENDED`, `HALTED`, `EXPIRED`, `TERMINATED`, `MATCH_AND_CLOSE_AUCTION` ([Get Market Book](https://docs.polymarket.us/api-reference/markets/get-market-book)).

### 2.4 Authenticated endpoints (api.polymarket.us) ([Orders overview](https://docs.polymarket.us/api-reference/orders/overview))
| Method / path | Notes |
|---|---|
| `POST /v2/orders` | YES-book limit order (preferred). Optional `Idempotency-Key` header ([Create Order v2](https://docs.polymarket.us/api-reference/orders-v2/create-order-v2)) |
| `POST /v1/orders` | v1 order with `intent`. Supports market orders |
| `POST /v1/order/preview` | Validate an order and see the expected fills |
| `POST /v1/order/{orderId}/cancel` | Body `{"marketSlug": "..."}`. Empty response on success ([Cancel Order](https://docs.polymarket.us/api-reference/orders/cancel-order)) |
| `POST /v1/orders/open/cancel` | Cancel all open orders, optionally filtered by market |
| `POST /v1/orders/batched`, `/batched/cancel`, `/batched/modify` | Up to 20 per call. Responses only echo the request, so confirm results on the private WebSocket |
| `POST /v1/order/{orderId}/modify`, `/v2/order/{orderId}/modify` | Cancel-replace |
| `GET /v1/orders/open`, `GET /v2/orders/open`, `GET /v1/order/{id}`, `GET /v2/order/{id}` | |
| `GET /v1/portfolio/positions` | `market`, `limit`, `cursor`. Returns `positions` keyed by slug, with `netPosition`, `qtyBought`, `qtySold`, `cost`, `realized`, `cashValue`, `qtyAvailable` and `*Decimal` variants ([Get User Positions](https://docs.polymarket.us/api-reference/portfolio/get-user-positions)) |
| `GET /v1/account/balances` | `balances[]` with `currentBalance`, `buyingPower`, `openOrders`, `unsettledFunds`, `marginRequirement` ([Get Account Balances](https://docs.polymarket.us/api-reference/account/get-account-balances)) |

**v2 order body** ([Create Order v2](https://docs.polymarket.us/api-reference/orders-v2/create-order-v2)):
```json
{"marketSlug":"aec-nba-mem-phi-2026-12-01","side":"BID",
 "price":{"value":"0.37","currency":"USD"},"quantity":"10",
 "time_in_force":"TIME_IN_FORCE_IMMEDIATE_OR_CANCEL","post_only":false}
```
- `side`: `BID` buys YES/long and `ASK` sells YES. Selling YES is how you take the short team's side.
- `time_in_force`: `TIME_IN_FORCE_GOOD_TILL_CANCEL` (the default), `TIME_IN_FORCE_GOOD_TILL_DATE` (needs `expiration_time_ms`), `TIME_IN_FORCE_IMMEDIATE_OR_CANCEL` or `TIME_IN_FORCE_FILL_OR_KILL`.
- Off-tick prices are rejected. Unknown fields return 400.
- Response: `{id, executions[], pending}`. The call waits up to 5 s for a terminal state. Each `executions[]` entry has `lastShares`, `lastPx`, `type` (`EXECUTION_TYPE_FILL` and so on), `aggressor` and `commissionNotionalCollected`.
- Errors: 400 with `POST_ONLY_WOULD_CROSS`; 409 `FOK_NOT_FILLED`; 503 with `ORDER_OUTCOME_UNKNOWN`, which means reconcile by order id before retrying.

**v1 order** ([Create Order](https://docs.polymarket.us/api-reference/orders/create-order), [Orders overview](https://docs.polymarket.us/api-reference/orders/overview)):
- Fields: `marketSlug`, `type` (`ORDER_TYPE_LIMIT` or `ORDER_TYPE_MARKET`), `price{value,currency}`, `quantity` (a number), `tif` (also allows `TIME_IN_FORCE_DAY`, which is buggy, so use GTD), `participateDontInitiate` (post-only), `goodTillTime`, `manualOrderIndicator` (`MANUAL_ORDER_INDICATOR_AUTOMATIC` for bots), `synchronousExecution`, `maxBlockTime`, `slippageTolerance`.
- `intent`: `ORDER_INTENT_BUY_LONG`, `SELL_LONG`, `BUY_SHORT` or `SELL_SHORT`. Alternatively send `outcomeSide` (`OUTCOME_SIDE_YES` or `OUTCOME_SIDE_NO`) plus `action` (`ORDER_ACTION_BUY` or `ORDER_ACTION_SELL`).
- **`price.value` is always the YES/long price, even for `BUY_SHORT`.** To buy the short team at 0.83, send 0.17.
- Prices outside 0.01 to 0.99 still get an order id, but the order is rejected.

### 2.5 WebSocket ([overview](https://docs.polymarket.us/api-reference/websocket/overview), [markets](https://docs.polymarket.us/api-reference/websocket/markets))
- Subscribe: `{"subscribe":{"requestId":"md-1","subscriptionType":"SUBSCRIPTION_TYPE_MARKET_DATA","marketSlugs":["slug"]}}`. The types are `SUBSCRIPTION_TYPE_MARKET_DATA` (full book), `SUBSCRIPTION_TYPE_MARKET_DATA_LITE` (BBO) and `SUBSCRIPTION_TYPE_TRADE`. The private stream uses `SUBSCRIPTION_TYPE_ORDER`, `_POSITION` and `_ACCOUNT_BALANCE`.
- The overview page also shows a snake_case/integer form (`"subscription_type": 1`, `market_slugs`). The two pages disagree, so test both forms.
- The server sends `{"heartbeat":{}}`. Reconnect if heartbeats stop.

### 2.6 Fees ([Fee Schedule](https://docs.polymarket.us/fees))
- Formula: `Fee = Θ × C × p × (1 − p)`, with p in decimal dollars. Fees and rebates are rounded to the nearest $0.01 using **banker's rounding** (round half to even). Across one order's fills, the total never exceeds the banker's rounding of the cumulative exact fee.
- **API takers: Θ = 0.0695 flat**, whatever their volume. From 2026-11-21 through 2026-12-31 there is also a **70% rebate** on API taker fees for straight trades. Taker rebates are paid weekly ([Fee Schedule](https://docs.polymarket.us/fees); [Authentication banner](https://docs.polymarket.us/api-reference/authentication)).
- App and web taker tiers: Θ = 0.11 (below $10k of 30-day volume), 0.10, 0.09, then 0.0695 at $250k or more.
- Makers pay **no fee**. Maker rebate Θ is 0 below $10M of 30-day maker volume, then -0.0035, -0.0070 and -0.0104 by tier, computed on the gross fee.
- There is no per-sport fee table. Maker rebates use the same coefficient in every market ([Fee Schedule](https://docs.polymarket.us/fees)).

### 2.7 Rate limits ([Rate Limits](https://docs.polymarket.us/api-reference/rate-limits))
- **25 requests/s in total**, per source IP and Cloudflare location (shared across API keys on the same IP). RFQ and combo endpoints have their own limits. A 429 returns `{"status":429}`. Back off by at least 1 s.
- Under load there is a **5 s latency stopgap**: an unprocessed new order or modify is rejected with "Order Processing Max Delay Exceeded" (formerly "Global Rate Limit Exceeded"). This is not a real rate limit, so it is safe to resubmit. Plain cancels are never rejected by it.
- Use WebSocket rather than polling. Email support@polymarket.us for higher limits.

### 2.8 Sports coverage
- Contract types: Winner (without ties), Winner (with ties, soccer), Spread, Total, Future, Qualifier and Player Prop ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)).
- Leagues with live games returned on 2026-12-01: NBA, NFL, NHL, CBB and CFB. MLB returned no events, since it is the offseason ([GET /v2/leagues/{slug}/events](https://gateway.polymarket.us/v2/leagues/nba/events)).
- Game-winner slugs follow `aec-<league>-<team1>-<team2>-<YYYY-MM-DD>`. The date is the local (ET) game date.

---

## 3. Other CFTC venues with a documented retail trading API

| Venue | Verdict | Notes |
|---|---|---|
| **Gemini Titan (Gemini Predictions)** | **Include** | Gemini Titan, LLC was designated a DCM on 2025-12-10 ([CFTC listing](https://www.cftc.gov/IndustryOversight/IndustryFilings/TradingOrganizations/44472); [Gemini blog](https://www.gemini.com/en-GB/blog/gemini-receives-us-license-for-prediction-markets)). The REST API is at `https://api.gemini.com/v1/prediction-markets/...`. Order: `POST /v1/prediction-markets/order` with `symbol` (`instrumentSymbol`, for example `GEMI-NCAAM-2612020030-ARK-UNC-M-ARK`), `orderType` (`limit`), `side` (`buy` or `sell`), `outcome` (`yes` or `no`), `quantity`, `price` (0 to 1) and `timeInForce` (`good-til-cancel`). Cancel: `POST /v1/prediction-markets/order/cancel` with `{orderId}` ([Trading Quickstart](https://developer.gemini.com/prediction-markets/trading-quickstart)). Auth is HMAC-SHA384: the payload `{request, nonce, ...}` is base64-encoded into `X-GEMINI-PAYLOAD`, the signature is `hex(HMAC_SHA384(b64payload, secret))` in `X-GEMINI-SIGNATURE` with `X-GEMINI-APIKEY`, and the body is empty ([API key auth](https://developer.gemini.com/authentication/api-key)). You must accept the Prediction Markets terms before ordering. Public discovery is `GET /v1/prediction-markets/events`: on 2026-12-01 it returned 164 sports events (EPL, NBA, NFL, NCAAM, NHL, MLS, NCAAF) ([endpoint](https://api.gemini.com/v1/prediction-markets/events)). The fee formula was not checked in this pass ([fee page](https://www.gemini.com/fees/predictions); [maker rebate program](https://developer.gemini.com/prediction-markets/maker-rebate-program)). Worth a follow-up doc. |
| Interactive Brokers / ForecastEx | Conditional | The TWS API and Web API trade ForecastEx contracts, which are modeled as options with exchange `FORECASTX`. Only limit orders are allowed, there is no Sell (you buy the opposing contract instead), and there is no cash quantity ([IBKR API: event contracts](https://www.interactivebrokers.com/campus/ibkr-api-page/event-contracts/)). Current sports coverage is unclear: NFL/NBA game contracts were listed in late 2025, and 2026 sources conflict ([InGame](https://www.ingame.com/forecastex-sports-contracts-dominate-sunday-volume/); [casino.org](https://www.casino.org/news/interactive-brokers-sees-2026-elections-boosting-prediction-markets/)). Verify before building. |
| Crypto.com / CDNA | Exclude | Sports contracts are app/web only, settle at $100 or $0, and support market (protected IOC) and limit orders. No public trading API was found ([help center](https://help.crypto.com/en/articles/10208780-sports-event-trading)). |
| Robinhood | Exclude | A broker front-end that routes to Kalshi/ForecastEx. It has no retail event-contract API, so trade Kalshi directly. |
| Novig (Ludlow Exchange DCM) | Exclude | DCM since 2026-06-16, but no official public API. Only third-party scrapers exist ([SharpAPI](https://sharpapi.io/sportsbooks/novig-odds-api); [review](https://ats.io/prediction-markets/novig/)). |
| Sporttrade, ProphetX | Exclude | No public trading API documentation was found (search, 2026-12-01). |
| Public.com | Exclude for now | Has a prediction-market order template ([Public API](https://public.com/api/docs/templates/trade-prediction-markets)). It is a broker routing to another DCM, so trade the DCM directly. |

---

## 4. Resolution rules: Kalshi vs Polymarket US (game winner)

The biggest risk in cross-venue arbitrage is a **"fair price" settlement on both legs**. Each venue picks its own discretionary number, so a hedged pair can lose money even though neither leg "lost".

| Scenario | Kalshi | Polymarket US | Arb risk |
|---|---|---|---|
| Market structure | Two binaries per game (`...-MIN` and `...-LAC`), each YES = "team wins" ([live market](https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXNBAGAME&status=open&limit=2)) | One instrument per game: long = first slug team, short = second ([Orders overview](https://docs.polymarket.us/api-reference/orders/overview)) | Mapping error. Match teams by `marketSides[].long` / team abbreviation against Kalshi `yes_sub_title` |
| Overtime, NBA/NCAAB | Included: by default, "entire game" covers regulation plus OT ([BASKETBALLGAMEWIN terms](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)) | "Overtime is included if played" (market description, live) | Low |
| Overtime, NHL | Rules say "wins the ... NHL game". The official winner includes the shootout. Contract PDF not checked (unverified) | "Overtime and any shootout are included" (live description; [Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | Low. Verify the Kalshi PDF |
| NFL tie | "If the game ends in a tie, the market will resolve to $0.50 for each team" (live `rules_secondary`) | "If the game ends in a tie, the market will settle to $0.50" (live description) | Low. Both pay 0.50 per contract |
| Postponed, starts within the window | Stays open if it begins **within 48 h of the original scheduled start** (live rules) | Rescheduled within **two days** (listings before 2026-11-20 17:00 ET) or **48 h** (later listings) → official result ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | "Two days" and "48 h" can differ at the edges. Read each market's text |
| Postponed beyond the window, or cancelled | "Fair price" / "last fair price as determined by the Exchange in its sole discretion" ([terms PDF](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)) | "Last fair market price" as of the official announcement, not the last trade ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)). Older 2025 listings said "canceled → resolve 50-50" ([old market](https://gateway.polymarket.us/v1/markets?limit=2&active=true)) | **High.** Two discretionary prices. Size positions assuming the worst gap |
| Suspended or abandoned mid-game | NBA: official if 48 min played (40 for WNBA/NCAA/FIBA) or the league declares it official, otherwise fair price ([terms PDF](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)) | Official if the governing body's threshold was reached; otherwise the result if completed before expiration, else LFMP ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | Medium. The thresholds differ |
| Forfeit | Before start: fair price. After start: the league's declared winner ([terms PDF](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)) | The team awarded the forfeit wins ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | **High for pre-game forfeits:** Kalshi pays a fair price while Polymarket pays the awarded team |
| Team does not take part / withdraws before the game | Fair price | LFMP ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | High (discretionary on both) |
| Settlement source | League, then ESPN, AP, Reuters, Fox, broadcaster, in order. First official final result ([terms PDF](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf); series `settlement_sources`) | Governing body, then official scorecards, then AP/Reuters/ESPN and others ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | Low |
| Result revisions | Changes after expiration are ignored ([terms PDF](https://assets.kalshi.com/contract_terms/BASKETBALLGAMEWIN.pdf)) | A replay before expiration governs. After expiration the original result stands ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | Low |
| Settlement timing | Closes early once a winner is declared. Pays `settlement_timer_seconds` (45 to 60 s) after determination (live) | "Often shortly after the official result". Delayed if the result is under review ([Market Resolution](https://docs.polymarket.us/learn/markets/market-resolution)); see `stats.settlementPreliminaryFlag` | Capital lock-up only |
| Soccer (if added later) | Separate tie market where listed | 3-way market with Draw; regulation time only (90 min plus stoppage) ([Sports FAQs](https://docs.polymarket.us/faqs/sports-faqs)) | Check that the draw leg exists on both venues |

Engine rules that follow from the table:
1. Store `rules_primary` + `rules_secondary` (Kalshi) and `description` (Polymarket) for every pair. Hash them and alert when they change.
2. Only pair markets whose scheduled start times are equal (Kalshi event date vs Polymarket `gameStartTime`).
3. Treat any game with a weather, health or forfeit flag as unhedgeable. Flatten or skip it.

---

## Implementation cheat sheet

### Kalshi
```
REST_BASE   = https://api.elections.kalshi.com/trade-api/v2      # alt: https://external-api.kalshi.com/trade-api/v2
DEMO_BASE   = https://demo-api.kalshi.co/trade-api/v2             # alt: https://external-api.demo.kalshi.co/trade-api/v2
WS_URL      = wss://api.elections.kalshi.com/trade-api/ws/v2      # spec: wss://external-api-ws.kalshi.com/trade-api/ws/v2
PATH_PREFIX = /trade-api/v2

def kalshi_headers(method, path_with_query):
    ts   = str(now_ms())
    path = PATH_PREFIX + path_with_query.split('?')[0]     # sign full path, NO query string
    msg  = ts + method.upper() + path                        # e.g. "1764600000000GET/trade-api/v2/portfolio/balance"
    if key is Ed25519: sig = ed25519_sign(key, msg)
    else:              sig = rsa_pss_sign(key, msg, hash=SHA256, mgf=MGF1(SHA256), salt_len=32)
    return {"KALSHI-ACCESS-KEY": KEY_ID,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": b64(sig),
            "Content-Type": "application/json"}
# WS handshake: same headers, msg = ts + "GET" + "/trade-api/ws/v2". Clock skew must be under 30 s.
```
| Method | Path | Key params / body |
|---|---|---|
| GET | /series | category=Sports |
| GET | /events | series_ticker, status, limit<=200, cursor, with_nested_markets |
| GET | /markets | series_ticker, event_ticker, status=open, tickers, limit<=1000, cursor |
| GET | /markets/{ticker} | |
| GET | /markets/{ticker}/orderbook | depth 0..100 → `{orderbook_fp:{yes_dollars:[[px,qty]...], no_dollars:[...]}}`, ascending, best = last |
| GET | /markets/orderbooks | tickers (repeated, max 100) |
| GET | /portfolio/balance | → balance (cents int), balance_dollars |
| GET | /portfolio/positions | ticker, event_ticker, count_filter=position → market_positions[].position_fp (+YES / -NO) |
| GET | /portfolio/orders | ticker, status=resting, cursor |
| POST | /portfolio/events/orders | {ticker, side: bid/ask, count:"N.00", price:"0.XX00", time_in_force: fill_or_kill/good_till_canceled/immediate_or_cancel, self_trade_prevention_type: taker_at_cross/maker, client_order_id, post_only, reduce_only, expiration_time} |
| POST | /portfolio/events/orders/batched | {orders:[...]} (not atomic) |
| DELETE | /portfolio/events/orders/{order_id} | ?market_ticker=T (auto-route) → {order_id, reduced_by} |
| DELETE | /portfolio/events/orders | cancel all |
| WS | subscribe | {"id":1,"cmd":"subscribe","params":{"channels":["orderbook_delta"],"market_tickers":[...]}} → orderbook_snapshot{yes_dollars_fp,no_dollars_fp}, orderbook_delta{price_dollars,delta_fp,side:yes/no,seq} |

- Price units: dollar strings with 4 decimals ("0.5600"). Counts are strings with 2 decimals. The tick comes from `price_ranges[].step` (0.01 on game markets).
- Direction: only the YES book is quoted. Buy YES = `bid @ p`. Buy NO at q = `ask @ (1 - q)`. YES ask = 1 - best NO bid. NO ask = 1 - best YES bid.
- Fees per fill, with P in dollars and M = series `fee_multiplier`:
  - taker = `ceil(0.07 × M × C × P × (1-P))`
  - maker (series `fee_type == quadratic_with_maker_fees`) = `ceil(0.0175 × M × C × P × (1-P))`, otherwise 0
  - Rounding: up to $0.000001, then the balance is aligned up to $0.01 for retail, with a per-order accumulator. For one fill, use ceil to the cent.
  - On 2026-12-01: NFL, NBA, NHL, NCAAF and NCAAMB have M=1 with maker fees. MLB has M=0.5. NCAAWB and MLS have no maker fees.
- Rate limits: tokens (10 per request by default, 2 per cancel). Basic is 200 read / 100 write tok/s and Advanced is 300/300. Balance is limited to 1 request/s. A 429 has no Retry-After.

### Polymarket US
```
PUBLIC_BASE = https://gateway.polymarket.us          # no auth
API_BASE    = https://api.polymarket.us              # Ed25519 auth
WS_MARKETS  = wss://api.polymarket.us/v1/ws/markets  # auth required
WS_PRIVATE  = wss://api.polymarket.us/v1/ws/private

def pm_headers(method, path_with_query):
    ts   = str(now_ms())
    path = path_with_query.split('?')[0]                    # e.g. "/v2/orders"; NO query string
    seed = b64decode(SECRET_KEY)[:32]                       # secret may be 32 or 64 bytes
    sig  = ed25519_sign(seed, ts + method.upper() + path)
    return {"X-PM-Access-Key": KEY_ID,
            "X-PM-Timestamp": ts,
            "X-PM-Signature": b64(sig),
            "Content-Type": "application/json"}
# WS handshake: same headers, msg = ts + "GET" + "/v1/ws/markets". Clock skew must be under 30 s.
```
| Host | Method | Path | Key params / body |
|---|---|---|---|
| gateway | GET | /v2/leagues/{nba,nfl,nhl,cbb,cfb,mlb}/events | limit, offset → events[].markets[] (filter sportsMarketTypeV2 == SPORTS_MARKET_TYPE_MONEYLINE) |
| gateway | GET | /v1/markets | limit, offset, active, closed, categories, gameId |
| gateway | GET | /v1/market/slug/{slug} | |
| gateway | GET | /v1/markets/{slug}/bbo | → marketData.bestBid/bestAsk {value,currency}, bidShares, askShares, state |
| gateway | GET | /v1/markets/{slug}/book | → marketData.bids[]/offers[] {px:{value,currency}, qty} (YES side) |
| gateway | GET | /v1/markets/{slug}/settlement | |
| api | POST | /v2/orders | {marketSlug, side: BID/ASK, price:{value:"0.37",currency:"USD"}, quantity:"10", time_in_force: TIME_IN_FORCE_{GOOD_TILL_CANCEL,GOOD_TILL_DATE,IMMEDIATE_OR_CANCEL,FILL_OR_KILL}, post_only, expiration_time_ms}; header Idempotency-Key → {id, executions[], pending} |
| api | POST | /v1/orders | {marketSlug, type: ORDER_TYPE_LIMIT/MARKET, price{value,currency}, quantity(number), tif, intent: ORDER_INTENT_{BUY,SELL}_{LONG,SHORT}, participateDontInitiate, manualOrderIndicator: MANUAL_ORDER_INDICATOR_AUTOMATIC} |
| api | POST | /v1/order/{orderId}/cancel | {marketSlug} |
| api | POST | /v1/orders/open/cancel | cancel all (optional market filter) |
| api | POST | /v1/orders/batched, /v1/orders/batched/cancel | max 20 per call; confirm via the private WS |
| api | GET | /v1/orders/open, /v2/orders/open, /v2/order/{id} | |
| api | GET | /v1/portfolio/positions | market, limit, cursor |
| api | GET | /v1/account/balances | → balances[].currentBalance, buyingPower |
| ws | subscribe | /v1/ws/markets | {"subscribe":{"requestId":"x","subscriptionType":"SUBSCRIPTION_TYPE_MARKET_DATA" or "_LITE" or "SUBSCRIPTION_TYPE_TRADE","marketSlugs":[...]}} |

- Price units: decimal-dollar strings for the YES/long side ("0.3700"). The tick comes from `orderPriceMinTickSize` (0.01, sometimes 0.0025 on NFL). Quantity comes from `minimumTradeQty` (0.01).
- Direction: one instrument per game. The long team is the side with `marketSides[].long == true` (the first team in the slug). Buy the short team at q = `ASK @ (1 - q)` in v2, or `BUY_SHORT` with `price = 1 - q` in v1.
- Fees: taker = `bankers_round_cent(0.0695 × C × p × (1-p))` for API orders, with a 70% rebate through 2026-12-31 that is paid weekly, so do not net it in real time. Maker fee = 0. Maker rebates apply only above $10M of 30-day maker volume.
- Rate limit: 25 requests/s per IP. Use WebSocket instead of polling. A latency reject ("Order Processing Max Delay Exceeded") is safe to resubmit.

### Gemini Titan (optional third venue)
```
REST_BASE = https://api.gemini.com
headers   = {"X-GEMINI-APIKEY": KEY,
             "X-GEMINI-PAYLOAD": b64(json({"request": path, "nonce": nonce, ...fields})),
             "X-GEMINI-SIGNATURE": hex(hmac_sha384(secret, b64payload)),
             "Content-Length": "0"}
GET  /v1/prediction-markets/events                 (public; contracts[].instrumentSymbol, prices.bestBid/bestAsk)
POST /v1/prediction-markets/order                  {symbol, orderType:"limit", side:"buy"|"sell", outcome:"yes"|"no", quantity:"1", price:"0.50", timeInForce:"good-til-cancel"}
POST /v1/prediction-markets/order/cancel           {orderId}
```
- Prices are decimal strings from 0 to 1. The tick comes from `priceIncrement` (0.01). The fee formula has not been verified yet.
