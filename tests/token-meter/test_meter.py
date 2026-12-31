"""Synthetic local rollouts. Run with python -B -m unittest test_meter."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import meter
from meter import Event, Meter, zstd


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def usage(total, cached=0, output=0):
    return dict(total_tokens=total, cached_input_tokens=cached, output_tokens=output,
                input_tokens=total-output)


def line(t, kind, **payload):
    return (json.dumps(dict(timestamp=stamp(t), type=kind, payload=payload)) + "\n").encode()


def explicit(t, count, rid="A", model="alpha"):
    return line(t, "token_usage_record", usage=count, response_id=rid, model=model)


def snapshot(t, total, last=None):
    return line(t, "event_msg", type="token_count", info=dict(
        total_token_usage=total, last_token_usage=last))


class MeterTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.file = self.home / "sessions" / "2024" / "01" / "01" / "root.jsonl"
        self.file.parent.mkdir(parents=True)
        self.t = int(time.time())
        self.meter = Meter(self.home)

    def poll(self, shift=0):
        events, self.meta, warning = self.meter.poll(self.t + shift)
        self.assertEqual(warning, "")
        return events

    def test_append_partial_duplicate_snapshot_and_expiration(self):
        t = self.t
        a, b = usage(120, 35, 5), usage(40, 14, 3)
        record = explicit(t - 2, a)
        self.file.write_bytes(line(t-500, "session_meta", id="root") + record[:-2])
        self.assertEqual(self.poll(), [])
        with self.file.open("ab") as fp:
            fp.write(record[-2:] + record)
        expected = [Event(t-2, "root", "alpha", 120, 35, 5)]
        self.assertEqual(self.poll(), expected)
        with self.file.open("ab") as fp:
            fp.write(snapshot(t, a) * 2 + explicit(t+1, b, rid="B", model="beta"))
            fp.write(snapshot(t+2, usage(160, 49, 8)))
        self.assertEqual(self.poll(), expected)
        expected.append(Event(t+1, "root", "beta", 40, 14, 3))
        self.assertEqual(self.poll(2), expected)
        self.assertEqual(self.poll(2), expected)
        self.assertEqual(self.poll(118), expected[1:])
        self.assertEqual(self.poll(123), [])

    def test_old_resumed_snapshot_fallback_reset_and_truncation(self):
        t = self.t
        self.file.write_bytes(line(t-1000, "turn_context", model="legacy")
                              + snapshot(t-1000, usage(100000, 100, 800)))
        os.utime(self.file, (t-1000, t-1000))
        self.assertEqual(self.poll(), [])
        with self.file.open("ab") as fp:
            fp.write(snapshot(t-1, usage(100100, 115, 809)))
            fp.write(snapshot(t, usage(70, 30, 20), usage(12, 8, 1)))
        self.assertEqual(self.poll(), [
            Event(t-1, "root", "legacy", 100, 15, 9),
            Event(t, "root", "legacy", 12, 8, 1),
        ])
        self.file.write_bytes(explicit(t, usage(3)))
        self.assertEqual(self.poll(), [Event(t, "root", "alpha", 3, 0, 0)])

    def test_open_writer_and_several_delayed_snapshots(self):
        t = self.t
        self.file.write_bytes(line(t-1000, "session_meta", id="root"))
        os.utime(self.file, (t-1000, t-1000))
        self.assertEqual(self.poll(), [])
        with self.file.open("ab") as fp:
            fp.write(explicit(t-7, usage(10)) + explicit(t-6, usage(40), "B"))
            fp.flush()
            self.assertEqual([e.total for e in self.poll()], [10, 40])
            fp.write(snapshot(t-5, usage(10)) + snapshot(t-4, usage(50)))
            fp.write(explicit(t-3, usage(30), "C") + explicit(t-2, usage(12), "D"))
            # A compaction can have explicit usage but be omitted in snapshots.
            fp.write(snapshot(t-1, usage(62)))
            fp.flush()
            self.assertEqual([e.total for e in self.poll()], [10, 40, 30, 12])

    def test_subagent_inherited_history_and_inactive_parent(self):
        t = self.t
        self.file.write_bytes(line(t-7200, "session_meta", id="root", project_id="p"))
        os.utime(self.file, (t-7200, t-7200))
        child = self.file.with_name("child.jsonl")
        child.write_bytes(
            line(t-30, "session_meta", id="child", parent_thread_id="root", session_id="root",
                 agent_nickname="Lin", subagent_history_start_ordinal=4)
            + explicit(t-30, usage(50))
            + line(t-20, "response_item", type="message")
            + snapshot(t-10, usage(50))
            + line(t-8, "turn_context", model="fresh", cwd="X:/folder")
            + snapshot(t-5, usage(60)))
        self.assertEqual(self.poll(), [Event(t-5, "child", "fresh", 10, 0, 0)])
        self.assertEqual(self.meta["child"].nickname, "Lin")
        self.assertEqual(self.meta["child"].cwd, "X:/folder")
        self.assertEqual(self.meta["root"].project_id, "p")
        self.assertNotIn(str(self.file), self.meter._watch)
        with patch.object(meter, "_open", wraps=meter._open) as opens:
            self.poll(5)
            self.assertEqual(self.meta["root"].project_id, "p")
            opens.assert_not_called()
        self.assertEqual(self.poll(125), [])
        self.assertEqual(self.meta, {})
        self.assertEqual(self.meter._logs, {})
        self.assertEqual(self.poll(1805), [])
        self.assertEqual(self.meter._watch, set())

    def test_bounded_ids_and_folded_snapshot_history(self):
        t = self.t
        n = meter._MAX_IDS + 32
        with self.file.open("wb") as fp:
            for i in range(n):
                fp.write(explicit(t-5, usage(10, 4, 1), str(i)))
        self.assertEqual(len(self.poll()), n)
        reader = self.meter._logs[str(self.file)]
        self.assertEqual(len(reader.seen), meter._MAX_IDS)
        self.assertEqual(len(reader.pending), meter._MAX_PENDING)
        self.assertEqual(reader.carried.total, (n - meter._MAX_PENDING) * 10)
        with self.file.open("ab") as fp:
            fp.write(explicit(t, usage(10, 4, 1), str(n-1)))
            # Snapshots cover the aggregated prefix in stages, then the
            # outstanding tail, plus a new increment with no explicit record.
            fp.write(snapshot(t, usage(100, 40, 10)))
            fp.write(snapshot(t, usage(n*10+8, n*4+2, n+3)))
        events = self.poll(1)
        self.assertEqual(len(events), n+1)
        self.assertEqual(events[-1], Event(t, "root", "未知模型", 8, 2, 3))
        self.assertEqual(reader.carried.total, 0)
        self.assertFalse(reader.pending)

    def test_running_file_purges_expired_ids_and_folds_late_snapshots(self):
        t = self.t
        self.file.write_bytes(explicit(t-10, usage(190, 65, 7)))
        self.assertEqual(len(self.poll()), 1)
        reader = self.meter._logs[str(self.file)]
        # Keep the same reader alive while all original events age out.
        later = t + meter._HISTORY + 1
        with self.file.open("ab") as fp:
            fp.write(line(later, "response_item", type="message"))
        os.utime(self.file, (later, later))
        self.assertEqual(self.poll(later-t), [])
        self.assertIs(self.meter._logs[str(self.file)], reader)
        self.assertFalse(reader.seen)
        self.assertFalse(reader.pending)
        self.assertFalse(reader.events)
        self.assertEqual(reader.carried.total, 190)
        with self.file.open("ab") as fp:
            fp.write(snapshot(later, usage(190, 65, 7)))
            fp.write(explicit(later, usage(20), "fresh") * 2)
        os.utime(self.file, (later+1, later+1))
        self.assertEqual([e.total for e in self.poll(later+1-t)], [20])
        self.assertEqual(reader.carried.total, 0)

    def test_no_old_path_inventory_or_repeated_parent_searches(self):
        t = self.t
        for i in range(20):
            p = self.file.with_name(f"inactive-{i}.jsonl")
            p.write_bytes(b"")
            os.utime(p, (t-7200, t-7200))
        self.file.write_bytes(line(t, "session_meta", id="child", parent_thread_id="missing")
                              + explicit(t, usage(100)))
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(self.meter._watch, {str(self.file)})
        self.assertEqual(self.meter._missing, {"missing"})
        with patch.object(meter, "_scan", wraps=meter._scan) as scan:
            self.assertEqual(len(self.poll(1)), 1)
            scan.assert_not_called()
        self.assertEqual(self.poll(125), [])
        self.assertFalse(self.meter._missing)

    def test_fork_time_mixed_legacy_explicit_and_extra_snapshot(self):
        t = self.t
        self.file.write_bytes(
            line(t-10, "session_meta", id="fork", forked_from_id="other", timestamp=stamp(t-10))
            + explicit(t-30, usage(100)) + snapshot(t-30, usage(100))
            + line(t-9, "turn_context", model="secondary")
            + explicit(t-8, usage(20, 9, 2)) + snapshot(t-1, usage(130, 12, 7))
            + snapshot(t, None, usage(4, 1, 1)))
        self.assertEqual(self.poll(), [
            Event(t-8, "fork", "alpha", 20, 9, 2),
            Event(t-1, "fork", "secondary", 10, 3, 5),
            Event(t, "fork", "secondary", 4, 1, 1),
        ])

    @unittest.skipIf(zstd is None, "Install zstandard or use Python 3.14+")
    def test_zstd_duplicate_and_move_to_archive(self):
        t = self.t
        data = line(t-20, "session_meta", id="real-id") + explicit(t, usage(5))
        self.file.write_bytes(data)
        archive = self.home / "archived_sessions" / "other.jsonl.zst"
        archive.parent.mkdir()
        with zstd.open(archive, "wb") as fp:
            fp.write(data)
        expected = [Event(t, "real-id", "alpha", 5, 0, 0)]
        self.assertEqual(self.poll(), expected)
        self.file.unlink()
        self.assertEqual(self.poll(), expected)

    def test_missing_zstd_warns_only_for_recent_compressed_logs(self):
        t = self.t
        data = explicit(t, usage(5))
        self.file.write_bytes(data)
        compressed = self.file.with_name("old.jsonl.zst")
        compressed.write_bytes(b"")
        os.utime(compressed, (t-1000, t-1000))
        with patch.object(meter, "zstd", None):
            self.assertEqual([e.total for e in self.poll()], [5])
            compressed.touch()
            for shift in (5, 6):
                events, _, warning = self.meter.poll(t + shift)
                self.assertEqual([e.total for e in events], [5])
                self.assertIn("zstandard", warning)
            self.assertEqual(self.poll(125), [])

    def test_idle_skips_full_scan_then_finds_old_resumed_thread(self):
        t = self.t
        self.file.write_bytes(snapshot(t-7200, usage(300)))
        os.utime(self.file, (t-7200, t-7200))
        self.assertEqual(self.poll(), [])
        with patch.object(meter, "_scan", wraps=meter._scan) as scan:
            for shift in (1, 2, 3, 4):
                self.assertEqual(self.poll(shift), [])
            scan.assert_not_called()
            with self.file.open("ab") as fp:
                fp.write(snapshot(t+4, usage(321)))
            self.assertEqual([e.total for e in self.poll(5)], [21])
            self.assertTrue(scan.called)
            with self.file.open("ab") as fp:
                fp.write(snapshot(t+6, usage(430)))
            self.assertEqual([e.total for e in self.poll(6)], [21, 109])

    def test_new_today_thread_detected_on_next_poll(self):
        t = self.t
        self.assertEqual(self.poll(), [])
        day = self.home / "sessions" / datetime.fromtimestamp(t).strftime("%Y/%m/%d")
        day.mkdir(parents=True, exist_ok=True)
        (day / "new.jsonl").write_bytes(explicit(t, usage(7)))
        self.assertEqual([e.total for e in self.poll(1)], [7])

    def test_log_error_does_not_stop_other_sessions(self):
        t = self.t
        self.file.write_bytes(b'{"type":"token_usage_record",broken}\n')
        second = self.file.with_name("other.jsonl")
        second.write_bytes(line(t, "response_item", data="x" * 2000000) + explicit(t, usage(300)))
        events, _, warning = self.meter.poll(t)
        self.assertTrue(warning)
        self.assertEqual(events, [Event(t, "other", "alpha", 300, 0, 0)])
        self.assertEqual(self.poll(11), events)


if __name__ == "__main__":
    unittest.main()
