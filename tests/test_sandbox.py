from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from evalkit import sandbox as sandbox_module
from evalkit.models import Sample, Status, Task
from evalkit.sandbox import (
    Cancelled,
    DockerSandbox,
    Limits,
    Sandbox,
    SandboxUnavailable,
    SubprocessSandbox,
)

ADD = Task("add", tests="assert add(2, 3) == 5", setup="OFFSET = 0")

CASES = {
    "pass": ("def add(a, b):\n    return a + b + OFFSET\n", Status.PASSED, 0),
    "fail": ("def add(a, b):\n    return a - b\n", Status.FAILED, 1),
    "error": ("def add(a, b):\n    raise KeyError('boom')\n", Status.ERROR, 2),
    "syntax": ("def add(a, b)\n    return a + b\n", Status.SYNTAX_ERROR, 3),
    "memory": ("def add(a, b):\n    x = [0] * 10**10\n    return 5\n", Status.RESOURCE_LIMIT, 4),
    "sys_exit": ("import sys\nsys.exit(0)\n", Status.ERROR, 2),
}


def run(code: str, sb: Sandbox | None = None, task: Task = ADD) -> Any:
    sb = sb or SubprocessSandbox(Limits(timeout_s=5))
    return sb.run(task, Sample(task.task_id, 0, code))


def pid_alive(pid: int) -> bool:
    """True unless the process is gone or a zombie (containers may not reap orphans)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in {"Z", "X"}


def wait_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("case", sorted(CASES))
def test_statuses(case: str) -> None:
    code, status, exit_code = CASES[case]
    result = run(code)
    assert result.status is status, result.stderr
    assert result.exit_code == exit_code
    assert result.task_id == "add"
    assert result.sample_index == 0
    assert result.duration_s > 0


def test_failure_output_is_captured() -> None:
    assert "AssertionError" in run(CASES["fail"][0]).stderr
    assert "KeyError: 'boom'" in run(CASES["error"][0]).stderr
    assert "SyntaxError" in run(CASES["syntax"][0]).stderr
    assert "sys.exit(0)" in run(CASES["sys_exit"][0]).stderr


def test_syntax_error_in_tests_is_reported() -> None:
    task = Task("t", tests="assert (")
    assert run("x = 1", task=task).status is Status.SYNTAX_ERROR


def test_timeout_kills_infinite_loop() -> None:
    started = time.monotonic()
    result = run("while True:\n    pass\n", SubprocessSandbox(Limits(timeout_s=0.5)))
    assert result.status is Status.TIMEOUT
    assert 0.5 <= result.duration_s < 2
    assert time.monotonic() - started < 4


def test_cpu_limit_is_a_resource_limit() -> None:
    sb = SubprocessSandbox(Limits(timeout_s=10, cpu_time_s=1))
    result = run("while True:\n    pass\n", sb)
    assert result.status is Status.RESOURCE_LIMIT
    assert result.exit_code is not None
    assert result.exit_code < 0


def test_file_size_limit() -> None:
    code = "with open('big.bin', 'wb') as f:\n    f.write(b'x' * (4 * 1024 * 1024))\n"
    result = run(code, SubprocessSandbox(Limits(file_size_mb=1)))
    assert result.status is Status.RESOURCE_LIMIT
    assert "File too large" in result.stderr


def test_stdout_and_stderr_capture() -> None:
    code = (
        "import sys\n"
        "print('hello out')\n"
        "print('hello err', file=sys.stderr)\n"
        "add = lambda a, b: 5\n"
    )
    result = run(code)
    assert result.status is Status.PASSED
    assert result.stdout == "hello out\n"
    assert result.stderr == "hello err\n"


def test_output_is_truncated() -> None:
    code = "print('a' * 100_000)\nadd = lambda a, b: 5\n"
    result = run(code, SubprocessSandbox(Limits(max_output_bytes=4096)))
    assert result.status is Status.PASSED
    head, _, tail = result.stdout.partition("\n... [truncated ")
    assert head == "a" * 4096
    assert tail == f"{100_001 - 4096} bytes]"


def test_non_utf8_output_does_not_crash() -> None:
    code = "import sys\nsys.stdout.buffer.write(b'\\xff\\xfe ok')\nadd = lambda a, b: 5\n"
    result = run(code)
    assert result.status is Status.PASSED
    assert result.stdout.endswith(" ok")


def test_environment_is_empty_and_isolated() -> None:
    code = (
        "import os, sys\n"
        "assert 'PATH' not in os.environ and 'HOME' not in os.environ, dict(os.environ)\n"
        "assert sys.flags.isolated and sys.flags.dont_write_bytecode\n"
        "assert sorted(os.listdir('.')) == ['harness.py'], os.listdir('.')\n"
        "add = lambda a, b: 5\n"
    )
    result = run(code)
    assert result.status is Status.PASSED, result.stderr


def test_sandbox_dir_is_removed() -> None:
    code = "import os\nprint(os.getcwd())\nadd = lambda a, b: 5\n"
    workdir = run(code).stdout.strip()
    assert workdir
    assert not os.path.exists(workdir)


@pytest.mark.parametrize("main_loops", [True, False])
def test_process_group_is_killed(main_loops: bool) -> None:
    code = (
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(1000)'])\n"
        "print(child.pid, flush=True)\n"
        "add = lambda a, b: 5\n"
    )
    if main_loops:
        code += "while True:\n    pass\n"
    result = run(code, SubprocessSandbox(Limits(timeout_s=1)))
    assert result.status is (Status.TIMEOUT if main_loops else Status.PASSED)
    pid = int(result.stdout.split()[0])
    assert wait_dead(pid), f"child {pid} survived the sandbox"


def test_cancel_stops_a_running_sample() -> None:
    cancel = threading.Event()
    sb = SubprocessSandbox(Limits(timeout_s=30))
    errors: list[BaseException] = []

    def target() -> None:
        try:
            run_result = sb.run(ADD, Sample("add", 0, "while True:\n    pass\n"), cancel)
            errors.append(AssertionError(f"expected Cancelled, got {run_result}"))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=target)
    started = time.monotonic()
    thread.start()
    time.sleep(0.3)
    cancel.set()
    thread.join(5)
    assert not thread.is_alive()
    assert time.monotonic() - started < 3
    assert len(errors) == 1
    assert isinstance(errors[0], Cancelled)


def test_already_cancelled_does_not_start() -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        SubprocessSandbox().run(ADD, Sample("add", 0, "x"), cancel)


def test_sandboxes_satisfy_protocol() -> None:
    assert isinstance(SubprocessSandbox(), Sandbox)
    assert isinstance(DockerSandbox(check=False), Sandbox)


def test_describe() -> None:
    desc = SubprocessSandbox(Limits(timeout_s=3)).describe()
    assert desc["backend"] == "subprocess"
    assert desc["limits"]["timeout_s"] == 3
    docker = DockerSandbox(image="python:3.11-slim", check=False).describe()
    assert docker["backend"] == "docker"
    assert docker["image"] == "python:3.11-slim"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_s": 0},
        {"memory_mb": 0},
        {"cpu_time_s": 0},
        {"file_size_mb": -1},
        {"max_processes": 0},
        {"max_output_bytes": -1},
    ],
)
def test_limits_validation(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must"):
        Limits(**kwargs)


def test_limits_harness_view() -> None:
    limits = Limits(timeout_s=2.5, memory_mb=256, file_size_mb=None, max_processes=8)
    assert limits.harness_limits() == {
        "cpu_s": 4,
        "memory_bytes": 256 * 1024 * 1024,
        "file_size_bytes": None,
        "processes": 8,
    }
    assert limits.harness_limits(processes=False)["processes"] is None
    assert Limits(cpu_time_s=7).effective_cpu_time_s == 7


# --- Docker -----------------------------------------------------------------


def test_docker_command_hardening(tmp_path: Path) -> None:
    sb = DockerSandbox(Limits(memory_mb=128, max_processes=32), check=False)
    argv = sb._command(tmp_path, "abc")
    for flag in (
        "--rm",
        "--network=none",
        "--read-only",
        "--user=nobody",
        "--memory=128m",
        "--pids-limit=32",
        "--cpus=1.0",
        "--cap-drop=ALL",
        f"--volume={tmp_path}:/sandbox:ro",
    ):
        assert flag in argv
    assert "shell" not in " ".join(argv)


def test_docker_exit_code_mapping() -> None:
    sb = DockerSandbox(check=False)
    assert sb._classify(0) is Status.PASSED
    assert sb._classify(3) is Status.SYNTAX_ERROR
    assert sb._classify(137) is Status.RESOURCE_LIMIT
    assert sb._classify(125) is Status.ERROR
    assert SubprocessSandbox()._classify(-9) is Status.RESOURCE_LIMIT
    assert SubprocessSandbox()._classify(99) is Status.ERROR


def test_docker_missing_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_module.shutil, "which", lambda _: None)
    with pytest.raises(SandboxUnavailable, match="Docker CLI not found"):
        DockerSandbox()
    assert DockerSandbox.is_available() is False


def _fake_run(returncode: int, stderr: str = "") -> Any:
    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, returncode, "", stderr)

    return fake


def test_docker_daemon_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_module.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(
        sandbox_module.subprocess, "run", _fake_run(1, "Cannot connect to the Docker daemon")
    )
    with pytest.raises(SandboxUnavailable, match="daemon is not reachable: Cannot connect"):
        DockerSandbox()


def test_docker_daemon_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(argv: list[str], **_: Any) -> None:
        raise subprocess.TimeoutExpired(argv, 20)

    monkeypatch.setattr(sandbox_module.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(sandbox_module.subprocess, "run", hang)
    with pytest.raises(SandboxUnavailable, match="did not respond"):
        DockerSandbox()


def test_docker_pull_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        failing = argv[1] in {"image", "pull"}
        return subprocess.CompletedProcess(argv, int(failing), "", "manifest unknown")

    monkeypatch.setattr(sandbox_module.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(sandbox_module.subprocess, "run", fake)
    with pytest.raises(SandboxUnavailable, match="Could not pull Docker image 'nope:1'"):
        DockerSandbox(image="nope:1")
    assert [c[1] for c in calls] == ["info", "image", "pull"]


docker_only = pytest.mark.skipif(not DockerSandbox.is_available(), reason="Docker not available")


@pytest.fixture(scope="module")
def docker_sandbox() -> DockerSandbox:
    return DockerSandbox(Limits(timeout_s=3, memory_mb=256), startup_grace_s=10)


@docker_only
@pytest.mark.docker
@pytest.mark.parametrize("case", sorted(CASES))
def test_docker_statuses(docker_sandbox: DockerSandbox, case: str) -> None:
    code, status, _ = CASES[case]
    result = run(code, docker_sandbox)
    assert result.status is status, result.stderr


@docker_only
@pytest.mark.docker
def test_docker_timeout_removes_container(docker_sandbox: DockerSandbox) -> None:
    result = run("while True:\n    pass\n", DockerSandbox(Limits(timeout_s=1), startup_grace_s=3))
    assert result.status is Status.TIMEOUT
    ps = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", "name=evalkit-"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert ps.stdout.strip() == ""


@docker_only
@pytest.mark.docker
def test_docker_has_no_network_and_read_only_root(docker_sandbox: DockerSandbox) -> None:
    code = (
        "import socket, os\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=2)\n"
        "    raise SystemError('network reachable')\n"
        "except OSError:\n"
        "    pass\n"
        "try:\n"
        "    open('/sandbox/x', 'w')\n"
        "    raise SystemError('mount writable')\n"
        "except OSError:\n"
        "    pass\n"
        "assert os.getuid() == 65534\n"
        "add = lambda a, b: 5\n"
    )
    result = run(code, docker_sandbox)
    assert result.status is Status.PASSED, result.stderr
