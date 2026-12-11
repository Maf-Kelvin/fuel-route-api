"""Brute-force refuelling oracle, written from the problem statement.

Standard library only; it deliberately imports nothing from the application.
Integers throughout, one unit of fuel per unit of distance.
"""


def cheapest_cost(origin_price, stations, distance, capacity, full_tank):
    """Exhaustive dynamic program. `stations` are raw (mile, price) pairs.

    Returns the minimum cost, or None if the destination cannot be reached.
    """
    nodes = sorted((mile, price) for mile, price in stations if mile < distance)
    # fuel on board -> cheapest cost of having it, on leaving the current node
    if full_tank:
        states = {capacity: capacity * origin_price}
    else:
        states = {fuel: fuel * origin_price for fuel in range(capacity + 1)}
    position = 0
    for mile, price in nodes:
        gap, position = mile - position, mile
        arrived = {fuel - gap: cost for fuel, cost in states.items() if fuel >= gap}
        states = {}
        for fuel, cost in arrived.items():
            for bought in range(capacity - fuel + 1):
                total = cost + bought * price
                if total < states.get(fuel + bought, total + 1):
                    states[fuel + bought] = total
    gap = distance - position
    return min((cost for fuel, cost in states.items() if fuel >= gap), default=None)


def lower_bound(origin_price, stations, distance, capacity, full_tank):
    """Price each unit of road at the cheapest source within range behind it."""
    sources = [(0, origin_price), *stations]
    total = capacity * origin_price if full_tank else 0
    for t in range(capacity + 1 if full_tank else 1, distance + 1):
        prices = [price for mile, price in sources if t - capacity <= mile < t]
        if not prices:
            return None
        total += min(prices)
    return total
