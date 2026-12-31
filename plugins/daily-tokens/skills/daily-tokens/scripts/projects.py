"""Resolve Codex's local project names without putting paths or thread IDs in reports."""
import json
import ntpath
import posixpath
import re
import sqlite3
from contextlib import closing
from pathlib import PurePosixPath, PureWindowsPath

NO_PROJECT = "无项目"
UNKNOWN = "未知项目"


def directory(value):
    """Normalize absolute paths from logs, even if the folder no longer exists."""
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("/") and not value.startswith("//"):
        return PurePosixPath(posixpath.normpath(value))
    path = ntpath.normpath(value)
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    else:
        path = path.removeprefix("\\\\?\\")
    path = PureWindowsPath(path)
    return path if path.is_absolute() else None


def read_rows(path, query):
    # mode=ro respects the SQLite WAL. No copies or edits to the user's databases.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute(query).fetchall()


def desktop_projects(home):
    rows = read_rows(home / ".codex-global-state.sqlite", """
        SELECT key, value FROM settings WHERE key IN
        ('local-projects','thread-project-assignments','projectless-thread-ids')
    """)
    settings = {key: json.loads(value) for key, value in rows}
    registry = settings.get("local-projects") or {}
    projects = {key: (item["name"], item.get("rootPaths") or [])
                for key, item in registry.items()}
    links = {tid: value.get("projectId") if isinstance(value, dict) else value
             for tid, value in (settings.get("thread-project-assignments") or {}).items()}
    return projects, links, set(settings.get("projectless-thread-ids") or [])


def server_projects(path):
    projects = {}
    for key, name, root in read_rows(path, """
        SELECT p.id, p.name, r.path FROM projects p
        LEFT JOIN project_roots r ON r.project_id = p.id
        ORDER BY p.id, r.position
    """):
        projects.setdefault(key, (name, []))[1].append(root)
    try:
        links = dict(read_rows(path, "SELECT id, project_id FROM threads WHERE project_id IS NOT NULL"))
    except sqlite3.Error:
        links = {}
    return projects, links, set()


class ProjectIndex:
    def __init__(self, home, issues):
        self.roots = {}
        self.names = {}
        self.links = {}
        self.unassigned = set()
        self.used = {NO_PROJECT, UNKNOWN}
        registry = {}
        sources = [(desktop_projects, home)]
        databases = [p for p in home.glob("state_*.sqlite") if p.stem[6:].isdigit()]
        sources.extend((server_projects, p) for p in sorted(
            databases, key=lambda p: int(p.stem[6:]), reverse=True))
        for load, path in sources:
            try:
                registry, self.links, self.unassigned = load(path)
                if registry or self.unassigned:
                    break
            except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
        else:
            if databases or (home / ".codex-global-state.sqlite").exists():
                issues["无法读取项目列表，按工作目录统计"] += 1

        for key, (name, roots) in registry.items():
            if not isinstance(name, str) or not name.strip():
                continue
            # A directory is occasionally used as the project's display name.
            full_path = directory(name)
            label = self.unique_label((full_path.name or "项目") if full_path else name)
            self.names[key] = label
            for raw in roots if isinstance(roots, list) else []:
                path = directory(raw)
                if path:
                    self.roots.setdefault(path, label)
        self.folders = {}

    def unique_label(self, value):
        label = re.sub(r"[\x00-\x1f]", " ", value).strip()
        base = label = label or "项目"
        suffix = 2
        while label in self.used:
            label = f"{base}（{suffix}）"
            suffix += 1
        self.used.add(label)
        return label

    def resolve(self, thread_id, sessions):
        # Children often have their own working directory but belong to the
        # parent's sidebar project. Follow links before matching folder roots.
        seen = set()
        folder = None
        root_id = sessions[thread_id][1]
        while isinstance(thread_id, str) and thread_id not in seen:
            seen.add(thread_id)
            if thread_id in self.unassigned:
                return NO_PROJECT
            parent, _, cwd, project_id = sessions.get(thread_id, (None, None, None, None))
            key = self.links.get(thread_id) or project_id
            if isinstance(key, str) and key in self.names:
                return self.names[key]
            folder = directory(cwd) or folder
            thread_id = parent if isinstance(parent, str) and parent not in seen else root_id
        if not folder or not folder.name:
            return UNKNOWN
        for path in (folder, *folder.parents):
            if path in self.roots:
                return self.roots[path]
        if folder not in self.folders:
            self.folders[folder] = self.unique_label(folder.name)
        return self.folders[folder]
