import tempfile
import unittest
from pathlib import Path
from backend.recorder import RunRecorder
from backend.context_builder import tool_origin_fields, summarize_event_line


class ToolOriginTests(unittest.TestCase):
    def test_origin_survives_recording_and_context_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = RunRecorder(Path(directory))
            for via, actor in (("dashboard_user", "operator"), ("preset.imaging", "operator"),
                               ("agent", "agent"), ("automatic_checkpoint", "dashboard")):
                with self.subTest(via=via):
                    event = recorder.append("mcp_tool_call", tool="save_runtime_checkpoint", via=via)
                    self.assertEqual(event["provenance"]["actor"], actor)
                    self.assertEqual(tool_origin_fields(event)["provenance"], event["provenance"])
                    self.assertIn(f"[{actor}]", summarize_event_line(event))
            event = recorder.append("dashboard_tool_call", tool="dashboard_wait_for_event", via="agent")
            self.assertEqual(event["provenance"]["actor"], "agent")
