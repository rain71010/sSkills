"""Turn timestamped Codex usage records into a rolling, per-source view."""
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    thread: str
    model: str
    project: str
    title: str
    agent: str
    amount: int
    cached: int
    output: int
    age: int
    sessions: int = 1
    models: int = 1


def group_sources(rows, group):
    """Summarize the per-thread, per-model rows without double-counting threads."""
    if group == 'session':
        return list(rows)
    if group not in ('project', 'model'):
        raise ValueError('Unknown grouping')
    groups = defaultdict(list)
    for row in rows:
        groups[getattr(row, group)].append(row)
    result = []
    for name, items in groups.items():
        models = {r.model for r in items}
        result.append(Source(
            thread='', model=next(iter(models)) if len(models) == 1 else '',
            project=name if group == 'project' else '', title='', agent='',
            amount=sum(r.amount for r in items), cached=sum(r.cached for r in items),
            output=sum(r.output for r in items), age=min(r.age for r in items),
            sessions=len({r.thread for r in items}), models=len(models)))
    return sorted(result, key=lambda r: (-r.amount, r.project, r.model))


@dataclass(frozen=True)
class View:
    seconds: int
    include_cache: bool
    total: int
    cached: int
    output: int
    rows: list[Source]
    history: list[float]

    @property
    def rate(self):
        return self.total / self.seconds

    @property
    def new_input(self):
        return self.total - self.cached - self.output


def summarize(events, labels, now, seconds=60, include_cache=True):
    """The final graph sample and all visible amounts use the same cutoff.

    A point at t represents (t - seconds, t]. The prior minute of the
    rolling rate therefore needs up to two minutes of input records.
    """
    buckets = defaultdict(lambda: [0, 0, 0, 0.0])
    timeline = []
    for e in events:
        if not now - seconds - 60 < e.at <= now:
            continue
        output = max(0, min(e.output, e.total))
        cached = max(0, min(e.cached, e.total - output))
        amount = e.total if include_cache else e.total - cached
        if amount <= 0:
            continue
        timeline.append((e.at, amount))
        if e.at > now - seconds:
            item = buckets[e.thread, e.model]
            item[0] += amount
            item[1] += cached if include_cache else 0
            item[2] += output
            item[3] = max(item[3], e.at)

    rows = []
    for (thread, model), (amount, cached, output, last) in buckets.items():
        label = labels.get(thread)
        project = label.project if label else '未知项目'
        title = label.title if label else '会话 ' + thread[-6:]
        agent = label.agent if label else ''
        rows.append(Source(thread, model, project, title, agent, amount,
                           cached, output, int(now - last)))
    rows.sort(key=lambda r: (-r.amount, r.thread, r.model))

    history = []
    timeline.sort()
    lo = hi = running = 0
    for offset in range(60, -1, -1):
        end = now - offset
        while hi < len(timeline) and timeline[hi][0] <= end:
            running += timeline[hi][1]
            hi += 1
        while lo < hi and timeline[lo][0] <= end - seconds:
            running -= timeline[lo][1]
            lo += 1
        history.append(running / seconds)
    return View(seconds, include_cache, sum(r.amount for r in rows),
                sum(r.cached for r in rows), sum(r.output for r in rows), rows, history)


def compact(n):
    if 0 < n < .1:
        return '<0.1'
    if n < 999.95:
        return f'{n:.1f}'.removesuffix('.0')
    for factor, suffix in ((1e3, 'k'), (1e6, 'M'), (1e9, 'B')):
        value = n / factor
        if value < 999.95 or suffix == 'B':
            places = 2 if value < 10 else 1
            return f'{value:.{places}f}'.rstrip('0').rstrip('.') + suffix
