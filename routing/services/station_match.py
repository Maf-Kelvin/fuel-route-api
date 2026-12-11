"""Find route visits near stations and give each a route mile.

The spatial index is only a coarse filter in degrees; distances are measured in
a flat projection centred on each station (docs/ALGORITHM.md, "Sampling").
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import cos, radians
from typing import Protocol

from routing.services.geo import MILES_PER_DEGREE
from routing.services.optimizer import Candidate
from routing.services.route_processor import Route
from routing.services.visits import split_visits

CHUNK_MILES = 25.0


@dataclass(frozen=True)
class StationPoint:
    """The station data matching needs."""

    station_id: int
    latitude: float
    longitude: float
    price: Decimal


@dataclass(frozen=True)
class Chunk:
    """A run of segments and its search box (min lon, min lat, max lon, max lat)."""

    first: int
    end: int  # one past the last segment
    box: tuple[float, float, float, float]


class SpatialIndex(Protocol):
    """Anything that can say which stations lie in which boxes."""

    def query(self, boxes: Sequence[tuple]) -> Iterable[tuple[int, int]]:
        """Yield (box number, station number) pairs."""


def chunk_route(route: Route, buffer_miles: float) -> list[Chunk]:
    """Group segments and expand each group's bounds by the search buffer."""
    chunks, first = [], 0
    segments = len(route.coordinates) - 1
    for end in range(1, segments + 1):
        if end < segments and route.miles[end] - route.miles[first] < CHUNK_MILES:
            continue
        lons, lats = zip(*route.coordinates[first : end + 1])
        lat_pad = buffer_miles / (MILES_PER_DEGREE * 0.98)  # slight over-selection
        widest = min(max(abs(min(lats)), abs(max(lats))) + lat_pad, 89.0)
        lon_pad = lat_pad / cos(radians(widest))
        box = (min(lons) - lon_pad, min(lats) - lat_pad,
               max(lons) + lon_pad, max(lats) + lat_pad)
        chunks.append(Chunk(first, end, box))
        first = end
    return chunks


def _hundredths(value: float) -> int:
    """Non-negative miles to whole hundredths, half-up."""
    return int(value * 100 + 0.5)


def _samples(
    route: Route, station: StationPoint, segments: list[int], cap: int
) -> list[tuple[int, int]]:
    """(route mile, distance) at each segment's start, closest point and end."""
    x_scale = MILES_PER_DEGREE * cos(radians(station.latitude))

    def project(index: int) -> tuple[float, float]:
        lon, lat = route.coordinates[index]
        return ((lon - station.longitude) * x_scale,
                (lat - station.latitude) * MILES_PER_DEGREE)

    samples: list[tuple[int, int]] = []
    previous = -1
    for segment in segments:
        # A skipped stretch lies beyond the buffer, so it counts as the cap.
        if segment != previous + 1:
            samples.append((_hundredths(route.miles[segment]), cap))
        (ax, ay), (bx, by) = project(segment), project(segment + 1)
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = -(ax * dx + ay * dy) / length if length else 0.0
        start, end = route.miles[segment], route.miles[segment + 1]
        for fraction in (0.0, t, 1.0) if 0.0 < t < 1.0 else (0.0, 1.0):
            x, y = ax + fraction * dx, ay + fraction * dy
            mile = min(_hundredths(start + fraction * (end - start)), route.distance)
            samples.append((mile, min(_hundredths((x * x + y * y) ** 0.5), cap)))
        previous = segment
    if previous != len(route.coordinates) - 2:
        samples.append((route.distance, cap))
    return samples


def match_stations(
    route: Route,
    stations: Sequence[StationPoint],
    index: SpatialIndex,
    corridor_miles: float = 10.0,
    recede_miles: float = 2.0,
) -> list[Candidate]:
    """One candidate per visit within the corridor, ordered by route mile."""
    corridor, recede = _hundredths(corridor_miles), _hundredths(recede_miles)
    chunks = chunk_route(route, corridor_miles + recede_miles)
    nearby: dict[int, set[int]] = defaultdict(set)
    for chunk_number, station_number in index.query([chunk.box for chunk in chunks]):
        chunk = chunks[chunk_number]
        nearby[int(station_number)].update(range(chunk.first, chunk.end))

    candidates = []
    for number, segments in nearby.items():
        station = stations[number]
        samples = _samples(route, station, sorted(segments), corridor + recede)
        candidates += [
            Candidate(mile, station.price, station.station_id, offset)
            for mile, offset in split_visits(samples, corridor, recede)
        ]
    return sorted(candidates, key=lambda c: (c.mile, c.price, c.offset, c.station_id))
