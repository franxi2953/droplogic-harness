import tempfile
import unittest
from pathlib import Path

from backend.run_notes import MAX_NOTE_BYTES, execute, tools


class RunNoteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.run_dir = Path(self.temporary.name) / "run-a"
        self.run_dir.mkdir()

    def call(self, tool, **arguments):
        return execute(self.run_dir, "run-a", tool, arguments)

    def test_create_read_revise_and_list(self):
        first = self.call("run_note_write", name="concentrations", content="Planned: 10 mM\n")
        self.assertEqual(first["researcher_path"], "/sources/dashboard/run-a/notes/concentrations.md")
        self.assertEqual(self.call("run_note_list")["notes"], [{"name": "concentrations", "bytes": 15}])
        read = self.call("run_note_read", name="concentrations")
        self.assertEqual(read["revision"], first["revision"])
        updated = self.call("run_note_write", name="concentrations", content="Actual: 8 mM\n",
                            expected_revision=read["revision"])
        self.assertEqual(self.call("run_note_read", name="concentrations")["content"], "Actual: 8 mM\n")
        with self.assertRaisesRegex(ValueError, "read it again"):
            self.call("run_note_write", name="concentrations", content="stale", expected_revision=first["revision"])
        self.assertNotEqual(updated["revision"], first["revision"])

    def test_empty_revision_can_create_but_cannot_overwrite(self):
        first = self.call("run_note_write", name="brief", content="Actual: 8 mM\n", expected_revision="")
        self.assertEqual(self.call("run_note_read", name="brief")["revision"], first["revision"])
        with self.assertRaisesRegex(ValueError, "read it again"):
            self.call("run_note_write", name="brief", content="Actual: 9 mM\n", expected_revision="")
        self.assertEqual(self.call("run_note_read", name="brief")["content"], "Actual: 8 mM\n")

    def test_rejects_outside_paths_and_oversized_content(self):
        for name in ("../outside", "nested/note", ".hidden", "note.md", "", "a" * 65):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.call("run_note_write", name=name, content="invalid")
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            self.call("run_note_write", name="large", content="x" * (MAX_NOTE_BYTES + 1))
        self.assertFalse((self.run_dir / "notes").exists())

    def test_existing_note_requires_revision_and_symlinks_are_rejected(self):
        self.call("run_note_write", name="protocol", content="first")
        with self.assertRaisesRegex(ValueError, "read it again"):
            self.call("run_note_write", name="protocol", content="overwrite")
        external = Path(self.temporary.name) / "outside.md"
        external.write_text("private", encoding="utf-8")
        (self.run_dir / "notes" / "link.md").symlink_to(external)
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.call("run_note_read", name="link")
        self.assertEqual(external.read_text(encoding="utf-8"), "private")

    def test_tools_expose_list_read_write(self):
        catalog = tools()
        self.assertEqual({tool["name"] for tool in catalog},
                         {"run_note_list", "run_note_read", "run_note_write"})
        write = next(tool for tool in catalog if tool["name"] == "run_note_write")
        self.assertIn("Exceptional handoff note", write["description"])


if __name__ == "__main__":
    unittest.main()
