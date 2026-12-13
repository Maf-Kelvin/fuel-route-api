"""Minimum-cost refuelling when each station costs a road detour. Plain Python.

Specification and proof: docs/ALGORITHM.md, part B. All distances and fuel are
whole hundredths of a mile of range; prices are scaled to integers, so every
comparison is exact.

Model in one paragraph. The vehicle drives the main route. To buy at station j it
leaves the route at mile e_j, drives a_j to the station, and rejoins at mile r_j
after b_j (e_j <= r_j). Between purchase stops i -> j it therefore drives
L(i, j) = b_i + (e_j - r_i) + a_j, valid only when r_i <= e_j and L <= range.
The origin has e = r = a = b = 0 (the existing approximation: access to the first
purchase point is not modelled) and the destination is a stop with e = D, a = 0.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from routing.services.optimizer import FULL_TANK, TRIP_FUEL, Infeasible

PRICE_SCALE = 10**8


@dataclass(frozen=True)
class Node:
    """One station visit with its road-network access to the main route."""

    station_id: int
    price: Decimal
    e: int  # route mile where the vehicle leaves the route
    r: int  # route mile where it rejoins (r >= e)
    a: int  # road distance route -> station
    b: int  # road distance station -> route
    mile: int = 0  # projection of the station on the route (informational)
    offset: int = 0  # straight-line distance to the route (informational)

    @property
    def extra(self) -> int:
        """Additional driving versus staying on the route from e to r."""
        return self.a + self.b - (self.r - self.e)


@dataclass(frozen=True)
class Stop:
    node: Node
    buy: int  # range purchased here
    arrival_fuel: int
    leg: int  # distance driven to get here from the previous stop


@dataclass(frozen=True)
class DetourPlan:
    origin_buy: int
    stops: tuple[Stop, ...]
    final_leg: int
    end_fuel: int
    total_distance: int  # everything driven, detours included
    cost_units: int  # sum(price * PRICE_SCALE * range bought); divide by mpg for dollars


def _scaled(price: Decimal) -> int:
    return int((price * PRICE_SCALE).to_integral_value())


def departure_fuel(price_here: int, price_next: int, fuel: int, leg: int,
                   capacity: int, forced_full: bool) -> int:
    """Fuel on leaving a purchase stop (ALGORITHM.md B.4, rules R1 and R2).

    R1: if the next stop is strictly cheaper, buy only what the leg needs.
    R2: otherwise fill the tank. Both are WLOG-optimal by exchange arguments.
    """
    if forced_full:
        return capacity
    if price_next < price_here:
        return max(fuel, leg)
    return capacity


def dominated(candidate: tuple[int, int], keeper: tuple[int, int], price: int) -> bool:
    """True when `keeper` (cost, fuel) is at least as good as `candidate` (B.5).

    The keeper can buy the missing fuel on the spot at `price`.
    """
    return keeper[0] + price * max(0, candidate[1] - keeper[1]) <= candidate[0]


class _State:
    """A way of arriving at a node: cost so far, fuel on arrival, odometer, history."""

    __slots__ = ("cost", "fuel", "odo", "node", "prev", "bought", "mask")

    def __init__(self, cost, fuel, odo, node, prev, bought, mask=0):
        self.cost, self.fuel, self.odo, self.node = cost, fuel, odo, node
        self.prev, self.bought = prev, bought  # `bought`: range bought at prev.node
        # Stations already used at this state's route point (bit per node index). A
        # state that used fewer of them has at least as many options (B.5).
        self.mask = mask


def _prune(states: list[_State], price: int) -> list[_State]:
    kept: list[_State] = []
    for state in sorted(states, key=lambda s: (s.cost, -s.fuel, s.odo, s.mask)):
        if not any(
            k.mask & ~state.mask == 0
            and dominated((state.cost, state.fuel), (k.cost, k.fuel), price)
            for k in kept
        ):
            kept.append(state)
    return kept


def _validate(nodes: list[Node], origin_price: Decimal, distance: int, max_range: int) -> None:
    if distance <= 0 or max_range <= 0 or origin_price <= 0:
        raise ValueError("distance, range and price must be positive")
    for n in nodes:
        if not (0 <= n.e <= n.r <= distance and n.a >= 0 and n.b >= 0 and n.price > 0):
            raise ValueError(f"invalid detour node for station {n.station_id}")
        if n.extra < 0:
            raise ValueError(f"station {n.station_id} detour is shorter than the route")


def optimize_detour(
    nodes: list[Node], origin_price: Decimal, distance: int, max_range: int,
    policy: str = TRIP_FUEL,
) -> DetourPlan:
    """Cheapest feasible plan over the given nodes (B.6). Raises Infeasible."""
    if policy not in (TRIP_FUEL, FULL_TANK):
        raise ValueError(f"unknown policy: {policy}")
    _validate(nodes, origin_price, distance, max_range)

    stations = sorted(nodes, key=lambda n: (n.e, n.r, n.station_id, n.a, n.b))
    count = len(stations)
    # index 0 = origin, 1..count = stations, count + 1 = destination
    price = [_scaled(origin_price)] + [_scaled(n.price) for n in stations] + [0]
    e = [0] + [n.e for n in stations] + [distance]
    r = [0] + [n.r for n in stations] + [distance]
    a = [0] + [n.a for n in stations] + [0]
    b = [0] + [n.b for n in stations] + [0]
    last = count + 1

    raw: list[list[_State]] = [[] for _ in range(last + 1)]
    kept: list[list[_State]] = [[] for _ in range(last + 1)]
    raw[0] = [_State(0, 0, 0, 0, None, 0)]
    expanded: set[int] = set()

    def same_point_group(i: int, j: int) -> bool:
        """Stations at one identical route point may be visited in either order."""
        return 0 < i < last and 0 < j < last and e[i] == r[i] == e[j] == r[j]

    def visited(state: _State, j: int) -> bool:
        """Has this history already stopped at j since it reached j's point? (no repeats)"""
        return bool(state.mask >> j & 1) and same_point_group(state.node, j)

    def expand(i: int) -> bool:
        """Relax every edge out of node i; True if a same-point neighbour got a new state.

        Edge i -> j exists when r_i <= e_j. Nodes are sorted by e, so a backwards edge
        can only join two stations at the same point (B.2).
        """
        grew = False
        for state in kept[i]:
            if id(state) in expanded:
                continue
            expanded.add(id(state))
            for j in range(1, last + 1):
                if j == i or r[i] > e[j] or (same_point_group(i, j) and visited(state, j)):
                    continue
                if e[j] - r[i] > max_range:
                    break  # ordered by e: every later node is farther still
                leg = b[i] + (e[j] - r[i]) + a[j]
                if leg > max_range:
                    continue
                depart = departure_fuel(
                    price[i], price[j], state.fuel, leg, max_range, i == 0 and policy == FULL_TANK
                )
                if depart < leg or depart > max_range or depart < state.fuel:
                    continue
                bought = depart - state.fuel
                if same_point_group(i, j):
                    mask = state.mask | 1 << j
                else:
                    mask = 1 << j if same_point_group(j, j) else 0
                raw[j].append(_State(state.cost + price[i] * bought, depart - leg,
                                     state.odo + leg, j, state, bought, mask))
                grew = grew or same_point_group(i, j)
        return grew

    i = 0
    while i < last:
        group = [i]
        while group[-1] + 1 < last and same_point_group(i, group[-1] + 1):
            group.append(group[-1] + 1)
        while True:  # a single node needs one pass; a same-point group runs to a fixpoint
            changed = False
            for member in group:
                kept[member] = _prune(raw[member], price[member])
                changed = expand(member) or changed
            if not changed or len(group) == 1:
                break
        i = group[-1] + 1
    kept[last] = list(raw[last])
    reached = [bool(kept[i]) for i in range(last + 1)]

    if not kept[last]:
        gap = max(r[i] for i in range(last) if reached[i])
        ahead = [e[j] for j in range(1, last) if not reached[j] and e[j] > gap]
        raise Infeasible(gap, min(ahead, default=distance))

    final = min(kept[last], key=lambda s: (s.cost, s.odo, s.prev.node, s.prev.odo))
    # (node, bought there, arrival fuel, arrival odometer)
    chain: list[tuple[int, int, int, int]] = []
    bought_here, state = final.bought, final.prev
    while state is not None:
        chain.append((state.node, bought_here, state.fuel, state.odo))
        bought_here, state = state.bought, state.prev
    chain.reverse()

    stops, previous_odo = [], 0
    for index, bought_at, arrival_fuel, arrival_odo in chain[1:]:
        stops.append(Stop(stations[index - 1], bought_at, arrival_fuel, arrival_odo - previous_odo))
        previous_odo = arrival_odo
    return DetourPlan(chain[0][1], tuple(stops), final.odo - previous_odo, final.fuel,
                      final.odo, final.cost)
