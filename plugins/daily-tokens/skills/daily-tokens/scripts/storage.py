"""Bound the plugin's own local storage without touching Codex session files."""
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from rollout_cache import is_own_cache, safe_directory

DAY = 86400
MAX_AGE = 7 * DAY
REPORT = "latest.html"
CACHE = "rollouts.json"
MARKER = b"<!-- daily-tokens managed snapshot v1 -->\n"
PARTIAL = re.compile(r"\.(?:rollouts|report)-[a-z0-9_]{8}\.tmp")


def storage_dir():
    root = os.getenv("LOCALAPPDATA") if os.name == "nt" else os.getenv("XDG_CACHE_HOME")
    return (Path(root) if root else Path.home() / ".cache") / "daily-tokens"


def temporary_dir():
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    return Path(tempfile.gettempdir()) / ("codex-daily-tokens" + suffix)


def single_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def is_managed_report(path):
    if not single_file(path.lstat()):
        return False
    with path.open("rb") as stream:
        return stream.read(len(MARKER)) == MARKER


def cleanup(folder, *, purge_cache=False, use_cache=True, now=None):
    """Run during refresh. Never recurse into user directories or follow links."""
    now = time.time() if now is None else now
    removed = 0
    try:
        if not safe_directory(folder):
            return 0
        candidates = list(folder.iterdir())
    except OSError:
        return 0

    for path in candidates:
        try:
            info = path.lstat()
            if not single_file(info):
                continue
            age = now - info.st_mtime
            if path.name == CACHE:
                remove = use_cache and (purge_cache or age >= MAX_AGE) and is_own_cache(path)
            elif path.name == REPORT:
                remove = age >= MAX_AGE and is_managed_report(path)
            else:
                remove = age >= DAY and PARTIAL.fullmatch(path.name)
            if remove:
                path.unlink()
                removed += 1
        except OSError:
            continue  # A concurrent scan or a locked file can be retried next time.
    return removed


def save_html(target, html, *, managed=False):
    """Keep one replaceable managed snapshot. Explicit output stays user-owned."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if managed and not safe_directory(target.parent):
        raise PermissionError("自动报告目录不可用")
    if managed and (target.is_symlink() or (target.exists() and not is_managed_report(target))):
        raise FileExistsError("默认位置已有其他文件，请用 --output 指定报告路径")
    temp = tempfile.NamedTemporaryFile(dir=target.parent, prefix=".report-", suffix=".tmp", delete=False)
    try:
        with temp:
            if managed:
                temp.write(MARKER)
            temp.write(html.encode("utf-8"))
        Path(temp.name).replace(target)
    finally:
        Path(temp.name).unlink(missing_ok=True)
