"""Coordinate provenance, precision and routing eligibility (additive).

Existing rows keep their coordinates. They were all city-level, so they are marked
`city_centroid` and are not eligible for routing under the current policy.
"""

from django.db import migrations, models
from django.db.models import Q


def backfill(apps, schema_editor):
    station = apps.get_model("routing", "FuelStation")
    located = station.objects.exclude(geocode_status="unresolved")
    located.update(
        geocode_precision="city_centroid", geocode_method="gazetteer_city",
        geocode_provider="geonames-city",
    )
    station.objects.filter(geocode_status="unresolved").update(geocode_precision="none")


class Migration(migrations.Migration):

    dependencies = [("routing", "0001_initial")]

    operations = [
        migrations.AddField("importrun", "osm_sha256",
                            models.CharField(blank=True, max_length=64, null=True)),
        migrations.AddField("fuelstation", "geocode_precision", models.CharField(
            choices=[("override", "Override"), ("osm_point", "Osm Point"),
                     ("exit_inferred", "Exit Inferred"), ("city_centroid", "City Centroid"),
                     ("none", "None")], default="none", max_length=16)),
        migrations.AddField("fuelstation", "geocode_method",
                            models.CharField(blank=True, default="", max_length=24)),
        migrations.AddField("fuelstation", "geocode_provider",
                            models.CharField(blank=True, default="", max_length=40)),
        migrations.AddField("fuelstation", "geocode_source_version",
                            models.CharField(blank=True, default="", max_length=64)),
        migrations.AddField("fuelstation", "geocode_confidence",
                            models.FloatField(blank=True, null=True)),
        migrations.AddField("fuelstation", "geocode_input_hash",
                            models.CharField(blank=True, default="", max_length=64)),
        migrations.AddField("fuelstation", "normalized_address",
                            models.CharField(blank=True, default="", max_length=200)),
        migrations.AddField("fuelstation", "geocode_detail",
                            models.JSONField(blank=True, default=dict)),
        migrations.AddField("fuelstation", "geocoded_at",
                            models.DateTimeField(blank=True, null=True)),
        migrations.AddField("fuelstation", "routing_eligible",
                            models.BooleanField(default=False)),
        migrations.AlterField("fuelstation", "geocode_status", models.CharField(
            choices=[("matched", "Matched"), ("ambiguous", "Ambiguous"),
                     ("override", "Override"), ("unresolved", "Unresolved"),
                     ("osm_match", "Osm Match"), ("inferred_exit", "Inferred Exit")],
            max_length=16)),
        migrations.RemoveConstraint("fuelstation", "station_geocode_status_valid"),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AddConstraint("fuelstation", models.CheckConstraint(
            condition=Q(geocode_status__in=[
                "matched", "ambiguous", "override", "unresolved", "osm_match",
                "inferred_exit"]),
            name="station_geocode_status_valid")),
        migrations.AddConstraint("fuelstation", models.CheckConstraint(
            condition=Q(geocode_precision__in=[
                "override", "osm_point", "exit_inferred", "city_centroid", "none"]),
            name="station_geocode_precision_valid")),
        migrations.AddConstraint("fuelstation", models.CheckConstraint(
            condition=Q(routing_eligible=False) | Q(geocode_status__in=["override", "osm_match"]),
            name="station_eligible_needs_exact_source")),
    ]
