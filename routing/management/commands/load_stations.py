"""`manage.py load_stations`: import the fuel-price CSV."""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from routing.services.dataset import DatasetError, build_report, read_dataset
from routing.services.geocoding import GeocodingError
from routing.services.importer import ImportLocked, geocode, import_stations

SHOWN_ROWS = 10  # the full lists are stored on the run and written by --report


class Command(BaseCommand):
    """Import stations, or validate a file with --dry-run."""

    help = "Import fuel stations from the price CSV and print an import report."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--file", type=Path, default=settings.FUEL_PRICES_PATH)
        parser.add_argument("--report", type=Path, help="also write the full report as JSON")
        parser.add_argument("--dry-run", action="store_true", help="validate; write no data")
        parser.add_argument(
            "--no-preserve", action="store_true",
            help="re-import even if inputs are unchanged and do not keep earlier OSM "
                 "matches that the current inputs no longer reproduce",
        )

    def handle(self, *args, **options) -> None:
        try:
            if options["dry_run"]:
                dataset = read_dataset(options["file"])
                status, report = "dry run", build_report(dataset, geocode(dataset))
            else:
                run = import_stations(options["file"], preserve=not options["no_preserve"])
                status, report = run.status, run.report
        except (DatasetError, GeocodingError, ImportLocked, OSError) as error:
            raise CommandError(str(error)) from error

        if options["report"]:
            options["report"].write_text(json.dumps(report, indent=2), encoding="utf-8")
        shown = dict(report)
        for key in ("rejected_rows", "unresolved_stations"):
            if key in shown:
                shown[key] = shown[key][:SHOWN_ROWS]
        self.stdout.write(json.dumps({"status": status, "report": shown}, indent=2))
