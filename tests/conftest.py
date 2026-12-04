from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "examples"


def write_lines(path: Path, rows: Iterable[Any]) -> Path:
    """Write rows as JSONL; strings are written verbatim so tests can inject bad lines."""
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def jsonl(tmp_path: Path) -> Callable[..., Path]:
    def make(rows: Iterable[Any], name: str = "suite.jsonl") -> Path:
        return write_lines(tmp_path / name, rows)

    return make


def task_row(task_id: str = "add", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "task_id": task_id,
        "prompt": "Write add(a, b).",
        "tests": "assert add(1, 2) == 3",
        "samples": ["def add(a, b):\n    return a + b\n"],
    }
    row.update(overrides)
    return row
