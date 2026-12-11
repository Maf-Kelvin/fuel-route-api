"""Shared fixtures for database tests."""

import pytest

HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"


@pytest.fixture(autouse=True)
def isolated_reference_files(settings, tmp_path):
    """Keep tests independent of whatever gazetteer exists in data/."""
    settings.GAZETTEER_PATH = tmp_path / "us_places.csv"
    settings.OVERRIDES_PATH = tmp_path / "geocode_overrides.csv"


@pytest.fixture
def write_csv(tmp_path):
    """Write rows to a temporary CSV and return its path."""

    def write(*rows: str, name: str = "prices.csv"):
        path = tmp_path / name
        path.write_text(HEADER + "".join(f"{row}\n" for row in rows), encoding="utf-8")
        return path

    return write
