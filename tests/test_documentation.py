"""Exercise failures in disposable repositories and built-site fixtures."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

spec = importlib.util.spec_from_file_location("documentation", Path(__file__).resolve().parents[1] / "scripts/check_documentation.py")
doc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doc)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.write("docs/index.md", "# Home\n")
        self.write("docs/model-context/example.md", "# Example\n")
        self.write("README.md", "[Docs](docs/index.md)\n")
        self.registry = {"version": 1, "external_markdown": {"README.md": {
            "kind": "entrypoint", "reason": "Conventional entry", "target": "docs/index.md", "max_lines": 3}}}
        self.config = {"site_url": "https://example.test/repo/", "nav": [{"Home": "index.md"}, {"Model context": [{"Example": "model-context/example.md"}]}]}
        self.save()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def save(self):
        self.write("mkdocs.yml", yaml.safe_dump(self.config, sort_keys=False))
        self.write("scripts/documentation-sources.json", json.dumps(self.registry))

    def errors(self):
        return "\n".join(doc.check_sources(self.root)[1])

    def test_valid_untracked_sources(self):
        summary, errors, _ = doc.check_sources(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(summary["canonical_pages"], 2)

    def test_orphan_document(self):
        self.write("docs/model-context/orphan.md", "# Orphan\n")
        self.assertIn("orphan Markdown", self.errors())

    def test_duplicate_nav(self):
        self.config["nav"][1]["Model context"].append({"Copy": "model-context/example.md"})
        self.save()
        self.assertIn("duplicate nav entry", self.errors())

    def test_missing_nav_file(self):
        self.config["nav"][1]["Model context"].append({"Missing": "model-context/missing.md"})
        self.save()
        self.assertIn("nav file missing", self.errors())

    def test_wrong_category(self):
        self.config["nav"][1] = {"Maintenance": [{"Example": "model-context/example.md"}]}
        self.save()
        self.assertIn("category mismatch", self.errors())

    def test_nested_category_cannot_hide_wrong_folder(self):
        self.config["nav"][1] = {"Maintenance": [{"Model context": [{"Example": "model-context/example.md"}]}]}
        self.save()
        self.assertIn("category mismatch", self.errors())

    def test_home_must_be_top_level(self):
        self.config["nav"] = [{"Model context": [{"Home": "index.md"}, {"Example": "model-context/example.md"}]}]
        self.save()
        self.assertIn("top-level Home", self.errors())

    def test_new_external_guides_in_code_and_runtime_directories(self):
        for path in ("backend/GUIDE.MD", "researcher/context/tutorial.markdown", "frontend/vendor/guide.md"):
            with self.subTest(path=path):
                self.write(path, "# New reader guide\n")
                self.assertIn(f"unclassified external Markdown: {path}", self.errors())
                (self.root / path).unlink()

    def test_ignored_private_output_not_scanned(self):
        self.write(".gitignore", "runs/\n")
        self.write("runs/private.md", "# Private\n")
        self.assertEqual(self.errors(), "")

    def test_deleted_tracked_source(self):
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        (self.root / "docs/model-context/example.md").unlink()
        self.assertIn("source missing", self.errors())

    def test_stale_classification(self):
        (self.root / "README.md").unlink()
        self.assertIn("stale external classification", self.errors())

    def test_entrypoint_must_stay_brief_and_link_canonical(self):
        self.write("README.md", "guide\n" * 4)
        self.assertIn("entrypoint is not brief", self.errors())
        self.assertIn("entrypoint lacks canonical link", self.errors())

    def test_runtime_requires_public_evidence(self):
        self.write("instructions.md", "# Instructions\n")
        self.registry["external_markdown"]["instructions.md"] = {"kind": "runtime", "reason": "Loaded", "evidence": "missing.py"}
        self.save()
        self.assertIn("classification evidence missing", self.errors())

    def test_duplicate_yaml_keys_rejected(self):
        self.write("mkdocs.yml", "nav:\n  - Home: index.md\nnav:\n  - Home: index.md\n")
        with self.assertRaisesRegex(ValueError, "duplicate YAML key"):
            doc.check_sources(self.root)


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "guide").mkdir()
        (self.root / "index.html").write_text('<a href="guide/#section">Guide</a><iframe src="demo.html"></iframe><link href="style.css" rel="stylesheet">')
        (self.root / "guide/index.html").write_text('<h1 id="section">Guide</h1><a href="../">Home</a>')
        (self.root / "demo.html").write_text('<img src="picture.svg#mark" srcset="picture.svg 1x, picture.svg 2x">')
        (self.root / "picture.svg").write_text('<svg><g id="mark"/></svg>')
        (self.root / "style.css").write_text('body {background:url("picture.svg")}')

    def audit(self):
        return doc.audit_site(self.root, "https://example.test/repo/")

    def test_valid_site_with_prefix_iframe_svg_and_css(self):
        summary, errors = self.audit()
        self.assertEqual(errors, [])
        self.assertEqual(summary["html_pages"], 3)
        self.assertEqual(summary["iframes"], 1)
        self.assertEqual(summary["local_references"], 8)

    def test_broken_anchor(self):
        (self.root / "guide/index.html").write_text('<h1 id="other">Guide</h1>')
        self.assertIn("missing anchor", "\n".join(self.audit()[1]))

    def test_missing_asset_and_iframe(self):
        (self.root / "picture.svg").unlink()
        (self.root / "demo.html").unlink()
        errors = "\n".join(self.audit()[1])
        self.assertIn("broken link/asset: index.html: demo.html", errors)
        self.assertIn("broken link/asset: style.css: picture.svg", errors)

    def test_absolute_link_escaping_pages_prefix(self):
        (self.root / "index.html").write_text('<a href="/guide/">Guide</a>')
        self.assertIn("escapes Pages prefix", "\n".join(self.audit()[1]))

    def test_absolute_pages_link_and_percent_encoded_anchor(self):
        (self.root / "index.html").write_text('<a href="/repo/guide/#s%C3%A9ction">Guide</a>')
        (self.root / "guide/index.html").write_text('<h1 id="séction">Guide</h1>')
        self.assertEqual(self.audit()[1], [])

    def test_external_links_are_not_contacted(self):
        (self.root / "index.html").write_text('<a href="https://external.invalid/missing">External</a>')
        self.assertEqual(self.audit()[1], [])


if __name__ == "__main__":
    unittest.main()
