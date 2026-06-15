"""Extract ASD and SER attributes from SKDUPD_ODI.csv → trip_od_attributes.txt."""

import logging
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

_HEADER = [
    "trip_id", "from_stop_sequence", "to_stop_sequence",
    "attribute_type", "attribute_code", "reservation", "quantity",
]


def extract_attributes(csv_data: dict, output_path: Path) -> int:
    """
    Read SKDUPD_ODI.csv and write trip_od_attributes.txt with ASD and SER rows.
    PDT (equipment non-empty) and TFF (prefix 'P') are skipped with a log message.
    Returns the number of attribute rows written.
    """
    odi_df: pd.DataFrame = csv_data.get("odi", pd.DataFrame())

    if odi_df.empty:
        pd.DataFrame(columns=_HEADER).to_csv(output_path, index=False, encoding="utf-8")
        log.info("  trip_od_attributes.txt: 0 rows written")
        return 0

    code = odi_df["tff_or_asd_or_ser"].fillna("") if "tff_or_asd_or_ser" in odi_df.columns else pd.Series([""] * len(odi_df), index=odi_df.index)
    prefix = code.str[:1]
    equipment = odi_df["equipment"].fillna("") if "equipment" in odi_df.columns else pd.Series([""] * len(odi_df), index=odi_df.index)

    skipped_pdt = int(((equipment != "") & (code == "")).sum())
    skipped_tff = int((prefix == "P").sum())

    if skipped_pdt:
        log.info(f"  Skipped {skipped_pdt} PDT rows (brand/equipment — out of scope for now)")
    if skipped_tff:
        log.info(f"  Skipped {skipped_tff} TFF rows (tariff — out of scope for now)")

    active_mask = prefix.isin(["S", "F"])
    active = odi_df[active_mask].copy()

    if active.empty:
        pd.DataFrame(columns=_HEADER).to_csv(output_path, index=False, encoding="utf-8")
        log.info("  trip_od_attributes.txt: 0 rows written")
        return 0

    active_code   = code[active.index]
    active_prefix = prefix[active.index]

    active["trip_id"]        = "trip_" + active["train_id"].astype(str)
    active["attribute_type"] = np.where(active_prefix == "S", "ASD", "SER")
    active["attribute_code"] = active_code.str[1:].values

    result = active.rename(columns={
        "from_stop_number":   "from_stop_sequence",
        "to_stop_number":     "to_stop_sequence",
        "tariff_or_quantity": "quantity",
    })

    # Select and order the output columns; fill missing ones with empty string
    out_df = pd.DataFrame({col: result.get(col, "") for col in _HEADER})
    out_df.to_csv(output_path, index=False, encoding="utf-8")
    log.info(f"  trip_od_attributes.txt: {len(out_df)} rows written")
    return len(out_df)
