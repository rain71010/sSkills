import json
import sqlite3
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/daily-tokens/scripts"))
from usage import collect


def counts(inputs, cached, output, reasoning):
    return dict(input_tokens=inputs, cached_input_tokens=cached, output_tokens=output,
                reasoning_output_tokens=reasoning, total_tokens=inputs + output)


def record(local_time, kind, **payload):
    utc = datetime.fromisoformat(local_time).astimezone(timezone.utc)
    return {"timestamp": utc.isoformat().replace("+00:00", "Z"), "type": kind,
            "payload": payload}


def event(local_time, total=None, last=None):
    info = {}
    if total is not None:
        info["total_token_usage"] = total
    if last is not None:
        info["last_token_usage"] = last
    return record(local_time, "event_msg", type="token_count", info=info or None)


FIRST = counts(70, 45, 30, 9)
SECOND = counts(40, 30, 20, 10)
COMBINED = counts(110, 75, 50, 19)


class DailyUsageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)

    def write_log(self, *events, archive=False, compressed=False, **metadata):
        folder = "archived_sessions" if archive else "sessions/2025/02/10"
        path = self.home / folder / f"rollout-2025-02-10T23-50-00-{metadata.get('id', 'sample')}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = {"type": "session_meta", "payload": {"id": "private-id", **metadata}}
        data = "".join(json.dumps(row, separators=(",", ":")) + "\n"
                       for row in (meta, *events)).encode()
        if compressed:
            from compression import zstd
            data = zstd.compress(data)
            path = path.with_suffix(".jsonl.zst")
        path.write_bytes(data)

    def register_projects(self):
        root = self.home / "private-root"
        settings = {
            "local-projects": {
                "private-a": {"id": "private-a", "name": "研发", "rootPaths": [str(root)]},
                "private-b": {"id": "private-b", "name": "文档",
                              "rootPaths": [str(self.home / "private-other"), str(root / "docs")]},
            },
            "thread-project-assignments": {"private-parent": {"projectId": "private-a"},
                                           "private-override": {"projectId": "private-b"}},
            "projectless-thread-ids": ["private-none"],
        }
        db = sqlite3.connect(self.home / ".codex-global-state.sqlite")
        with db:
            db.execute("CREATE TABLE settings(scope TEXT, key TEXT, value TEXT)")
            db.executemany("INSERT INTO settings VALUES ('global', ?, ?)",
                           [(key, json.dumps(value)) for key, value in settings.items()])
        db.close()
        return root

    def test_project_assignment_overrides_parent_then_directory(self):
        root = self.register_projects()
        self.write_log(event("2025-02-10T09:00", FIRST, FIRST), id="private-parent",
                       model="a", cwd=str(root / "docs"), archive=True)
        self.write_log(record("2025-02-10T09:01", "token_usage_record",
                              response_id="r", model="b", usage=SECOND),
                       event("2025-02-10T09:02", SECOND, SECOND), id="private-child",
                       parent_thread_id="private-parent", cwd=str(root / "docs"))
        self.write_log(event("2025-02-10T09:03", SECOND, SECOND), id="private-override",
                       model="a", parent_thread_id="private-parent", cwd=str(root))
        report = collect(self.home)
        projects = report["days"][0]["projects"]
        self.assertEqual(report["projects"]["研发"], dict(input=110, cached=75, output=50,
                                                         reasoning=19, total=160))
        self.assertEqual(report["projects"]["文档"]["total"], 60)
        self.assertEqual(projects["研发"]["models"]["a"]["total"], 100)
        self.assertEqual(projects["研发"]["models"]["b"]["total"], 60)
        self.assertEqual(projects["文档"]["models"]["a"]["total"], 60)
        for name, totals in report["projects"].items():
            for key, value in totals.items():
                self.assertEqual(projects[name][key], value)
                self.assertEqual(sum(m[key] for m in projects[name]["models"].values()), value)
        self.assertNotIn("private-", json.dumps(report))

    def test_project_second_root_longest_match_and_explicit_projectless(self):
        root = self.register_projects()
        for archive in (False, True):
            self.write_log(event("2025-02-10T09:00", FIRST, FIRST), archive=archive,
                           cwd=str(root / "docs" / "guides"))
        self.write_log(event("2025-02-10T09:01", SECOND, SECOND), id="private-none",
                       cwd=str(root / "docs"))
        projects = collect(self.home)["projects"]
        self.assertEqual(projects["文档"]["total"], 100)
        self.assertEqual(projects["无项目"]["total"], 60)
        self.assertEqual(projects["研发"]["total"], 0)

    def test_project_fallback_without_database(self):
        self.write_log(event("2025-02-10T09:00", FIRST, FIRST),
                       cwd=str(self.home / "private-path" / "demo"))
        self.write_log(event("2025-02-10T09:01", SECOND, SECOND), id="private-unknown")
        report = collect(self.home)
        self.assertEqual(report["projects"]["demo"]["total"], 100)
        self.assertEqual(report["projects"]["未知项目"]["total"], 60)
        self.assertNotIn("private-", json.dumps(report))

    def test_missing_intermediate_parent_inherits_root_assignment(self):
        root = self.register_projects()
        self.write_log(event("2025-02-10T09:00", FIRST, FIRST),
                       id="child", session_id="private-parent", parent_thread_id="missing",
                       cwd=str(root / "docs"))
        self.assertEqual(collect(self.home)["projects"]["研发"]["total"], 100)

    def test_same_folder_name_distinct_roots_and_windows_path_aliases(self):
        for i, cwd in enumerate((r"C:\one\demo", r"\\?\c:\ONE\demo", r"C:\two\demo")):
            self.write_log(event("2025-02-10T09:00", FIRST, FIRST), id=str(i), cwd=cwd)
        report = collect(self.home)
        self.assertEqual(sorted(p["total"] for p in report["projects"].values()), [100, 200])
        self.assertNotIn("one", json.dumps(report))

    def rows(self):
        keys = ("date", "input", "cached", "output", "reasoning", "total")
        return [tuple(day[k] for k in keys) for day in collect(self.home)["days"]]

    def assert_models(self, expected):
        keys = ("input", "cached", "output", "reasoning", "total")
        days = collect(self.home)["days"]
        self.assertEqual([d["date"] for d in days], list(expected))
        for day in days:
            models = day["models"]
            self.assertEqual({name: tuple(row[k] for k in keys) for name, row in models.items()},
                             expected[day["date"]])
            for key in keys:
                self.assertEqual(day[key], sum(row[key] for row in models.values()), key)

    def test_archived_snapshots_follow_turn_model(self):
        self.write_log(record("2025-02-10T09:00", "turn_context", model="model-a"),
                       event("2025-02-10T09:01", FIRST, FIRST),
                       record("2025-02-10T09:02", "turn_context", model="model-b"),
                       event("2025-02-10T09:03", COMBINED, SECOND), archive=True)
        self.write_log(event("2025-02-10T10:00", SECOND, SECOND), id="no-model")
        self.assert_models({"2025-02-10": {"model-a": (70, 45, 30, 9, 100),
                                           "model-b": (40, 30, 20, 10, 60),
                                           "未知模型": (40, 30, 20, 10, 60)}})

    def test_response_model_wins_and_replays_do_not_move_usage_past_midnight(self):
        self.write_log(record("2025-02-10T23:58", "turn_context", model="default"),
                       record("2025-02-10T23:59", "token_usage_record",
                              response_id="a", model="actual", usage=FIRST),
                       record("2025-02-11T00:00", "token_usage_record",
                              response_id="a", model="actual", usage=FIRST),
                       event("2025-02-11T00:01", FIRST, FIRST),
                       record("2025-02-11T00:02", "token_usage_record",
                              response_id="b", model="", usage=SECOND),
                       event("2025-02-11T00:03", COMBINED, SECOND))
        self.assert_models({"2025-02-10": {"actual": (70, 45, 30, 9, 100)},
                            "2025-02-11": {"default": (40, 30, 20, 10, 60)}})

    def test_compaction_response_not_in_snapshot(self):
        self.write_log(record("2025-02-10T10:00", "token_usage_record",
                              response_id="a", model="compact", usage=FIRST),
                       record("2025-02-10T10:01", "compacted"),
                       record("2025-02-10T10:02", "token_usage_record",
                              response_id="b", model="main", usage=SECOND),
                       event("2025-02-10T10:03", SECOND, SECOND))
        self.assert_models({"2025-02-10": {"compact": (70, 45, 30, 9, 100),
                                           "main": (40, 30, 20, 10, 60)}})

    def test_missing_directories(self):
        self.assertEqual(self.rows(), [])

    def test_compaction_does_not_hide_later_snapshot_only_usage(self):
        self.write_log(event("2025-02-10T09:00", FIRST, FIRST),
                       record("2025-02-10T09:01", "token_usage_record",
                              response_id="c", model="compact", usage=FIRST),
                       record("2025-02-10T09:02", "compacted"),
                       event("2025-02-10T09:03", FIRST, FIRST),
                       event("2025-02-10T09:04", COMBINED, SECOND), model="main")
        self.assert_models({"2025-02-10": {"compact": (70, 45, 30, 9, 100),
                                           "main": (110, 75, 50, 19, 160)}})

    def test_repeated_snapshot_and_null_across_local_midnight(self):
        self.write_log(event("2025-02-10T23:59", FIRST, FIRST),
                       event("2025-02-11T00:00"),
                       event("2025-02-11T00:01", FIRST, FIRST),
                       event("2025-02-11T00:02", COMBINED, SECOND))
        self.assertEqual(self.rows(), [("2025-02-10", 70, 45, 30, 9, 100),
                                       ("2025-02-11", 40, 30, 20, 10, 60)])

    def test_inherited_counter_is_baseline_even_when_equal_to_last(self):
        self.write_log(event("2025-02-10T23:59", FIRST, FIRST),
                       event("2025-02-11T00:02", COMBINED, SECOND),
                       parent_thread_id="parent", subagent_history_start_ordinal=2)
        self.assertEqual(self.rows(), [("2025-02-11", 40, 30, 20, 10, 60)])

    def test_archived_last_only(self):
        self.write_log(event("2025-02-10T23:57", last=FIRST),
                       event("2025-02-10T23:58", last=SECOND), archive=True)
        self.assertEqual(self.rows(), [("2025-02-10", 110, 75, 50, 19, 160)])

    def test_reset_and_unfinished_line(self):
        self.write_log(event("2025-02-10T13:02", FIRST, FIRST),
                       event("2025-02-10T13:06", SECOND, SECOND))
        with next(self.home.rglob("*.jsonl")).open("ab") as log:
            log.write(b'{"type":"event_msg","payload":{"type":"token_count",')
        self.assertEqual(self.rows(), [("2025-02-10", 110, 75, 50, 19, 160)])
        self.assertTrue(collect(self.home)["warnings"])

    def test_subagents_share_session_id_but_have_separate_counts(self):
        self.write_log(event("2025-02-10T09:23", FIRST, FIRST),
                       id="parent", session_id="parent")
        self.write_log(event("2025-02-10T09:25", SECOND, SECOND),
                       id="child", session_id="parent", archive=True)
        self.assertEqual(self.rows(), [("2025-02-10", 110, 75, 50, 19, 160)])

    @unittest.skipIf(sys.version_info < (3, 14), "stdlib zstd requires Python 3.14")
    def test_compressed_log(self):
        self.write_log(event("2025-02-10T23:59", FIRST, FIRST), compressed=True)
        self.assertEqual(self.rows(), [("2025-02-10", 70, 45, 30, 9, 100)])

    def test_duplicate_session_and_privacy(self):
        for archive in (False, True):
            self.write_log({"type": "event_msg", "payload": {"type": "user_message",
                                                              "message": "private-text"}},
                           event("2025-02-10T23:59", FIRST, FIRST),
                           archive=archive, cwd="private-path")
        report = collect(self.home)
        self.assertEqual([day["total"] for day in report["days"]], [100])
        self.assertNotIn("private-", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
