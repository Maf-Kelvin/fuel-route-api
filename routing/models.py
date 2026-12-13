"""Persistent data: cleaned stations and the history of imports.

Design: docs/DATABASE.md.
"""

from django.conf import settings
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
    osm_sha256 = models.CharField(max_length=64, null=True, blank=True)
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

        Policy (docs/DATA-INTEGRATION.md, section 5): only stations whose
        coordinate came from a verified station-ID override or a high-confidence
        individual OSM match are eligible (`routing_eligible`). Inferred exit
        positions, city-level approximations, ambiguous and unresolved stations
        are not. `ALLOW_CITY_LEVEL_ROUTING` re-admits city-level positions for
        legacy use; they stay labelled as approximations.
        """
        eligible = Q(routing_eligible=True)
        if settings.ALLOW_CITY_LEVEL_ROUTING:
            eligible |= Q(
                geocode_precision=FuelStation.Precision.CITY_CENTROID,
                geocode_status__in=[
                    FuelStation.GeocodeStatus.MATCHED,
                    FuelStation.GeocodeStatus.OVERRIDE,
                ],
            )
        return self.filter(eligible, is_active=True)


class FuelStation(models.Model):
    """One US station, merged from all its rows in the source file."""

    class GeocodeStatus(models.TextChoices):
        # "matched" is the historical name for a city-level gazetteer match.
        # `geocode_precision` is the authoritative description of the coordinate.
        MATCHED = "matched"
        AMBIGUOUS = "ambiguous"
        OVERRIDE = "override"
        UNRESOLVED = "unresolved"
        OSM_MATCH = "osm_match"
        INFERRED_EXIT = "inferred_exit"

    class Precision(models.TextChoices):
        OVERRIDE = "override"  # verified, keyed by station ID
        OSM_POINT = "osm_point"  # an individual OSM fuel feature
        EXIT_INFERRED = "exit_inferred"  # inferred from a motorway exit; not exact
        CITY_CENTROID = "city_centroid"  # centre of the named place; not the station
        NONE = "none"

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
    geocode_status = models.CharField(max_length=16, choices=GeocodeStatus.choices)
    geocode_precision = models.CharField(
        max_length=16, choices=Precision.choices, default=Precision.NONE
    )
    geocode_method = models.CharField(max_length=24, blank=True, default="")
    geocode_provider = models.CharField(max_length=40, blank=True, default="")
    geocode_source_version = models.CharField(max_length=64, blank=True, default="")
    geocode_confidence = models.FloatField(null=True, blank=True)
    geocode_input_hash = models.CharField(max_length=64, blank=True, default="")
    normalized_address = models.CharField(max_length=200, blank=True, default="")
    geocode_detail = models.JSONField(default=dict, blank=True)
    geocoded_at = models.DateTimeField(null=True, blank=True)
    routing_eligible = models.BooleanField(default=False)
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
                    geocode_status__in=[
                        "matched", "ambiguous", "override", "unresolved",
                        "osm_match", "inferred_exit",
                    ]
                ),
                name="station_geocode_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    geocode_precision__in=[
                        "override", "osm_point", "exit_inferred", "city_centroid", "none",
                    ]
                ),
                name="station_geocode_precision_valid",
            ),
            # Only exact sources may be eligible for fuel-stop optimization.
            models.CheckConstraint(
                condition=Q(routing_eligible=False)
                | Q(geocode_status__in=["override", "osm_match"]),
                name="station_eligible_needs_exact_source",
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
