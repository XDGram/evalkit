# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-04

First public release.

### Added

- JSONL task suites and completion files, with errors that name the file, line and field,
  and rejection of duplicate task ids, unknown task ids and tasks without samples.
- `SubprocessSandbox`: fresh temp directory and `python -I -B` per sample, empty
  environment, wall-clock timeout, and CPU, memory, file-size and process rlimits applied
  by the in-sandbox harness. Output capped at 4 KB per stream; the whole process group is
  killed after every sample.
- `DockerSandbox`: no network, read-only root, non-root user, dropped capabilities, memory,
  PID and CPU limits, with up-front Docker detection and image pull.
- Six outcome statuses: `passed`, `failed`, `error`, `syntax_error`, `timeout`,
  `resource_limit`. `sys.exit()` in code under test is an error, not a pass.
- Parallel runner on a thread pool with live progress on TTYs, deterministic ordering,
  and clean Ctrl+C handling that kills running sandboxes and keeps a partial report.
- Unbiased, numerically stable pass@k (Chen et al., 2021), per task and per suite, status
  breakdown, mean and p95 duration, and grouping by any metadata key.
- Reports: console summary, JSON (`schema_version: 1`), Markdown and a self-contained,
  sortable HTML report.
- CLI: `evalkit run`, `validate`, `report` and `compare`, with `--fail-under` and
  `--fail-on-regression` for CI gating and documented exit codes.
- Example suite of 10 tasks covering every outcome, and an example completions file.

[Unreleased]: https://github.com/XDGram/evalkit/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/XDGram/evalkit/releases/tag/v0.1.0
