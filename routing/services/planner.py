"""The use case: locations in, priced fuel plan out. No Django imports."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal

from routing.services import optimizer
from routing.services.geo import haversine_miles
from routing.services.locations import LocationError, LocationResolver
from routing.services.osrm import RoutingError, RoutingResult, SnapTooFar
from routing.services.pricing import Line, summarize
from routing.services.route_processor import build_route, canonical_distance
from routing.services.station_match import SpatialIndex, match_stations

ALGORITHM_VERSION = "1"
STATUS = {
    "VALIDATION_ERROR": 400, "LOCATION_NOT_FOUND": 422, "UNSUPPORTED_REGION": 422,
    "ROUTE_NOT_FOUND": 422, "NO_ORIGIN_FUEL_PRICE": 422, "NO_FEASIBLE_FUEL_PLAN": 422,
    "ROUTING_BAD_RESPONSE": 502, "ROUTING_UNAVAILABLE": 503, "CACHE_UNAVAILABLE": 503,
    "STATION_DATA_UNAVAILABLE": 503, "ROUTING_TIMEOUT": 504,
}


class PlanningError(Exception):
    """An expected failure, carrying its API code."""

    def __init__(self, code: str, message: str, details: dict | None = None,
                 retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code, self.status = code, STATUS[code]
        self.details, self.retry_after = details or {}, retry_after


class CacheUnavailable(Exception):
    """The cache could not be reached; different from a miss."""


class CacheService:
    """Wraps a cache with get/set so outages are visible to the caller."""

    def __init__(self, cache) -> None:
        self._cache = cache

    def get(self, key: str):
        try:
            return self._cache.get(key)
        except Exception as error:
            raise CacheUnavailable from error

    def set(self, key: str, value, ttl: int) -> None:
        try:
            self._cache.set(key, value, ttl)
        except Exception as error:
            raise CacheUnavailable from error


@dataclass(frozen=True)
class StationRecord:
    station_id: int
    name: str
    address: str
    city: str
    state: str
    latitude: float
    longitude: float
    price: Decimal


@dataclass(frozen=True)
class Reference:
    """Everything loaded for one dataset version."""

    version: str
    stations: Sequence[StationRecord]
    index: SpatialIndex
    resolver: LocationResolver


@dataclass(frozen=True)
class Config:
    corridor_miles: float = 10.0
    origin_radius_miles: float = 25.0
    recede_miles: float = 2.0
    policy: str = optimizer.TRIP_FUEL
    ttl: int = 86400


def _key(kind: str, *parts: object) -> str:
    canonical = json.dumps(parts, separators=(",", ":"), default=str)
    return f"{kind}:{hashlib.sha256(canonical.encode()).hexdigest()}"


class Planner:
    """`data.current()` supplies a Reference; `router.route()` calls the provider."""

    def __init__(self, data, router, cache: CacheService, config: Config) -> None:
        self.data, self.router, self.cache, self.config = data, router, cache, config

    def plan(self, start: str, finish: str, max_range: Decimal, mpg: Decimal):
        """Return (response body, "hit" or "miss", stage timings in ms)."""
        timings: dict[str, float] = {}
        mark = time.perf_counter()

        def lap(name: str) -> None:
            nonlocal mark
            now = time.perf_counter()
            timings[name], mark = (now - mark) * 1000, now

        reference = self.data.current()
        points = self._resolve(reference.resolver, start, finish)
        lap("geocode")
        cents = Decimal("0.01")
        max_range = max_range.quantize(cents, ROUND_HALF_UP)
        mpg = mpg.quantize(cents)
        route_key = _key("route", [[round(v, 5) for v in point] for point in points])
        plan_key = _key("plan", route_key, max_range, mpg, reference.version,
                        ALGORITHM_VERSION, asdict(self.config))

        cached = self._try_get(plan_key)
        lap("cache")
        if cached is not None:
            return cached, "hit", timings

        result = self._route(route_key, points)
        lap("routing")
        body = self._build(reference, points[0], result, max_range, mpg)
        body["plan_id"] = plan_key.split(":")[1][:16]
        lap("planning")
        try:
            # Stored under both names: by inputs for reuse, by ID for the map.
            self.cache.set(plan_key, body, self.config.ttl)
            self.cache.set(f"map:{body['plan_id']}", body, self.config.ttl)
        except CacheUnavailable:
            raise PlanningError("CACHE_UNAVAILABLE", "The plan could not be stored.",
                                retry_after=5) from None
        return body, "miss", timings

    def _resolve(self, resolver, start: str, finish: str) -> list[tuple[float, float]]:
        points = []
        for field, text in (("start", start), ("finish", finish)):
            try:
                points.append(resolver.resolve(text))
            except LocationError as error:
                raise PlanningError(error.code, str(error), {field: [str(error)]}) from None
        if [round(v, 5) for v in points[0]] == [round(v, 5) for v in points[1]]:
            raise PlanningError("VALIDATION_ERROR", "Start and finish are the same place.")
        return points

    def _try_get(self, key: str):
        try:
            return self.cache.get(key)
        except CacheUnavailable:
            return None  # the rate limiter then refuses any provider call

    def _route(self, key: str, points) -> RoutingResult:
        stored = self._try_get(key)
        if stored is not None:
            return RoutingResult(**stored)
        try:
            result = self.router.route(*points)
        except SnapTooFar as error:
            raise PlanningError("VALIDATION_ERROR", str(error), {
                name: ["Too far from the nearest road."] for name in error.endpoints
            }) from None
        except RoutingError as error:
            raise PlanningError(error.code, str(error),
                                retry_after=getattr(error, "retry_after", None)) from None
        try:
            self.cache.set(key, asdict(result), self.config.ttl)
        except CacheUnavailable:
            pass  # storing the finished plan will report the outage
        return result

    def _origin(self, reference: Reference, start) -> tuple[StationRecord, float]:
        """Cheapest station within the radius; ties: nearer, then lower ID."""
        latitude, longitude = start
        options = []
        for station in reference.stations:
            away = haversine_miles((longitude, latitude), (station.longitude, station.latitude))
            if away <= self.config.origin_radius_miles:
                options.append((station.price, away, station.station_id, station))
        if not options:
            raise PlanningError("NO_ORIGIN_FUEL_PRICE", "No fuel station near the start.")
        _, away, _, station = min(options, key=lambda item: item[:3])
        return station, away

    def _build(self, reference, start, result, max_range: Decimal, mpg: Decimal) -> dict:
        config = self.config
        if canonical_distance(result.distance_metres) == 0:
            raise PlanningError("VALIDATION_ERROR", "The route is shorter than 0.01 miles.")
        try:
            route = build_route(result.coordinates, result.distance_metres)
        except ValueError:
            raise PlanningError("ROUTING_BAD_RESPONSE", "Unusable route geometry.") from None
        origin, away = self._origin(reference, start)
        candidates = optimizer.prepare(
            match_stations(route, reference.stations, reference.index,
                           config.corridor_miles, config.recede_miles),
            route.distance, origin.station_id, round(config.origin_radius_miles * 100),
        )
        capacity = int(max_range * 100)
        try:
            purchases = optimizer.optimize(
                candidates, origin.price, route.distance, capacity, config.policy
            )
        except optimizer.Infeasible as error:
            raise PlanningError("NO_FEASIBLE_FUEL_PLAN", str(error), {
                "gap_start_mile": error.gap_start / 100,
                "next_station_mile": error.next_mile / 100,
                "max_range_miles": float(max_range),
            }) from None
        summary = summarize(purchases, origin.price, route.distance, mpg)
        by_id = {station.station_id: station for station in reference.stations}

        def describe(line: Line, station: StationRecord, mile: float, offset: float) -> dict:
            return {
                "station": {
                    "opis_id": station.station_id, "name": station.name,
                    "address": station.address, "city": station.city,
                    "state": station.state, "latitude": station.latitude,
                    "longitude": station.longitude,
                },
                "route_mile": mile, "offset_miles": offset,
                "price_per_gallon": f"{line.price:.8f}",
                "gallons": str(line.gallons), "cost": str(line.cost),
            }

        origin_purchase, stops = None, []
        for line in summary.lines:
            candidate = line.purchase.candidate
            if candidate is None:
                origin_purchase = describe(line, origin, 0.0, round(away, 2))
            else:
                stops.append({"sequence": len(stops) + 1, **describe(
                    line, by_id[candidate.station_id], candidate.mile / 100,
                    candidate.offset / 100)})
        return {
            "route": {
                "distance_miles": route.distance / 100,
                "duration_seconds": round(result.duration_seconds),
                "geometry": {"type": "LineString", "coordinates": [
                    [round(lon, 5), round(lat, 5)] for lon, lat in route.coordinates]},
            },
            "vehicle": {
                "max_range_miles": float(max_range), "mpg": float(mpg),
                "tank_capacity_gallons": float(round(max_range / mpg, 3)),
            },
            "origin_purchase": origin_purchase,
            "fuel_stops": stops,
            "summary": {
                "purchase_count": len(summary.lines),
                "en_route_stop_count": len(stops),
                "total_gallons_purchased": str(summary.total_gallons),
                "total_fuel_cost": str(summary.total_cost),
                "fuel_remaining_gallons": str(summary.remaining_gallons),
                "currency": "USD",
            },
            "metadata": {
                "initial_fill_policy": config.policy,
                "dataset_version": reference.version[:12],
                "corridor_miles": config.corridor_miles,
                "approximations": [
                    "city-level station positions", "detours excluded",
                    "origin priced from a nearby station; its departure visit is not offered",
                ],
            },
        }
