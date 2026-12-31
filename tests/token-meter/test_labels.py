import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as Meta
from unittest.mock import patch

from labels import Label, Labels


class TestLabels(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.index = self.home / "session_index.jsonl"
        self.labels = Labels(self.home)

    def desktop(self, assignments=None):
        settings = {
            "local-projects": {
                "work": {"name": "项目 A", "rootPaths": [r"C:\work"]},
                "sub": {"name": "项目 B", "rootPaths": [r"C:\work\sub", "/tmp/sub"]},
            },
            "thread-project-assignments": assignments or {},
            "projectless-thread-ids": ["external"],
        }
        with closing(sqlite3.connect(self.home / ".codex-global-state.sqlite")) as conn:
            conn.execute("CREATE TABLE settings(key, value)")
            conn.executemany("INSERT INTO settings VALUES (?,?)",
                             [(k, json.dumps(v)) for k, v in settings.items()])
            conn.commit()

    def name(self, tid, title):
        with self.index.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"id": tid, "thread_name": title}) + "\n")

    def test_no_index_or_db(self):
        result = self.labels.resolve({"abc123456", "other"}, {"other": Meta(cwd="/x/my-app")})
        self.assertEqual(result["abc123456"], Label("未知项目", "会话 123456", ""))
        self.assertEqual(result["other"], Label("my-app", "会话 other", ""))
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(self.labels.resolve(set(), {}), {})

    def test_index_rename_and_partial_write(self):
        self.name("a", "旧标题")
        self.assertEqual(self.labels.resolve({"a"}, {})["a"].title, "旧标题")
        self.name("a", "新\n标题")
        with self.index.open("ab") as out:
            out.write(b'{"id": "a", "thread_n')
        self.assertEqual(self.labels.resolve({"a"}, {})["a"].title, "新 标题")

    def test_root_match_exact_and_nested(self):
        self.desktop()
        meta = {
            "a": Meta(cwd=r"\\?\C:\WORK\SUB\src"),
            "b": Meta(cwd=r"c:\work\sub2"),
            "c": Meta(cwd=r"C:\worker"),
            "d": Meta(cwd="/tmp/sub/lib"),
            "e": Meta(cwd=r"C:\work\sub", project_id="work"),
            "external": Meta(cwd=r"C:\work\sub"),
        }
        result = self.labels.resolve(set(meta), meta)
        self.assertEqual([result[tid].project for tid in meta],
                         ["项目 B", "项目 A", "worker", "项目 B", "项目 A", "无项目"])

    def test_nested_agents_and_inactive_parent(self):
        self.desktop({"root": {"projectId": "work"}})
        self.name("root", "写单元测试")
        meta = {
            "first": Meta(parent="root", nickname="甲"),
            "second": Meta(parent="first", root="root", cwd=r"C:\work\sub"),
            "third": Meta(parent="missing", root="root", nickname="乙"),
        }
        result = self.labels.resolve(set(meta), meta)
        self.assertEqual(result["first"], Label("项目 A", "写单元测试", "甲"))
        self.assertEqual(result["second"], Label("项目 A", "写单元测试", "子代理 second"))
        self.assertEqual(result["third"], Label("项目 A", "写单元测试", "乙"))

    def test_state_database_fallback(self):
        with closing(sqlite3.connect(self.home / "state_9.sqlite")) as db:
            db.executescript("""
                CREATE TABLE threads(id,name,title,project_id,cwd);
                INSERT INTO threads VALUES ('p','新名称','旧名称','A','/other');
                CREATE TABLE projects(id,name);
                INSERT INTO projects VALUES ('A','服务器项目');
                CREATE TABLE project_roots(project_id,path);
                INSERT INTO project_roots VALUES ('A','/server');
            """)
        result = self.labels.resolve({"p", "ch", "sub"},
                                     {"ch": Meta(parent="p"), "sub": Meta(cwd="/server/x")})
        self.assertEqual(result["p"], Label("服务器项目", "新名称", ""))
        self.assertEqual(result["ch"], Label("服务器项目", "新名称", "子代理 ch"))
        self.assertEqual(result["sub"].project, "服务器项目")

    def test_cache_avoids_repeated_open(self):
        self.desktop()
        self.name("thread", "主会话")
        meta = {"thread": Meta(root="thread", cwd=r"C:\work")}
        self.labels.resolve(set(meta), meta)
        with patch("labels._open", side_effect=AssertionError("unexpected SQL connection")), \
                patch.object(Path, "open", side_effect=AssertionError("index reread")):
            label = self.labels.resolve(set(meta), meta)["thread"]
        self.assertEqual(label, Label("项目 A", "主会话", ""))

    def test_keep_only_live_roots_and_assignments(self):
        historical = {f"old{i}": "sub" for i in range(1000)}
        self.desktop({**historical, "parent": "work", "sibling": "sub"})
        with self.index.open("w", encoding="utf-8") as out:
            for tid in historical:
                out.write(json.dumps({"id": tid, "thread_name": "历史标题"}) + "\n")
        self.name("parent", "父会话")
        self.name("sibling", "其他会话")
        meta = {"child": Meta(parent="parent"), "parent": Meta(), "sibling": Meta()}
        result = self.labels.resolve({"child", "sibling", "external"}, meta)
        self.assertEqual(result["child"].title, "父会话")
        self.assertEqual(result["child"].project, "项目 A")
        self.assertEqual(self.labels._unassigned, {"external"})
        self.assertFalse(self.labels._titles.keys() & historical.keys())
        self.assertEqual(self.labels._assignments, {"parent": "work", "sibling": "sub"})
        with patch.object(Path, "open", side_effect=AssertionError("index reread")):
            # Even a missing title is cached, and removing sources needs no new scan.
            self.labels.resolve({"child", "sibling", "external"}, meta)
            self.labels.resolve({"child"}, meta)
        self.assertEqual(self.labels._titles, {"parent": "父会话"})
        self.assertEqual(self.labels._assignments, {"parent": "work"})
        self.assertFalse(self.labels._unassigned)
        self.assertFalse(self.labels._looked_up)
        # An expired source can return without a file timestamp change.
        again = self.labels.resolve({"sibling"}, meta)
        self.assertEqual(again["sibling"], Label("项目 B", "其他会话", ""))
        self.assertEqual(self.labels._titles, {"sibling": "其他会话"})

    def test_prune_state_and_clear_on_idle_without_disk_writes(self):
        state = self.home / "state_9.sqlite"
        with closing(sqlite3.connect(state)) as db:
            db.executescript("""
                CREATE TABLE threads(id,name,title,project_id,cwd);
                INSERT INTO threads VALUES ('a','记录甲',NULL,'A','/other');
                INSERT INTO threads VALUES ('b','记录乙',NULL,'A','/other');
                CREATE TABLE projects(id,name);
                INSERT INTO projects VALUES ('A','项目');
                CREATE TABLE project_roots(project_id,path);
                INSERT INTO project_roots VALUES ('A','/server');
            """)
        self.name("older", "非活跃标题")
        original = {p.name: p.read_bytes() for p in self.home.iterdir()}
        self.labels.resolve({"a", "b"}, {})
        self.assertEqual(set(self.labels._state), {"a", "b"})
        self.labels.resolve({"b"}, {})
        self.assertEqual(set(self.labels._state), {"b"})
        self.assertEqual(self.labels._looked_up, {"b"})
        with patch("labels._open", side_effect=AssertionError("SQL while idle")), \
                patch.object(Path, "open", side_effect=AssertionError("index while idle")):
            self.labels.resolve(set(), {})
            self.labels.resolve(set(), {})
        for key in ("_titles", "_state", "_looked_up", "_unassigned", "_assignments",
                    "_projects", "_roots", "_active", "_index_stamp"):
            self.assertFalse(getattr(self.labels, key), key)
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.home.iterdir()})
        self.assertEqual(self.labels.resolve({"a"}, {})["a"].title, "记录甲")

    def test_malformed_database_and_cyclic_parent(self):
        (self.home / ".codex-global-state.sqlite").write_bytes(b"x" * 4096)
        meta = {"x": Meta(parent="y"), "y": Meta(parent="x", cwd="/lib/foo")}
        self.assertEqual(self.labels.resolve({"x"}, meta)["x"].project, "foo")


if __name__ == "__main__":
    unittest.main()
