# Database Design (PostgreSQL)

> **Status:** implemented and migrated (`routing/migrations/0001_initial.py`).

## 1. What is stored where
| Data | Location | Reason |
|---|---|---|
| Cleaned stations, import history | PostgreSQL | Durable and auditable |
| Gazetteer, US boundary | Versioned files, loaded to memory | Static reference data |
| Station spatial index | Process memory | Derived, rebuilt on version change |
| Routes and plans | Redis with TTL | Recomputable |

Raw CSV rows are not stored; the preserved file is the source of truth. Rejected rows live in the run report.

## 2. ER diagram
```mermaid
erDiagram
    IMPORT_RUN ||--o{ FUEL_STATION : "last updated"
    IMPORT_RUN {
        bigint id PK
        char dataset_version
        char file_sha256
        char gazetteer_sha256
        char overrides_sha256
        char boundary_sha256
        varchar import_logic_version
        varchar status
        jsonb report
        timestamptz started_at
        timestamptz finished_at
    }
    FUEL_STATION {
        bigint id PK
        integer opis_id UK
        varchar name
        varchar address
        varchar city
        char state
        integer rack_id
        numeric price
        numeric price_min
        numeric price_max
        smallint observation_count
        double latitude
        double longitude
        varchar geocode_status
        boolean is_active
        bigint import_run_id FK
        timestamptz created_at
        timestamptz updated_at
    }
```

## 3. Types and constraints
**fuel_station**
- `opis_id`: unique, `> 0`.
- `name`, `address`: `varchar(120)`; `city`: `varchar(80)`; `state`: `char(2)`.
- `price`, `price_min`, `price_max`: `numeric(10,8)`, preserving source precision (a median is rounded to 8 places). Checks: `price > 0`, `price_min <= price <= price_max`.
- `observation_count >= 1`.
- `geocode_status`: `matched | ambiguous | override | unresolved`.
- Check: latitude and longitude are both null exactly when status is `unresolved`; otherwise within valid ranges.
- `import_run_id`: `ON DELETE PROTECT`.

**import_run**
- `dataset_version` and the four file hashes: `char(64)`, nullable until computed so that early failures are still recorded.
- `import_logic_version`: `varchar(20)`.
- `status`: `running | succeeded | failed | skipped`.
- `finished_at` nullable. Timestamps are UTC.

## Transaction boundaries
The run record is created and committed first. Station changes and the `succeeded` status share one atomic transaction. A `failed` status and report are written in a separate transaction after rollback, so failures stay auditable and imports are never partial.

## 4. Indexes
Primary keys and the unique `opis_id`, plus Django's foreign-key index and one on `(status, finished_at)` to find the current version.

The only bulk read loads all routable stations (active, `matched` or `override`) (about 6,600 at most), where a sequential scan is appropriate. No speculative indexes. Spatial search happens in memory, so PostGIS is not required.

## 5. Query budget
Normal requests: zero queries. The current version is cached for 60 s; a lookup after expiry costs one. After a version change, one more `values_list` query rebuilds the index. No per-station queries.

## 6. Versioning
Each successful import defines the current `dataset_version`, derived from the CSV, gazetteer, override and boundary hashes plus the import logic version ([details](DATA-INTEGRATION.md#6-dataset-version)). It is part of every plan cache key and tells workers when to rebuild. Price history is out of scope. The starting-fuel policy needs no schema change.
