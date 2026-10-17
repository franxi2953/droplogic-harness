import tempfile
import unittest
from pathlib import Path

from backend.long_term_memory import (
    MAX_MEMORY_NOTE_BYTES,
    MAX_MEMORY_TOTAL_BYTES,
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

    def test_notes_persist_without_entering_the_active_context(self):
        result = self.store.write_note("ivt-calculation", "Confirmed: 457 nM DNA stock requires 0.219 uL for 10 nM in 10 uL.")
        self.assertTrue(result["ok"])
        read = self.store.read_note("ivt-calculation")
        self.assertEqual(read["content"], "Confirmed: 457 nM DNA stock requires 0.219 uL for 10 nM in 10 uL.")
        context, metadata = self.store.context_text()
        self.assertIn("LONG_TERM_MEMORY", context)
        self.assertNotIn("ivt-calculation", context)
        self.assertEqual(metadata["note_count"], 1)
        self.assertLessEqual(metadata["bytes"], MAX_MEMORY_TOTAL_BYTES)

    def test_updates_and_deletes_require_revision(self):
        first = self.store.write_note("decision", "Use 5 uL reservoir aliquots.")
        with self.assertRaisesRegex(ValueError, "read it again"):
            self.store.write_note("decision", "Use 4 uL reservoir aliquots.", expected_revision="stale")
        updated = self.store.write_note("decision", "Use 4 uL reservoir aliquots.", expected_revision=first["revision"])
        self.assertNotEqual(first["revision"], updated["revision"])
        with self.assertRaisesRegex(ValueError, "read it again"):
            self.store.delete_note("decision", first["revision"])
        self.assertTrue(self.store.delete_note("decision", updated["revision"])["ok"])

    def test_note_and_total_limits_are_enforced(self):
        with self.assertRaisesRegex(ValueError, "800 byte"):
            self.store.write_note("too-large", "x" * (MAX_MEMORY_NOTE_BYTES + 1))
        for index in range(8):
            self.store.write_note(f"note-{index}", "x" * 700)
        with self.assertRaisesRegex(ValueError, "total size"):
            self.store.write_note("overflow", "x" * 800)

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

    def test_edit_preserves_legacy_notes_without_attaching_them(self):
        self.store.directory.mkdir(parents=True)
        legacy_path = self.store.directory / "decision.md"
        legacy_path.write_text("Original durable fact.", encoding="utf-8")
        revision = self.store.context_text()[1]["revision"]
        edited = self.store.edit("Replacement durable fact.", revision)
        self.assertNotIn("Original durable fact.", self.store.context_text()[0])
        self.assertEqual(self.store.read_note("decision")["content"], "Original durable fact.")
        self.store.edit("", edited["revision"])
        self.assertNotIn("Original durable fact.", self.store.context_text()[0])
        self.assertEqual(self.store.read_note("decision")["content"], "Original durable fact.")

    def test_note_updates_preserve_active_scratchpad(self):
        revision = self.store.context_text()[1]["revision"]
        self.store.edit("Keep this in the active scratchpad.", revision)
        self.store.write_note("archive", "Keep this cold.")
        self.assertIn("Keep this in the active scratchpad.", self.store.context_text()[0])
        self.assertNotIn("Keep this cold.", self.store.context_text()[0])

    def test_only_active_memory_is_publicly_exposed(self):
        names = {tool["name"] for tool in tools()}
        self.assertEqual(names, {"long_term_memory_edit"})
        self.assertTrue(all(is_memory_tool(name) for name in names))
        self.assertFalse(is_memory_tool("run_note_write"))
        self.assertFalse(is_memory_tool("persistent_note_write"))
        with self.assertRaisesRegex(ValueError, "notes are disabled"):
            execute(self.store, "persistent_note_write", {"name": "calibration", "content": "Archived detail."})


if __name__ == "__main__":
    unittest.main()
