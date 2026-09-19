"""Optional real-container smoke tests: docker exec <name> python -m unittest researcher.test_container -v."""
import importlib
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from .execution import Execution


@unittest.skipUnless(os.environ.get("RESEARCHER_CONTAINER") == "1" and Path("/.dockerenv").exists(), "Requires researcher Docker image")
class ContainerTests(unittest.TestCase):
    def test_scientific_packages_and_readonly_mounts(self):
        for name in ("numpy", "scipy", "pandas", "matplotlib", "PIL", "sklearn", "skimage", "reportlab", "pypdf", "pyarrow", "openpyxl"):
            importlib.import_module(name)
        for source in Path("/sources").iterdir():
            with self.assertRaises(OSError):
                with tempfile.TemporaryFile(dir=source):
                    pass

    def test_exec_incremental_output_and_cross_session_access(self):
        with tempfile.TemporaryDirectory(dir="/runs") as folder, tempfile.TemporaryDirectory(dir="/runs") as other:
            marker = Path(other) / "value.txt"
            marker.write_text("cross-session")
            cancel = threading.Event()
            engine = Execution(folder, "full", cancel)
            try:
                result = engine.call("exec", {"command": "python -u -c 'import time; print(42); time.sleep(2); print(43)'"})
                output = result["output"]
                while result["exit_code"] is None or result["more_output"]:
                    result = engine.call("process", {"process_id": result["process_id"]})
                    output += result["output"]
                self.assertIn("42", output)
                self.assertIn("43", output)
                self.assertEqual(engine.call("read_file", {"path": str(marker)}), "cross-session")
                engine.call("write_file", {"path": str(marker), "content": "updated"})
                self.assertEqual(marker.read_text(), "updated")
                result = engine.call("exec", {"command": "sleep 60", "timeout_seconds": 1})
                deadline = time.monotonic() + 5
                while result["exit_code"] is None and time.monotonic() < deadline:
                    result = engine.call("process", {"process_id": result["process_id"]})
                self.assertIsNotNone(result["exit_code"])
                self.assertTrue(result["timed_out_or_cancelled"])
                result = engine.call("exec", {"command": "sleep 60"})
                cancel.set()
                time.sleep(.4)
                self.assertIsNotNone(engine.processes[result["process_id"]]["process"].poll())
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
