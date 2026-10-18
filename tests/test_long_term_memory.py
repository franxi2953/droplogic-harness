import json
import tempfile
import unittest
from pathlib import Path

from backend.long_term_memory import (
    LongTermMemoryStore,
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

    def test_edit_replaces_one_context_block_and_enforces_character_budget(self):
        empty, metadata = self.store.context_text()
        revision = metadata["revision"]
        edited = self.store.edit("Confirmed: use the calibrated 10 nL unit.", revision)
        context, refreshed = self.store.context_text()
        self.assertIn("use the calibrated 10 nL unit", context)
        self.assertEqual(refreshed["revision"], edited["revision"])
        self.assertLessEqual(refreshed["chars"], 1000)
        with self.assertRaisesRegex(ValueError, "1000"):
            self.store.edit("x" * 1001, edited["revision"])
        cleared = self.store.edit("", edited["revision"])
        self.assertIn("(empty)", self.store.context_text()[0])
        self.assertNotEqual(cleared["revision"], edited["revision"])

    def test_edit_tool_persists_between_stores_and_rejects_stale_revisions(self):
        definition = next(tool for tool in tools() if tool["name"] == "long_term_memory_edit")
        self.assertEqual(definition["inputSchema"]["properties"]["content"]["maxLength"], 1000)
        initial_revision = self.store.context_text()[1]["revision"]
        content = "ñ" * 1000  # The limit counts characters, not UTF-8 bytes.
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

    def test_legacy_shared_notes_are_never_read_or_promoted(self):
        self.store.directory.mkdir(parents=True)
        (self.store.directory / "decision.md").write_text("Other run's private fact.", encoding="utf-8")
        for snapshot in [
            {"version": 1, "notes": {"decision": "Other run's private fact."}},
            {"version": 2, "content": "", "notes": {"decision": "Other run's private fact."}},
        ]:
            self.store.snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
            context, metadata = self.store.context_text()
            self.assertNotIn("Other run", context)
            self.assertNotIn("note_count", self.store.status())
            self.store.edit("Only the agent scratchpad.", metadata["revision"])
            self.assertEqual(json.loads(self.store.snapshot_path.read_text(encoding="utf-8")),
                             {"version": 2, "content": "Only the agent scratchpad."})
        for method in ['list_notes', 'read_note', 'write_note', 'delete_note']:
            self.assertFalse(hasattr(self.store, method))

    def test_legacy_active_scratchpad_survives_without_named_notes(self):
        self.store.directory.mkdir(parents=True)
        self.store.snapshot_path.write_text(json.dumps({"version": 1, "notes": {
            "memory": "Durable agent fact.", "decision": "Other run's fact.",
        }}), encoding="utf-8")
        context, metadata = self.store.context_text()
        self.assertIn("Durable agent fact.", context)
        self.assertNotIn("Other run", context)
        self.store.edit("Updated fact.", metadata["revision"])
        self.assertNotIn("notes", json.loads(self.store.snapshot_path.read_text(encoding="utf-8")))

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
