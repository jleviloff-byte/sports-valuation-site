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
