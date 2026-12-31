"""Synthetic storage, database and document fixtures."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import server


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, METADATA_INPUT_ROOT=temp.name, METADATA_OUTPUT_ROOT=temp.name)
        env.start()
        self.addCleanup(env.stop)

    def test_sqlite(self):
        source = self.root / "index.sqlite"
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE files(path, bytes)")
            db.executemany("INSERT INTO files VALUES (?,?)", [("a.JPG", 8), ("b.jpg", 1), ("test.mov", 3)])
            db.commit()
        original = source.read_bytes()
        self.assertEqual(server.query_sqlite(source.name)["rows"][0][0], "files")
        query = "SELECT extension(path),count(*),sum(bytes) FROM files GROUP BY 1 ORDER BY 2 DESC"
        result = server.query_sqlite(source.name, query, 1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["rows"], [[".jpg", 2, 9]])
        for sql in ("DELETE FROM files", "ATTACH ':memory:' AS other", "PRAGMA journal_mode",
                    "SELECT load_extension('bogus')", "SELECT 1; SELECT 2", "VACUUM", "CREATE TABLE x(a)"):
            self.assertEqual(server.query_sqlite(source.name, sql)["status"], "error", sql)
        self.assertEqual(original, source.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [source])
        source.with_name("index.sqlite-wal").touch()
        self.assertEqual(server.query_sqlite(source.name)["code"], "conflict")

    def test_pages(self):
        for i in range(120):
            (self.root / (str(i) + (".xls", ".ods", ".xlr")[i % 3])).touch()
        first = server.audit_metadata(".", fields=["date"])
        self.assertEqual(first["stop_reason"], "file_count")
        cursor = first["next_cursor"]
        second = server.audit_metadata(".", fields=["date"], cursor=cursor)
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(len({row["id"] for row in first["files"] + second["files"]}), 120)
        self.assertEqual(second["status_counts"], {"unsupported": 20})
        self.assertEqual(server.audit_metadata(".", fields=["title"], cursor=cursor)["code"], "stale_cursor")
        (self.root / "0.xls").write_bytes(b"edit")
        self.assertEqual(server.audit_metadata(".", fields=["date"], cursor=cursor)["code"], "stale_cursor")

    def test_directory_entry_without_identity(self):
        from mcp_tools import workflows
        path = self.root / "one.xls"
        path.touch()
        entry = unittest.mock.Mock(name="entry")
        entry.name = path.name
        entry.stat.return_value = unittest.mock.Mock(st_mode=path.stat().st_mode, st_ino=0, st_dev=0)
        with patch.object(workflows.os, "scandir") as scan:
            scan.return_value.__enter__.return_value = [entry]
            result = server.audit_metadata(".", fields=["date"])
        self.assertEqual(result["stop_reason"], "complete")
        self.assertEqual(result["status_counts"], {"unsupported": 1})

    def test_rank(self):
        for name, size in [("huge", 10**10), ("cloud", 11**10), ("b", 99), ("a", 99), ("empty", 0)]:
            with (self.root / name).open("wb") as stream:
                stream.truncate(size)
        (self.root / ".hidden").mkdir()
        (self.root / "loop").symlink_to(self.root)
        original = server.fs.check

        def check(path, **kwargs):
            if path.name == "cloud":
                raise server.fs.Denied("hydration_required")
            return original(path, **kwargs)

        with patch.object(server.fs, "check", check):
            original_open = Path.open

            def guard(path, *args, **kwargs):
                self.assertFalse(path.is_relative_to(self.root), "content read")
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", guard):
                preview = server.largest_files(".", 3, "rank.json")
            self.assertEqual(preview["visited"], 5)
            self.assertNotIn("huge", str(preview))
            self.assertEqual(preview["skipped"]["link"], 1)
            self.assertTrue(preview["files"][0]["placeholder"])
            self.assertEqual(preview["files"][1]["logical_bytes"], 10**10)
            self.assertEqual(preview["status"], "incomplete")
            result = server.largest_files(".", 3, "rank.json", False, preview["preview_token"])
            self.assertTrue(result["published"])
            self.assertEqual([r["path"] for r in json.loads((self.root / "rank.json").read_text())],
                             ["cloud", "huge", "a"])

    def test_containers(self):
        for name, data, kind in (("doc", b"%PDF-1.4", "pdf"), ("fake.pdf", b"%!PS", "postscript"),
                                 ("page", b"<!DOCTYPE html>", "html"), ("empty", b"", "empty"),
                                 ("zero", bytes(9000), "all_zero")):
            (self.root / name).write_bytes(data)
            result = server.inspect_container(name)
            self.assertEqual(result["detected_type"], kind)
            self.assertFalse(result["ocr_eligible"])

    def test_explorer(self):
        import hashlib
        folder = self.root / "O'Brien"
        folder.mkdir()
        other = self.root / "東京"
        other.mkdir()
        for parent in (folder, other):
            (parent / "same.bin").write_bytes(b"a" * 1024)
        (folder / "cloud").write_bytes(b"b" * 2048)
        original = server.fs.check

        def check(path, **kwargs):
            if path.name == "cloud":
                raise server.fs.Denied("hydration_required")
            return original(path, **kwargs)

        def rank(**kwargs):
            return server.largest_files(".", 3, "private.json", explorer=True, **kwargs)

        with patch.object(server.fs, "check", check):
            original_open = Path.open

            def guard(path, *args, **kwargs):
                self.assertFalse(path.is_relative_to(self.root), "content read")
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", guard):
                first = rank()
                self.assertEqual(first, rank())
            self.assertNotIn(folder.name, str(first))
            self.assertNotIn("same.bin", str(first))
            moved = folder.rename(self.root / "renamed")
            self.assertEqual(rank(preview=False, expected_preview=first["preview_token"])["code"], "conflict")
            moved.rename(folder)
            draft = rank()
            result = rank(preview=False, expected_preview=draft["preview_token"])
            self.assertTrue(result["published"])
            self.assertEqual(rank()["code"], "conflict")
        payload = (self.root / "private.json").read_bytes()
        self.assertEqual(result["manifest_sha256"], hashlib.sha256(payload).hexdigest())
        rows = json.loads(payload)["rows"]
        self.assertEqual([r["folder"] for r in rows], [folder.name, folder.name, other.name])
        self.assertEqual([r["logical_bytes"] for r in rows], [2048, 1024, 1024])
        self.assertEqual(rows[0]["display_size"], "2.00 KiB")
        self.assertEqual(rows[0]["identity_kind"], "snapshot")
        self.assertEqual(len({r["folder_id"] for r in rows}), 2)
        self.assertEqual(len({r["file_id"] for r in rows}), 3)
        self.assertEqual([r["arguments"] for r in rows], [""] * 3)
        self.assertEqual(server.largest_files(".", explorer=True)["code"], "invalid_argument")
