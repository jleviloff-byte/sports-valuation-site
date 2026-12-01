# Blockers

Each entry: what is blocked, what was tried, what Josh needs to do.

1. **Outbound network to venue APIs is blocked in the build container.** `api.elections.kalshi.com`, `demo-api.kalshi.co`, `api.the-odds-api.com`, `api.polymarket.us`, `gateway.polymarket.us` all returned HTTP 403 from the container's egress proxy. A request to add these hosts to the environment allowlist was refused by the session's permission policy. Impact: no live data, no live evidence run; connectors are built against documented response schemas and tested on fixtures. Fix: run the system on your own laptop (normal internet), or add those hosts to the cloud environment's allowed domains.
2. **No API keys in this run (`.env` absent).** The Odds API, Kalshi demo trading, and Polymarket US authenticated endpoints were not called. Fix: create keys (see README "Getting API keys") and put them in `.env`.
