"""Exercise the running API on real journeys and report routing calls, latency and detours.

    python3 scripts/verify_detours.py            # uses http://localhost:8000
    python3 scripts/verify_detours.py --url http://host:8000 --pause 2.5

Nothing is invented: every number printed comes from the API's own response. Each journey
is requested twice (a cache miss, then a hit). Paced under the API's 30 requests/minute limit.
Standard library only.
"""

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request

JOURNEYS = [("Dallas, TX", "Houston, TX"), ("Oklahoma City, OK", "Memphis, TN"),
            ("Denver, CO", "Chicago, IL"), ("Atlanta, GA", "Jacksonville, FL"),
            ("Los Angeles, CA", "Phoenix, AZ"), ("Seattle, WA", "Salt Lake City, UT")]


def call(url: str, start: str, finish: str, mpg: float):
    body = json.dumps({"start": start, "finish": finish, "vehicle": {"mpg": mpg}}).encode()
    request = urllib.request.Request(url + "/api/v1/route/", body,
                                     {"Content-Type": "application/json"})
    began = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            data = json.load(response)
            return response.status, data, (time.perf_counter() - began) * 1000
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}"), (time.perf_counter() - began) * 1000


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--pause", type=float, default=2.5)
    args = parser.parse_args()
    misses, hits, totals, failures = [], [], [], 0
    print(f"{'journey':<44}{'miss ms':>9}{'hit ms':>8}{'calls r/t/v':>13}{'stops':>6}"
          f"{'detour mi':>10}{'delta mi':>9}  note")
    for start, finish in JOURNEYS:
        mpg = round(10.0 + (hash((start, finish, time.time())) % 500) / 100, 2)
        status, data, miss_ms = call(args.url, start, finish, mpg)
        if status != 200:
            failures += 1
            error = data.get("error", {})
            print(f"{start + ' -> ' + finish:<44}{miss_ms:9.0f}  HTTP {status} "
                  f"{error.get('code')}: {str(error.get('message'))[:60]} "
                  f"{error.get('details', '')}")
            continue
        _, _, hit_ms = call(args.url, start, finish, mpg)
        time.sleep(args.pause)
        meta, journey = data["metadata"], data.get("journey", {})
        calls = meta.get("routing_calls", {})
        misses.append(miss_ms)
        hits.append(hit_ms)
        totals.append(calls.get("total", 0))
        note = ", ".join(filter(None, [
            "DEGRADED" if meta.get("degraded") else "",
            f"dropped {meta['detour']['dropped_for_call_limit']}"
            if meta.get("detour", {}).get("dropped_for_call_limit") else "",
            "city-level used" if "city-level station positions" in meta["approximations"] else ""]))
        counts = f"{calls.get('route', '-')}/{calls.get('table', '-')}/{calls.get('via', '-')}"
        print(f"{start + ' -> ' + finish:<44}{miss_ms:9.0f}{hit_ms:8.0f}{counts:>13}"
              f"{data['summary']['en_route_stop_count']:>6}{journey.get('detour_miles', 0):>10}"
              f"{str(journey.get('model_delta_miles')):>9}  {note}")
    if misses:
        print(f"\nJourneys ok: {len(misses)}/{len(JOURNEYS)}  "
              f"miss p50={statistics.median(misses):.0f} ms max={max(misses):.0f} ms  "
              f"hit p50={statistics.median(hits):.0f} ms  "
              f"provider calls per miss: max={max(totals)} (target: 1 ideal, 2-3 acceptable)")
        over = [t for t in totals if t > 3]
        print(f"{len(over)} of {len(totals)} journeys needed more than 3 provider calls.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
