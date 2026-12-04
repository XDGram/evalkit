from __future__ import annotations

import io
import random
import threading
import time
from dataclasses import replace
from typing import Any

import pytest

from evalkit.models import ExecutionResult, Sample, Status, Task
from evalkit.runner import EvalReport, Progress, RunInterrupted, run_suite
from evalkit.sandbox import Cancelled, Limits, SubprocessSandbox


class FakeSandbox:
    """Deterministic sandbox: a completion's text is the status it should produce."""

    name = "fake"
    limits = Limits()

    def __init__(self, jitter: float = 0.0, block_on: str | None = None) -> None:
        self.jitter = jitter
        self.block_on = block_on
        self.calls = 0
        self.cancelled = 0
        self._lock = threading.Lock()

    def describe(self) -> dict[str, Any]:
        return {"backend": self.name}

    def run(
        self, task: Task, sample: Sample, cancel: threading.Event | None = None
    ) -> ExecutionResult:
        with self._lock:
            self.calls += 1
        if self.jitter:
            time.sleep(random.uniform(0, self.jitter))
        if sample.completion == self.block_on:
            assert cancel is not None
            if not cancel.wait(10):
                raise AssertionError("never cancelled")
            with self._lock:
                self.cancelled += 1
            raise Cancelled
        return ExecutionResult(task.task_id, sample.index, Status(sample.completion), 0.01)


def make_suite(statuses: dict[str, list[str]]) -> tuple[list[Task], list[Sample]]:
    tasks = [Task(tid, "assert True", metadata={"level": tid[0]}) for tid in statuses]
    samples = [Sample(tid, i, s) for tid, items in statuses.items() for i, s in enumerate(items)]
    return tasks, samples


SUITE = {
    "a1": ["passed", "failed", "passed"],
    "b1": ["timeout", "error", "syntax_error"],
    "a2": ["passed", "passed", "passed"],
    "b2": ["resource_limit", "passed", "failed"],
}


def test_report_contents() -> None:
    tasks, samples = make_suite(SUITE)
    report = run_suite(
        tasks,
        samples,
        sandbox=FakeSandbox(),
        ks=[1, 3],
        workers=4,
        group_by=["level"],
        progress=False,
        config={"suite": "x.jsonl"},
    )
    assert not report.interrupted
    assert report.config["backend"] == "fake"
    assert report.config["suite"] == "x.jsonl"
    assert report.config["ks"] == [1, 3]
    assert report.ks == [1, 3]
    assert report.summary["samples"] == 12
    assert report.summary["pass@1"] == pytest.approx((2 / 3 + 0 + 1 + 1 / 3) / 4)
    assert report.summary["pass@3"] == pytest.approx(3 / 4)
    assert set(report.groups["level"]) == {"a", "b"}
    assert report.created_at
    assert report.duration_s > 0


def test_ordering_is_deterministic_under_random_completion_order() -> None:
    tasks, samples = make_suite(SUITE)
    report = run_suite(tasks, samples, sandbox=FakeSandbox(jitter=0.02), workers=8, progress=False)
    assert [(r.task_id, r.sample_index) for r in report.results] == [
        (s.task_id, s.index) for s in samples
    ]


def test_parallel_matches_sequential_with_real_sandbox() -> None:
    task = Task("sq", "assert sq(3) == 9")
    codes = [
        "def sq(x): return x * x",
        "def sq(x): return x + x",
        "def sq(x) return",
        "def sq(x): raise ValueError",
        "def sq(x):\n    return [0] * 10**10",
        "def sq(x): return x ** 2",
    ] * 2
    samples = [Sample("sq", i, c) for i, c in enumerate(codes)]
    sandbox = SubprocessSandbox(Limits(timeout_s=5))

    def outcome(workers: int) -> list[tuple[str, int, Status]]:
        report = run_suite([task], samples, sandbox=sandbox, workers=workers, progress=False)
        return [(r.task_id, r.sample_index, r.status) for r in report.results]

    sequential = outcome(1)
    assert sequential == outcome(6)
    assert [s for *_, s in sequential[:6]] == [
        Status.PASSED,
        Status.FAILED,
        Status.SYNTAX_ERROR,
        Status.ERROR,
        Status.RESOURCE_LIMIT,
        Status.PASSED,
    ]


def test_interrupt_returns_partial_report_and_cancels_running_samples() -> None:
    tasks, samples = make_suite({"t": ["passed", "failed"] + ["block"] * 3})
    sandbox = FakeSandbox(block_on="block")
    seen: list[ExecutionResult] = []

    def on_result(result: ExecutionResult) -> None:
        seen.append(result)
        if len(seen) == 2:
            raise KeyboardInterrupt

    started = time.monotonic()
    with pytest.raises(RunInterrupted) as info:
        run_suite(tasks, samples, sandbox=sandbox, workers=5, on_result=on_result, progress=False)
    assert time.monotonic() - started < 5

    report = info.value.report
    assert isinstance(info.value, KeyboardInterrupt)
    assert report.interrupted
    assert [r.status for r in report.results] == [Status.PASSED, Status.FAILED]
    assert report.summary["samples"] == 2
    assert sandbox.cancelled == 3


def test_interrupt_with_real_sandbox_kills_running_processes() -> None:
    task = Task("t", "assert True")
    samples = [Sample("t", 0, "pass")] + [Sample("t", i, "while True: pass") for i in (1, 2)]
    calls = 0

    def on_result(_: ExecutionResult) -> None:
        nonlocal calls
        calls += 1
        raise KeyboardInterrupt

    started = time.monotonic()
    with pytest.raises(RunInterrupted) as info:
        run_suite(
            [task],
            samples,
            sandbox=SubprocessSandbox(Limits(timeout_s=30)),
            workers=3,
            on_result=on_result,
            progress=False,
        )
    assert time.monotonic() - started < 5
    assert [r.sample_index for r in info.value.report.results] == [0]


def test_worker_crash_propagates() -> None:
    class Broken(FakeSandbox):
        def run(
            self, task: Task, sample: Sample, cancel: threading.Event | None = None
        ) -> ExecutionResult:
            raise OSError("cannot fork")

    tasks, samples = make_suite({"t": ["passed"]})
    with pytest.raises(OSError, match="cannot fork"):
        run_suite(tasks, samples, sandbox=Broken(), progress=False)


@pytest.mark.parametrize(
    ("tasks", "samples", "kwargs", "message"),
    [
        ([Task("a", "x")], [Sample("b", 0, "")], {}, "unknown task 'b'"),
        ([Task("a", "x"), Task("a", "y")], [], {}, "unique"),
        ([Task("a", "x")], [], {"workers": -1}, "workers"),
    ],
)
def test_input_validation(
    tasks: list[Task], samples: list[Sample], kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        run_suite(tasks, samples, sandbox=FakeSandbox(), progress=False, **kwargs)


def test_default_sandbox_and_workers() -> None:
    task = Task("t", "assert f() == 1")
    report = run_suite([task], [Sample("t", 0, "def f(): return 1")], progress=False)
    assert report.config["backend"] == "subprocess"
    assert report.config["workers"] >= 1
    assert report.results[0].status is Status.PASSED


def test_report_round_trip() -> None:
    tasks, samples = make_suite(SUITE)
    report = run_suite(
        tasks, samples, sandbox=FakeSandbox(), ks=[1, 2], group_by=["level"], progress=False
    )
    clone = EvalReport.from_dict(report.to_dict())
    assert clone.to_dict() == report.to_dict()
    assert clone.tasks == report.tasks
    assert clone.results == [replace(r, duration_s=round(r.duration_s, 6)) for r in report.results]


def test_report_rejects_unknown_schema() -> None:
    with pytest.raises(ValueError, match="schema_version"):
        EvalReport.from_dict({"schema_version": 99})


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_progress_renders_count_passes_rate_and_eta() -> None:
    clock = FakeClock()
    stream = TTY()
    meter = Progress(100, stream=stream, clock=clock)
    assert meter.enabled
    clock.now = 2.0
    for i in range(10):
        meter.advance(passed=i % 2 == 0)
    assert meter.render() == "[ 10/100]  10% | passed 5 | 5.0/s | ETA 18s"
    clock.now = 3.0
    meter.advance(True)
    assert stream.getvalue().count("\r") == 2  # throttled: first draw, then one after 0.1s
    meter.close()
    assert stream.getvalue().endswith("\n")


def test_progress_eta_formats() -> None:
    clock = FakeClock()
    meter = Progress(10_000, stream=TTY(), clock=clock)
    assert meter.render().endswith("ETA ?")
    clock.now = 1.0
    meter.done = 1
    assert meter.render().endswith("ETA 2h46m")
    meter.done = 100
    assert meter.render().endswith("ETA 1m39s")


def test_progress_is_silent_when_not_a_tty() -> None:
    stream = io.StringIO()
    meter = Progress(3, stream=stream)
    assert not meter.enabled
    for _ in range(3):
        meter.advance(True)
    meter.close()
    assert stream.getvalue() == ""


def test_progress_handles_empty_total() -> None:
    assert "100%" in Progress(0, stream=TTY(), clock=FakeClock()).render()
