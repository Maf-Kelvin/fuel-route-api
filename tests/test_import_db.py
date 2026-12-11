"""Import workflow and database constraints against the db_test PostgreSQL."""

from decimal import Decimal

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction

from routing.models import FuelStation, ImportRun
from routing.services import importer
from routing.services.dataset import DatasetError

pytestmark = pytest.mark.django_db(transaction=True)

FIRST = "1,Alpha,I-1 EXIT 1,Town,TX,10,3.00"
SECOND = "2,Beta,I-1 EXIT 2,Town,TX,10,3.10"
Status = ImportRun.Status


def test_import_writes_stations_and_report(write_csv):
    run = importer.import_stations(write_csv(FIRST, SECOND, "3,C,Rd,Town,ON,10,3.0"))
    assert run.status == Status.SUCCEEDED
    assert run.report["rows"] == {
        "read": 3, "accepted_us": 2, "excluded_non_us": 1, "rejected": 0,
    }
    station = FuelStation.objects.get(opis_id=1)
    assert station.price == Decimal("3.00")
    assert station.latitude is None
    assert station.geocode_status == FuelStation.GeocodeStatus.UNRESOLVED


def test_gazetteer_geocodes_and_changes_the_version(write_csv, settings):
    path = write_csv(FIRST, SECOND.replace("Town", "Nowhere"))
    first = importer.import_stations(path)
    settings.GAZETTEER_PATH.write_text(
        "geonameid,name,ascii_name,state,latitude,longitude,population\n"
        "1,Town,Town,TX,30.5,-97.5,100\n",
        encoding="utf-8",
    )
    second = importer.import_stations(path)
    assert (second.status, second.dataset_version != first.dataset_version) == (
        Status.SUCCEEDED, True,
    )
    assert FuelStation.objects.get(opis_id=1).latitude == 30.5
    assert FuelStation.objects.get(opis_id=2).latitude is None
    assert second.report["stations"]["geocoding_rate"] == 0.5


def test_routable_excludes_ambiguous_unresolved_and_inactive(write_csv, settings):
    settings.GAZETTEER_PATH.write_text(
        "geonameid,name,ascii_name,state,latitude,longitude,population\n"
        "1,Town,Town,TX,30.5,-97.5,100\n"
        "2,Twin,Twin,TX,31.0,-97.0,100\n"
        "3,Twin,Twin,TX,32.0,-96.0,5\n",
        encoding="utf-8",
    )
    rows = [FIRST, SECOND.replace("Town", "Twin"), "3,C,Rd,Nowhere,TX,10,3.0",
            "4,D,Rd,Town,TX,10,3.0"]
    run = importer.import_stations(write_csv(*rows))
    stations = run.report["stations"]
    assert (stations["matched"], stations["ambiguous"], stations["unresolved"]) == (2, 1, 1)
    assert sorted(FuelStation.objects.routable().values_list("opis_id", flat=True)) == [1, 4]

    FuelStation.objects.filter(opis_id=4).update(is_active=False)
    assert list(FuelStation.objects.routable().values_list("opis_id", flat=True)) == [1]


def test_unchanged_inputs_are_skipped(write_csv):
    path = write_csv(FIRST)
    importer.import_stations(path)
    before = FuelStation.objects.get().updated_at
    assert importer.import_stations(path).status == Status.SKIPPED
    assert FuelStation.objects.get().updated_at == before


def test_new_file_updates_and_deactivates(write_csv):
    importer.import_stations(write_csv(FIRST, SECOND))
    created = FuelStation.objects.get(opis_id=1).created_at
    importer.import_stations(write_csv("1,Alpha,I-1 EXIT 1,Town,TX,10,2.50", name="new.csv"))
    station = FuelStation.objects.get(opis_id=1)
    assert (station.price, station.created_at) == (Decimal("2.50"), created)
    assert FuelStation.objects.get(opis_id=2).is_active is False


def test_changing_back_to_an_older_file_imports_again(write_csv):
    old = write_csv(FIRST)
    importer.import_stations(old)
    importer.import_stations(write_csv(SECOND, name="new.csv"))
    assert importer.import_stations(old).status == Status.SUCCEEDED


def test_failure_rolls_back_stations_and_keeps_the_run(write_csv, monkeypatch):
    importer.import_stations(write_csv(FIRST))
    real_save = importer._save_stations

    def save_then_fail(*args):
        real_save(*args)
        raise RuntimeError("boom")

    monkeypatch.setattr(importer, "_save_stations", save_then_fail)
    with pytest.raises(RuntimeError):
        importer.import_stations(write_csv(SECOND, name="new.csv"))

    assert list(FuelStation.objects.values_list("opis_id", "is_active")) == [(1, True)]
    failed = ImportRun.objects.get(status=Status.FAILED)
    assert failed.report["stage"] == "writing stations"
    assert "boom" in failed.report["error"]


def test_file_with_no_eligible_station_changes_nothing(write_csv):
    importer.import_stations(write_csv(FIRST))
    with pytest.raises(DatasetError):
        importer.import_stations(write_csv("3,C,Rd,Town,ON,10,3.0", name="ca.csv"))
    assert FuelStation.objects.get().is_active is True


def test_stale_running_run_is_closed(write_csv):
    stale = ImportRun.objects.create(status=Status.RUNNING, import_logic_version="1")
    importer.import_stations(write_csv(FIRST))
    stale.refresh_from_db()
    assert stale.status == Status.FAILED


def test_concurrent_import_is_refused(write_csv):
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [importer.LOCK_KEY])
        with pytest.raises(importer.ImportLocked):
            importer.import_stations(write_csv(FIRST))
    finally:
        other.close()
    assert ImportRun.objects.count() == 0


def test_dry_run_writes_nothing(write_csv, capsys):
    call_command("load_stations", file=write_csv(FIRST), dry_run=True)
    assert '"dry run"' in capsys.readouterr().out
    assert ImportRun.objects.count() == 0
    assert FuelStation.objects.count() == 0


def test_supplied_file_imports_all_stations(settings):
    run = importer.import_stations(settings.FUEL_PRICES_PATH)
    assert run.status == Status.SUCCEEDED
    assert FuelStation.objects.filter(is_active=True).count() == 6626


@pytest.mark.parametrize(
    "change",
    [
        {"price": 0},
        {"price_max": Decimal("1.00")},
        {"observation_count": 0},
        {"latitude": 30.0},
        {"geocode_status": "matched"},
        {"geocode_status": "matched", "latitude": 91.0, "longitude": 0.0},
        {"geocode_status": "guessed"},
    ],
)
def test_constraints_reject_invalid_rows(write_csv, change):
    importer.import_stations(write_csv(FIRST))
    with pytest.raises(IntegrityError), transaction.atomic():
        FuelStation.objects.update(**change)
