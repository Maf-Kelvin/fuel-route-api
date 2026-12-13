"""Offline geocoding of (city, state) against a reduced GeoNames file.

Plain Python, so it can be tested without Django. Positions are city-level
approximations, and a place that cannot be matched stays unresolved.
Rules: docs/DATA-INTEGRATION.md, section 5.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

GAZETTEER_COLUMNS = ("geonameid", "name", "ascii_name", "state", "latitude",
                     "longitude", "population")
OVERRIDE_COLUMNS = ("city", "state", "latitude", "longitude", "source")  # legacy, Gazetteer only
STATION_OVERRIDE_COLUMNS = ("opis_id", "latitude", "longitude", "source", "verified_by")
ABBREVIATIONS = {"st": "saint", "ft": "fort", "mt": "mount"}


class GeocodingError(Exception):
    """A reference file is malformed."""


@dataclass(frozen=True)
class Location:
    """Coordinates and how they were obtained.

    `precision` says what the coordinate is (docs/DATA-INTEGRATION.md, section 5):
    override | osm_point | exit_inferred | city_centroid | none. A bare
    `Location("matched", lat, lon)` is a city-level gazetteer match.
    """

    status: str  # matched | ambiguous | override | unresolved | osm_match | inferred_exit
    latitude: float | None = None
    longitude: float | None = None
    precision: str = ""
    method: str = ""
    provider: str = ""
    confidence: float | None = None
    eligible: bool = False  # may route planning use this station?
    detail: dict = field(default_factory=dict, compare=False)
    input_hash: str = ""
    normalized_address: str = ""
    source_version: str = ""

    def __post_init__(self) -> None:
        if not self.precision:
            if self.status == "unresolved":
                precision = "none"
            elif self.status == "override":
                precision = "city_centroid"  # a city-keyed override is still city-level
            else:
                precision = "city_centroid"
            object.__setattr__(self, "precision", precision)
        if not self.method and self.precision == "city_centroid":
            object.__setattr__(self, "method", "gazetteer_city")
            object.__setattr__(self, "provider", self.provider or "geonames-city")


@dataclass(frozen=True)
class StationOverride:
    """A manually verified coordinate for one station ID."""

    opis_id: int
    latitude: float
    longitude: float
    source: str
    verified_by: str


UNRESOLVED = Location("unresolved")


def normalize_name(name: str) -> str:
    """Comparable form: no case, accents or punctuation; abbreviations expanded."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    plain = re.sub(r"[.'\u2019]", "", plain)
    words = re.sub(r"[^a-z0-9]+", " ", plain).split()
    return " ".join(ABBREVIATIONS.get(word, word) for word in words)


def _rows(path: Path, columns: tuple[str, ...]) -> Iterable[dict[str, str]]:
    """Yield CSV rows after checking that the needed columns exist."""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in columns if c not in (reader.fieldnames or [])]
        if missing:
            raise GeocodingError(f"{Path(path).name} is missing columns: {', '.join(missing)}")
        yield from reader


def _coordinates(row: dict[str, str], path: Path) -> tuple[float, float]:
    """Parse and range-check a coordinate pair."""
    try:
        latitude, longitude = float(row["latitude"]), float(row["longitude"])
    except (TypeError, ValueError):
        raise GeocodingError(f"{Path(path).name} has an invalid coordinate") from None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise GeocodingError(f"{Path(path).name} has a coordinate out of range")
    return latitude, longitude


class Gazetteer:
    """In-memory place lookup, with manual overrides taking priority."""

    def __init__(self) -> None:
        # key -> (place count, best (rank, latitude, longitude))
        self._places: dict[tuple[str, str], tuple[set[str], tuple]] = {}
        self._overrides: dict[tuple[str, str], Location] = {}
        # Same places keyed without spaces: "Mc Calla" finds "McCalla".
        self._compact: dict[tuple[str, str], tuple[set[str], tuple]] = {}

    @classmethod
    def load(cls, gazetteer: Path | None, overrides: Path | None = None) -> "Gazetteer":
        """Read the files that exist. An absent file contributes nothing."""
        instance = cls()
        if gazetteer and Path(gazetteer).is_file():
            instance._load_places(Path(gazetteer))
        if overrides and Path(overrides).is_file():
            instance._load_overrides(Path(overrides))
        return instance

    def __len__(self) -> int:
        return len(self._places)

    def _load_places(self, path: Path) -> None:
        ids: dict[tuple[str, str], set[str]] = defaultdict(set)
        best: dict[tuple[str, str], tuple] = {}
        for row in _rows(path, GAZETTEER_COLUMNS):
            latitude, longitude = _coordinates(row, path)
            # Most populous first, then lowest ID, so the choice is repeatable.
            rank = (-int(row["population"] or 0), int(row["geonameid"]))
            for name in {normalize_name(row["name"]), normalize_name(row["ascii_name"])}:
                if not name:
                    continue
                key = (name, row["state"])
                ids[key].add(row["geonameid"])
                if key not in best or rank < best[key][0]:
                    best[key] = (rank, latitude, longitude)
        self._places = {key: (ids[key], best[key]) for key in best}
        for (name, state), (place_ids, place) in self._places.items():
            key = (name.replace(" ", ""), state)
            known_ids, known = self._compact.get(key, (set(), place))
            self._compact[key] = (known_ids | place_ids, min(known, place))

    def _load_overrides(self, path: Path) -> None:
        for row in _rows(path, OVERRIDE_COLUMNS):
            if not row["source"].strip():
                raise GeocodingError("every override needs a source")
            key = (normalize_name(row["city"]), row["state"].strip())
            self._overrides[key] = Location("override", *_coordinates(row, path))

    def lookup(self, city: str, state: str) -> Location:
        """Find a place. Several candidates give 'ambiguous', none 'unresolved'."""
        key = (normalize_name(city), state)
        if key in self._overrides:
            return self._overrides[key]
        # The exact name wins; spacing is ignored only when it finds nothing.
        found = self._places.get(key) or self._compact.get((key[0].replace(" ", ""), state))
        if not found:
            return UNRESOLVED
        ids, (_, latitude, longitude) = found
        return Location("ambiguous" if len(ids) > 1 else "matched", latitude, longitude)


def load_station_overrides(path: Path | None) -> dict[int, StationOverride]:
    """Read verified per-station coordinates. An absent file means no overrides.

    Columns: opis_id,latitude,longitude,source,verified_by. Every row needs a
    source and a verifier, because an override bypasses all automated checks.
    The old city/state format is refused rather than silently reinterpreted.
    """
    if not path or not Path(path).is_file():
        return {}
    found: dict[int, StationOverride] = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        if "city" in header and "opis_id" not in header:
            raise GeocodingError(
                f"{Path(path).name} uses the retired city/state format; "
                "overrides are now keyed by opis_id (docs/DATA-INTEGRATION.md)"
            )
        missing = [c for c in STATION_OVERRIDE_COLUMNS if c not in header]
        if missing:
            raise GeocodingError(f"{Path(path).name} is missing columns: {', '.join(missing)}")
        for row in reader:
            if not any((value or "").strip() for value in row.values()):
                continue
            try:
                ident = int(row["opis_id"])
            except (TypeError, ValueError):
                raise GeocodingError(
                    f"override has an invalid opis_id: {row['opis_id']!r}") from None
            if not row["source"].strip() or not row["verified_by"].strip():
                raise GeocodingError(f"override {ident} needs a source and verified_by")
            if ident in found:
                raise GeocodingError(f"duplicate override for station {ident}")
            latitude, longitude = _coordinates(row, path)
            if not (24 <= latitude <= 50 and -125 <= longitude <= -66):
                raise GeocodingError(f"override {ident} lies outside the contiguous US")
            found[ident] = StationOverride(
                ident, latitude, longitude, row["source"].strip(), row["verified_by"].strip()
            )
    return found
