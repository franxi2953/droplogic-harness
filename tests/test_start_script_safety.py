from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class StartScriptSafetyTests(unittest.TestCase):
    def test_preserves_running_dashboard_without_explicit_restart(self) -> None:
        script = (ROOT / "start.ps1").read_text(encoding="utf-8")
        preserve = script.index("if ($existingProcessIds.Count -gt 0 -and -not $Restart)")
        destructive = script.index("if ($Restart)")
        self.assertLess(preserve, destructive)
        self.assertIn("Existing MCP and hardware state were preserved", script)
        self.assertIn("Stop-ExistingDashboardProcesses", script[destructive:])

    def test_records_destructive_restart_actions(self) -> None:
        script = (ROOT / "start.ps1").read_text(encoding="utf-8")
        self.assertIn('scripts\\run_log_directory.py', script)
        self.assertIn('"start.log"', script)
        self.assertIn("stopping Harness process tree", script)
        self.assertIn("Do not use it during an active hardware run", script)
        self.assertIn("Harness server exited exit_code=$LASTEXITCODE", script)
