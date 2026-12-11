"""Visit splitting and route matching on synthetic geometry near the equator."""

import unittest
from decimal import Decimal

from routing.services.geo import MILES_PER_DEGREE
from routing.services.route_processor import build_route, canonical_distance
from routing.services.station_match import StationPoint, match_stations
from routing.services.visits import split_visits


class EveryBoxIndex:
    """Test double that applies the box test to every station."""

    def __init__(self, stations):
        self.stations = stations

    def query(self, boxes):
        return [
            (b, s)
            for b, (w, south, e, north) in enumerate(boxes)
            for s, p in enumerate(self.stations)
            if w <= p.longitude <= e and south <= p.latitude <= north
        ]


def match(points, *stations):
    """Match stations given as (x, y) miles against a polyline given in miles."""
    coordinates = [(x / MILES_PER_DEGREE, y / MILES_PER_DEGREE) for x, y in points]
    length = sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
                 for a, b in zip(points, points[1:]))
    route = build_route(coordinates, length * 1609.344)
    found = [StationPoint(i, y / MILES_PER_DEGREE, x / MILES_PER_DEGREE, Decimal(3))
             for i, (x, y) in enumerate(stations)]
    return match_stations(route, found, EveryBoxIndex(found))


class VisitTests(unittest.TestCase):
    def test_documented_table(self):
        cases = [
            ([990, 1010, 990], [990]),
            ([800, 1010, 990], [800]),
            ([950, 1100, 900], [900]),
            ([900, 1200, 900], [900, 900]),
            ([990, 1190, 990], [990, 990]),
            ([100, 610, 100], [100, 100]),
            ([1010, 1030, 1010], []),
        ]
        for distances, offsets in cases:
            with self.subTest(distances=distances):
                found = split_visits(enumerate(distances), 1000, 200)
                self.assertEqual([offset for _, offset in found], offsets)


class MatchingTests(unittest.TestCase):
    def assertMiles(self, candidates, expected):
        self.assertEqual(len(candidates), len(expected), candidates)
        for candidate, mile in zip(candidates, expected):
            self.assertAlmostEqual(candidate.mile / 100, mile, delta=0.1)

    def test_out_and_back_keeps_two_close_visits(self):
        self.assertMiles(match([(0, 0), (14, 0), (0, 0)], (8, 1)), [8, 20])

    def test_minimum_inside_one_long_segment(self):
        found = match([(0, 0), (300, 0)], (150, 4))
        self.assertMiles(found, [150])
        self.assertAlmostEqual(found[0].offset / 100, 4, delta=0.05)

    def test_corridor_edge(self):
        self.assertEqual(match([(0, 0), (60, 0)], (30, 10.2)), [])
        wiggle = [(0, 0), (20, 0), (30, -0.2), (40, 0), (60, 0)]
        self.assertEqual(len(match(wiggle, (30, 9.7))), 1)

    def test_leaving_and_returning_gives_two_visits(self):
        path = [(0, 0), (50, 0), (50, 40), (100, 40), (100, 0), (60, 0), (60, 5)]
        self.assertEqual(len(match(path, (55, 2))), 2)

    def test_canonical_distance_rounds_half_up(self):
        self.assertEqual(canonical_distance(1609.344 * 240.005), 24001)


if __name__ == "__main__":
    unittest.main()
