import math
from odin_nfl.domain import american_to_probability, remove_vig, expected_value


def test_american_to_probability_handles_positive_and_negative_prices():
    assert math.isclose(american_to_probability(-110), 110/210)
    assert math.isclose(american_to_probability(150), 100/250)


def test_remove_vig_normalizes_two_sided_market():
    probs = remove_vig([american_to_probability(-110), american_to_probability(-110)])
    assert probs == [0.5, 0.5]


def test_expected_value_is_profit_per_unit_staked():
    assert math.isclose(expected_value(0.60, -110), 0.1454545454, rel_tol=1e-8)
