"""Resolve short, local display labels from Codex metadata, never from chat text."""
from __future__ import annotations

import json
import ntpath
import posixpath
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath


@dataclass(frozen=True, slots=True)
class Label:
    project: str
    title: str
    agent: str


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", value).split())[:160]


def _folder(value: object) -> PurePath | None:
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("/") and not value.startswith("//"):
        return PurePosixPath(posixpath.normpath(value))
    path = ntpath.normpath(value)
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    directory = PureWindowsPath(path.removeprefix("\\\\?\\"))
    return directory if directory.is_absolute() else None


def _open(path: Path) -> sqlite3.Connection:
    # Keep WAL visibility, use no long-lived locks, and never create missing databases.
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)


class Labels:
    def __init__(self, home: Path):
        self.home = Path(home)
        self._clear()

    def _clear(self):
        """Drop only our in-memory labels. No index or settings file is modified."""
        self._active: set[str] = set()
        self._index_stamp = None
        self._titles: dict[str, str] = {}
        self._projects: dict[str, str] = {}
        self._roots: dict[PurePath, str] = {}
        self._has_desktop = False
        self._assignments: dict[str, str] = {}
        self._unassigned: set[str] = set()
        self._next_settings = self._next_state = 0.0
        self._state: dict[str, dict] = {}
        self._looked_up: set[str] = set()

    def _refresh_index(self, roots: set[str]):
        # A blank entry also caches a miss, so an untitled session doesn't
        # trigger a complete rescan on each poll. Forget expired roots first.
        self._titles = {tid: name for tid, name in self._titles.items() if tid in roots}
        path = self.home / "session_index.jsonl"
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if self._index_stamp == stamp and roots == self._titles.keys():
                return
            titles = dict.fromkeys(roots, "")
            with path.open("rb") as stream:
                for line in stream:
                    try:
                        entry = json.loads(line)
                    except (ValueError, RecursionError):
                        continue  # Includes partially appended records.
                    tid = entry.get("id") if isinstance(entry, dict) else None
                    if isinstance(tid, str) and tid in roots:
                        titles[tid] = _text(entry.get("thread_name"))
            self._titles = titles
            self._index_stamp = stamp
        except OSError:
            pass  # Keep previously resolved titles across transient file locks.

    def _refresh_projects(self, active: set[str]):
        path = self.home / ".codex-global-state.sqlite"
        try:
            with closing(_open(path)) as db:
                settings = {key: json.loads(raw) for key, raw in db.execute(
                    "SELECT key, value FROM settings WHERE key IN "
                    "('local-projects','thread-project-assignments','projectless-thread-ids')")}
            registry = settings.get("local-projects") or {}
            assignments = settings.get("thread-project-assignments") or {}
            unassigned = settings.get("projectless-thread-ids") or []
            names, roots, links = {}, {}, {}
            for key, project in registry.items():
                if not isinstance(project, dict):
                    continue
                name = _text(project.get("name"))
                directory = _folder(name)
                if not name:
                    continue
                names[key] = (directory.name or "项目") if directory else name
                for raw in project.get("rootPaths") or ():
                    root = _folder(raw)
                    if root:
                        roots.setdefault(root, names[key])
            for tid in active:
                value = assignments.get(tid)
                key = value.get("projectId") if isinstance(value, dict) else value
                if isinstance(key, str):
                    links[tid] = key
            self._unassigned = active.intersection(unassigned)
            self._projects, self._roots, self._assignments = names, roots, links
            self._has_desktop = bool(names or links or unassigned)
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            pass

    def _refresh_state(self, ids: set[str], now: float):
        """Optional fallback for installations with no Desktop session index."""
        self._state = {k: v for k, v in self._state.items() if k in ids}
        self._looked_up.intersection_update(ids)
        if now >= self._next_state:
            self._looked_up.clear()
            self._next_state = now + 15
        missing = ids - self._looked_up
        if not missing:
            return
        self._looked_up.update(missing)
        try:
            databases = [p for p in self.home.glob("state_*.sqlite") if p.stem[6:].isdigit()]
            if not databases:
                return
            path = max(databases, key=lambda p: int(p.stem[6:]))
            with closing(_open(path)) as db:
                db.row_factory = sqlite3.Row
                columns = {row["name"] for row in db.execute("PRAGMA table_info(threads)")}
                fields = ["id", "name", "title", "project_id", "cwd", "agent_nickname"]
                select = ",".join(f for f in fields if f in columns)
                placeholders = ",".join("?" for _ in missing)
                for row in db.execute(
                        f"SELECT {select} FROM threads WHERE id IN ({placeholders})", tuple(missing)):
                    self._state[row["id"]] = dict(row)
                if not self._has_desktop:
                    names, roots = {}, {}
                    for key, name in db.execute("SELECT id, name FROM projects"):
                        if label := _text(name):
                            folder = _folder(label)
                            names[key] = (folder.name or "项目") if folder else label
                    self._projects = names
                    for key, path in db.execute("SELECT project_id, path FROM project_roots"):
                        root = _folder(path)
                        if root and key in names:
                            roots.setdefault(root, names[key])
                    self._roots = roots
        except (OSError, ValueError, sqlite3.Error, IndexError):
            pass

    @staticmethod
    def _chain(thread: str, meta: dict) -> list[str]:
        # Older subagents may only have a root ID, or their parent may be idle.
        chain = []
        root = getattr(meta.get(thread), "root", None)
        while isinstance(thread, str) and thread and thread not in chain:
            chain.append(thread)
            thread = getattr(meta.get(thread), "parent", None)
        if isinstance(root, str) and root and root not in chain:
            chain.append(root)
        return chain or [""]

    def _project(self, chain: list[str], meta: dict) -> str:
        folder = None
        for tid in chain:
            if tid in self._unassigned:
                return "无项目"
            record = meta.get(tid)
            state = self._state.get(tid, {})
            for key in (self._assignments.get(tid), getattr(record, "project_id", None),
                        state.get("project_id")):
                if isinstance(key, str) and key in self._projects:
                    return self._projects[key]
            folder = _folder(getattr(record, "cwd", None) or state.get("cwd")) or folder
        if folder:
            for directory in (folder, *folder.parents):
                if directory in self._roots:
                    return self._roots[directory]
            return _text(folder.name) or "未知项目"
        return "未知项目"

    def resolve(self, threads: set[str], meta: dict) -> dict[str, Label]:
        if not threads:
            if self._active:
                self._clear()
            return {}
        now = time.monotonic()
        chains = {thread: self._chain(thread, meta) for thread in threads}
        roots = {chain[-1] for chain in chains.values()}
        active = {tid for chain in chains.values() for tid in chain}
        self._refresh_index(roots)
        if active != self._active:
            self._assignments = {k: v for k, v in self._assignments.items() if k in active}
            self._unassigned.intersection_update(active)
        if now >= self._next_settings or not active.issubset(self._active):
            self._refresh_projects(active)
            self._next_settings = now + 15
        self._active = active
        self._refresh_state({tid for tid in roots if not self._titles.get(tid)
                             or tid not in meta or not self._has_desktop}, now)
        labels = {}
        for thread, chain in chains.items():
            root = chain[-1]
            state = self._state.get(root, {})
            title = (self._titles.get(root) or _text(state.get("name")) or
                     _text(state.get("title")) or f"会话 {root[-6:]}")
            nick = (_text(getattr(meta.get(thread), "nickname", None)) or
                    _text(self._state.get(thread, {}).get("agent_nickname")))
            agent = nick or (f"子代理 {thread[-6:]}" if root != thread else "")
            labels[thread] = Label(self._project(chain, meta), title, agent)
        return labels
