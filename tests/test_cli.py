from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from evalkit import __version__
from evalkit import cli as cli_module
from evalkit.cli import main
from evalkit.sandbox import SandboxUnavailable
from tests.conftest import EXAMPLES, task_row
from tests.test_sandbox import wait_dead

Make = Callable[..., Path]

GOOD = "def add(a, b):\n    return a + b\n"
BAD = "def add(a, b):\n    return a - b\n"


@pytest.fixture
def suite(jsonl: Make) -> Path:
    return jsonl(
        [
            task_row("t1", samples=[GOOD, BAD], metadata={"difficulty": "easy"}),
            task_row("t2", samples=[BAD, BAD], metadata={"difficulty": "hard"}),
        ]
    )


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.strip() == f"evalkit {__version__}"


def test_help_documents_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["run", "--help"])
    out = capsys.readouterr().out
    assert "--fail-under" in out
    assert "exit codes:" in out
    assert "130" in out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["run"],
        ["run", "s.jsonl", "-k", "0"],
        ["run", "s.jsonl", "--workers", "x"],
        ["run", "s.jsonl", "--timeout", "-1"],
        ["run", "s.jsonl", "--timeout", "abc"],
        ["run", "s.jsonl", "--fail-under", "1.5"],
        ["run", "s.jsonl", "--fail-under", "half"],
        ["run", "s.jsonl", "--backend", "vm"],
    ],
)
def test_usage_errors_exit_2(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code == 2
    capsys.readouterr()


def test_validate_ok(suite: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", str(suite)]) == 0
    assert capsys.readouterr().out == f"{suite}: OK (2 tasks, 4 samples)\n"


def test_validate_examples(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", str(EXAMPLES / "basic_suite.jsonl")]) == 0
    comps = EXAMPLES / "completions.jsonl"
    assert main(["validate", str(EXAMPLES / "basic_suite.jsonl"), "--completions", str(comps)]) == 0
    assert "OK (10 tasks, 20 samples)" in capsys.readouterr().out


def test_validate_reports_loader_errors(jsonl: Make, capsys: pytest.CaptureFixture[str]) -> None:
    path = jsonl([task_row("a"), task_row("a")])
    assert main(["validate", str(path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"evalkit: error: {path}:2: duplicate task id 'a'")


@pytest.mark.parametrize("field", ["setup", "tests"])
def test_validate_compiles_setup_and_tests(
    jsonl: Make, field: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = jsonl([task_row("a", **{field: "def broken("})])
    assert main(["validate", str(path)]) == 2
    assert f"task 'a': {field} does not compile" in capsys.readouterr().err


def test_run_writes_all_reports(
    suite: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, html, md = tmp_path / "r.json", tmp_path / "sub" / "r.html", tmp_path / "r.md"
    code = main(
        [
            "run",
            str(suite),
            "-k",
            "2",
            "--workers",
            "2",
            "--group-by",
            "difficulty",
            "--out",
            str(out),
            "--html",
            str(html),
            "--markdown",
            str(md),
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "pass@1" in captured.out
    assert "pass@2" in captured.out
    assert f"wrote {out}" in captured.err

    data = json.loads(out.read_text())
    assert data["config"]["ks"] == [1, 2]
    assert data["config"]["suite"] == str(suite)
    assert data["config"]["completions"] is None
    assert data["config"]["limits"]["timeout_s"] == 5.0
    assert data["summary"]["pass@1"] == pytest.approx(0.25)
    assert data["summary"]["pass@2"] == pytest.approx(0.5)
    assert set(data["groups"]["difficulty"]) == {"easy", "hard"}
    assert html.read_text().startswith("<!DOCTYPE html>")
    assert md.read_text().startswith("## evalkit results")


def test_run_quiet(suite: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", str(suite), "-q", "--no-progress"]) == 0
    assert capsys.readouterr().out == ""


def test_run_with_completions(suite: Path, jsonl: Make, capsys: pytest.CaptureFixture[str]) -> None:
    comps = jsonl(
        [{"task_id": "t1", "completion": GOOD}, {"task_id": "t2", "completion": GOOD}],
        name="model.jsonl",
    )
    assert main(["run", str(suite), "--completions", str(comps), "--fail-under", "1.0"]) == 0
    assert "100.0%" in capsys.readouterr().out


@pytest.mark.parametrize(("threshold", "expected"), [("0.25", 0), ("0.2", 0), ("0.3", 1)])
def test_fail_under(
    suite: Path, threshold: str, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", str(suite), "-q", "--fail-under", threshold]) == expected
    err = capsys.readouterr().err
    assert ("below --fail-under" in err) is bool(expected)


def test_run_invalid_suite(jsonl: Make, capsys: pytest.CaptureFixture[str]) -> None:
    path = jsonl(["{oops"])
    assert main(["run", str(path)]) == 2
    assert "invalid JSON" in capsys.readouterr().err


def test_run_docker_unavailable(
    suite: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable(self: object, *args: object, **kwargs: object) -> None:
        raise SandboxUnavailable("Docker CLI not found on PATH.")

    monkeypatch.setattr(cli_module.DockerSandbox, "__init__", unavailable)
    assert main(["run", str(suite), "--backend", "docker"]) == 3
    assert "Docker CLI not found" in capsys.readouterr().err


def test_run_selects_docker_backend(suite: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_init(self: cli_module.DockerSandbox, limits: object, image: str) -> None:
        seen.update(limits=limits, image=image)
        raise SandboxUnavailable("stop here")

    monkeypatch.setattr(cli_module.DockerSandbox, "__init__", fake_init)
    argv = ["run", str(suite), "--backend", "docker", "--docker-image", "img:1"]
    assert main([*argv, "--timeout", "2", "--memory-mb", "64"]) == 3
    assert seen["image"] == "img:1"
    assert seen["limits"] == cli_module.Limits(timeout_s=2.0, memory_mb=64)


def test_report_command_formats(
    suite: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = tmp_path / "r.json"
    assert main(["run", str(suite), "-q", "--out", str(results)]) == 0
    capsys.readouterr()

    assert main(["report", str(results)]) == 0
    assert "pass@1" in capsys.readouterr().out
    assert main(["report", str(results), "--format", "markdown"]) == 0
    assert capsys.readouterr().out.startswith("## evalkit results")
    assert main(["report", str(results), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] == 1
    html = tmp_path / "out.html"
    assert main(["report", str(results), "--format", "html", "-o", str(html)]) == 0
    assert html.read_text().startswith("<!DOCTYPE html>")


def test_report_command_bad_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["report", str(tmp_path / "missing.json")]) == 2
    assert "file not found" in capsys.readouterr().err


def test_compare_command(
    suite: Path, jsonl: Make, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    comps = jsonl(
        [{"task_id": "t1", "completion": BAD}, {"task_id": "t2", "completion": GOOD}],
        name="model.jsonl",
    )
    assert main(["run", str(suite), "-q", "--out", str(a)]) == 0
    assert main(["run", str(suite), "-q", "--completions", str(comps), "--out", str(b)]) == 0
    capsys.readouterr()

    assert main(["compare", str(a), str(b)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("pass@1: 25.0% -> 50.0% (+25.0 pts)")
    assert "Regressions (1):" in out
    assert "Improvements (1):" in out

    assert main(["compare", str(a), str(b), "--format", "markdown", "--fail-on-regression"]) == 1
    assert "### Regressions (1)" in capsys.readouterr().out
    assert main(["compare", str(b), str(b), "--fail-on-regression"]) == 0
    capsys.readouterr()
    assert main(["compare", str(a), str(b), "-k", "5"]) == 2
    assert "has no pass@5" in capsys.readouterr().err


def test_examples_produce_the_documented_statuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The example suite deliberately covers every outcome; pin each one down."""
    out = tmp_path / "r.json"
    html = tmp_path / "r.html"
    argv = ["run", str(EXAMPLES / "basic_suite.jsonl"), "-k", "1", "-k", "5"]
    assert main([*argv, "--out", str(out), "--html", str(html), "--fail-under", "0.3"]) == 0
    capsys.readouterr()
    data = json.loads(out.read_text())
    statuses = {(r["task_id"], r["sample_index"]): r["status"] for r in data["results"]}
    expected = {
        ("fizzbuzz", 2): "failed",
        ("fizzbuzz", 3): "syntax_error",
        ("fizzbuzz", 4): "error",
        ("reverse_words", 3): "timeout",
        ("is_palindrome", 2): "resource_limit",
        ("two_sum", 3): "timeout",
        ("two_sum", 4): "error",
        ("fibonacci", 2): "resource_limit",
        ("fibonacci", 4): "error",
        ("run_length_encoding", 3): "resource_limit",
        ("merge_intervals", 4): "syntax_error",
        ("word_frequency", 4): "syntax_error",
    }
    for key, status in expected.items():
        assert statuses[key] == status, key
    assert data["summary"]["status_counts"] == {
        "passed": 23,
        "failed": 13,
        "error": 5,
        "syntax_error": 4,
        "timeout": 2,
        "resource_limit": 3,
    }
    assert data["summary"]["pass@1"] == pytest.approx(0.46)
    assert data["summary"]["pass@5"] == pytest.approx(1.0)
    assert "resource_limit" in html.read_text()


def test_ctrl_c_writes_partial_report(jsonl: Make, tmp_path: Path) -> None:
    """End to end: SIGINT the real CLI mid-run; it must exit 130 and leave a report."""
    pids = tmp_path / "pids"
    pids.mkdir()
    loop = (
        "import os\n"
        f"open(os.path.join({str(pids)!r}, str(os.getpid())), 'w').close()\n"
        "while True:\n    pass\n"
    )
    suite = jsonl([task_row("fast"), task_row("slow", samples=[loop, loop])])
    out = tmp_path / "partial.json"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "evalkit",
            "run",
            str(suite),
            "--timeout",
            "60",
            "--workers",
            "3",
            "--out",
            str(out),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    time.sleep(2.0)  # long enough for the fast sample to finish
    started = time.monotonic()
    proc.send_signal(signal.SIGINT)
    stdout, stderr = proc.communicate(timeout=20)
    assert time.monotonic() - started < 10, "did not stop promptly"
    assert proc.returncode == 130, stderr
    assert "interrupted: writing partial report" in stderr
    assert "INTERRUPTED" in stdout

    data = json.loads(out.read_text())
    assert data["interrupted"] is True
    assert [(r["task_id"], r["status"]) for r in data["results"]] == [("fast", "passed")]

    started_pids = [int(p.name) for p in pids.iterdir()]
    assert len(started_pids) == 2
    for pid in started_pids:
        assert wait_dead(pid), f"sandbox process {pid} survived Ctrl+C"
