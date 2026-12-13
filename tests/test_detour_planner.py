"""Detour evaluation and detour-aware planning with a fake road network. No network."""

import unittest
from decimal import Decimal

import pytest

from routing.services import detour as dt
from routing.services.geo import haversine_miles
from routing.services.optimizer import Candidate
from routing.services.osrm import (
    RoutingResult, RoutingTimeout, RoutingUnavailable,
)
from routing.services.planner import PlanningError
from routing.services.route_processor import build_route
from tests.test_planner import StraightRouter, build, run, station

M = 1609.344
ROUTE = build_route([[-100.0, 35.0], [-83.0, 35.0]], 960 * M)


def on_route(p):  # the fake's main route is the line lat = 35
    return abs(p[0] - 35.0) < 1e-9


def mile_of(p):
    return (p[1] + 100.0) / 17.0 * 960


class RoadRouter(StraightRouter):
    """Fake provider with a road network: off-route points cost extra, optionally asymmetric.

    `access(p, q)` returns road miles; the default is great-circle distance times
    `out` when heading to an off-route point and `back` when leaving one.
    """

    def __init__(self, out=1.0, back=1.0, access=None, none_for=(), fail=None, via_fail=None):
        self.out, self.back, self.custom, self.none_for = out, back, access, set(none_for)
        self.fail, self.via_fail = fail, via_fail
        self.tables, self.vias, self.table_sizes = 0, 0, []

    def miles(self, p, q):
        if self.custom:
            return self.custom(p, q)
        d = haversine_miles((p[1], p[0]), (q[1], q[0]))
        if not on_route(q):
            return d * self.out
        return d * (self.back if not on_route(p) else 1.0)

    def table(self, points, sources, destinations):
        if self.fail:
            raise self.fail
        self.tables += 1
        self.table_sizes.append(len(points))
        rows = []
        for s in sources:
            rows.append([None if (round(points[s][0], 5), round(points[s][1], 5)) in self.none_for
                         or (round(points[d][0], 5), round(points[d][1], 5)) in self.none_for
                         else self.miles(points[s], points[d]) * M for d in destinations])
        return rows

    def route_via(self, points):
        if self.via_fail:
            raise self.via_fail
        self.vias += 1
        metres = sum(self.miles(a, b) for a, b in zip(points, points[1:])) * M
        return RoutingResult([[lon, lat] for lat, lon in points], metres, 60000)


def off(ident, longitude, price, north=0.1):
    """A station `north` degrees (about 7 miles at 0.1) off the route."""
    record = station(ident, longitude, price)
    return type(record)(**{**record.__dict__, "latitude": 35.0 + north})


def detour_plan(stations, router=None, max_range=500, **config):
    router = router or RoadRouter()
    planner, router, cache = build(stations, router, detour_enabled=True, **config)
    return run(planner, max_range=max_range), router, cache, planner


# ---- evaluate(): anchors, batching and limits -------------------------------------------

def candidate(ident, mile, price="3.00"):
    return Candidate(mile * 100, Decimal(price), ident)


def coords(sid):
    return 35.1, -100 + sid * 0.5


def square_fetch(distance_fn, calls):
    def fetch(points, sources, destinations):
        calls.append(len(points))
        return [[distance_fn(points[s], points[d], s, d) for d in destinations] for s in sources]
    return fetch


def test_one_table_call_serves_many_stations():
    calls = []
    visits = [candidate(i, 50 * i) for i in range(1, 11)]
    fn = lambda p, q, s, d: 1609.344 * (3 if s != d else 0)  # noqa: E731
    nodes, report = dt.evaluate(ROUTE, visits, coords, dt.DetourSettings(), square_fetch(fn, calls))
    assert calls == [report.batches[0]] and report.table_calls == 1 and len(nodes) == 10


def test_asymmetric_roads_keep_outbound_and_return_separate():
    visits = [candidate(1, 100)]
    def fn(p, q, s, d):  # point 0 is the only anchor, point 1 is the station
        return round(1609.344 * (4.0 if (s, d) == (0, 1) else 9.0 if (s, d) == (1, 0) else 0.0), 3)
    settings = dt.DetourSettings(anchor_offsets_miles=(0.0,))
    (node,), _ = dt.evaluate(ROUTE, visits, coords, settings, square_fetch(fn, []))
    assert (node.a, node.b) == (400, 900) and node.extra == 1300


def test_best_exit_is_not_assumed_to_be_the_nearest_route_point():
    visits = [candidate(1, 100)]
    miles = dt.anchor_miles(10000, (-2.0, 0.0, 2.0), ROUTE.distance)
    assert miles == [9800, 10000, 10200]
    def fn(p, q, s, d):  # anchors 0..2, station is index 3: the early anchor is the exit ramp
        if s == d:
            return 0.0
        if d == 3:
            return round(1609.344 * {0: 1.0, 1: 8.0, 2: 9.0}[s], 3)
        if s == 3:
            return round(1609.344 * {0: 9.0, 1: 8.0, 2: 1.0}[d], 3)
        return 0.0
    (node,), _ = dt.evaluate(ROUTE, visits, coords, dt.DetourSettings(), square_fetch(fn, []))
    assert (node.e, node.r) == (9800, 10200) and node.a == 100
    # 1 + 1 road miles cannot beat the 4 route miles they replace, so b is raised to 3 and
    # the extra distance is exactly 0, never negative
    assert node.extra == 0
    # whereas the nearest route point (anchor 1) would have cost 8 + 8 extra miles
    assert 800 + 800 > node.a + node.b


def test_detour_shorter_than_the_route_is_clamped_to_zero_extra():
    settings = dt.DetourSettings(anchor_offsets_miles=(-2.0, 2.0))
    fn = lambda p, q, s, d: 1609.344 * 0.1  # noqa: E731  (impossibly short)
    (node,), _ = dt.evaluate(ROUTE, [candidate(1, 100)], coords, settings, square_fetch(fn, []))
    assert node.extra == 0 and node.e <= node.r


def test_unreachable_and_over_limit_stations_produce_no_node():
    visits = [candidate(1, 100), candidate(2, 200), candidate(3, 300)]
    def fn(p, q, s, d):
        return None if (s == 99) else 1609.344 * 2
    base = dt.DetourSettings(anchor_offsets_miles=(0.0,), max_extra_miles=5)
    far = lambda p, q, s, d: 1609.344 * 40  # noqa: E731
    nodes, report = dt.evaluate(ROUTE, visits, coords, base, square_fetch(far, []))
    assert nodes == [] and report.over_detour_limit == 3
    none = lambda p, q, s, d: None  # noqa: E731
    nodes, report = dt.evaluate(ROUTE, visits, coords, base, square_fetch(none, []))
    assert nodes == [] and report.unreachable == 3


def test_table_batches_respect_coordinate_and_call_limits():
    visits = [candidate(i, 40 * i, price=f"{3 + i / 100:.2f}") for i in range(1, 21)]
    calls = []
    settings = dt.DetourSettings(max_candidates=20, max_coordinates=12, max_table_calls=2)
    fn = lambda p, q, s, d: 1609.344 * 2  # noqa: E731
    nodes, report = dt.evaluate(ROUTE, visits, coords, settings, square_fetch(fn, calls))
    assert len(calls) <= 2 and max(calls) <= 12
    assert report.dropped_for_call_limit > 0
    kept = {n.station_id for n in nodes}
    dropped = {v.station_id for v in visits} - kept
    assert min(v.price for v in visits if v.station_id in dropped) >= max(
        v.price for v in visits if v.station_id in kept) - Decimal("0.2")  # dearest go first


def test_shortlist_is_capped_and_spread_along_the_route():
    visits = [candidate(i, i * 10, price=f"{2 + (i % 7) / 10:.2f}") for i in range(1, 90)]
    chosen = dt.shortlist(visits, ROUTE.distance, 10)
    assert len(chosen) <= 10
    assert chosen == sorted(chosen, key=lambda c: (c.mile, c.price, c.offset, c.station_id))
    assert dt.shortlist(visits[:5], ROUTE.distance, 10) == visits[:5]


def test_road_distance_is_rounded_up_never_down():
    assert dt.hundredths_ceiling(1609.344) == 100 and dt.hundredths_ceiling(1609.345) == 101


def test_prepare_visits_keeps_same_mile_visits_and_drops_origin_departure():
    cs = [Candidate(0, Decimal(3), 1), Candidate(500, Decimal(3), 2), Candidate(500, Decimal(2), 3),
          Candidate(96000, Decimal(3), 4), Candidate(400, Decimal(3), 9)]
    kept = dt.prepare_visits(cs, 96000, origin_id=1, origin_radius=2500)
    assert [c.station_id for c in kept] == [9, 3, 2]


def test_point_at_mile_interpolates_along_the_route():
    lat, lon = dt.point_at_mile(ROUTE, 48000)
    assert lat == pytest.approx(35.0) and lon == pytest.approx(-91.5, abs=0.01)
    assert dt.point_at_mile(ROUTE, 0)[1] == pytest.approx(-100.0)
    assert dt.point_at_mile(ROUTE, ROUTE.distance)[1] == pytest.approx(-83.0)


def test_settings_must_fit_one_station_and_its_anchors():
    with pytest.raises(ValueError):
        dt.DetourSettings(anchor_offsets_miles=tuple(range(10)), max_coordinates=5)


# ---- planning with detours -------------------------------------------------------------

ON = [station(1, -100.0, "3.00"), station(2, -91.5, "2.90")]


class DetourPlanTests(unittest.TestCase):
    def test_on_route_stations_reproduce_the_fixed_route_answer_in_three_calls(self):
        (body, status, timings), router, _, _ = detour_plan(ON)
        self.assertEqual(body["summary"]["total_fuel_cost"], "283.20")
        self.assertEqual(body["metadata"]["routing_calls"],
                         {"route": 1, "table": 1, "via": 1, "total": 3})
        self.assertEqual((router.calls, router.tables, router.vias), (1, 1, 1))
        self.assertEqual(body["journey"]["detour_miles"], 0.0)
        self.assertEqual(body["journey"]["total_driving_miles"], 960.0)
        self.assertEqual(body["metadata"]["detour"]["table_calls"], 1)

    def test_a_detour_adds_distance_fuel_and_cost(self):
        stations = [station(1, -100.0, "3.00"), off(2, -91.5, "2.90")]
        (body, _, _), _, _, _ = detour_plan(stations)
        stop = body["fuel_stops"][0]
        extra = stop["detour"]["extra_miles"]
        self.assertGreater(extra, 10)  # about 6.9 miles each way
        self.assertAlmostEqual(body["journey"]["total_driving_miles"], 960 + extra, places=2)
        self.assertEqual(body["journey"]["detour_miles"], extra)
        legs = body["journey"]["legs"]
        self.assertEqual(stop["detour"]["leg_miles"], legs[0]["miles"])
        self.assertAlmostEqual(legs[0]["miles"] + legs[1]["miles"],
                               body["journey"]["total_driving_miles"], places=2)
        s = body["summary"]
        burned = (Decimal(s["total_gallons_purchased"]) - Decimal(s["fuel_remaining_gallons"])) * 10
        self.assertAlmostEqual(float(burned), body["journey"]["total_driving_miles"], delta=0.05)
        lines = [body["origin_purchase"]] + body["fuel_stops"]
        self.assertEqual(sum(Decimal(line["cost"]) for line in lines),
                         Decimal(s["total_fuel_cost"]))
        self.assertGreater(Decimal(stop["detour"]["extra_gallons"]), 0)
        self.assertGreater(Decimal(stop["detour"]["extra_fuel_cost"]), 0)

    def test_outbound_and_return_distances_are_reported_separately(self):
        stations = [station(1, -100.0, "3.00"), off(2, -91.5, "2.90")]
        (body, _, _), _, _, _ = detour_plan(stations, RoadRouter(out=1.0, back=2.0),
                                         detour_max_extra_miles=40)
        d = body["fuel_stops"][0]["detour"]
        self.assertAlmostEqual(d["return_miles"], 2 * d["access_miles"], delta=0.2)

    def test_a_cheap_station_with_a_big_detour_loses_to_a_dearer_one_on_the_route(self):
        near = [station(1, -100.0, "3.00"), off(2, -91.5, "2.40", 0.1), station(3, -91.4, "2.95")]
        (cheap, _, _), _, _, _ = detour_plan(near, RoadRouter(out=1.0, back=1.0))
        self.assertEqual(cheap["fuel_stops"][0]["station"]["opis_id"], 2)
        (dear, _, _), _, _, _ = detour_plan(near, RoadRouter(out=40.0, back=40.0),
                                            detour_max_extra_miles=1000)
        self.assertEqual(dear["fuel_stops"][0]["station"]["opis_id"], 3)

    def test_stops_come_in_driving_order_and_every_leg_is_within_range(self):
        stations = [station(1, -100.0, "3.00")] + [
            off(i, -100 + 2.5 * i, f"{3 - i / 100:.2f}", 0.05) for i in range(2, 7)]
        (body, _, _), _, _, _ = detour_plan(stations, max_range=300)
        miles = [s["route_mile"] for s in body["fuel_stops"]]
        self.assertEqual(miles, sorted(miles))
        legs = [leg["miles"] for leg in body["journey"]["legs"]]
        self.assertTrue(all(leg <= 300 for leg in legs), legs)
        self.assertAlmostEqual(sum(legs), body["journey"]["total_driving_miles"], places=2)

    def test_a_detour_can_make_a_feasible_journey_infeasible(self):
        gap = [station(1, -100.0, "3.00"), station(2, -91.5, "2.90")]
        detour_plan(gap, max_range=500)  # feasible on the route
        far = [station(1, -100.0, "3.00"), off(2, -91.5, "2.90", 0.12)]  # 8 miles off the route
        with self.assertRaises(PlanningError) as caught:  # 80x road factor: ~660 miles each way
            detour_plan(far, RoadRouter(out=80.0, back=80.0), max_range=500,
                        detour_max_extra_miles=5000)
        self.assertEqual(caught.exception.code, "NO_FEASIBLE_FUEL_PLAN")
        self.assertEqual(caught.exception.details["detour_candidates_evaluated"], 1)

    def test_station_beyond_the_detour_limit_is_ignored(self):
        stations = [station(1, -100.0, "3.00"), off(2, -91.5, "2.90"), station(3, -91.8, "3.20")]
        (body, _, _), _, _, _ = detour_plan(stations, detour_max_extra_miles=5)
        self.assertEqual(body["fuel_stops"][0]["station"]["opis_id"], 3)
        self.assertEqual(body["metadata"]["detour"]["over_detour_limit"], 1)

    def test_station_with_no_road_access_is_ignored(self):
        stations = [station(1, -100.0, "3.00"), off(2, -91.5, "2.90"), station(3, -91.8, "3.20")]
        router = RoadRouter(none_for={(35.1, -91.5)})
        (body, _, _), _, _, _ = detour_plan(stations, router)
        self.assertEqual(body["fuel_stops"][0]["station"]["opis_id"], 3)
        self.assertEqual(body["metadata"]["detour"]["unreachable"], 1)

    def test_calls_are_bounded_whatever_the_station_count(self):
        stations = [station(1, -100.0, "3.00")] + [
            off(i, -100 + 0.16 * i, f"{3 + (i % 9) / 50:.2f}", 0.02) for i in range(2, 200)]
        (body, _, _), router, _, _ = detour_plan(stations, detour_max_candidates=20)
        calls = body["metadata"]["routing_calls"]
        self.assertLessEqual(calls["table"], 3)
        self.assertLessEqual(calls["total"], 5)
        self.assertLessEqual(body["metadata"]["detour"]["shortlisted"], 20)
        self.assertEqual(router.tables, calls["table"])

    def test_candidate_limit_that_needs_more_calls_is_capped_and_disclosed(self):
        stations = [station(1, -100.0, "3.00")] + [
            off(i, -100 + 0.16 * i, f"{3 + (i % 9) / 50:.2f}", 0.02) for i in range(2, 100)]
        (body, _, _), router, _, _ = detour_plan(
            stations, detour_max_candidates=60, detour_max_table_calls=1, table_max_coordinates=30)
        self.assertEqual(router.tables, 1)
        self.assertGreater(body["metadata"]["detour"]["dropped_for_call_limit"], 0)

    def test_cached_plan_makes_no_provider_calls(self):
        (_, _, _), router, _, planner = detour_plan(ON)
        before = (router.calls, router.tables, router.vias)
        body, status, _ = run(planner)
        self.assertEqual(status, "hit")
        self.assertEqual((router.calls, router.tables, router.vias), before)

    def test_changing_the_vehicle_reuses_cached_route_and_table_results(self):
        stations = [station(1, -100.0, "3.00"), off(2, -91.5, "2.90")]
        (_, _, _), router, _, planner = detour_plan(stations, max_range=500)
        body, status, _ = run(planner, max_range=495)
        self.assertEqual(status, "miss")
        self.assertEqual((router.calls, router.tables), (1, 1))
        self.assertEqual(router.vias, 2)

    def test_provider_failures_become_structured_errors_and_nothing_is_cached(self):
        for failure, code in ((RoutingUnavailable("down"), "ROUTING_UNAVAILABLE"),
                              (RoutingTimeout("slow"), "ROUTING_TIMEOUT")):
            planner, _, cache = build(ON, RoadRouter(fail=failure), detour_enabled=True)
            with self.assertRaises(PlanningError) as caught:
                run(planner)
            self.assertEqual(caught.exception.code, code)
            self.assertFalse([k for k in cache if k.startswith(("plan:", "map:"))])

    def test_failed_journey_geometry_degrades_with_a_short_cache_lifetime(self):
        planner, router, cache = build(
            ON, RoadRouter(via_fail=RoutingUnavailable("x")), detour_enabled=True, degraded_ttl=7)
        ttls = []
        original = cache.set
        cache.set = lambda k, v, ttl: (ttls.append((k.split(":")[0], ttl)), original(k, v, ttl))[1]
        body, _, _ = run(planner)
        self.assertTrue(body["metadata"]["degraded"])
        self.assertEqual(body["journey"]["geometry_source"], "unavailable")
        self.assertIsNone(body["journey"]["geometry"])
        self.assertIn(("plan", 7), ttls)
        self.assertEqual(body["summary"]["total_fuel_cost"], "283.20")  # the plan itself is intact

    def test_two_stations_at_one_exit_are_both_considered(self):
        a, b = off(2, -91.5, "2.90"), off(3, -91.5, "2.95")
        (body, _, _), _, _, _ = detour_plan([station(1, -100.0, "3.00"), a, b])
        self.assertEqual(body["metadata"]["detour"]["evaluated"], 2)

    def test_response_states_the_optimality_scope_and_no_longer_says_detours_are_excluded(self):
        (body, _, _), _, _, _ = detour_plan(ON)
        self.assertNotIn("detours excluded", body["metadata"]["approximations"])
        self.assertIn("evaluated stations", body["metadata"]["optimality"])

    def test_detour_mode_changes_the_cache_key(self):
        legacy, _, cache = build(ON)
        run(legacy)
        keys_legacy = {k for k in cache if k.startswith("plan:")}
        modern, _, cache2 = build(ON, RoadRouter(), detour_enabled=True)
        run(modern)
        self.assertFalse(keys_legacy & {k for k in cache2 if k.startswith("plan:")})
