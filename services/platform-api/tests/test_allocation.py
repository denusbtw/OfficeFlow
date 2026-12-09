import random

import pytest

from app.modules.food.allocation import allocate


def test_pizza_for_three():
    assert allocate(100_00, [1, 1, 1]) == [33_34, 33_33, 33_33]


def test_weights():
    assert allocate(1000, [2, 1, 1]) == [500, 250, 250]
    assert allocate(10, [1, 2]) == [3, 7]


def test_zero_weight_gets_nothing():
    assert allocate(99, [0, 1, 2]) == [0, 33, 66]


def test_invariants_randomised():
    rng = random.Random(42)
    for _ in range(2000):
        n = rng.randint(1, 9)
        weights = [rng.randint(0, 5) for _ in range(n)]
        if sum(weights) == 0:
            weights[0] = 1
        total = rng.randint(0, 10**9)
        parts = allocate(total, weights)
        assert sum(parts) == total
        for p, w in zip(parts, weights, strict=True):
            exact_num = total * w
            assert abs(p * sum(weights) - exact_num) < sum(weights)


def test_invalid():
    with pytest.raises(ValueError):
        allocate(10, [0, 0])
    with pytest.raises(ValueError):
        allocate(-1, [1])
