"""Check actual instruction delivery without starting Docker or a model."""
import tempfile
import threading
import unittest
from unittest.mock import patch

from researcher.guidelines import load_core_researcher_context
from researcher.service import Runtime


class CoreResearcherContextTests(unittest.TestCase):
    def test_guidelines_reach_new_and_resumed_turns_before_run_details(self):
        config = {
            "token": "test-token",
            "profiles": [{"id": "model", "model": "test-model", "api_key": "test-key",
                          "base_url": "https://example.invalid/v1", "wire_api": "responses"}],
            "permissions": ["read", "full"],
        }
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(config, root)
            sid = runtime.session({"run_id": "experiment-a"})["session_id"]
            instructions = []
            for index in range(2):
                tid = f"task-{index}"
                prompt = f"Analyse experiment, request {index}"
                runtime.submit({"task_id": tid, "session_id": sid, "run_id": "experiment-a",
                                "profile_id": "model", "permission": "read", "prompt": prompt})
                task = runtime.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]
                with patch("researcher.service.Harness") as harness:
                    harness.return_value.run.return_value = "Scientific report"
                    runtime.run_task(task, threading.Event())
                    actual_prompt, actual_instructions, _ = harness.return_value.run.call_args.args
                    self.assertEqual(actual_prompt, prompt)
                    self.assertEqual(harness.call_args.kwargs["session_id"], "native-session" if index else None)
                    # Simulate the native CLI reporting the session for the next turn.
                    harness.call_args.args[5]("native-session")
                    instructions.append(actual_instructions)
                status = runtime.store.query("SELECT status FROM tasks WHERE id=?", (tid,))[0]["status"]
                self.assertEqual(status, "completed")
            prefix = load_core_researcher_context() + "\n\n"
            for text in instructions:
                self.assertTrue(text.startswith(prefix))
                self.assertGreater(text.index("Harness experiment: experiment-a"), len(prefix))
                self.assertIn("Use Python with Matplotlib", text)
                self.assertIn("Observation:", text)
                self.assertIn("#0072B2", text)
            self.assertEqual(instructions[0], instructions[1])


if __name__ == "__main__":
    unittest.main()
