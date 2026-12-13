"""Measure this project's own CPU cost, with no network: planning stages and geocoding.

    python3 scripts/measure_offline.py          (run inside the project environment)

What is real and what is not, printed with the results:
  * Planning uses the REAL station file and gazetteer (positions are therefore city-level),
    a FAKE router (great-circle x 1.25, off-route penalty) and a synthetic route. It measures
    our matching, detour evaluation and optimizer, not OSRM latency.
  * Geocoding uses the real 6,626 stations against a SYNTHETIC OSM index (random points), so it
    measures matching cost only; it says nothing about real match rates.
"""

import os
import random
import statistics
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_test")
os.environ.setdefault("DJANGO_SECRET_KEY", "measure-only")
os.environ.setdefault("DATABASE_URL", "postgres://x:x@localhost/x")
os.environ.setdefault("REDIS_URL", "redis://localhost/0")

from routing.services.dataset import read_dataset  # noqa: E402
from routing.services.geo import haversine_miles  # noqa: E402
from routing.services.geocoding import Gazetteer  # noqa: E402
from routing.services.locations import Boundary, LocationResolver  # noqa: E402
from routing.services.osrm import RoutingResult  # noqa: E402
from routing.services.planner import (  # noqa: E402
    CacheService, Config, Planner, PlanningError, Reference, StationRecord,
)
from routing.services.station_geocoder import (  # noqa: E402
    GeocodeConfig, OsmData, OsmFuel, StationGeocoder,
)
from routing.services.station_index import StationIndex  # noqa: E402

M = 1609.344
CITIES = {"Dallas, TX": (32.78, -96.80), "Chicago, IL": (41.88, -87.63),
          "Los Angeles, CA": (34.05, -118.24), "Atlanta, GA": (33.75, -84.39),
          "Seattle, WA": (47.61, -122.33), "Miami, FL": (25.76, -80.19),
          "Denver, CO": (39.74, -104.99), "New York, NY": (40.71, -74.01)}
JOURNEYS = [("Dallas, TX", "Chicago, IL"), ("Los Angeles, CA", "Atlanta, GA"),
            ("Seattle, WA", "Miami, FL"), ("Denver, CO", "New York, NY")]


class Memory(dict):
    def get(self, key):
        return super().get(key)

    def set(self, key, value, ttl):
        self[key] = value


class FakeRouter:
    """Straight line with 1.25x road factor; counts calls like the real client would."""

    def __init__(self):
        self.calls = {"route": 0, "table": 0, "via": 0}

    def route(self, start, finish):
        self.calls["route"] += 1
        n = 1500
        pts = [[start[1] + (finish[1] - start[1]) * i / n,
                start[0] + (finish[0] - start[0]) * i / n] for i in range(n + 1)]
        d = haversine_miles((start[1], start[0]), (finish[1], finish[0])) * 1.25
        return RoutingResult(pts, d * M, d * 70)

    def table(self, points, sources, destinations):
        self.calls["table"] += 1
        def miles(a, b):
            return haversine_miles((a[1], a[0]), (b[1], b[0]))

        return [[miles(points[s], points[d]) * 1.6 * M for d in destinations] for s in sources]

    def route_via(self, points):
        self.calls["via"] += 1
        d = 1.25 * sum(haversine_miles((a[1], a[0]), (b[1], b[0]))
                       for a, b in zip(points, points[1:]))
        return RoutingResult([[lon, lat] for lat, lon in points], d * M, d * 70)


def main():
    from django.conf import settings
    dataset = read_dataset(settings.FUEL_PRICES_PATH)
    gazetteer = Gazetteer.load(settings.GAZETTEER_PATH, None)
    stations = []
    for s in dataset.stations:
        loc = gazetteer.lookup(s.city, s.state)
        if loc.status == "matched":
            stations.append(StationRecord(s.opis_id, s.name, s.address, s.city, s.state,
                                          loc.latitude, loc.longitude, s.price, "city_centroid"))
    print(f"Stations used: {len(stations)} of {len(dataset.stations)} (city-level positions)")
    resolver = LocationResolver(gazetteer, Boundary.load(settings.BOUNDARY_PATH))
    reference = Reference("measure" * 8, stations, StationIndex(stations), resolver)
    data = type("D", (), {"current": lambda self: reference})()

    print("\nPlanning, cold (fake router; our CPU only):")
    print(f"{'journey':<34}{'ms':>7}{'calls r/t/v':>13}{'stops':>6}{'eval':>5}  stages (ms)")
    totals, hits = [], []
    for start, finish in JOURNEYS:
        router = FakeRouter()
        planner = Planner(data, router, CacheService(Memory()),
                          Config(detour_enabled=True, detour_max_extra_miles=60))
        t = time.perf_counter()
        try:
            body, _, _ = planner.plan(f"{CITIES[start][0]},{CITIES[start][1]}",
                                      f"{CITIES[finish][0]},{CITIES[finish][1]}",
                                      Decimal(500), Decimal(10))
        except PlanningError as error:
            print(f"{start + ' -> ' + finish:<34} {error.code}: {error}")
            continue
        ms = (time.perf_counter() - t) * 1000
        t = time.perf_counter()
        planner.plan(f"{CITIES[start][0]},{CITIES[start][1]}",
                     f"{CITIES[finish][0]},{CITIES[finish][1]}", Decimal(500), Decimal(10))
        hits.append((time.perf_counter() - t) * 1000)
        d, c = body["metadata"]["detour"], body["metadata"]["routing_calls"]
        totals.append(ms)
        print(f"{start + ' -> ' + finish:<34}{ms:7.0f}{c['route']:>5}/{c['table']}/{c['via']:<5}"
              f"{body['summary']['en_route_stop_count']:>6}{d['evaluated']:>5}  {d['timing_ms']}")
    if totals:
        print(f"median cold {statistics.median(totals):.0f} ms; "
              f"median cached {statistics.median(hits):.1f} ms")

    print("\nGeocoding matching cost (real stations, SYNTHETIC OSM index):")
    rng = random.Random(1)
    fuel = [OsmFuel(f"n{i}", rng.uniform(25, 48), rng.uniform(-124, -70), rng.choice(
        ["Pilot", "Love's", "TA", "Flying J", "Shell", "Loves Travel Stop", "Sapp Bros"]),
        "", "", "", "", "", "", "") for i in range(150_000)]
    geocoder = StationGeocoder(gazetteer, {}, OsmData(fuel, [], "osm:synthetic"), GeocodeConfig())
    t = time.perf_counter()
    results = geocoder.locate_all(dataset.stations)
    first = time.perf_counter() - t
    t = time.perf_counter()
    again = geocoder.locate_all(dataset.stations, previous=results)
    print(f"{len(dataset.stations)} stations: first run {first:.2f} s ({len(fuel):,} synthetic OSM "
          f"points); unchanged re-run {time.perf_counter() - t:.2f} s, stats {again.stats}")


if __name__ == "__main__":
    main()
