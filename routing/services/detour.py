"""Road-network detour evaluation for shortlisted stations. No Django, no I/O of its own.

For each shortlisted station the route is sampled at a few *anchors* around the
station's projection. One OSRM Table request (bounded, batched) returns road
distances anchor -> station and station -> anchor, separately, so asymmetric roads
are respected. The exit anchor x and re-entry anchor y (x <= y) that minimise the
extra distance a(x) + b(y) - (y - x) are chosen per station; the nearest route
point is not assumed best. Model: docs/ALGORITHM.md, part B.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal

from routing.services.detour_optimizer import Node
from routing.services.optimizer import Candidate
from routing.services.route_processor import METRES_PER_MILE, Route

# (points as (lat, lon), sources, destinations) -> metres matrix, None where unreachable
TableFetch = Callable[[list[tuple[float, float]], list[int], list[int]], list[list[float | None]]]


@dataclass(frozen=True)
class DetourSettings:
    max_candidates: int = 20
    anchor_offsets_miles: tuple[float, ...] = (-2.0, 0.0, 2.0)
    max_extra_miles: float = 15.0
    max_table_calls: int = 3
    max_coordinates: int = 100

    def __post_init__(self) -> None:
        if len(self.anchor_offsets_miles) + 1 > self.max_coordinates:
            raise ValueError("a table call must fit one station and all of its anchors")


@dataclass
class DetourReport:
    """What the evaluation did; reported in the response metadata."""

    visits_in_corridor: int = 0
    shortlisted: int = 0
    dropped_for_call_limit: int = 0
    table_calls: int = 0
    anchors: int = 0
    unreachable: int = 0
    over_detour_limit: int = 0
    nodes: int = 0
    batches: list[int] = field(default_factory=list)


def prepare_visits(
    candidates: Sequence[Candidate], distance: int, origin_id: int | None, origin_radius: int
) -> list[Candidate]:
    """Visits strictly inside the route; the origin's own departure visit is dropped.

    Unlike the fixed-route optimizer, visits at the same mile are *not* merged:
    each has its own road access.
    """
    visits = list(candidates)
    departure = min((c for c in visits if c.station_id == origin_id), key=lambda c: c.mile,
                    default=None)
    if departure is not None and departure.mile <= origin_radius:
        visits.remove(departure)
    return sorted((c for c in visits if 0 < c.mile < distance and c.price > 0),
                  key=lambda c: (c.mile, c.price, c.offset, c.station_id))


def shortlist(visits: Sequence[Candidate], distance: int, limit: int) -> list[Candidate]:
    """At most `limit` visits, spread along the route, cheapest first within each stretch.

    This is a heuristic candidate filter, applied *before* road distances are known;
    the optimizer is exact only for what it keeps (docs/ALGORITHM.md, B.8).
    """
    visits = list(visits)
    if len(visits) <= limit:
        return visits
    per_bucket = 2
    buckets = max(1, limit // per_bucket)
    width = -(-distance // buckets)
    chosen: list[Candidate] = []
    for bucket in range(buckets):
        members = [c for c in visits if bucket * width <= c.mile < (bucket + 1) * width]
        members.sort(key=lambda c: (c.price, c.offset, c.station_id, c.mile))
        chosen.extend(members[:per_bucket])
    return sorted(chosen, key=lambda c: (c.mile, c.price, c.offset, c.station_id))


def point_at_mile(route: Route, mile: int) -> tuple[float, float]:
    """(lat, lon) on the route polyline at `mile` hundredths of a mile."""
    target = mile / 100
    miles = route.miles
    index = min(max(bisect_right(miles, target) - 1, 0), len(miles) - 2)
    span = miles[index + 1] - miles[index]
    fraction = 0.0 if span <= 0 else min(max((target - miles[index]) / span, 0.0), 1.0)
    (lon1, lat1), (lon2, lat2) = route.coordinates[index], route.coordinates[index + 1]
    return lat1 + (lat2 - lat1) * fraction, lon1 + (lon2 - lon1) * fraction


def anchor_miles(mile: int, offsets: Sequence[float], distance: int) -> list[int]:
    return sorted({min(max(mile + round(o * 100), 0), distance) for o in offsets} | {mile})


def hundredths_ceiling(metres: float) -> int:
    """Road distance as hundredths of a mile, rounded up so detours are never understated."""
    return int((Decimal(str(metres)) / METRES_PER_MILE * 100).to_integral_value(ROUND_CEILING))


def _batches(visits: list[Candidate], settings: DetourSettings, distance: int
             ) -> list[list[Candidate]]:
    """Greedy contiguous batches whose anchors + stations fit one table request."""
    batches: list[list[Candidate]] = [[]]
    anchors: set[int] = set()
    stations: set[int] = set()
    for visit in visits:
        mine = set(anchor_miles(visit.mile, settings.anchor_offsets_miles, distance))
        needed = len(anchors | mine) + len(stations | {visit.station_id})
        if batches[-1] and needed > settings.max_coordinates:
            batches.append([])
            anchors, stations = set(), set()
        batches[-1].append(visit)
        anchors |= mine
        stations.add(visit.station_id)
    return batches


def plan_batches(visits: list[Candidate], settings: DetourSettings, distance: int
                 ) -> tuple[list[list[Candidate]], int]:
    """Batches within the call limit; drops the dearest visits until it fits."""
    kept = list(visits)
    dropped = 0
    while True:
        batches = _batches(kept, settings, distance)
        if len(batches) <= settings.max_table_calls or len(kept) <= 1:
            return batches, dropped
        worst = max(kept, key=lambda c: (c.price, c.offset, c.station_id, c.mile))
        kept.remove(worst)
        dropped += 1


def evaluate(
    route: Route, visits: list[Candidate], coordinates: Callable[[int], tuple[float, float]],
    settings: DetourSettings, fetch: TableFetch,
) -> tuple[list[Node], DetourReport]:
    """Road-network access for each visit; one `fetch` call per batch, never one per station.

    `coordinates(station_id)` returns (lat, lon). Visits whose road distance is
    unavailable, or whose detour exceeds the limit, produce no node.
    """
    report = DetourReport(shortlisted=len(visits))
    batches, report.dropped_for_call_limit = plan_batches(visits, settings, route.distance)
    limit = round(settings.max_extra_miles * 100)
    nodes: list[Node] = []
    for batch in (b for b in batches if b):
        mile_set = sorted({m for v in batch for m in anchor_miles(
            v.mile, settings.anchor_offsets_miles, route.distance)})
        station_ids = sorted({v.station_id for v in batch})
        points = [point_at_mile(route, m) for m in mile_set] + [coordinates(s) for s in station_ids]
        anchor_index = {m: i for i, m in enumerate(mile_set)}
        station_index = {s: len(mile_set) + i for i, s in enumerate(station_ids)}
        everything = list(range(len(points)))
        matrix = fetch(points, everything, everything)
        report.table_calls += 1
        report.anchors += len(mile_set)
        report.batches.append(len(points))
        for visit in batch:
            node = _best_access(visit, route.distance, settings, anchor_index,
                                station_index[visit.station_id], matrix)
            if node is None:
                report.unreachable += 1
            elif node.extra > limit:
                report.over_detour_limit += 1
            else:
                nodes.append(node)
    report.nodes = len(nodes)
    return nodes, report


def _best_access(visit: Candidate, distance: int, settings: DetourSettings,
                 anchor_index: dict[int, int], station: int, matrix) -> Node | None:
    """Choose (exit x, re-entry y), x <= y, minimising a(x) + b(y) - (y - x).

    A detour can never be shorter than the route it replaces; if the provider's
    distances say so (snapping noise), b is raised so the extra distance is zero.
    """
    miles = anchor_miles(visit.mile, settings.anchor_offsets_miles, distance)
    best: tuple | None = None
    for x in miles:
        out = matrix[anchor_index[x]][station]
        if out is None:
            continue
        a = hundredths_ceiling(out)
        for y in miles:
            back = matrix[station][anchor_index[y]]
            if y < x or back is None:
                continue
            b = max(hundredths_ceiling(back), (y - x) - a)
            key = (a + b - (y - x), a + b, abs(x - visit.mile) + abs(y - visit.mile), x, y)
            if best is None or key < best[0]:
                best = (key, x, y, a, b)
    if best is None:
        return None
    _, x, y, a, b = best
    return Node(visit.station_id, visit.price, x, y, a, b, visit.mile, visit.offset)
