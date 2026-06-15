# Pipeline Technical Reference

This document describes each step of the pipeline in detail, covering the internal data flow, key design decisions, and known limitations. For a quick start, see [README.md](README.md).

---

## Architecture overview

```
input/*.r
    │
    ▼
[Step 1] skdupd_merger.py ──► merged_skdupd/merged.r
    │
    ▼
[Step 2] merits_runner.py (skdupd2csv) ──► csv_original/SKDUPD_*.csv
    │
    ▼
[Step 3] csv_reader.py ──► DataFrames (train_df, por_df, odi_df, …)
    │
    ▼
[Step 4] gtfs_builder.py ──► gtfs/agency.txt, routes.txt, trips.txt,
    │                         stop_times.txt, stops.txt, calendar.txt,
    │                         calendar_dates.txt
    ▼
[Step 5] attributes_extractor.py ──► gtfs/trip_od_attributes.txt
    │
    │
    ▼
[Step 6] gtfs_reader.py ──► DataFrames
    │
    ▼
[Step 7] csv_builder.py ──► csv_rebuilt/SKDUPD_*.csv
    │
    ▼
[Step 8] merits_runner.py (csv2skdupd) ──► skdupd_rebuilt/SKDUPD_rebuilt.r
    │
    ├──► [Step 9]  comparator.py ──► csv_result dict
    ├──► [Step 10] edifact_comparator.py ──► edifact_result dict
    └──► [Step 11] reporter.py ──► reports/comparison_report.txt + .html
```

---

## Step 1 — Merge SKDUPD files (`skdupd_merger.py`)

**Input**: all `.r` files in the configured `input/` directory  
**Output**: `output/merged_skdupd/merged.r`

### What it does

1. Reads every `.r` file in the input directory.
2. Extracts the message body (between `UIH` and `UIZ` segments, inclusive).
3. Concatenates all bodies into one file, wrapping with a fresh `UIB`/`UIZ` envelope.
4. Recalculates the `UIT` segment count.

### UIT segment count

The `UIT` segment stores the total count of **all segments from `UIH` to `UIT` inclusive** (i.e. the entire message body, excluding `UIB` and `UIZ`). This is recomputed from scratch on the merged file. Getting this wrong causes `skdupd2csv` to reject the file.

### Single-file input

If only one `.r` file is present, the merger still runs — it normalises the envelope and recalculates `UIT`.

---

## Step 2 — Convert SKDUPD → CSV (`merits_runner.py` + `skdupd2csv`)

**Input**: `merged.r`  
**Output**: `output/csv_original/SKDUPD_TRAIN.csv`, `SKDUPD_POR.csv`, `SKDUPD_ODI.csv`, `SKDUPD_RELATION.csv`, `SKDUPD_HDR.csv`

### What it does

1. Copies `merged.r` to a temporary working directory as `SKDUPD.r` (the name expected by `skdupd2csv`).
2. **Normalises the HDR validity segment** before running the tool.
3. Calls `skdupd2csv` as a subprocess.
4. Validates the exit code and checks that the expected CSV files exist.

### HDR normalisation

The `HDR` segment contains a `validity_code` field. The merits tool expects the **`273` (annual) code to appear first** in the file. If the input file has a different ordering (e.g. `274` first), `skdupd2csv` may incorrectly interpret the validity period. `merits_runner.py` re-orders the HDR segments so that `273` comes first.

### Exit code caveat

`skdupd2csv` exits with code `0` even when it encounters errors. The runner therefore checks for the presence of output files and logs a warning if any are missing.

### SKDUPD_RELATION.csv

This file contains train-relation records (e.g. connections, through-services). It is not processed by this pipeline and is preserved only for reference.

---

## Step 3 — Read CSV files (`csv_reader.py`)

**Input**: CSV files from `csv_original/`  
**Output**: Python DataFrames (`train_df`, `por_df`, `odi_df`)

### Encoding and separator

All merits CSV files use `;` as field separator and `utf-8-sig` encoding (UTF-8 with BOM). The reader specifies `dtype=str` to preserve leading zeros and exact string values.

### merits stream reader

The merits library uses a **stream-based reader**: it reads child rows (POR, ODI) while the parent `train_id` matches, then **breaks** as soon as it encounters a different `train_id`. This means the child CSV files must be sorted in **exactly the same train_id order** as the TRAIN file.

This constraint is enforced in Step 7 (`csv_builder.py`) when writing the rebuilt CSVs. Violation causes an `IndexError` in the merits library internals.

---

## Step 4 — Build GTFS (`gtfs_builder.py`)

**Input**: `train_df`, `por_df`, `odi_df`  
**Output**: `gtfs/` directory with standard GTFS text files

### agency.txt

A single agency row is written using `default_agency_url` and `default_timezone` from the config. The agency name is taken from the HDR `information_provider` field if available.

### routes.txt

One route per unique `service_number`. The GTFS `route_type` is mapped from the SKDUPD `service_mode` field:

| SKDUPD `service_mode` | GTFS `route_type` |
|---|---|
| `2` | `2` (Rail) |
| `3` | `3` (Bus) |
| `5` | `5` (Cable car) |
| `4` | `4` (Ferry) |
| `11` | `11` (Trolleybus) |
| All others (9, 31, 32, 33, …) | `2` (Rail, default) |

Many UIC service_mode codes are not covered by this mapping — they are all converted to route_type `2` (Rail). This is one of the known reconstruction losses (see Step 9).

### trips.txt

One trip per `train_id`. The SKDUPD `train_id` is used as-is with a `trip_` prefix (e.g. train 1234 → `trip_1234`). The `service_id` links to the calendar.

### stop_times.txt

One row per POR (stop) per trip. Columns:
- `trip_id`: `trip_` + `train_id`
- `stop_id`: `stop_` + `uic_station_code`
- `arrival_time` / `departure_time`: converted from SKDUPD `arrival_time` / `departure_time` (HHMM → HH:MM:SS)
- `stop_sequence`: SKDUPD `stop_number` (1-based)

Platforms, distances, and stop flags are not stored in `stop_times.txt`. See `potential_upgrade.md` for a planned sidecar approach.

### calendar.txt / calendar_dates.txt

For services with a **regular weekly pattern** (one or more weekdays always active):
- A `calendar.txt` row is written with the weekday flags and `start_date`/`end_date`.
- Individual exceptions are written to `calendar_dates.txt`.

For services with an **irregular pattern** (no consistently active weekday):
- Only `calendar_dates.txt` entries are written.
- No `calendar.txt` row is written.
- **Known limitation**: on roundtrip, `csv_builder.py` cannot recover `first_day`/`last_day` from calendar_dates alone with the correct granularity. See `potential_upgrade.md` Fix A.

---

## Step 5 — Extract attributes (`attributes_extractor.py`)

**Input**: `odi_df`  
**Output**: `gtfs/trip_od_attributes.txt`

### What it extracts

From the SKDUPD ODI records, rows with `tff_or_asd_or_ser` prefix `S` (SER, facility) or `F` (ASD, service detail) are written to the attributes file.

Rows with prefix `P` (TFF, tariff codes) and PDT records (rolling stock / equipment) are **out of scope** and excluded.

### Format

```
trip_id,from_stop_sequence,to_stop_sequence,attribute_type,attribute_code,reservation,quantity
```

`from_stop_sequence` and `to_stop_sequence` are the GTFS stop_sequence values (= SKDUPD stop_number).

---

## Step 6 — Read GTFS (`gtfs_reader.py`)

**Input**: `gtfs/` directory  
**Output**: DataFrames for all GTFS files + `trip_od_attributes.txt`

### Files read

`agency.txt`, `routes.txt`, `trips.txt`, `stop_times.txt`, `stops.txt`, `calendar.txt`, `calendar_dates.txt`, `trip_od_attributes.txt`.

If a file is absent (e.g. `calendar.txt` for an irregular-service-only feed), an empty DataFrame is returned for that key. This allows Step 7 to handle both cases gracefully.

---

## Step 7 — Rebuild SKDUPD CSV (`csv_builder.py`)

**Input**: DataFrames from Step 6  
**Output**: `csv_rebuilt/SKDUPD_TRAIN.csv`, `SKDUPD_POR.csv`, `SKDUPD_ODI.csv`

### Column layout

The rebuilt CSV files use the **exact same column order and names** as the original files produced by `skdupd2csv`. This is required for `csv2skdupd` to parse them correctly.

### Trip → train mapping

The `trip_` prefix is stripped from `trip_id` to recover the original `train_id`.

### Service reconstruction

`service_mode` is reconstructed from `route_type` using the inverse of the Step 4 mapping. Because the mapping is many-to-one (multiple `service_mode` values collapse to `2`), the rebuilt `service_mode` will be `37` for any service that was not in the five-value subset. This produces the bulk of the TRAIN field differences reported in Step 9.

`first_day` and `last_day` are read from `calendar.start_date` / `calendar.end_date` when available; otherwise they are inferred from the first/last `calendar_dates` entry (which may differ from the original for irregular services).

`operation_days` (bitfield of active dates) is reconstructed from `calendar_dates`. For services stored only in `calendar_dates.txt` (no `calendar.txt` row), the operation_days length and content may differ from the original due to the different start/end date anchoring.

### Sorting requirement (critical)

The merits stream reader requires child rows to appear in **the same train_id order** as parent rows. `csv_builder.py` sorts all three output DataFrames by `train_id` **numerically** (e.g. train 2 before train 10 before train 100) using `pd.to_numeric`:

```python
df["_sort"] = pd.to_numeric(df["train_id"], errors="coerce").fillna(float("inf"))
df = df.sort_values(["_sort", "train_id"]).drop(columns=["_sort"])
```

POR rows are sorted by `(train_id, stop_number)` and ODI rows by `(train_id, odi_id)`. If this sorting is broken (e.g. by sorting as strings, where "10" < "2"), `_por_list` in the merits collector will be empty when `_handle_odi` runs, causing an `IndexError`.

### ODI reconstruction

The `from_stop_number` in ODI records is a **1-based index into the ordered list of stops for that train**. It does not equal `stop_sequence` directly; it refers to the Nth stop in the sequence. The builder uses `stop_sequence` values from `stop_times.txt` sorted in order to map `from_stop_sequence` → 1-based position.

---

## Step 8 — Convert CSV → SKDUPD (`merits_runner.py` + `csv2skdupd`)

**Input**: `csv_rebuilt/` directory  
**Output**: `skdupd_rebuilt/SKDUPD_rebuilt.r`

### What it does

1. Copies the rebuilt CSV files to a temporary directory.
2. Calls `csv2skdupd` as a subprocess from that directory.
3. Moves the output `.r` file to `skdupd_rebuilt/`.

### Exit code caveat

Same as Step 2: `csv2skdupd` exits `0` even on errors. The runner validates that the output file exists and has non-zero size.

---

## Step 9 — Compare CSV files (`comparator.py`)

**Input**: `csv_original/` and `csv_rebuilt/`  
**Output**: `csv_result` dict with per-table summaries

### How comparison works

For each table (TRAIN, POR, ODI):
1. Both files are loaded with `dtype=str` and empty values normalised to `""`.
2. A compound key is built: `train_id` for TRAIN; `train_id|stop_number` for POR; `train_id|from_stop_number|to_stop_number|tff_or_asd_or_ser` for ODI.
3. For each key present in the original, the corresponding rebuilt row is looked up.
4. Each field is compared as a string. Differences are counted globally and per field.

### Primary key choice

The TRAIN table is indexed on `train_id` (not `service_number`). `service_number` is not unique — multiple trains can share a service number. Using it as an index causes `.at[]` to return a `Series` instead of a scalar, which raises `ValueError`. `train_id` is the actual primary key.

### Safe scalar accessor

```python
def _at(df, key, col) -> str:
    val = df.at[key, col]
    if isinstance(val, pd.Series):
        return str(val.iloc[0]) if not val.empty else ""
    return str(val) if val is not None else ""
```

This handles the edge case where an index is inadvertently non-unique.

### Known losses (skip sets)

When `skip_known_losses: true`, the following fields are excluded from comparison:

**TRAIN**: `reservation`, `tariff`, `information_provider`, `reservation_company`, `second_service_number`  
**POR**: `arrival_platform`, `departure_platform`, `property`, `distance_and_unit`, `loading_vehicles`, `unloading_vehicles`, `check_in`, `check_out`  
**ODI**: `odi_id`

### Return structure

```python
{
    "train": {
        "compared": int,      # rows compared (original present in both)
        "missing": int,       # rows in original but not in rebuilt
        "field_diffs": int,   # total field-level differences
        "per_field": {col: count, ...},                  # diffs by field name
        "field_examples": {col: [(key, orig, rebuilt), ...], ...},  # up to 3 per field
        "details": [{key, field, original, rebuilt}, ...],
    },
    "por": { ... },
    "odi": {
        ...,
        "skipped_pdt": int,   # PDT rows excluded from comparison
        "skipped_tff": int,   # TFF rows excluded from comparison
    },
}
```

### Typical diffs (current state)

| Table | Typical diffs | Primary cause |
|---|---|---|
| TRAIN | ~47 000 field diffs | `service_mode` (all → `37`), `first_day`/`last_day` (irregular services), `operation_days` |
| POR | 0 | All comparable fields are preserved |
| ODI | 0 | ASD/SER fully roundtripped via `trip_od_attributes.txt` |

---

## Step 10 — Compare EDIFACT segments (`edifact_comparator.py`)

**Input**: `merged.r`, `SKDUPD_rebuilt.r`  
**Output**: `edifact_result` dict

### How comparison works

1. Both `.r` files are split into individual segments by the `'` (apostrophe) terminator.
2. Segments are normalised (whitespace stripped, empty segments dropped).
3. A multiset (Counter) is built for each file.
4. Common segments are counted as `min(count_orig, count_rebuilt)` per segment.
5. `only_in_orig` = segments present in original but not (or fewer times) in rebuilt.
6. `only_in_rebuilt` = segments present in rebuilt but not (or fewer times) in original.

### Similarity metric

```
similarity = 2 × common / (total_orig + total_rebuilt)
```

This is the Sørensen–Dice coefficient at the segment level.

### Typical result (current state)

- **Similarity ≈ 63.8%**
- Largest loss: `MES` segments (~12 000+) — inter-stop distance data not preserved in GTFS
- Other losses: `POP` segment differences (validity period recalculation), `PRD`/`DAS` differences

---

## Step 11 — Write reports (`reporter.py`)

**Input**: `csv_result`, `edifact_result`  
**Output**: `output/reports/comparison_report.txt`, `output/reports/comparison_report.html`

### TXT report structure

```
=== SKDUPD Roundtrip Comparison Report ===
Original : ...
Rebuilt  : ...

--- Summary ---
EDIFACT Similarity: 63.8%
TRAIN   : 16 240 compared, 47 592 field diffs, 0 missing
POR     : 194 610 compared,      0 field diffs, 0 missing
ODI     :  51 458 compared,      0 field diffs, 0 missing  (268 PDT + 0 TFF out of scope)

--- TRAIN — Field Breakdown ---
  service_mode   : 16 240 diffs (100%)  e.g. '32' → '37'
  first_day      : 14 500 diffs  (89%)  e.g. '2025-12-14' → '2026-02-16'
  operation_days : 14 500 diffs  (89%)  e.g. '001001...'(183) → '0000...'(120)
  ...

--- Known Losses (fields excluded from comparison) ---
TRAIN skipped : reservation, tariff, information_provider, ...
POR skipped   : arrival_platform, departure_platform, distance_and_unit, ...
ODI out-of-scope: PDT (brand/equipment), TFF (tariff codes)

--- EDIFACT Segment Losses by Type ---
  MES  : -12 847  (inter-stop distance, not preserved in GTFS)
  POP  :  +8 432  (validity period — recalculated)
  ...

--- TRAIN diff details (first 20) ---
...
```

### HTML report structure

The HTML report mirrors the TXT structure with additional formatting:

- **Summary table** with coloured severity badges (green = 0 diffs, orange = 1–499, red = 500+)
- **Per-field breakdown tables** for each table that has diffs, with example columns
- **Known losses section** in a collapsible `<details>` block
- **EDIFACT segment type table** with loss/gain columns
- **Raw diff details** in collapsed `<details>` blocks
- Anchor links at the top for direct navigation to each section

### Severity badges

| Diffs | Badge colour |
|---|---|
| 0 | Green |
| 1–499 | Orange |
| 500+ | Red |

---

## Data flow summary

```
SKDUPD field          GTFS representation       Rebuilt from
─────────────────────────────────────────────────────────────
train_id         →    trip_id (trip_N)       ←  trips.trip_id
service_number   →    route_id               ←  routes.route_id
service_mode     →    route_type (approx.)   ←  route_type (approx., lossy)
first_day        →    calendar.start_date    ←  calendar.start_date
last_day         →    calendar.end_date      ←  calendar.end_date
operation_days   →    calendar_dates         ←  calendar_dates (may differ)
arrival_time     →    stop_times.arrival     ←  stop_times.arrival
departure_time   →    stop_times.departure   ←  stop_times.departure
uic_station_code →    stop_id (stop_N)       ←  stops.stop_id
ASD/SER (ODI)    →    trip_od_attributes.txt ←  trip_od_attributes.txt (lossless)
distance_and_unit  →  (not stored)           ←  (empty — lost)
reservation, tariff → (not stored)           ←  (empty — lost)
platforms        →    (not stored)           ←  (empty — lost)
PDT / TFF        →    (out of scope)         ←  (out of scope)
```

---

## Planned improvements

See [potential_upgrade.md](potential_upgrade.md) for a detailed roadmap of the following improvements, which would reduce reconstruction losses **without modifying standard GTFS files**:

| Fix | Benefit |
|---|---|
| A — Always write `calendar.txt` | Fixes `first_day`, `last_day`, `operation_days` for irregular services |
| B — `trip_train_attributes.txt` sidecar | Preserves `service_mode`, `reservation`, `tariff`, `second_service_number`, providers |
| C — `stop_distances.txt` sidecar | Preserves `distance_and_unit` (MES segments) → EDIFACT similarity to 80%+ |
| D — Update comparator skip sets | Removes now-unnecessary skips after B+C |
