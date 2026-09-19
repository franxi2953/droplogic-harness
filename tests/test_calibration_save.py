from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.calibration import DashboardCalibrationSession, save_config


def windows_lock_error(code: int = 5) -> PermissionError:
    error = PermissionError("Access is denied")
    error.winerror = code
    return error


class CalibrationSaveTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "config.json"
        self.original = '{"calibration": {}}\n'
        self.path.write_text(self.original, encoding="utf-8")
        self.data = {"calibration": {"chip_origin": {"X": 10, "Y": 20, "Z": 30}}}

    def assert_no_temp_files(self) -> None:
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_save_does_not_reuse_a_previous_failed_save(self) -> None:
        stale_temp = self.root / "config.json.tmp"
        stale_temp.write_text("previous calibration", encoding="utf-8")

        save_config(self.path, self.data)

        self.assertEqual(json.loads(self.path.read_text()), self.data)
        self.assertEqual(stale_temp.read_text(), "previous calibration")
        self.assertEqual(set(self.root.iterdir()), {self.path, stale_temp})

    def test_retries_windows_access_and_sharing_errors(self) -> None:
        replace = os.replace
        for code in (5, 32, 33):
            with self.subTest(winerror=code):
                attempts = 0

                def temporarily_locked(source: Path, target: Path) -> None:
                    nonlocal attempts
                    attempts += 1
                    if attempts < 3:
                        raise windows_lock_error(code)
                    replace(source, target)

                with patch("backend.calibration.os.replace", side_effect=temporarily_locked), patch(
                    "backend.calibration.time.sleep"
                ) as sleep:
                    save_config(self.path, self.data)

                self.assertEqual(attempts, 3)
                self.assertEqual(sleep.call_count, 2)
                self.assertEqual(json.loads(self.path.read_text()), self.data)
                self.assert_no_temp_files()

    @unittest.skipUnless(os.name == "nt", "Windows file-sharing behavior")
    def test_real_windows_reader_lock_can_clear_during_retry(self) -> None:
        with self.path.open("rb") as reader:
            with patch("backend.calibration.time.sleep", side_effect=lambda _delay: reader.close()) as sleep:
                save_config(self.path, self.data)

        self.assertGreater(sleep.call_count, 0)
        self.assertEqual(json.loads(self.path.read_text()), self.data)
        self.assert_no_temp_files()

    def test_persistent_lock_leaves_original_intact_and_stops_retrying(self) -> None:
        with patch("backend.calibration.os.replace", side_effect=windows_lock_error()) as replace, patch(
            "backend.calibration.time.sleep"
        ) as sleep:
            with self.assertRaises(PermissionError):
                save_config(self.path, self.data)

        self.assertEqual(replace.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
        self.assertEqual(self.path.read_text(), self.original)
        self.assert_no_temp_files()

    def test_other_errors_are_not_retried(self) -> None:
        with patch("backend.calibration.os.replace", side_effect=OSError("disk failure")) as replace, patch(
            "backend.calibration.time.sleep"
        ) as sleep:
            with self.assertRaisesRegex(OSError, "disk failure"):
                save_config(self.path, self.data)

        replace.assert_called_once()
        sleep.assert_not_called()
        self.assertEqual(self.path.read_text(), self.original)
        self.assert_no_temp_files()

    def test_serialization_failure_leaves_original_intact(self) -> None:
        with self.assertRaises(TypeError):
            save_config(self.path, {"invalid": object()})

        self.assertEqual(self.path.read_text(), self.original)
        self.assert_no_temp_files()

    def test_final_step_is_retryable_after_a_failed_save(self) -> None:
        session = DashboardCalibrationSession(
            config_path=self.path, cartridge_path=self.root / "cartridge.json",
        )
        session.record_current_step({"X": 10, "Y": 20, "Z": 30})
        session.record_current_step({"X": 137, "Y": 20, "Z": 30})
        column = {"X": 10, "Y": 147, "Z": 30}

        with patch("backend.calibration.save_config", side_effect=windows_lock_error()):
            with self.assertRaises(PermissionError):
                session.record_current_step(column)

        self.assertFalse(session.workflow_complete)
        self.assertEqual(session.current_step["key"], "column")
        self.assertEqual(session.reference_points["column"], column)
        self.assertEqual(self.path.read_text(), self.original)

        state = session.record_current_step(column)

        self.assertTrue(state["workflow_complete"])
        self.assertIsNone(session.current_step)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["calibration"]["chip_origin"], {"X": 10, "Y": 20, "Z": 30})
        self.assertEqual(saved["calibration"]["electrode_mapping"]["inter_row"], [1, 0, 0])
        self.assertEqual(saved["calibration"]["electrode_mapping"]["inter_column"], [0, 1, 0])
        self.assert_no_temp_files()


if __name__ == "__main__":
    unittest.main()
