"""Read CSV files produced by skdupd2csv into pandas DataFrames."""

import logging
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

_CANONICAL = {
    "train":    "SKDUPD_TRAIN.csv",
    "por":      "SKDUPD_POR.csv",
    "odi":      "SKDUPD_ODI.csv",
    "relation": "SKDUPD_RELATION.csv",
    "meta":     "meta.csv",
}

# skdupd2csv outputs: semicolon delimiter, UTF-8-sig (BOM), all values quoted
_READ_OPTS: dict = dict(sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False)


def _find_csv(directory: Path, key: str) -> Path:
    canonical = directory / _CANONICAL[key]
    if canonical.exists():
        return canonical
    for f in sorted(directory.glob("*.csv")):
        if key.lower() in f.stem.lower():
            return f
    raise FileNotFoundError(f"Cannot find '{key}' CSV in {directory}")


def read_all_csv(directory: Path) -> dict[str, pd.DataFrame]:
    """
    Load the 5 SKDUPD CSV files from a skdupd2csv output directory.
    Returns dict with keys: train, por, odi, relation, meta.
    Missing files become empty DataFrames (with a warning).
    """
    result: dict[str, pd.DataFrame] = {}
    for key in _CANONICAL:
        try:
            path = _find_csv(directory, key)
            df = pd.read_csv(path, **_READ_OPTS).fillna("")
            result[key] = df
            log.info(f"  {path.name}: {len(df)} rows")
        except FileNotFoundError:
            log.warning(f"  {key} CSV not found in {directory} — using empty DataFrame")
            result[key] = pd.DataFrame()
    return result
