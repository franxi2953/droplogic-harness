import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.atomic_state import write_atomic_text
from backend.state_events import StateEventsMixin


class AtomicEventStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = StateEventsMixin()
        self.app.recorder = SimpleNamespace(runs_dir=self.root)
        self.app._event_wakeups = {}
        self.app._init_state_events()

    def test_windows_access_denied_retries_then_commits_full_state(self):
        self.app._event_wakeups = {"s": {"subscription_id": "s", "websocket": object()}}
        self.app._wakeup_outbox = {"s:1": {"run_id": "run", "prompt": "continue"}}
        original = os.replace
        attempts = []
        def replace(source, destination):
            attempts.append(source)
            # Confirm the writer has closed its file: important on Windows.
            with Path(source).open("r+") as stream:
                json.load(stream)
            if len(attempts) <= 2:
                error = PermissionError("[WinError 5] Access is denied")
                error.winerror = 5
                raise error
            original(source, destination)
        with patch("backend.atomic_state.os.replace", side_effect=replace), patch("backend.atomic_state.time.sleep") as sleep:
            self.app.persist_event_observers()
        self.assertEqual(len(attempts), 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.02, 0.05])
        saved = json.loads(self.app._event_state_path().read_text())
        self.assertEqual(saved["outbox"], self.app._wakeup_outbox)
        self.assertNotIn("websocket", saved["subscriptions"][0])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_persistent_denial_keeps_old_json_and_retries_next_save(self):
        self.app.persist_event_observers()
        old = self.app._event_state_path().read_text()
        self.app._wakeup_outbox["delivery"] = {"prompt": "new"}
        with patch("backend.atomic_state.os.replace", side_effect=PermissionError("locked")) as replace, patch("backend.atomic_state.time.sleep"):
            with self.assertRaises(PermissionError):
                self.app.persist_event_observers()
        self.assertEqual(replace.call_count, 5)
        self.assertEqual(self.app._event_state_path().read_text(), old)
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        self.app.persist_event_observers()
        self.assertIn("delivery", json.loads(self.app._event_state_path().read_text())["outbox"])

    def test_unchanged_tick_does_not_rewrite_file(self):
        self.app.persist_event_observers()
        with patch("backend.state_events.write_atomic_text") as write:
            self.app.persist_event_observers()
        write.assert_not_called()

    def test_unrelated_io_errors_are_not_retried(self):
        with patch("backend.atomic_state.os.replace", side_effect=OSError("disk full")) as replace, patch("backend.atomic_state.time.sleep") as sleep:
            with self.assertRaises(OSError):
                write_atomic_text(self.root / "state.json", "{}")
        self.assertEqual(replace.call_count, 1)
        sleep.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows sharing-mode integration test")
    def test_real_windows_reader_temporarily_denies_replace(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        path = self.root / "locked.json"
        write_atomic_text(path, '{"old": true}')
        # FILE_SHARE_READ | FILE_SHARE_WRITE, deliberately no FILE_SHARE_DELETE.
        handle = kernel.CreateFileW(str(path), 0x80000000, 3, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        def release():
            time.sleep(0.08)
            kernel.CloseHandle(handle)
        worker = threading.Thread(target=release)
        worker.start()
        try:
            write_atomic_text(path, '{"new": true}')
        finally:
            worker.join()
        self.assertEqual(json.loads(path.read_text()), {"new": True})

    def test_writers_use_distinct_temporary_files(self):
        original = os.replace
        sources = []
        def replace(source, destination):
            sources.append(source)
            original(source, destination)
        with patch("backend.atomic_state.os.replace", side_effect=replace):
            write_atomic_text(self.root / "state.json", "{}")
            write_atomic_text(self.root / "state.json", '{"updated": true}')
        self.assertNotEqual(sources[0], sources[1])

    def test_persistence_failure_does_not_count_as_mcp_failure(self):
        app = self.app
        app.expire_event_wakeups = AsyncMock()
        app.mcp = SimpleNamespace(running=True, call_tool=AsyncMock(return_value={"routine_id": "r", "running": True}))
        monitor = {"operation_id": "op", "source": "melting_curve", "identity": "routine_id",
                   "identity_value": "r", "errors": 0}
        app._state_monitors["op"] = monitor
        app.observe_monitor = AsyncMock(side_effect=PermissionError("locked"))
        app.fail_monitor = AsyncMock()
        with self.assertRaises(PermissionError):
            asyncio.run(app.state_event_tick())
        self.assertEqual(monitor["errors"], 0)
        app.fail_monitor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
