"""Write a dataset to PostgreSQL, auditably and all-or-nothing.

Workflow: docs/DATA-INTEGRATION.md, section 7.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

from routing.models import FuelStation, ImportRun
from routing.services.dataset import Dataset, DatasetError, build_report, read_dataset
from routing.services.geocoding import Gazetteer, Location, load_station_overrides
from routing.services.station_geocoder import (
    GeocodeConfig, GeocodeResults, OsmData, StationGeocoder,
)
from routing.services.versioning import IMPORT_LOGIC_VERSION, dataset_version, file_sha256

logger = logging.getLogger(__name__)

LOCK_KEY = 7_305_001  # arbitrary, fixed: identifies "station import" in pg locks
VERSION_CACHE_KEY = "dataset_version"
VERSION_CACHE_SECONDS = 60
UPDATE_FIELDS = [
    "name", "address", "city", "state", "rack_id", "price", "price_min", "price_max",
    "observation_count", "latitude", "longitude", "geocode_status", "geocode_precision",
    "geocode_method", "geocode_provider", "geocode_source_version", "geocode_confidence",
    "geocode_input_hash", "normalized_address", "geocode_detail", "geocoded_at",
    "routing_eligible", "is_active", "import_run", "updated_at",
]


class ImportLocked(Exception):
    """Another import is running."""


@contextmanager
def _import_lock() -> Iterator[None]:
    """Session-level lock, so it spans the run record and the data transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_KEY])
        if not cursor.fetchone()[0]:
            raise ImportLocked("Another station import is in progress.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK_KEY])


def geocoder_config() -> GeocodeConfig:
    return GeocodeConfig(
        min_confidence=settings.GEOCODE_MIN_CONFIDENCE,
        candidate_radius_miles=settings.GEOCODE_CANDIDATE_RADIUS_MILES,
        exit_radius_miles=settings.GEOCODE_EXIT_RADIUS_MILES,
    )


def osm_hash() -> str:
    """Hash of the OSM extracts; the empty-file hash when they are absent."""
    both = file_sha256(settings.OSM_FUEL_PATH) + file_sha256(settings.OSM_JUNCTIONS_PATH)
    return hashlib.sha256(both.encode()).hexdigest()


def _previous_locations(ids: list[int]) -> dict[int, Location]:
    """Stored results, reconstructed so the cache can compare input hashes."""
    rows = FuelStation.objects.filter(opis_id__in=ids).exclude(geocode_input_hash="")
    return {
        row.opis_id: Location(
            row.geocode_status, row.latitude, row.longitude, row.geocode_precision,
            row.geocode_method, row.geocode_provider, row.geocode_confidence,
            row.routing_eligible, row.geocode_detail or {}, row.geocode_input_hash,
            row.normalized_address, row.geocode_source_version,
        )
        for row in rows
    }


def geocode(dataset: Dataset, previous: dict[int, Location] | None = None,
            preserve: bool = True) -> GeocodeResults:
    """Locate every station from the offline reference files.

    Order: verified station override, individual OSM match, inferred exit,
    city-level fallback. `previous` enables the per-station cache and the
    protection of earlier verified coordinates.
    """
    gazetteer = Gazetteer.load(settings.GAZETTEER_PATH, None)  # city overrides are retired
    if not len(gazetteer):
        logger.warning("No gazetteer found; stations without an OSM match will be unresolved.")
    osm = OsmData.load(settings.OSM_FUEL_PATH, settings.OSM_JUNCTIONS_PATH)
    if not osm:
        logger.warning("No OSM fuel extract found; only overrides and city-level positions.")
    geocoder = StationGeocoder(
        gazetteer, load_station_overrides(settings.OVERRIDES_PATH), osm, geocoder_config(),
        gazetteer_hash=file_sha256(settings.GAZETTEER_PATH),
    )
    return geocoder.locate_all(dataset.stations, previous, preserve)


def _save_stations(dataset: Dataset, run: ImportRun, locations: dict[int, Location]) -> None:
    """Upsert by station ID and deactivate stations that left the file."""
    now = timezone.now()
    FuelStation.objects.bulk_create(
        [
            FuelStation(
                **vars(station),
                geocode_status=locations[station.opis_id].status,
                latitude=locations[station.opis_id].latitude,
                longitude=locations[station.opis_id].longitude,
                geocode_precision=locations[station.opis_id].precision,
                geocode_method=locations[station.opis_id].method,
                geocode_provider=locations[station.opis_id].provider,
                geocode_source_version=locations[station.opis_id].source_version,
                geocode_confidence=locations[station.opis_id].confidence,
                geocode_input_hash=locations[station.opis_id].input_hash,
                normalized_address=locations[station.opis_id].normalized_address,
                geocode_detail=locations[station.opis_id].detail,
                geocoded_at=now,
                routing_eligible=locations[station.opis_id].eligible,
                is_active=True,
                import_run=run,
            )
            for station in dataset.stations
        ],
        batch_size=1000,
        update_conflicts=True,
        unique_fields=["opis_id"],
        update_fields=UPDATE_FIELDS,
    )
    present = [station.opis_id for station in dataset.stations]
    FuelStation.objects.filter(is_active=True).exclude(opis_id__in=present).update(
        is_active=False, updated_at=now
    )


def _publish_version(version: str) -> None:
    """Best effort: if Redis is down, the old value expires within a minute."""
    try:
        cache.set(VERSION_CACHE_KEY, version, VERSION_CACHE_SECONDS)
    except Exception:  # the import has already committed and must not fail now
        logger.warning("Could not publish the dataset version to the cache.", exc_info=True)


def import_stations(path: Path, preserve: bool = True) -> ImportRun:
    """Import a file and return its run record.

    Raises ImportLocked, or the original error after recording a failed run.
    """
    with _import_lock():
        # Holding the lock means any "running" row was left by a crashed process.
        ImportRun.objects.filter(status=ImportRun.Status.RUNNING).update(
            status=ImportRun.Status.FAILED,
            finished_at=timezone.now(),
            report={"stage": "unknown", "error": "Interrupted before completion."},
        )
        run = ImportRun.objects.create(
            status=ImportRun.Status.RUNNING, import_logic_version=IMPORT_LOGIC_VERSION
        )
        stage = "hashing inputs"
        try:
            if not Path(path).is_file():
                raise DatasetError(f"file not found: {path}")
            run.file_sha256 = file_sha256(path)
            run.gazetteer_sha256 = file_sha256(settings.GAZETTEER_PATH)
            run.overrides_sha256 = file_sha256(settings.OVERRIDES_PATH)
            run.boundary_sha256 = file_sha256(settings.BOUNDARY_PATH)
            run.osm_sha256 = osm_hash()
            run.dataset_version = dataset_version(
                file_hash=run.file_sha256,
                gazetteer_hash=run.gazetteer_sha256,
                overrides_hash=run.overrides_sha256,
                boundary_hash=run.boundary_sha256,
                osm_hash=run.osm_sha256,
                geocoder_config=repr(sorted(vars(geocoder_config()).items())),
            )
            run.save()

            latest = (
                ImportRun.objects.filter(status=ImportRun.Status.SUCCEEDED)
                .order_by("-finished_at")
                .first()
            )
            if preserve and latest and latest.dataset_version == run.dataset_version:
                run.status = ImportRun.Status.SKIPPED
                run.report = {"reason": "Inputs unchanged since the last successful import."}
                run.finished_at = timezone.now()
                run.save()
                return run

            with transaction.atomic():
                stage = "reading file"
                dataset = read_dataset(path)
                if dataset.sha256 != run.file_sha256:
                    raise DatasetError("file changed while it was being imported")
                # An empty result would deactivate every station.
                if not dataset.stations:
                    raise DatasetError("no eligible US stations in the file")
                stage = "geocoding"
                previous = (_previous_locations([s.opis_id for s in dataset.stations])
                            if preserve else {})  # --no-preserve recomputes everything
                locations = geocode(dataset, previous, preserve)
                stage = "writing stations"
                _save_stations(dataset, run, locations)
                run.status = ImportRun.Status.SUCCEEDED
                run.report = build_report(dataset, locations)
                run.report["geocoding"]["cache"] = locations.stats
                run.finished_at = timezone.now()
                run.save()
        except Exception as error:
            # Outside the rolled-back transaction, so the failure stays on record.
            ImportRun.objects.filter(pk=run.pk).update(
                status=ImportRun.Status.FAILED,
                finished_at=timezone.now(),
                report={"stage": stage, "error": f"{type(error).__name__}: {error}"},
            )
            raise
        _publish_version(run.dataset_version)
        return run
