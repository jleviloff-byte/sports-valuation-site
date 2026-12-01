import pytest


@pytest.fixture(autouse=True)
def _offline_rates(monkeypatch):
    """Keep tests off the network: a fixed T-bill yield and no hurdle override."""
    monkeypatch.setenv("TBILL_YIELD", "4.35")
    monkeypatch.delenv("HURDLE_RATE", raising=False)
    for v in ("KALSHI", "POLYMARKET_US"):
        monkeypatch.delenv(f"PAPER_CASH_{v}", raising=False)
        monkeypatch.delenv(f"VENUE_RATE_{v}", raising=False)
