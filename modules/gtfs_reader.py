"""Read GTFS files and trip_od_attributes.txt into a structured dict."""

import logging
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

_GTFS_FILES = [
    "trips", "stop_times", "routes", "agency",
    "stops", "calendar", "calendar_dates",
]
_READ_OPTS: dict = dict(dtype=str, keep_default_na=False, encoding="utf-8")


def read_gtfs_and_attributes(gtfs_dir: Path) -> dict[str, pd.DataFrame]:
    """
    Load standard GTFS txt files + trip_od_attributes.txt.
    Missing files are returned as empty DataFrames.
    """
    data: dict[str, pd.DataFrame] = {}

    for name in _GTFS_FILES:
        path = gtfs_dir / f"{name}.txt"
        if path.exists():
            df = pd.read_csv(path, **_READ_OPTS).fillna("")
            data[name] = df
            log.info(f"  {name}.txt: {len(df)} rows")
        else:
            data[name] = pd.DataFrame()
            log.warning(f"  {name}.txt not found — empty DataFrame")

    attrs_path = gtfs_dir / "trip_od_attributes.txt"
    if attrs_path.exists():
        df = pd.read_csv(attrs_path, **_READ_OPTS).fillna("")
        data["attributes"] = df
        log.info(f"  trip_od_attributes.txt: {len(df)} rows")
    else:
        data["attributes"] = pd.DataFrame()
        log.warning("  trip_od_attributes.txt not found — no attributes will be rebuilt")

    return data
