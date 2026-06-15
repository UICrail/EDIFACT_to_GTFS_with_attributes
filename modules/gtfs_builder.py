"""Build GTFS files from SKDUPD CSV DataFrames."""

import logging
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

_SERVICE_MODE_TO_ROUTE_TYPE = {
    "37": "2",   # Rail
    "50": "4",   # Ferry
    "60": "0",   # Tram / Metro
    "70": "3",   # Bus
    "80": "3",   # Coach
}

_TRF_TO_PICKUP_DROPOFF = {
    "":  ("0", "0"),   # normal stop
    "1": ("0", "1"),   # boarding only  → no drop-off
    "2": ("1", "0"),   # alighting only → no pick-up
    "3": ("3", "3"),   # on demand
    "4": ("1", "1"),   # run through (no passengers)
}


def _edifact_time_to_gtfs(time_val: str, offset_val: str) -> str:
    """Convert EDIFACT HHMM + day offset to GTFS HH:MM:SS (hours may exceed 23)."""
    if not time_val or len(time_val) < 4:
        return ""
    try:
        hh = int(time_val[:2])
        mm = time_val[2:4]
        offset = int(offset_val) if offset_val and offset_val.lstrip("-").isdigit() else 0
        hh += 24 * offset
        return f"{hh:02d}:{mm}:00"
    except (ValueError, IndexError):
        return ""


def _vec_edifact_time(time_series: pd.Series, offset_series: pd.Series) -> pd.Series:
    """Vectorised _edifact_time_to_gtfs applied to whole columns at once."""
    time_filled = time_series.fillna("")
    valid = time_filled.str.len() >= 4
    hh = pd.to_numeric(time_filled.str[:2], errors="coerce").fillna(0).astype(int)
    mm = time_filled.str[2:4].fillna("00")
    offset = pd.to_numeric(offset_series.fillna(""), errors="coerce").fillna(0).astype(int)
    hh_total = hh + 24 * offset
    result = hh_total.map("{:02d}".format) + ":" + mm + ":00"
    return result.where(valid, "")


def _detect_weekly_pattern(first_day: str, last_day: str, operation_days: str) -> dict | None:
    """
    Check whether operation_days follows a regular weekly pattern.
    Returns {monday..sunday: '0'/'1', start_date: 'YYYYMMDD', end_date: 'YYYYMMDD'}
    if regular, else None.
    """
    try:
        start = date.fromisoformat(first_day)
        end = date.fromisoformat(last_day)
    except ValueError:
        return None

    expected = (end - start).days + 1
    if len(operation_days) < expected:
        operation_days = operation_days.ljust(expected, "0")
    else:
        operation_days = operation_days[:expected]

    weekday_bits: dict[int, set[str]] = {i: set() for i in range(7)}
    current = start
    for bit in operation_days:
        weekday_bits[current.weekday()].add(bit)
        current += timedelta(days=1)

    if not all(len(bits) == 1 for bits in weekday_bits.values()):
        return None

    day_names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    row: dict = {}
    for i, name in enumerate(day_names):
        row[name] = list(weekday_bits[i])[0]
    row["start_date"] = first_day.replace("-", "")
    row["end_date"] = last_day.replace("-", "")
    return row


def _to_calendar_dates(service_id: str, first_day: str, last_day: str, operation_days: str) -> list[dict]:
    """Return calendar_dates rows (exception_type=1) for every active day."""
    try:
        start = date.fromisoformat(first_day)
        end = date.fromisoformat(last_day)
    except ValueError:
        return []

    expected = (end - start).days + 1
    if len(operation_days) < expected:
        operation_days = operation_days.ljust(expected, "0")
    else:
        operation_days = operation_days[:expected]

    rows = []
    current = start
    for bit in operation_days:
        if bit == "1":
            rows.append({
                "service_id": service_id,
                "date": current.strftime("%Y%m%d"),
                "exception_type": "1",
            })
        current += timedelta(days=1)
    return rows


def build_gtfs(csv_data: dict, output_dir: Path, gtfs_config: dict, tsdupd_csv=None) -> dict:
    """
    Build all GTFS txt files from SKDUPD CSV DataFrames.
    Returns stats dict: {nb_trips, nb_stops}.
    """
    train_df: pd.DataFrame = csv_data.get("train", pd.DataFrame())
    por_df: pd.DataFrame = csv_data.get("por", pd.DataFrame())

    if train_df.empty:
        raise ValueError("SKDUPD_TRAIN.csv is empty — cannot build GTFS")

    default_tz = gtfs_config.get("default_timezone", "UTC")
    default_url = gtfs_config.get("default_agency_url", "https://uic.org")

    # --- agency.txt ---
    providers = [p for p in train_df["service_provider"].dropna().unique() if p]
    agency_rows = [
        {"agency_id": p, "agency_name": p, "agency_url": default_url, "agency_timezone": default_tz}
        for p in providers
    ]
    pd.DataFrame(agency_rows).to_csv(output_dir / "agency.txt", index=False, encoding="utf-8")
    log.info(f"  agency.txt: {len(agency_rows)} agencies")

    # --- stops.txt  (stop_id = UIC code directly) ---
    uic_codes = [u for u in por_df["uic"].dropna().unique() if u] if not por_df.empty else []
    stop_rows = [
        {"stop_id": uic, "stop_name": uic, "stop_lat": "0.0", "stop_lon": "0.0"}
        for uic in uic_codes
    ]
    pd.DataFrame(stop_rows).to_csv(output_dir / "stops.txt", index=False, encoding="utf-8")
    log.info(f"  stops.txt: {len(stop_rows)} stops")

    # --- routes.txt (vectorised: drop_duplicates + column assignment) ---
    routes_src = train_df[train_df["service_number"].fillna("") != ""].drop_duplicates(subset=["service_number"])
    routes_df_out = pd.DataFrame({
        "route_id":         routes_src["service_number"].values,
        "agency_id":        routes_src["service_provider"].fillna("").values,
        "route_short_name": routes_src["service_number"].values,
        "route_long_name":  routes_src["service_name"].fillna("").values if "service_name" in routes_src.columns else [""] * len(routes_src),
        "route_type":       routes_src["service_mode"].map(_SERVICE_MODE_TO_ROUTE_TYPE).fillna("2").values if "service_mode" in routes_src.columns else ["2"] * len(routes_src),
    })
    routes_df_out.to_csv(output_dir / "routes.txt", index=False, encoding="utf-8")
    log.info(f"  routes.txt: {len(routes_df_out)} routes")

    # --- trips.txt (vectorised: direct DataFrame from train_df columns) ---
    trips_df_out = pd.DataFrame({
        "route_id":        train_df["service_number"].fillna("").values,
        "service_id":      ("svc_" + train_df["train_id"].astype(str)).values,
        "trip_id":         ("trip_" + train_df["train_id"].astype(str)).values,
        "trip_headsign":   train_df["service_name"].fillna("").values if "service_name" in train_df.columns else [""] * len(train_df),
        "trip_short_name": train_df["service_number"].fillna("").values,
    })
    trips_df_out.to_csv(output_dir / "trips.txt", index=False, encoding="utf-8")
    log.info(f"  trips.txt: {len(trips_df_out)} trips")

    # --- stop_times.txt (vectorised: _vec_edifact_time + column assignment) ---
    if not por_df.empty:
        trf = por_df["traffic_restriction_code"].fillna("") if "traffic_restriction_code" in por_df.columns else pd.Series([""] * len(por_df), index=por_df.index)
        pickup_col  = trf.map(lambda t: _TRF_TO_PICKUP_DROPOFF.get(t, ("0", "0"))[0])
        dropoff_col = trf.map(lambda t: _TRF_TO_PICKUP_DROPOFF.get(t, ("0", "0"))[1])
        arr_col  = por_df["arrival_time"].fillna("") if "arrival_time" in por_df.columns else pd.Series([""] * len(por_df), index=por_df.index)
        dep_col  = por_df["departure_time"].fillna("") if "departure_time" in por_df.columns else pd.Series([""] * len(por_df), index=por_df.index)
        arr_off  = por_df["arrival_time_offset"].fillna("") if "arrival_time_offset" in por_df.columns else pd.Series([""] * len(por_df), index=por_df.index)
        dep_off  = por_df["departure_time_offset"].fillna("") if "departure_time_offset" in por_df.columns else pd.Series([""] * len(por_df), index=por_df.index)
        st_df_out = pd.DataFrame({
            "trip_id":       ("trip_" + por_df["train_id"].astype(str)).values,
            "arrival_time":  _vec_edifact_time(arr_col, arr_off).values,
            "departure_time": _vec_edifact_time(dep_col, dep_off).values,
            "stop_id":       por_df["uic"].fillna("").values if "uic" in por_df.columns else [""] * len(por_df),
            "stop_sequence": por_df["stop_number"].fillna("").values if "stop_number" in por_df.columns else [""] * len(por_df),
            "pickup_type":   pickup_col.values,
            "drop_off_type": dropoff_col.values,
        })
    else:
        st_df_out = pd.DataFrame(columns=["trip_id", "arrival_time", "departure_time",
                                           "stop_id", "stop_sequence", "pickup_type", "drop_off_type"])
    st_df_out.to_csv(output_dir / "stop_times.txt", index=False, encoding="utf-8")
    log.info(f"  stop_times.txt: {len(st_df_out)} rows")

    # --- calendar.txt + calendar_dates.txt ---
    # _detect_weekly_pattern iterates over the operation_days string per service;
    # use itertuples() (~3× faster than iterrows) since vectorisation is not practical here.
    _CAL_COLS = ["service_id", "monday", "tuesday", "wednesday",
                 "thursday", "friday", "saturday", "sunday", "start_date", "end_date"]
    _CAL_DATE_COLS = ["service_id", "date", "exception_type"]

    calendar_rows: list[dict] = []
    calendar_date_rows: list[dict] = []

    for row in train_df.itertuples(index=False):
        train_id = row.train_id
        service_id = f"svc_{train_id}"
        first_day = getattr(row, "first_day", "") or ""
        last_day = getattr(row, "last_day", "") or ""
        op_days = getattr(row, "operation_days", "") or ""

        if not (first_day and last_day and op_days):
            continue

        pattern = _detect_weekly_pattern(first_day, last_day, op_days)
        if pattern:
            cal_row = {"service_id": service_id}
            cal_row.update(pattern)
            calendar_rows.append(cal_row)
        else:
            calendar_date_rows.extend(
                _to_calendar_dates(service_id, first_day, last_day, op_days)
            )

    if calendar_rows:
        pd.DataFrame(calendar_rows).to_csv(output_dir / "calendar.txt", index=False, encoding="utf-8")
    else:
        pd.DataFrame(columns=_CAL_COLS).to_csv(output_dir / "calendar.txt", index=False, encoding="utf-8")

    if calendar_date_rows:
        pd.DataFrame(calendar_date_rows).to_csv(output_dir / "calendar_dates.txt", index=False, encoding="utf-8")
    else:
        pd.DataFrame(columns=_CAL_DATE_COLS).to_csv(
            output_dir / "calendar_dates.txt", index=False, encoding="utf-8")

    nb_reg = len(calendar_rows)
    nb_irreg = len({r["service_id"] for r in calendar_date_rows})
    log.info(f"  calendar: {nb_reg} regular services, {nb_irreg} irregular (calendar_dates)")

    return {"nb_trips": len(trips_df_out), "nb_stops": len(stop_rows)}
