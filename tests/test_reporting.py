from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.reporting import generate_run_report


class ReportingTests(unittest.TestCase):
    def test_report_is_run_scoped_and_writes_svg_pdf_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run-1"
            run_dir.mkdir()
            (run_dir / "events.jsonl").write_text(
                json.dumps({"type": "agent_prompt", "ts": "2026-01-01T00:00:00Z"})
                + "\n"
                + json.dumps({"type": "mcp_tool_result", "ok": True})
                + "\n"
                + json.dumps({"type": "agent_response", "level": "error", "error": "failed"})
                + "\n",
                encoding="utf-8",
            )
            result = generate_run_report(run_dir, "run-1")
            output = run_dir / "artifacts" / "report"
            self.assertTrue(result["ok"])
            self.assertEqual(set(result["files"]), {"report.json", "event_types.svg", "report.pdf"})
            self.assertTrue((output / "report.json").exists())
            self.assertTrue((output / "event_types.svg").read_text(encoding="utf-8").startswith("<svg"))
            self.assertTrue((output / "report.pdf").read_bytes().startswith(b"%PDF-1.4"))
            self.assertEqual(json.loads((output / "report.json").read_text())["error_count"], 1)

