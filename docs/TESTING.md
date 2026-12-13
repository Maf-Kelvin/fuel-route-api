# Testing Strategy

> **Status:** the original 83 tests pass unmodified against the new code (verified by running HEAD's `tests/` directory), and the full suite of 1,359 tests (1,276 new) passes. **These runs were in a development sandbox against a scratch PostgreSQL 16 aliased to the `db_test` host and a throwaway Redis, because Docker was unavailable there; they have not been run with `docker compose --profile test run --rm test pytest`.** About 1,000 of the new tests are seeded oracle comparisons. Without the `osmium` package (not in the Docker test image) the two OSM-pipeline tests are skipped. Real-world accuracy of station geocoding and of the routing provider's road distances is **not** tested here (no network).

pytest and pytest-django in Docker Compose.

## Isolation (mandatory)
- Tests and trial migrations run only against a dedicated scratch PostgreSQL service, `db_test`, with temporary storage and no shared volume. pytest-django creates its test database there.
- **Never** point tests or migrations at the developer's primary local database. The application's `db` service is not used by tests.
- Test settings refuse to start unless the database host is `db_test`.
- Tests use their own Redis logical database, so flushing it cannot affect application cache or rate-limit keys.
- Commands are in [DEPLOYMENT.md](DEPLOYMENT.md#tests).
 External network access is blocked; OSRM is faked with recorded and hand-built fixtures.

| Level | Covers |
|---|---|
| Unit | Optimizer, geometry, parsing, cache keys, retry policy |
| Integration | Import, index, spatial matching plus optimizer, planner with fake provider |
| API | Status codes, schema, error format, throttling, map page |

## Optimizer cases
Both policies for each where relevant:
- Single and multiple stops; trips over 500 mi; destination within range.
- Cheaper station exactly at, just inside and just outside range; equal prices.
- Several stations at one route mile, with the cheapest listed last.
- Station exactly at the destination, and one that quantizes to it: never purchased.
- Origin station cases: see [Origin approximation](#origin-approximation).
- One non-origin station on two visits, bought from twice.
- No origin station; gap too long; forward progress with duplicate positions.

## Invariants on every plan
- `0 <= fuel <= C`; no leg exceeds available fuel.
- **Authoritative:** `F_end = F_start + P − D/MPG`, with `F_start = 0` and `P` including the origin purchase.
- Derived outcomes, checked separately (before rounding): `TRIP_FUEL` ends with 0; `FULL_TANK` buys exactly `C` at origin and ends with `max(0, C − D/MPG)`.
- An origin purchase exists; `purchase_count = en_route_stop_count + 1`.
- No purchase of zero or less (unrounded); none at the destination.
- Stops strictly ordered by route mile; totals equal the sum of rounded purchases.
- Non-terminating `MPG` (for example 7) creates no extra purchases and does not change which stops are chosen.

## Brute-force validation
The oracle is written from the problem statement, not from the greedy design:
- It lives in the test package, uses only the standard library, and imports nothing from the optimizer or its preparation helpers.
- It has no "next cheaper" or "cheapest in window" logic. It is an exhaustive dynamic program over (position, integer fuel) trying every purchase amount.
- **Transitions:** at a node, buy any integer `b` with `0 <= b <= C − fuel`; move only forward, and only if fuel covers the distance. A node is bought from only after it is reached. Nodes at `m >= D` allow no purchase.
- Candidates are ordered by (position, input order). Equal positions are separate nodes zero miles apart, so their combined purchases still respect `C`.
- **Inputs:** origin price `p_0`, candidates, `D`, `C`, policy. It models the virtual origin itself as a purchase node at mile 0:
  - `TRIP_FUEL`: start with 0 fuel and choose any amount from 0 to `C` at `p_0`.
  - `FULL_TANK`: forced purchase of exactly `C`, costing `C × p_0`; no other purchase at the origin. This fuel stays usable until burned.
- It uses `MPG = 1`, integer miles and integer `C` (see [ALGORITHM.md](ALGORITHM.md#65-consequences)).
- Both sides receive the same eligible candidates (departure visit already removed, tested separately), raw: duplicate positions and destination stations included. Candidates at mile 0 are never priced below `p_0`, matching the validated configuration.
- Small instances (up to 8 candidates, `D <= 40`, `R <= 12`) biased towards ties, exact-range gaps, infeasibility and repeated station IDs, including the origin's.
- Fixed seeds, at least 10,000 instances per policy; failures print a reproducible case.
- Requires identical feasibility and exactly equal unrounded `Decimal` cost, and checks both plans against the capacity limit and the remaining-fuel identity.
- A second check computes the lower bound mile by mile, with the origin as a source, for both policies.

## Visit splitting
A pure function from `(route mile, distance)` points to candidates, so thresholds are tested exactly. Corridor 10, `H = 2`:

| Distances | Expected candidates |
|---|---|
| 9.9, 10.1, 9.9 | 1, at the first 9.9 |
| 8, 10.1, 9.9 | 1, at 8 |
| 9.5, 11, 9 | 1, at 9 |
| 9, 12, 9 | 2 |
| 9.9, 11.9, 9.9 | 2 |
| 10.1, 10.3, 10.1 | 0 |

Sampling tests: a single long segment passing a station (minimum only at the interior closest point); a threshold crossed between vertices; continuity at a shared vertex; and the same candidates whether distances are capped or not.

## Spatial and optimizer together
Synthetic routes with station coordinates at known positions, asserting route miles **and** the resulting plan. Geometry tests keep clear of exact thresholds.
- Inside and just outside the corridor; longitude scaling at high latitude.
- **Corridor-boundary regression:** a station about 9.9 mi from the road, with the road bending 0.2 mi away and back, yields exactly one candidate.
- **Out-and-back regression:** station 1 mi beside a road; the route starts 8 mi before it, passes, continues 6 mi, turns back and passes again. Expect candidates at route miles 8 and 20.
- **Winding road:** repeated movements under `H` yield one candidate.
- **Repeated passes:** a loop yields two candidates; a non-origin station is bought from twice.
- Going at least `H` beyond the corridor and returning yields two candidates, however short the gap in route miles.
- A station near the destination and several projecting to one point.
- A deliberately mis-ordered pair must change the expected plan, showing the test is sensitive to projection.
- Route mile tolerance 0.1 mi.

## Origin approximation
- The departure visit of the origin station is not offered; detour distance adds no fuel.
- A later visit is offered and bought when beneficial, with the same ID in `origin_purchase` and `fuel_stops`, under both policies. A second visit within the first 25 route miles is kept.
- Another station's first visit is never removed.

## Import
Missing column, each rejection reason, the three row categories summing to rows read, mutually exclusive status counts summing to unique eligible IDs, a rate counting only `matched`, ambiguous stations not routable, median rounding, Canada exclusion, median for conflicts, unresolved geocode, idempotent re-run, new version when any of the five version inputs changes. Failure injected mid-import: no station changes, and a `failed` run with its report persists. Stale `running` runs are closed. A second concurrent import is refused.

## Cache, rate limit and failures
Hit makes zero provider calls; vehicle change reuses route; new dataset version or fill policy changes the plan key. Redis unavailable: **no provider call**, 503. Limiter token not obtained: 503. Every retry takes its own token. Timeout, connection error, 429, 5xx, bad JSON, `NoRoute`; retry count bounded. Map URL uses the configured base URL, not the request `Host`.

## API contract
Zero distance and a distance rounding to `0.00` return 400; map retrieval with Redis down returns 503 `CACHE_UNAVAILABLE`, not 404; a plan that cannot be stored; `NoRoute` with HTTP 400 returns 422; excessive snap distance; the canonical distance matches fuel consumption; every error code uses the common shape.

## Acceptance
- All tests pass in a fresh Compose environment using only the isolated test services.
- Optimizer branch coverage 100%; services at least 90%.
- Oracle matches on every generated instance.
- One provider call per uncached request, asserted.
- Import accounts for all 8,151 rows: accepted US + excluded non-US + rejected = rows read.
- Matched stations / unique eligible US IDs at least 95% (proposed; currently 92.74%, **not met**; if missed, report and decide, never fabricate).

## Geocoding (`test_station_geocoding.py`, `test_osm_pipeline.py`)
Unit tests for the matcher with hand-built OSM data: store-number match, city match, conflicting store number, ambiguity, node-plus-outline duplicates, near-centre-only (ineligible), configurable threshold, exit inference (not exact, not eligible, wrong highway rejected), city fallback, unresolved, station override, conflicting claims, cache hit and invalidation (OSM data, thresholds, address, one override), preservation and `--no-preserve`, override file validation. Database tests: provenance fields, city-level labelling and the eligibility policy, dataset-version changes (OSM data, threshold, override), cache hits on price-only re-imports, preservation after a failed rematch, a corrupt extract failing the run and keeping old coordinates, missing addresses rejected, the `geocoding_report` command. `test_osm_pipeline.py` runs the real extractor (pyosmium) on a small hand-written OSM file and feeds the CSVs to the matcher. Provider timeouts and rate limits do not apply to import: geocoding calls no service.

## Detours (`test_detour_planner.py`, `test_api_detour.py`, Table cases in `test_osrm.py`)
A fake road network (`RoadRouter`) with controllable outbound and return factors, unreachable points and failures: on-route stations reproduce the fixed-route answer; a detour adds distance, fuel and cost and totals reconcile; asymmetric outbound and return distances; the best exit is not the nearest point; negative detours are clamped; inaccessible stations; the detour limit; a cheap station losing to a dearer one once its detour is counted; a detour making a feasible journey infeasible (with details); driving order and per-leg range; one table request for many stations, batching and the call cap with the dearest stations dropped first; call counts; cache reuse when only the vehicle changes; provider failure and timeout becoming structured errors with nothing cached; degraded geometry with a short cache lifetime. Client tests cover Table and via-point requests (URL shape, retries, size limits, malformed replies, rate limit, timeout, `NoRoute`). API tests cover totals, request IDs, cache hit, map page, dataset-version invalidation, the eligibility policy, structured provider errors, Alaska/Hawaii/identical/invalid coordinates never reaching the provider.

## Detour optimizer (`test_detour_optimizer.py`)
An independent brute-force oracle (every ordered subset, every integer purchase schedule), 400 general and 600 clustered seeded cases, independent replay of every returned plan, named scenarios, equality with the fixed-route optimizer when detours are zero (150 seeds), Decimal exactness, and **mutation tests**: four deliberately broken rule sets are each caught, and disabling pruning changes no result. `scripts/oracle_sweep.py` runs the same comparison at scale; the large sweeps quoted in ALGORITHM.md B.10 were run with it and are not part of the committed suite.

## Settings and migration (`test_settings_and_migration.py`)
Invalid and valid values for each new setting; defaults; migration 0002 applied to rows created under 0001 (coordinates kept, nothing promoted to eligible, unresolved stay unresolved) and rolled back with the rows intact.

## Not tested here
Real routing-provider responses and limits (`scripts/probe_osrm.py`), real OSM extraction at scale, real match rates, end-to-end latency, the browser rendering of the map (only its JavaScript was syntax-checked and run once against stubs).
