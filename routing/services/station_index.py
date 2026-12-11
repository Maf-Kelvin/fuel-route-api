"""Shapely STRtree over station points, built once per process."""

from __future__ import annotations

from collections.abc import Sequence

import shapely

from routing.services.station_match import StationPoint


class StationIndex:
    """Answers which stations fall inside each of several boxes."""

    def __init__(self, stations: Sequence[StationPoint]) -> None:
        self.stations = list(stations)
        self._tree = shapely.STRtree(
            [shapely.Point(s.longitude, s.latitude) for s in self.stations]
        )

    def query(self, boxes: Sequence[tuple]) -> list[tuple[int, int]]:
        """(box number, station number) pairs."""
        geometries = [shapely.box(*box) for box in boxes]
        box_numbers, station_numbers = self._tree.query(geometries)
        return list(zip(box_numbers.tolist(), station_numbers.tolist()))
