"""Entry point that runs *inside* the sandbox.

This file is copied verbatim into each sandbox and started with
``python -I -B harness.py '<limits json>'``, so it must not import evalkit or
anything outside the standard library. The program arrives as JSON on stdin
rather than as files, so the hidden tests are never written where the code
under test could simply open them.

Exit codes are the contract with the parent process:

    0  passed           every statement ran without raising
    1  failed           an AssertionError escaped (a test failed)
    2  error            any other exception, including sys.exit()
    3  syntax error     setup, completion or tests did not compile
    4  resource limit   MemoryError, or a write beyond the file size limit
"""

from __future__ import annotations

import builtins
import errno
import io
import json
import linecache
import os
import sys
import traceback
from typing import Any

EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_ERROR = 2
EXIT_SYNTAX_ERROR = 3
EXIT_RESOURCE_LIMIT = 4

# Order matters: setup defines helpers, the completion defines the solution,
# the tests exercise it. All three share one namespace.
PARTS = ("setup", "completion", "tests")

_RLIMITS = {
    "cpu_s": "RLIMIT_CPU",
    "memory_bytes": "RLIMIT_AS",
    "file_size_bytes": "RLIMIT_FSIZE",
    "processes": "RLIMIT_NPROC",
}


def apply_limits(limits: dict[str, Any]) -> None:  # pragma: no cover - would cap the test runner
    """Lower this process's resource limits before any untrusted code runs.

    Limits are best effort: a platform may lack one (``RLIMIT_NPROC`` is not
    POSIX) or refuse it (macOS rejects most ``RLIMIT_AS`` values). Missing
    limits are reported on stderr rather than aborting the run.
    """
    import resource

    for key, name in _RLIMITS.items():
        value = limits.get(key)
        if value is None:
            continue
        which = getattr(resource, name, None)
        if which is None:
            sys.stderr.write(f"evalkit: {name} is not supported on this platform\n")
            continue
        _soft, hard = resource.getrlimit(which)
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        # For CPU the soft limit delivers a catchable SIGXCPU; the hard limit
        # one second later is the SIGKILL that cannot be ignored.
        ceiling = value + 1 if key == "cpu_s" else value
        if hard != resource.RLIM_INFINITY:
            ceiling = min(ceiling, hard)
        try:
            resource.setrlimit(which, (value, ceiling))
        except (ValueError, OSError) as exc:
            sys.stderr.write(f"evalkit: could not set {name}: {exc}\n")


def _print_user_traceback(exc: BaseException) -> None:
    """Print the traceback minus the harness's own frame, which is pure noise."""
    tb = exc.__traceback__
    traceback.print_exception(type(exc), exc, tb.tb_next if tb else None)


def execute(program: dict[str, str]) -> int:
    """Compile and run the program parts in one namespace; return an exit code."""
    compiled = []
    for part in PARTS:
        source, filename = program.get(part, ""), f"<{part}>"
        # Registering the source lets tracebacks show the failing line,
        # e.g. the exact assert, instead of just a line number.
        linecache.cache[filename] = (len(source), None, source.splitlines(True), filename)
        try:
            compiled.append(compile(source, filename, "exec"))
        except (SyntaxError, ValueError):
            traceback.print_exc(limit=0)
            return EXIT_SYNTAX_ERROR

    namespace: dict[str, Any] = {"__name__": "__main__", "__builtins__": builtins}
    try:
        for code in compiled:
            exec(code, namespace)
    except AssertionError as exc:
        _print_user_traceback(exc)
        return EXIT_FAILED
    except MemoryError:
        sys.stderr.write("MemoryError: memory limit exceeded\n")
        return EXIT_RESOURCE_LIMIT
    except SystemExit as exc:
        # Otherwise `sys.exit(0)` in a completion would count as a pass.
        sys.stderr.write(f"evalkit: code under test called sys.exit({exc.code!r})\n")
        return EXIT_ERROR
    except OSError as exc:
        _print_user_traceback(exc)
        return EXIT_RESOURCE_LIMIT if exc.errno == errno.EFBIG else EXIT_ERROR
    except BaseException as exc:
        _print_user_traceback(exc)
        return EXIT_ERROR
    return EXIT_PASSED


def main() -> None:  # pragma: no cover - runs only inside the sandbox
    limits = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    program = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    sys.stdin.close()
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    apply_limits(limits)
    code = execute(program)
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        # Skip atexit hooks and non-daemon threads the code under test may
        # have left behind; either could hang the exit or change the status.
        os._exit(code)


if __name__ == "__main__":  # pragma: no cover
    main()
