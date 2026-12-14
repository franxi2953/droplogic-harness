import json
import tempfile
import unittest
from pathlib import Path

from backend.long_term_memory import (
    LongTermMemoryStore,
    MAX_MEMORY_TOKENS,
    MEMORY_TRUNCATION_WARNING,
    execute,
    is_memory_tool,
    redact_event_payload,
    tools,
)


class LongTermMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = LongTermMemoryStore(Path(self.temporary.name) / "Experiments")

    def test_note_text_is_redacted_from_event_history_payloads(self):
        payload = {"name": "decision", "content": "durable fact", "revision": "abc"}
        redacted = redact_event_payload(payload)
        self.assertEqual(redacted["name"], "decision")
        self.assertEqual(redacted["revision"], "abc")
        self.assertNotIn("durable fact", str(redacted))

    def test_edit_replaces_one_context_block_and_enforces_token_budget(self):
        empty, metadata = self.store.context_text()
        revision = metadata["revision"]
        edited = self.store.edit("Confirmed: use the calibrated 10 nL unit.", revision)
        context, refreshed = self.store.context_text()
        self.assertIn("use the calibrated 10 nL unit", context)
        self.assertEqual(refreshed["revision"], edited["revision"])
        self.assertLessEqual(refreshed["tokens_estimate"], MAX_MEMORY_TOKENS)
        oversized = self.store.edit("important fact. " * 2000, edited["revision"])
        self.assertTrue(oversized["truncated"])
        self.assertLessEqual(oversized["tokens_estimate"], MAX_MEMORY_TOKENS)
        self.assertIn(MEMORY_TRUNCATION_WARNING, self.store.context_text()[0])
        cleared = self.store.edit("", oversized["revision"])
        self.assertNotIn(MEMORY_TRUNCATION_WARNING, self.store.context_text()[0])
        self.assertIn("(empty)", self.store.context_text()[0])
        self.assertNotEqual(cleared["revision"], edited["revision"])

    def test_edit_tool_persists_between_stores_and_rejects_stale_revisions(self):
        definition = next(tool for tool in tools() if tool["name"] == "long_term_memory_edit")
        self.assertEqual(definition["inputSchema"]["properties"]["content"], {"type": "string"})
        initial_revision = self.store.context_text()[1]["revision"]
        content = "ñ" * 1000  # Unicode content within the estimated-token budget persists intact.
        result = execute(self.store, "long_term_memory_edit", {
            "content": content, "expected_revision": initial_revision,
        })
        restored = LongTermMemoryStore(self.store.runs_dir)
        self.assertIn(content, restored.context_text()[0])
        self.assertEqual(restored.context_text()[1]["revision"], result["revision"])
        with self.assertRaisesRegex(ValueError, "Memory changed"):
            restored.edit("stale replacement", initial_revision)
        self.assertIn(content, restored.context_text()[0])
        restored.edit("", result["revision"])
        self.assertIn("(empty)", LongTermMemoryStore(self.store.runs_dir).context_text()[0])

    def test_archived_notes_are_preserved_but_never_promoted_to_context(self):
        self.store.directory.mkdir(parents=True)
        (self.store.directory / "decision.md").write_text("Other run's private fact.", encoding="utf-8")
        for snapshot in [
            {"version": 1, "notes": {"decision": "Other run's private fact."}},
            {"version": 2, "content": "", "notes": {"decision": "Other run's private fact."}},
        ]:
            self.store.snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
            context, metadata = self.store.context_text()
            self.assertNotIn("Other run", context)
            self.assertEqual(self.store.status()["note_count"], 1)
            self.store.edit("Only the agent scratchpad.", metadata["revision"])
            saved = json.loads(self.store.snapshot_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["content"], "Only the agent scratchpad.")
            self.assertEqual(saved["notes"], {"decision": "Other run's private fact."})

    def test_legacy_active_scratchpad_survives_without_promoting_named_notes(self):
        self.store.directory.mkdir(parents=True)
        self.store.snapshot_path.write_text(json.dumps({"version": 1, "notes": {
            "memory": "Durable agent fact.", "decision": "Other run's fact.",
        }}), encoding="utf-8")
        context, metadata = self.store.context_text()
        self.assertIn("Durable agent fact.", context)
        self.assertNotIn("Other run", context)
        self.store.edit("Updated fact.", metadata["revision"])
        self.assertEqual(json.loads(self.store.snapshot_path.read_text(encoding="utf-8"))["notes"], {"decision": "Other run's fact."})

    def test_new_run_cannot_read_another_runs_memory(self):
        first = LongTermMemoryStore(Path(self.temporary.name) / "Runs" / "first")
        second = LongTermMemoryStore(Path(self.temporary.name) / "Runs" / "second")
        first.edit("Run-specific calibration result", first.context_text()[1]["revision"])
        self.assertNotIn("Run-specific calibration result", second.context_text()[0])
        self.assertIn("Run-specific calibration result", LongTermMemoryStore(first.session_dir).context_text()[0])

    def test_only_active_memory_is_publicly_exposed(self):
        names = {tool["name"] for tool in tools()}
        self.assertEqual(names, {"long_term_memory_edit"})
        self.assertTrue(all(is_memory_tool(name) for name in names))
        self.assertFalse(is_memory_tool("run_note_write"))
        self.assertFalse(is_memory_tool("persistent_note_write"))
        for name in ["long_term_memory_write", "long_term_memory_read", "long_term_memory_list", "long_term_memory_delete"]:
            self.assertFalse(is_memory_tool(name))
            with self.assertRaisesRegex(ValueError, "notes are disabled"):
                execute(self.store, name, {})
        with self.assertRaisesRegex(ValueError, "notes are disabled"):
            execute(self.store, "persistent_note_write", {"name": "calibration", "content": "Archived detail."})


if __name__ == "__main__":
    unittest.main()
