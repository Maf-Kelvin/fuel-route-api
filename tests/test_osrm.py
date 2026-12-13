"""OSRM client behaviour with a fake transport; no network."""

import json
import unittest

from routing.services.osrm import (
    OsrmClient, RateLimiter, RouteNotFound, RoutingBadResponse, RoutingTimeout,
    RoutingUnavailable, SnapTooFar, TransportConnectionError, TransportTimeout,
)

START, FINISH = (32.0, -97.0), (33.0, -97.0)


def reply(status=200, code="Ok", finish=(-97.0, 33.0), headers=None):
    body = {
        "code": code,
        "routes": [{"distance": 111000, "duration": 3600,
                    "geometry": {"coordinates": [[-97, 32], [-97, 33]]}}],
        "waypoints": [{"location": [-97, 32]}, {"location": list(finish)}],
    }
    return status, headers or {}, json.dumps(body).encode()


class ClientTests(unittest.TestCase):
    def client(self, *replies, add=lambda *a, **k: True):
        self.urls, self.tokens, queue = [], 0, list(replies)

        def transport(url, timeout):
            self.urls.append(url)
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def take(*args, **kwargs):
            self.tokens += 1
            return add(*args, **kwargs)

        limiter = RateLimiter(take, sleep=lambda s: None)
        return OsrmClient("http://osrm", limiter, transport, sleep=lambda s: None)

    def test_one_call_with_longitude_first(self):
        result = self.client(reply()).route(START, FINISH)
        self.assertEqual(result.distance_metres, 111000)
        self.assertEqual(len(self.urls), 1)
        self.assertIn("/-97.000000,32.000000;-97.000000,33.000000?", self.urls[0])

    def test_transient_failures_retry_with_a_token_each(self):
        client = self.client((503, {}, b""), TransportConnectionError(), reply())
        client.route(START, FINISH)
        self.assertEqual((len(self.urls), self.tokens), (3, 3))

    def test_retries_are_bounded(self):
        with self.assertRaises(RoutingUnavailable):
            self.client(*[(502, {}, b"")] * 5).route(START, FINISH)
        self.assertEqual(len(self.urls), 3)

    def test_errors(self):
        cases = [
            (TransportTimeout(), RoutingTimeout),
            (reply(400, "NoRoute"), RouteNotFound),
            ((200, {}, b"not json"), RoutingBadResponse),
            ((200, {}, b"[]"), RoutingBadResponse),
            (reply(400, "InvalidQuery"), RoutingBadResponse),
        ]
        for item, error in cases:
            with self.subTest(error=error.__name__), self.assertRaises(error):
                self.client(item).route(START, FINISH)
            self.assertEqual(len(self.urls), 1)

    def test_429_passes_on_retry_after(self):
        with self.assertRaises(RoutingUnavailable) as caught:
            self.client(reply(429, headers={"Retry-After": "7"})).route(START, FINISH)
        self.assertEqual(caught.exception.retry_after, 7)

    def test_snap_beyond_five_miles_names_the_endpoint(self):
        with self.assertRaises(SnapTooFar) as caught:
            self.client(reply(finish=(-97.0, 33.1))).route(START, FINISH)
        self.assertEqual(caught.exception.endpoints, ["finish"])

    def test_no_limiter_means_no_call(self):
        def broken(*args, **kwargs):
            raise ConnectionError("redis down")

        with self.assertRaises(RoutingUnavailable):
            self.client(reply(), add=broken).route(START, FINISH)
        self.assertEqual(self.urls, [])


if __name__ == "__main__":
    unittest.main()


def table_reply(matrix, status=200, code="Ok"):
    return status, {}, json.dumps({"code": code, "distances": matrix}).encode()


def via_reply(count, status=200, code="Ok"):
    body = {"code": code,
            "routes": [{"distance": 5000, "duration": 300,
                        "geometry": {"coordinates": [[-97, 32], [-97, 33]]}}],
            "waypoints": [{"location": [-97, 32]}] * count}
    return status, {}, json.dumps(body).encode()


POINTS = [(32.0, -97.0), (32.5, -97.0), (33.0, -97.0)]


class TableTests(ClientTests):
    def test_one_http_call_with_longitude_first_and_explicit_indexes(self):
        client = self.client(table_reply([[0, 1500.5], [2000, None]]))
        matrix = client.table(POINTS, [0, 1], [1, 2])
        self.assertEqual(matrix, [[0.0, 1500.5], [2000.0, None]])
        self.assertEqual(len(self.urls), 1)
        self.assertIn("/table/v1/driving/-97.000000,32.000000;-97.000000,32.500000;", self.urls[0])
        self.assertIn("annotations=distance&sources=0;1&destinations=1;2", self.urls[0])
        self.assertEqual(client.stats["table"], 1)

    def test_table_retries_transient_failures_with_a_token_each(self):
        client = self.client((503, {}, b""), table_reply([[1.0]]))
        self.assertEqual(client.table(POINTS[:2], [0], [1]), [[1.0]])
        self.assertEqual((self.tokens, client.stats["http_attempts"], client.stats["table"]),
                         (2, 2, 1))

    def test_table_refuses_more_points_than_its_limit_before_any_call(self):
        client = self.client()
        client.max_table_coordinates = 2
        with self.assertRaises(ValueError):
            client.table(POINTS, [0], [1])
        self.assertEqual(self.urls, [])

    def test_table_rejects_bad_indexes(self):
        client = self.client()
        for sources, destinations in (([], [1]), ([0], []), ([3], [1]), ([0], [-1])):
            with self.assertRaises(ValueError):
                client.table(POINTS, sources, destinations)

    def test_table_malformed_replies_are_bad_responses(self):
        for item in (table_reply([[0, 1]], code="InvalidQuery", status=400),
                     table_reply([[0]]),  # wrong width
                     table_reply([[0, 1], [2, 3]]),  # wrong height
                     table_reply([[0, -5]]),  # negative distance
                     (200, {}, b"not json"),
                     (200, {}, json.dumps({"code": "Ok"}).encode())):
            with self.assertRaises(RoutingBadResponse):
                self.client(item).table(POINTS, [0], [1, 2])

    def test_table_rate_limit_and_timeout_map_to_routing_errors(self):
        with self.assertRaises(RoutingUnavailable) as caught:
            self.client((429, {"Retry-After": "7"}, b"")).table(POINTS, [0], [1])
        self.assertEqual(caught.exception.retry_after, 7)
        with self.assertRaises(RoutingTimeout):
            self.client(TransportTimeout()).table(POINTS, [0], [1])
        with self.assertRaises(RoutingUnavailable):
            self.client((503, {}, b""), (503, {}, b""), (503, {}, b"")).table(POINTS, [0], [1])

    def test_table_no_route_is_route_not_found(self):
        with self.assertRaises(RouteNotFound):
            self.client(table_reply([], status=400, code="NoRoute")).table(POINTS, [0], [1])

    def test_via_route_checks_waypoint_count_and_limits(self):
        client = self.client(via_reply(3))
        result = client.route_via(POINTS)
        self.assertEqual(result.distance_metres, 5000)
        self.assertEqual(client.stats["via"], 1)
        with self.assertRaises(RoutingBadResponse):
            self.client(via_reply(2)).route_via(POINTS)
        with self.assertRaises(ValueError):
            self.client().route_via(POINTS[:1])
        small = self.client()
        small.max_via_points = 2
        with self.assertRaises(ValueError):
            small.route_via(POINTS)

    def test_stats_count_logical_calls_by_kind(self):
        client = self.client(reply(), table_reply([[1.0]]), via_reply(2))
        client.route(START, FINISH)
        client.table(POINTS[:2], [0], [1])
        client.route_via(POINTS[:2])
        self.assertEqual(dict(client.stats), {"route": 1, "table": 1, "via": 1, "http_attempts": 3})
