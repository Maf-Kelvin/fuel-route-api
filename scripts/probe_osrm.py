"""Probe an OSRM server: does Table work, how large may a request be, how fast is it?

    python3 scripts/probe_osrm.py                        # the default public demo server
    python3 scripts/probe_osrm.py http://localhost:5000  # your own server (recommended for load)

Makes about 10 requests, one per second. Be considerate of shared servers: the public
demo is for light use. Prints a recommended OSRM_TABLE_MAX_COORDINATES. Standard library only.
"""

import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "https://router.project-osrm.org").rstrip("/")
# Points along I-40 / I-44 in the contiguous US (lon, lat): all near real roads.
SEED = [(-97.5164, 35.4676), (-97.0, 35.5), (-96.5, 35.55), (-96.0, 35.6), (-95.5, 35.65),
        (-95.0, 35.7), (-94.5, 35.75), (-94.0, 35.8), (-93.5, 35.85), (-93.0, 35.9)]


def get(url: str):
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={
                "User-Agent": "fuel-route-api probe"}), timeout=30) as response:
            body = json.load(response)
            status = response.status
    except urllib.error.HTTPError as error:
        status, body = error.code, json.loads(error.read() or b"{}")
    except Exception as error:  # noqa: BLE001 - a probe reports whatever went wrong
        return None, {"error": str(error)}, (time.perf_counter() - started) * 1000
    return status, body, (time.perf_counter() - started) * 1000


def points(n: int):
    # n distinct points on a line through the seeds
    out = []
    for i in range(n):
        a, b = SEED[i % (len(SEED) - 1)], SEED[i % (len(SEED) - 1) + 1]
        f = (i // (len(SEED) - 1)) * 0.01
        out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f + i * 0.0005))
    return out


def table(n: int):
    coords = ";".join(f"{lon:.5f},{lat:.5f}" for lon, lat in points(n))
    return get(f"{BASE}/table/v1/driving/{coords}?annotations=distance")


def main() -> int:
    print(f"Probing {BASE}")
    status, body, ms = get(f"{BASE}/route/v1/driving/{SEED[0][0]},{SEED[0][1]};"
                           f"{SEED[3][0]},{SEED[3][1]}?overview=false")
    print(f"route: HTTP {status} code={body.get('code')} {ms:.0f} ms")
    ok_sizes, first_fail = [], None
    for n in (4, 10, 25, 50, 100, 150, 200):
        time.sleep(1.0)
        status, body, ms = table(n)
        good = status == 200 and body.get("code") == "Ok" and body.get("distances")
        print(f"table n={n:<4} HTTP {status} code={body.get('code')} {ms:.0f} ms"
              f"{'' if good else '  <-- ' + str(body.get('message') or body.get('error'))[:80]}")
        if good:
            ok_sizes.append(n)
        else:
            first_fail = n
            break
    if not ok_sizes:
        print("RESULT: Table is not usable on this server; detours need a server that offers it.")
        return 1
    print(f"RESULT: largest size that worked: {max(ok_sizes)} coordinates"
          + (f" (failed at {first_fail})" if first_fail else " (no limit hit up to 200)"))
    print(f"Suggested setting: OSRM_TABLE_MAX_COORDINATES={max(ok_sizes)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
