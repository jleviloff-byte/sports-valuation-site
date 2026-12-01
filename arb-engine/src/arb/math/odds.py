"""Odds conversions. All functions are pure.

Formulas: decimal = 1 + american/100 (american > 0), 1 + 100/|american| (american < 0);
implied probability = 1/decimal; an exchange contract priced p dollars that pays $1
is decimal odds 1/p. Source: docs/research/01_arb_mechanics.md.
"""

from __future__ import annotations


def american_to_decimal(american: float) -> float:
    if american == 0 or -100 < american < 100:
        raise ValueError(f"invalid American odds: {american}")
    if american > 0:
        return 1.0 + american / 100.0
    return 1.0 + 100.0 / abs(american)


def decimal_to_american(decimal: float) -> float:
    if decimal <= 1.0:
        raise ValueError(f"invalid decimal odds: {decimal}")
    if decimal >= 2.0:
        return (decimal - 1.0) * 100.0
    return -100.0 / (decimal - 1.0)


def decimal_to_implied(decimal: float) -> float:
    if decimal <= 1.0:
        raise ValueError(f"invalid decimal odds: {decimal}")
    return 1.0 / decimal


def implied_to_decimal(prob: float) -> float:
    if not 0.0 < prob < 1.0:
        raise ValueError(f"invalid probability: {prob}")
    return 1.0 / prob


def american_to_implied(american: float) -> float:
    return decimal_to_implied(american_to_decimal(american))


def price_to_decimal(price_dollars: float) -> float:
    """Exchange contract price (dollars, pays $1) to decimal odds."""
    return implied_to_decimal(price_dollars)


def cents_to_decimal(price_cents: float) -> float:
    return price_to_decimal(price_cents / 100.0)


def overround(decimals: list[float]) -> float:
    """Sum of implied probabilities minus 1. Negative means an arb exists (gross)."""
    return sum(1.0 / d for d in decimals) - 1.0


def no_vig_probs(decimals: list[float]) -> list[float]:
    """Multiplicative (proportional) vig removal."""
    total = sum(1.0 / d for d in decimals)
    return [(1.0 / d) / total for d in decimals]
