"""In-process tests of the harness logic; the sandbox tests cover it end to end."""

from __future__ import annotations

import ast
import errno
import sys
from pathlib import Path

import pytest

from evalkit import _harness


def program(completion: str, tests: str = "assert f() == 1", setup: str = "") -> dict[str, str]:
    return {"setup": setup, "completion": completion, "tests": tests}


@pytest.mark.parametrize(
    ("completion", "expected"),
    [
        ("def f(): return 1", _harness.EXIT_PASSED),
        ("def f(): return 2", _harness.EXIT_FAILED),
        ("def f(): raise RuntimeError", _harness.EXIT_ERROR),
        ("def f(: return 1", _harness.EXIT_SYNTAX_ERROR),
        ("x = '\\0'\nexec('a\\0b')", _harness.EXIT_ERROR),
        ("def f(): raise MemoryError", _harness.EXIT_RESOURCE_LIMIT),
        ("raise SystemExit(0)", _harness.EXIT_ERROR),
        ("def f(): raise KeyboardInterrupt", _harness.EXIT_ERROR),
        (f"def f(): raise OSError({errno.EFBIG}, 'File too large')", _harness.EXIT_RESOURCE_LIMIT),
        (f"def f(): raise OSError({errno.ENOENT}, 'nope')", _harness.EXIT_ERROR),
    ],
)
def test_execute_exit_codes(
    completion: str, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _harness.execute(program(completion)) == expected
    capsys.readouterr()


def test_null_byte_in_source_is_a_syntax_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert _harness.execute(program("x = 1\0")) == _harness.EXIT_SYNTAX_ERROR
    assert "null bytes" in capsys.readouterr().err


def test_parts_share_one_namespace() -> None:
    code = _harness.execute(
        program("def f(): return helper()", setup="def helper(): return 1", tests="assert f() == 1")
    )
    assert code == _harness.EXIT_PASSED


def test_missing_parts_default_to_empty() -> None:
    assert _harness.execute({"tests": "assert True"}) == _harness.EXIT_PASSED


def test_harness_imports_only_the_standard_library() -> None:
    tree = ast.parse(Path(_harness.__file__).read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert modules <= set(sys.stdlib_module_names) | {"__future__"}
