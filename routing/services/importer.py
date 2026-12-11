"""Write a dataset to PostgreSQL, auditably and all-or-nothing.

Workflow: docs/DATA-INTEGRATION.md, section 7.
"""

from __future__ import annotations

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
from routing.services.geocoding import Gazetteer, Location
from routing.services.versioning import IMPORT_LOGIC_VERSION, dataset_version, file_sha256

logger = logging.getLogger(__name__)

LOCK_KEY = 7_305_001  # arbitrary, fixed: identifies "station import" in pg locks
VERSION_CACHE_KEY = "dataset_version"
VERSION_CACHE_SECONDS = 60
UPDATE_FIELDS = [
    "name", "address", "city", "state", "rack_id", "price", "price_min", "price_max",
    "observation_count", "latitude", "longitude", "geocode_status", "is_active",
    "import_run", "updated_at",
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


def geocode(dataset: Dataset) -> dict[int, Location]:
    """Locate every station from the offline reference files."""
    gazetteer = Gazetteer.load(settings.GAZETTEER_PATH, settings.OVERRIDES_PATH)
    if not len(gazetteer):
        logger.warning("No gazetteer found; stations will be unresolved.")
    return {s.opis_id: gazetteer.lookup(s.city, s.state) for s in dataset.stations}


def _save_stations(dataset: Dataset, run: ImportRun, locations: dict[int, Location]) -> None:
    """Upsert by station ID and deactivate stations that left the file."""
    FuelStation.objects.bulk_create(
        [
            FuelStation(
                **vars(station),
                geocode_status=locations[station.opis_id].status,
                latitude=locations[station.opis_id].latitude,
                longitude=locations[station.opis_id].longitude,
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
        is_active=False, updated_at=timezone.now()
    )


def _publish_version(version: str) -> None:
    """Best effort: if Redis is down, the old value expires within a minute."""
    try:
        cache.set(VERSION_CACHE_KEY, version, VERSION_CACHE_SECONDS)
    except Exception:  # the import has already committed and must not fail now
        logger.warning("Could not publish the dataset version to the cache.", exc_info=True)


def import_stations(path: Path) -> ImportRun:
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
            run.dataset_version = dataset_version(
                file_hash=run.file_sha256,
                gazetteer_hash=run.gazetteer_sha256,
                overrides_hash=run.overrides_sha256,
                boundary_hash=run.boundary_sha256,
            )
            run.save()

            latest = (
                ImportRun.objects.filter(status=ImportRun.Status.SUCCEEDED)
                .order_by("-finished_at")
                .first()
            )
            if latest and latest.dataset_version == run.dataset_version:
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
                locations = geocode(dataset)
                stage = "writing stations"
                _save_stations(dataset, run, locations)
                run.status = ImportRun.Status.SUCCEEDED
                run.report = build_report(dataset, locations)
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
