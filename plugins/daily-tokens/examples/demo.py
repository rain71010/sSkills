"""Render a reproducible dashboard from fictional sessions, without accessing Codex data."""
import argparse
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from random import Random

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/daily-tokens/scripts"))
from usage import day_summary, grouped, render


# Each row starts on a Monday. Zero sessions still produce a day in the chart.
SESSIONS = (
    5, 7, 4, 8, 6, 2, 0,
    4, 6, 11, 5, 8, 3, 1,
    6, 8, 5, 7, 4, 2, 0,
    6, 10, 7, 4, 6, 3, 2,
    5, 8, 4, 7, 6, 2, 0,
    5, 8, 12, 6, 9,
)
PROJECTS = ("星图工作台", "山海笔记", "数据清洗", "组件库")
MODELS = ("gpt-5.4", "gpt-5.3-codex", "gpt-5.4-mini")


def demo_data():
    rng = Random(20260612)
    projects = defaultdict(Counter)
    models = defaultdict(Counter)
    days = []
    for offset, count in enumerate(SESSIONS):
        day = date(2026, 5, 4) + timedelta(days=offset)
        groups = defaultdict(lambda: defaultdict(Counter))
        for _ in range(count):
            project = rng.choices(PROJECTS, weights=(45, 25, 20, 10))[0]
            model = rng.choices(MODELS, weights=(50, 35, 15))[0]
            inputs = rng.randint(45_000, 260_000)
            output = inputs * rng.randint(4, 13) // 100
            usage = dict(input=inputs, cached=inputs * rng.randint(55, 94) // 100,
                         output=output, reasoning=output * rng.randint(20, 65) // 100,
                         total=inputs + output)
            groups[project][model].update(usage)
            projects[project].update(usage)
            models[model].update(usage)
        days.append(day_summary(day.isoformat(), groups))
    today = days[-1]["date"]
    return {
        "demo": True, "today": today, "generated": today + "T18:30:00+08:00",
        "sessions": sum(SESSIONS), "days": days, "warnings": [],
        "projects": grouped(projects), "models": grouped(models),
    }


def main():
    parser = argparse.ArgumentParser(description="仅用虚构数据生成每日 Token 用量演示看板")
    parser.add_argument("--output", required=True, type=Path, help="演示 HTML 的保存位置")
    target = parser.parse_args().output.expanduser()
    if target.suffix.lower() != ".html":
        parser.error("请指定 .html 文件")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(demo_data()), encoding="utf-8")
    print(target)


if __name__ == "__main__":
    main()
