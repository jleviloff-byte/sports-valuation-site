"""The code-level live lock: no real-money order can be sent while LIVE_TRADING_ENABLED is False."""

import base64
import json
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from arb import safety
from arb.config import Settings
from arb.execution.broker import ConnectorBroker
from arb.venues.auth import KalshiSigner, PolymarketSigner
from arb.venues.http import VenueHTTP
from arb.venues.kalshi import DEMO_URL, PROD_URL, KalshiConnector
from arb.venues.polymarket_us import PolymarketUSConnector

ORDER = {
    "venue": "kalshi",
    "market_id": "KXNBAGAME-X-AAA",
    "side": "yes",
    "action": "buy",
    "count": 1,
    "limit_price": 0.5,
    "tif": "fok",
    "client_order_id": "c1",
}


@pytest.fixture
def calls(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "ATTEMPT_LOG", tmp_path / "attempts.log")
    seen: list[str] = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, json={"order_id": "x", "fill_count": "1.00"})

    return seen, httpx.MockTransport(handler), tmp_path / "attempts.log"


def _kalshi_signer() -> KalshiSigner:
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return KalshiSigner("kid", pem)


def test_lock_constant_is_off_in_source():
    assert safety.LIVE_TRADING_ENABLED is False
    src = Path(safety.__file__).read_text()
    assert "\nLIVE_TRADING_ENABLED = False\n" in src


async def test_kalshi_prod_order_blocked_before_network(calls):
    seen, transport, logf = calls
    s = Settings()
    s.kalshi_env = "prod"
    c = KalshiConnector(s, allow_prod_orders=True)
    assert c.trade_url == PROD_URL
    c.signer = _kalshi_signer()
    c.trade_http = VenueHTTP(PROD_URL, 100, transport=transport)
    with pytest.raises(safety.LiveTradingLocked):
        await c.place_order(ORDER)
    assert seen == []  # nothing left the process
    row = json.loads(logf.read_text().splitlines()[-1])
    assert row["event"] == "LIVE_ORDER_BLOCKED" and row["venue"] == "kalshi"
    assert "client_order_id" not in row["order"]


async def test_polymarket_order_blocked_even_with_keys_and_flag(calls):
    seen, transport, logf = calls
    c = PolymarketUSConnector(Settings(), allow_orders=True)
    c.signer = PolymarketSigner("kid", base64.b64encode(bytes(32)).decode())
    c.api = VenueHTTP("https://api.polymarket.us", 100, transport=transport)
    with pytest.raises(safety.LiveTradingLocked):
        await c.place_order(dict(ORDER, venue="polymarket_us"))
    assert seen == [] and "polymarket_us" in logf.read_text()


async def test_live_broker_blocked(calls):
    seen, transport, logf = calls

    class Conn:
        async def place_order(self, order):  # pragma: no cover  must never be reached
            seen.append("sent")
            return {}

    b = ConnectorBroker("live", {"kalshi": Conn()})
    with pytest.raises(safety.LiveTradingLocked):
        await b.place(ORDER)
    assert seen == [] and logf.exists()


async def test_kalshi_demo_still_allowed(calls):
    seen, transport, _ = calls
    s = Settings()
    s.kalshi_env = "demo"
    c = KalshiConnector(s)
    assert c.trade_url == DEMO_URL and c.env_label == safety.DEMO
    c.signer = _kalshi_signer()
    c.trade_http = VenueHTTP(DEMO_URL, 100, transport=transport)
    r = await c.place_order(ORDER)
    assert seen and seen[0].startswith(DEMO_URL) and r["filled"] == 1


def test_cli_run_parses_and_status_reports_lock(capsys):
    import json as _json

    from arb.cli import main

    with pytest.raises(SystemExit):
        main(["run", "--help"])
    assert "--dashboard" in capsys.readouterr().out
    main(["status"])
    out = _json.loads(capsys.readouterr().out)
    assert out["LIVE_TRADING_ENABLED"] is False and out["live_allowed"] is False
