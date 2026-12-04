"""Execution backends that run one sample in isolation and classify the outcome.

Both backends share the same process plumbing (:class:`ProcessSandbox`):
start the harness in its own session, feed it the program on stdin, drain
stdout/stderr into bounded buffers, enforce a wall-clock deadline and kill
the whole process group afterwards, so no stray child outlives its sample.
They differ only in the command line and in how a timeout is enforced.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import IO, Any, Protocol, runtime_checkable

from evalkit import _harness
from evalkit.models import ExecutionResult, Sample, Status, Task

__all__ = [
    "Cancelled",
    "DockerSandbox",
    "Limits",
    "ProcessSandbox",
    "Sandbox",
    "SandboxUnavailable",
    "SubprocessSandbox",
]

_MB = 1024 * 1024

_EXIT_STATUS = {
    _harness.EXIT_PASSED: Status.PASSED,
    _harness.EXIT_FAILED: Status.FAILED,
    _harness.EXIT_ERROR: Status.ERROR,
    _harness.EXIT_SYNTAX_ERROR: Status.SYNTAX_ERROR,
    _harness.EXIT_RESOURCE_LIMIT: Status.RESOURCE_LIMIT,
}


class SandboxUnavailable(RuntimeError):
    """The backend cannot run on this machine; the message says how to fix it."""


class Cancelled(Exception):
    """A run was aborted through its cancel event; it produced no result."""


@dataclass(frozen=True)
class Limits:
    """Resource limits applied to every sample.

    ``cpu_time_s`` defaults to just above the wall-clock timeout so that a
    busy loop is reported as a timeout, while code that forks CPU-bound
    workers to dodge the wall clock still hits a hard ceiling.
    """

    timeout_s: float = 5.0
    memory_mb: int | None = 512
    cpu_time_s: int | None = None
    file_size_mb: int | None = 16
    max_processes: int | None = 256
    max_output_bytes: int = 4096

    def __post_init__(self) -> None:
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        for name in ("memory_mb", "cpu_time_s", "file_size_mb", "max_processes"):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise ValueError(f"{name} must be at least 1 or None")
        if self.max_output_bytes < 0:
            raise ValueError("max_output_bytes must not be negative")

    @property
    def effective_cpu_time_s(self) -> int:
        return self.cpu_time_s if self.cpu_time_s is not None else math.ceil(self.timeout_s) + 1

    def harness_limits(self, *, processes: bool = True) -> dict[str, int | None]:
        """The rlimits the harness applies to itself, in the units it expects."""
        return {
            "cpu_s": self.effective_cpu_time_s,
            "memory_bytes": None if self.memory_mb is None else self.memory_mb * _MB,
            "file_size_bytes": None if self.file_size_mb is None else self.file_size_mb * _MB,
            "processes": self.max_processes if processes else None,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class Sandbox(Protocol):
    """Anything that can execute a sample and report what happened.

    Implementations must be safe to call from several threads at once and
    must raise :class:`Cancelled` promptly once ``cancel`` is set.
    """

    @property
    def name(self) -> str: ...

    @property
    def limits(self) -> Limits: ...

    def describe(self) -> dict[str, Any]: ...

    def run(
        self, task: Task, sample: Sample, cancel: threading.Event | None = None
    ) -> ExecutionResult: ...


@cache
def _harness_source() -> str:
    return files("evalkit").joinpath("_harness.py").read_text(encoding="utf-8")


class _BoundedReader:
    """Drain a pipe on a thread, keeping only the first ``limit`` bytes.

    Draining (rather than just reading the head) matters: a child blocked
    on a full pipe would otherwise stall until the timeout.
    """

    def __init__(self, stream: IO[bytes], limit: int) -> None:
        self._stream = stream
        self._limit = limit
        self._chunks: list[bytes] = []
        self._kept = 0
        self._total = 0
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        fd = self._stream.fileno()
        while chunk := os.read(fd, 65536):
            self._total += len(chunk)
            room = self._limit - self._kept
            if room > 0:
                self._chunks.append(chunk[:room])
                self._kept += min(room, len(chunk))

    def text(self, join_timeout: float = 2.0) -> str:
        # A grandchild that escaped the process group can hold the pipe open
        # forever; give up waiting rather than hang the whole run.
        self._thread.join(join_timeout)
        out = b"".join(self._chunks).decode("utf-8", errors="replace")
        if self._total > self._kept:
            out += f"\n... [truncated {self._total - self._kept} bytes]"
        return out


def _feed(stream: IO[bytes], payload: bytes) -> None:
    with contextlib.suppress(BrokenPipeError, OSError):
        stream.write(payload)
        stream.close()


def _kill_group(pgid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


class ProcessSandbox(ABC):
    """Shared plumbing for backends that launch one OS process per sample."""

    poll_interval_s = 0.05

    def __init__(self, limits: Limits | None = None) -> None:
        self._limits = limits or Limits()

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    def limits(self) -> Limits:
        return self._limits

    def describe(self) -> dict[str, Any]:
        return {"backend": self.name, "limits": self._limits.to_dict()}

    @abstractmethod
    def _command(self, workdir: Path, run_id: str) -> list[str]:
        """argv that starts the harness for one sample."""

    def _env(self) -> dict[str, str]:
        return {}

    def _prepare(self, workdir: Path) -> None:  # noqa: B027 - optional hook
        """Hook to adjust the work directory before launch."""

    def _deadline_s(self) -> float:
        return self._limits.timeout_s

    def _stop(self, proc: subprocess.Popen[bytes], run_id: str) -> None:
        _kill_group(proc.pid)

    def _classify(self, returncode: int) -> Status:
        if returncode in _EXIT_STATUS:
            return _EXIT_STATUS[returncode]
        if returncode < 0:
            # Killed by a signal we did not send: SIGXCPU, the OOM killer...
            return Status.RESOURCE_LIMIT
        return Status.ERROR

    def run(
        self, task: Task, sample: Sample, cancel: threading.Event | None = None
    ) -> ExecutionResult:
        if cancel is not None and cancel.is_set():
            raise Cancelled
        payload = json.dumps(
            {"setup": task.setup, "completion": sample.completion, "tests": task.tests}
        ).encode("utf-8")
        run_id = uuid.uuid4().hex[:12]

        with tempfile.TemporaryDirectory(prefix="evalkit-", ignore_cleanup_errors=True) as tmp:
            workdir = Path(tmp)
            (workdir / "harness.py").write_text(_harness_source(), encoding="utf-8")
            self._prepare(workdir)

            started = time.perf_counter()
            proc = subprocess.Popen(
                self._command(workdir, run_id),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=workdir,
                env=self._env(),
                start_new_session=True,
            )
            assert proc.stdin is not None
            assert proc.stdout is not None
            assert proc.stderr is not None
            stdout = _BoundedReader(proc.stdout, self._limits.max_output_bytes)
            stderr = _BoundedReader(proc.stderr, self._limits.max_output_bytes)
            threading.Thread(target=_feed, args=(proc.stdin, payload), daemon=True).start()

            outcome = self._wait(proc, started + self._deadline_s(), cancel)
            duration = time.perf_counter() - started
            if outcome != "exited":
                self._stop(proc, run_id)
            # Always sweep the group: children may outlive a harness that exited.
            _kill_group(proc.pid)
            proc.wait()
            out, err = stdout.text(), stderr.text()
            for stream in (proc.stdout, proc.stderr):
                stream.close()

        if outcome == "cancelled":
            raise Cancelled
        status = Status.TIMEOUT if outcome == "timeout" else self._classify(proc.returncode)
        return ExecutionResult(
            task_id=task.task_id,
            sample_index=sample.index,
            status=status,
            duration_s=duration,
            exit_code=proc.returncode,
            stdout=out,
            stderr=err,
        )

    def _wait(
        self, proc: subprocess.Popen[bytes], deadline: float, cancel: threading.Event | None
    ) -> str:
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return "timeout"
            try:
                proc.wait(timeout=min(self.poll_interval_s, remaining))
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    return "cancelled"
            else:
                return "exited"


class SubprocessSandbox(ProcessSandbox):
    """Run each sample in a fresh interpreter with rlimits. Fast, not a security boundary.

    The child shares the host kernel, filesystem and network with you; the
    limits stop accidents (infinite loops, runaway memory, fork storms), not
    an adversary. Use :class:`DockerSandbox` for code you do not trust.
    """

    def __init__(self, limits: Limits | None = None, python: str | None = None) -> None:
        super().__init__(limits)
        self.python = python or sys.executable

    @property
    def name(self) -> str:
        return "subprocess"

    def _command(self, workdir: Path, run_id: str) -> list[str]:
        return [
            self.python,
            "-I",
            "-B",
            str(workdir / "harness.py"),
            json.dumps(self._limits.harness_limits()),
        ]


class DockerSandbox(ProcessSandbox):
    """Run each sample in a throwaway container with no network and a read-only root.

    The harness still applies its rlimits inside the container, so statuses
    match the subprocess backend; the container's cgroup limits are the
    backstop that holds even if the code under test escapes the harness.
    Container start-up time is not charged against the sample's timeout.
    """

    def __init__(
        self,
        limits: Limits | None = None,
        image: str = "python:3.12-slim",
        cpus: float = 1.0,
        startup_grace_s: float = 5.0,
        check: bool = True,
    ) -> None:
        super().__init__(limits)
        self.image = image
        self.cpus = cpus
        self.startup_grace_s = startup_grace_s
        if check:
            self.ensure_available()

    @property
    def name(self) -> str:
        return "docker"

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "image": self.image, "cpus": self.cpus}

    @staticmethod
    def is_available() -> bool:
        try:
            DockerSandbox._check_daemon()
        except SandboxUnavailable:
            return False
        return True

    @staticmethod
    def _check_daemon() -> str:
        docker = shutil.which("docker")
        if docker is None:
            raise SandboxUnavailable(
                "Docker CLI not found on PATH. Install Docker "
                "(https://docs.docker.com/get-docker/) or use --backend subprocess."
            )
        try:
            proc = subprocess.run(
                [docker, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise SandboxUnavailable("Docker daemon did not respond within 20s.") from None
        if proc.returncode != 0:
            detail = (proc.stderr.strip().splitlines() or ["unknown error"])[-1]
            raise SandboxUnavailable(
                f"Docker is installed but the daemon is not reachable: {detail}. "
                "Start Docker or use --backend subprocess."
            )
        return docker

    def ensure_available(self) -> None:
        """Fail fast with an actionable message, and pull the image once up front.

        Pulling here rather than on first `docker run` keeps the download out
        of every sample's timeout and avoids N parallel pulls.
        """
        docker = self._check_daemon()
        inspect = subprocess.run(
            [docker, "image", "inspect", self.image],
            capture_output=True,
            check=False,
        )
        if inspect.returncode == 0:
            return
        pull = subprocess.run(
            [docker, "pull", "--quiet", self.image],
            capture_output=True,
            text=True,
            check=False,
        )
        if pull.returncode != 0:
            detail = (pull.stderr.strip().splitlines() or ["unknown error"])[-1]
            raise SandboxUnavailable(f"Could not pull Docker image {self.image!r}: {detail}")

    def _env(self) -> dict[str, str]:
        # The docker CLI needs PATH, DOCKER_HOST and friends; the container
        # itself starts with a clean environment regardless.
        return dict(os.environ)

    def _prepare(self, workdir: Path) -> None:
        # The container runs as `nobody`, which cannot read a 0700 temp dir.
        workdir.chmod(0o755)
        (workdir / "harness.py").chmod(0o644)

    def _deadline_s(self) -> float:
        return self._limits.timeout_s + self.startup_grace_s

    def _command(self, workdir: Path, run_id: str) -> list[str]:
        limits = self._limits
        argv = [
            "docker",
            "run",
            "--rm",
            "--interactive",
            f"--name=evalkit-{run_id}",
            "--network=none",
            "--read-only",
            "--tmpfs=/tmp:rw,size=64m",
            "--workdir=/tmp",
            "--user=nobody",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--cpus={self.cpus}",
            f"--pids-limit={limits.max_processes or 256}",
            f"--volume={workdir}:/sandbox:ro",
        ]
        if limits.memory_mb is not None:
            argv += [f"--memory={limits.memory_mb}m", f"--memory-swap={limits.memory_mb}m"]
        # RLIMIT_NPROC counts every process of the uid host-wide, so inside
        # Docker the per-container --pids-limit replaces it. The CPU limit
        # gets the start-up grace too, so a busy loop still ends as a timeout.
        harness_limits = limits.harness_limits(processes=False)
        harness_limits["cpu_s"] = limits.effective_cpu_time_s + math.ceil(self.startup_grace_s)
        argv += [
            self.image,
            "python",
            "-I",
            "-B",
            "/sandbox/harness.py",
            json.dumps(harness_limits),
        ]
        return argv

    def _stop(self, proc: subprocess.Popen[bytes], run_id: str) -> None:
        # Killing the CLI does not stop the container; ask the daemon.
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            subprocess.run(
                ["docker", "kill", f"evalkit-{run_id}"],
                capture_output=True,
                timeout=30,
                check=False,
            )
        _kill_group(proc.pid)

    def _classify(self, returncode: int) -> Status:
        # `docker run` reports a signal-killed container as 128 + signum;
        # 125-127 mean Docker itself failed to start the container.
        if returncode > 128:
            return Status.RESOURCE_LIMIT
        return super()._classify(returncode)
