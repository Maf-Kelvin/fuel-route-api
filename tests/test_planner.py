"""Locations and the whole planning flow with fakes; no database or network."""

import unittest
from decimal import Decimal

from routing.services.geo import MILES_PER_DEGREE
from routing.services.geocoding import Gazetteer
from routing.services.locations import Boundary, LocationError, LocationResolver
from routing.services.osrm import RoutingResult, RoutingUnavailable
from routing.services.planner import (
    CacheService, Config, Planner, PlanningError, Reference, StationRecord,
)
from scripts.fetch_boundary import polygons_from_kml
from tests.test_matching import EveryBoxIndex

SQUARE = [[[[-125, 24], [-66, 24], [-66, 50], [-125, 50], [-125, 24]]]]
START, FINISH = "35,-100", "35,-83"


class MemoryCache(dict):
    broken = False

    def get(self, key):
        if self.broken:
            raise ConnectionError
        return super().get(key)

    def set(self, key, value, ttl):
        if self.broken:
            raise ConnectionError
        self[key] = value


class StraightRouter:
    """960 miles due east, whatever the endpoints."""

    calls = 0

    def route(self, start, finish):
        self.calls += 1
        lat, lon = start
        return RoutingResult([[lon, lat], [finish[1], lat]], 960 * 1609.344, 52200)


def station(ident, longitude, price):
    return StationRecord(ident, f"Stop {ident}", "Road", "Town", "TX", 35.0, longitude,
                         Decimal(price))


def build(stations, router=None, **config):
    resolver = LocationResolver(Gazetteer(), Boundary(SQUARE))
    reference = Reference("v1" * 20, stations, EveryBoxIndex(stations), resolver)
    data = type("Data", (), {"current": lambda self: reference})()
    cache = MemoryCache()
    router = router or StraightRouter()
    return Planner(data, router, CacheService(cache), Config(**config)), router, cache


def run(planner, start=START, finish=FINISH, max_range=500, mpg=10):
    return planner.plan(start, finish, Decimal(max_range), Decimal(mpg))


# The route is 17 degrees of longitude, scaled to 960 miles; mile 480 is halfway.
STATIONS = [station(1, -100.0, "3.00"), station(2, -91.5, "2.90")]


class PlanTests(unittest.TestCase):
    def test_documented_example_end_to_end(self):
        planner, router, _ = build(STATIONS)
        body, status, _ = run(planner)
        self.assertEqual(status, "miss")
        self.assertEqual(body["summary"]["total_fuel_cost"], "283.20")
        self.assertEqual(body["summary"]["purchase_count"], 2)
        self.assertEqual(body["origin_purchase"]["station"]["opis_id"], 1)
        self.assertAlmostEqual(body["fuel_stops"][0]["route_mile"], 480, delta=0.5)

    def test_full_tank(self):
        body, _, _ = run(build(STATIONS, policy="FULL_TANK")[0])
        self.assertEqual(body["summary"]["total_fuel_cost"], "283.40")

    def test_cache_hit_and_vehicle_change(self):
        planner, router, _ = build(STATIONS)
        run(planner)
        self.assertEqual(run(planner)[1], "hit")
        self.assertEqual(run(planner, mpg=20)[1], "miss")
        self.assertEqual(router.calls, 1)  # the route itself is reused

    def test_errors(self):
        planner = build(STATIONS)[0]
        cases = [
            (dict(finish=START), "VALIDATION_ERROR"),
            (dict(finish="12 Main St, Dallas, TX"), "VALIDATION_ERROR"),
            (dict(finish="Juneau, AK"), "UNSUPPORTED_REGION"),
            (dict(finish="55,-100"), "UNSUPPORTED_REGION"),
            (dict(max_range=300), "NO_FEASIBLE_FUEL_PLAN"),
        ]
        for arguments, code in cases:
            with self.subTest(arguments=arguments), self.assertRaises(PlanningError) as caught:
                run(planner, **arguments)
            self.assertEqual(caught.exception.code, code)

    def test_no_station_near_start(self):
        with self.assertRaises(PlanningError) as caught:
            run(build([station(2, -91.5, "2.90")])[0])
        self.assertEqual(caught.exception.code, "NO_ORIGIN_FUEL_PRICE")

    def test_unstorable_plan_is_not_returned(self):
        planner, _, cache = build(STATIONS)
        cache.broken = True
        with self.assertRaises(PlanningError) as caught:
            run(planner)
        self.assertEqual((caught.exception.code, caught.exception.status),
                         ("CACHE_UNAVAILABLE", 503))

    def test_provider_failure_keeps_retry_after(self):
        class Down:
            def route(self, *points):
                raise RoutingUnavailable("down", 7)

        with self.assertRaises(PlanningError) as caught:
            run(build(STATIONS, router=Down())[0])
        self.assertEqual((caught.exception.status, caught.exception.retry_after), (503, 7))


class LocationTests(unittest.TestCase):
    def test_holes_are_outside(self):
        outer = [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]
        hole = [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]]
        boundary = Boundary([[outer, hole]])
        self.assertTrue(boundary.contains(2, 2))
        self.assertFalse(boundary.contains(5, 5))
        self.assertFalse(boundary.contains(20, 2))

    def test_coordinates_need_the_boundary(self):
        with self.assertRaises(LocationError) as caught:
            LocationResolver(Gazetteer(), None).resolve("35,-100")
        self.assertEqual(caught.exception.code, "STATION_DATA_UNAVAILABLE")

    def test_kml_parsing(self):
        kml = (b'<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><Polygon>'
               b"<outerBoundaryIs><LinearRing><coordinates>0,0,0 1,0,0 1,1,0 0,0,0"
               b"</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></kml>")
        self.assertEqual(polygons_from_kml(kml), [[[[0, 0], [1, 0], [1, 1], [0, 0]]]])


if __name__ == "__main__":
    unittest.main()
