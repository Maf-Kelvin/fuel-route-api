"""Turn a request location ("City, ST" or "lat,lon") into coordinates."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from routing.services.geocoding import Gazetteer

CONTIGUOUS_STATES = frozenset(
    "AL AZ AR CA CO CT DE DC FL GA ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE "
    "NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
COORDINATES = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
# No digits in the city, so street addresses are refused.
CITY_STATE = re.compile(r"^\s*([^,\d]{1,80}?)\s*,\s*([A-Za-z]{2})\s*$")


class LocationError(Exception):
    """`code` is the API error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Boundary:
    """US outline as polygons of rings, tested with the even-odd rule."""

    def __init__(self, polygons: Sequence[Sequence[Sequence[Sequence[float]]]]) -> None:
        self._polygons = []
        for rings in polygons:
            xs, ys = [p[0] for p in rings[0]], [p[1] for p in rings[0]]
            self._polygons.append(((min(xs), min(ys), max(xs), max(ys)), rings))

    @classmethod
    def load(cls, path: Path) -> "Boundary | None":
        """Read a GeoJSON MultiPolygon, or None if the file is absent."""
        if not Path(path).is_file():
            return None
        return cls(json.loads(Path(path).read_text(encoding="utf-8"))["coordinates"])

    def contains(self, latitude: float, longitude: float) -> bool:
        for (west, south, east, north), rings in self._polygons:
            if not (west <= longitude <= east and south <= latitude <= north):
                continue
            inside = False
            for ring in rings:
                for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
                    if (y1 > latitude) != (y2 > latitude):
                        if longitude < x1 + (latitude - y1) / (y2 - y1) * (x2 - x1):
                            inside = not inside
            if inside:
                return True
        return False


class LocationResolver:
    """Offline resolution; no external geocoding calls."""

    def __init__(self, gazetteer: Gazetteer, boundary: Boundary | None) -> None:
        self._gazetteer, self._boundary = gazetteer, boundary

    def resolve(self, text: str) -> tuple[float, float]:
        """Return (latitude, longitude)."""
        match = COORDINATES.match(text)
        if match:
            return self._coordinates(float(match[1]), float(match[2]))
        match = CITY_STATE.match(text)
        if not match:
            raise LocationError("VALIDATION_ERROR", "Use 'City, ST' or 'lat,lon'.")
        city, state = match[1], match[2].upper()
        if state in ("AK", "HI"):
            raise LocationError("UNSUPPORTED_REGION", "Only the contiguous US is supported.")
        if state not in CONTIGUOUS_STATES:
            raise LocationError("VALIDATION_ERROR", f"Unknown US state: {state}.")
        if not len(self._gazetteer):
            raise LocationError("STATION_DATA_UNAVAILABLE", "Place data is not installed.")
        place = self._gazetteer.lookup(city, state)
        if place.latitude is None:
            raise LocationError("LOCATION_NOT_FOUND", f"Place not found: {city}, {state}.")
        return place.latitude, place.longitude

    def _coordinates(self, latitude: float, longitude: float) -> tuple[float, float]:
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise LocationError("VALIDATION_ERROR", "Coordinates are out of range.")
        if self._boundary is None:
            raise LocationError("STATION_DATA_UNAVAILABLE", "Boundary data is not installed.")
        # The box excludes Alaska, Hawaii and territories, which the outline includes.
        in_box = 24 <= latitude <= 50 and -125 <= longitude <= -66
        if not (in_box and self._boundary.contains(latitude, longitude)):
            raise LocationError("UNSUPPORTED_REGION", "Only the contiguous US is supported.")
        return latitude, longitude
