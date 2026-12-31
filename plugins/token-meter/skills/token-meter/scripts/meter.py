"""Read local Codex usage events, leaving the files unlocked between polls."""
from __future__ import annotations

import io
import json
import os
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

try:
    from compression import zstd  # Python 3.14+
except ImportError:
    try:
        import zstandard as zstd
    except ImportError:
        zstd = None


@dataclass(frozen=True, slots=True)
class Event:
    at: float
    thread: str
    model: str
    total: int
    cached: int
    output: int


@dataclass(frozen=True, slots=True)
class Meta:
    parent: str | None = None
    root: str | None = None
    cwd: str | None = None
    project_id: str | None = None
    nickname: str | None = None


class _Counts(NamedTuple):
    total: int = 0
    cached: int = 0
    output: int = 0

    def __add__(self, other):
        return _Counts(*(x + y for x, y in zip(self, other)))

    def __sub__(self, other):
        return _Counts(*(max(0, x - y) for x, y in zip(self, other)))


def _counts(data):
    if not isinstance(data, dict):
        return None
    inputs, output = data.get("input_tokens", 0), data.get("output_tokens", 0)
    cached = data.get("cached_input_tokens", 0)
    total = data.get("total_tokens", inputs + output)
    if any(type(x) is not int or x < 0 for x in (inputs, output, cached, total)):
        raise ValueError("invalid counter")
    return _Counts(total, cached, output) if total else None


def _time(text):
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))  # Python 3.10
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _string(value):
    return (value.strip() or None) if isinstance(value, str) else None


def _metadata(payload):
    return Meta(*(_string(payload.get(name)) for name in (
        "parent_thread_id", "session_id", "cwd", "project_id", "agent_nickname"
    )))


_RELEVANT = re.compile(rb'"(?:session_meta|turn_context|token_usage_record|token_count)"')
_READ_ERRORS = (OSError, EOFError) + ((zstd.ZstdError,) if zstd else ())
_FORMAT_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError)
_BLOCK = 1024 * 1024
_WINDOW = 120
_RESCAN = 5
_WATCH = 30 * 60
_HISTORY = 10 * 60
_MAX_IDS = 2048
_MAX_PENDING = 256


def _open(path):
    if not path.endswith(".zst"):
        return open(path, "rb")
    if zstd is None:
        raise OSError("No Zstandard support")
    # The optional zstandard module's reader has no readline implementation.
    return io.BufferedReader(zstd.open(path, "rb"))


class _Rollout:
    def __init__(self, path):
        self.thread = os.path.basename(path).removesuffix(".zst").removesuffix(".jsonl")
        self.meta = Meta()
        self.model = None
        self.start = self.ordinal = self.offset = 0
        self.fork_time = None
        self.signature = None
        self.previous = _Counts()
        self.carried = _Counts()
        self.pending = deque()
        self.seen = OrderedDict()
        self.cleaned = None
        self.events = []
        self.bad_until = 0

    def _fold_oldest(self):
        # Keep totals for late cumulative snapshots without retaining every row.
        _, counts = self.pending.popleft()
        self.carried += counts

    def trim(self, now):
        # Allow one window of clock skew without keeping arbitrary future events.
        self.events = [e for e in self.events if now - _WINDOW < e.at <= now + _WINDOW]
        if self.cleaned is not None and 0 <= now - self.cleaned < _RESCAN:
            return
        self.cleaned = now
        expiry = now - _HISTORY
        self.seen = OrderedDict((key, at) for key, at in self.seen.items() if at > expiry)
        while self.pending and self.pending[0][0] <= expiry:
            self._fold_oldest()

    def _consume(self, record, cutoff):
        payload = record.get("payload") or {}
        kind = record.get("type")
        if self.ordinal == 0 and kind == "session_meta":
            self.thread = _string(payload.get("id")) or self.thread
            self.meta = _metadata(payload)
            self.model = _string(payload.get("model"))
            self.start = int(payload.get("subagent_history_start_ordinal") or 0)
            if not self.start and payload.get("forked_from_id") and payload.get("timestamp"):
                self.fork_time = _time(payload["timestamp"])
            return
        if kind == "event_msg":
            kind = payload.get("type")
        if kind not in ("turn_context", "token_usage_record", "token_count"):
            return
        inherited = self.ordinal < self.start or (
            self.fork_time is not None and _time(record["timestamp"]) < self.fork_time
        )
        model = _string(payload.get("model")) or self.model or "未知模型"
        if kind == "turn_context":
            if not inherited:
                self.model = model
                if not self.meta.cwd:
                    self.meta = replace(self.meta, cwd=_string(payload.get("cwd")))
            return

        at = _time(record["timestamp"])
        if kind == "token_usage_record":
            response = _string(payload.get("response_id"))
            if inherited or response in self.seen:
                return
            delta = _counts(payload.get("usage"))
            if not delta:
                return
            stamp = min(at, cutoff + _WINDOW)
            if response:
                # An ID replayed with a new timestamp after eviction may count
                # again. Never keep an entire long-running thread's ID history.
                if len(self.seen) == _MAX_IDS:
                    self.seen.popitem(last=False)
                self.seen[response] = stamp
            if len(self.pending) == _MAX_PENDING:
                self._fold_oldest()
            self.pending.append((stamp, delta))
        else:
            # Cumulative snapshots often follow explicit responses seconds later.
            # Only the portion not covered by those responses is new usage.
            info = payload.get("info") or {}
            current = _counts(info.get("total_token_usage"))
            last = _counts(info.get("last_token_usage"))
            if current is None:
                if not last:
                    return
                current = self.previous + last
            if inherited:
                self.previous = current
                return
            if current.total == self.previous.total:
                return
            reset = current.total < self.previous.total
            change = (last or current) if reset else current - self.previous
            self.previous = current
            if reset:
                self.carried = _Counts()
            delta = change - self.carried
            self.carried = self.carried - change
            if not self.carried.total:
                self.carried = _Counts()
            while self.pending and delta.total:
                # A snapshot may cover a prefix of the outstanding responses,
                # or omit an earlier compaction that has an explicit record.
                _, response = self.pending.popleft()
                if response.total > delta.total:
                    self.pending.clear()
                delta -= response
            model = _string(info.get("model")) or model
        if at > cutoff and delta.total:
            self.events.append(Event(at, self.thread, model, *delta))

    def read(self, path, signature, cutoff):
        with _open(path) as stream:
            if self.offset:
                stream.seek(self.offset)
            while True:
                # Large embedded tool results need neither decoding nor buffering.
                raw = part = stream.readline(_BLOCK)
                length = len(raw)
                while part and not part.endswith(b"\n"):
                    part = stream.readline(_BLOCK)
                    length += len(part)
                if not part:
                    break  # wait for a complete line before advancing the cursor
                if length == len(raw) and _RELEVANT.search(raw, 0, 512):
                    try:
                        self._consume(json.loads(raw), cutoff)
                    except _FORMAT_ERRORS:
                        self.bad_until = cutoff + _WINDOW + 10
                self.ordinal += 1
                self.offset += length
        self.signature = signature


def _scan(folder, issues):
    """Windows directory entries can be stale until a long-lived writer closes."""
    try:
        with os.scandir(folder) as items:
            for item in items:
                if item.is_dir(follow_symlinks=False):
                    yield from _scan(item.path, issues)
                elif item.name.endswith((".jsonl", ".jsonl.zst")) and item.is_file(follow_symlinks=False):
                    try:
                        if os.name == "nt" and item.name.endswith(".jsonl"):
                            stat = os.stat(item.path)
                        else:
                            stat = item.stat()
                    except OSError:
                        continue  # rotated between enumeration and stat
                    yield item.path, item.name, (stat.st_mtime_ns, stat.st_size)
    except OSError:
        issues.add("部分日志目录不可读")


def _parents(meta, previous, home, missing):
    """Resolve only active ancestors. Never retain a path index of all history."""
    todo = list(meta.values())
    while todo:
        wanted = {key for child in todo for key in (child.parent, child.root)
                  if key and key not in meta and key not in missing}
        todo = []
        for key in wanted.intersection(previous):
            meta[key] = previous[key]
            todo.append(previous[key])
            wanted.remove(key)
        for folder in (home / "sessions", home / "archived_sessions"):
            if not wanted:
                break
            for path, filename, _ in _scan(folder, set()):
                key = filename.removesuffix(".zst").removesuffix(".jsonl")[-36:]
                if key not in wanted:
                    continue
                try:
                    with _open(path) as stream:
                        record = json.loads(stream.readline(_BLOCK))
                    if record.get("type") == "session_meta" and record["payload"]["id"] == key:
                        meta[key] = _metadata(record["payload"])
                        todo.append(meta[key])
                        wanted.remove(key)
                        if not wanted:
                            break
                except _READ_ERRORS + _FORMAT_ERRORS:
                    pass  # optional; fall back to the child's own working directory
        missing.update(wanted)


class Meter:
    """Call poll from a single worker. A 120s history supports a 60s rolling plot."""
    def __init__(self, home: Path):
        self.home = Path(home)
        self._logs = {}
        self._meta = {}
        self._missing = set()
        self._watch = set()
        self._last_scan = None
        self._days = {}

    def _inventory(self, now, issues):
        """Poll recent files directly and rediscover older rollouts periodically."""
        root = self.home / "sessions"
        # New rollouts normally appear under today's local or UTC date.
        days = {}
        for zone in (None, timezone.utc):
            folder = root / datetime.fromtimestamp(now, zone).strftime("%Y/%m/%d")
            try:
                days[folder] = folder.stat().st_mtime_ns
            except OSError:
                continue
        files = {}
        if self._last_scan is None or not 0 <= now - self._last_scan < _RESCAN:
            self._last_scan = now
            self._missing.clear()
            self._watch.clear()
            folders = (root, self.home / "archived_sessions")
        else:
            folders = [p for p, stamp in days.items() if self._days.get(p) != stamp]
            for path in self._watch:
                try:
                    stat = os.stat(path)
                    files[path] = (stat.st_mtime_ns, stat.st_size)
                except FileNotFoundError:
                    self._last_scan = None  # retry after rotation
                except OSError:
                    issues.add("部分日志暂时不可读")
        self._days = days
        for folder in folders:
            if not folder.is_dir():
                continue
            for path, filename, signature in _scan(folder, issues):
                age = now - signature[0] / 1e9
                if age <= _WINDOW or (filename.endswith(".jsonl") and age <= _WATCH):
                    self._watch.add(path)
                    files[path] = signature
        return files

    def poll(self, now: float | None = None) -> tuple[list[Event], dict[str, Meta], str]:
        now = time.time() if now is None else now
        cutoff = now - _WINDOW
        issues = set()
        if not (self.home / "sessions").is_dir():
            issues.add("未找到会话目录")
        logs, active = {}, {}
        for path, signature in self._inventory(now, issues).items():
            if signature[0] / 1e9 < cutoff:
                continue
            if zstd is None and path.endswith(".zst"):
                issues.add("压缩日志需 Python 3.14 或 zstandard")
                continue
            reader = self._logs.get(path)
            if reader is None or reader.signature != signature:
                # Rebuild on truncation, replacement or compression.
                if (reader is None or not reader.signature or path.endswith(".zst")
                        or signature[1] <= reader.signature[1]):
                    reader = _Rollout(path)
                try:
                    reader.read(path, signature, cutoff)
                except _READ_ERRORS:
                    issues.add("部分日志暂时不可读")
            logs[path] = reader
            if reader.bad_until > now:
                issues.add("部分用量记录异常")
            reader.trim(now)
            # Rotation can temporarily leave two files for the same thread.
            if reader.thread not in active or signature > active[reader.thread][0]:
                active[reader.thread] = (signature, reader)
        self._logs = logs
        events, meta = [], {}
        for _, reader in active.values():
            events.extend(e for e in reader.events if e.at <= now)
            meta[reader.thread] = reader.meta
        _parents(meta, self._meta, self.home, self._missing)
        self._meta = meta
        return sorted(events, key=lambda e: e.at), meta.copy(), " · ".join(sorted(issues))
