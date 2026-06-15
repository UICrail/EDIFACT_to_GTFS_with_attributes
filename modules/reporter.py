"""Generate TXT and HTML comparison reports."""

import html
import logging
from collections import defaultdict
from datetime import date
from pathlib import Path

log = logging.getLogger(__name__)

# ── CSS ──────────────────────────────────────────────────────────────────────
_CSS = """
body { font-family: Arial, sans-serif; font-size: 13px; margin: 20px; color: #222; }
h1 { color: #2c3e50; border-bottom: 2px solid #2c3e50; padding-bottom: 6px; }
h2 { color: #34495e; border-bottom: 1px solid #ccc; padding-bottom: 4px; margin-top: 28px; }
h3 { color: #555; margin-top: 18px; }
a { color: #2980b9; text-decoration: none; }
a:hover { text-decoration: underline; }
table { border-collapse: collapse; width: 100%; margin-bottom: 16px; }
th { background: #34495e; color: white; padding: 7px 12px; text-align: left; }
td { padding: 5px 10px; border: 1px solid #ddd; vertical-align: top; }
tr:nth-child(even) td { background: #f9f9f9; }
.ok   { background: #d4edda !important; }
.warn { background: #fff3cd !important; }
.err  { background: #f8d7da !important; }
.skip { background: #e2e3e5 !important; color: #888; }
.mono { font-family: monospace; font-size: 12px; }
.summary-box {
    background: #f4f6f8;
    padding: 12px 16px;
    margin-bottom: 20px;
    border-left: 4px solid #2980b9;
    border-radius: 2px;
}
.nav { background: #ecf0f1; padding: 8px 14px; border-radius: 4px; margin-bottom: 24px; }
.nav a { margin-right: 14px; }
.badge-ok   { background: #27ae60; color: white; padding: 2px 8px; border-radius: 10px; font-size: 11px; }
.badge-warn { background: #f39c12; color: white; padding: 2px 8px; border-radius: 10px; font-size: 11px; }
.badge-err  { background: #e74c3c; color: white; padding: 2px 8px; border-radius: 10px; font-size: 11px; }
details summary { cursor: pointer; font-weight: bold; color: #2980b9; }
details { margin: 8px 0; }
"""

_KNOWN_LOSSES_TRAIN = [
    ("reservation",           "No equivalent in standard GTFS"),
    ("tariff",                "No equivalent in standard GTFS"),
    ("information_provider",  "No equivalent in standard GTFS"),
    ("reservation_company",   "No equivalent in standard GTFS"),
    ("second_service_number", "No equivalent in standard GTFS"),
]
_KNOWN_LOSSES_POR = [
    ("arrival_platform",   "No platform field in standard GTFS"),
    ("departure_platform", "No platform field in standard GTFS"),
    ("property",           "No equivalent in GTFS"),
    ("distance_and_unit",  "Inter-stop distance (MES segment) — not preserved in GTFS"),
    ("loading_vehicles",   "No equivalent in GTFS"),
    ("unloading_vehicles", "No equivalent in GTFS"),
    ("check_in",           "No equivalent in GTFS"),
    ("check_out",          "No equivalent in GTFS"),
]
_KNOWN_LOSSES_ODI = [
    ("PDT (brand/equipment)", "Out of scope — rolling stock data"),
    ("TFF (tariff codes)",    "Out of scope — tariff data"),
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _trunc(s: str, n: int = 60) -> str:
    """Truncate a string for display, appending length if cut."""
    s = str(s)
    if len(s) <= n:
        return s
    return s[:n] + f"… ({len(s)}c)"


def _badge(n: int, low: int = 1, high: int = 500) -> str:
    if n == 0:
        return '<span class="badge-ok">✓ 0</span>'
    if n <= high:
        return f'<span class="badge-warn">⚠ {n:,}</span>'
    return f'<span class="badge-err">✗ {n:,}</span>'


def _severity_class(n: int, high: int = 500) -> str:
    if n == 0:
        return "ok"
    if n <= high:
        return "warn"
    return "err"


def _segment_type_summary(only_orig: list[tuple], only_rebuilt: list[tuple]) -> list[tuple]:
    """Return sorted list of (type, lost_count, gained_count, net) grouped by 3-letter prefix."""
    lost: dict[str, int] = defaultdict(int)
    gained: dict[str, int] = defaultdict(int)
    for seg, cnt in only_orig:
        seg_type = seg[:3].upper() if seg else "???"
        lost[seg_type] += cnt
    for seg, cnt in only_rebuilt:
        seg_type = seg[:3].upper() if seg else "???"
        gained[seg_type] += cnt
    all_types = sorted(set(lost) | set(gained))
    rows = []
    for t in all_types:
        l, g = lost.get(t, 0), gained.get(t, 0)
        rows.append((t, l, g, g - l))
    rows.sort(key=lambda r: -(abs(r[1]) + abs(r[2])))
    return rows


def _html_table(headers: list[str], rows: list[list], classes: list[str]) -> str:
    th = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
    body = ""
    for row, cls in zip(rows, classes):
        tds = "".join(f'<td class="{cls} mono">{html.escape(str(v))}</td>' for v in row)
        body += f"<tr>{tds}</tr>\n"
    return f"<table><tr>{th}</tr>\n{body}</table>"


# ── Field breakdown ───────────────────────────────────────────────────────────

def _field_breakdown_txt(result: dict, total: int, label: str) -> list[str]:
    per_field = result.get("per_field", {})
    field_examples = result.get("field_examples", {})
    if not per_field:
        return []
    lines = [f"\n  Field breakdown ({label}):"]
    for col, cnt in sorted(per_field.items(), key=lambda x: -x[1]):
        pct = cnt / total * 100 if total else 0
        examples = field_examples.get(col, [])
        ex_str = ""
        if examples:
            key, ov, rv = examples[0]
            ex_str = f"  e.g. {_trunc(ov, 40)!r} → {_trunc(rv, 40)!r}"
        lines.append(f"    {col:<28}: {cnt:>6} diffs ({pct:5.1f}%){ex_str}")
    return lines


def _field_breakdown_html(result: dict, total: int, label: str) -> str:
    per_field = result.get("per_field", {})
    field_examples = result.get("field_examples", {})
    if not per_field:
        return f"<p style='color:green'>No differences in {html.escape(label)}.</p>"

    sorted_fields = sorted(per_field.items(), key=lambda x: -x[1])
    rows, classes = [], []
    for col, cnt in sorted_fields:
        pct = cnt / total * 100 if total else 0
        examples = field_examples.get(col, [])
        ex_parts = []
        for key, ov, rv in examples:
            ex_parts.append(
                f"<em>{html.escape(str(key))}</em>: "
                f"<code>{html.escape(_trunc(ov, 50))}</code> → "
                f"<code>{html.escape(_trunc(rv, 50))}</code>"
            )
        ex_html = "<br>".join(ex_parts) if ex_parts else "—"
        rows.append([col, f"{cnt:,}", f"{pct:.1f} %", ex_html])
        classes.append(_severity_class(cnt, high=total // 10 if total else 500))

    # Don't escape the examples column since it already contains HTML
    th = "".join(f"<th>{html.escape(h)}</th>" for h in ["Field", "# diffs", "% compared", "Examples (orig → rebuilt)"])
    body = ""
    for (col, cnt_str, pct_str, ex_html), cls in zip(rows, classes):
        body += (
            f'<tr>'
            f'<td class="{cls} mono">{html.escape(col)}</td>'
            f'<td class="{cls} mono">{html.escape(cnt_str)}</td>'
            f'<td class="{cls} mono">{html.escape(pct_str)}</td>'
            f'<td class="mono">{ex_html}</td>'
            f'</tr>\n'
        )
    return f"<table><tr>{th}</tr>\n{body}</table>"


# ── Main ──────────────────────────────────────────────────────────────────────

def generate_reports(
    csv_result: dict,
    edifact_result: dict,
    orig_path: Path,
    rebuilt_path: Path,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Write comparison_report.txt and comparison_report.html into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()

    train = csv_result.get("train", {})
    por = csv_result.get("por", {})
    odi = csv_result.get("odi", {})
    edifact = edifact_result

    sim = edifact.get("similarity_ratio", 0.0)
    total_orig = edifact.get("total_orig", 0)
    total_rebuilt = edifact.get("total_rebuilt", 0)
    common = edifact.get("common", 0)
    known_loss = edifact.get("known_loss_count", 0)
    only_orig: list[tuple] = edifact.get("only_in_orig", [])
    only_rebuilt: list[tuple] = edifact.get("only_in_rebuilt", [])

    fidelity = (common + known_loss) / total_orig if total_orig else 0.0
    seg_type_summary = _segment_type_summary(only_orig, only_rebuilt)

    nb_train = train.get("compared", 0)
    nb_por = por.get("compared", 0)
    nb_odi = odi.get("compared", 0)

    # ══════════════════════════════════════════════════════════════════════════
    # TXT
    # ══════════════════════════════════════════════════════════════════════════
    lines: list[str] = []

    def _sep(title: str = "") -> None:
        lines.append("")
        if title:
            lines.append(f"{'─' * 60}")
            lines.append(title)
            lines.append(f"{'─' * 60}")
        else:
            lines.append(f"{'═' * 60}")

    lines.append(f"{'═' * 60}")
    lines.append("SKDUPD Roundtrip Comparison Report")
    lines.append(f"{'═' * 60}")
    lines.append(f"Date      : {today}")
    lines.append(f"Original  : {orig_path}")
    lines.append(f"Rebuilt   : {rebuilt_path}")

    _sep("Summary")
    sim_flag = "✓" if sim >= 0.95 else ("⚠" if sim >= 0.80 else "✗")
    lines.append(f"EDIFACT Similarity     : {sim:.1%}  {sim_flag}")
    lines.append(f"Fidelity score         : {fidelity:.1%}  (common segments + known losses / total original)")
    lines.append("")
    train_flag = "✓" if train.get("field_diffs", 0) == 0 else ("⚠" if train.get("field_diffs", 0) <= 500 else "✗")
    por_flag   = "✓" if por.get("field_diffs", 0) == 0 else "✗"
    odi_flag   = "✓" if odi.get("field_diffs", 0) == 0 else "✗"
    lines.append(f"TRAIN : {nb_train:>7} compared  |  {train.get('field_diffs', 0):>7} diffs  |  {train.get('missing', 0):>4} missing  {train_flag}")
    lines.append(f"POR   : {nb_por:>7} compared  |  {por.get('field_diffs', 0):>7} diffs  |  {por.get('missing', 0):>4} missing  {por_flag}")
    lines.append(f"ODI   : {nb_odi:>7} compared  |  {odi.get('field_diffs', 0):>7} diffs  |  {odi.get('missing', 0):>4} missing  {odi_flag}")
    lines.append(f"         (ODI out-of-scope: {odi.get('skipped_pdt', 0)} PDT, {odi.get('skipped_tff', 0)} TFF)")

    # Field breakdown
    for result, total, label in [(train, nb_train, "TRAIN"), (por, nb_por, "POR"), (odi, nb_odi, "ODI")]:
        if result.get("per_field"):
            lines.extend(_field_breakdown_txt(result, total, label))

    _sep("Known losses (out-of-scope fields, not compared)")
    lines.append("  TRAIN:")
    for field, reason in _KNOWN_LOSSES_TRAIN:
        lines.append(f"    {field:<32} — {reason}")
    lines.append("  POR:")
    for field, reason in _KNOWN_LOSSES_POR:
        lines.append(f"    {field:<32} — {reason}")
    lines.append("  ODI:")
    for field, reason in _KNOWN_LOSSES_ODI:
        lines.append(f"    {field:<32} — {reason}")

    _sep("EDIFACT Segments — losses by type")
    lines.append(f"  {'Type':<6} {'Lost':>8} {'Gained':>8} {'Net':>8}")
    lines.append(f"  {'────':<6} {'────────':>8} {'────────':>8} {'────────':>8}")
    for seg_type, lost, gained, net in seg_type_summary:
        net_str = f"+{net}" if net > 0 else str(net)
        lines.append(f"  {seg_type:<6} {lost:>8,} {gained:>8,} {net_str:>8}")
    lines.append(f"\n  Total original  : {total_orig:,}")
    lines.append(f"  Total rebuilt   : {total_rebuilt:,}")
    lines.append(f"  Common segments : {common:,}")
    lines.append(f"  Known losses    : {known_loss:,}  (PDT/TFF/TRF/RLS — excluded from calculation)")

    # Diff details
    if train.get("details"):
        _sep("TRAIN diff details (first 20)")
        for d in train["details"][:20]:
            lines.append(f"  {d['key']} / {d['field']}: {_trunc(d['original'], 50)!r} → {_trunc(d['rebuilt'], 50)!r}")
    if por.get("details"):
        _sep("POR diff details (first 20)")
        for d in por["details"][:20]:
            lines.append(f"  {d['key']} / {d['field']}: {_trunc(d['original'], 50)!r} → {_trunc(d['rebuilt'], 50)!r}")
    if odi.get("details"):
        _sep("ODI diff details (first 20)")
        for d in odi["details"][:20]:
            lines.append(f"  {d['key']} / {d['field']}: {_trunc(d['original'], 50)!r} → {_trunc(d['rebuilt'], 50)!r}")

    if only_orig:
        _sep("Segments only in ORIGINAL (first 50)")
        for seg, cnt in only_orig[:50]:
            lines.append(f"  [{cnt:>6}x] {seg}")
        if len(only_orig) > 50:
            lines.append(f"  … and {len(only_orig) - 50} more variants")
    if only_rebuilt:
        _sep("Segments only in REBUILT (first 50)")
        for seg, cnt in only_rebuilt[:50]:
            lines.append(f"  [{cnt:>6}x] {seg}")
        if len(only_rebuilt) > 50:
            lines.append(f"  … and {len(only_rebuilt) - 50} more variants")

    txt_path = output_dir / "comparison_report.txt"
    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log.info(f"  Written: {txt_path}")

    # ══════════════════════════════════════════════════════════════════════════
    # HTML
    # ══════════════════════════════════════════════════════════════════════════
    sim_cls = "ok" if sim >= 0.95 else ("warn" if sim >= 0.80 else "err")
    fid_cls = "ok" if fidelity >= 0.95 else ("warn" if fidelity >= 0.80 else "err")

    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<title>SKDUPD Roundtrip — {today}</title>",
        f"<style>{_CSS}</style></head><body>",
        f"<h1>SKDUPD Roundtrip Comparison Report</h1>",
        f"<div class='summary-box'>",
        f"<strong>Date:</strong> {today}<br>",
        f"<strong>Original:</strong> {html.escape(str(orig_path))}<br>",
        f"<strong>Rebuilt:</strong> {html.escape(str(rebuilt_path))}",
        f"</div>",
        # Navigation
        "<div class='nav'>",
        "<strong>Sections:</strong> ",
        '<a href="#summary">Summary</a>',
        '<a href="#train">TRAIN</a>',
        '<a href="#por">POR</a>',
        '<a href="#odi">ODI</a>',
        '<a href="#losses">Known losses</a>',
        '<a href="#edifact">EDIFACT</a>',
        "</div>",
    ]

    # ── Summary table ──────────────────────────────────────────────────────
    parts.append('<h2 id="summary">Summary</h2>')
    parts.append("<table>")
    parts.append("<tr><th>Metric</th><th>Value</th></tr>")
    parts.append(
        f"<tr><td>EDIFACT Similarity</td>"
        f"<td class='{sim_cls}' style='font-weight:bold'>{sim:.1%}</td></tr>"
    )
    parts.append(
        f"<tr><td>Overall fidelity score</td>"
        f"<td class='{fid_cls}' style='font-weight:bold'>{fidelity:.1%} "
        f"<small>(common + known losses / total original)</small></td></tr>"
    )
    parts.append(
        f"<tr><td>TRAIN — compared / diffs / missing</td>"
        f"<td>{nb_train:,} / {_badge(train.get('field_diffs', 0))} / {train.get('missing', 0)}</td></tr>"
    )
    parts.append(
        f"<tr><td>POR — compared / diffs / missing</td>"
        f"<td>{nb_por:,} / {_badge(por.get('field_diffs', 0))} / {por.get('missing', 0)}</td></tr>"
    )
    parts.append(
        f"<tr><td>ODI — compared / diffs / missing</td>"
        f"<td>{nb_odi:,} / {_badge(odi.get('field_diffs', 0))} / {odi.get('missing', 0)}</td></tr>"
    )
    parts.append(
        f"<tr class='skip'><td>ODI out-of-scope (PDT/TFF)</td>"
        f"<td>{odi.get('skipped_pdt', 0):,} PDT, {odi.get('skipped_tff', 0):,} TFF</td></tr>"
    )
    parts.append(
        f"<tr><td>EDIFACT Segments — orig / rebuilt / common</td>"
        f"<td>{total_orig:,} / {total_rebuilt:,} / {common:,}</td></tr>"
    )
    parts.append(
        f"<tr class='skip'><td>Known losses excluded (PDT/TFF/TRF/RLS)</td>"
        f"<td>{known_loss:,}</td></tr>"
    )
    parts.append("</table>")

    # ── TRAIN breakdown ────────────────────────────────────────────────────
    parts.append('<h2 id="train">TRAIN — Field differences</h2>')
    parts.append(_field_breakdown_html(train, nb_train, "TRAIN"))
    if train.get("details"):
        n_details = len(train["details"])
        parts.append(f"<details><summary>View line-by-line details ({n_details:,} diffs)</summary>")
        rows_t = [[d["key"], d["field"], _trunc(d["original"], 60), _trunc(d["rebuilt"], 60)]
                  for d in train["details"][:200]]
        parts.append(_html_table(["Train ID", "Field", "Original", "Rebuilt"],
                                 rows_t, ["diff"] * len(rows_t)))
        if n_details > 200:
            parts.append(f"<p><em>Showing first 200 of {n_details:,}.</em></p>")
        parts.append("</details>")

    # ── POR breakdown ──────────────────────────────────────────────────────
    parts.append('<h2 id="por">POR — Field differences</h2>')
    parts.append(_field_breakdown_html(por, nb_por, "POR"))
    if por.get("details"):
        n_details = len(por["details"])
        parts.append(f"<details><summary>View details ({n_details:,} diffs)</summary>")
        rows_p = [[d["key"], d["field"], _trunc(d["original"], 60), _trunc(d["rebuilt"], 60)]
                  for d in por["details"][:200]]
        parts.append(_html_table(["Train|Stop", "Field", "Original", "Rebuilt"],
                                 rows_p, ["diff"] * len(rows_p)))
        parts.append("</details>")

    # ── ODI breakdown ──────────────────────────────────────────────────────
    parts.append('<h2 id="odi">ODI — Field differences</h2>')
    parts.append(_field_breakdown_html(odi, nb_odi, "ODI"))
    if odi.get("details"):
        n_details = len(odi["details"])
        parts.append(f"<details><summary>View details ({n_details:,} diffs)</summary>")
        rows_o = [[d["key"], d["field"], _trunc(d["original"], 60), _trunc(d["rebuilt"], 60)]
                  for d in odi["details"][:200]]
        parts.append(_html_table(["Key", "Field", "Original", "Rebuilt"],
                                 rows_o, ["diff"] * len(rows_o)))
        parts.append("</details>")

    # ── Known losses ───────────────────────────────────────────────────────
    parts.append('<h2 id="losses">Known losses (out-of-scope — not compared)</h2>')
    parts.append('<h3>TRAIN fields not preserved</h3>')
    rows_kl = [[f, r] for f, r in _KNOWN_LOSSES_TRAIN]
    parts.append(_html_table(["Field", "Reason"], rows_kl, ["skip"] * len(rows_kl)))
    parts.append('<h3>POR fields not preserved</h3>')
    rows_kl = [[f, r] for f, r in _KNOWN_LOSSES_POR]
    parts.append(_html_table(["Field", "Reason"], rows_kl, ["skip"] * len(rows_kl)))
    parts.append('<h3>ODI attributes out of scope</h3>')
    rows_kl = [[f, r] for f, r in _KNOWN_LOSSES_ODI]
    parts.append(_html_table(["Type", "Reason"], rows_kl, ["skip"] * len(rows_kl)))

    # ── EDIFACT section ────────────────────────────────────────────────────
    parts.append('<h2 id="edifact">EDIFACT — Segment analysis</h2>')

    # Type summary table
    parts.append("<h3>Losses and gains by segment type</h3>")
    if seg_type_summary:
        seg_rows, seg_classes = [], []
        for seg_type, lost, gained, net in seg_type_summary:
            net_str = f"+{gained:,}" if net > 0 else (f"−{lost:,}" if net < 0 else "0")
            net_cls = "warn" if net > 0 else ("err" if net < 0 else "ok")
            seg_rows.append([seg_type, f"{lost:,}", f"{gained:,}", net_str])
            seg_classes.append(net_cls)
        parts.append(_html_table(
            ["Type", "Lost (original only)", "Gained (rebuilt only)", "Net balance"],
            seg_rows, seg_classes
        ))
    else:
        parts.append("<p style='color:green'>No segment differences.</p>")

    # Detailed lists (collapsible)
    if only_orig:
        parts.append(f"<details><summary>Segments only in ORIGINAL — {sum(c for _, c in only_orig):,} occurrences, {len(only_orig):,} variants</summary>")
        rows_oo = [[seg, f"{cnt:,}"] for seg, cnt in only_orig[:300]]
        parts.append(_html_table(["Segment", "Occurrences"], rows_oo, ["err"] * len(rows_oo)))
        if len(only_orig) > 300:
            parts.append(f"<p><em>Showing first 300 of {len(only_orig):,} variants.</em></p>")
        parts.append("</details>")
    else:
        parts.append("<p style='color:green'>No segment losses.</p>")

    if only_rebuilt:
        parts.append(f"<details><summary>Segments only in REBUILT — {sum(c for _, c in only_rebuilt):,} occurrences, {len(only_rebuilt):,} variants</summary>")
        rows_or = [[seg, f"{cnt:,}"] for seg, cnt in only_rebuilt[:300]]
        parts.append(_html_table(["Segment", "Occurrences"], rows_or, ["warn"] * len(rows_or)))
        if len(only_rebuilt) > 300:
            parts.append(f"<p><em>Showing first 300 of {len(only_rebuilt):,} variants.</em></p>")
        parts.append("</details>")
    else:
        parts.append("<p style='color:green'>No unexpected segments.</p>")

    parts.append("</body></html>")

    html_path = output_dir / "comparison_report.html"
    html_path.write_text("\n".join(parts), encoding="utf-8")
    log.info(f"  Written: {html_path}")

    return txt_path, html_path
