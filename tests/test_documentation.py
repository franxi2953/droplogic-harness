"""Exercise failures in disposable repositories and built-site fixtures."""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

spec = importlib.util.spec_from_file_location("documentation", Path(__file__).resolve().parents[1] / "scripts/check_documentation.py")
doc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doc)


@contextmanager
def cp1252_default_encoding():
    """Emulate Windows Python 3.13 text I/O when no encoding is supplied."""
    original_read_text = Path.read_text

    def windows_read_text(path, encoding=None, errors=None, **kwargs):
        return original_read_text(path, encoding=encoding or "cp1252", errors=errors, **kwargs)

    with patch.object(Path, "read_text", windows_read_text):
        yield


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
        target.write_text(text, encoding="utf-8")

    def save(self):
        self.write("mkdocs.yml", yaml.safe_dump(self.config, sort_keys=False))
        self.write("scripts/documentation-sources.json", json.dumps(self.registry))

    def errors(self):
        return "\n".join(doc.check_sources(self.root)[1])

    def test_valid_untracked_sources(self):
        summary, errors, _ = doc.check_sources(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(summary["canonical_pages"], 2)

    def test_utf8_sources_with_cp1252_default(self):
        # U+201D includes byte 0x9D in UTF-8, which CP1252 cannot decode.
        self.config["site_name"] = "Documentación “例”"
        self.registry["external_markdown"]["README.md"]["reason"] = "Entrada “例”"
        self.write("mkdocs.yml", yaml.safe_dump(self.config, allow_unicode=True))
        self.write("scripts/documentation-sources.json", json.dumps(self.registry, ensure_ascii=False))
        self.write("README.md", "# Documentación “例”\n[Docs](docs/index.md)\n")
        self.write("docs/model-context/example.md", "# Contexto “例”\n")
        with cp1252_default_encoding():
            with self.assertRaises(UnicodeDecodeError):
                (self.root / "README.md").read_text()
            summary, errors, config = doc.check_sources(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(summary["canonical_pages"], 2)
        self.assertEqual(config["site_name"], "Documentación “例”")

    def test_hidden_and_excluded_sources_follow_mkdocs(self):
        self.write("docs/model-context/archive.md", "# Retired reference\n")
        self.write("docs/model-context/detail.md", "# Linked detail\n")
        self.config["exclude_docs"] = "model-context/archive.md\n"
        self.config["not_in_nav"] = "model-context/detail.md\n"
        self.save()
        self.assertEqual(self.errors(), "")
        self.config["nav"][1]["Model context"].append({"Archive": "model-context/archive.md"})
        self.save()
        self.assertIn("excluded source in nav", self.errors())

    def test_category_alias_and_full_root_reference(self):
        self.config["nav"][1] = {"Context construction": [{"Example": "model-context/example.md"}]}
        self.registry["category_folders"] = {"Context construction": "model-context"}
        self.registry["external_markdown"]["CONTRIBUTING.md"] = {
            "kind": "reference", "reason": "Full conventional policy", "evidence": "README.md"}
        self.write("CONTRIBUTING.md", "# Contributions\n" + "Policy details.\n" * 20)
        self.save()
        self.assertEqual(self.errors(), "")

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
        (self.root / "index.html").write_text('<a href="guide/#section">Guide</a><iframe src="demo.html"></iframe><link href="style.css" rel="stylesheet">', encoding="utf-8")
        (self.root / "guide/index.html").write_text('<h1 id="section">Guide</h1><a href="../">Home</a>', encoding="utf-8")
        (self.root / "demo.html").write_text('<img src="picture.svg#mark" srcset="picture.svg 1x, picture.svg 2x">', encoding="utf-8")
        (self.root / "picture.svg").write_text('<svg><g id="mark"/></svg>', encoding="utf-8")
        (self.root / "style.css").write_text('body {background:url("picture.svg")}', encoding="utf-8")

    def audit(self):
        return doc.audit_site(self.root, "https://example.test/repo/")

    def test_valid_site_with_prefix_iframe_svg_and_css(self):
        summary, errors = self.audit()
        self.assertEqual(errors, [])
        self.assertEqual(summary["html_pages"], 3)
        self.assertEqual(summary["iframes"], 1)
        self.assertEqual(summary["local_references"], 8)

    def test_utf8_site_with_cp1252_default(self):
        (self.root / "index.html").write_text(
            '<p>Documentación “例”</p><a href="picture.svg#例">SVG</a>'
            '<a href="guide/#例">Guide</a><link href="style.css" rel="stylesheet">', encoding="utf-8")
        (self.root / "guide/index.html").write_text('<h1 id="例">例</h1>', encoding="utf-8")
        (self.root / "picture.svg").write_text('<svg><g id="例"/><g id="mark"/></svg>', encoding="utf-8")
        (self.root / "style.css").write_text('/* “例” */ body {background:url("picture.svg#例")}', encoding="utf-8")
        with cp1252_default_encoding():
            with self.assertRaises(UnicodeDecodeError):
                (self.root / "index.html").read_text()
            summary, errors = self.audit()
        self.assertEqual(errors, [])
        self.assertEqual(summary["local_references"], 7)

    def test_broken_anchor(self):
        (self.root / "guide/index.html").write_text('<h1 id="other">Guide</h1>', encoding="utf-8")
        self.assertIn("missing anchor", "\n".join(self.audit()[1]))

    def test_missing_asset_and_iframe(self):
        (self.root / "picture.svg").unlink()
        (self.root / "demo.html").unlink()
        errors = "\n".join(self.audit()[1])
        self.assertIn("broken link/asset: index.html: demo.html", errors)
        self.assertIn("broken link/asset: style.css: picture.svg", errors)

    def test_absolute_link_escaping_pages_prefix(self):
        (self.root / "index.html").write_text('<a href="/guide/">Guide</a>', encoding="utf-8")
        self.assertIn("escapes Pages prefix", "\n".join(self.audit()[1]))

    def test_absolute_pages_link_and_percent_encoded_anchor(self):
        (self.root / "index.html").write_text('<a href="/repo/guide/#s%C3%A9ction">Guide</a>', encoding="utf-8")
        (self.root / "guide/index.html").write_text('<h1 id="séction">Guide</h1>', encoding="utf-8")
        self.assertEqual(self.audit()[1], [])

    def test_external_links_are_not_contacted(self):
        (self.root / "index.html").write_text('<a href="https://external.invalid/missing">External</a>', encoding="utf-8")
        self.assertEqual(self.audit()[1], [])


if __name__ == "__main__":
    unittest.main()
