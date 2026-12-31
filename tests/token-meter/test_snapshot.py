import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from snapshot import snapshot
import snapshot as snapshot_module


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "sessions").mkdir()
        self.now = int(time.time())

    def rollout(self, tid, model, total, *, cached=0, output=0, age=1,
                project="项目甲", title=None, **meta):
        stamp = datetime.fromtimestamp(self.now - age, timezone.utc)
        records = [
            {"type": "session_meta", "payload": {
                "id": tid, "cwd": f"C:/private/root/{project}", **meta}},
            {"type": "response_item", "payload": {"text": "SECRET_BODY"}},
            {"type": "token_usage_record", "timestamp": stamp.isoformat().replace("+00:00", "Z"),
             "payload": {"model": model, "usage": {"total_tokens": total,
                          "cached_input_tokens": cached, "output_tokens": output}}},
        ]
        path = self.home / "sessions" / f"{tid}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        if title:
            with (self.home / "session_index.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps({"id": tid, "thread_name": title}) + "\n")

    def read(self, **kwargs):
        return snapshot(self.home, now=self.now, **kwargs)

    def test_anonymous_default_and_limit(self):
        self.rollout("secret-thread", "m", 125, cached=60, output=15, title="会话一")
        self.rollout("another", "m", 75, cached=50, output=5, age=0)
        self.rollout("main", "n", 100, cached=20, output=30, age=59)
        self.rollout("expired", "p", 200, age=60)
        with patch("snapshot.Labels", side_effect=AssertionError("should not load names")):
            result = self.read(limit=1)
        self.assertEqual(result["by"], "model")
        self.assertEqual(result["seconds"], 60)
        self.assertTrue(result["include_cache"])
        self.assertEqual(result["total_tokens"], 300)
        self.assertEqual(result["tokens_per_second"], 5.0)
        self.assertEqual(result["cached_input_tokens"], 130)
        self.assertEqual(result["new_input_tokens"], 120)
        self.assertEqual(result["output_tokens"], 50)
        self.assertEqual(result["warning"], "")
        self.assertEqual(datetime.fromisoformat(result["as_of"]).timestamp(), self.now)
        self.assertEqual(result["source_count"], 2)
        self.assertEqual(len(result["sources"]), 1)
        row = result["sources"][0]
        self.assertEqual(row["model"], "m")
        self.assertEqual(row["total_tokens"], 200)
        self.assertEqual(row["last_seen_seconds_ago"], 0)
        self.assertEqual(row["sessions"], 2)
        for word in ("secret-thread", "会话一", "项目甲", "private", "SECRET_BODY"):
            self.assertNotIn(word, json.dumps(result, ensure_ascii=False))

    def test_project_excludes_cache_and_session_metadata(self):
        self.rollout("a", "m", 100, cached=80, output=7, title="私密会话")
        self.rollout("b", "n", 40, age=5, agent_nickname="助手")
        self.rollout("c", "o", 90, project="项目乙")
        self.rollout("d", "p", 500, age=10)
        result = self.read(by="project", include_cache=False, seconds=10)
        self.assertEqual(result["tokens_per_second"], 15)
        self.assertEqual(result["total_tokens"], 150)
        self.assertEqual(result["cached_input_tokens"], 0)
        self.assertEqual(result["new_input_tokens"], 143)
        rows = result["sources"]
        self.assertEqual([s["project"] for s in rows], ["项目乙", "项目甲"])
        self.assertEqual(rows[1]["tokens_per_second"], 6)
        self.assertEqual(rows[1]["models"], 2)
        for word in ("title", "agent", "私密会话", "助手"):
            self.assertNotIn(word, json.dumps(result, ensure_ascii=False))

    def test_session_preserves_names_without_paths_or_thread_ids(self):
        thread = "a1111111-b222-4333-8444-c55555555555"
        self.rollout(thread, "m", 50, title="测试悬浮窗")
        self.rollout("child", "m", 30, parent_thread_id=thread, agent_nickname="助手甲")
        self.rollout("other", "m", 20, title="查看 C:\\private\\with spaces\\file.txt")
        self.rollout("third", "m", 10, title=f"会话 {thread}")
        self.rollout("hidden", "m", 5)
        result = self.read(by="session")
        rows = result["sources"]
        self.assertEqual(rows[0]["title"], "测试悬浮窗")
        self.assertEqual(rows[1]["title"], "测试悬浮窗")
        self.assertEqual(rows[1]["agent"], "助手甲")
        self.assertEqual(rows[1]["model"], "m")
        self.assertEqual(rows[1]["project"], "项目甲")
        for word in (thread, "private", "SECRET_BODY", "hidden", "thread"):
            self.assertNotIn(word, json.dumps(result, ensure_ascii=False))

    def test_missing_home_is_empty_with_warning(self):
        result = snapshot(self.home / "missing")
        self.assertTrue(result["warning"])
        self.assertEqual(result["total_tokens"], 0)
        self.assertEqual(result["sources"], [])
        self.assertFalse((self.home / "missing").exists())

    def test_cli_utf8_without_site_packages(self):
        self.rollout("root", "m", 120, cached=60, title="测试中文🏷")
        cli = [sys.executable, "-B", "-S", snapshot_module.__file__]
        run = subprocess.run([*cli, "--home", str(self.home), "--by", "session",
                              "--exclude-cache", "--seconds", "30", "--limit", "1"],
                             capture_output=True, check=True, timeout=20,
                             env=dict(os.environ, PYTHONIOENCODING="ascii"))
        self.assertEqual(run.stderr, b"")
        result = json.loads(run.stdout.decode("utf-8"))
        self.assertEqual(result["tokens_per_second"], 2)
        self.assertFalse(result["include_cache"])
        self.assertEqual(result["sources"][0]["title"], "测试中文🏷")
        bad = subprocess.run([*cli, "--limit", "0"], capture_output=True, timeout=20)
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
