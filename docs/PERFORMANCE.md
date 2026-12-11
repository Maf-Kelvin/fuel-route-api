# Performance Strategy

> **Status:** implemented. The targets below are still unmeasured; `scripts/benchmark.py` measures them against a running instance.

## 1. External call budget
| Situation | OSRM calls |
|---|---|
| Plan or route cached, Redis available | 0 |
| Normal miss | 1 |
| Transient failure | At most 3 (1 + 2 retries) |
| Redis unavailable | 0 (request fails with 503) |

Geocoding and station lookup never call out. Map tiles are fetched by the browser and are not routing calls.

## 2. Local work
- Gazetteer, boundary and STRtree are loaded once per process, warmed at startup.
- Chunked corridor queries avoid comparing every station with every segment.
- Cumulative mileage is computed once per route.
- Normally zero database queries per request; at most one per 60 s per version lookup.

## 3. Caching (Django's Redis backend)
| Layer | Key material | TTL |
|---|---|---|
| Route | provider, profile, rounded coordinates (5 dp), routing parameters | 24 h |
| Plan | route key, vehicle, `dataset_version`, algorithm version, corridor, origin radius, visit recede distance, fill policy | 24 h |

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
