"""evalkit: run model-generated code against hidden tests and report pass@k."""

from evalkit._version import __version__
from evalkit.loader import LoadError, load_completions, load_suite
from evalkit.metrics import TaskStats, compute_metrics, pass_at_k
from evalkit.models import ExecutionResult, Sample, Status, Task
from evalkit.runner import EvalReport, Progress, RunInterrupted, run_suite
from evalkit.sandbox import (
    Cancelled,
    DockerSandbox,
    Limits,
    Sandbox,
    SandboxUnavailable,
    SubprocessSandbox,
)

__all__ = [
    "Cancelled",
    "DockerSandbox",
    "EvalReport",
    "ExecutionResult",
    "Limits",
    "LoadError",
    "Progress",
    "RunInterrupted",
    "Sample",
    "Sandbox",
    "SandboxUnavailable",
    "Status",
    "SubprocessSandbox",
    "Task",
    "TaskStats",
    "__version__",
    "compute_metrics",
    "load_completions",
    "load_suite",
    "pass_at_k",
    "run_suite",
]
