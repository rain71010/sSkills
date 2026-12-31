"""Print a read-only, single-window Codex usage snapshot without Qt."""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from labels import Labels
from meter import Meter
from rates import group_sources, summarize


# Names are user-editable and may themselves contain full paths or thread IDs.
_PRIVATE = re.compile(
    r"(?i)(?:[a-z]:[\\/]|\\\\|(?<![\w:/])/(?!/)|"
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{32})"
)


def _name(text):
    return "[已隐藏]" if _PRIVATE.search(text) else text


def _counts(total, cached, output, seconds):
    return {
        "tokens_per_second": round(total / seconds, 4),
        "total_tokens": total,
        "new_input_tokens": total - cached - output,
        "cached_input_tokens": cached,
        "output_tokens": output,
    }


def _source(row, by, seconds):
    result = _counts(row.amount, row.cached, row.output, seconds)
    result.update(sessions=row.sessions, models=row.models, last_seen_seconds_ago=row.age)
    if by in ("model", "session"):
        result["model"] = _name(row.model)
    if by in ("project", "session"):
        result["project"] = _name(row.project)
    if by == "session":
        # Labels uses short ID suffixes as a local UI fallback. Omit those here.
        result["title"] = ("未命名会话" if re.fullmatch(r"会话 \S{1,6}", row.title)
                           else _name(row.title))
        result["agent"] = ("子代理" if re.fullmatch(r"子代理 \S{1,6}", row.agent)
                           else _name(row.agent))
    return result


def snapshot(home, *, seconds=60, include_cache=True, by="model", limit=10, now=None):
    """Return all totals and at most limit source rows, covering (now-seconds, now]."""
    now = time.time() if now is None else now
    events, meta, warning = Meter(home).poll(now)
    labels = {}
    if by != "model":
        active = {e.thread for e in events if now - seconds < e.at <= now}
        try:
            labels = Labels(home).resolve(active, meta)
        except (OSError, ValueError, TypeError, RecursionError):
            warning = " · ".join(filter(None, (warning, "暂时无法解析来源名称")))

    view = summarize(events, labels, now, seconds, include_cache)
    rows = group_sources(view.rows, by)
    return {
        "as_of": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
        "seconds": seconds,
        "by": by,
        "include_cache": include_cache,
        **_counts(view.total, view.cached, view.output, seconds),
        "warning": warning,
        "source_count": len(rows),
        "sources": [_source(row, by, seconds) for row in rows[:limit]],
    }


def main():
    parser = argparse.ArgumentParser(description="本机 Codex Token 用量快照（JSON）")
    parser.add_argument("--seconds", type=int, choices=(10, 30, 60), default=60,
                        help="移动平均窗口，默认 60 秒")
    parser.add_argument("--exclude-cache", action="store_true", help="扣除缓存输入")
    parser.add_argument("--by", choices=("model", "project", "session"), default="model",
                        help="按模型、项目或会话和模型统计，默认仅按模型")
    parser.add_argument("--limit", type=int, default=10, help="最多列出多少项来源，默认 10")
    parser.add_argument("--home", type=Path,
                        default=os.getenv("CODEX_HOME") or Path.home() / ".codex",
                        help="指定本地 Codex 数据目录")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit 必须是正整数")
    result = snapshot(args.home.expanduser(), seconds=args.seconds, by=args.by,
                      include_cache=not args.exclude_cache, limit=args.limit)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
