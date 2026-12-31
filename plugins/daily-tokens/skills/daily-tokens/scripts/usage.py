"""Build a local, self-contained Codex usage report. No network or dependencies."""
import argparse
import json
import os
import re
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from projects import ProjectIndex
from rollout_cache import RolloutCache
from storage import CACHE, REPORT, cleanup, save_html, storage_dir, temporary_dir

try:
    from compression import zstd  # Python 3.14+
except ImportError:
    zstd = None

READ_ERRORS = (OSError, EOFError) + ((zstd.ZstdError,) if zstd else ())
FIELDS = {"input": "input_tokens", "cached": "cached_input_tokens",
          "output": "output_tokens", "reasoning": "reasoning_output_tokens",
          "total": "total_tokens"}
EVENTS = re.compile(rb'"(?:turn_context|token_usage_record|token_count|compacted)"')
UNKNOWN = "未知模型"


def model_name(value):
    # Only labels are needed. Never serialize an arbitrary context object.
    if isinstance(value, str) and re.fullmatch(r"[\w][\w .:/+@-]{0,127}", value.strip()):
        return value.strip()
    return None


def counts(value):
    if not isinstance(value, dict):
        return None
    result = Counter()
    for key, field in FIELDS.items():
        number = value.get(field, 0)
        if type(number) is not int or number < 0:
            raise ValueError("invalid counter")
        result[key] = number
    if "total_tokens" not in value:
        result["total"] = result["input"] + result["output"]
    return result if result["total"] else None


def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def read_rollout(stream, fallback_id):
    """Count response usage, falling back to snapshot deltas on older logs."""
    identity = fallback_id
    start = 0
    fork_time = None
    previous = Counter()
    pending = Counter()
    compaction = None
    latest = None
    seen_responses = set()
    context_model = None
    session_model = None
    parent = root = cwd = project_id = None
    usage = defaultdict(Counter)
    invalid = 0
    for ordinal, raw in enumerate(stream):
        # Most of the bytes in a rollout are large, unrelated tool results.
        if ordinal and not EVENTS.search(raw, 0, 512):
            continue
        try:
            record = json.loads(raw)
            payload = record.get("payload") or {}
            kind = record.get("type")
            if ordinal == 0 and kind == "session_meta":
                # A subagent shares session_id with its parent, but has its own id.
                if isinstance(payload.get("id"), str) and payload["id"]:
                    identity = payload["id"]
                parent = payload.get("parent_thread_id")
                root = payload.get("session_id")
                cwd = payload.get("cwd")
                if isinstance(payload.get("project_id"), str):
                    project_id = payload["project_id"]
                session_model = model_name(payload.get("model"))
                start = int(payload.get("subagent_history_start_ordinal") or 0)
                if not start and payload.get("forked_from_id") and payload.get("timestamp"):
                    fork_time = timestamp(payload["timestamp"])
                continue
            if kind == "compacted":
                compaction = latest
                continue
            if kind == "turn_context":
                if ordinal >= start and not (fork_time and timestamp(record["timestamp"]) < fork_time):
                    context_model = model_name(payload.get("model"))
                    cwd = cwd or payload.get("cwd")
                continue
            if kind == "event_msg":
                kind = payload.get("type")
            if kind not in ("token_usage_record", "token_count"):
                continue
            at = timestamp(record["timestamp"])
            inherited = ordinal < start or (fork_time and at < fork_time)
            model = model_name(payload.get("model")) or context_model or session_model or UNKNOWN
            if kind == "token_usage_record":
                if inherited:
                    continue
                response = payload.get("response_id")
                if response and response in seen_responses:
                    continue
                delta = counts(payload.get("usage"))
                if not delta:
                    continue
                if response:
                    seen_responses.add(response)
                usage[at.astimezone().date().isoformat(), model].update(delta)
                pending.update(delta)
                latest = delta
                continue
            info = payload.get("info")
            if not info:
                continue
            current = counts(info.get("total_token_usage"))
            last = counts(info.get("last_token_usage"))
            if current is None:
                if not last:
                    continue
                current = previous + last

            # Replayed history sets the baseline. Equal snapshots add nothing.
            if inherited:
                previous = current
                continue
            if current["total"] == previous["total"]:
                # A compaction response can be omitted from the snapshot. It
                # should not cancel out a subsequent snapshot-only increment.
                if compaction:
                    pending -= compaction
                    compaction = latest = None
                continue
            if current["total"] < previous["total"]:
                delta = last or current
            else:
                delta = current - previous
            previous = current
            # A snapshot can repeat a response already counted, and can omit a
            # compaction response. Keep the explicit records in both cases.
            missing = delta - pending
            pending.clear()
            compaction = latest = None
            if missing["total"] > 0:
                model = model_name(info.get("model")) or model
                usage[at.astimezone().date().isoformat(), model].update(missing)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            invalid += 1
    return identity, (parent, root, cwd, project_id), usage, invalid


def fields(counter):
    return {key: counter[key] for key in FIELDS}


def grouped(groups):
    return {name: fields(values) for name, values in sorted(groups.items())}


def day_summary(day, projects):
    by_model = defaultdict(Counter)
    by_project = {}
    total = Counter()
    for project, models in sorted(projects.items()):
        subtotal = Counter()
        for model, values in models.items():
            by_model[model].update(values)
            subtotal.update(values)
        by_project[project] = {**fields(subtotal), "models": grouped(models)}
        total.update(subtotal)
    return {"date": day, **fields(total), "models": grouped(by_model), "projects": by_project}


def collect(home, cache_file=None):
    files = []
    issues = Counter()
    for folder in ("sessions", "archived_sessions"):
        for path in (home / folder).rglob("*.jsonl*"):
            if path.name.endswith((".jsonl", ".jsonl.zst")) and path.is_file():
                try:
                    files.append((path.stat().st_mtime_ns, path))
                except OSError:
                    issues["无法读取的文件"] += 1

    index = ProjectIndex(home, issues)
    cache = RolloutCache(cache_file, home)
    sessions = {}
    by_thread = {}
    for _, path in sorted(files, reverse=True):
        compressed = path.suffix == ".zst"
        if compressed and zstd is None:
            issues["压缩日志需用 Python 3.14 或更高版本读取，已跳过的文件"] += 1
            continue
        try:
            opener = zstd.open if compressed else open
            identity, meta, usage, invalid = cache.read(path, opener, read_rollout)
        except READ_ERRORS:
            issues["无法读取的文件"] += 1
            continue
        sessions.setdefault(identity, meta)
        if usage:
            by_thread.setdefault(identity, usage)
        if invalid:
            issues["格式异常或未写完的记录"] += invalid

    cache.save()
    # Resolve after reading all headers so parentage is independent of file order.
    projects = defaultdict(Counter, {label: Counter() for label in index.names.values()})
    models = defaultdict(Counter)
    breakdown = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    for identity, usage in sorted(by_thread.items()):
        project = index.resolve(identity, sessions)
        for (day, model), values in usage.items():
            projects[project].update(values)
            models[model].update(values)
            breakdown[day][project][model].update(values)

    now = datetime.now().astimezone()
    return {
        "today": now.date().isoformat(),
        "generated": now.isoformat(timespec="seconds"),
        "sessions": len(by_thread),
        "models": grouped(models),
        "projects": grouped(projects),
        "days": [day_summary(day, groups) for day, groups in sorted(breakdown.items())],
        "warnings": [f"{label} {n}" for label, n in issues.items()],
    }


def render(data):
    template = Path(__file__).resolve().parents[1] / "assets" / "dashboard.html"
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return template.read_text(encoding="utf-8").replace("__USAGE_DATA__", payload)


def main():
    parser = argparse.ArgumentParser(description="Codex 每日 Token 用量")
    parser.add_argument("--home", type=Path, default=os.getenv("CODEX_HOME") or Path.home() / ".codex")
    parser.add_argument("--output", type=Path, help="HTML 保存位置，默认更新本机的自动报告")
    parser.add_argument("--open", action="store_true", help="生成后在默认浏览器打开")
    parser.add_argument("--no-cache", action="store_true", help="重新扫描所有日志，不读写缓存")
    parser.add_argument("--clean", action="store_true", help="清空插件缓存，清理过期的自动报告后退出")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="打印全部每日汇总")
    output.add_argument("--summary", action="store_true", help="只打印项目、模型历史汇总")
    args = parser.parse_args()
    folder = storage_dir()
    if args.output and not args.clean and args.output.suffix.lower() not in (".html", ".htm"):
        parser.error("输出文件需使用 .html 或 .htm 扩展名")
    removed = cleanup(folder, purge_cache=args.clean, use_cache=args.clean or not args.no_cache)
    try:
        fallback = temporary_dir()
    except OSError:
        fallback = None
    if fallback and fallback != folder:
        removed += cleanup(fallback, use_cache=False)
    if args.clean:
        print("已清理文件数", removed)
        return
    data = collect(args.home.expanduser(), None if args.no_cache else folder / CACHE)
    target = (args.output or folder / REPORT).expanduser().absolute()
    html = render(data)
    try:
        save_html(target, html, managed=not args.output)
    except (PermissionError, FileExistsError):
        if args.output or not fallback:
            raise
        # A sandbox may allow only the user-specific temporary directory.
        target = fallback / REPORT
        save_html(target, html, managed=True)
    if args.json or args.summary:
        if args.summary:
            days = data.pop("days")
            data["firstDate"] = days[0]["date"] if days else None
        print(json.dumps({"report": str(target), **data}))
    else:
        print(target)
        for warning in data["warnings"]:
            print(warning)
    if args.open:
        webbrowser.open(target.as_uri())


if __name__ == "__main__":
    main()
