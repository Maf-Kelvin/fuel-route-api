# Architecture Decision Records

Status of all records: **accepted**.

## 1. Django and DRF
- **Context:** Python and Django are mandatory; one JSON endpoint and one page.
- **Options:** Django+DRF; plain Django views.
- **Decision:** Django 6.1.4, DRF 3.18.
- **Rationale:** Required; DRF gives validation, throttling and consistent errors.
- **Trade-off:** More weight than a micro-framework.
- **Revisit:** Only if the mandate changes.

## 2. OSRM
- **Context:** Free routing, one call.
- **Options:** OSRM public server; openrouteservice (key and quota); self-hosted OSRM.
- **Decision:** OSRM public server behind an interface.
- **Rationale:** No key; returns geometry and distance in one call.
- **Trade-off:** No SLA, 1 request/s, non-commercial use, car profile rather than truck.
- **Revisit:** Production or commercial use: self-host.

## 3. Leaflet and OpenStreetMap
- **Options:** Leaflet; MapLibre; Google Maps.
- **Decision:** Leaflet with OSM tiles.
- **Rationale:** Small, free, keyless; browser JavaScript only.
- **Trade-off:** Raster tiles under a usage policy.
- **Revisit:** Real traffic: a hosted tile provider.

## 4. PostgreSQL
- **Context:** The first brief said SQLite; the newer technology restrictions require PostgreSQL. **The newer rule wins.**
- **Options:** SQLite; PostgreSQL; PostGIS.
- **Decision:** PostgreSQL (15+ is Django 6.1's minimum) via Docker Compose, psycopg 3.
- **Rationale:** Mandated; strong constraints, transactions and advisory locks.
- **Trade-off:** Reviewers need Docker.
- **Revisit:** PostGIS if spatial queries move into the database.

## 5. Offline geocoding (city level; extended by 13)
- **Options:** Live geocoding API; offline gazetteer.
- **Decision:** GeoNames offline.
- **Rationale:** No request-time calls; reproducible.
- **Trade-off:** City-level accuracy; no street addresses; attribution required.
- **Revisit:** If exact coordinates or addresses become available.

## 6. Shapely STRtree
- **Options:** Linear scan; STRtree; KD-tree; PostGIS.
- **Decision:** STRtree as coarse filter, then geographic distance.
- **Rationale:** Envelope queries suit route chunks; static data.
- **Trade-off:** Planar, so needs a second pass; held per process.
- **Revisit:** Frequently changing or far larger data.

## 7. Greedy optimizer (fixed-route; superseded as the default by 14)
- **Options:** Greedy look-ahead; dynamic programming; linear programming.
- **Decision:** Greedy look-ahead (retained).
- **Rationale:** Attains the optimal cost under the stated model ([proof](ALGORITHM.md#6-correctness)); simple and explainable. A brute-force oracle validates the implementation.
- **Trade-off:** Ignores stop and detour costs. A correct optimum can still rest on wrong projections, so matching and optimization are tested together.
- **Revisit:** Per-stop penalties or minimum purchases (use DP).

## 8. Two-layer Redis cache
- **Options:** None; local memory; Redis single layer; Redis two layers.
- **Decision:** Redis, route and plan layers.
- **Rationale:** Shared across workers; vehicle changes reuse routes.
- **Trade-off:** One more service, now required for route planning; map links expire.
- **Revisit:** Permanent shareable links would justify a plan table.

## 9. Starting fuel: `TRIP_FUEL` by default
- **Context:** A forced full tank charges short trips for unused fuel.
- **Options:** `TRIP_FUEL`; `FULL_TANK`.
- **Decision:** `TRIP_FUEL` default; `FULL_TANK` selectable by configuration.
- **Rationale:** Total cost then reflects the trip's fuel.
- **Trade-off:** Assumes an empty tank at a station that may be up to the origin radius away, with the detour uncounted. Its departure visit is not offered as a separate purchase (later visits are), which can raise cost or make a near-range-limit plan infeasible.
- **Revisit:** If the vehicle's real starting fuel becomes an input.

## 10. Rate limiting fails closed
- **Context:** The public server limit applies to all workers together.
- **Options:** Per-process fallback; database-based limiter; refuse.
- **Decision:** Refuse uncached routing when Redis is unavailable.
- **Rationale:** A per-process limiter can exceed the provider limit.
- **Trade-off:** A Redis outage stops route planning.
- **Revisit:** Self-hosted OSRM, or a second globally safe limiter.

## 11. Station visits
- **Context:** Loops and out-and-back routes can visit one station more than once.
- **Options:** Closest point only; merge by route-mile gap (previously 20 mi); split when the route moves away and returns.
- **Decision:** Move-away-and-return, `H = 2` mi. The origin station's departure visit is represented by `origin_purchase`; later visits are candidates.
- **Rationale:** A route-mile gap merges real visits that happen to be close.
- **Trade-off:** `H` is a tuning value. Corridor re-entry is only guaranteed to split visits after moving `H` beyond the corridor; larger winding movements may yield extra candidates.
- **Revisit:** If real routes show spurious repeat stops.

## 12. Dependencies
Django, DRF, psycopg, redis, Shapely, an HTTP client (`requests`), gunicorn, pytest, pytest-django. The OpenAPI description is written by hand (`docs/openapi.yaml`) rather than generated, to avoid a dependency whose Django 6.1 support was not verified. Exact versions are pinned in `requirements.txt` and compatibility-tested in Phase 2.

## 13. Station geocoding from offline OpenStreetMap data
**Context.** The price file has no coordinates, and 99.9% of its addresses are highway exits or junctions, not street addresses, so street geocoders (the Census geocoder and similar) would resolve almost none. City-level GeoNames positions put 63.6% of stations on a coordinate shared with another station (largest stack: 22).
**Decision.** Match stations offline to OpenStreetMap fuel features (Tier 1) and infer from motorway exit numbers (Tier 2), recording provenance, precision and confidence per station. No per-request or bulk online geocoding; public Nominatim is not used.
**Consequences.** ODbL attribution and local data handling; match rates unknown until measured; matching rules are heuristic and versioned; inference is never presented as exact.

## 14. Detour-aware optimization by dynamic programming
**Context.** The greedy proof needs fixed positions; with detours, positions depend on earlier stops.
**Decision.** Model legs `L(i,j) = b_i + (e_j - r_i) + a_j` and solve exactly with a fuel-state dynamic program, purchase rules R1/R2 and dominance pruning, validated against an independent brute-force oracle. Same-point stations are visited in either order (an oracle sweep found this was needed).
**Consequences.** Slower than greedy but milliseconds at 20 to 100 candidates; exact only for the shortlisted candidates and the rejoin-the-route model (ALGORITHM.md B.8); the fixed-route optimizer remains for `DETOUR_ENABLED=false`.

## 15. Bounded, batched road distances
**Decision.** One Table request (anchors and stations together) per batch of at most `OSRM_TABLE_MAX_COORDINATES` points, at most `DETOUR_MAX_TABLE_CALLS` batches, over a price-and-position shortlist; plus one via-point route to draw and check the modelled drive.
**Consequences.** Typically 3 provider calls per uncached plan (route, table, via), up to 5 in the worst case; this exceeds the "one ideal" target and is disclosed in every response. The shortlist is a heuristic made before road distances are known. A self-hosted OSRM removes the public server's limits.

## 16. Routing eligibility policy
**Decision.** Only verified overrides and high-confidence OSM matches are routable; exit inferences, city centres, ambiguous and unresolved stations are not, enforced by a database constraint. `ALLOW_CITY_LEVEL_ROUTING` is an explicit, labelled opt-in.
**Consequences.** After upgrading, nothing is routable until geocoding runs. The original tests, which build plans from city-level stations, run with the opt-in enabled in `config/settings_test.py`; new tests exercise the default policy.

## 17. Request IDs
**Decision.** A middleware assigns every request an ID (or accepts a tame caller-supplied one), returns it in `X-Request-ID`, error bodies and success bodies, and logs it with method, path, status and duration.
