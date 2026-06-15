# Potential Improvements — GTFS → SKDUPD Reconstruction

These improvements would reduce the ~47 000 TRAIN field differences and raise EDIFACT similarity from 63.8% to 80%+, **without modifying any standard GTFS file format** (sidecar file approach).

---

## Fix A — Correct `calendar.txt` output (valid GTFS, no new columns)

**Problem**: for irregular services, `gtfs_builder.py` writes no row to `calendar.txt`. When `csv_builder.py` falls back to the first/last `calendar_dates` entry for `first_day`/`last_day`, it gets the wrong dates — often a 2-month shift.

**Fix** in `gtfs_builder.py`, `else` branch of the calendar block:

```python
else:
    # Write a calendar.txt row with all-zero weekdays + correct validity dates.
    # csv_builder.py already reads calendar.start_date/end_date first — no change needed there.
    calendar_rows.append({
        "service_id": service_id,
        "monday": "0", "tuesday": "0", "wednesday": "0", "thursday": "0",
        "friday": "0", "saturday": "0", "sunday": "0",
        "start_date": first_day.replace("-", ""),
        "end_date": last_day.replace("-", ""),
    })
    calendar_date_rows.extend(
        _to_calendar_dates(service_id, first_day, last_day, op_days)
    )
```

`csv_builder.py`: **no change needed** — it already reads `calendar.start_date`/`end_date` first. With this fix, `first_day`, `last_day`, and `operation_days` will be correct automatically.

---

## Fix B — Sidecar file `trip_train_attributes.txt`

**Problem**: `service_mode`, `reservation`, `tariff`, `second_service_number`, `information_provider`, and `reservation_company` cannot be preserved in standard GTFS files.

**Approach**: create `trip_train_attributes.txt` in `gtfs/`, following the same pattern as the existing `trip_od_attributes.txt`.

### Format

```
trip_id;service_mode;reservation;tariff;second_service_number;information_provider;reservation_company
trip_1;32;;;ICE;;;
trip_2;9;;1;IC;1154;1154
```

### `modules/gtfs_builder.py` — write

Add after `trips.txt`:

```python
train_attr_rows = []
for _, row in train_df.iterrows():
    train_id = row["train_id"]
    train_attr_rows.append({
        "trip_id": f"trip_{train_id}",
        "service_mode": row.get("service_mode", ""),
        "reservation": row.get("reservation", ""),
        "tariff": row.get("tariff", ""),
        "second_service_number": row.get("second_service_number", ""),
        "information_provider": row.get("information_provider", ""),
        "reservation_company": row.get("reservation_company", ""),
    })
pd.DataFrame(train_attr_rows).to_csv(
    output_dir / "trip_train_attributes.txt", index=False, encoding="utf-8"
)
log.info(f"  trip_train_attributes.txt: {len(train_attr_rows)} rows")
```

### `modules/gtfs_reader.py` — read

```python
path = gtfs_dir / "trip_train_attributes.txt"
data["train_attributes"] = _read(path) if path.exists() else pd.DataFrame()
```

### `modules/csv_builder.py` — use

```python
train_attrs_df = gtfs_data.get("train_attributes", pd.DataFrame())
train_attrs_map = (
    train_attrs_df.set_index("trip_id").to_dict("index")
    if not train_attrs_df.empty and "trip_id" in train_attrs_df.columns
    else {}
)
```

In the trip loop:

```python
trip_id_full = f"trip_{train_id}"
ta = train_attrs_map.get(trip_id_full, {})
service_mode = ta.get("service_mode", "") or _ROUTE_TYPE_TO_SERVICE_MODE.get(
    route.get("route_type", "2"), "37"
)
# ...
"reservation":           ta.get("reservation", ""),
"tariff":                ta.get("tariff", ""),
"information_provider":  ta.get("information_provider", ""),
"reservation_company":   ta.get("reservation_company", ""),
"second_service_number": ta.get("second_service_number", ""),
```

---

## Fix C — Sidecar file `stop_distances.txt`

**Problem**: `distance_and_unit` (POR field) cannot be stored in standard `stop_times.txt` → ~12 000+ `MES` segments lost in the EDIFACT output.

**Approach**: create `stop_distances.txt` in `gtfs/`.

### Format

```
trip_id;stop_sequence;distance_and_unit
trip_1;1;10000:MTR
trip_1;2;5000:MTR
```

### `modules/gtfs_builder.py` — write

Add after `stop_times.txt`:

```python
dist_rows = []
if not por_df.empty:
    for _, row in por_df.iterrows():
        dist = row.get("distance_and_unit", "")
        if dist:
            dist_rows.append({
                "trip_id": f"trip_{row['train_id']}",
                "stop_sequence": row.get("stop_number", ""),
                "distance_and_unit": dist,
            })
pd.DataFrame(dist_rows).to_csv(
    output_dir / "stop_distances.txt", index=False, encoding="utf-8"
)
log.info(f"  stop_distances.txt: {len(dist_rows)} rows with distance data")
```

### `modules/gtfs_reader.py` — read

```python
path = gtfs_dir / "stop_distances.txt"
data["stop_distances"] = _read(path) if path.exists() else pd.DataFrame()
```

### `modules/csv_builder.py` — use

```python
stop_dist_df = gtfs_data.get("stop_distances", pd.DataFrame())
stop_dist_map: dict = {}
if not stop_dist_df.empty and "trip_id" in stop_dist_df.columns:
    for _, r in stop_dist_df.iterrows():
        key = (r["trip_id"], str(r.get("stop_sequence", "")))
        stop_dist_map[key] = r.get("distance_and_unit", "")
```

In the POR loop:

```python
dist_key = (f"trip_{train_id}", str(st.get("stop_sequence", "")))
"distance_and_unit": stop_dist_map.get(dist_key, ""),
```

---

## Fix D — Update comparator skip sets

Once fixes B and C are implemented:

```python
_TRAIN_SKIP = {"train_id"}   # reservation, tariff, etc. are now preserved and should be compared

_POR_SKIP = {"por_id", "arrival_platform", "departure_platform", "property",
             "loading_vehicles", "unloading_vehicles", "check_out", "check_in"}
             # distance_and_unit removed from skip — now preserved and comparable
```

---

## Estimated impact

| Metric | Before | After A+B+C+D |
|---|---|---|
| TRAIN field diffs | ~47 000 | ~0 |
| POR field diffs | 0 | 0 (distance_and_unit now compared and matching) |
| EDIFACT similarity | 63.8% | 80%+ |
