# Contributing to evalkit

Thanks for helping. Bug reports, suites that break evalkit in interesting ways, and pull
requests are all welcome.

## Development setup

```bash
git clone https://github.com/XDGram/evalkit && cd evalkit
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Checks

CI runs exactly these on Python 3.10 to 3.13; run them before you push:

```bash
ruff check .
```

```bash
ruff format --check .
```

```bash
mypy --strict src
```

```bash
pytest --cov=evalkit --cov-fail-under=90
```

Tests marked `docker` run only when a Docker daemon is reachable and are skipped
automatically otherwise. To run just them: `pytest -m docker`.

## Conventions

- **No runtime dependencies.** evalkit must stay `pip install`-able anywhere with just the
  standard library. Development tools go in the `dev` extra.
- **Typed everything.** `mypy --strict` must pass on `src/`.
- **`_harness.py` is standard library only.** It is copied into the sandbox and run with
  `python -I`, so it cannot import evalkit. A test enforces this.
- **Only `cli.py` and `report.py` may print.** Ruff's `T20` rule enforces it.
- **Docstrings explain why, not what.** If a reader could get it from the signature,
  leave it out.
- **Errors are for humans.** Messages for bad input name the file, line and field.
- **Tests come with changes.** Bug fixes include a test that fails without the fix.

## Commits and pull requests

We use [Conventional Commits](https://www.conventionalcommits.org/):
`feat:`, `fix:`, `test:`, `docs:`, `ci:`, `refactor:`, `chore:`. Keep commits small and
focused, and add a line to the `Unreleased` section of `CHANGELOG.md` for anything a user
would notice.

## Releasing

1. Move `Unreleased` entries in `CHANGELOG.md` under the new version and date.
2. Bump `__version__` in `src/evalkit/_version.py`.
3. Commit as `chore: release vX.Y.Z`, tag `vX.Y.Z` and push the tag.
