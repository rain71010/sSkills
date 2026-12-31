"""Optional per-rollout cache. Never persist headers, thread IDs or file names."""
import hashlib
import json
import os
import stat
import tempfile
import time
from collections import Counter
from contextlib import suppress
from itertools import chain
from pathlib import Path

# Bump when parsing rules or cached fields change.
VERSION = 1
MAX_CACHE_BYTES = 8 * 1024 * 1024
OWNER = "daily-tokens/rollouts-v1"


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode("ascii")


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def document(entries):
    return encode({"owner": OWNER, "entries": entries, "digest": digest(entries)})


def safe_directory(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def is_own_cache(path: Path) -> bool:
    """Only recognize regular, unlinked files bearing our exact writer's marker."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not safe_directory(path.parent)):
            return False
        prefix = encode({"owner": OWNER})[:-1] + b","
        with path.open("rb") as stream:
            return stream.read(len(prefix)) == prefix
    except OSError:
        return False


def writable_target(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return is_own_cache(path)


def stamp(path):
    try:
        info = path.stat()
    except OSError:
        return None  # An open file can be moved to the archive during a scan.
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


class RolloutCache:
    def __init__(self, cache_file: Path | None, home: Path):
        self.path = cache_file
        self.hits = self.misses = 0
        self.previous = {}
        self.current = {}
        self.remaining = MAX_CACHE_BYTES - len(document({}))
        self.rebuild = False
        if self.path is None:
            return
        self.scope = digest([VERSION, os.path.normcase(os.path.abspath(home)),
                             os.getenv("TZ"), time.tzname, time.timezone, time.altzone])
        try:
            if not is_own_cache(self.path):
                return
            self.rebuild = True
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_CACHE_BYTES + 1)
            if len(raw) > MAX_CACHE_BYTES:
                return
            data = json.loads(raw)
            entries = data["entries"]
            if isinstance(entries, dict) and data["digest"] == digest(entries):
                self.previous = entries
                self.rebuild = False
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            pass  # Missing, unreadable or damaged cache: rebuild from the logs.

    def remember(self, key, path, before, rows):
        # Scans are newest first. Count the exact JSON bytes, including the
        # separating comma, but never limit the usage returned to the caller.
        size = len(encode({key: rows})) - 2 + bool(self.current)
        if size <= self.remaining:
            self.current[key] = (path, before, rows)
            self.remaining -= size

    def read(self, path, opener, parse):
        fallback = path.name.removesuffix(".zst")
        with opener(path, "rb") as stream:
            before = stamp(path) if self.path is not None else None
            if before is None:
                self.misses += 1
                return parse(stream, fallback)

            first = stream.readline()
            if not first:
                self.misses += 1
                return parse(stream, fallback)
            key = digest([self.scope, os.path.normcase(os.path.abspath(path)), before,
                          hashlib.sha256(first).hexdigest()])
            # Re-read the header for current project assignment and deduplication.
            header = parse((first,), fallback)[:2]
            if key in self.previous and before == stamp(path):
                rows = self.previous[key]
                try:
                    usage = {(day, model): Counter(values) for day, model, values in rows}
                except (TypeError, ValueError):
                    pass
                else:
                    self.remember(key, path, before, rows)
                    self.hits += 1
                    return header + (usage, 0)

            self.misses += 1
            result = parse(chain((first,), stream), fallback)
            # Skip partial files, live writes and metadata inferred after line 1.
            if not result[3] and result[:2] == header and before == stamp(path):
                rows = [[day, model, dict(values)] for (day, model), values in result[2].items()]
                self.remember(key, path, before, rows)
            return result

    def save(self):
        # Only save files seen this scan. Renames and deletions cannot accumulate.
        if self.path is None:
            return
        entries = {key: rows for key, (path, before, rows) in self.current.items()
                   if stamp(path) == before}
        if not self.rebuild and entries == self.previous:
            return
        blob = document(entries)
        if len(blob) > MAX_CACHE_BYTES:
            return
        temporary = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not safe_directory(self.path.parent) or not writable_target(self.path):
                return
            with tempfile.NamedTemporaryFile("wb", dir=self.path.parent, prefix=".rollouts-",
                                             suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(blob)
            if writable_target(self.path):
                temporary.replace(self.path)
                self.previous = entries
                self.rebuild = False
        except OSError:
            pass  # A read-only cache directory must not prevent report generation.
        finally:
            if temporary:
                with suppress(OSError):
                    temporary.unlink()
