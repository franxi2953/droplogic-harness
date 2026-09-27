import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.live_snapshot import LiveSnapshotMixin


class _ProgressApp(LiveSnapshotMixin):
    def __init__(self, log_path: Path):
        self.mcp = SimpleNamespace(errlog_path=str(log_path))
        self.messages = []

    async def broadcast_json(self, payload):
        self.messages.append(payload)


class InitializationProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_tails_real_boxmini_log_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mcp.stderr.log"
            path.write_text("old line\n", encoding="utf-8")
            app = _ProgressApp(path)
            task = asyncio.create_task(app._tail_initialization_progress("load_system"))
            await asyncio.sleep(0.01)
            with path.open("a", encoding="utf-8") as handle:
                handle.write("INFO BOXMini initialization started\n")
                handle.write("INFO XY Stage initialized with params\n")
                handle.flush()
            await asyncio.sleep(0.12)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            phases = [item["phase"] for item in app.messages]
            self.assertIn("Starting BoxMini initialization", phases)
            self.assertIn("Initializing XY stage", phases)

    async def test_progress_finishes_successfully_after_call(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mcp.stderr.log"
            path.write_text("", encoding="utf-8")

            class MCP:
                errlog_path = str(path)

                async def call_tool_timed(self, *args, **kwargs):
                    with path.open("a", encoding="utf-8") as handle:
                        handle.write("INFO BOXMini initialized successfully\n")
                        handle.flush()
                    await asyncio.sleep(0.1)
                    return {"system": {"loaded": True}}, {"mcp_call_seconds": 0.1}

            app = _ProgressApp(path)
            app.mcp = MCP()
            result, _timing = await app._call_mcp_timed_with_initialization_progress("load_system", {})
            self.assertTrue(result["system"]["loaded"])
            self.assertEqual(app.messages[-1]["status"], "success")
            self.assertEqual(app.messages[-1]["percent"], 100)


if __name__ == "__main__":
    unittest.main()
