"""Compare two EDIFACT SKDUPD files at the segment level using Counter."""

import logging
from collections import Counter
from pathlib import Path

log = logging.getLogger(__name__)

# Envelope/interchange segments — excluded from content comparison
_ENVELOPE_PREFIXES = {"UIB", "UIH", "HDR", "ORG", "MSD", "UIT", "UIZ"}

# Segment prefixes that are known losses in the roundtrip
_KNOWN_LOSS_PREFIXES = {"PDT", "TFF", "TRF", "RLS"}


def parse_segments(path: Path) -> list[str]:
    """
    Parse an EDIFACT .r file into a list of significant (non-envelope) segments.
    Returns segments as stripped strings, envelope segments excluded.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    raw = text.split("'")
    segments = []
    for seg in raw:
        seg = seg.strip().strip("\n").strip()
        if not seg:
            continue
        prefix = seg.split("+")[0].split(":")[0].strip()
        if prefix in _ENVELOPE_PREFIXES:
            continue
        segments.append(seg)
    return segments


def compare_edifact(orig_path: Path, rebuilt_path: Path, skip_known_losses: bool = True) -> dict:
    """
    Compare two EDIFACT files segment-by-segment using Counter difference.

    Returns dict:
      - similarity_ratio: float (0..1)
      - total_orig: int
      - total_rebuilt: int
      - common: int
      - only_in_orig: list of (segment, count) — unexpected losses
      - only_in_rebuilt: list of (segment, count) — unexpected additions
      - known_loss_count: int — segments skipped because prefix is a known loss
    """
    if not orig_path.exists():
        log.warning(f"Original EDIFACT not found: {orig_path}")
        return {"similarity_ratio": 0.0, "total_orig": 0, "total_rebuilt": 0,
                "common": 0, "only_in_orig": [], "only_in_rebuilt": [], "known_loss_count": 0}

    if not rebuilt_path.exists():
        log.warning(f"Rebuilt EDIFACT not found: {rebuilt_path}")
        return {"similarity_ratio": 0.0, "total_orig": 0, "total_rebuilt": 0,
                "common": 0, "only_in_orig": [], "only_in_rebuilt": [], "known_loss_count": 0}

    log.info(f"  Parsing original: {orig_path.name}")
    orig_segs = parse_segments(orig_path)
    log.info(f"  Parsing rebuilt:  {rebuilt_path.name}")
    rebuilt_segs = parse_segments(rebuilt_path)

    orig_counter = Counter(orig_segs)
    rebuilt_counter = Counter(rebuilt_segs)

    known_loss_count = 0
    if skip_known_losses:
        known_segs_orig = {s: c for s, c in orig_counter.items()
                           if any(s.startswith(p) for p in _KNOWN_LOSS_PREFIXES)}
        for seg, cnt in known_segs_orig.items():
            del orig_counter[seg]
            known_loss_count += cnt

        known_segs_rebuilt = {s: c for s, c in rebuilt_counter.items()
                               if any(s.startswith(p) for p in _KNOWN_LOSS_PREFIXES)}
        for seg in known_segs_rebuilt:
            del rebuilt_counter[seg]

    common_counter = orig_counter & rebuilt_counter
    common = sum(common_counter.values())
    total_orig = sum(orig_counter.values())
    total_rebuilt = sum(rebuilt_counter.values())

    denom = total_orig + total_rebuilt
    similarity_ratio = (2 * common / denom) if denom > 0 else 1.0

    only_in_orig = sorted(
        (s, c) for s, c in (orig_counter - rebuilt_counter).items()
    )
    only_in_rebuilt = sorted(
        (s, c) for s, c in (rebuilt_counter - orig_counter).items()
    )

    log.info(
        f"  Similarity: {similarity_ratio:.2%} "
        f"(orig={total_orig}, rebuilt={total_rebuilt}, common={common}, "
        f"known_losses_skipped={known_loss_count})"
    )

    return {
        "similarity_ratio": similarity_ratio,
        "total_orig": total_orig,
        "total_rebuilt": total_rebuilt,
        "common": common,
        "only_in_orig": only_in_orig,
        "only_in_rebuilt": only_in_rebuilt,
        "known_loss_count": known_loss_count,
    }
