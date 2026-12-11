"""OSRM client: one routing call, bounded retries, a shared rate limit."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Mapping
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
    ) -> None:
        self._base_url, self._limiter, self._transport = base_url.rstrip("/"), limiter, transport
        self._connect, self._read, self._budget = connect_timeout, read_timeout, deadline
        self._attempts, self._max_snap = attempts, max_snap_miles
        self._sleep, self._clock = sleep, clock

    def route(self, start: tuple[float, float], finish: tuple[float, float]) -> RoutingResult:
        """Route between two (latitude, longitude) points."""
        pairs = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in (start, finish))
        url = (f"{self._base_url}/route/v1/driving/{pairs}"
               "?overview=full&geometries=geojson&steps=false&alternatives=false")
        deadline = self._clock() + self._budget
        for attempt in range(1, self._attempts + 1):
            self._limiter.acquire(deadline)  # every attempt takes its own token
            remaining = max(deadline - self._clock(), 0.1)
            try:
                status, headers, body = self._transport(
                    url, (min(self._connect, remaining), min(self._read, remaining))
                )
            except TransportTimeout as error:
                raise RoutingTimeout("The routing service timed out.") from error
            except TransportConnectionError:
                status, headers, body = None, {}, b""
            if status is not None and status not in RETRY_STATUSES:
                return self._parse(status, headers, body, start, finish)
            delay = 2 ** (attempt - 1) + random.random() / 4
            if attempt == self._attempts or self._clock() + delay >= deadline:
                break
            self._sleep(delay)
        raise RoutingUnavailable("The routing service is temporarily unavailable.")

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
