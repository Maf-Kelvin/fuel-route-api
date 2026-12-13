# Performance Strategy

> **Status:** implemented. Section 8 lists what has been measured (our own CPU cost only, in a sandbox with no network) and what has **not** (real routing-provider latency, Redis latency, real OSM geocoding). `scripts/verify_detours.py` and `scripts/benchmark.py` measure those against a running instance.

## 1. External call budget
| Situation | OSRM calls |
|---|---|
| Plan or route cached, Redis available | 0 |
| Normal miss, detours disabled | 1 (route) |
| Normal miss, detours enabled, shortlist fits one table request | **3** (route + 1 table + 1 via-point route) |
| Miss, shortlist needs several table requests | Up to **5** (route + `DETOUR_MAX_TABLE_CALLS` table + via); the shortlist is cut to fit the cap and the cut is reported |
| Same journey, different vehicle | 1 (the via-point route); route and table results are cached |
| Transient failure | At most 3 attempts per call (1 + 2 retries), each taking a rate-limit token |
| Redis unavailable | 0 (request fails with 503) |

Geocoding and station lookup never call out (station geocoding happens offline at import time). Why not one call: road distances from route points to stations and back cannot come from the route response, and the extra via-point route is what lets the map draw the drive that was actually modelled. Setting `DETOUR_ENABLED=false` returns to one call at the cost of ignoring detours. Whether one table request really suffices depends on the provider's limit; `scripts/probe_osrm.py` measures it, and a self-hosted OSRM can raise it. Map tiles are fetched by the browser and are not routing calls.

## 2. Local work
- Gazetteer, boundary and STRtree are loaded once per process, warmed at startup.
- Chunked corridor queries avoid comparing every station with every segment.
- Cumulative mileage is computed once per route.
- Normally zero database queries per request; at most one per 60 s per version lookup.

## 3. Caching (Django's Redis backend)
| Layer | Key material | TTL |
|---|---|---|
| Route | provider, profile, rounded coordinates (5 dp), routing parameters | 24 h |
| Table | exact coordinates (5 dp) and indexes of one table request | 24 h |
| Plan | route key, vehicle, `dataset_version`, algorithm version, corridor, origin radius, visit recede distance, fill policy, detour settings (candidate cap, anchors, limits), station eligibility policy | 24 h |

Keys are SHA-256 of canonical JSON. Invalidation is by key change, so no bulk delete is needed: any change to a dataset-version input produces a new `dataset_version` and new plan keys. The plan key uses the version of the in-memory station snapshot that computes the plan, so an old index can never be stored under a new version. Route entries stay valid, as they do not depend on station data. The current version is itself cached for 60 s, which bounds staleness if publishing it fails. Server errors and timeouts are never cached; "no route" may be cached for 5 minutes. `plan_id` is derived from the plan key, so map URLs expire with the entry.

## 4. Timeouts and retries
Connect 3 s, read 10 s (configurable). Retry only connection errors and 502, 503, 504, with exponential backoff, jitter and an overall deadline of 20 s. Do not retry 4xx or malformed replies. On 429, return 503 with `Retry-After`. Each attempt needs a shared Redis token (set-if-absent with a 1 s expiry), capping outbound calls at 1 per second. If no token is obtained within the deadline, or Redis is unavailable, no call is made and the API returns 503. There is no per-process fallback.

## 5. Memory
About 6,600 stations plus a reduced gazetteer per worker. Expected to be modest; to be measured. Long-route geometry is the main per-request cost.

## 6. Measurement
Time geocode, cache, routing, matching and optimization with `perf_counter`, in logs and `Server-Timing`. Benchmark short, medium and coast-to-coast fixtures with recorded OSRM responses, 30 runs each; report p50 and p95 with hardware noted. Report live OSRM latency separately.

## 7. Proposed targets (not results)
| Path | p95 target |
|---|---|
| Cached plan | under 100 ms |
| Uncached, excluding OSRM | under 500 ms |

End-to-end uncached time is expected to be dominated by the public server, which we do not control.

## 8. Measured so far
All figures below were produced in this development sandbox (no network, one machine, one run unless stated) and are reproducible with the named script. They measure **this project's CPU work only**.

**Planning stages** (`scripts/measure_offline.py`: real station file and gazetteer, so positions are city-level; a **fake router**; synthetic straight-line routes). Two of four journeys planned; the other two failed on the supplied data's coverage with city-level positions (`NO_ORIGIN_FUEL_PRICE` near Los Angeles, `NO_FEASIBLE_FUEL_PLAN` Seattle to Miami), which is a data finding, not a timing one.

| Journey | Total | Candidates | Detour evaluation | Optimization | Journey route | Stops | Evaluated |
|---|---|---|---|---|---|---|---|
| Dallas to Chicago | 33 ms | 17.7 ms | 3.9 ms | 0.7 ms | 0.1 ms | 2 | 20 |
| Denver to New York | 23 ms | 10.3 ms | 3.6 ms | 0.4 ms | 0.2 ms | 6 | 20 |

Median cold 28 ms; median repeat (in-memory cache, not Redis) 1.6 ms. Provider calls: 1 route, 1 table, 1 via each.

**Optimizer scaling** (random instances, 2,500-mile route, 500-mile range): 20 nodes 0.2 ms, 40 nodes 1.1 ms, 60 nodes 2.8 ms, 100 nodes 16 ms. Ten stations sharing one exit: 2.4 ms.

**Geocoding** (real 6,626 stations against a **synthetic** 150,000-point OSM index of random points, so it says nothing about real match rates): first run 7.9 s; an unchanged re-run 0.05 s (6,626 cache hits).

**Not measured:** real OSRM Route/Table latency, whether the public server accepts 100-coordinate tables, Redis round trips, real OSM extraction and matching time, end-to-end HTTP latency, memory. Run `scripts/probe_osrm.py`, `scripts/verify_detours.py` and `scripts/benchmark.py` locally; `docs/LOCAL-VERIFICATION.md` lists the commands. The p95 targets in section 7 remain unverified.
