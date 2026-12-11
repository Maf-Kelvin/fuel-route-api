"""Minimum-cost refuelling on a fixed route. Plain Python, no Django or I/O.

Specification and proof: docs/ALGORITHM.md. Distances and fuel are whole
hundredths of a mile of range, so the arithmetic is exact.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

TRIP_FUEL = "TRIP_FUEL"
FULL_TANK = "FULL_TANK"


@dataclass(frozen=True)
class Candidate:
    """One visit of the route to a station."""

    mile: int
    price: Decimal
    station_id: int
    offset: int = 0


@dataclass(frozen=True)
class Purchase:
    """Fuel bought, as miles of range. `candidate` is None at the origin."""

    candidate: Candidate | None
    amount: int


class Infeasible(Exception):
    """No station or destination within range after `gap_start`."""

    def __init__(self, gap_start: int, next_mile: int) -> None:
        super().__init__("No station within range on part of the route.")
        self.gap_start, self.next_mile = gap_start, next_mile


def prepare(
    candidates: Iterable[Candidate], distance: int,
    origin_id: int | None = None, origin_radius: int = 0,
) -> list[Candidate]:
    """Apply section 4.2: one candidate per position, strictly inside (0, D)."""
    candidates = list(candidates)
    departure = min(
        (c for c in candidates if c.station_id == origin_id), key=lambda c: c.mile, default=None
    )
    if departure is not None and departure.mile <= origin_radius:
        candidates.remove(departure)  # represented by the origin purchase

    by_mile: dict[int, Candidate] = {}
    for c in sorted(candidates, key=lambda c: (c.mile, c.price, c.offset, c.station_id)):
        if 0 < c.mile < distance and c.price > 0:
            by_mile.setdefault(c.mile, c)
    return list(by_mile.values())


def optimize(
    candidates: list[Candidate], origin_price: Decimal, distance: int,
    max_range: int, policy: str = TRIP_FUEL,
) -> list[Purchase]:
    """Greedy look-ahead over prepared candidates (section 5)."""
    if distance <= 0 or max_range <= 0 or origin_price <= 0:
        raise ValueError("distance, range and price must be positive")
    if policy not in (TRIP_FUEL, FULL_TANK):
        raise ValueError(f"unknown policy: {policy}")

    purchases: list[Purchase] = []
    position, fuel, here = 0, 0, None
    price: Decimal | None = origin_price  # None means nothing can be bought here
    if policy == FULL_TANK:
        purchases.append(Purchase(None, max_range))
        fuel, price = max_range, None

    ahead = 0  # index of the first candidate beyond `position`
    while True:
        while ahead < len(candidates) and candidates[ahead].mile <= position:
            ahead += 1
        cheaper = cheapest = None
        index = ahead
        while index < len(candidates) and candidates[index].mile <= position + max_range:
            c = candidates[index]
            if price is None or c.price < price:
                cheaper = c
                break
            if cheapest is None or c.price <= cheapest.price:  # ties: farthest
                cheapest = c
            index += 1

        if cheaper is not None:
            target = cheaper
            buy = max(0, cheaper.mile - position - fuel)
        elif distance - position <= max_range:
            target = None
            buy = max(0, distance - position - fuel)
        elif cheapest is None:
            following = candidates[ahead].mile if ahead < len(candidates) else distance
            raise Infeasible(position, following)
        else:
            target = cheapest
            buy = max_range - fuel

        if buy > 0:
            purchases.append(Purchase(here, buy))
        if target is None:
            return purchases
        fuel += buy - (target.mile - position)
        position, price, here = target.mile, target.price, target
