"""Time the running API from the host. Standard library only.

    python3 scripts/benchmark.py

Paced under the API's 30 requests per minute limit, so it takes about a minute.
Uncached journeys call the public OSRM server once each and are spaced out.
"""

from __future__ import annotations

import json
import random
import statistics
import sys
import time
import urllib.error
import urllib.request

URL = "http://localhost:8000/api/v1/route/"
PAUSE = 2.2  # seconds between requests
JOURNEYS = [("Dallas, TX", "Houston, TX"), ("Denver, CO", "Chicago, IL"),
            ("Seattle, WA", "Miami, FL")]


def call(start: str, finish: str, mpg: float) -> tuple[float, dict, str]:
    body = json.dumps({"start": start, "finish": finish, "vehicle": {"mpg": mpg}}).encode()
    request = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
    began = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data, timing = json.load(response), response.headers.get("Server-Timing", "")
    except urllib.error.HTTPError as error:
        sys.exit(f"HTTP {error.code}: {error.read().decode()[:300]}")
    time.sleep(PAUSE)
    return (time.perf_counter() - began - PAUSE) * 1000, data, timing


def report(label: str, samples: list[float]) -> None:
    ordered = sorted(samples)
    p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    print(f"{label:<44} n={len(samples):<3} p50={statistics.median(ordered):7.0f} ms  "
          f"max={ordered[-1]:7.0f} ms  p95={p95:7.0f} ms")


def main() -> None:
    # MPG allows 2 decimals. Random values make each run miss the plan cache;
    # a journey already routed in the last 24 hours skips OSRM (see "routing").
    mpgs = iter(random.sample(range(1000, 15000), 30))
    fresh = lambda: next(mpgs) / 100
    print("Journeys (the first call per journey may call OSRM):")
    for start, finish in JOURNEYS:
        try:
            ms, data, timing = call(start, finish, fresh())
            print(f"  {start} -> {finish}: {ms:.0f} ms, {data['route']['distance_miles']} mi "
                  f"[{timing}]")
        except SystemExit as error:
            print(f"  {start} -> {finish}: {error}")
    first = JOURNEYS[1]
    misses = [call(*first, fresh())[0] for _ in range(12)]
    primed = fresh()
    call(*first, primed)  # stores the plan, so the next calls can hit it
    hits = [call(*first, primed)[0] for _ in range(12)]
    print()
    report("New plan, route cached (no OSRM call)", misses)
    report("Cached plan", hits)
    _, _, timing = call(*first, fresh())
    print(f"\nServer-Timing of one plan with a cached route: {timing}")


if __name__ == "__main__":
    main()