"""Load task suites and completion files from JSONL.

Suites are usually hand-edited or produced by scripts, so every error names
the file, the 1-based line number and the offending field: a user should be
able to jump straight to the problem without reading a traceback.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evalkit.models import Sample, Task

__all__ = ["LoadError", "load_completions", "load_suite"]

_TASK_FIELDS = frozenset({"task_id", "prompt", "setup", "tests", "samples", "metadata"})


class LoadError(ValueError):
    """Raised for any problem with an input file; the message is user-facing."""

    def __init__(
        self,
        path: str | Path,
        message: str,
        *,
        line: int | None = None,
        field: str | None = None,
    ) -> None:
        self.path = str(path)
        self.line = line
        self.field = field
        self.reason = message
        location = self.path if line is None else f"{self.path}:{line}"
        where = f" (field '{field}')" if field else ""
        super().__init__(f"{location}: {message}{where}")


@dataclass(frozen=True)
class _Record:
    path: Path
    line: int
    data: dict[str, Any]

    def error(self, message: str, field: str | None = None) -> LoadError:
        return LoadError(self.path, message, line=self.line, field=field)

    def required_str(self, name: str) -> str:
        if name not in self.data:
            raise self.error("missing required field", name)
        return self.optional_str(name)

    def optional_str(self, name: str) -> str:
        value = self.data.get(name, "")
        if not isinstance(value, str):
            raise self.error(f"expected a string, got {type(value).__name__}", name)
        return value


def _read_jsonl(path: Path) -> Iterator[_Record]:
    """Yield one record per non-blank line, rejecting anything that is not an object."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise LoadError(path, "file not found") from None
    except UnicodeDecodeError as exc:
        raise LoadError(path, f"file is not valid UTF-8 ({exc.reason})") from None
    except OSError as exc:
        raise LoadError(path, f"cannot read file ({exc.strerror})") from None

    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LoadError(
                path, f"invalid JSON: {exc.msg} at column {exc.colno}", line=number
            ) from None
        if not isinstance(data, dict):
            raise LoadError(path, f"expected a JSON object, got {type(data).__name__}", line=number)
        yield _Record(path, number, data)


def _parse_task(record: _Record) -> tuple[Task, list[str] | None]:
    unknown = sorted(set(record.data) - _TASK_FIELDS)
    if unknown:
        raise record.error("unknown field", unknown[0])

    task_id = record.required_str("task_id")
    if not task_id.strip():
        raise record.error("must not be empty", "task_id")
    tests = record.required_str("tests")
    if not tests.strip():
        raise record.error("must not be empty", "tests")

    metadata = record.data.get("metadata", {})
    if not isinstance(metadata, dict):
        raise record.error(f"expected an object, got {type(metadata).__name__}", "metadata")

    samples: list[str] | None = None
    if "samples" in record.data:
        raw_samples = record.data["samples"]
        if not isinstance(raw_samples, list):
            raise record.error(f"expected a list, got {type(raw_samples).__name__}", "samples")
        for position, sample in enumerate(raw_samples):
            if not isinstance(sample, str):
                raise record.error(
                    f"item {position} must be a string, got {type(sample).__name__}", "samples"
                )
        samples = list(raw_samples)

    task = Task(
        task_id=task_id,
        tests=tests,
        prompt=record.optional_str("prompt"),
        setup=record.optional_str("setup"),
        metadata=dict(metadata),
    )
    return task, samples


def load_completions(path: str | Path, task_ids: set[str]) -> dict[str, list[str]]:
    """Read ``{"task_id", "completion"}`` lines, grouped by task in file order.

    ``task_ids`` is the set of known tasks; a completion for anything else is
    almost always a mismatched file, so it is an error rather than ignored.
    """
    path = Path(path)
    grouped: dict[str, list[str]] = {}
    for record in _read_jsonl(path):
        task_id = record.required_str("task_id")
        if task_id not in task_ids:
            raise record.error(f"unknown task id {task_id!r}", "task_id")
        completion = record.required_str("completion")
        grouped.setdefault(task_id, []).append(completion)
    return grouped


def load_suite(
    path: str | Path, completions: str | Path | None = None
) -> tuple[list[Task], list[Sample]]:
    """Load a suite and the samples to evaluate against it.

    When ``completions`` is given it *replaces* any inline ``samples``: the
    usual workflow is one shared suite scored against many model outputs, and
    mixing in reference samples would silently inflate the score.
    """
    path = Path(path)
    tasks: list[Task] = []
    inline: dict[str, list[str]] = {}
    first_seen: dict[str, int] = {}

    for record in _read_jsonl(path):
        task, samples = _parse_task(record)
        if task.task_id in first_seen:
            raise record.error(
                f"duplicate task id {task.task_id!r} (first defined on line "
                f"{first_seen[task.task_id]})",
                "task_id",
            )
        first_seen[task.task_id] = record.line
        tasks.append(task)
        inline[task.task_id] = samples or []

    if not tasks:
        raise LoadError(path, "suite contains no tasks")

    if completions is not None:
        by_task = load_completions(completions, set(first_seen))
        source = {task.task_id: by_task.get(task.task_id, []) for task in tasks}
    else:
        source = inline

    samples_out: list[Sample] = []
    for task in tasks:
        texts = source[task.task_id]
        if not texts:
            if completions is not None:
                raise LoadError(
                    path,
                    f"task {task.task_id!r} has no completions in {completions}",
                    line=first_seen[task.task_id],
                )
            raise LoadError(
                path,
                f"task {task.task_id!r} has no samples",
                line=first_seen[task.task_id],
                field="samples",
            )
        samples_out.extend(Sample(task.task_id, i, text) for i, text in enumerate(texts))
    return tasks, samples_out
