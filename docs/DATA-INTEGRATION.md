# Data Integration

> **Status.** The station-level geocoding, provenance, cache and coverage report described in sections 5 to 8 are implemented and tested with fixtures. **No OpenStreetMap extract has been processed yet**, so there are no measured station-level match rates; run the commands in `docs/LOCAL-VERIFICATION.md` to get them. The only measured figures are for the *city-level* fallback (GeoNames, 2026-12-11): 6,145 matched, 461 ambiguous, 20 unresolved of 6,626 stations. Those are city centres, not station locations, and are **not routable by default**.. Absent reference files hash as empty files.

## 1. Source
`fuel-prices-for-be-assessment.csv`, 577,081 bytes, CRLF line endings.
SHA-256 `c704371f141ded9c54df6c32d488a0ba2ceb589f88c936c967daa5330e0cd241`

| Column | Content | Notes |
|---|---|---|
| OPIS Truckstop ID | integer | Not unique per row |
| Truckstop Name | text, max 45 | 227 US IDs have more than one name |
| Address | text, max 53 | Often a highway exit, not a street address |
| City | text, max 40 | 1,256 values have surrounding whitespace |
| State | 2 letters | Includes Canadian provinces |
| Rack ID | integer | |
| Retail Price | decimal | Up to 8 decimal places |

## 2. Findings
| Measure | Value |
|---|---|
| Rows | 8,151 (US 7,531; Canada 620) |
| Unique station IDs | 6,738 (US 6,626; Canada 112) |
| Empty values / non-numeric IDs or prices | 0 |
| Exact duplicate rows (whole file) | 26 |
| US IDs with more than one row | 568 (max 6 rows) |
| US IDs with conflicting prices | 487 (180 have 3 or more distinct prices) |
| Price spread within a conflicting ID | median about $0.10, max $0.90 |
| US price range / median | $2.687 to $6.399 / $3.399 |
| US states | 48; no AK, HI or DC |
| US distinct city and state pairs | 3,813 |
| US addresses containing "EXIT" | 4,405 rows |
| Coordinates, timestamps | None |

City, state, address and rack ID are consistent within each US ID; only name and price vary.

## 3. Validation and filtering
1. Fail the whole run if a required column is missing.
2. Trim whitespace and collapse repeated spaces.
3. Reject, with line number and reason: empty required field, non-positive or non-integer ID, non-numeric, non-positive or implausible price (outside $1 to $15).
4. Exclude Canadian provinces and count them separately from rejects.
5. Reject any other state code not in the US allow-list.
6. Also reject: wrong field count, a non-positive or non-integer rack ID, text longer than its column, or a price with more than 8 decimal places.
7. Fail the run if no eligible US station remains, so a bad file cannot deactivate everything.

The current file has no malformed values, so rejection paths are exercised by test fixtures.

## 4. Duplicates and conflicts
Group by station ID. Price is the **median** of all rows for that ID, including repeated rows, rounded `ROUND_HALF_UP` to 8 decimal places (12 US IDs in the supplied file need this). With no timestamps, "latest" is undefinable; the median resists one outlier. Minimum, maximum and row count are stored. Name: the most frequent, ties broken alphabetically. If one ID ever has differing city, state or address, all its rows are counted as rejected and reported.

## 5. Station geocoding

### 5.1 What the data allows
The file has no coordinates and no ZIP column. Of the 6,626 eligible US stations, 3,737 (56.4%) give a highway exit (`I-44, EXIT 283 & US-69`), 2,574 (38.8%) a highway or county-road junction, 257 (3.9%) an interstate with no exit, 52 (0.8%) other text, and **only 6 (0.1%) a street number**. Street-address geocoders therefore cannot resolve almost any of them, so none is used. Measured with the supplied file (see also section 2).

### 5.2 Source and terms
Offline **OpenStreetMap** data, downloaded once as a Geofabrik extract and processed locally (`scripts/osm_download.sh`, `scripts/osm_extract.py`). No request is made to any geocoding service during import or route planning, and the public Nominatim service is not used (its policy does not allow bulk geocoding).

- Licence: **ODbL 1.0**. Attribution: "© OpenStreetMap contributors" (shown on the map page and here). Derived extracts are database derivatives; they are ignored by Git and not redistributed with this repository.
- `scripts/verify_osm_licence.py` checks that the extract's metadata (`data/osm_source.json`: licence, source hash, extraction time) and the attribution text are present.
- The GeoNames gazetteer (CC BY 4.0, attribution required) remains the city-level fallback and the anchor for local search.

### 5.3 Matching hierarchy
Per station, first applicable result wins:

| # | Result | `geocode_status` | `geocode_precision` | Eligible for routing |
|---|---|---|---|---|
| 1 | Verified manual override, keyed by station ID | `override` | `override` | **Yes** |
| 2 | Tier 1: individual OSM fuel feature, confidence >= `GEOCODE_MIN_CONFIDENCE` (0.85) | `osm_match` | `osm_point` | **Yes** |
| 3 | Tier 1 below the threshold (confidence 0.70) | `osm_match` | `osm_point` | No |
| 4 | Tier 2: inferred from a motorway exit number | `inferred_exit` | `exit_inferred` | No |
| 5 | City-level gazetteer match | `matched` (historical name) | `city_centroid` | No |
| 6 | Several candidates, or several stations claim one feature | `ambiguous` | as found | No |
| 7 | Nothing | `unresolved` | `none` | No |

`ALLOW_CITY_LEVEL_ROUTING=true` re-admits row 5 for legacy use; such stops are labelled `city_centroid` in the response and the plan lists "city-level station positions" as an approximation. A city-level position is **never** presented as a station location.

**Tier 1 evidence.** Candidates are OSM fuel features (nodes and building outlines, merged when within 0.15 miles) near the station's city centre (`GEOCODE_CANDIDATE_RADIUS_MILES`, 20) or mapped in the same city. Name similarity must be at least 0.8 (brand words count, so "PILOT TRAVEL CENTER #1243" matches "Pilot"). A store number that conflicts with the feature's is evidence against. Confidence: 0.97 store number matches; 0.90 city matches (`addr:city`); 0.88 an exit junction with the same number lies within `GEOCODE_EXIT_RADIUS_MILES` (1.5); 0.70 only near the city centre. These values are rules, not calibrated probabilities. If the best confidence is shared by features more than 0.15 miles apart the result is `ambiguous`. If two stations claim one feature, both become `ambiguous` unless exactly one has a store-number match.

**Tier 2** needs an exit number, a city anchor, and OSM junction nodes whose exit number (and interstate/US route, when both sides have one) agree. One junction cluster plus a fuel feature within 1.5 miles gives confidence 0.6 (similar name) or 0.45; the junction alone gives 0.3. This is **inference, not an address match**, and is never eligible.

### 5.4 Provenance stored per station
Original `address`; `normalized_address`; `latitude`/`longitude`; `geocode_status`, `geocode_precision`, `geocode_method` (`station_override`, `osm_store_number`, `osm_name_match`, `exit_inference`, `exit_junction`, `gazetteer_city`); `geocode_provider` (`manual`, `osm-offline`, `geonames-city`); `geocode_source_version` (hash of the OSM files); `geocode_confidence`; `geocode_input_hash`; `geocode_detail` (OSM feature id, evidence, candidate count, conflict or preservation notes); `geocoded_at`; `routing_eligible`. A database constraint forbids `routing_eligible` unless the status is `override` or `osm_match`.

### 5.5 Overrides
`data/geocode_overrides.csv` (the same path as before, **new format**): `opis_id,latitude,longitude,source,verified_by`. Every row needs a source and a verifier; coordinates must lie in the contiguous US; duplicates are errors. The retired city/state format is refused with an explanation, not reinterpreted. An override change alters only that station's cache key and changes the dataset version.

### 5.6 Cache and re-imports
A station's cache key hashes its identity (ID, name, address, city, state), the **whole station population**, the OSM and gazetteer hashes, the thresholds, the matching-logic version and its override row. Unchanged key: the stored result is reused. A price-only re-import therefore recomputes nothing (the test suite checks this; measured with a synthetic index, 6,626 stations take 7.9 s the first time and 0.05 s unchanged). Because the population is part of the key, adding or removing stations recomputes everything.

**Preservation.** If a re-import produces a weaker result than a stored eligible OSM match (for example the extract was not supplied), the stored coordinate is kept and marked `preserved` in `geocode_detail`, unless the confidence threshold has since been raised above it. `load_stations --no-preserve` recomputes everything without the cache and without preservation. Overrides are not preserved against removal: deleting the row removes the override, deliberately.

### 5.7 Limits
Individual OSM matching depends on OSM completeness and naming. Match rates are unknown until measured. Truck stops mapped only as part of a larger feature, or renamed since the price file was produced, will be ambiguous or unresolved. Coverage will not be 100% and is not claimed to be.

## 6. Dataset version
`dataset_version` is the SHA-256 of a canonical JSON object containing:

| Input | Affects |
|---|---|
| Source CSV SHA-256 | Stations and prices |
| GeoNames gazetteer file hash (download date recorded) | City-level coordinates, search anchor |
| Station override file hash (empty-file hash if absent) | Coordinates |
| OSM extract hash (fuel and junction files; empty-file hash if absent) | Coordinates |
| Geocoder thresholds (`GEOCODE_MIN_CONFIDENCE`, radii) | Eligibility, matches |
| US boundary file hash (source release recorded) | Location eligibility |
| Import logic version (now 5) | Cleaning and matching rules |

After changing any input, run `load_stations`. The new version causes workers to rebuild their station index and reload reference files, and changes every plan cache key.

## 7. Import workflow
`python manage.py load_stations [--file PATH] [--report PATH] [--dry-run] [--no-preserve]`
`python manage.py geocoding_report [--json] [--unresolved N]` prints measured coverage from the latest successful import.

1. Take a PostgreSQL session-level advisory lock; if another import holds it, exit. Close any `running` record left by a crash as `failed`.
2. **Create the import-run record** (`running`) and commit it.
3. Compute input hashes and `dataset_version`. If it equals the latest successful run's, mark this run `skipped` and exit. Changing back to an older version imports again.
4. **Inside one atomic transaction:** validate, geocode (reusing the cache and preserving earlier OSM matches, section 5.6), upsert by station ID with all provenance fields, deactivate absent stations, and mark the run `succeeded` with its report. Station changes and success status commit together. A corrupt OSM or override file raises an error here, so the transaction rolls back and the previous coordinates stay.
5. **On any failure** the transaction rolls back all station changes. Then, **in a separate transaction,** mark the run `failed` and store the failure report.
6. After a successful commit, publish the new version to the cache. If that fails, the cached version expires within 60 s.
7. Release the lock.

`--dry-run` validates and reports without writing a run or stations. The source file is opened read-only. If the database itself is unreachable, the failure can only be logged.

## 8. Report
Row counts and station counts are reported separately and never added together.

**A. Raw rows.** Each row falls in exactly one category, and the three sum to rows read.

| Category | Rule, applied in this order | Supplied file (expected) |
|---|---|---|
| Rejected | Fails field validation, has an unknown state code, or belongs to an ID with conflicting location | 0 |
| Excluded non-US | Valid row with a Canadian province | 620 |
| Accepted US | All other rows, including repeats | 7,531 |
| **Rows read** | | **8,151** |

**B. Unique eligible US station IDs** (distinct IDs among accepted rows; expected 6,626). The `stations` object keeps its original keys (`matched`, `ambiguous`, `unresolved`, `override`, `geocoding_rate`), where `matched` still means a *city-level* match. The new `geocoding` object classifies every station into exactly one category and reports counts and shares:

| Category | Meaning | Eligible for routing |
|---|---|---|
| `override` | Verified station-ID override | Yes |
| `osm_high_confidence` | Individual OSM match at or above the threshold | Yes |
| `osm_lower_confidence` | Individual OSM match below the threshold | No |
| `inferred_exit` | Inferred from an exit number | No |
| `city_level_approximation` | City centre only | No |
| `ambiguous` | Several candidates or conflicting claims | No |
| `unresolved` | No coordinates | No |

Also reported: stations eligible for routing, sources (OSM hash), eligible stations that share a coordinate with another, conflicting claims, preserved coordinates, address forms, and cache hits/computed. **Geocoding rate in the old sense is not a measure of accuracy**; use `routing_eligible`. Route planning reads stations only through `FuelStation.objects.routable()`.

**C. Data quality, not categories:** exact duplicate rows (26 in the whole file), IDs with several rows (568 US), IDs with conflicting prices (487 US).

The report is stored as JSON on the run and printed. Failed runs also record the stage and error.
