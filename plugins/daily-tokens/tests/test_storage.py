import io
import os
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/daily-tokens/scripts"))
from storage import CACHE, REPORT, DAY, cleanup, save_html
from usage import collect, main


class ManagedStorageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.store = self.home / "daily-tokens"
        self.cache = self.store / CACHE
        self.report = self.store / REPORT
        self.log = self.home / "sessions" / "test.jsonl"
        self.log.parent.mkdir()
        self.log.write_text('{"type":"session_meta","payload":{"id":"one"}}\n'
                            '{"timestamp":"2026-05-10T12:00:00Z","type":"token_usage_record",'
                            '"payload":{"model":"test","usage":{"total_tokens":72}}}\n')
        collect(self.home, self.cache)

    def test_refresh_reuses_report_and_expires_own_files(self):
        save_html(self.report, "old", managed=True)
        save_html(self.report, "new", managed=True)
        self.assertIn("new", self.report.read_text())
        self.assertEqual(set(self.store.iterdir()), {self.report, self.cache})
        manual = self.store / "my-report.html"
        save_html(manual, "saved")
        partial = self.store / ".report-abcdef12.tmp"
        partial.write_text("stale")
        regular = self.store / "export.csv"
        regular.write_text("saved")
        now = time.time()
        self.assertEqual(cleanup(self.store, now=now), 0)
        self.assertEqual(cleanup(self.store, now=now + 2*DAY), 1)
        self.assertFalse(partial.exists())
        self.assertEqual(cleanup(self.store, now=now + 8*DAY), 2)
        self.assertEqual(set(self.store.iterdir()), {manual, regular})
        self.assertTrue(self.log.exists())

    def test_purge_only_removes_cache_and_expired_reports(self):
        save_html(self.report, "fresh", managed=True)
        self.assertEqual(cleanup(self.store, purge_cache=True), 1)
        self.assertTrue(self.report.exists())
        self.assertTrue(self.log.exists())
        self.assertFalse(self.cache.exists())

    def test_refresh_and_clean_from_cli(self):
        fallback = self.home / "fallback"
        argv = ["usage.py", "--home", str(self.home)]
        with patch("usage.storage_dir", return_value=self.store), \
                patch("usage.temporary_dir", return_value=fallback), \
                patch("sys.stdout", new_callable=io.StringIO), patch.object(sys, "argv", argv):
            main()
            main()
            self.assertEqual(set(self.store.iterdir()), {self.cache, self.report})
            self.report.write_text("manual report")
            main()
            self.assertEqual(self.report.read_text(), "manual report")
            self.assertTrue((fallback / REPORT).exists())
            old = time.time() - 8*DAY
            os.utime(fallback / REPORT, (old, old))
            argv.append("--clean")
            main()
            self.assertFalse((fallback / REPORT).exists())
            self.assertEqual(set(self.store.iterdir()), {self.report})
            self.assertTrue(self.log.exists())

    def test_unrelated_files_with_matching_names_are_preserved(self):
        self.report.write_text("user content")
        self.cache.write_text('{"unrelated":true}')
        self.assertEqual(cleanup(self.store, now=time.time()+9*DAY, purge_cache=True), 0)
        with self.assertRaises(FileExistsError):
            save_html(self.report, "test", managed=True)
        collect(self.home, self.cache)
        self.assertEqual(self.cache.read_text(), '{"unrelated":true}')
        self.assertEqual(self.report.read_text(), "user content")

    def test_link_to_user_file_is_not_removed(self):
        old = time.time() - 10*DAY
        os.utime(self.log, (old, old))
        link = self.store / ".report-abcdefgh.tmp"
        try:
            os.link(self.log, link)
        except PermissionError:
            # Some Windows sandboxes forbid hard links. Exercise the same
            # metadata check with a regular file reporting two directory entries.
            link.write_text("keep")
            os.utime(link, (old, old))
            lstat = Path.lstat
            def two_links(path):
                info = lstat(path)
                if path != link:
                    return info
                return os.stat_result((*info[:3], 2, *info[4:]))
            with patch.object(Path, "lstat", two_links):
                self.assertEqual(cleanup(self.store), 0)
        else:
            self.assertEqual(cleanup(self.store), 0)
        self.assertTrue(link.exists())
        self.assertTrue(self.log.exists())
