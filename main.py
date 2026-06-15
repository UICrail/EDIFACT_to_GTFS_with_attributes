"""
EDIFACT SKDUPD ↔ GTFS converter with attribute preservation.

Usage:
    python main.py [--config config.json] [--step all|to-gtfs|to-skdupd|compare]
"""

import argparse
import json
import logging
import sys
from pathlib import Path

# --- module imports -----------------------------------------------------------
sys.path.insert(0, str(Path(__file__).parent))

from modules.merits_runner import run_skdupd2csv, run_csv2skdupd
from modules.skdupd_merger import merge_skdupd_files
from modules.csv_reader import read_all_csv
from modules.gtfs_builder import build_gtfs
from modules.attributes_extractor import extract_attributes
from modules.gtfs_reader import read_gtfs_and_attributes
from modules.csv_builder import build_csv_from_gtfs
from modules.comparator import compare_csv
from modules.edifact_comparator import compare_edifact
from modules.reporter import generate_reports

# --- logging -----------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)


def load_config(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _step_to_gtfs(cfg: dict, base_out: Path) -> Path:
    """Merge SKDUPD files → CSV → GTFS + trip_od_attributes.txt. Returns original .r path."""
    skdupd_dir = Path(cfg["input"]["skdupd_dir"])
    r_files = sorted(skdupd_dir.glob("*.r"))
    if not r_files:
        log.error(f"No .r files found in {skdupd_dir}")
        sys.exit(1)

    log.info(f"Step 1: Found {len(r_files)} SKDUPD file(s) in {skdupd_dir}")

    merged_dir = base_out / "merged_skdupd"
    merged_dir.mkdir(parents=True, exist_ok=True)

    if len(r_files) == 1:
        skdupd_input = r_files[0]
        log.info(f"         Single file — skipping merge: {skdupd_input.name}")
    else:
        skdupd_input = merged_dir / "SKDUPD_merged.r"
        log.info(f"         Merging {len(r_files)} files → {skdupd_input.name}")
        merge_skdupd_files(r_files, skdupd_input)

    csv_orig_dir = base_out / "csv_original"
    csv_orig_dir.mkdir(parents=True, exist_ok=True)
    log.info(f"Step 2: Running skdupd2csv → {csv_orig_dir}")
    run_skdupd2csv(cfg["tools"]["skdupd2csv"], skdupd_input, csv_orig_dir)

    log.info("Step 3: Reading CSV files")
    csv_data = read_all_csv(csv_orig_dir)

    gtfs_dir = base_out / "gtfs"
    gtfs_dir.mkdir(parents=True, exist_ok=True)
    log.info(f"Step 4: Building GTFS → {gtfs_dir}")
    stats = build_gtfs(csv_data, gtfs_dir, cfg.get("gtfs", {}))
    log.info(f"         {stats['nb_trips']} trips, {stats['nb_stops']} stops")

    attr_path = gtfs_dir / "trip_od_attributes.txt"
    log.info(f"Step 5: Extracting attributes → {attr_path}")
    nb_attrs = extract_attributes(csv_data, attr_path)
    log.info(f"         {nb_attrs} attribute rows written")

    return skdupd_input


def _step_to_skdupd(cfg: dict, base_out: Path) -> Path:
    """GTFS + attributes → rebuilt CSV → SKDUPD. Returns rebuilt .r path."""
    gtfs_dir = base_out / "gtfs"
    log.info(f"Step 6: Reading GTFS from {gtfs_dir}")
    gtfs_data = read_gtfs_and_attributes(gtfs_dir)

    csv_rebuilt_dir = base_out / "csv_rebuilt"
    csv_rebuilt_dir.mkdir(parents=True, exist_ok=True)
    log.info(f"Step 7: Rebuilding CSV → {csv_rebuilt_dir}")
    build_csv_from_gtfs(gtfs_data, csv_rebuilt_dir, cfg.get("gtfs", {}))

    rebuilt_dir = base_out / "skdupd_rebuilt"
    rebuilt_dir.mkdir(parents=True, exist_ok=True)
    rebuilt_path = rebuilt_dir / "SKDUPD_rebuilt.r"
    log.info(f"Step 8: Running csv2skdupd → {rebuilt_path}")
    run_csv2skdupd(cfg["tools"]["csv2skdupd"], csv_rebuilt_dir, rebuilt_path)

    return rebuilt_path


def _step_compare(cfg: dict, base_out: Path, orig_path: Path, rebuilt_path: Path) -> None:
    """Compare original vs rebuilt CSV + EDIFACT and write reports."""
    skip = cfg.get("comparison", {}).get("skip_known_losses", True)

    csv_orig_dir = base_out / "csv_original"
    csv_rebuilt_dir = base_out / "csv_rebuilt"
    reports_dir = base_out / "reports"

    log.info("Step 9: Comparing CSV files")
    csv_result = compare_csv(csv_orig_dir, csv_rebuilt_dir, skip_known_losses=skip)

    log.info("Step 10: Comparing EDIFACT segments")
    edifact_result = compare_edifact(orig_path, rebuilt_path, skip_known_losses=skip)

    log.info(f"Step 11: Writing reports → {reports_dir}")
    txt_path, html_path = generate_reports(
        csv_result, edifact_result, orig_path, rebuilt_path, reports_dir
    )

    sim = edifact_result.get("similarity_ratio", 0.0)
    log.info(f"\n{'='*60}")
    log.info(f"  Similarity ratio: {sim:.1%}")
    log.info(f"  TXT report: {txt_path}")
    log.info(f"  HTML report: {html_path}")
    log.info(f"{'='*60}")


def main() -> None:
    parser = argparse.ArgumentParser(description="EDIFACT SKDUPD ↔ GTFS converter")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument(
        "--step",
        choices=["all", "to-gtfs", "to-skdupd", "compare"],
        default="all",
        help="Pipeline step to execute",
    )
    args = parser.parse_args()

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        log.error(f"Config file not found: {cfg_path}")
        sys.exit(1)

    cfg = load_config(cfg_path)
    base_out = Path(cfg["output"]["base_dir"])
    base_out.mkdir(parents=True, exist_ok=True)

    step = args.step

    orig_path: Path | None = None
    rebuilt_path: Path | None = None

    if step in ("all", "to-gtfs"):
        orig_path = _step_to_gtfs(cfg, base_out)

    if step in ("all", "to-skdupd"):
        rebuilt_path = _step_to_skdupd(cfg, base_out)

    if step in ("all", "compare"):
        if orig_path is None:
            # Locate the original .r that was used in a prior run
            merged_dir = base_out / "merged_skdupd"
            merged_candidate = merged_dir / "SKDUPD_merged.r"
            if merged_candidate.exists():
                orig_path = merged_candidate
            else:
                skdupd_dir = Path(cfg["input"]["skdupd_dir"])
                r_files = sorted(skdupd_dir.glob("*.r"))
                if r_files:
                    orig_path = r_files[0]

        if rebuilt_path is None:
            rebuilt_path = base_out / "skdupd_rebuilt" / "SKDUPD_rebuilt.r"

        if orig_path is None or not orig_path.exists():
            log.error("Cannot find original SKDUPD .r file for comparison.")
            sys.exit(1)
        if not rebuilt_path.exists():
            log.error(f"Rebuilt SKDUPD not found: {rebuilt_path}")
            sys.exit(1)

        _step_compare(cfg, base_out, orig_path, rebuilt_path)

    log.info("Done.")


if __name__ == "__main__":
    main()
