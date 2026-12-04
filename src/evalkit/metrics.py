"""pass@k and the summary statistics derived from execution results.

pass@k uses the unbiased estimator from Chen et al. (2021), "Evaluating Large
Language Models Trained on Code":

    pass@k = 1 - C(n - c, k) / C(n, k)

where n is the number of samples for a task and c the number that passed.
Binomial coefficients overflow floats for realistic n, so the ratio is
computed as a running product instead:

    C(n - c, k) / C(n, k) = prod_{i = n - c + 1}^{n} (1 - k / i)
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from evalkit.models import ExecutionResult, Status, Task

__all__ = [
    "Metrics",
    "TaskStats",
    "compute_metrics",
    "pass_at_k",
    "pass_key",
    "percentile",
]


def pass_at_k(n: int, c: int, k: int) -> float:
    """Probability that at least one of k samples drawn from n (c correct) passes."""
    if n < 1 or k < 1:
        raise ValueError(f"n and k must be positive (n={n}, k={k})")
    if not 0 <= c <= n:
        raise ValueError(f"c must be between 0 and n (c={c}, n={n})")
    if k > n:
        raise ValueError(f"k must not exceed n (k={k}, n={n})")
    if n - c < k:
        # Every k-subset must contain at least one correct sample.
        return 1.0
    survival = 1.0
    for i in range(n - c + 1, n + 1):
        survival *= 1.0 - k / i
    return 1.0 - survival


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile; chosen because it always returns an observed value."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def pass_key(k: int) -> str:
    return f"pass@{k}"


@dataclass(frozen=True)
class TaskStats:
    """Per-task outcome; ``pass_at`` maps k to pass@k, or None when k > n."""

    task_id: str
    n: int
    c: int
    pass_at: dict[int, float | None]
    status_counts: dict[str, int]
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "n": self.n,
            "c": self.c,
            **{pass_key(k): value for k, value in self.pass_at.items()},
            "status_counts": dict(self.status_counts),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskStats:
        pass_at = {
            int(key.removeprefix("pass@")): (None if value is None else float(value))
            for key, value in data.items()
            if key.startswith("pass@")
        }
        return cls(
            task_id=str(data["task_id"]),
            n=int(data["n"]),
            c=int(data["c"]),
            pass_at=dict(sorted(pass_at.items())),
            status_counts={str(k): int(v) for k, v in data.get("status_counts", {}).items()},
            metadata=dict(data.get("metadata", {})),
        )


@dataclass(frozen=True)
class Metrics:
    summary: dict[str, Any]
    tasks: list[TaskStats]
    groups: dict[str, dict[str, dict[str, Any]]]
    warnings: list[str]


def _mean_pass(stats: Iterable[TaskStats], k: int) -> float | None:
    values = [v for s in stats if (v := s.pass_at.get(k)) is not None]
    return sum(values) / len(values) if values else None


def _status_counts(results: Iterable[ExecutionResult]) -> dict[str, int]:
    counts = {status.value: 0 for status in Status}
    for result in results:
        counts[result.status.value] += 1
    return counts


def compute_metrics(
    tasks: Sequence[Task],
    results: Sequence[ExecutionResult],
    ks: Sequence[int],
    group_by: Sequence[str] = (),
) -> Metrics:
    """Aggregate results into per-task, suite-level and grouped statistics.

    Tasks with no results (possible after an interrupted run) are left out of
    the averages rather than counted as failures, so partial reports stay
    honest about what was actually measured.
    """
    ks = sorted(set(ks))
    if not ks or ks[0] < 1:
        raise ValueError("ks must contain positive integers")

    by_task: dict[str, list[ExecutionResult]] = {t.task_id: [] for t in tasks}
    for result in results:
        by_task[result.task_id].append(result)

    warnings: list[str] = []
    stats: list[TaskStats] = []
    for task in tasks:
        task_results = by_task[task.task_id]
        n = len(task_results)
        if n == 0:
            continue
        c = sum(r.passed for r in task_results)
        pass_at: dict[int, float | None] = {}
        for k in ks:
            if k > n:
                pass_at[k] = None
                warnings.append(
                    f"task {task.task_id!r}: skipping pass@{k} because it has only {n} sample(s)"
                )
            else:
                pass_at[k] = pass_at_k(n, c, k)
        stats.append(
            TaskStats(
                task_id=task.task_id,
                n=n,
                c=c,
                pass_at=pass_at,
                status_counts=_status_counts(task_results),
                metadata=dict(task.metadata),
            )
        )

    durations = [r.duration_s for r in results]
    summary: dict[str, Any] = {
        "tasks": len(stats),
        "samples": len(results),
        **{pass_key(k): _mean_pass(stats, k) for k in ks},
        "status_counts": _status_counts(results),
        "duration_mean_s": sum(durations) / len(durations) if durations else 0.0,
        "duration_p95_s": percentile(durations, 95),
    }

    groups: dict[str, dict[str, dict[str, Any]]] = {}
    for key in group_by:
        buckets: dict[str, list[TaskStats]] = {}
        for s in stats:
            label = str(s.metadata[key]) if key in s.metadata else "(none)"
            buckets.setdefault(label, []).append(s)
        groups[key] = {
            label: {
                "tasks": len(members),
                "samples": sum(m.n for m in members),
                **{pass_key(k): _mean_pass(members, k) for k in ks},
            }
            for label, members in sorted(buckets.items())
        }

    return Metrics(summary=summary, tasks=stats, groups=groups, warnings=warnings)
