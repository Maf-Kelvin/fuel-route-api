"""Persistent data: cleaned stations and the history of imports.

Design: docs/DATABASE.md.
"""

from django.db import models
from django.db.models import F, Q


class ImportRun(models.Model):
    """One execution of the station import, successful or not."""

    class Status(models.TextChoices):
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        SKIPPED = "skipped"

    # Hashes are nullable so a run that fails early is still recorded.
    dataset_version = models.CharField(max_length=64, null=True, blank=True)
    file_sha256 = models.CharField(max_length=64, null=True, blank=True)
    gazetteer_sha256 = models.CharField(max_length=64, null=True, blank=True)
    overrides_sha256 = models.CharField(max_length=64, null=True, blank=True)
    boundary_sha256 = models.CharField(max_length=64, null=True, blank=True)
    import_logic_version = models.CharField(max_length=20)
    status = models.CharField(max_length=10, choices=Status.choices)
    report = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "import_run"
        indexes = [
            models.Index(fields=["status", "finished_at"], name="importrun_status_finished"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["running", "succeeded", "failed", "skipped"]),
                name="importrun_status_valid",
            ),
        ]


class FuelStationQuerySet(models.QuerySet):
    """Station queries."""

    def routable(self) -> "FuelStationQuerySet":
        """Stations that route planning may use; its only source of candidates.

        Ambiguous stations keep their coordinates for review, but are excluded
        because the chosen town may be wrong.
        """
        return self.filter(
            is_active=True,
            geocode_status__in=[
                FuelStation.GeocodeStatus.MATCHED,
                FuelStation.GeocodeStatus.OVERRIDE,
            ],
        )


class FuelStation(models.Model):
    """One US station, merged from all its rows in the source file."""

    class GeocodeStatus(models.TextChoices):
        MATCHED = "matched"
        AMBIGUOUS = "ambiguous"
        OVERRIDE = "override"
        UNRESOLVED = "unresolved"

    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=120)
    city = models.CharField(max_length=80)
    state = models.CharField(max_length=2)
    rack_id = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=8)
    price_min = models.DecimalField(max_digits=10, decimal_places=8)
    price_max = models.DecimalField(max_digits=10, decimal_places=8)
    observation_count = models.PositiveSmallIntegerField()
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    geocode_status = models.CharField(max_length=10, choices=GeocodeStatus.choices)
    is_active = models.BooleanField(default=True)
    import_run = models.ForeignKey(ImportRun, on_delete=models.PROTECT, related_name="stations")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = FuelStationQuerySet.as_manager()

    class Meta:
        db_table = "fuel_station"
        constraints = [
            models.CheckConstraint(condition=Q(opis_id__gt=0), name="station_opis_id_positive"),
            models.CheckConstraint(condition=Q(price__gt=0), name="station_price_positive"),
            models.CheckConstraint(
                condition=Q(price_min__lte=F("price")) & Q(price__lte=F("price_max")),
                name="station_price_within_range",
            ),
            models.CheckConstraint(
                condition=Q(observation_count__gte=1), name="station_has_observation"
            ),
            models.CheckConstraint(
                condition=Q(
                    geocode_status__in=["matched", "ambiguous", "override", "unresolved"]
                ),
                name="station_geocode_status_valid",
            ),
            # Coordinates are absent exactly when the station is unresolved.
            models.CheckConstraint(
                condition=Q(
                    geocode_status="unresolved", latitude__isnull=True, longitude__isnull=True
                )
                | (
                    ~Q(geocode_status="unresolved")
                    & Q(
                        latitude__isnull=False,
                        longitude__isnull=False,
                        latitude__gte=-90,
                        latitude__lte=90,
                        longitude__gte=-180,
                        longitude__lte=180,
                    )
                ),
                name="station_coordinates_match_status",
            ),
        ]
