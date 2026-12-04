from __future__ import annotations

import math

import pytest

from evalkit.metrics import TaskStats, compute_metrics, pass_at_k, percentile
from evalkit.models import ExecutionResult, Status, Task


def exact_pass_at_k(n: int, c: int, k: int) -> float:
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


@pytest.mark.parametrize("n", [1, 2, 3, 5, 10, 20, 50, 100, 200])
def test_stable_estimator_matches_exact_formula(n: int) -> None:
    for c in range(n + 1):
        for k in range(1, n + 1):
            assert pass_at_k(n, c, k) == pytest.approx(exact_pass_at_k(n, c, k), abs=1e-9)


def test_large_n_does_not_overflow() -> None:
    # C(2000, 1000) is far beyond float range; the running product never builds it.
    value = pass_at_k(2000, 3, 1000)
    assert 0.0 < value < 1.0
    assert value == pytest.approx(exact_pass_at_k(2000, 3, 1000))


@pytest.mark.parametrize(
    ("n", "c", "k", "expected"),
    [
        (5, 0, 1, 0.0),
        (5, 5, 1, 1.0),
        (5, 5, 5, 1.0),
        (5, 1, 1, 0.2),
        (5, 1, 5, 1.0),
        (10, 3, 1, 0.3),
        (1, 1, 1, 1.0),
        (1, 0, 1, 0.0),
    ],
)
def test_edge_cases(n: int, c: int, k: int, expected: float) -> None:
    assert pass_at_k(n, c, k) == pytest.approx(expected)


def test_pass_at_1_is_the_pass_rate() -> None:
    for n in range(1, 30):
        for c in range(n + 1):
            assert pass_at_k(n, c, 1) == pytest.approx(c / n)


@pytest.mark.parametrize(
    ("n", "c", "k"),
    [(0, 0, 1), (5, 1, 0), (5, 6, 1), (5, -1, 1), (5, 2, 6)],
)
def test_invalid_arguments(n: int, c: int, k: int) -> None:
    with pytest.raises(ValueError, match="must"):
        pass_at_k(n, c, k)


def test_percentile_nearest_rank() -> None:
    assert percentile([], 95) == 0.0
    assert percentile([3.0], 95) == 3.0
    assert percentile([float(i) for i in range(1, 101)], 95) == 95.0
    assert percentile([5.0, 1.0, 3.0], 50) == 3.0
    assert percentile([1.0, 2.0], 0) == 1.0


def _result(task_id: str, index: int, status: Status, duration: float = 0.1) -> ExecutionResult:
    return ExecutionResult(task_id, index, status, duration)


def test_compute_metrics_summary_tasks_and_groups() -> None:
    tasks = [
        Task("a", "assert True", metadata={"difficulty": "easy"}),
        Task("b", "assert True", metadata={"difficulty": "hard"}),
        Task("c", "assert True"),
    ]
    results = [
        _result("a", 0, Status.PASSED, 1.0),
        _result("a", 1, Status.FAILED, 2.0),
        _result("b", 0, Status.TIMEOUT, 3.0),
        _result("b", 1, Status.SYNTAX_ERROR, 4.0),
        _result("c", 0, Status.PASSED, 5.0),
    ]
    m = compute_metrics(tasks, results, ks=[2, 1, 1], group_by=["difficulty"])

    assert [s.task_id for s in m.tasks] == ["a", "b", "c"]
    a, b, c = m.tasks
    assert (a.n, a.c, a.pass_at) == (2, 1, {1: 0.5, 2: 1.0})
    assert (b.c, b.pass_at) == (0, {1: 0.0, 2: 0.0})
    assert c.pass_at == {1: 1.0, 2: None}
    assert a.status_counts["failed"] == 1
    assert m.warnings == ["task 'c': skipping pass@2 because it has only 1 sample(s)"]

    assert m.summary["tasks"] == 3
    assert m.summary["samples"] == 5
    assert m.summary["pass@1"] == pytest.approx(0.5)
    assert m.summary["pass@2"] == pytest.approx(0.5)  # mean over a and b only
    assert m.summary["status_counts"] == {
        "passed": 2,
        "failed": 1,
        "error": 0,
        "syntax_error": 1,
        "timeout": 1,
        "resource_limit": 0,
    }
    assert m.summary["duration_mean_s"] == pytest.approx(3.0)
    assert m.summary["duration_p95_s"] == 5.0

    assert m.groups == {
        "difficulty": {
            "(none)": {"tasks": 1, "samples": 1, "pass@1": 1.0, "pass@2": None},
            "easy": {"tasks": 1, "samples": 2, "pass@1": 0.5, "pass@2": 1.0},
            "hard": {"tasks": 1, "samples": 2, "pass@1": 0.0, "pass@2": 0.0},
        }
    }


def test_tasks_without_results_are_excluded() -> None:
    tasks = [Task("a", "x"), Task("b", "x")]
    m = compute_metrics(tasks, [_result("a", 0, Status.PASSED)], ks=[1])
    assert [s.task_id for s in m.tasks] == ["a"]
    assert m.summary["tasks"] == 1


def test_no_results_at_all() -> None:
    m = compute_metrics([Task("a", "x")], [], ks=[1])
    assert m.summary["pass@1"] is None
    assert m.summary["duration_mean_s"] == 0.0


def test_ks_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        compute_metrics([], [], ks=[0])
    with pytest.raises(ValueError, match="positive"):
        compute_metrics([], [], ks=[])


def test_task_stats_round_trip() -> None:
    stats = TaskStats("a", 5, 2, {1: 0.4, 5: None}, {"passed": 2}, {"k": "v"})
    assert TaskStats.from_dict(stats.to_dict()) == stats
