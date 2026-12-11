"""Initial schema (written by hand; matches the models per makemigrations --check)."""

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import F, Q

ID = ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False,
                                verbose_name="ID"))


def _hash() -> models.CharField:
    return models.CharField(blank=True, max_length=64, null=True)


def _price() -> models.DecimalField:
    return models.DecimalField(decimal_places=8, max_digits=10)


class Migration(migrations.Migration):

    initial = True
    dependencies: list = []

    operations = [
        migrations.CreateModel(
            name="ImportRun",
            fields=[
                ID,
                ("dataset_version", _hash()),
                ("file_sha256", _hash()),
                ("gazetteer_sha256", _hash()),
                ("overrides_sha256", _hash()),
                ("boundary_sha256", _hash()),
                ("import_logic_version", models.CharField(max_length=20)),
                ("status", models.CharField(
                    choices=[("running", "Running"), ("succeeded", "Succeeded"),
                             ("failed", "Failed"), ("skipped", "Skipped")],
                    max_length=10)),
                ("report", models.JSONField(blank=True, default=dict)),
                ("started_at", models.DateTimeField(auto_now_add=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "db_table": "import_run",
                "indexes": [models.Index(fields=["status", "finished_at"],
                                         name="importrun_status_finished")],
                "constraints": [models.CheckConstraint(
                    condition=Q(status__in=["running", "succeeded", "failed", "skipped"]),
                    name="importrun_status_valid")],
            },
        ),
        migrations.CreateModel(
            name="FuelStation",
            fields=[
                ID,
                ("opis_id", models.PositiveIntegerField(unique=True)),
                ("name", models.CharField(max_length=120)),
                ("address", models.CharField(max_length=120)),
                ("city", models.CharField(max_length=80)),
                ("state", models.CharField(max_length=2)),
                ("rack_id", models.PositiveIntegerField()),
                ("price", _price()),
                ("price_min", _price()),
                ("price_max", _price()),
                ("observation_count", models.PositiveSmallIntegerField()),
                ("latitude", models.FloatField(blank=True, null=True)),
                ("longitude", models.FloatField(blank=True, null=True)),
                ("geocode_status", models.CharField(
                    choices=[("matched", "Matched"), ("ambiguous", "Ambiguous"),
                             ("override", "Override"), ("unresolved", "Unresolved")],
                    max_length=10)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("import_run", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="stations", to="routing.importrun")),
            ],
            options={
                "db_table": "fuel_station",
                "constraints": [
                    models.CheckConstraint(condition=Q(opis_id__gt=0),
                                           name="station_opis_id_positive"),
                    models.CheckConstraint(condition=Q(price__gt=0),
                                           name="station_price_positive"),
                    models.CheckConstraint(
                        condition=Q(price_min__lte=F("price")) & Q(price__lte=F("price_max")),
                        name="station_price_within_range"),
                    models.CheckConstraint(condition=Q(observation_count__gte=1),
                                           name="station_has_observation"),
                    models.CheckConstraint(
                        condition=Q(geocode_status__in=[
                            "matched", "ambiguous", "override", "unresolved"]),
                        name="station_geocode_status_valid"),
                    models.CheckConstraint(
                        condition=Q(geocode_status="unresolved", latitude__isnull=True,
                                    longitude__isnull=True)
                        | (~Q(geocode_status="unresolved")
                           & Q(latitude__isnull=False, longitude__isnull=False,
                               latitude__gte=-90, latitude__lte=90,
                               longitude__gte=-180, longitude__lte=180)),
                        name="station_coordinates_match_status"),
                ],
            },
        ),
    ]
