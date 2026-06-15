"""Subprocess wrapper for the merits skdupd2csv and csv2skdupd CLI tools."""

import re
import shutil
import subprocess
import logging
from pathlib import Path

log = logging.getLogger(__name__)


def _normalize_hdr_validity(text: str) -> str:
    """Ensure the 273 (first/last date of validity) item is first in the HDR composite field.

    merits-convert requires validity_code 273 to appear before other codes (11, 45, etc.)
    in the second data element of the HDR segment. Some SKDUPD producers place 45 (creation
    date) first, which causes the tool to reject the file.
    """
    def _reorder(match):
        prefix = match.group(1)    # e.g. "HDR+81+"
        composite = match.group(2) # e.g. "45:2026-06-09T1550*273:2025-12-14/2026-12-12"
        suffix = match.group(3)    # rest of segment up to "'"
        items = composite.split("*")
        items_273 = [i for i in items if i.startswith("273:")]
        items_other = [i for i in items if not i.startswith("273:")]
        if items_273:
            items = items_273 + items_other
        return prefix + "*".join(items) + suffix

    return re.sub(r"(HDR\+\d+\+)([^+']+)(\+[^']*')", _reorder, text)


def run_skdupd2csv(command: str, input_file: Path, output_dir: Path) -> None:
    """Run skdupd2csv to convert a SKDUPD .r file to CSV files in output_dir.

    The tool expects to be run in a directory containing the .r file and writes
    CSV files to that same directory. The HDR segment is normalized before the
    tool is invoked so that validity_code 273 always appears first.
    """
    tmp_r = output_dir / "SKDUPD.r"
    text = input_file.read_text(encoding="utf-8", errors="replace")
    normalized = _normalize_hdr_validity(text)
    if normalized != text:
        log.info("  HDR validity codes reordered (273 moved to first position)")
    tmp_r.write_text(normalized, encoding="utf-8")
    try:
        result = subprocess.run(
            [command],
            capture_output=True, text=True, cwd=str(output_dir)
        )
        if result.stdout:
            log.debug(result.stdout.strip())
        if result.stderr:
            log.debug(result.stderr.strip())
        if result.returncode != 0:
            raise RuntimeError(
                f"skdupd2csv failed (exit {result.returncode}):\n{result.stderr}"
            )
        # merits-convert exits 0 even on error — verify that CSV files were produced
        csv_files = list(output_dir.glob("*.csv"))
        if not csv_files:
            tool_log = output_dir / "merits-convert.log"
            log_content = ""
            if tool_log.exists():
                try:
                    log_content = "\n  merits-convert.log:\n    " + "\n    ".join(
                        tool_log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
                    )
                except OSError:
                    pass
            raise RuntimeError(
                f"skdupd2csv ran (exit 0) but produced no CSV files in {output_dir}."
                f"{log_content}"
            )
    finally:
        if tmp_r.exists():
            tmp_r.unlink()


def run_csv2skdupd(command: str, input_dir: Path, output_file: Path) -> None:
    """Run csv2skdupd to convert CSV files in input_dir to a SKDUPD .r file.

    The tool is run in input_dir (where the CSV files are). The generated .r
    file is then moved to output_file. As a fallback, also checks the Python
    process's working directory in case the tool ignores cwd.
    """
    input_dir = input_dir.resolve()
    process_cwd = Path.cwd().resolve()

    existing_in_input = set(input_dir.glob("*.r"))
    existing_in_cwd = set(process_cwd.glob("*.r")) if process_cwd != input_dir else set()

    log.debug(f"csv2skdupd: running in {input_dir}")
    result = subprocess.run(
        [command],
        capture_output=True, text=True, cwd=str(input_dir)
    )
    if result.stdout:
        log.debug(result.stdout.strip())
    if result.stderr:
        log.debug(result.stderr.strip())
    if result.returncode != 0:
        raise RuntimeError(
            f"csv2skdupd failed (exit {result.returncode}):\n{result.stderr}"
        )

    # Look for the new .r file — first in input_dir, then in the process cwd
    new_r = [f for f in input_dir.glob("*.r") if f not in existing_in_input]
    if not new_r and process_cwd != input_dir:
        new_r = [f for f in process_cwd.glob("*.r") if f not in existing_in_cwd]
        if new_r:
            log.info(f"  .r file found in process cwd ({process_cwd}), not in input_dir")

    if not new_r:
        # Also try a recursive search under input_dir
        new_r = [
            f for f in input_dir.rglob("*.r")
            if f not in existing_in_input
        ]
        if new_r:
            log.info(f"  .r file found in subdirectory: {new_r[0]}")

    if not new_r:
        present = sorted(f.name for f in input_dir.iterdir())
        tool_log = input_dir / "merits-convert.log"
        log_content = ""
        if tool_log.exists():
            try:
                log_content = "\n  merits-convert.log:\n    " + "\n    ".join(
                    tool_log.read_text(encoding="utf-8", errors="replace").splitlines()
                )
            except OSError:
                pass
        raise RuntimeError(
            f"csv2skdupd succeeded but no .r file was created.\n"
            f"  Looked in: {input_dir} (recursive)\n"
            f"         and: {process_cwd}\n"
            f"  Files in input_dir: {present}"
            f"{log_content}"
        )

    output_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(new_r[0]), str(output_file))
    log.info(f"  Moved {new_r[0].name} → {output_file}")
