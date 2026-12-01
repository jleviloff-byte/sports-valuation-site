import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from arb.venues.auth import KalshiSigner, PolymarketSigner
from arb.venues.http import TokenBucket, VenueHTTP
from arb.venues.kalshi import KalshiConnector, parse_book
from arb.venues.polymarket_us import PolymarketUSConnector
from arb.venues.polymarket_us import parse_book as pm_parse


def test_kalshi_book_parse_and_implied_asks():
    ob = {
        "orderbook_fp": {
            "no_dollars": [["0.2300", "4.00"], ["0.2500", "2.00"]],
            "yes_dollars": [["0.6000", "2.00"], ["0.6300", "2.00"]],
        }
    }
    b = parse_book("T", ob)
    assert b.best_bid("yes") == pytest.approx(0.63)
    assert b.best_ask("yes") == pytest.approx(0.75)  # 1 - best NO bid 0.25
    assert b.best_ask("no") == pytest.approx(0.37)


def test_polymarket_book_parse():
    data = {
        "marketData": {
            "bids": [{"px": {"value": "0.3600"}, "qty": "100"}],
            "offers": [{"px": {"value": "0.3700"}, "qty": "50"}],
        }
    }
    b = pm_parse("slug", data)
    assert b.best_ask("yes") == pytest.approx(0.37)
    assert b.best_ask("no") == pytest.approx(0.64)  # short ask = 1 - long bid
    assert b.asks("yes")[0].size == 50


def test_kalshi_order_body_mapping():
    base = {"market_id": "T", "count": 10, "client_order_id": "c1", "tif": "fok"}
    buy_yes = KalshiConnector.order_body(dict(base, side="yes", action="buy", limit_price=0.56))
    assert buy_yes["side"] == "bid" and buy_yes["price"] == "0.5600"
    assert buy_yes["time_in_force"] == "fill_or_kill" and buy_yes["count"] == "10.00"
    buy_no = KalshiConnector.order_body(dict(base, side="no", action="buy", limit_price=0.25))
    assert buy_no["side"] == "ask" and buy_no["price"] == "0.7500"


def test_polymarket_order_body_mapping():
    base = {"market_id": "aec-nba-x", "count": 5, "client_order_id": "c", "tif": "ioc"}
    long_ = PolymarketUSConnector.order_body(dict(base, side="yes", action="buy", limit_price=0.37))
    assert long_["side"] == "BID" and long_["price"]["value"] == "0.37"
    short = PolymarketUSConnector.order_body(dict(base, side="no", action="buy", limit_price=0.83))
    assert short["side"] == "ASK" and short["price"]["value"] == "0.17"
    assert short["time_in_force"] == "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL"


def test_kalshi_rsa_signature_verifies():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    s = KalshiSigner("kid", pem)
    h = s.headers("GET", "/portfolio/balance?x=1", ts="1764600000000")
    msg = b"1764600000000GET/trade-api/v2/portfolio/balance"
    key.public_key().verify(
        base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]),
        msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256(),
    )
    assert "kid" not in repr(s)


def test_polymarket_ed25519_signature_verifies():
    seed = bytes(range(32))
    s = PolymarketSigner("kid", base64.b64encode(seed + b"\x00" * 32).decode())
    h = s.headers("POST", "/v2/orders?a=b", ts="1")
    pub = ed25519.Ed25519PrivateKey.from_private_bytes(seed).public_key()
    pub.verify(base64.b64decode(h["X-PM-Signature"]), b"1POST/v2/orders")


async def test_backoff_on_429_then_success():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, headers={"retry-after": "0"})
        return httpx.Response(200, json={"ok": True})

    h = VenueHTTP("https://x", rate_per_s=100, transport=httpx.MockTransport(handler))
    assert await h.get_json("/y") == {"ok": True}
    assert calls["n"] == 3


async def test_token_bucket_limits_rate():
    import time

    b = TokenBucket(rate_per_s=20, burst=1)
    t0 = time.monotonic()
    for _ in range(5):
        await b.acquire()
    assert time.monotonic() - t0 >= 0.15


async def test_polymarket_place_order_mock(monkeypatch):
    from arb import safety
    from arb.config import Settings

    monkeypatch.setattr(safety, "LIVE_TRADING_ENABLED", True)  # test the body mapping only

    s = Settings()
    seen = {}

    def handler(req):
        seen["path"] = req.url.path
        seen["headers"] = dict(req.headers)
        seen["body"] = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "id": "o1",
                "pending": False,
                "executions": [
                    {
                        "type": "EXECUTION_TYPE_FILL",
                        "lastShares": "5",
                        "lastPx": {"value": "0.17"},
                        "commissionNotionalCollected": {"value": "0.05"},
                    }
                ],
            },
        )

    c = PolymarketUSConnector(s, allow_orders=True)
    c.signer = PolymarketSigner("kid", base64.b64encode(bytes(32)).decode())
    c.api = VenueHTTP("https://api.polymarket.us", 100, transport=httpx.MockTransport(handler))
    r = await c.place_order(
        {
            "market_id": "m",
            "side": "no",
            "action": "buy",
            "count": 5,
            "limit_price": 0.83,
            "tif": "fok",
            "client_order_id": "cid",
        }
    )
    assert seen["path"] == "/v2/orders" and seen["headers"]["idempotency-key"] == "cid"
    assert r["status"] == "filled" and r["avg_price"] == pytest.approx(0.83)
    assert r["fee"] == pytest.approx(0.05)


async def test_polymarket_orders_blocked_by_default(monkeypatch):
    from arb import safety
    from arb.config import Settings

    # second gate: even with the code lock off, orders stay off unless allow_orders=True
    monkeypatch.setattr(safety, "LIVE_TRADING_ENABLED", True)

    c = PolymarketUSConnector(Settings())
    c.signer = PolymarketSigner("kid", base64.b64encode(bytes(32)).decode())
    with pytest.raises(PermissionError):
        await c.place_order(
            {
                "market_id": "m",
                "side": "yes",
                "action": "buy",
                "count": 1,
                "limit_price": 0.5,
                "tif": "fok",
                "client_order_id": "c",
            }
        )


async def test_odds_api_quota_and_parse():
    from arb.config import Settings
    from arb.venues.odds_api import OddsAPIConnector, request_cost

    payload = [
        {
            "id": "e1",
            "sport_key": "basketball_nba",
            "commence_time": "2026-12-02T00:00:00Z",
            "home_team": "Chicago Bulls",
            "away_team": "New York Knicks",
            "bookmakers": [
                {
                    "key": "fanduel",
                    "title": "FanDuel",
                    "last_update": "x",
                    "markets": [
                        {
                            "key": "h2h",
                            "outcomes": [
                                {"name": "Chicago Bulls", "price": 3.6},
                                {"name": "New York Knicks", "price": 1.33},
                            ],
                        },
                        {
                            "key": "totals",
                            "outcomes": [
                                {"name": "Over", "price": 1.91, "point": 228.5},
                                {"name": "Under", "price": 1.91, "point": 228.5},
                            ],
                        },
                    ],
                }
            ],
        }
    ]
    seen = {}

    def handler(req):
        seen["params"] = dict(req.url.params)
        return httpx.Response(
            200,
            json=payload,
            headers={
                "x-requests-remaining": "480",
                "x-requests-used": "20",
                "x-requests-last": "6",
            },
        )

    s = Settings()
    s.data_source = "live"
    c = OddsAPIConnector(
        s, sports=["NBA"], http=VenueHTTP("https://x", 100, transport=httpx.MockTransport(handler))
    )
    c.using_fixtures = False
    import os

    os.environ["ODDS_API_KEY"] = "dummy-test-key"
    try:
        evs = await c.list_events()
        await c.list_events()  # cached: no second request
    finally:
        del os.environ["ODDS_API_KEY"]
    assert c.quota == {"remaining": 480.0, "used": 20.0, "last": 6.0}
    assert seen["params"]["regions"] == "us,us2" and seen["params"]["oddsFormat"] == "decimal"
    assert request_cost(["h2h", "spreads", "totals"], ["us", "us2"]) == 6
    ms = await c.get_markets(evs[0])
    assert {m.market_type for m in ms} == {"moneyline", "total"}
    q = await c.get_quotes([m for m in ms if m.market_type == "moneyline"][0])
    assert {x.outcome_key: x.decimal_odds for x in q}["Chicago Bulls"] == 3.6
