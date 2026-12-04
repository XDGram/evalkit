"""Command-line interface: ``evalkit run | validate | report | compare``.

Exit codes are part of the interface so that evalkit can gate CI:

    0    success
    1    quality gate failed (--fail-under, or compare --fail-on-regression)
    2    invalid input: bad arguments, suite, completions or results file
    3    the sandbox backend is unavailable (for example Docker is not running)
    130  interrupted with Ctrl+C (a partial report is still written)
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from evalkit._version import __version__
from evalkit.loader import LoadError, load_suite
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
from evalkit.runner import EvalReport, RunInterrupted, run_suite
from evalkit.sandbox import DockerSandbox, Limits, Sandbox, SandboxUnavailable, SubprocessSandbox

EXIT_OK = 0
EXIT_GATE_FAILED = 1
EXIT_INVALID_INPUT = 2
EXIT_SANDBOX_UNAVAILABLE = 3
EXIT_INTERRUPTED = 130

_EPILOG = """\
exit codes:
  0    success
  1    quality gate failed (--fail-under, compare --fail-on-regression)
  2    invalid input (arguments, suite, completions or results file)
  3    sandbox backend unavailable (e.g. Docker not running)
  130  interrupted with Ctrl+C; a partial report is still written
"""


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {text!r}") from None
    if not value > 0:
        raise argparse.ArgumentTypeError(f"must be positive, got {text}")
    return value


def _fraction(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {text!r}") from None
    if not 0.0 <= value <= 1.0:
        raise argparse.ArgumentTypeError(f"must be between 0 and 1, got {text}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evalkit",
        description="Run model-generated code against hidden unit tests and report pass@k.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"evalkit {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    run = commands.add_parser(
        "run",
        help="execute a suite and report pass@k",
        description="Execute every sample of a suite in a sandbox and report pass@k.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    run.add_argument("suite", type=Path, help="task suite (JSONL)")
    run.add_argument(
        "--completions",
        type=Path,
        metavar="FILE",
        help="completions JSONL ({task_id, completion} per line); replaces inline samples",
    )
    run.add_argument(
        "-k",
        dest="ks",
        type=_positive_int,
        action="append",
        metavar="K",
        help="report pass@K; repeat for several values (default: 1). pass@1 is always included",
    )
    run.add_argument(
        "--workers",
        type=_positive_int,
        default=os.cpu_count() or 1,
        help="parallel samples (default: CPU count, %(default)s here)",
    )
    run.add_argument(
        "--timeout",
        type=_positive_float,
        default=5.0,
        metavar="SECONDS",
        help="wall-clock limit per sample (default: %(default)s)",
    )
    run.add_argument(
        "--memory-mb",
        type=_positive_int,
        default=512,
        metavar="MB",
        help="address-space limit per sample (default: %(default)s)",
    )
    run.add_argument(
        "--backend",
        choices=["subprocess", "docker"],
        default="subprocess",
        help="sandbox backend (default: %(default)s); use docker for untrusted code",
    )
    run.add_argument(
        "--docker-image",
        default="python:3.12-slim",
        metavar="IMAGE",
        help="image for --backend docker (default: %(default)s)",
    )
    run.add_argument(
        "--group-by",
        action="append",
        default=[],
        metavar="KEY",
        help="also report pass@k grouped by this metadata key; repeatable",
    )
    run.add_argument("--out", type=Path, metavar="FILE", help="write the JSON report here")
    run.add_argument("--html", type=Path, metavar="FILE", help="write the HTML report here")
    run.add_argument(
        "--markdown", type=Path, metavar="FILE", help="write the Markdown summary here"
    )
    run.add_argument(
        "--fail-under",
        type=_fraction,
        metavar="RATE",
        help="exit 1 if pass@1 is below RATE (0-1); use to gate CI",
    )
    run.add_argument(
        "--no-progress", action="store_true", help="hide the progress line even on a terminal"
    )
    run.add_argument("-q", "--quiet", action="store_true", help="do not print the summary")

    validate = commands.add_parser(
        "validate",
        help="check a suite (and completions) without running anything",
        description="Check JSONL syntax and fields, and that setup and tests compile.",
    )
    validate.add_argument("suite", type=Path)
    validate.add_argument("--completions", type=Path, metavar="FILE")

    report = commands.add_parser(
        "report",
        help="render a saved JSON report in another format",
        description="Render a results file produced by `evalkit run --out`.",
    )
    report.add_argument("results", type=Path)
    report.add_argument(
        "--format",
        choices=["text", "markdown", "html", "json"],
        default="text",
        help="output format (default: %(default)s)",
    )
    report.add_argument("-o", "--output", type=Path, metavar="FILE", help="write to FILE")

    compare = commands.add_parser(
        "compare",
        help="show per-task regressions and improvements between two runs",
        description="Compare two results files task by task on pass@k.",
    )
    compare.add_argument("before", type=Path, help="baseline results JSON")
    compare.add_argument("after", type=Path, help="candidate results JSON")
    compare.add_argument("-k", type=_positive_int, default=1, help="compare pass@K (default: 1)")
    compare.add_argument("--format", choices=["text", "markdown"], default="text")
    compare.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="exit 1 if any task regressed",
    )
    return parser


def _error(message: str) -> None:
    print(f"evalkit: error: {message}", file=sys.stderr)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_outputs(args: argparse.Namespace, report: EvalReport) -> None:
    for path, render in ((args.out, to_json), (args.html, to_html), (args.markdown, to_markdown)):
        if path is not None:
            _write(path, render(report))
            print(f"wrote {path}", file=sys.stderr)


def _make_sandbox(args: argparse.Namespace) -> Sandbox:
    limits = Limits(timeout_s=args.timeout, memory_mb=args.memory_mb)
    if args.backend == "docker":
        return DockerSandbox(limits, image=args.docker_image)
    return SubprocessSandbox(limits)


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        tasks, samples = load_suite(args.suite, args.completions)
    except LoadError as exc:
        _error(str(exc))
        return EXIT_INVALID_INPUT
    try:
        sandbox = _make_sandbox(args)
    except SandboxUnavailable as exc:
        _error(str(exc))
        return EXIT_SANDBOX_UNAVAILABLE

    config = {
        "suite": str(args.suite),
        "completions": None if args.completions is None else str(args.completions),
    }
    try:
        report = run_suite(
            tasks,
            samples,
            sandbox=sandbox,
            ks=sorted({1, *(args.ks or [])}),
            workers=args.workers,
            group_by=args.group_by,
            progress=False if args.no_progress else None,
            config=config,
        )
    except RunInterrupted as exc:
        print("\ninterrupted: writing partial report", file=sys.stderr)
        if not args.quiet:
            print(format_summary(exc.report), end="")
        _write_outputs(args, exc.report)
        return EXIT_INTERRUPTED

    if not args.quiet:
        print(format_summary(report), end="")
    _write_outputs(args, report)

    if args.fail_under is not None:
        rate = report.summary.get("pass@1") or 0.0
        if rate < args.fail_under:
            _error(f"pass@1 {rate:.3f} is below --fail-under {args.fail_under:.3f}")
            return EXIT_GATE_FAILED
    return EXIT_OK


def _cmd_validate(args: argparse.Namespace) -> int:
    try:
        tasks, samples = load_suite(args.suite, args.completions)
    except LoadError as exc:
        _error(str(exc))
        return EXIT_INVALID_INPUT
    # Setup and tests are written by the suite author, so a syntax error
    # there is a suite bug that would otherwise score every sample as wrong.
    for task in tasks:
        for field in ("setup", "tests"):
            try:
                compile(getattr(task, field), f"<{task.task_id}:{field}>", "exec")
            except (SyntaxError, ValueError) as exc:
                _error(f"{args.suite}: task {task.task_id!r}: {field} does not compile: {exc}")
                return EXIT_INVALID_INPUT
    print(f"{args.suite}: OK ({len(tasks)} tasks, {len(samples)} samples)")
    return EXIT_OK


def _cmd_report(args: argparse.Namespace) -> int:
    try:
        report = load_report(args.results)
    except ReportError as exc:
        _error(str(exc))
        return EXIT_INVALID_INPUT
    render = {
        "text": format_summary,
        "markdown": to_markdown,
        "html": to_html,
        "json": to_json,
    }[args.format]
    text = render(report)
    if args.output is not None:
        _write(args.output, text)
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(text, end="")
    return EXIT_OK


def _cmd_compare(args: argparse.Namespace) -> int:
    try:
        cmp = compare_reports(load_report(args.before), load_report(args.after), k=args.k)
    except ReportError as exc:
        _error(str(exc))
        return EXIT_INVALID_INPUT
    print(format_comparison(cmp, markdown=args.format == "markdown"), end="")
    if args.fail_on_regression and cmp.regressions:
        return EXIT_GATE_FAILED
    return EXIT_OK


_COMMANDS = {
    "run": _cmd_run,
    "validate": _cmd_validate,
    "report": _cmd_report,
    "compare": _cmd_compare,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the exit code instead of exiting so tests can call it."""
    args = build_parser().parse_args(argv)
    return _COMMANDS[args.command](args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
