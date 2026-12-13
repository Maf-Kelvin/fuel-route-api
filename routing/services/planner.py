"""The use case: locations in, priced fuel plan out. No Django imports."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal

from routing.services import detour as detours
from routing.services import optimizer
from routing.services.detour_optimizer import optimize_detour
from routing.services.geo import haversine_miles
from routing.services.locations import LocationError, LocationResolver
from routing.services.osrm import RoutingError, RoutingResult, SnapTooFar
from routing.services.pricing import Line, summarize
from routing.services.route_processor import build_route, canonical_distance
from routing.services.station_match import SpatialIndex, match_stations

ALGORITHM_VERSION = "2"  # 2: detour-aware model and station eligibility policy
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
    precision: str = ""  # how the coordinate was obtained; "" in legacy callers
    confidence: float | None = None
    method: str = ""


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
    # Road-network detours. Off by default so a Config built without them keeps the
    # fixed-route behaviour; the application turns it on from settings.
    detour_enabled: bool = False
    detour_max_candidates: int = 20
    detour_anchor_offsets_miles: tuple = (-2.0, 0.0, 2.0)
    detour_max_extra_miles: float = 15.0
    detour_max_table_calls: int = 3
    table_max_coordinates: int = 100
    allow_city_level: bool = False  # station eligibility policy; part of the cache key
    degraded_ttl: int = 300  # plans whose journey geometry could not be fetched


def _geocode_json(station: StationRecord) -> dict:
    if not station.precision:
        return {}
    return {"geocode": {"precision": station.precision, "method": station.method,
                        "confidence": station.confidence}}


def _key(kind: str, *parts: object) -> str:
    canonical = json.dumps(parts, separators=(",", ":"), default=str)
    return f"{kind}:{hashlib.sha256(canonical.encode()).hexdigest()}"


class _CountedRouter:
    """Counts the provider calls made for one plan, whatever the provider is."""

    def __init__(self, router) -> None:
        self._router = router
        self.calls = {"route": 0, "table": 0, "via": 0}

    def route(self, *args):
        self.calls["route"] += 1
        return self._router.route(*args)

    def table(self, *args):
        self.calls["table"] += 1
        return self._router.table(*args)

    def route_via(self, *args):
        self.calls["via"] += 1
        return self._router.route_via(*args)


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

        router = _CountedRouter(self.router)
        result = self._route(route_key, points, router)
        lap("routing")
        body = self._build(reference, points, result, max_range, mpg, router, route_key)
        body["plan_id"] = plan_key.split(":")[1][:16]
        calls = {**router.calls, "total": sum(router.calls.values())}
        body["metadata"]["routing_calls"] = calls  # provider calls made to create this plan
        lap("planning")
        ttl = self.config.degraded_ttl if body["metadata"].get("degraded") else self.config.ttl
        try:
            # Stored under both names: by inputs for reuse, by ID for the map.
            self.cache.set(plan_key, body, ttl)
            self.cache.set(f"map:{body['plan_id']}", body, ttl)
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

    def _route(self, key: str, points, router) -> RoutingResult:
        stored = self._try_get(key)
        if stored is not None:
            return RoutingResult(**stored)
        try:
            result = router.route(*points)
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

    def _build(self, reference, points, result, max_range: Decimal, mpg: Decimal,
               router, route_key: str) -> dict:
        config = self.config
        start = points[0]
        if canonical_distance(result.distance_metres) == 0:
            raise PlanningError("VALIDATION_ERROR", "The route is shorter than 0.01 miles.")
        try:
            route = build_route(result.coordinates, result.distance_metres)
        except ValueError:
            raise PlanningError("ROUTING_BAD_RESPONSE", "Unusable route geometry.") from None
        origin, away = self._origin(reference, start)
        if config.detour_enabled:
            return self._build_detour(reference, points, result, route, origin, away,
                                      max_range, mpg, router, route_key)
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
                    **_geocode_json(station),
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
                "detour": {"enabled": False},
            },
        }

    # -- detour-aware planning ----------------------------------------------------

    def _provider(self, call):
        """Run a provider call, translating its failures into API errors."""
        try:
            return call()
        except RoutingError as error:
            raise PlanningError(error.code, str(error),
                                retry_after=getattr(error, "retry_after", None)) from None

    def _table_fetch(self, router):
        """Table lookups: cached by their exact coordinates, never one call per station."""

        def fetch(points, sources, destinations):
            key = _key("table", [[round(v, 5) for v in p] for p in points], sources, destinations)
            stored = self._try_get(key)
            if stored is not None:
                return stored
            matrix = self._provider(lambda: router.table(points, sources, destinations))
            try:
                self.cache.set(key, matrix, self.config.ttl)
            except CacheUnavailable:
                pass
            return matrix

        return fetch

    def _build_detour(self, reference, points, result, route, origin, away,
                      max_range: Decimal, mpg: Decimal, router, route_key: str) -> dict:
        config = self.config
        stage, clock = {}, time.perf_counter
        mark = clock()
        by_id = {station.station_id: station for station in reference.stations}
        settings_ = detours.DetourSettings(
            config.detour_max_candidates, tuple(config.detour_anchor_offsets_miles),
            config.detour_max_extra_miles, config.detour_max_table_calls,
            config.table_max_coordinates,
        )
        matched = match_stations(route, reference.stations, reference.index,
                                 config.corridor_miles, config.recede_miles)
        visits = detours.prepare_visits(matched, route.distance, origin.station_id,
                                        round(config.origin_radius_miles * 100))
        short = detours.shortlist(visits, route.distance, config.detour_max_candidates)
        stage["candidates"], mark = (clock() - mark) * 1000, clock()
        nodes, report = detours.evaluate(
            route, short, lambda sid: (by_id[sid].latitude, by_id[sid].longitude),
            settings_, self._table_fetch(router),
        )
        report.visits_in_corridor = len(visits)
        stage["detour_evaluation"], mark = (clock() - mark) * 1000, clock()
        capacity = int(max_range * 100)
        try:
            plan = optimize_detour(nodes, origin.price, route.distance, capacity, config.policy)
        except optimizer.Infeasible as error:
            raise PlanningError("NO_FEASIBLE_FUEL_PLAN", str(error), {
                "gap_start_mile": error.gap_start / 100,
                "next_station_mile": error.next_mile / 100,
                "max_range_miles": float(max_range),
                "detour_candidates_evaluated": report.nodes,
                "detour_candidates_unreachable": report.unreachable,
                "detour_candidates_over_limit": report.over_detour_limit,
            }) from None

        stage["optimization"], mark = (clock() - mark) * 1000, clock()
        purchases = [optimizer.Purchase(None, plan.origin_buy)] + [
            optimizer.Purchase(stop.node, stop.buy) for stop in plan.stops]
        summary = summarize(purchases, origin.price, plan.total_distance, mpg)
        per_gallon = Decimal(100) * mpg

        stops = []
        for number, (line, stop) in enumerate(zip(summary.lines[1:], plan.stops), start=1):
            node, station = stop.node, by_id[stop.node.station_id]
            extra_gallons = Decimal(node.extra) / per_gallon
            stops.append({
                "sequence": number,
                "station": {
                    "opis_id": station.station_id, "name": station.name,
                    "address": station.address, "city": station.city, "state": station.state,
                    "latitude": station.latitude, "longitude": station.longitude,
                    **_geocode_json(station),
                },
                "route_mile": node.e / 100,  # where the vehicle leaves the main route
                "offset_miles": node.offset / 100,  # straight-line, informational only
                "price_per_gallon": f"{line.price:.8f}",
                "gallons": str(line.gallons), "cost": str(line.cost),
                "detour": {
                    "exit_mile": node.e / 100, "reentry_mile": node.r / 100,
                    "access_miles": node.a / 100, "return_miles": node.b / 100,
                    "extra_miles": node.extra / 100,
                    "extra_gallons": str(extra_gallons.quantize(Decimal("0.001"), ROUND_HALF_UP)),
                    "extra_fuel_cost": str((extra_gallons * node.price).quantize(
                        Decimal("0.01"), ROUND_HALF_UP)),
                    "leg_miles": stop.leg / 100,
                    "exit_point": _lonlat(detours.point_at_mile(route, node.e)),
                    "reentry_point": _lonlat(detours.point_at_mile(route, node.r)),
                },
            })
        origin_line = summary.lines[0]
        origin_purchase = {
            "station": {
                "opis_id": origin.station_id, "name": origin.name, "address": origin.address,
                "city": origin.city, "state": origin.state, "latitude": origin.latitude,
                "longitude": origin.longitude, **_geocode_json(origin),
            },
            "route_mile": 0.0, "offset_miles": round(away, 2),
            "price_per_gallon": f"{origin_line.price:.8f}",
            "gallons": str(origin_line.gallons), "cost": str(origin_line.cost),
        }

        journey = self._journey(router, points, route, plan, stops)
        stage["journey_route"] = (clock() - mark) * 1000
        extra_total = sum(stop.node.extra for stop in plan.stops)
        legs = [{"to": f"stop {i}", "miles": s.leg / 100} for i, s in enumerate(plan.stops, 1)]
        legs.append({"to": "destination", "miles": plan.final_leg / 100})
        used_city_level = any(by_id[s.node.station_id].precision == "city_centroid"
                              for s in plan.stops)
        approximations = [
            "road distances to and from each station come from the routing provider's table "
            "service; one exit and one re-entry point per station are chosen from a few route "
            "anchors, and the vehicle rejoins the main route between stops",
            "only a shortlist of stations is evaluated (see metadata.detour)",
            "origin priced from a nearby station; its departure visit is not offered and "
            "access to the first purchase point is not modelled",
        ]
        if used_city_level:
            approximations.insert(0, "city-level station positions")
        return {
            "route": {
                "distance_miles": route.distance / 100,
                "duration_seconds": round(result.duration_seconds),
                "geometry": {"type": "LineString", "coordinates": [
                    [round(lon, 5), round(lat, 5)] for lon, lat in route.coordinates]},
            },
            "journey": {
                "main_route_miles": route.distance / 100,
                "detour_miles": extra_total / 100,
                "total_driving_miles": plan.total_distance / 100,
                "legs": legs,
                **journey,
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
                "approximations": approximations,
                "degraded": journey["geometry_source"] == "unavailable",
                "optimality": "minimum cost for the evaluated stations and their chosen "
                              "exit/re-entry points (docs/ALGORITHM.md, part B)",
                "detour": {
                    "enabled": True,
                    "visits_in_corridor": report.visits_in_corridor,
                    "shortlisted": report.shortlisted,
                    "evaluated": report.nodes,
                    "unreachable": report.unreachable,
                    "over_detour_limit": report.over_detour_limit,
                    "dropped_for_call_limit": report.dropped_for_call_limit,
                    "table_calls": report.table_calls,
                    "table_points_per_call": report.batches,
                    "max_extra_miles": config.detour_max_extra_miles,
                    "timing_ms": {name: round(value, 2) for name, value in stage.items()},
                },
            },
        }

    def _journey(self, router, points, route, plan, stops) -> dict:
        """One via-point route through the chosen stops: the drive that is actually modelled."""
        if not plan.stops:
            return {"geometry": None, "geometry_source": "main_route",
                    "road_check_miles": route.distance / 100, "model_delta_miles": 0.0}
        waypoints = [points[0]]
        for stop in plan.stops:
            node = stop.node
            if node.extra > 0:
                waypoints.append(detours.point_at_mile(route, node.e))
            station = next(s for s in stops
                           if s["station"]["opis_id"] == node.station_id)["station"]
            waypoints.append((station["latitude"], station["longitude"]))
            if node.extra > 0:
                waypoints.append(detours.point_at_mile(route, node.r))
        waypoints.append(points[1])
        try:
            drive = router.route_via(waypoints)
        except RoutingError:
            return {"geometry": None, "geometry_source": "unavailable",
                    "road_check_miles": None, "model_delta_miles": None}
        checked = canonical_distance(drive.distance_metres) / 100
        return {
            "geometry": {"type": "LineString", "coordinates": [
                [round(lon, 5), round(lat, 5)] for lon, lat in drive.coordinates]},
            "geometry_source": "routing_via_route",
            "road_check_miles": checked,
            "model_delta_miles": round(checked - plan.total_distance / 100, 2),
        }


def _lonlat(point: tuple[float, float]) -> list[float]:
    return [round(point[1], 5), round(point[0], 5)]
