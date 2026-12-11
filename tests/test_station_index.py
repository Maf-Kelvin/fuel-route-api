"""The Shapely index must select the same stations as a plain box test."""

import importlib.util
import unittest
from decimal import Decimal


@unittest.skipUnless(importlib.util.find_spec("shapely"), "shapely is not installed")
class StationIndexTests(unittest.TestCase):
    def test_boxes(self):
        from routing.services.station_index import StationIndex
        from routing.services.station_match import StationPoint

        index = StationIndex([StationPoint(1, 30.0, -97.0, Decimal(3)),
                              StationPoint(2, 40.0, -80.0, Decimal(3))])
        boxes = [(-98, 29, -96, 31), (0, 0, 1, 1), (-81, 39, -79, 41)]
        self.assertEqual(sorted(index.query(boxes)), [(0, 0), (2, 1)])

    def test_empty(self):
        from routing.services.station_index import StationIndex

        self.assertEqual(StationIndex([]).query([(0, 0, 1, 1)]), [])


if __name__ == "__main__":
    unittest.main()
