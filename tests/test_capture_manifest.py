import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from backend.capture_manifest import read_capture_manifest


class CaptureManifestTests(unittest.TestCase):
    def test_paused_melting_is_not_reported_as_completed(self):
        from backend.state_events import observed_state, terminal_outcome, START_TO_SOURCE
        state = observed_state("melting_curve", {"running": False, "completed": False, "ok": True, "paused": True})
        outcome = terminal_outcome("melting_curve", state)
        self.assertFalse(outcome["completed"])
        self.assertEqual(outcome["reason"], "paused")
        self.assertEqual(START_TO_SOURCE["resume_melting_curve_capture"], "melting_curve")

    def test_all_images_and_provenance_are_read_not_only_summary_sample(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            data = {"captures": [{"droplet_id": i, "captures": [
                {"path": f"{i}-{channel}.png", "channel": channel, "acquisition": {"frame_number": i}}
                for channel in ("Brightfield", "FAM")]} for i in range(20)]}
            path.write_text(json.dumps(data))
            records = read_capture_manifest(str(path))
            self.assertEqual(len(records), 40)
            self.assertEqual(records[-1]["droplet_id"], 19)
            self.assertEqual(records[-1]["channel"], "FAM")
            self.assertEqual(records[-1]["acquisition"]["frame_number"], 19)
            data["captures"].pop()
            path.write_text(json.dumps(data))
            self.assertEqual(len(read_capture_manifest(str(path))), 38)

    def test_dashboard_emits_all_40_once(self):
        from backend.server import CockpitApp
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            paths = [str(Path(directory) / f"image{i}.png") for i in range(40)]
            path.write_text(json.dumps({"captures": [{"droplet_id": 7, "captures": [{"path": p} for p in paths]}]}))
            app = object.__new__(CockpitApp)
            app._melting_curve_seen_captures = set()
            app.record_for_run = AsyncMock()
            status = {"results": [{"index": 0, "capture": {"metadata_path": str(path), "paths_sample": paths[:8]}}]}
            asyncio.run(app.emit_melting_curve_capture_events(status, routine_id="one", run_id="run"))
            asyncio.run(app.emit_melting_curve_capture_events(status, routine_id="one", run_id="run"))
            self.assertEqual(app.record_for_run.await_count, 40)


if __name__ == "__main__":
    unittest.main()
