"""Tests for bounded Pandoc semantic document attributes."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class DocumentAttributeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        root_env = patch.dict(os.environ, {"METADATA_INPUT_ROOT": temporary.name})
        root_env.start()
        self.addCleanup(root_env.stop)

    def sample(self, name, content):
        (self.root / name).write_text(content, encoding="utf-8")
        return name

    def test_normalizes_scalar_and_list_values_and_omits_unsupported_values(self):
        path = self.sample("document.md", "# Sample\n")
        metadata = {
            "title": {"t": "MetaInlines", "c": [{"t": "Str", "c": "A"}, {"t": "Space"}, {"t": "Str", "c": "Title"}]},
            "author": {"t": "MetaList", "c": [{"t": "MetaString", "c": "Creator A"}, {"t": "MetaString", "c": "Creator B"}]},
            "custom-field": {"t": "MetaString", "c": "42"},
            "keywords": {"t": "MetaMap", "c": {"nested": {"t": "MetaString", "c": "omitted"}}},
        }
        with patch.object(server, "run_command", return_value=(0, json.dumps({"meta": metadata}), "")) as command:
            result = server.read_document_attributes(path, source_format="markdown")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["source_format"], "markdown")
        self.assertEqual(result["attributes"], {"title": "A Title", "creator": ["Creator A", "Creator B"]})
        self.assertEqual(result["omitted_attributes"], ["keywords"])
        command.assert_called_once_with([
            "pandoc", "--sandbox", "--from", "markdown", "--to", "json", "--", str(self.root / path),
        ])

    def test_missing_dependency_is_explicit(self):
        path = self.sample("document.md", "# Sample\n")
        with patch.object(server, "run_command", side_effect=server.BoundaryError("backend_unavailable", "Pandoc is unavailable.")):
            result = server.read_document_attributes(path)
        self.assertEqual(result["code"], "backend_unavailable")

    def test_container_formats_route_to_exiftool_without_calling_pandoc(self):
        with patch.object(server, "run_command") as command:
            for name in ("report.pdf", "report.docx"):
                with self.subTest(name=name):
                    result = server.read_document_attributes(self.sample(name, "fixture"))
                    self.assertEqual(result["status"], "not_applicable")
                    self.assertEqual(result["recommended_tool"], "read_metadata")
        command.assert_not_called()

    def test_parse_failure_is_reported_without_native_output(self):
        path = self.sample("document.md", "# Sample\n")
        with patch.object(server, "run_command", return_value=(1, "", "native diagnostic")):
            result = server.read_document_attributes(path)
        self.assertEqual(result["code"], "native_failure")
        self.assertNotIn("native diagnostic", result["error"])

    def test_project_templates_are_identical_and_documented(self):
        root = Path(server.__file__).parent
        self.assertEqual((root / "sample-CLAUDE.md").read_bytes(), (root / "sample-AGENTS.md").read_bytes())
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("sample-CLAUDE.md", readme)
        self.assertIn("sample-AGENTS.md", readme)
        self.assertIn("remove the prefix", readme)

    @unittest.skipUnless(shutil.which("pandoc"), "A local Pandoc executable is required.")
    def test_markdown_frontmatter_is_extracted_by_local_pandoc(self):
        path = self.sample(
            "proposal.md",
            "---\ntitle: Proposal\nauthor: Sample Creator\nkeywords: [metadata, pandoc]\ncustom-field: 42\n---\n\n# Body\n",
        )
        result = server.read_document_attributes(path)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["attributes"], {
            "title": "Proposal", "creator": "Sample Creator", "keywords": ["metadata", "pandoc"],
        })

    @unittest.skipUnless(shutil.which("pandoc"), "A local Pandoc executable is required.")
    def test_html_title_and_standard_meta_attributes_are_extracted(self):
        path = self.sample(
            "about.html",
            '<html lang="en"><head><title>About us</title><meta name="author" content="Sample Creator">'
            '<meta name="description" content="Example site"></head><body><h1>About</h1></body></html>',
        )
        result = server.read_document_attributes(path)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["attributes"], {
            "title": "About us", "creator": "Sample Creator", "description": "Example site", "language": "en",
        })
