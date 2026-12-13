# Architecture

> **Status:** implemented. Differences from the original design: visits are split by the rule in ALGORITHM.md section 4.1 (not a 20-mile merge), route vertices closer than 0.25 mi are skipped for matching, and the OpenAPI description is hand-written.

A modular Django monolith: one web service, PostgreSQL and Redis, run with Docker Compose. No queues or workers, since all work is short and synchronous.

## 1. System context
```mermaid
flowchart LR
    C[API client / Postman] --> A[Fuel Route API]
    B[Browser map] --> A
    B -->|tiles| T[OpenStreetMap tiles]
    A -->|one route call| O[OSRM public server]
    A --> P[(PostgreSQL)]
    A --> R[(Redis)]
```

## 2. Components
```mermaid
flowchart TB
    V[DRF views and serializers] --> S[RoutePlanner orchestrator]
    S --> G[Geocoder]
    S --> K[Cache service]
    S --> RP[RoutingProvider interface]
    RP --> OS[OSRM client]
    OS --> RL[RateLimiter]
    S --> PR[Route processor]
    S --> SI[Station index]
    S --> OP[Optimizer, pure Python]
    SI --> REPO[Station repository / ORM]
    M[Map view] --> K
```

| Component | Responsibility | Why separate |
|---|---|---|
| Views, serializers | HTTP, validation, error mapping | No business rules in transport code |
| `RoutePlanner` | Runs the use case, times each stage | One place to read the flow |
| `Geocoder` | Parses and resolves input, checks US membership | Offline, independently testable |
| `RoutingProvider` / OSRM client | Provider calls, retries, response validation | Swappable provider |
| `RouteProcessor` | Cumulative mileage, geometry simplification | Pure geometry |
| `StationIndex` | STRtree search, projection onto route | Built once per process |
| `Optimizer` | Purchase plan | No Django or I/O |
| `CacheService` | Keys and TTLs; reports "unavailable" separately from "not found" | One owner for invalidation and outage behaviour |
| `RateLimiter` | Shared outbound token; refuses when it cannot guarantee the limit | Fail-closed rule in one place |

Services receive collaborators through constructors so tests can substitute fakes.

## 3. Request sequence
```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant R as Redis
    participant O as OSRM
    C->>A: POST /api/v1/route/
    A->>A: Validate and geocode offline
    A->>R: Get plan
    alt plan hit
        R-->>A: Plan
    else plan miss
        A->>R: Get route
        opt route miss
            A->>R: Acquire rate-limit token
            Note over A,R: No token or Redis down: return 503, no OSRM call
            A->>O: GET /route/v1/driving
            O-->>A: Distance, duration, GeoJSON
            A->>R: Store route
        end
        A->>A: Match stations, optimize
        A->>R: Store plan
    end
    A-->>C: JSON with map_url
```

## 4. Data processing flow
```mermaid
flowchart LR
    CSV[CSV] --> V[Validate] --> F[US only] --> D[Group, median price] --> G[Offline geocode] --> DB[(PostgreSQL)]
    DB --> I[In-memory STRtree]
    I --> Q[Corridor query] --> P[One candidate per visit] --> O[Optimizer]
```

## 5. Routing integration
`GET {OSRM_BASE_URL}/route/v1/driving/{lon},{lat};{lon},{lat}?overview=full&geometries=geojson&steps=false&alternatives=false`

The client validates the status code, `code`, geometry, distance and how far OSRM snapped each endpoint. OSRM `NoRoute` or `NoSegment` maps to `ROUTE_NOT_FOUND` even though it arrives as HTTP 400. The client measures the distance from each requested coordinate to its snapped waypoint; more than 5 mi is a `VALIDATION_ERROR` naming that endpoint. Distance is converted to the canonical `D` ([ALGORITHM.md](ALGORITHM.md#2-definitions)). Before every attempt, including retries, the client must obtain a shared Redis token that limits outbound calls to 1 per second across all workers using that Redis (see section 9). The public server cannot exclude countries (see section 11).

**Table and via-point calls (detours).** The same client also issues `GET .../table/v1/driving/{coords}?annotations=distance&sources=...&destinations=...` (at most `OSRM_TABLE_MAX_COORDINATES` coordinates, null entries for unreachable pairs, shape validated) and `GET .../route/v1/driving/{via points}` for the journey geometry. All three share one retry loop and one rate limiter (a token per HTTP attempt). The planner wraps the client per request to count calls by kind and caches table results by coordinates. See [ALGORITHM.md](ALGORITHM.md#b7-where-distances-come-from-and-what-is-approximate).

## 6. Geocoding
**Request locations.** Accepted: `"City, ST"` and `"lat,lon"`. City names use the same gazetteer as the import. US membership of coordinates is tested against a US Census cartographic boundary polygon (public domain), since a bounding box would admit parts of Canada and Mexico. Alaska and Hawaii return `UNSUPPORTED_REGION` because there are no prices. The boundary file is part of the dataset version. City overrides are no longer applied to request locations.

**Station coordinates** are produced offline at import time, never per request: verified station-ID override, then individual OpenStreetMap match, then exit inference, then the city-level fallback, each with provenance and an eligibility flag ([DATA-INTEGRATION.md](DATA-INTEGRATION.md#5-station-geocoding)). `StationGeocoder` (`station_geocoder.py`) is plain Python with no database access; the importer supplies the previous results for caching and preservation.

## 7. Spatial matching
The STRtree is planar and works in degrees, so it is only a coarse filter:
1. Split the route into short chunks and expand each bounding box by the corridor plus `PASS_RECEDE_MILES`, scaling longitude by `1/cos(latitude)`.
2. Query the tree for candidates.
3. Project each candidate station and its nearby segments into a local plane centred on the station.
4. Sample each segment's start, closest point and end in route order, as defined in [ALGORITHM.md](ALGORITHM.md#sampling-the-route). Distances are capped at the corridor plus `H`, which is also the value for stretches not returned by the index.
5. Split the samples into **visits** by the move-away-and-return rule.
6. Emit one candidate per visit within the corridor, at its closest point, with route mile and lateral offset.

Route mileage is the cumulative haversine length scaled to OSRM's total. Loops and out-and-back routes can therefore yield several candidates for one station.

## 8. Optimization
Two paths, selected by `DETOUR_ENABLED`:

- **Detour-aware (default):** `planner._build_detour` takes the spatial candidates (stations within the corridor, with route mile and straight-line offset), prepares *visits* (no merging of visits at one mile), shortlists at most `DETOUR_MAX_CANDIDATES`, has `detour.evaluate` obtain road access (exit mile, re-entry mile, outbound and return distances) with batched Table requests, and runs `detour_optimizer.optimize_detour`, a dynamic program over legs and fuel with dominance pruning ([ALGORITHM.md](ALGORITHM.md#part-b-detour-aware-optimization)). One via-point route through the chosen stops provides the journey geometry and a distance check.
- **Fixed-route:** the original greedy optimizer ([ALGORITHM.md](ALGORITHM.md) Part A), which ignores detours.

The virtual origin is a purchase source priced from a station within the origin radius; its access detour is not modelled in either path ([details](ALGORITHM.md#43-the-origin-approximation)). The planner passes plain value objects to the optimizers.

## 9. Caching and rate limiting
Two cache layers: **route** (keyed by endpoints) and **plan** (adds vehicle, dataset version, algorithm version, settings). Changing only the vehicle reuses the route. See [PERFORMANCE.md](PERFORMANCE.md).

**Fail-safe rule.** While Redis is available, cached results are served without any provider call. If Redis is unavailable, no uncached OSRM request is issued, because no other globally safe limiter exists in this design; the API returns `503 ROUTING_UNAVAILABLE` with `Retry-After`. A per-process limiter cannot guarantee a global limit and is not used as a fallback. Since the cache is also in Redis, planning is unavailable during an outage. Inbound throttling errors must not turn this into a 500.

The limit is global only across processes sharing one Redis. Separate installations are not coordinated.

## 10. Errors
Services raise typed domain exceptions; one DRF handler maps them to the format in [API-DOCUMENTATION.md](API-DOCUMENTATION.md). Logs are structured and carry a request ID. Clients never see stack traces.

## 11. External dependencies and risks
| Dependency | Risk | Mitigation |
|---|---|---|
| OSRM public server | No uptime guarantee; non-commercial use | Timeouts, bounded retries, cache, configurable URL |
| OSM tiles | Usage policy | Attribution; send a Referer (`SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"`, as Django's default withholds it cross-origin) |
| Leaflet CDN | Outage | Pinned version with integrity hash |

**Border routes:** some US-to-US routes may pass through Canada (for example Detroit to Buffalo). Those miles have no stations in this data. Such a plan can still be feasible; it is only rejected if a gap exceeds range.

## 12. Scaling
The web service is stateless apart from a read-only index per process, so it scales horizontally. Redis is required for route planning. The first throughput limit is the routing provider: self-host OSRM. PostGIS would be worth adding if stations grew by orders of magnitude or needed live updates.
