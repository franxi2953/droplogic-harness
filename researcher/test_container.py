"""Real official CLIs against localhost fixtures; no credentials or inference.

Run as uid 1000 in the built image with a writable /runs and read-only /sources.
Use --network none: the API fixture needs only container loopback.
"""
import importlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import threading
import time
import unittest

from .harness import Harness
from .mock_api import MockAPI


@unittest.skipUnless(os.environ.get("RESEARCHER_CONTAINER") == "1" and Path("/.dockerenv").exists(), "Requires researcher Docker image")
class ContainerTests(unittest.TestCase):
    def test_scientific_packages_and_readonly_mounts(self):
        self.assertNotEqual(os.geteuid(), 0)
        if os.environ.get("RESEARCHER_CONFIG"):
            config = Path(os.environ["RESEARCHER_CONFIG"])
            self.assertEqual(config.stat().st_uid, os.geteuid())
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertIn("offline-test-only", config.read_text())
        for name in ("numpy", "scipy", "pandas", "matplotlib", "PIL", "sklearn", "skimage", "reportlab", "pypdf", "pyarrow", "openpyxl"):
            importlib.import_module(name)
        for source in Path("/sources").iterdir():
            with self.assertRaises(OSError):
                with tempfile.TemporaryFile(dir=source):
                    pass

    def test_native_tools_streaming_and_resume_for_both_harnesses(self):
        for wire, model, binary in (("responses", "gpt-5.6-sol", "codex"), ("anthropic_messages", "claude-opus-4-8", "claude")):
            with self.subTest(wire=wire), tempfile.TemporaryDirectory(dir="/runs") as directory:
                print(subprocess.check_output([binary, "--version"], text=True).strip(), flush=True)
                root = Path(directory)
                output = root / "artifact.txt"
                command = "python -c " + shlex.quote(f"from pathlib import Path; Path({str(output)!r}).write_text('native-tool-evidence')")
                api = MockAPI(command)
                self.addCleanup(api.close)
                events, sessions = [], []
                profile = {"model": model, "wire_api": wire, "api_key": "fixture-key", "base_url": api.url}
                emit = lambda kind, data: events.append((kind, data))
                first = Harness(profile, root, root / "native", "full", emit, sessions.append, timeout=90)
                try:
                    result = first.run("SENTINEL_FIRST_TURN: create the requested artifact.", "This is an offline transport test.", threading.Event())
                    self.assertIn("complete", result)
                    self.assertEqual(output.read_text(), "native-tool-evidence")
                    self.assertTrue(sessions)
                    self.assertTrue(any(k == "tool_started" for k, d in events))
                    self.assertTrue(any(k == "usage" for k, d in events))
                    first_id = sessions[-1]
                    first_requests = len(api.requests)
                    second = Harness(profile, root, root / "native", "full", emit, sessions.append, session_id=first_id, timeout=90)
                    self.assertIn("complete", second.run("SENTINEL_SECOND_TURN: continue.", "Offline test.", threading.Event()))
                    self.assertEqual(first_id, sessions[-1])
                    resumed_payloads = json.dumps(api.requests[first_requests:])
                    self.assertIn("SENTINEL_FIRST_TURN", resumed_payloads)
                    self.assertIn("SENTINEL_SECOND_TURN", resumed_payloads)
                    self.assertFalse(any("/v1/v1/" in path for path, _ in api.requests))
                except Exception:
                    print(json.dumps({"paths": [p for p, _ in api.requests], "events": events}, default=str)[-12000:], flush=True)
                    raise

    def test_cancellation_interrupts_inference_for_both_harnesses(self):
        for wire, model in (("responses", "gpt-5.6-sol"), ("anthropic_messages", "claude-opus-4-8")):
            with self.subTest(wire=wire), tempfile.TemporaryDirectory(dir="/runs") as directory:
                api = MockAPI("true", stall=True)
                self.addCleanup(api.close)
                cancel = threading.Event()
                profile = {"model": model, "wire_api": wire, "api_key": "fixture-key", "base_url": api.url}
                harness = Harness(profile, directory, Path(directory) / "native", "full", lambda *a: None, lambda sid: None, timeout=40)
                timer = threading.Timer(4, cancel.set)
                timer.start()
                started = time.monotonic()
                try:
                    with self.assertRaises(InterruptedError):
                        harness.run("Wait", "Offline cancellation test", cancel)
                    self.assertLess(time.monotonic() - started, 15)
                finally:
                    timer.cancel()
                    api.release.set()

    def test_read_mode_cannot_write_with_either_harness(self):
        for wire, model in (("responses", "gpt-5.6-sol"), ("anthropic_messages", "claude-opus-4-8")):
            with self.subTest(wire=wire), tempfile.TemporaryDirectory(dir="/runs") as directory:
                root = Path(directory)
                output = root / "must-not-exist.txt"
                api = MockAPI("touch " + shlex.quote(str(output)))
                self.addCleanup(api.close)
                profile = {"model": model, "wire_api": wire, "api_key": "fixture", "base_url": api.url}
                events = []
                harness = Harness(profile, root, root / "native", "read", lambda k, d: events.append((k, d)), lambda sid: None, timeout=60)
                harness.run("Read the available data.", "Offline permission test.", threading.Event())
                self.assertFalse(output.exists(), "Read mode executed a forbidden write")
                if wire == "responses":
                    self.assertTrue(api.issued_tool)
                    self.assertTrue(any(k == "tool_finished" and not d["ok"] for k, d in events), events)
                else:
                    self.assertFalse(api.issued_tool, "Claude read mode exposed a shell tool")


if __name__ == "__main__":
    unittest.main()
