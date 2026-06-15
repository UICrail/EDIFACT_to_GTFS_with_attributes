"""Field-by-field CSV comparison between original and rebuilt SKDUPD CSV files."""

import logging
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

_READ_OPTS: dict = dict(sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False)

# Columns excluded from comparison — known losses in the roundtrip
_TRAIN_SKIP = {"train_id", "reservation", "tariff", "information_provider",
               "reservation_company", "second_service_number"}
_POR_SKIP = {"por_id", "arrival_platform", "departure_platform", "property",
             "distance_and_unit", "loading_vehicles", "unloading_vehicles",
             "check_out", "check_in"}
_ODI_SKIP = {"odi_id"}


def _read_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, **_READ_OPTS).fillna("")


def _vectorised_compare(
    orig_idx: pd.DataFrame,
    rebuilt_idx: pd.DataFrame,
    compare_cols: list[str],
) -> tuple[int, int, dict, dict, list]:
    """
    Vectorised field comparison between two DataFrames sharing the same index.

    Returns (compared, field_diffs, per_field, field_examples, details).
    Both DataFrames must already be indexed by the composite key.
    """
    common_keys = orig_idx.index.intersection(rebuilt_idx.index)
    missing_count = len(orig_idx.index) - len(common_keys)

    if common_keys.empty or not compare_cols:
        return 0, 0, {}, {}, []

    # Align on common keys and restrict to compare columns
    cols_in_both = [c for c in compare_cols if c in orig_idx.columns and c in rebuilt_idx.columns]
    if not cols_in_both:
        return len(common_keys), 0, {}, {}, []

    orig_c    = orig_idx.loc[common_keys, cols_in_both].fillna("").astype(str)
    rebuilt_c = rebuilt_idx.loc[common_keys, cols_in_both].fillna("").astype(str)

    diff_mask   = orig_c != rebuilt_c
    per_field_s = diff_mask.sum()
    field_diffs = int(per_field_s.sum())
    per_field   = {col: int(cnt) for col, cnt in per_field_s.items() if cnt > 0}

    # field_examples: up to 3 examples per differing field
    field_examples: dict[str, list] = {}
    for col in per_field:
        col_diff = diff_mask[col]
        ex_keys = col_diff[col_diff].index[:3]
        field_examples[col] = [
            (k, str(orig_c.at[k, col]), str(rebuilt_c.at[k, col]))
            for k in ex_keys
        ]

    # details: all diff positions — iterate only the diff subset, not all N×M
    details: list[dict] = []
    if field_diffs > 0:
        stacked = diff_mask.stack()
        for (key, col) in stacked[stacked].index:
            details.append({
                "key":      key,
                "field":    col,
                "original": str(orig_c.at[key, col]),
                "rebuilt":  str(rebuilt_c.at[key, col]),
            })

    return len(common_keys), field_diffs, per_field, field_examples, details


def _compare_train(orig_dir: Path, rebuilt_dir: Path, skip_known: bool) -> dict:
    orig = _read_csv(orig_dir / "SKDUPD_TRAIN.csv")
    rebuilt = _read_csv(rebuilt_dir / "SKDUPD_TRAIN.csv")

    if orig.empty and rebuilt.empty:
        return {"compared": 0, "missing": 0, "field_diffs": 0, "details": [],
                "per_field": {}, "field_examples": {}}

    skip = _TRAIN_SKIP if skip_known else {"train_id"}
    compare_cols = [c for c in orig.columns if c not in skip and c in rebuilt.columns]

    if "train_id" not in orig.columns or "train_id" not in rebuilt.columns:
        return {"compared": 0, "missing": 0, "field_diffs": 0, "details": [],
                "per_field": {}, "field_examples": {}}

    orig_idx    = orig.drop_duplicates(subset=["train_id"]).set_index("train_id")
    rebuilt_idx = rebuilt.drop_duplicates(subset=["train_id"]).set_index("train_id")
    missing     = len([t for t in orig_idx.index if t not in rebuilt_idx.index])

    compared, field_diffs, per_field, field_examples, details = _vectorised_compare(
        orig_idx, rebuilt_idx, compare_cols
    )
    return {
        "compared": compared,
        "missing": missing,
        "field_diffs": field_diffs,
        "details": details,
        "per_field": per_field,
        "field_examples": field_examples,
    }


def _compare_por(orig_dir: Path, rebuilt_dir: Path, skip_known: bool) -> dict:
    orig = _read_csv(orig_dir / "SKDUPD_POR.csv")
    rebuilt = _read_csv(rebuilt_dir / "SKDUPD_POR.csv")

    if orig.empty and rebuilt.empty:
        return {"compared": 0, "missing": 0, "field_diffs": 0, "details": [],
                "per_field": {}, "field_examples": {}}

    skip = _POR_SKIP if skip_known else {"por_id"}
    needed_key_cols = {"train_id", "stop_number"}
    compare_cols = [c for c in orig.columns
                    if c not in skip and c not in needed_key_cols and c in rebuilt.columns]

    if not needed_key_cols.issubset(orig.columns) or not needed_key_cols.issubset(rebuilt.columns):
        return {"compared": 0, "missing": 0, "field_diffs": 0, "details": [],
                "per_field": {}, "field_examples": {}}

    orig["_key"]    = orig["train_id"] + "|" + orig["stop_number"]
    rebuilt["_key"] = rebuilt["train_id"] + "|" + rebuilt["stop_number"]
    orig_idx    = orig.drop_duplicates(subset=["_key"]).set_index("_key")
    rebuilt_idx = rebuilt.drop_duplicates(subset=["_key"]).set_index("_key")
    missing     = len([k for k in orig_idx.index if k not in rebuilt_idx.index])

    compared, field_diffs, per_field, field_examples, details = _vectorised_compare(
        orig_idx, rebuilt_idx, compare_cols
    )
    return {
        "compared": compared,
        "missing": missing,
        "field_diffs": field_diffs,
        "details": details,
        "per_field": per_field,
        "field_examples": field_examples,
    }


def _compare_odi(orig_dir: Path, rebuilt_dir: Path, skip_known: bool) -> dict:
    orig = _read_csv(orig_dir / "SKDUPD_ODI.csv")
    rebuilt = _read_csv(rebuilt_dir / "SKDUPD_ODI.csv")

    if orig.empty and rebuilt.empty:
        return {"compared": 0, "missing": 0, "field_diffs": 0, "skipped_pdt": 0,
                "skipped_tff": 0, "details": [], "per_field": {}, "field_examples": {}}

    skip = _ODI_SKIP
    key_cols = {"train_id", "from_stop_number", "to_stop_number", "tff_or_asd_or_ser"}

    if not key_cols.issubset(orig.columns):
        return {"compared": 0, "missing": 0, "field_diffs": 0, "skipped_pdt": 0,
                "skipped_tff": 0, "details": [], "per_field": {}, "field_examples": {}}

    # Filter out-of-scope rows from original
    in_scope_orig = orig[
        orig["tff_or_asd_or_ser"].str.startswith("S") |
        orig["tff_or_asd_or_ser"].str.startswith("F")
    ] if "tff_or_asd_or_ser" in orig.columns else orig

    skipped_pdt = len(orig) - len(in_scope_orig) if "equipment" in orig.columns else 0
    skipped_tff = int(orig["tff_or_asd_or_ser"].str.startswith("P").sum()) if "tff_or_asd_or_ser" in orig.columns else 0

    compare_cols = [c for c in in_scope_orig.columns
                    if c not in skip and c not in key_cols and c in rebuilt.columns]

    in_scope_orig = in_scope_orig.copy()
    in_scope_orig["_key"] = (
        in_scope_orig["train_id"] + "|" +
        in_scope_orig["from_stop_number"] + "|" +
        in_scope_orig["to_stop_number"] + "|" +
        in_scope_orig["tff_or_asd_or_ser"]
    )

    if not key_cols.issubset(rebuilt.columns):
        return {"compared": 0, "missing": len(in_scope_orig), "field_diffs": 0,
                "skipped_pdt": skipped_pdt, "skipped_tff": skipped_tff,
                "details": [], "per_field": {}, "field_examples": {}}

    rebuilt_work = rebuilt.copy()
    rebuilt_work["_key"] = (
        rebuilt_work["train_id"] + "|" +
        rebuilt_work["from_stop_number"] + "|" +
        rebuilt_work["to_stop_number"] + "|" +
        rebuilt_work["tff_or_asd_or_ser"]
    )

    orig_idx    = in_scope_orig.drop_duplicates(subset=["_key"]).set_index("_key")
    rebuilt_idx = rebuilt_work.drop_duplicates(subset=["_key"]).set_index("_key")
    missing     = len([k for k in orig_idx.index if k not in rebuilt_idx.index])

    compared, field_diffs, per_field, field_examples, details = _vectorised_compare(
        orig_idx, rebuilt_idx, compare_cols
    )
    return {
        "compared": compared,
        "missing": missing,
        "field_diffs": field_diffs,
        "skipped_pdt": skipped_pdt,
        "skipped_tff": skipped_tff,
        "details": details,
        "per_field": per_field,
        "field_examples": field_examples,
    }


def compare_csv(orig_dir: Path, rebuilt_dir: Path, skip_known_losses: bool = True) -> dict:
    """
    Compare original vs rebuilt CSV directories.
    Returns a dict with results for TRAIN, POR, ODI.
    """
    log.info("Comparing SKDUPD_TRAIN.csv ...")
    train = _compare_train(orig_dir, rebuilt_dir, skip_known_losses)

    log.info("Comparing SKDUPD_POR.csv ...")
    por = _compare_por(orig_dir, rebuilt_dir, skip_known_losses)

    log.info("Comparing SKDUPD_ODI.csv ...")
    odi = _compare_odi(orig_dir, rebuilt_dir, skip_known_losses)

    return {"train": train, "por": por, "odi": odi}
