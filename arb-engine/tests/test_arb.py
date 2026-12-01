import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from arb.math.arb import Leg, LegKind, evaluate, find_arb, max_profitable_size, vwap, walk_book
from arb.math.fees import KALSHI_V1, FlatPerBetFee, ceil_cents


def book(key, dec, fee=0.0, cap=None, venue="bookA"):
    return Leg(
        key,
        venue,
        LegKind.SPORTSBOOK,
        dec,
        fee=FlatPerBetFee("b", "t", "t", per_bet=fee),
        max_stake=cap,
    )


def ex(key, price, asks=None, fee=KALSHI_V1, venue="kalshi"):
    return Leg(key, venue, LegKind.EXCHANGE, 1 / price, fee=fee, asks=asks)


def test_two_way_book_arb():
    r = find_arb([book("A", 2.10), book("B", 2.05, venue="bookB")], budget=100)
    assert r.is_arb
    assert r.gross_edge == pytest.approx(1 / (1 / 2.1 + 1 / 2.05) - 1)
    assert sum(r.stakes.values()) == pytest.approx(100, abs=0.05)


def test_three_way_arb():
    r = find_arb([book("H", 2.9), book("D", 3.8, venue="b2"), book("A", 3.6, venue="b3")])
    assert r.implied_sum < 1 and r.is_arb


def test_no_arb_at_standard_vig():
    r = find_arb([book("A", 1.909), book("B", 1.909)])
    assert not r.is_arb and r.gross_edge < 0


def test_il_flat_fee_kills_small_arb():
    legs = [book("A", 2.04, fee=0.5), book("B", 2.04, fee=0.5, venue="b2")]
    small = find_arb(legs, budget=50)
    big = find_arb(legs, budget=500)
    assert small.gross_edge > 0
    assert not small.is_arb  # 2% of $50 = $1 gross, $1 of fees
    assert big.is_arb


def test_kalshi_fee_formula():
    # 0.07 * 100 * 0.5 * 0.5 = 1.75
    assert KALSHI_V1.exchange_fee(100, 0.5) == pytest.approx(1.75)
    # 0.07 * 1 * .5 * .5 = 0.0175 -> rounds up to 0.02
    assert KALSHI_V1.exchange_fee(1, 0.5) == pytest.approx(0.02)
    assert KALSHI_V1.exchange_fee(100, 0.5, maker=True) == pytest.approx(0.44)
    assert ceil_cents(0.07 * 100) == pytest.approx(7.0)


def test_exchange_integer_contracts_and_capped_leg():
    legs = [ex("A", 0.45), book("B", 2.0, cap=60)]
    r = find_arb(legs, budget=1000, scan_depth=False)
    f = {x.outcome_key: x for x in r.evaluation.fills}
    assert f["A"].contracts == int(f["A"].contracts)
    assert f["B"].stake <= 60  # cap binds, whole arb scaled down
    assert f["A"].contracts <= 120


def test_depth_walk():
    asks = [(0.40, 10), (0.42, 20), (0.50, 100)]
    cost, filled, used = walk_book(asks, 25)
    assert filled == 25 and cost == pytest.approx(10 * 0.40 + 15 * 0.42)
    assert vwap(asks, 25) == pytest.approx(cost / 25)
    assert vwap(asks, 1000) is None


def test_max_profitable_size_respects_depth():
    a = ex("A", 0.45, asks=[(0.45, 50), (0.52, 500)])
    b = ex("B", 0.50, asks=[(0.50, 500)], venue="polymarket_us")
    best_p, best_profit, max_ok = max_profitable_size([a, b])
    assert 0 < best_p <= 50
    assert best_profit > 0
    assert max_ok < 500
    assert evaluate([a, b], max_ok + 5).min_profit <= 0 or max_ok + 5 > 550


decimals = st.floats(min_value=1.05, max_value=15.0)


@settings(max_examples=300, deadline=None)
@given(st.lists(decimals, min_size=2, max_size=4), st.floats(20, 2000))
def test_property_equal_payout_and_net_le_gross(ds, budget):
    legs = [book(f"o{i}", d, venue=f"b{i}") for i, d in enumerate(ds)]
    r = find_arb(legs, budget=budget, scan_depth=False)
    ev = r.evaluation
    assume(ev.feasible)
    payouts = [f.payout for f in ev.fills]
    # equal payout within cent rounding: stake rounded up by <1c, times decimal odds
    assert max(payouts) - min(payouts) <= 0.01 * max(ds) + 0.011
    assert r.net_edge <= r.gross_edge + 1e-9


@settings(max_examples=300, deadline=None)
@given(st.lists(decimals, min_size=2, max_size=4), st.floats(20, 2000), st.floats(0, 1))
def test_property_no_arb_when_implied_ge_one(ds, budget, fee):
    assume(sum(1 / d for d in ds) >= 1.0)
    legs = [book(f"o{i}", d, fee=fee, venue=f"b{i}") for i, d in enumerate(ds)]
    r = find_arb(legs, budget=budget, scan_depth=False)
    assert not r.is_arb
    assert r.net_edge <= 1e-9


@settings(max_examples=200, deadline=None)
@given(st.floats(0.02, 0.98), st.floats(0.02, 0.98), st.integers(1, 2000))
def test_property_exchange_pair(pa, pb, budget):
    legs = [ex("A", pa), ex("B", pb, venue="polymarket_us")]
    r = find_arb(legs, budget=budget, scan_depth=False)
    if pa + pb >= 1:
        assert not r.is_arb
    if r.evaluation.feasible:
        assert r.net_edge <= r.gross_edge + 1e-9
        ps = [f.payout for f in r.evaluation.fills]
        assert max(ps) == min(ps)  # integer contracts pay exactly equal


def test_il_fee_registry_exemptions():
    from arb.math.fees import FeeRegistry

    reg = FeeRegistry()
    assert reg.for_venue("fanduel").bet_fee(20) == 0.5
    assert reg.for_venue("fanduel").bet_fee(25) == 0.0
    assert reg.for_venue("draftkings").bet_fee(49.99) == 0.5
    assert reg.for_venue("draftkings").bet_fee(50) == 0.0
    assert reg.for_venue("betmgm").bet_fee(5) == 0.0
    assert FeeRegistry(ignore_exemptions=True).for_venue("draftkings").bet_fee(500) == 0.5
    assert FeeRegistry(state="NY").for_venue("fanduel").bet_fee(5) == 0.0


def test_polymarket_fee_and_multiplier():
    from dataclasses import replace

    from arb.math.fees import KALSHI_V1, POLYMARKET_US_V1

    # 0.0695*100*.5*.5 = 1.7375 -> 1.74 ; maker pays 0
    assert POLYMARKET_US_V1.exchange_fee(100, 0.5) == pytest.approx(1.74)
    assert POLYMARKET_US_V1.exchange_fee(100, 0.5, maker=True) == 0.0
    # bankers rounding: 0.0695*1*.5*.5 = 0.017375 -> 0.02 ; tiny fee can round to 0
    assert POLYMARKET_US_V1.exchange_fee(1, 0.05) == 0.0
    mlb = replace(KALSHI_V1, multiplier=0.5)
    assert mlb.exchange_fee(100, 0.5) == pytest.approx(0.88)
