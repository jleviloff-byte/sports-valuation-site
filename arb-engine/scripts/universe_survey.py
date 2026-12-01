"""Pull every open market on Kalshi, Polymarket US, PredictIt and ForecastEx (public endpoints
only) and count them by category and by time until settlement.

Usage: python scripts/universe_survey.py [out_dir]   (default docs/research/universe)
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

CATS = ["politics", "economics", "finance", "crypto", "weather", "culture", "sports", "other"]
BUCKETS = ["<1d", "1-7d", "7-30d", "30-90d", "90-365d", ">1y", "unknown"]

KALSHI_CAT = {
    "Politics": "politics",
    "Elections": "politics",
    "World": "politics",
    "Economics": "economics",
    "Companies": "finance",
    "Business": "finance",
    "Commodities": "finance",
    "AI": "other",
    "Financials": "finance",
    "Crypto": "crypto",
    "Climate and Weather": "weather",
    "Entertainment": "culture",
    "Social": "culture",
    "Mentions": "culture",
    "Sports": "sports",
    "Science and Technology": "other",
    "Health": "other",
    "Transportation": "other",
    "Education": "other",
}
FX_CAT = {
    "Economic Indicators": "economics",
    "Financial Markets": "finance",
    "Environmental": "weather",
    "Government": "politics",
    "Elections": "politics",
    "Politics": "politics",
}


def bucket(close: datetime | None, now: datetime) -> str:
    if close is None:
        return "unknown"
    d = (close - now).total_seconds() / 86400
    if d < 1:
        return "<1d"
    if d < 7:
        return "1-7d"
    if d < 30:
        return "7-30d"
    if d < 90:
        return "30-90d"
    if d < 365:
        return "90-365d"
    return ">1y"


def ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def poly_cat(m: dict) -> str:
    c = (m.get("category") or "").lower()
    q = (m.get("question") or "").lower()
    if c == "sports":
        return "sports"
    if c in {"politics", "elections", "geopolitics", "world"}:
        return "politics"
    if c in {"crypto"} or any(w in q for w in ("bitcoin", "ethereum", "solana", " xrp")):
        return "crypto"
    if c in {"economics", "economy", "fed", "macro"}:
        return "economics"
    if c in {"finance", "business", "tech", "companies"}:
        return "finance"
    if c in {"weather", "climate"}:
        return "weather"
    if c in {"culture", "pop-culture", "entertainment", "mentions"}:
        return "culture"
    return "other"


def predictit_cat(name: str) -> str:
    n = name.lower()
    if any(
        w in n for w in ("fed ", "rate", "cpi", "inflation", "gdp", "unemployment", "recession")
    ):
        return "economics"
    return "politics"  # PredictIt lists political and policy markets


async def kalshi(c: httpx.AsyncClient) -> list[dict]:
    out, cursor = [], None
    raw_cats: Counter = Counter()
    while True:
        p = {"status": "open", "limit": 200, "with_nested_markets": "true"}
        if cursor:
            p["cursor"] = cursor
        for attempt in range(6):
            r = await c.get("https://api.elections.kalshi.com/trade-api/v2/events", params=p)
            if r.status_code != 429:
                break
            await asyncio.sleep(1.5 * (attempt + 1))
        r.raise_for_status()
        d = r.json()
        for ev in d.get("events", []):
            raw_cats[ev.get("category", "")] += 1
            cat = KALSHI_CAT.get(ev.get("category", ""), "other")
            for m in ev.get("markets", []):
                out.append(
                    {
                        "venue": "kalshi",
                        "id": m["ticker"],
                        "event": ev["event_ticker"],
                        "category": cat,
                        "raw_category": ev.get("category", ""),
                        "close": m.get("close_time"),
                        "expected": m.get("expected_expiration_time") or m.get("close_time"),
                        "mutually_exclusive": ev.get("mutually_exclusive"),
                        "n_in_event": len(ev.get("markets", [])),
                    }
                )
        cursor = d.get("cursor")
        if not cursor:
            break
        await asyncio.sleep(0.15)
    print("kalshi raw categories:", dict(raw_cats), file=sys.stderr)
    return out


async def polymarket(c: httpx.AsyncClient) -> list[dict]:
    out, off = [], 0
    raw: Counter = Counter()
    while True:
        for attempt in range(6):
            r = await c.get(
                "https://gateway.polymarket.us/v1/markets",
                params={"limit": 100, "offset": off, "active": "true", "closed": "false"},
            )
            if r.status_code != 429:
                break
            await asyncio.sleep(2.0 * (attempt + 1))
        r.raise_for_status()
        ms = r.json().get("markets", [])
        for m in ms:
            if m.get("closed") or not m.get("active", True):
                continue
            raw[m.get("category", "")] += 1
            out.append(
                {
                    "venue": "polymarket_us",
                    "id": m["slug"],
                    "category": poly_cat(m),
                    "raw_category": m.get("category", ""),
                    "close": m.get("endDate"),
                    "expected": m.get("endDate"),
                }
            )
        if len(ms) < 100:
            break
        off += 100
        await asyncio.sleep(0.5)
    print("polymarket raw categories:", dict(raw), file=sys.stderr)
    return out


async def predictit(c: httpx.AsyncClient) -> list[dict]:
    r = await c.get("https://www.predictit.org/api/marketdata/all/")
    r.raise_for_status()
    out = []
    for m in r.json().get("markets", []):
        for k in m.get("contracts", []):
            if k.get("status", "Open") != "Open":
                continue
            out.append(
                {
                    "venue": "predictit",
                    "id": str(k["id"]),
                    "event": str(m["id"]),
                    "category": predictit_cat(m.get("name", "")),
                    "raw_category": "",
                    "close": None if k.get("dateEnd") in (None, "NA") else k.get("dateEnd"),
                    "expected": None,
                    "n_in_event": len(m.get("contracts", [])),
                }
            )
    return out


async def forecastex(c: httpx.AsyncClient) -> list[dict]:
    """Public CSVs only: product list (summary) and daily prices (one row per contract side)."""
    day = datetime.now(UTC) - timedelta(days=1)
    for _ in range(5):
        tag = day.strftime("%Y%m%d")
        s = await c.get(
            "https://forecastex.com/api/download", params={"type": "summary", "date": tag}
        )
        p = await c.get(
            "https://forecastex.com/api/download", params={"type": "prices", "date": tag}
        )
        if s.status_code == 200 and p.status_code == 200 and len(p.text) > 100:
            break
        day -= timedelta(days=1)
    # A daily summary lists only products that traded that day: merge 30 days of them.
    raw_of: dict[str, str] = {}
    for back in range(30):
        tag2 = (day - timedelta(days=back)).strftime("%Y%m%d")
        r2 = (
            s
            if back == 0
            else await c.get(
                "https://forecastex.com/api/download", params={"type": "summary", "date": tag2}
            )
        )
        if r2.status_code == 200:
            for row in csv.DictReader(io.StringIO(r2.text)):
                raw_of.setdefault(row["product_id"], row["product_category"])
        await asyncio.sleep(0.2)
    cat_of = {k: FX_CAT.get(v, "other") for k, v in raw_of.items()}
    out, seen = [], set()
    now = datetime.now(UTC)
    for row in csv.DictReader(io.StringIO(p.text)):
        ec = row["event_contract"]
        exp = ts(row["expiration_date"])
        if ec in seen or (exp and exp < now):
            continue
        seen.add(ec)
        prod = ec.split("_", 1)[0]
        cat = cat_of.get(prod, "other")
        if prod.startswith("CF") or "Bitcoin" in raw_of.get(prod, ""):
            cat = "crypto" if prod in {"CFBTC", "CFETH", "CFSOL", "CFXRP"} else cat
        out.append(
            {
                "venue": "forecastex",
                "id": ec,
                "event": prod,
                "category": cat,
                "raw_category": raw_of.get(prod, ""),
                "close": row["expiration_date"],
                "expected": row["expiration_date"],
                "prices_date": tag,
            }
        )
    return out


async def main(out_dir: Path) -> dict:
    now = datetime.now(UTC)
    async with httpx.AsyncClient(timeout=60, headers={"User-Agent": "arb-engine-research"}) as c:
        res = await asyncio.gather(
            kalshi(c), polymarket(c), predictit(c), forecastex(c), return_exceptions=True
        )
    venues = ["kalshi", "polymarket_us", "predictit", "forecastex"]
    summary: dict = {"pulled_at_utc": now.isoformat(timespec="seconds"), "venues": {}}
    for v, r in zip(venues, res, strict=True):
        if isinstance(r, Exception):
            summary["venues"][v] = {"error": f"{type(r).__name__}: {r}"}
            continue
        by_cat = Counter(m["category"] for m in r)
        by_b: dict = defaultdict(Counter)
        for m in r:
            by_b[m["category"]][bucket(ts(m.get("expected") or m.get("close")), now)] += 1
        summary["venues"][v] = {
            "markets": len(r),
            "events": len({m.get("event", m["id"]) for m in r}),
            "by_category": {k: by_cat.get(k, 0) for k in CATS},
            "by_time_to_settlement": {b: sum(by_b[k][b] for k in CATS) for b in BUCKETS},
            "by_category_and_time": {k: {b: by_b[k][b] for b in BUCKETS} for k in CATS},
        }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "universe_summary.json").write_text(json.dumps(summary, indent=1))
    import gzip

    with gzip.open(out_dir / "universe_raw.jsonl.gz", "wt") as f:
        for r in res:
            if not isinstance(r, Exception):
                for m in r:
                    f.write(json.dumps(m) + "\n")
    return summary


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/research/universe")
    print(json.dumps(asyncio.run(main(out)), indent=1))
