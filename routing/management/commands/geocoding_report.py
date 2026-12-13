"""Print station geocoding coverage from the latest successful import (measured, not estimated)."""

import json

from django.core.management.base import BaseCommand, CommandError

from routing.models import FuelStation, ImportRun
from routing.services.dataset import COVERAGE_CATEGORIES


class Command(BaseCommand):
    help = "Show geocoding coverage by match category for the latest successful import."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="print the raw coverage section")
        parser.add_argument("--unresolved", type=int, default=0, metavar="N",
                            help="also list up to N unresolved stations")

    def handle(self, *args, **options):
        run = ImportRun.objects.filter(status=ImportRun.Status.SUCCEEDED).order_by(
            "-finished_at").first()
        if run is None or "geocoding" not in run.report:
            raise CommandError("No successful import with a geocoding report. "
                               "Run `manage.py load_stations` first.")
        coverage = run.report["geocoding"]
        if options["json"]:
            self.stdout.write(json.dumps(coverage, indent=2))
            return
        total = coverage["eligible_unique_stations"]
        self.stdout.write(f"Dataset {run.dataset_version[:12]}  OSM inputs {run.osm_sha256 or '-'}")
        self.stdout.write(f"Eligible unique US stations: {total}")
        for name in COVERAGE_CATEGORIES:
            entry = coverage["categories"][name]
            self.stdout.write(f"  {name:<26}{entry['count']:>7}  {entry['share'] * 100:6.2f}%")
        eligible = coverage["routing_eligible"]
        self.stdout.write(f"Eligible for route planning: {eligible['count']} "
                          f"({eligible['share'] * 100:.2f}%)")
        self.stdout.write(f"Conflicting claims: {coverage['conflicting_claims']}  "
                          f"preserved from earlier imports: "
                          f"{coverage['preserved_previous_coordinates']}  "
                          f"cache: {coverage.get('cache', {})}")
        self.stdout.write(f"Address forms: {coverage['address_forms']}")
        for note in coverage["notes"]:
            self.stdout.write(f"Note: {note}")
        if options["unresolved"]:
            rows = FuelStation.objects.filter(geocode_status="unresolved", is_active=True)
            for station in rows.order_by("opis_id")[: options["unresolved"]]:
                self.stdout.write(f"  unresolved {station.opis_id}: {station.name} | "
                                  f"{station.address} | {station.city}, {station.state}")
