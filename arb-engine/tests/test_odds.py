import pytest
from hypothesis import given
from hypothesis import strategies as st

from arb.math.odds import (
    american_to_decimal,
    american_to_implied,
    cents_to_decimal,
    decimal_to_american,
    no_vig_probs,
    overround,
)


def test_known_values():
    assert american_to_decimal(150) == pytest.approx(2.5)
    assert american_to_decimal(-200) == pytest.approx(1.5)
    assert american_to_implied(-110) == pytest.approx(0.5238, abs=1e-4)
    assert cents_to_decimal(40) == pytest.approx(2.5)
    assert decimal_to_american(1.5) == pytest.approx(-200)
    assert decimal_to_american(2.5) == pytest.approx(150)


def test_invalid():
    with pytest.raises(ValueError):
        american_to_decimal(50)
    with pytest.raises(ValueError):
        cents_to_decimal(100)


def test_overround_standard_vig():
    d = american_to_decimal(-110)
    assert overround([d, d]) == pytest.approx(0.0476, abs=1e-4)


@given(st.one_of(st.floats(100, 5000), st.floats(-5000, -100.001)))
def test_american_round_trip(a):
    assert decimal_to_american(american_to_decimal(a)) == pytest.approx(a, rel=1e-9)


@given(st.lists(st.floats(1.01, 50), min_size=2, max_size=4))
def test_no_vig_sums_to_one(ds):
    assert sum(no_vig_probs(ds)) == pytest.approx(1.0)
