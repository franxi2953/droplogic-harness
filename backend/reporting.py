"""Constrained, run-scoped report generation.

This is deliberately not a shell or Python execution tool.  It consumes the
dashboard event log for one run and writes a small, deterministic report into
that run's artifact sandbox.  The agent can then use the official filesystem
MCP to inspect or download those files.
"""

from __future__ import annotations

import html
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any


def report_directory(run_dir: Path) -> Path:
    directory = run_dir / "artifacts" / "report"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _events(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "events.jsonl"
    if not path.exists():
        return []
    result: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                result.append(value)
    return result


def _pdf_text(value: str) -> str:
    # The minimal PDF writer uses a single-byte Helvetica font.
    value = value.encode("ascii", "replace").decode("ascii")
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _write_pdf(path: Path, lines: list[str]) -> None:
    stream_lines = ["BT", "/F1 10 Tf", "50 770 Td"]
    for index, line in enumerate(lines[:48]):
        if index:
            stream_lines.append("0 -14 Td")
        stream_lines.append(f"({_pdf_text(line[:120])}) Tj")
    stream_lines.append("ET")
    stream = "\n".join(stream_lines).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(output)


def generate_run_report(run_dir: Path, run_id: str) -> dict[str, Any]:
    """Generate JSON, SVG and PDF artifacts for exactly ``run_dir``."""
    events = _events(run_dir)
    counts = Counter(str(event.get("type") or "unknown") for event in events)
    errors = [
        str(event.get("error") or event.get("message") or event.get("text") or "")[:240]
        for event in events
        if str(event.get("level") or "").lower() == "error"
        or str(event.get("type") or "").endswith("error")
    ]
    timestamps = [event.get("ts") for event in events if event.get("ts")]
    summary = {
        "run_id": run_id,
        "generated_at": time.time(),
        "event_count": len(events),
        "event_types": dict(counts.most_common()),
        "first_event_at": timestamps[0] if timestamps else None,
        "last_event_at": timestamps[-1] if timestamps else None,
        "error_count": len(errors),
        "errors": errors[:20],
    }
    output_dir = report_directory(run_dir)
    (output_dir / "report.json").write_text(json.dumps(summary, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")

    rows = list(counts.most_common(12))
    width, height = 900, max(220, 100 + 28 * len(rows))
    max_count = max((count for _, count in rows), default=1)
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#15171d"/>',
        f'<text x="24" y="32" fill="#f5f5f7" font-family="sans-serif" font-size="20">DropLogic run {html.escape(run_id)}</text>',
    ]
    for index, (event_type, count) in enumerate(rows):
        y = 62 + index * 28
        bar = int(560 * count / max_count)
        svg.append(f'<text x="24" y="{y + 15}" fill="#c9d1d9" font-family="monospace" font-size="12">{html.escape(event_type[:42])}</text>')
        svg.append(f'<rect x="330" y="{y}" width="{bar}" height="18" rx="4" fill="#4aa3df"/>')
        svg.append(f'<text x="{340 + bar}" y="{y + 14}" fill="#f5f5f7" font-family="sans-serif" font-size="12">{count}</text>')
    svg.append("</svg>\n")
    (output_dir / "event_types.svg").write_text("\n".join(svg), encoding="utf-8")

    pdf_lines = [
        "DropLogic run report",
        f"Run: {run_id}",
        f"Events: {len(events)}",
        f"Errors: {len(errors)}",
        "",
    ] + [f"{event_type}: {count}" for event_type, count in rows]
    _write_pdf(output_dir / "report.pdf", pdf_lines)
    return {
        "ok": True,
        "run_id": run_id,
        "output_dir": str(output_dir),
        "files": ["report.json", "event_types.svg", "report.pdf"],
        "event_count": len(events),
        "error_count": len(errors),
    }
