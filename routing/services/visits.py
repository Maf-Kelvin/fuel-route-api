"""Split a station's distance profile into separate visits.

Rule: docs/ALGORITHM.md, section 4.1. All values are hundredths of a mile.
"""

from collections.abc import Iterable


def split_visits(
    samples: Iterable[tuple[int, int]], corridor: int, recede: int
) -> list[tuple[int, int]]:
    """Return (route mile, offset) at the closest point of each eligible visit.

    `samples` are (route mile, distance to station) in route order. A visit ends
    when the route has moved `recede` away from its closest point, and a new one
    starts when it has come `recede` back towards the station.
    """
    visits: list[tuple[int, int]] = []
    in_visit = True
    best: tuple[int, int] | None = None  # (distance, mile) of this visit
    farthest = 0
    for mile, distance in samples:
        if in_visit:
            if best is None or distance < best[0]:
                best = (distance, mile)
            elif distance - best[0] >= recede:
                if best[0] <= corridor:
                    visits.append((best[1], best[0]))
                in_visit, farthest = False, distance
        elif distance > farthest:
            farthest = distance
        elif farthest - distance >= recede:
            in_visit, best = True, (distance, mile)
    if in_visit and best is not None and best[0] <= corridor:
        visits.append((best[1], best[0]))
    return visits
