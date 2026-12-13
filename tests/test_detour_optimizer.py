"""Detour-aware optimizer against an independent brute-force oracle. No database."""

import itertools
import random
from decimal import Decimal

import pytest

from routing.services import detour_optimizer as mod
from routing.services.detour_optimizer import (
    PRICE_SCALE, DetourPlan, Node, optimize_detour,
)
from routing.services.optimizer import (
    FULL_TANK, TRIP_FUEL, Candidate, Infeasible, optimize, prepare,
)

D = Decimal


def node(ident, price, e, r=None, a=0, b=0):
    r = e if r is None else r
    return Node(ident, D(price), e, r, a, max(b, (r - e) - a))  # never shorter than the route


# ---- the oracle: no shared code, no rules, no pruning ---------------------------------

def oracle(nodes, p0, dist, cap, policy):
    """Exhaustive: every ordered subset, then every integer purchase schedule."""
    best = None
    for size in range(len(nodes) + 1):
        for path in itertools.permutations(nodes, size):
            legs, prev_r, prev_b, ok = [], 0, 0, True
            for n in path:
                if prev_r > n.e:
                    ok = False
                    break
                legs.append(prev_b + (n.e - prev_r) + n.a)
                prev_r, prev_b = n.r, n.b
            if not ok:
                continue
            legs.append(prev_b + (dist - prev_r))
            if max(legs) > cap:
                continue
            cost = _cheapest_schedule([D(p0)] + [n.price for n in path], legs, cap, policy)
            if cost is not None and (best is None or cost < best):
                best = cost
    return best


def _cheapest_schedule(prices, legs, cap, policy):
    states = {0: D(0)}  # fuel on arrival -> cheapest cost
    for price, leg in zip(prices, legs):
        nxt = {}
        for fuel, cost in states.items():
            forced = policy == FULL_TANK and price is prices[0]
            options = [cap - fuel] if forced else range(cap - fuel + 1)
            for buy in options:
                after = fuel + buy
                if after >= leg:
                    key, total = after - leg, cost + price * buy
                    if key not in nxt or total < nxt[key]:
                        nxt[key] = total
        states = nxt
    return min(states.values()) if states else None


def check_plan(plan: DetourPlan, nodes, p0, dist, cap, policy):
    """Replay a plan independently: fuel stays within [0, cap] and the cost adds up."""
    fuel, cost, odo = 0, D(0), 0
    purchases = [(D(p0), plan.origin_buy)] + [(s.node.price, s.buy) for s in plan.stops]
    legs = [s.leg for s in plan.stops] + [plan.final_leg]
    for (price, buy), leg in zip(purchases, legs):
        assert 0 <= buy and fuel + buy <= cap
        fuel, cost, odo = fuel + buy, cost + price * buy, odo + leg
        fuel -= leg
        assert fuel >= 0
    assert (fuel, odo) == (plan.end_fuel, plan.total_distance)
    assert cost * PRICE_SCALE == plan.cost_units
    if policy == FULL_TANK:
        assert plan.origin_buy == cap
    prev_r = 0
    for s in plan.stops:  # ordering and route continuity
        assert prev_r <= s.node.e
        prev_r = s.node.r


def random_case(rng):
    dist, cap = rng.randint(8, 36), rng.randint(6, 18)
    nodes = []
    for ident in range(rng.randint(0, 6)):
        e = rng.randint(1, dist - 1)
        r = rng.randint(e, min(dist, e + rng.randint(0, 5)))
        nodes.append(node(ident, rng.randint(1, 6), e, r, rng.randint(0, 5), rng.randint(0, 5)))
    return nodes, D(rng.randint(1, 6)), dist, cap, rng.choice([TRIP_FUEL, FULL_TANK])


def agree(case):
    nodes, p0, dist, cap, policy = case
    expected = oracle(nodes, p0, dist, cap, policy)
    try:
        plan = optimize_detour(nodes, p0, dist, cap, policy)
    except Infeasible:
        return expected is None
    if expected is None or plan.cost_units != expected * PRICE_SCALE:
        return False
    check_plan(plan, nodes, p0, dist, cap, policy)
    return True


SEEDS = range(400)


@pytest.mark.parametrize("seed", SEEDS)
def test_matches_the_oracle_on_random_cases(seed):
    case = random_case(random.Random(seed))
    assert agree(case), case


def test_oracle_covers_feasible_and_infeasible_cases():
    outcomes = {oracle(*random_case(random.Random(s))) is None for s in SEEDS}
    assert outcomes == {True, False}


# ---- mutation tests: deliberately broken optimizers must be caught -----------------------

def caught(monkeypatch, name, replacement):
    monkeypatch.setattr(mod, name, replacement)
    return any(not agree(random_case(random.Random(s))) for s in SEEDS)


def test_always_buying_just_enough_is_caught(monkeypatch):
    assert caught(monkeypatch, "departure_fuel",
                  lambda ph, pn, f, leg, cap, full: cap if full else max(f, leg))


def test_always_filling_up_is_caught(monkeypatch):
    assert caught(monkeypatch, "departure_fuel", lambda ph, pn, f, leg, cap, full: cap)


def test_inverted_price_comparison_is_caught(monkeypatch):
    assert caught(monkeypatch, "departure_fuel",
                  lambda ph, pn, f, leg, cap, full: cap if full else (
                      max(f, leg) if pn > ph else cap))


def test_dominance_that_ignores_fuel_is_caught(monkeypatch):
    assert caught(monkeypatch, "dominated", lambda cand, keeper, price: keeper[0] <= cand[0])


def test_pruning_is_only_an_optimisation(monkeypatch):
    monkeypatch.setattr(mod, "dominated", lambda cand, keeper, price: cand == keeper)
    assert all(agree(random_case(random.Random(s))) for s in SEEDS)


# ---- named scenarios -----------------------------------------------------------------

def test_no_station_needed_for_a_short_trip():
    plan = optimize_detour([], D("3.00"), 1000, 5000)
    assert (plan.origin_buy, plan.stops, plan.total_distance, plan.end_fuel) == (1000, (), 1000, 0)


def test_full_tank_policy_leaves_fuel_at_the_destination():
    plan = optimize_detour([], D("3.00"), 1000, 5000, FULL_TANK)
    assert (plan.origin_buy, plan.end_fuel) == (5000, 4000)


def test_infeasible_gap_is_reported():
    with pytest.raises(Infeasible) as caught_:
        optimize_detour([node(1, "3", 400)], D("3"), 2000, 500)
    assert (caught_.value.gap_start, caught_.value.next_mile) == (400, 2000)


def test_detour_is_included_in_distance_and_fuel():
    # 500 range; station at mile 300 costs 40 + 60 road miles to use, rejoining at 320
    n = Node(1, D("2.00"), 300, 320, 40, 60)
    plan = optimize_detour([n], D("3.00"), 700, 500)
    assert [s.node.station_id for s in plan.stops] == [1]
    assert plan.total_distance == 700 + n.extra == 700 + 80
    assert plan.origin_buy + sum(s.buy for s in plan.stops) - plan.end_fuel == plan.total_distance
    assert plan.stops[0].leg == 300 + 40 and plan.final_leg == 60 + (700 - 320)


def test_a_huge_detour_makes_a_cheap_station_not_worth_it():
    far = Node(1, D("1.00"), 300, 300, 3000, 3000)  # 30 miles each way, in hundredths
    on_route = node(2, "3.05", 300)
    plan = optimize_detour([far, on_route], D("3.00"), 700, 500)
    assert [s.node.station_id for s in plan.stops] == [2]


def test_detour_can_change_the_cheapest_stop():
    cheap_far = Node(1, D("2.00"), 200, 200, 1200, 1200)  # 24 range-miles round trip
    dear_near = node(2, "2.10", 200)
    short = optimize_detour([cheap_far, dear_near], D("9"), 450, 300)
    long_ = optimize_detour([Node(1, D("2.00"), 200, 200, 0, 0), dear_near], D("9"), 450, 300)
    assert [s.node.station_id for s in short.stops] != [s.node.station_id for s in long_.stops] or \
        short.cost_units != long_.cost_units


def test_detour_that_breaks_feasibility_is_rejected():
    # feasible on the route (legs 300 and 400 within 450); not with 150 each way
    with pytest.raises(Infeasible):
        optimize_detour([Node(1, D("2"), 300, 300, 150, 150)], D("3"), 700, 450)
    assert optimize_detour([node(1, "2", 300)], D("3"), 700, 450)
    assert optimize_detour([Node(1, D("2"), 300, 300, 50, 50)], D("3"), 700, 450)


def test_leaving_before_the_previous_rejoin_is_not_allowed():
    first = Node(1, D("2"), 100, 300, 10, 210)  # rejoins at mile 300
    second = node(2, "1", 200)  # would have to be left before that
    plan = optimize_detour([first, second], D("3"), 600, 450)
    assert second.station_id not in [s.node.station_id for s in plan.stops] or \
        plan.stops[0].node.station_id == 2


def test_same_station_visited_twice_is_two_nodes():
    a1, a2 = node(7, "1.00", 100), node(7, "1.00", 400)
    plan = optimize_detour([a1, a2], D("3"), 800, 400)
    assert [s.node.station_id for s in plan.stops] == [7, 7]
    assert [s.node.e for s in plan.stops] == [100, 400]


def test_equal_prices_and_equal_positions_are_deterministic():
    nodes = [node(i, "2.00", 300) for i in range(4)]
    plans = {optimize_detour(list(reversed(nodes)), D("3"), 700, 400).stops[0].node.station_id
             for _ in range(3)}
    assert len(plans) == 1
    assert optimize_detour(nodes, D("3"), 700, 400).cost_units == \
        optimize_detour(list(reversed(nodes)), D("3"), 700, 400).cost_units


def test_decimal_prices_stay_exact():
    plan = optimize_detour([node(1, "2.12345678", 300)], D("3.00000001"), 700, 500)
    assert plan.cost_units == sum(
        (s.node.price if s else D("3.00000001")) * PRICE_SCALE * buy
        for s, buy in [(None, plan.origin_buy)] + [(s, s.buy) for s in plan.stops])


def test_invalid_nodes_are_refused():
    for bad in (Node(1, D("2"), 300, 200, 1, 1),  # rejoins before it leaves
                Node(1, D("0"), 1, 1, 0, 0),  # no price
                Node(1, D("2"), 100, 200, 1, 1)):  # detour shorter than the route
        with pytest.raises(ValueError):
            optimize_detour([bad], D("3"), 700, 500)
    with pytest.raises(ValueError):
        optimize_detour([], D("3"), 700, 500, "NOPE")


@pytest.mark.parametrize("seed", range(150))
def test_with_no_detours_it_equals_the_proven_fixed_route_optimizer(seed):
    rng = random.Random(1000 + seed)
    dist, cap = rng.randint(2000, 9000), rng.randint(800, 3000)
    miles = rng.sample(range(1, dist), rng.randint(0, 12))
    prices = {m: D(rng.randint(250, 450)) / 100 for m in miles}
    p0, policy = D(rng.randint(250, 450)) / 100, rng.choice([TRIP_FUEL, FULL_TANK])
    cands = prepare([Candidate(m, prices[m], i) for i, m in enumerate(miles)], dist)
    try:
        old = optimize(cands, p0, dist, cap, policy)
        old_cost = sum((p.candidate.price if p.candidate else p0) * p.amount for p in old)
    except Infeasible:
        old_cost = None
    nodes = [Node(i, prices[m], m, m, 0, 0) for i, m in enumerate(miles)]
    try:
        plan = optimize_detour(nodes, p0, dist, cap, policy)
        new_cost = D(plan.cost_units) / PRICE_SCALE
    except Infeasible:
        new_cost = None
    assert new_cost == old_cost


def test_realistic_candidate_count_is_fast():
    import time
    rng = random.Random(5)
    nodes = [node(i, str(rng.randint(250, 450) / 100), rng.randint(1, 249_999),
                  None, rng.randint(0, 800), rng.randint(0, 800)) for i in range(60)]
    nodes = [Node(n.station_id, n.price, n.e, min(n.e + 300, 250_000), n.a, max(n.b, 300 - n.a))
             for n in nodes]
    started = time.perf_counter()
    try:
        optimize_detour(nodes, D("3.5"), 250_000, 50_000)
    except Infeasible:
        pass
    assert time.perf_counter() - started < 5


# ---- same-point groups: stations sharing an identical exit/rejoin point ------------------

def clustered_case(rng):
    """Few distinct route points, so many stations share one (e == r)."""
    dist, cap = rng.randint(12, 30), rng.randint(8, 16)
    points = sorted(rng.sample(range(2, dist - 1), rng.randint(1, 3)))
    nodes = []
    for ident in range(rng.randint(2, 6)):
        e = rng.choice(points)
        nodes.append(node(ident, rng.randint(1, 6), e, e, rng.randint(0, 4), rng.randint(0, 4)))
    return nodes, D(rng.randint(1, 6)), dist, cap, rng.choice([TRIP_FUEL, FULL_TANK])


@pytest.mark.parametrize("seed", range(600))
def test_clustered_same_point_stations_match_the_oracle(seed):
    case = clustered_case(random.Random(seed))
    assert agree(case), case


@pytest.mark.parametrize("seed", [14028, 15957])
def test_regression_either_order_at_one_point(seed):
    """Found by a 6,000-case sweep: stations at one point can be visited in either order."""
    assert agree(random_case(random.Random(seed)))


def test_visiting_two_stations_at_one_exit_can_be_optimal():
    # Seed 14028 distilled: the cheap station first, then the other one, at the same exit.
    nodes = [node(0, 5, 11, 11, 4, 2), node(1, 6, 15, 15, 2, 3), node(2, 3, 11, 11, 1, 3)]
    plan = optimize_detour(nodes, D(5), 22, 13, FULL_TANK)
    assert [s.node.station_id for s in plan.stops] == [2, 0]
    assert plan.cost_units == 136 * PRICE_SCALE


def test_a_large_same_point_group_stays_fast():
    import time
    nodes = [node(i, str(2 + i % 4), 500, 500, i % 5, (i * 3) % 7) for i in range(10)]
    started = time.perf_counter()
    optimize_detour(nodes, D(9), 900, 600)
    assert time.perf_counter() - started < 3
