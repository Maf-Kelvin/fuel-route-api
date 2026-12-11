"""Turn provider geometry into a route with a mileage at every vertex."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from routing.services.geo import haversine_miles

METRES_PER_MILE = Decimal("1609.344")
# Vertices closer than this to the previous kept one are skipped. Mileage still
# comes from the full geometry; the line moves by at most this much.
MIN_SPACING_MILES = 0.25


@dataclass(frozen=True)
class Route:
    """Vertices as (lon, lat), their route miles, and the canonical distance."""

    coordinates: list[tuple[float, float]]
    miles: list[float]
    distance: int  # canonical distance in hundredths of a mile


def canonical_distance(metres: float) -> int:
    """Provider metres as hundredths of a mile, rounded half-up."""
    miles = Decimal(str(metres)) / METRES_PER_MILE
    return int(miles.quantize(Decimal("0.01"), ROUND_HALF_UP) * 100)


def build_route(coordinates: Sequence[Sequence[float]], metres: float) -> Route:
    """Cumulative haversine mileage, scaled so the total equals the canonical D."""
    points = [(float(lon), float(lat)) for lon, lat in coordinates]
    if len(points) < 2:
        raise ValueError("a route needs at least two points")
    miles = [0.0]
    for start, end in zip(points, points[1:]):
        miles.append(miles[-1] + haversine_miles(start, end))
    distance = canonical_distance(metres)
    if miles[-1] <= 0 or distance <= 0:
        raise ValueError("route has no length")
    scale = distance / 100 / miles[-1]
    kept = [0]
    for index in range(1, len(points) - 1):
        if haversine_miles(points[kept[-1]], points[index]) >= MIN_SPACING_MILES:
            kept.append(index)
    kept.append(len(points) - 1)
    return Route([points[i] for i in kept], [miles[i] * scale for i in kept], distance)
