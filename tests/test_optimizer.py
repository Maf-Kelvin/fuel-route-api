"""Optimizer: worked examples, edge cases and comparison with the oracle."""

import random
import unittest
from decimal import Decimal as D

from routing.services.optimizer import (
    FULL_TANK, TRIP_FUEL, Candidate, Infeasible, optimize, prepare,
)
from routing.services.pricing import summarize
from tests.oracle import cheapest_cost, lower_bound

INSTANCES = 10_000


def station(mile: int, price: str, ident: int = 1) -> Candidate:
    return Candidate(mile, D(price), ident)


def report(stations, distance_miles: int, policy: str):
    """Plan in hundredths with a 500 mile range, 10 MPG and a $3.00 origin."""
    distance = distance_miles * 100
    plan = optimize(prepare(stations, distance), D("3.00"), distance, 50_000, policy)
    return summarize(plan, D("3.00"), distance, D(10))


class WorkedExampleTests(unittest.TestCase):
    def test_documented_960_mile_trip(self):
        stations = [station(48_000, "2.90")]
        trip, full = report(stations, 960, TRIP_FUEL), report(stations, 960, FULL_TANK)
        self.assertEqual((trip.total_cost, trip.total_gallons), (D("283.20"), D("96.000")))
        self.assertEqual((full.total_cost, full.remaining_gallons), (D("283.40"), D("0.000")))

    def test_documented_240_mile_trip(self):
        trip, full = report([], 240, TRIP_FUEL), report([], 240, FULL_TANK)
        self.assertEqual((trip.total_cost, trip.remaining_gallons), (D("72.00"), D("0.000")))
        self.assertEqual((full.total_cost, full.remaining_gallons), (D("150.00"), D("26.000")))

    def test_non_terminating_mpg_creates_no_extra_purchase(self):
        plan = optimize([station(48_000, "2.90")], D("3.00"), 96_000, 50_000)
        summary = summarize(plan, D("3.00"), 96_000, D(7))
        self.assertEqual(len(summary.lines), 2)
        self.assertEqual(summary.remaining_gallons, D("0.000"))

    def test_gap_longer_than_range(self):
        with self.assertRaises(Infeasible) as caught:
            optimize([station(100, "3")], D("3"), 2000, 500)
        self.assertEqual((caught.exception.gap_start, caught.exception.next_mile), (100, 2000))


class PreparationTests(unittest.TestCase):
    def test_position_rules(self):
        raw = [station(0, "1"), station(50, "3", 2), station(50, "2", 3), station(100, "1")]
        self.assertEqual(prepare(raw, 100), [station(50, "2", 3)])

    def test_only_the_departure_visit_of_the_origin_station_is_removed(self):
        raw = [station(5, "2", 7), station(20, "2", 7), station(6, "2", 8)]
        kept = prepare(raw, 100, origin_id=7, origin_radius=25)
        self.assertEqual([c.mile for c in kept], [6, 20])
        self.assertEqual(len(prepare([station(30, "2", 7)], 100, 7, 25)), 1)


class OracleTests(unittest.TestCase):
    """Random small instances, biased towards ties, duplicates and infeasibility."""

    def check(self, policy: str, seed: int) -> None:
        rng = random.Random(seed)
        full = policy == FULL_TANK
        outcomes = set()
        for number in range(INSTANCES):
            capacity, distance = rng.randint(1, 12), rng.randint(1, 40)
            origin = rng.randint(2, 6)
            raw = []
            for _ in range(rng.randint(0, 8)):
                mile = rng.randint(0, distance + 2)
                price = rng.randint(origin, 6) if mile == 0 else rng.randint(1, 6)
                raw.append((mile, price))
            candidates = prepare(
                [Candidate(m, D(p), i) for i, (m, p) in enumerate(raw)], distance
            )
            expected = cheapest_cost(origin, raw, distance, capacity, full)
            self.assertEqual(expected, lower_bound(origin, raw, distance, capacity, full))
            outcomes.add(expected is None)
            with self.subTest(number=number, raw=raw, c=capacity, d=distance, p0=origin):
                if expected is None:
                    with self.assertRaises(Infeasible):
                        optimize(candidates, D(origin), distance, capacity, policy)
                    continue
                plan = optimize(candidates, D(origin), distance, capacity, policy)
                self.assertEqual(self.replay(plan, distance, capacity, full), expected - sum(
                    p.amount * D(origin) for p in plan if p.candidate is None))

        self.assertEqual(outcomes, {True, False})

    def replay(self, plan, distance, capacity, full):
        """Drive the plan, checking the tank; return the en-route cost."""
        fuel, position, cost = 0, 0, D(0)
        for purchase in plan:
            mile = purchase.candidate.mile if purchase.candidate else 0
            fuel -= mile - position
            position = mile
            self.assertGreaterEqual(fuel, 0)
            self.assertGreater(purchase.amount, 0)
            fuel += purchase.amount
            self.assertLessEqual(fuel, capacity)
            if purchase.candidate:
                self.assertLess(mile, distance)
                cost += purchase.amount * purchase.candidate.price
        remaining = fuel - (distance - position)
        self.assertEqual(remaining, max(0, capacity - distance) if full else 0)
        return cost

    def test_trip_fuel_matches_oracle(self):
        self.check(TRIP_FUEL, 1)

    def test_full_tank_matches_oracle(self):
        self.check(FULL_TANK, 2)


if __name__ == "__main__":
    unittest.main()
