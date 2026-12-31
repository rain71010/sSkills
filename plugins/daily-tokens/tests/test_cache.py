import gzip
import json
import os
import stat
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/daily-tokens/scripts"))
from rollout_cache import MAX_CACHE_BYTES, RolloutCache, is_own_cache
from usage import read_rollout


def line(kind, **payload):
    return (json.dumps({"type": kind, "timestamp": "2025-06-01T12:00:00Z",
                        "payload": payload}) + "\n").encode()


HEADER = line("session_meta", id="private-id", cwd="/private-path",
              parent_thread_id="private-parent", instructions="private-prompt")
RESPONSE = line("token_usage_record", response_id="private-response",
                model="model-a", usage={"input_tokens": 123, "output_tokens": 8})


class CacheTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.log = self.home / "private-file.jsonl"
        self.log.write_bytes(HEADER + line("user_message", text="private-text") + RESPONSE)
        self.path = self.home / "cache" / "usage.json"

    def scan(self, hits=0, opener=open):
        cache = RolloutCache(self.path, self.home)
        result = cache.read(self.log, opener, read_rollout)
        cache.save()
        self.assertEqual((cache.hits, cache.misses), (hits, 1 - hits))
        return result

    def test_hit_recovers_metadata_without_saving_it(self):
        original = self.scan()
        self.assertEqual(self.scan(hits=1), original)
        stored = self.path.read_text(encoding="utf-8")
        self.assertNotIn("private-", stored)
        self.assertNotIn(self.home.name, stored)
        self.assertIn("model-a", stored)

    def test_file_change_time_zone_and_version_invalidate(self):
        self.scan()
        with self.log.open("ab") as stream:
            stream.write(line("token_usage_record", model="model-a", usage={"input_tokens": 1}))
        usage = self.scan()[2]
        self.assertEqual(sum(row["total"] for row in usage.values()), 132)
        with patch.dict(os.environ, TZ="Synthetic/Zone"):
            self.scan()
            self.scan(hits=1)
            with patch("rollout_cache.VERSION", 999):
                self.scan()

    def test_corruption_and_write_errors_do_not_affect_results(self):
        original = self.scan()
        data = json.loads(self.path.read_bytes())
        data["entries"][next(iter(data["entries"]))][0][2]["total"] += 1
        self.path.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        self.assertEqual(self.scan(), original)
        self.assertEqual(self.scan(hits=1), original)
        old = self.path.read_bytes()
        self.log.write_bytes(HEADER + RESPONSE)
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertEqual(self.scan(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), old)

    def test_byte_cap_retains_first_file_not_just_first_partial_total(self):
        self.assertLessEqual(MAX_CACHE_BYTES, 8 * 1024 * 1024)
        other = self.home / "other.jsonl"
        other.write_bytes(HEADER + RESPONSE)
        original = self.scan()
        limit = self.path.stat().st_size
        with patch("rollout_cache.MAX_CACHE_BYTES", limit):
            cache = RolloutCache(self.path, self.home)
            for path in (other, self.log):
                self.assertEqual(cache.read(path, open, read_rollout), original)
            cache.save()
            self.assertLessEqual(self.path.stat().st_size, limit)
            fresh = RolloutCache(self.path, self.home)
            fresh.read(other, open, read_rollout)
            self.assertEqual(fresh.hits, 1)
            fresh.read(self.log, open, read_rollout)
            self.assertEqual(fresh.misses, 1)
        with patch("rollout_cache.MAX_CACHE_BYTES", limit - 1):
            self.assertEqual(self.scan(), original)
            self.assertLess(self.path.stat().st_size, limit)

    def test_moved_file_is_evicted_even_if_restored(self):
        self.scan()
        cache = RolloutCache(self.path, self.home)
        cache.read(self.log, open, read_rollout)
        moved = self.log.rename(self.home / "moved.jsonl")
        cache.save()
        self.assertEqual(json.loads(self.path.read_bytes())["entries"], {})
        moved.rename(self.log)
        self.scan()

    def test_foreign_target_and_damaged_foreign_data_are_untouched(self):
        self.path.parent.mkdir()
        for contents in (b"{", b"not a cache", b'{"entries":{},"digest":"invalid"}'):
            self.path.write_bytes(contents)
            self.assertFalse(is_own_cache(self.path))
            self.scan()
            self.assertEqual(self.path.read_bytes(), contents)

    def test_cache_link_is_not_replaced(self):
        self.scan()
        self.assertTrue(is_own_cache(self.path))
        original = self.path.read_bytes()
        self.log.write_bytes(HEADER)
        # Simulate link metadata even on Windows without symlink privileges.
        lstat = Path.lstat
        def link_stat(path):
            info = lstat(path)
            return os.stat_result((stat.S_IFLNK, *info[1:])) if path == self.path else info
        with patch.object(Path, "lstat", link_stat):
            self.assertFalse(is_own_cache(self.path))
            self.scan()
        self.assertEqual(self.path.read_bytes(), original)

    def test_no_cache_and_removed_files(self):
        disabled = RolloutCache(None, self.home)
        expected = disabled.read(self.log, open, read_rollout)
        disabled.save()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.scan(), expected)
        RolloutCache(self.path, self.home).save()
        self.assertEqual(self.scan(), expected)

    def test_compressed_stream(self):
        self.log.write_bytes(gzip.compress(self.log.read_bytes()))
        expected = self.scan(opener=gzip.open)
        self.assertEqual(self.scan(hits=1, opener=gzip.open), expected)

    def test_inferred_directory_and_incomplete_logs_are_rescanned(self):
        self.log.write_bytes(line("session_meta") + line("turn_context", cwd="/private-path")
                             + RESPONSE)
        self.assertEqual(self.scan()[1][2], "/private-path")
        self.scan()
        self.log.write_bytes(HEADER + RESPONSE + b'{"type":"token_count",')
        self.assertEqual(self.scan()[3], 1)
        self.scan()
        self.log.write_bytes(b"")
        self.assertEqual(self.scan()[3], 0)

    def test_stamp_unavailable_or_changed_during_read(self):
        with patch("rollout_cache.stamp", return_value=None):
            expected = self.scan()
        with patch("rollout_cache.stamp", side_effect=[(1,), (2,)]):
            self.assertEqual(self.scan(), expected)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
