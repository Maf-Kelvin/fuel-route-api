"""OSRM client: Route, Table and via-point Route calls; bounded retries; shared rate limit."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Mapping
from collections import Counter
from dataclasses import dataclass

from routing.services.geo import haversine_miles

Transport = Callable[[str, tuple[float, float]], tuple[int, Mapping[str, str], bytes]]
RETRY_STATUSES = {502, 503, 504}


class RoutingError(Exception):
    """Base class; `code` is the API error code."""

    code = "ROUTING_BAD_RESPONSE"


class RoutingBadResponse(RoutingError):
    """The provider reply could not be understood."""


class RoutingTimeout(RoutingError):
    code = "ROUTING_TIMEOUT"


class RoutingUnavailable(RoutingError):
    code = "ROUTING_UNAVAILABLE"

    def __init__(self, message: str, retry_after: int = 1) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class RouteNotFound(RoutingError):
    code = "ROUTE_NOT_FOUND"


class SnapTooFar(RoutingError):
    """An endpoint is too far from any road. `endpoints` names which."""

    code = "VALIDATION_ERROR"

    def __init__(self, endpoints: list[str], limit: float) -> None:
        super().__init__(f"More than {limit:g} miles from the nearest road: "
                         f"{', '.join(endpoints)}.")
        self.endpoints = endpoints


class TransportTimeout(Exception):
    """The provider accepted the connection but did not answer in time."""


class TransportConnectionError(Exception):
    """The provider could not be reached."""


@dataclass(frozen=True)
class RoutingResult:
    coordinates: list[list[float]]
    distance_metres: float
    duration_seconds: float


def requests_transport(url: str, timeout: tuple[float, float]):
    """Production transport."""
    import requests

    try:
        response = requests.get(url, timeout=timeout, headers={"User-Agent": "fuel-route-api"})
    except requests.ConnectTimeout as error:
        raise TransportConnectionError(str(error)) from error
    except requests.Timeout as error:
        raise TransportTimeout(str(error)) from error
    except requests.RequestException as error:
        raise TransportConnectionError(str(error)) from error
    return response.status_code, response.headers, response.content


class RateLimiter:
    """At most one call per second across workers sharing a cache. Fails closed."""

    def __init__(self, add: Callable, sleep=time.sleep, clock=time.monotonic) -> None:
        self._add, self._sleep, self._clock = add, sleep, clock

    def acquire(self, deadline: float) -> None:
        while True:
            try:
                if self._add("osrm:token", 1, timeout=1):
                    return
            except Exception as error:  # no shared limiter means no call
                raise RoutingUnavailable("Rate limiter is unavailable.") from error
            if self._clock() >= deadline:
                raise RoutingUnavailable("Routing is busy.")
            self._sleep(0.1)


class OsrmClient:
    """Calls the OSRM route service and validates the answer."""

    def __init__(
        self, base_url: str, limiter: RateLimiter, transport: Transport = requests_transport,
        connect_timeout: float = 3.0, read_timeout: float = 10.0, deadline: float = 20.0,
        attempts: int = 3, max_snap_miles: float = 5.0,
        sleep=time.sleep, clock=time.monotonic,
        max_table_coordinates: int = 100, max_via_points: int = 100,
    ) -> None:
        self.max_table_coordinates, self.max_via_points = max_table_coordinates, max_via_points
        self.stats: Counter = Counter()  # logical calls by kind, plus HTTP attempts
        self._base_url, self._limiter, self._transport = base_url.rstrip("/"), limiter, transport
        self._connect, self._read, self._budget = connect_timeout, read_timeout, deadline
        self._attempts, self._max_snap = attempts, max_snap_miles
        self._sleep, self._clock = sleep, clock

    def route(self, start: tuple[float, float], finish: tuple[float, float]) -> RoutingResult:
        """Route between two (latitude, longitude) points."""
        pairs = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in (start, finish))
        url = (f"{self._base_url}/route/v1/driving/{pairs}"
               "?overview=full&geometries=geojson&steps=false&alternatives=false")
        result = self._call(url, lambda s, h, b: self._parse(s, h, b, start, finish))
        self.stats["route"] += 1
        return result

    def route_via(self, points: list[tuple[float, float]]) -> RoutingResult:
        """One drive through (latitude, longitude) waypoints in order.

        Used once per plan to draw and check the journey that includes detours.
        Waypoints are snapped to the road network by the provider.
        """
        if not 2 <= len(points) <= self.max_via_points:
            raise ValueError(f"a via route needs 2 to {self.max_via_points} points")
        pairs = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
        url = (f"{self._base_url}/route/v1/driving/{pairs}"
               "?overview=full&geometries=geojson&steps=false&alternatives=false")
        result = self._call(url, lambda s, h, b: self._parse_via(s, h, b, len(points)))
        self.stats["via"] += 1
        return result

    def table(self, points: list[tuple[float, float]], sources: list[int],
              destinations: list[int]) -> list[list[float | None]]:
        """Road distances in metres, `sources` x `destinations` (indexes into `points`).

        One HTTP call. An entry is None where the provider found no road connection.
        """
        if len(points) > self.max_table_coordinates:
            raise ValueError(f"a table call takes at most {self.max_table_coordinates} points")
        if not sources or not destinations or any(
            not 0 <= i < len(points) for i in (*sources, *destinations)
        ):
            raise ValueError("sources and destinations must index the points")
        pairs = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
        url = (f"{self._base_url}/table/v1/driving/{pairs}?annotations=distance"
               f"&sources={';'.join(map(str, sources))}"
               f"&destinations={';'.join(map(str, destinations))}")
        matrix = self._call(url, lambda s, h, b: self._parse_table(
            s, h, b, len(sources), len(destinations)))
        self.stats["table"] += 1
        return matrix

    def _call(self, url: str, parse):
        """GET with bounded retries; every attempt takes its own rate-limit token."""
        deadline = self._clock() + self._budget
        for attempt in range(1, self._attempts + 1):
            self._limiter.acquire(deadline)
            remaining = max(deadline - self._clock(), 0.1)
            self.stats["http_attempts"] += 1
            try:
                status, headers, body = self._transport(
                    url, (min(self._connect, remaining), min(self._read, remaining))
                )
            except TransportTimeout as error:
                raise RoutingTimeout("The routing service timed out.") from error
            except TransportConnectionError:
                status, headers, body = None, {}, b""
            if status is not None and status not in RETRY_STATUSES:
                return parse(status, headers, body)
            delay = 2 ** (attempt - 1) + random.random() / 4
            if attempt == self._attempts or self._clock() + delay >= deadline:
                break
            self._sleep(delay)
        raise RoutingUnavailable("The routing service is temporarily unavailable.")

    @staticmethod
    def _json(status, headers, body) -> dict:
        if status == 429:
            retry = str(headers.get("Retry-After", ""))
            raise RoutingUnavailable("Routing rate limit reached.",
                                     int(retry) if retry.isdigit() else 1)
        try:
            data = json.loads(body)
            if data["code"] in ("NoRoute", "NoSegment"):  # arrives as HTTP 400
                raise RouteNotFound("No drivable route was found.")
            if status != 200 or data["code"] != "Ok":
                raise RoutingBadResponse("Unexpected reply from the routing service.")
            return data
        except (KeyError, TypeError, ValueError) as error:
            raise RoutingBadResponse("Malformed reply from the routing service.") from error

    def _parse_table(self, status, headers, body, rows: int, columns: int):
        data = self._json(status, headers, body)
        try:
            matrix = [[None if v is None else float(v) for v in row] for row in data["distances"]]
        except (KeyError, TypeError, ValueError) as error:
            raise RoutingBadResponse("Malformed reply from the routing service.") from error
        if len(matrix) != rows or any(len(row) != columns for row in matrix) or any(
            v is not None and not v >= 0 for row in matrix for v in row
        ):
            raise RoutingBadResponse("Malformed reply from the routing service.")
        return matrix

    def _parse_via(self, status, headers, body, count: int) -> RoutingResult:
        data = self._json(status, headers, body)
        try:
            route = data["routes"][0]
            coordinates = [[float(x), float(y)] for x, y in route["geometry"]["coordinates"]]
            distance, duration = float(route["distance"]), float(route["duration"])
            if len(coordinates) < 2 or len(data["waypoints"]) != count or not distance >= 0:
                raise ValueError("incomplete route")
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise RoutingBadResponse("Malformed reply from the routing service.") from error
        return RoutingResult(coordinates, distance, duration)

    def _parse(self, status, headers, body, start, finish) -> RoutingResult:
        if status == 429:
            retry = str(headers.get("Retry-After", ""))
            raise RoutingUnavailable("Routing rate limit reached.",
                                     int(retry) if retry.isdigit() else 1)
        try:
            data = json.loads(body)
            code = data["code"]
            if code in ("NoRoute", "NoSegment"):  # arrives as HTTP 400
                raise RouteNotFound("No drivable route was found.")
            if status != 200 or code != "Ok":
                raise RoutingBadResponse("Unexpected reply from the routing service.")
            route = data["routes"][0]
            coordinates = [[float(x), float(y)] for x, y in route["geometry"]["coordinates"]]
            distance, duration = float(route["distance"]), float(route["duration"])
            snapped = [tuple(map(float, w["location"])) for w in data["waypoints"]]
            if len(coordinates) < 2 or len(snapped) != 2 or not distance >= 0:
                raise ValueError("incomplete route")
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise RoutingBadResponse("Malformed reply from the routing service.") from error

        far = [
            name
            for name, (lat, lon), road in zip(("start", "finish"), (start, finish), snapped)
            if haversine_miles((lon, lat), road) > self._max_snap
        ]
        if far:
            raise SnapTooFar(far, self._max_snap)
        return RoutingResult(coordinates, distance, duration)
