import tempfile
import unittest
from pathlib import Path

from backend.long_term_memory import (
    MAX_MEMORY_NOTE_BYTES,
    MAX_MEMORY_TOTAL_BYTES,
    LongTermMemoryStore,
    redact_event_payload,
)


class LongTermMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = LongTermMemoryStore(Path(self.temporary.name) / "Experiments")

    def test_notes_persist_and_are_rendered_as_bounded_context(self):
        result = self.store.write_note("ivt-calculation", "Confirmed: 457 nM DNA stock requires 0.219 uL for 10 nM in 10 uL.")
        self.assertTrue(result["ok"])
        read = self.store.read_note("ivt-calculation")
        self.assertEqual(read["content"], "Confirmed: 457 nM DNA stock requires 0.219 uL for 10 nM in 10 uL.")
        context, metadata = self.store.context_text()
        self.assertIn("LONG_TERM_MEMORY", context)
        self.assertIn("ivt-calculation", context)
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


if __name__ == "__main__":
    unittest.main()
