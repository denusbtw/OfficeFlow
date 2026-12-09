"""Deterministic integer money allocation (largest-remainder / Hamilton method).

allocate(total, weights) splits `total` minor units proportionally to integer
weights so that:
- the parts sum to exactly `total` (no lost or invented kopecks);
- each part differs from its exact share by less than one minor unit;
- leftover units go to the largest fractional remainders, ties broken by the
  caller-supplied key order (e.g. sorted user ids), so the result is
  reproducible across runs and machines. No floating point is used.
"""

from collections.abc import Sequence


def allocate(total: int, weights: Sequence[int]) -> list[int]:
    if total < 0:
        raise ValueError("total must be >= 0")
    if not weights or any(w < 0 for w in weights) or sum(weights) == 0:
        raise ValueError("weights must be non-negative with a positive sum")
    wsum = sum(weights)
    base = [total * w // wsum for w in weights]
    remainders = [total * w % wsum for w in weights]
    leftover = total - sum(base)
    order = sorted(range(len(weights)), key=lambda i: (-remainders[i], i))
    for i in order[:leftover]:
        base[i] += 1
    return base
