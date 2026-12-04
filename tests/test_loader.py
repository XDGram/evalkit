from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from evalkit.loader import LoadError, load_completions, load_suite
from tests.conftest import task_row

Make = Callable[..., Path]


def test_loads_tasks_and_inline_samples(jsonl: Make) -> None:
    path = jsonl(
        [
            task_row("a", samples=["x = 1", "x = 2"], metadata={"difficulty": "easy"}),
            "",
            task_row("b", setup="import math"),
        ]
    )
    tasks, samples = load_suite(path)
    assert [t.task_id for t in tasks] == ["a", "b"]
    assert tasks[0].metadata == {"difficulty": "easy"}
    assert tasks[1].setup == "import math"
    assert [(s.task_id, s.index, s.completion) for s in samples] == [
        ("a", 0, "x = 1"),
        ("a", 1, "x = 2"),
        ("b", 0, "def add(a, b):\n    return a + b\n"),
    ]


def test_completions_replace_inline_samples(jsonl: Make) -> None:
    suite = jsonl([task_row("a"), task_row("b", samples=[])])
    comps = jsonl(
        [
            {"task_id": "b", "completion": "b0"},
            {"task_id": "a", "completion": "a0"},
            {"task_id": "b", "completion": "b1"},
        ],
        name="comps.jsonl",
    )
    _, samples = load_suite(suite, completions=comps)
    assert [(s.task_id, s.index, s.completion) for s in samples] == [
        ("a", 0, "a0"),
        ("b", 0, "b0"),
        ("b", 1, "b1"),
    ]


def test_samples_field_is_optional_with_completions(jsonl: Make) -> None:
    row = task_row("a")
    del row["samples"]
    suite = jsonl([row])
    comps = jsonl([{"task_id": "a", "completion": "c"}], name="c.jsonl")
    _, samples = load_suite(suite, comps)
    assert len(samples) == 1


def _error(path: Path, completions: Path | None = None) -> LoadError:
    with pytest.raises(LoadError) as info:
        load_suite(path, completions)
    return info.value


@pytest.mark.parametrize(
    ("row", "field", "reason"),
    [
        ({"tests": "assert True", "samples": ["x"]}, "task_id", "missing required field"),
        (task_row(task_id=3), "task_id", "expected a string, got int"),
        (task_row(task_id="  "), "task_id", "must not be empty"),
        ({"task_id": "a", "samples": ["x"]}, "tests", "missing required field"),
        (task_row(tests=""), "tests", "must not be empty"),
        (task_row(prompt=["no"]), "prompt", "expected a string, got list"),
        (task_row(setup=1.5), "setup", "expected a string, got float"),
        (task_row(metadata=[1]), "metadata", "expected an object, got list"),
        (task_row(samples="def f(): pass"), "samples", "expected a list, got str"),
        (task_row(samples=["ok", 7]), "samples", "item 1 must be a string, got int"),
        (task_row(samples=[]), "samples", "has no samples"),
        (task_row(sample=["typo"]), "sample", "unknown field"),
    ],
)
def test_field_errors_name_file_line_and_field(
    jsonl: Make, row: dict[str, Any], field: str, reason: str
) -> None:
    path = jsonl([task_row("first"), row])
    err = _error(path)
    assert err.line == 2
    assert err.field == field
    assert reason in str(err)
    assert str(err).startswith(f"{path}:2: ")
    assert f"(field '{field}')" in str(err)


def test_duplicate_task_ids_are_rejected(jsonl: Make) -> None:
    path = jsonl([task_row("a"), task_row("b"), task_row("a")])
    err = _error(path)
    assert (err.line, err.field) == (3, "task_id")
    assert "duplicate task id 'a' (first defined on line 1)" in str(err)


def test_invalid_json_reports_line_and_column(jsonl: Make) -> None:
    path = jsonl([task_row("a"), '{"task_id": "b",'])
    err = _error(path)
    assert err.line == 2
    assert "invalid JSON" in str(err)
    assert "column" in str(err)


def test_non_object_line_is_rejected(jsonl: Make) -> None:
    err = _error(jsonl(["[1, 2]"]))
    assert err.line == 1
    assert "expected a JSON object, got list" in str(err)


def test_empty_suite_is_rejected(jsonl: Make) -> None:
    err = _error(jsonl(["", "  "]))
    assert err.line is None
    assert "suite contains no tasks" in str(err)


def test_missing_file(tmp_path: Path) -> None:
    err = _error(tmp_path / "nope.jsonl")
    assert "file not found" in str(err)


def test_unreadable_path(tmp_path: Path) -> None:
    err = _error(tmp_path)
    assert "cannot read file" in str(err)


def test_non_utf8_file(tmp_path: Path) -> None:
    path = tmp_path / "latin1.jsonl"
    path.write_bytes(b'{"task_id": "caf\xe9"}\n')
    assert "not valid UTF-8" in str(_error(path))


def test_unknown_task_id_in_completions(jsonl: Make) -> None:
    suite = jsonl([task_row("a")])
    comps = jsonl(
        [{"task_id": "a", "completion": "x"}, {"task_id": "zzz", "completion": "y"}],
        name="comps.jsonl",
    )
    err = _error(suite, comps)
    assert err.path == str(comps)
    assert (err.line, err.field) == (2, "task_id")
    assert "unknown task id 'zzz'" in str(err)


def test_task_without_completions(jsonl: Make) -> None:
    suite = jsonl([task_row("a"), task_row("b")])
    comps = jsonl([{"task_id": "a", "completion": "x"}], name="comps.jsonl")
    err = _error(suite, comps)
    assert err.path == str(suite)
    assert err.line == 2
    assert f"task 'b' has no completions in {comps}" in str(err)


def test_completion_field_errors(jsonl: Make) -> None:
    comps = jsonl([{"task_id": "a"}], name="comps.jsonl")
    with pytest.raises(
        LoadError,
        match=r"comps.jsonl:1: missing required field \(field 'completion'\)",
    ):
        load_completions(comps, {"a"})
    comps = jsonl([{"task_id": "a", "completion": None}], name="comps.jsonl")
    with pytest.raises(LoadError, match="expected a string, got NoneType"):
        load_completions(comps, {"a"})
