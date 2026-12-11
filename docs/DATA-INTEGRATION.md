# Data Integration

> **Status:** import verified in Docker. With GeoNames data downloaded 2026-12-11: 6,145 matched, 461 ambiguous and 20 unresolved of 6,626 stations (matched rate 92.74%, below the proposed 95% target). Absent reference files hash as empty files.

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

## 5. Offline geocoding
- **Reference:** GeoNames `US.zip` dump (populated places), licensed CC BY 4.0, which requires attribution.
- **Versioning:** a script reduces it to the needed columns; the reduced file is committed with its download date and SHA-256.
- **Fetching:** `scripts/fetch_gazetteer.py` keeps current populated places (historical, abandoned and destroyed ones are dropped) and records source, date and hashes in `data/us_places.meta.json`.
- **Matching:** normalized `(city, state)`: case, punctuation, and `St/Saint`, `Ft/Fort`, `Mt/Mount`. If the exact name finds nothing, spaces are ignored (`Mc Calla` finds McCalla). If several places match, take the most populous and mark `ambiguous`.
- **Unresolved:** kept with null coordinates, excluded from routing, and listed in the report. No coordinate is ever invented.
- **Overrides:** an optional `data/geocode_overrides.csv` with columns `city,state,latitude,longitude,source`.

Not every station can be geocoded accurately from its city. Positions are city-level, so a station may be several miles from the stated point. The resolution rate will be reported after Phase 3.

## 6. Dataset version
`dataset_version` is the SHA-256 of a canonical JSON object containing:

| Input | Affects |
|---|---|
| Source CSV SHA-256 | Stations and prices |
| GeoNames gazetteer file hash (download date recorded) | Coordinates |
| Manual override file hash (empty-file hash if absent) | Coordinates |
| US boundary file hash (source release recorded) | Location eligibility |
| Import logic version | Cleaning and matching rules |

After changing any input, run `load_stations`. The new version causes workers to rebuild their station index and reload reference files, and changes every plan cache key.

## 7. Import workflow
`python manage.py load_stations [--file PATH] [--report PATH] [--dry-run]`

1. Take a PostgreSQL session-level advisory lock; if another import holds it, exit. Close any `running` record left by a crash as `failed`.
2. **Create the import-run record** (`running`) and commit it.
3. Compute input hashes and `dataset_version`. If it equals the latest successful run's, mark this run `skipped` and exit. Changing back to an older version imports again.
4. **Inside one atomic transaction:** validate, upsert by station ID, deactivate absent stations, and mark the run `succeeded` with its report. Station changes and success status commit together.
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

**B. Unique eligible US station IDs** (distinct IDs among accepted rows; expected 6,626).

| Status | Meaning | Usable for routing |
|---|---|---|
| `matched` | One place matched | Yes |
| `ambiguous` | Several same-named places; most populous stored for review | **No** |
| `unresolved` | No coordinates | No |
| `override` | Manually sourced coordinates (none at present) | Yes |

The statuses are mutually exclusive and sum to the eligible IDs. **Geocoding rate = `matched` / unique eligible US IDs.** Route planning reads stations only through `FuelStation.objects.routable()`.

**C. Data quality, not categories:** exact duplicate rows (26 in the whole file), IDs with several rows (568 US), IDs with conflicting prices (487 US).

The report is stored as JSON on the run and printed. Failed runs also record the stage and error.
