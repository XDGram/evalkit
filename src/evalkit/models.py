"""Core value types shared by every stage of the pipeline.

They are deliberately plain, immutable dataclasses: results cross thread
boundaries and get serialised to JSON, so nothing here holds a live resource.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Status(str, Enum):
    """Outcome of running one sample against its task's tests.

    Inherits from ``str`` so values serialise to JSON and compare equal to
    their plain-string form without extra glue.
    """

    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SYNTAX_ERROR = "syntax_error"
    TIMEOUT = "timeout"
    RESOURCE_LIMIT = "resource_limit"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Task:
    """A problem with hidden tests.

    ``setup`` runs before the completion and ``tests`` after it, all in one
    namespace, so tests can call whatever the completion defines.
    """

    task_id: str
    tests: str
    prompt: str = ""
    setup: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Sample:
    """One model completion for a task; ``index`` is its position within the task."""

    task_id: str
    index: int
    completion: str


@dataclass(frozen=True)
class ExecutionResult:
    """What happened when one sample ran in a sandbox."""

    task_id: str
    sample_index: int
    status: Status
    duration_s: float
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""

    @property
    def passed(self) -> bool:
        return self.status is Status.PASSED

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "sample_index": self.sample_index,
            "status": self.status.value,
            "duration_s": round(self.duration_s, 6),
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExecutionResult:
        return cls(
            task_id=str(data["task_id"]),
            sample_index=int(data["sample_index"]),
            status=Status(data["status"]),
            duration_s=float(data["duration_s"]),
            exit_code=None if data.get("exit_code") is None else int(data["exit_code"]),
            stdout=str(data.get("stdout", "")),
            stderr=str(data.get("stderr", "")),
        )
