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
