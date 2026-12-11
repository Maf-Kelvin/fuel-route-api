"""Connect the planner to Django: ORM, cache and settings."""

from __future__ import annotations

import logging
import threading
from functools import lru_cache

from django.conf import settings
from django.core.cache import cache

from routing.models import FuelStation, ImportRun
from routing.services.geocoding import Gazetteer
from routing.services.importer import VERSION_CACHE_KEY, VERSION_CACHE_SECONDS
from routing.services.locations import Boundary, LocationResolver
from routing.services.osrm import OsrmClient, RateLimiter
from routing.services.planner import (
    CacheService, Config, Planner, PlanningError, Reference, StationRecord,
)
from routing.services.station_index import StationIndex

logger = logging.getLogger(__name__)


class DjangoData:
    """Stations and reference files, reloaded when the dataset version changes."""

    def __init__(self) -> None:
        self._reference: Reference | None = None
        self._lock = threading.Lock()

    def _version(self) -> str:
        try:
            version = cache.get(VERSION_CACHE_KEY)
        except Exception:
            version = None
        if not version:
            version = (
                ImportRun.objects.filter(status=ImportRun.Status.SUCCEEDED)
                .order_by("-finished_at")
                .values_list("dataset_version", flat=True)
                .first()
            )
            if version:
                try:
                    cache.set(VERSION_CACHE_KEY, version, VERSION_CACHE_SECONDS)
                except Exception:
                    logger.warning("Cache unavailable; dataset version not cached.")
        if not version:
            raise PlanningError("STATION_DATA_UNAVAILABLE", "Station data has not been imported.")
        return version

    def current(self) -> Reference:
        version = self._version()
        with self._lock:
            if self._reference is None or self._reference.version != version:
                stations = [
                    StationRecord(*row)
                    for row in FuelStation.objects.routable().order_by("opis_id").values_list(
                        "opis_id", "name", "address", "city", "state",
                        "latitude", "longitude", "price",
                    )
                ]
                resolver = LocationResolver(
                    Gazetteer.load(settings.GAZETTEER_PATH, settings.OVERRIDES_PATH),
                    Boundary.load(settings.BOUNDARY_PATH),
                )
                self._reference = Reference(version, stations, StationIndex(stations), resolver)
            return self._reference


def build_router() -> OsrmClient:
    """Separate so tests can substitute a fake provider."""
    return OsrmClient(
        settings.OSRM_BASE_URL, RateLimiter(cache.add),
        connect_timeout=settings.OSRM_CONNECT_TIMEOUT,
        read_timeout=settings.OSRM_READ_TIMEOUT,
    )


@lru_cache(maxsize=1)
def get_planner() -> Planner:
    """One planner per process."""
    config = Config(
        settings.CORRIDOR_MILES, settings.ORIGIN_RADIUS_MILES, settings.PASS_RECEDE_MILES,
        settings.INITIAL_FILL_POLICY, settings.PLAN_CACHE_TTL,
    )
    return Planner(DjangoData(), build_router(), CacheService(cache), config)
