"""Merge multiple SKDUPD .r files into one by extracting all PRD groups."""

import logging
from pathlib import Path

log = logging.getLogger(__name__)

_ENVELOPE_HEADERS = {"UIB", "UIH", "MSD", "ORG", "HDR"}
_ENVELOPE_FOOTERS = {"UIT", "UIZ"}


def _split_segments(text: str) -> list[str]:
    """Split EDIFACT text into segments on the apostrophe terminator."""
    segments = []
    for seg in text.split("'\n"):
        seg = seg.strip()
        if seg:
            segments.append(seg)
    return segments


def _update_uit(footer_segments: list[str], total_segment_count: int) -> list[str]:
    """Replace the count in UIT+<N> with the actual merged segment count."""
    updated = []
    for seg in footer_segments:
        if seg[:3].upper() == "UIT":
            updated.append(f"UIT+{total_segment_count}")
        else:
            updated.append(seg)
    return updated


def merge_skdupd_files(input_files: list[Path], output_file: Path) -> None:
    """
    Merge N SKDUPD .r files into one:
    - Envelope headers (UIB/UIH/MSD/ORG/HDR) taken from the first file only.
    - All PRD content segments concatenated from every file.
    - Envelope footers (UIT/UIZ) taken from the first file only, with UIT
      count updated to reflect the actual total number of segments.

    UIT+<N> must equal the number of segments from UIH to UIT inclusive
    (UIB and UIZ are interchange-level and excluded from the count).
    """
    header_segments: list[str] = []
    footer_segments: list[str] = []
    all_content_segments: list[str] = []

    for i, file_path in enumerate(input_files):
        log.info(f"  Reading {file_path.name} ...")
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.error(f"  Cannot read {file_path}: {exc}")
            raise

        segments = _split_segments(text)
        in_header = True
        in_footer = False
        file_content: list[str] = []

        for seg in segments:
            prefix = seg[:3].upper()
            if prefix in _ENVELOPE_FOOTERS:
                in_footer = True
            if in_header and prefix not in _ENVELOPE_HEADERS:
                in_header = False

            if in_header:
                if i == 0:
                    header_segments.append(seg)
            elif in_footer:
                if i == 0:
                    footer_segments.append(seg)
            else:
                file_content.append(seg)

        log.info(f"    → {len(file_content)} content segments")
        all_content_segments.extend(file_content)

    log.info(f"Total content segments across all files: {len(all_content_segments)}")

    # UIT count = segments from UIH to UIT inclusive (UIB excluded, UIZ excluded)
    headers_without_uib = [s for s in header_segments if s[:3].upper() != "UIB"]
    uit_count = len(headers_without_uib) + len(all_content_segments) + 1
    footer_segments = _update_uit(footer_segments, uit_count)
    log.info(f"UIT segment count updated to {uit_count}")

    with open(output_file, "w", encoding="utf-8") as fh:
        for seg in header_segments:
            fh.write(seg + "'\n")
        for seg in all_content_segments:
            fh.write(seg + "'\n")
        for seg in footer_segments:
            fh.write(seg + "'\n")

    log.info(f"Merged SKDUPD written → {output_file}")
