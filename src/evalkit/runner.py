"""Run every sample through a sandbox in parallel and assemble an :class:`EvalReport`.

Threads are enough here: each worker spends its life blocked on a child
process, so the GIL is never the bottleneck and we avoid the pickling and
start-up cost of a process pool.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TextIO

from evalkit._version import __version__
from evalkit.metrics import TaskStats, compute_metrics
from evalkit.models import ExecutionResult, Sample, Task
from evalkit.sandbox import Sandbox, SubprocessSandbox

__all__ = ["SCHEMA_VERSION", "EvalReport", "Progress", "RunInterrupted", "run_suite"]

SCHEMA_VERSION = 1


@dataclass
class EvalReport:
    """Everything a run produced; round-trips losslessly through :meth:`to_dict`."""

    config: dict[str, Any]
    summary: dict[str, Any]
    tasks: list[TaskStats]
    results: list[ExecutionResult]
    groups: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    interrupted: bool = False
    created_at: str = ""
    duration_s: float = 0.0
    evalkit_version: str = __version__

    @property
    def ks(self) -> list[int]:
        return [int(k) for k in self.config.get("ks", [1])]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "evalkit_version": self.evalkit_version,
            "created_at": self.created_at,
            "duration_s": round(self.duration_s, 3),
            "interrupted": self.interrupted,
            "config": self.config,
            "summary": self.summary,
            "groups": self.groups,
            "warnings": self.warnings,
            "tasks": [t.to_dict() for t in self.tasks],
            "results": [r.to_dict() for r in self.results],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EvalReport:
        version = data.get("schema_version")
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"unsupported report schema_version {version!r} (expected {SCHEMA_VERSION})"
            )
        return cls(
            config=dict(data["config"]),
            summary=dict(data["summary"]),
            tasks=[TaskStats.from_dict(t) for t in data["tasks"]],
            results=[ExecutionResult.from_dict(r) for r in data["results"]],
            groups=dict(data.get("groups", {})),
            warnings=list(data.get("warnings", [])),
            interrupted=bool(data.get("interrupted", False)),
            created_at=str(data.get("created_at", "")),
            duration_s=float(data.get("duration_s", 0.0)),
            evalkit_version=str(data.get("evalkit_version", "unknown")),
        )


class RunInterrupted(KeyboardInterrupt):
    """Ctrl+C during a run. Carries the partial report so callers can still save it.

    Subclassing KeyboardInterrupt keeps the usual semantics for API users who
    do not care about partial results: the interrupt still propagates.
    """

    def __init__(self, report: EvalReport) -> None:
        super().__init__("evaluation interrupted")
        self.report = report


def _format_eta(seconds: float) -> str:
    seconds = int(seconds + 0.5)
    if seconds >= 3600:
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"
    if seconds >= 60:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds}s"


class Progress:
    """Single-line progress meter on stderr, redrawn in place.

    Disabled automatically when the stream is not a terminal so that logs
    and CI output never fill up with carriage returns.
    """

    def __init__(
        self,
        total: int,
        stream: TextIO | None = None,
        enabled: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
        min_interval_s: float = 0.1,
    ) -> None:
        self.total = total
        self.stream = stream if stream is not None else sys.stderr
        self.enabled = self.stream.isatty() if enabled is None else enabled
        self.done = 0
        self.passed = 0
        self._clock = clock
        self._started = clock()
        self._last_draw = float("-inf")
        self._min_interval_s = min_interval_s
        self._width = 0

    def advance(self, passed: bool) -> None:
        self.done += 1
        self.passed += passed
        now = self._clock()
        if self.done == self.total or now - self._last_draw >= self._min_interval_s:
            self._last_draw = now
            self._draw(now)

    def render(self, now: float | None = None) -> str:
        elapsed = (self._clock() if now is None else now) - self._started
        rate = self.done / elapsed if elapsed > 0 else 0.0
        remaining = self.total - self.done
        eta = _format_eta(remaining / rate) if rate > 0 else "?"
        percent = 100 * self.done / self.total if self.total else 100.0
        width = len(str(self.total))
        return (
            f"[{self.done:>{width}}/{self.total}] {percent:3.0f}% | "
            f"passed {self.passed} | {rate:.1f}/s | ETA {eta}"
        )

    def _draw(self, now: float) -> None:
        if not self.enabled:
            return
        line = self.render(now)
        self.stream.write("\r" + line.ljust(self._width))
        self.stream.flush()
        self._width = len(line)

    def close(self) -> None:
        if self.enabled and self.done:
            self.stream.write("\n")
            self.stream.flush()


def run_suite(
    tasks: Sequence[Task],
    samples: Sequence[Sample],
    *,
    sandbox: Sandbox | None = None,
    ks: Sequence[int] = (1,),
    workers: int | None = None,
    group_by: Sequence[str] = (),
    progress: bool | Progress | None = None,
    on_result: Callable[[ExecutionResult], None] | None = None,
    config: Mapping[str, Any] | None = None,
) -> EvalReport:
    """Execute all samples and return the report, ordered by task then sample.

    ``progress`` may be True/False to force the meter, None to show it only
    on a terminal, or a :class:`Progress` instance. ``config`` is merged into
    the report's config so callers can record things like the suite path.

    Raises :class:`RunInterrupted` (with the partial report) on Ctrl+C after
    stopping every running sandbox.
    """
    sandbox = sandbox or SubprocessSandbox()
    workers = workers or os.cpu_count() or 1
    if workers < 1:
        raise ValueError("workers must be at least 1")
    by_id = {task.task_id: task for task in tasks}
    if len(by_id) != len(tasks):
        raise ValueError("task ids must be unique")
    for sample in samples:
        if sample.task_id not in by_id:
            raise ValueError(f"sample refers to unknown task {sample.task_id!r}")

    meter = (
        progress
        if isinstance(progress, Progress)
        else Progress(len(samples), enabled=None if progress is None else progress)
    )
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    started = time.perf_counter()
    cancel = threading.Event()
    slots: list[ExecutionResult | None] = [None] * len(samples)
    interrupted = False

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="evalkit")
    futures: dict[Future[ExecutionResult], int] = {}
    try:
        for position, sample in enumerate(samples):
            future = pool.submit(sandbox.run, by_id[sample.task_id], sample, cancel)
            futures[future] = position
        for future in as_completed(futures):
            result = future.result()
            slots[futures[future]] = result
            meter.advance(result.passed)
            if on_result is not None:
                on_result(result)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        # Reached on success, Ctrl+C or a crashed worker: stop everything
        # still running before waiting for the pool, or shutdown would block
        # until every in-flight sample hit its own timeout.
        cancel.set()
        pool.shutdown(wait=True, cancel_futures=True)
        meter.close()

    # Keep anything that finished in the window between the interrupt and
    # the cancellation; it is a real, complete result.
    for future, position in futures.items():
        finished = future.done() and not future.cancelled() and future.exception() is None
        if slots[position] is None and finished:
            slots[position] = future.result()

    order = {task.task_id: i for i, task in enumerate(tasks)}
    results = sorted(
        (r for r in slots if r is not None),
        key=lambda r: (order[r.task_id], r.sample_index),
    )
    ks = sorted(set(ks))
    metrics = compute_metrics(tasks, results, ks, group_by)
    report = EvalReport(
        config={
            **sandbox.describe(),
            "workers": workers,
            "ks": ks,
            "group_by": list(group_by),
            **(config or {}),
        },
        summary=metrics.summary,
        tasks=metrics.tasks,
        results=results,
        groups=metrics.groups,
        warnings=metrics.warnings,
        interrupted=interrupted,
        created_at=created_at,
        duration_s=time.perf_counter() - started,
    )
    if interrupted:
        raise RunInterrupted(report)
    return report
