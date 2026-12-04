from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from evalkit.metrics import compute_metrics
from evalkit.models import ExecutionResult, Status, Task
from evalkit.report import (
    ReportError,
    compare_reports,
    format_comparison,
    format_summary,
    load_report,
    to_html,
    to_json,
    to_markdown,
)
from evalkit.runner import SCHEMA_VERSION, EvalReport


def make_report(
    outcomes: dict[str, list[Status]],
    ks: list[int] | None = None,
    group_by: list[str] | None = None,
    interrupted: bool = False,
) -> EvalReport:
    ks = ks or [1]
    tasks = [Task(tid, "assert True", metadata={"level": tid[:1]}) for tid in outcomes]
    results = [
        ExecutionResult(
            tid,
            i,
            status,
            0.25,
            exit_code=0 if status is Status.PASSED else 1,
            stderr="" if status is Status.PASSED else f"boom <{tid}> & co",
            stdout="hi" if i == 0 else "",
        )
        for tid, statuses in outcomes.items()
        for i, status in enumerate(statuses)
    ]
    metrics = compute_metrics(tasks, results, ks, group_by or [])
    return EvalReport(
        config={"backend": "subprocess", "workers": 2, "ks": ks, "suite": "s.jsonl"},
        summary=metrics.summary,
        tasks=metrics.tasks,
        results=results,
        groups=metrics.groups,
        warnings=metrics.warnings,
        interrupted=interrupted,
        created_at="2026-01-01T00:00:00+00:00",
        duration_s=1.5,
    )


P, F, T = Status.PASSED, Status.FAILED, Status.TIMEOUT
REPORT_OUTCOMES = {"alpha": [P, F, P], "beta": [T, F], "<gamma>": [P]}


def test_json_has_stable_schema_and_round_trips(tmp_path: Path) -> None:
    report = make_report(REPORT_OUTCOMES, ks=[1, 2])
    data = json.loads(to_json(report))
    assert list(data) == [
        "schema_version",
        "evalkit_version",
        "created_at",
        "duration_s",
        "interrupted",
        "config",
        "summary",
        "groups",
        "warnings",
        "tasks",
        "results",
    ]
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["summary"]["pass@2"] == pytest.approx(0.5)
    assert data["results"][0] == {
        "task_id": "alpha",
        "sample_index": 0,
        "status": "passed",
        "duration_s": 0.25,
        "exit_code": 0,
        "stdout": "hi",
        "stderr": "",
    }
    path = tmp_path / "r.json"
    path.write_text(to_json(report))
    assert to_json(load_report(path)) == to_json(report)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "file not found"),
        ("{not json", "invalid JSON"),
        ("[1, 2]", "not an evalkit results file"),
        ('{"schema_version": 1}', "missing field 'config'"),
        ('{"schema_version": 7}', "unsupported report schema_version 7"),
    ],
)
def test_load_report_errors(tmp_path: Path, content: str | None, message: str) -> None:
    path = tmp_path / "r.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(ReportError, match=re.escape(message)):
        load_report(path)


def test_load_report_unreadable(tmp_path: Path) -> None:
    with pytest.raises(ReportError, match="cannot read file"):
        load_report(tmp_path)


def test_console_summary() -> None:
    text = format_summary(make_report(REPORT_OUTCOMES, ks=[1, 2], group_by=["level"]))
    assert text.startswith("evalkit ")
    assert "3 tasks · 6 samples · subprocess backend · 2 workers · 1.5s" in text
    assert re.search(r"pass@1\s+55\.6%", text)
    assert re.search(r"timeout\s+1\s+16\.7%", text)
    assert re.search(r"alpha\s+3\s+2\s+66\.7%\s+100\.0%", text)
    assert re.search(r"<gamma>\s+1\s+1\s+100\.0%\s+n/a", text)
    assert "warning: task '<gamma>': skipping pass@2" in text
    assert "INTERRUPTED" not in text


def test_console_summary_truncates_long_task_lists_and_flags_interrupts() -> None:
    outcomes = {f"t{i}": [P] for i in range(5)}
    text = format_summary(make_report(outcomes, interrupted=True), max_tasks=2)
    assert "... and 3 more tasks" in text
    assert "INTERRUPTED" in text


def test_markdown() -> None:
    md = to_markdown(make_report(REPORT_OUTCOMES, ks=[1, 2], group_by=["level"]))
    assert md.startswith("## evalkit results\n")
    assert "| pass@1 | 55.6% |" in md
    assert "| pass@2 | 50.0% |" in md
    assert "| passed | failed | error | syntax_error | timeout | resource_limit |" in md
    assert "| 3 | 2 | 0 | 0 | 1 | 0 |" in md
    assert "| level | Tasks | pass@1 | pass@2 |" in md
    assert "| `alpha` | 3 | 2 | 66.7% | 100.0% |" in md
    assert "Interrupted" not in md
    assert "Interrupted" in to_markdown(make_report(REPORT_OUTCOMES, interrupted=True))


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


def test_html_is_self_contained_escaped_and_complete() -> None:
    page = to_html(make_report(REPORT_OUTCOMES, ks=[1, 2], group_by=["level"]))
    parser = _Collector()
    parser.feed(page)
    tags = parser.tags

    # No external assets of any kind.
    for tag, attrs in tags:
        assert not attrs.get("src"), tag
        assert tag != "link"
    assert "http://" not in page
    assert "https://" not in page

    # User content is escaped everywhere.
    assert "<gamma>" not in page
    assert "&lt;gamma&gt;" in page
    assert "boom &lt;beta&gt; &amp; co" in page

    assert "<h2>By level</h2>" in page
    assert sum(1 for tag, a in tags if tag == "table" and a.get("class") == "sortable") == 2
    assert sum(1 for tag, _ in tags if tag == "details") == 3  # one per failing sample
    assert 'data-value="0.6666666666666666"' in page
    assert 'data-value="-1">n/a' in page  # pass@2 for a 1-sample task sorts last
    assert "<script>" in page
    assert "Warnings" in page
    assert "Interrupted" not in page


def test_html_all_passed_and_interrupted() -> None:
    page = to_html(make_report({"a": [P]}, interrupted=True))
    assert "Every sample passed." in page
    assert "Interrupted:" in page
    assert "Warnings" not in page


def test_html_failure_without_output() -> None:
    report = make_report({"a": [F]})
    report.results[0] = ExecutionResult("a", 0, Status.FAILED, 0.1)
    assert "No output captured." in to_html(report)


def test_compare_reports() -> None:
    before = make_report({"a": [P, P], "b": [F, F], "c": [P, F], "gone": [P]})
    after = make_report({"a": [F, F], "b": [P, F], "c": [F, P], "new": [P]})
    cmp = compare_reports(before, after)
    assert [d.task_id for d in cmp.regressions] == ["a"]
    assert [d.task_id for d in cmp.improvements] == ["b"]
    assert [d.task_id for d in cmp.unchanged] == ["c"]
    assert cmp.only_before == ["gone"]
    assert cmp.only_after == ["new"]
    assert cmp.regressions[0].delta == pytest.approx(-1.0)

    text = format_comparison(cmp)
    assert text.startswith("pass@1: 62.5% -> 50.0% (-12.5 pts)\n")
    assert re.search(r"Regressions \(1\):\n  a\s+100\.0%\s+->\s+0\.0%\s+\(-100\.0 pts\)", text)
    assert re.search(r"Improvements \(1\):\n  b\s+0\.0%\s+->\s+50\.0%\s+\(\+50\.0 pts\)", text)
    assert "Unchanged: 1 tasks" in text
    assert "Only in first run: gone" in text
    assert "Only in second run: new" in text

    md = format_comparison(cmp, markdown=True)
    assert "### Regressions (1)" in md
    assert "| `a` | 100.0% | 0.0% | -100.0 pts |" in md


def test_compare_requires_matching_k() -> None:
    report = make_report({"a": [P]})
    with pytest.raises(ReportError, match="the first report has no pass@5; re-run with -k 5"):
        compare_reports(report, report, k=5)


def test_compare_with_missing_scores() -> None:
    empty = make_report({"a": [P]})
    empty.summary["pass@1"] = None
    text = format_comparison(compare_reports(empty, empty))
    assert text.startswith("pass@1: n/a -> n/a\n")
