"""Rebuild SKDUPD CSV files from GTFS data + trip_od_attributes.txt."""

import csv
import logging
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

_ROUTE_TYPE_TO_SERVICE_MODE = {
    "0": "60",
    "2": "37",
    "3": "70",
    "4": "50",
}

_PICKUP_DROPOFF_TO_TRF = {
    ("0", "0"): "",
    ("0", "1"): "1",
    ("1", "0"): "2",
    ("1", "1"): "4",
    ("3", "3"): "3",
}

# merits-convert expects UTF-8 without BOM; utf-8-sig on the header causes the first
# field name to be read as ﻿"reference" which the tool does not recognise.
_CSV_WRITE_OPTS: dict = dict(sep=";", encoding="utf-8", index=False, quoting=csv.QUOTE_ALL)


def _gtfs_time_to_edifact(gtfs_time: str) -> tuple[str, str]:
    """Convert GTFS HH:MM:SS (hours may exceed 23) to (HHMM, offset_str)."""
    if not gtfs_time:
        return "", ""
    parts = gtfs_time.split(":")
    if len(parts) < 2:
        return "", ""
    try:
        hh = int(parts[0])
        mm = int(parts[1])
    except ValueError:
        return "", ""
    offset = hh // 24
    hh_norm = hh % 24
    return f"{hh_norm:02d}{mm:02d}", (str(offset) if offset else "")


def _vec_gtfs_time(series: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Vectorised _gtfs_time_to_edifact applied to a whole column at once."""
    filled = series.fillna("")
    parts = filled.str.split(":", expand=True).reindex(columns=[0, 1, 2], fill_value="0")
    hh = pd.to_numeric(parts[0], errors="coerce").fillna(0).astype(int)
    mm = pd.to_numeric(parts[1], errors="coerce").fillna(0).astype(int)
    offset = hh // 24
    hh_norm = hh % 24
    time_str = hh_norm.map("{:02d}".format) + mm.map("{:02d}".format)
    time_str = time_str.where(filled.str.len() > 0, "")
    offset_str = offset.astype(str).where(offset > 0, "")
    return time_str, offset_str


def _rebuild_operation_days(
    first_day: str, last_day: str, cal_row, exc_pairs: list
) -> str:
    """Reconstruct operation_days binary string from pre-grouped calendar data.

    Uses pd.date_range + numpy indexing instead of Python while loops —
    one vectorised operation covers the full date range regardless of length.
    """
    try:
        start = date.fromisoformat(first_day)
        end = date.fromisoformat(last_day)
    except ValueError:
        return ""
    n = (end - start).days + 1
    if n <= 0:
        return ""

    bits = np.zeros(n, dtype=np.uint8)

    if cal_row is not None:
        day_names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        pattern = np.array([int(cal_row.get(d, "0") or "0") for d in day_names], dtype=np.uint8)
        weekdays = pd.date_range(start=first_day, periods=n, freq="D").weekday.to_numpy()
        bits = pattern[weekdays]

    for pair in (exc_pairs or []):
        ex_date_str = str(pair[0])
        ex_type = str(pair[1]) if len(pair) > 1 else "1"
        if len(ex_date_str) == 8:
            try:
                ex_d = date(int(ex_date_str[:4]), int(ex_date_str[4:6]), int(ex_date_str[6:8]))
                i = (ex_d - start).days
                if 0 <= i < n:
                    bits[i] = 1 if ex_type == "1" else 0
            except (ValueError, TypeError):
                continue

    return "".join(map(str, bits.tolist()))


def _write_df(df: pd.DataFrame, path: Path) -> None:
    df.fillna("").to_csv(path, **_CSV_WRITE_OPTS)


def build_csv_from_gtfs(gtfs_data: dict, output_dir: Path, gtfs_config: dict) -> None:
    """Rebuild all 5 SKDUPD CSV files from GTFS data."""
    trips_df: pd.DataFrame = gtfs_data.get("trips", pd.DataFrame())
    stop_times_df: pd.DataFrame = gtfs_data.get("stop_times", pd.DataFrame())
    routes_df: pd.DataFrame = gtfs_data.get("routes", pd.DataFrame())
    calendar_df: pd.DataFrame = gtfs_data.get("calendar", pd.DataFrame())
    cal_dates_df: pd.DataFrame = gtfs_data.get("calendar_dates", pd.DataFrame())
    attrs_df: pd.DataFrame = gtfs_data.get("attributes", pd.DataFrame())

    route_map = routes_df.set_index("route_id").to_dict("index") if not routes_df.empty else {}

    # Pre-group calendar data once — O(M+K) total instead of O(N*(M+K)) per trip.
    # The merits stream reader requires consistent train_id ordering; calendar lookup
    # must not be the bottleneck on large timetables.
    cal_by_sid: dict = {}
    if not calendar_df.empty and "service_id" in calendar_df.columns:
        for sid, grp in calendar_df.groupby("service_id"):
            cal_by_sid[sid] = grp.iloc[0]

    caldates_by_sid: dict[str, list] = {}
    if not cal_dates_df.empty and "service_id" in cal_dates_df.columns and "date" in cal_dates_df.columns:
        exc_cols = ["date"] + (["exception_type"] if "exception_type" in cal_dates_df.columns else [])
        for sid, grp in cal_dates_df.groupby("service_id"):
            rows = grp[exc_cols].values.tolist()
            # Ensure each entry is always a 2-element list [date_str, exc_type]
            if len(exc_cols) == 1:
                caldates_by_sid[sid] = [[r[0], "1"] for r in rows]
            else:
                caldates_by_sid[sid] = rows

    # --- meta.csv ---
    validity_first = ""
    validity_last = ""
    if not calendar_df.empty and "start_date" in calendar_df.columns:
        all_starts = [d for d in calendar_df["start_date"] if d]
        all_ends = [d for d in calendar_df["end_date"] if d]
        if all_starts:
            s = min(all_starts)
            validity_first = date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        if all_ends:
            e = max(all_ends)
            validity_last = date(int(e[:4]), int(e[4:6]), int(e[6:8])).isoformat()
    elif not cal_dates_df.empty and "date" in cal_dates_df.columns:
        all_dates = [d for d in cal_dates_df["date"] if d]
        if all_dates:
            s = min(all_dates)
            e = max(all_dates)
            validity_first = date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
            validity_last = date(int(e[:4]), int(e[4:6]), int(e[6:8])).isoformat()

    _write_df(pd.DataFrame([{
        "reference": datetime.now().strftime("%Y-%m-%dT%H%M%S"),
        "validity_first_date": validity_first,
        "validity_last_date": validity_last,
        "originator": "0000",
    }]), output_dir / "meta.csv")

    # --- SKDUPD_TRAIN.csv ---
    train_rows: list[dict] = []
    nb_trips = len(trips_df)
    _TRAIN_LOG_EVERY = max(1, nb_trips // 20)
    log.info(f"  Building SKDUPD_TRAIN.csv ({nb_trips} trips)...")
    for idx, (_, trip) in enumerate(trips_df.iterrows()):
        trip_id = trip.get("trip_id", "")
        train_id = trip_id[5:] if trip_id.startswith("trip_") else trip_id
        service_id = trip.get("service_id", "")
        route_id = trip.get("route_id", "")
        route = route_map.get(route_id, {})
        service_mode = _ROUTE_TYPE_TO_SERVICE_MODE.get(route.get("route_type", "2"), "37")
        service_provider = route.get("agency_id", "")

        # O(1) dict lookups — calendar data was pre-grouped above
        cal_row = cal_by_sid.get(service_id)
        exc_pairs = caldates_by_sid.get(service_id, [])

        first_day = last_day = op_days = ""
        if cal_row is not None:
            s = cal_row.get("start_date", "")
            e = cal_row.get("end_date", "")
            if s and e:
                first_day = date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
                last_day = date(int(e[:4]), int(e[4:6]), int(e[6:8])).isoformat()

        if not first_day and exc_pairs:
            date_strs = sorted(str(p[0]) for p in exc_pairs if p[0])
            if date_strs:
                s, e = date_strs[0], date_strs[-1]
                first_day = date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
                last_day = date(int(e[:4]), int(e[4:6]), int(e[6:8])).isoformat()

        if first_day and last_day:
            op_days = _rebuild_operation_days(first_day, last_day, cal_row, exc_pairs)

        train_rows.append({
            "train_id": train_id,
            "service_number": trip.get("trip_short_name", "") or route_id,
            "reservation": "",
            "tariff": "",
            "service_mode": service_mode,
            "service_name": trip.get("trip_headsign", ""),
            "service_provider": service_provider,
            "information_provider": "",
            "reservation_company": "",
            "first_day": first_day,
            "last_day": last_day,
            "operation_days": op_days,
            "second_service_number": "",
        })
        if nb_trips > 0 and (idx + 1) % _TRAIN_LOG_EVERY == 0:
            log.info(f"    TRAIN: {idx + 1}/{nb_trips} ({(idx + 1) / nb_trips:.0%})")

    _TRAIN_COLS = ["train_id", "service_number", "reservation", "tariff", "service_mode",
                   "service_name", "service_provider", "information_provider",
                   "reservation_company", "first_day", "last_day", "operation_days",
                   "second_service_number"]
    train_df_out = pd.DataFrame(train_rows, columns=_TRAIN_COLS) if train_rows else pd.DataFrame(columns=_TRAIN_COLS)
    if not train_df_out.empty:
        train_df_out["_sort"] = pd.to_numeric(train_df_out["train_id"], errors="coerce").fillna(float("inf"))
        train_df_out = train_df_out.sort_values(["_sort", "train_id"]).drop(columns=["_sort"]).reset_index(drop=True)
    _write_df(train_df_out, output_dir / "SKDUPD_TRAIN.csv")
    log.info(f"  SKDUPD_TRAIN.csv: {len(train_rows)} rows")

    # --- SKDUPD_POR.csv ---
    _POR_COLS = ["por_id", "train_id", "stop_number", "uic", "arrival_time",
                 "arrival_time_offset", "departure_time", "departure_time_offset",
                 "arrival_platform", "departure_platform", "property",
                 "traffic_restriction_code", "distance_and_unit", "loading_vehicles",
                 "unloading_vehicles", "check_out", "check_in"]

    if not stop_times_df.empty:
        nb_por = len(stop_times_df)
        log.info(f"  Building SKDUPD_POR.csv ({nb_por} stop times)...")

        st = stop_times_df.copy()
        st["_seq"] = pd.to_numeric(st["stop_sequence"], errors="coerce").fillna(0)
        st = st.sort_values(["trip_id", "_seq"]).reset_index(drop=True)

        # Vectorised prefix strip
        st["train_id"] = st["trip_id"].str[5:].where(st["trip_id"].str.startswith("trip_"), st["trip_id"])

        # Vectorised time conversion
        arr_col = st["arrival_time"].fillna("") if "arrival_time" in st.columns else pd.Series([""] * len(st), index=st.index)
        dep_col = st["departure_time"].fillna("") if "departure_time" in st.columns else pd.Series([""] * len(st), index=st.index)
        arr_time, arr_off = _vec_gtfs_time(arr_col)
        dep_time, dep_off = _vec_gtfs_time(dep_col)

        # trf lookup — small dict, list comprehension faster than map/merge for tuples
        pickup_col = st["pickup_type"].fillna("0") if "pickup_type" in st.columns else pd.Series(["0"] * len(st), index=st.index)
        dropoff_col = st["drop_off_type"].fillna("0") if "drop_off_type" in st.columns else pd.Series(["0"] * len(st), index=st.index)
        trf_vals = [_PICKUP_DROPOFF_TO_TRF.get((p, d), "") for p, d in zip(pickup_col, dropoff_col)]

        por_df_out = pd.DataFrame({
            "por_id":                   [str(i) for i in range(1, nb_por + 1)],
            "train_id":                 st["train_id"].values,
            "stop_number":              st["stop_sequence"].fillna("").values,
            "uic":                      st["stop_id"].fillna("").values if "stop_id" in st.columns else [""] * nb_por,
            "arrival_time":             arr_time.values,
            "arrival_time_offset":      arr_off.values,
            "departure_time":           dep_time.values,
            "departure_time_offset":    dep_off.values,
            "arrival_platform":         "",
            "departure_platform":       "",
            "property":                 "",
            "traffic_restriction_code": trf_vals,
            "distance_and_unit":        "",
            "loading_vehicles":         "",
            "unloading_vehicles":       "",
            "check_out":                "",
            "check_in":                 "",
        })[_POR_COLS]

        # Sort by (train_id numeric, stop_number numeric) — merits stream reader requirement
        por_df_out["_tid"] = pd.to_numeric(por_df_out["train_id"], errors="coerce").fillna(float("inf"))
        por_df_out["_sn"]  = pd.to_numeric(por_df_out["stop_number"], errors="coerce").fillna(0)
        por_df_out = por_df_out.sort_values(["_tid", "train_id", "_sn"]).drop(
            columns=["_tid", "_sn"]
        ).reset_index(drop=True)

        _write_df(por_df_out, output_dir / "SKDUPD_POR.csv")
        log.info(f"  SKDUPD_POR.csv: {nb_por} rows")
    else:
        _write_df(pd.DataFrame(columns=_POR_COLS), output_dir / "SKDUPD_POR.csv")
        log.info("  SKDUPD_POR.csv: 0 rows")

    # --- SKDUPD_ODI.csv ---
    _ODI_COLS = ["odi_id", "train_id", "from_stop_number", "to_stop_number",
                 "tff_or_asd_or_ser", "reservation", "equipment", "tariff_or_quantity"]

    if not attrs_df.empty:
        attrs = attrs_df[attrs_df["attribute_type"].isin(["ASD", "SER"])].copy().reset_index(drop=True)
        if not attrs.empty:
            train_ids = attrs["trip_id"].str[5:].where(
                attrs["trip_id"].str.startswith("trip_"), attrs["trip_id"]
            ).values
            tff = np.where(
                attrs["attribute_type"].values == "ASD",
                "S" + attrs["attribute_code"].fillna("").values,
                "F" + attrs["attribute_code"].fillna("").values,
            )
            tariff_qty = np.where(
                attrs["attribute_type"].values == "SER",
                attrs["quantity"].fillna("").values,
                "",
            )
            odi_df_out = pd.DataFrame({
                "odi_id":             [str(i) for i in range(1, len(attrs) + 1)],
                "train_id":           train_ids,
                "from_stop_number":   attrs["from_stop_sequence"].fillna("").values,
                "to_stop_number":     attrs["to_stop_sequence"].fillna("").values,
                "tff_or_asd_or_ser":  tff,
                "reservation":        attrs["reservation"].fillna("").values,
                "equipment":          "",
                "tariff_or_quantity": tariff_qty,
            })[_ODI_COLS]

            odi_df_out["_tid"]  = pd.to_numeric(odi_df_out["train_id"], errors="coerce").fillna(float("inf"))
            odi_df_out["_oid"]  = pd.to_numeric(odi_df_out["odi_id"], errors="coerce").fillna(0)
            odi_df_out = odi_df_out.sort_values(["_tid", "train_id", "_oid"]).drop(
                columns=["_tid", "_oid"]
            ).reset_index(drop=True)

            _write_df(odi_df_out, output_dir / "SKDUPD_ODI.csv")
            log.info(f"  SKDUPD_ODI.csv: {len(odi_df_out)} rows")
        else:
            _write_df(pd.DataFrame(columns=_ODI_COLS), output_dir / "SKDUPD_ODI.csv")
            log.info("  SKDUPD_ODI.csv: 0 rows")
    else:
        _write_df(pd.DataFrame(columns=_ODI_COLS), output_dir / "SKDUPD_ODI.csv")
        log.info("  SKDUPD_ODI.csv: 0 rows")

    # --- SKDUPD_RELATION.csv (header only — relations out of scope) ---
    _write_df(
        pd.DataFrame(columns=["relation_id", "por_id", "train_id",
                               "service", "relation", "transfer_time", "certainty"]),
        output_dir / "SKDUPD_RELATION.csv"
    )
    log.info("  SKDUPD_RELATION.csv: header only")
