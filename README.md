# evalkit

**Run model-generated code against hidden unit tests in a sandbox, in parallel, and get pass@k you can trust.**

[![CI](https://github.com/XDGram/evalkit/actions/workflows/ci.yml/badge.svg)](https://github.com/XDGram/evalkit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

```text
$ evalkit run examples/basic_suite.jsonl -k 1 -k 5 --group-by difficulty --html report.html
evalkit 0.1.0 · 10 tasks · 50 samples · subprocess backend · 4 workers · 5.2s

  pass@1     46.0%
  pass@5    100.0%

  status          count  share
  passed             23  46.0%
  failed             13  26.0%
  error               5  10.0%
  syntax_error        4   8.0%
  timeout             2   4.0%
  resource_limit      3   6.0%
  duration mean 0.24s · p95 0.11s

  difficulty  tasks  pass@1  pass@5
  easy            5   44.0%  100.0%
  medium          5   48.0%  100.0%

  task                 n  c  pass@1  pass@5
  fizzbuzz             5  2   40.0%  100.0%
  reverse_words        5  2   40.0%  100.0%
  is_palindrome        5  2   40.0%  100.0%
  two_sum              5  2   40.0%  100.0%
  fibonacci            5  2   40.0%  100.0%
  balanced_brackets    5  2   40.0%  100.0%
  run_length_encoding  5  4   80.0%  100.0%
  merge_intervals      5  2   40.0%  100.0%
  roman_to_int         5  2   40.0%  100.0%
  word_frequency       5  3   60.0%  100.0%
wrote report.html
```

The example suite is deliberately nasty: alongside correct answers it contains wrong
answers, syntax errors, infinite loops, memory hogs and code that raises. Every one of them
lands in the right bucket.

## Why it exists

Scoring code-generating models looks easy until you do it: an infinite loop stalls the
whole run, one sample allocates 40 GB, another calls `sys.exit(0)` and "passes", a
subprocess outlives its sample, and pass@k gets computed with the biased `1 - (1 - p)^k`
shortcut or with binomials that overflow. evalkit is the small, dependable core that
gets those details right:

- **Isolated execution** with wall-clock, CPU, memory, file-size and process limits, and
  an optional Docker backend for code you do not trust.
- **The unbiased pass@k estimator** from Chen et al. (2021), computed stably.
- **Parallel and interruptible**: Ctrl+C kills every sandbox and still writes a report.
- **Reports for humans and machines**: console, JSON, Markdown for pull requests, and a
  single-file HTML report.
- **CI-friendly**: `--fail-under` gates merges, `compare` shows per-task regressions.
- **Zero runtime dependencies**, fully typed (`mypy --strict`), Python 3.10+.

## Install

```bash
pip install git+https://github.com/XDGram/evalkit
```

For development:

```bash
git clone https://github.com/XDGram/evalkit && cd evalkit
pip install -e ".[dev]"
```

## Quickstart

```bash
evalkit validate examples/basic_suite.jsonl
```

```bash
evalkit run examples/basic_suite.jsonl -k 1 -k 5 --out results.json --html report.html
```

Score a model's outputs against the same suite, gate on the result and compare with a
baseline:

```bash
evalkit run examples/basic_suite.jsonl --completions examples/completions.jsonl --fail-under 0.6 --out model_b.json
```

```bash
evalkit compare results.json model_b.json
```

```text
pass@1: 46.0% -> 70.0% (+24.0 pts)

Regressions (1):
  word_frequency  60.0%  ->  50.0%  (-10.0 pts)

Improvements (9):
  fizzbuzz             40.0%  ->  100.0%  (+60.0 pts)
  reverse_words        40.0%  ->  100.0%  (+60.0 pts)
  two_sum              40.0%  ->  100.0%  (+60.0 pts)
  run_length_encoding  80.0%  ->  100.0%  (+20.0 pts)
  is_palindrome        40.0%  ->   50.0%  (+10.0 pts)
  fibonacci            40.0%  ->   50.0%  (+10.0 pts)
  balanced_brackets    40.0%  ->   50.0%  (+10.0 pts)
  merge_intervals      40.0%  ->   50.0%  (+10.0 pts)
  roman_to_int         40.0%  ->   50.0%  (+10.0 pts)

Unchanged: 0 tasks
```

## Task format

A suite is a JSONL file with one task per line:

```json
{"task_id": "fizzbuzz", "prompt": "Write fizzbuzz(n)...", "setup": "", "tests": "assert fizzbuzz(3) == 'Fizz'", "samples": ["def fizzbuzz(n): ..."], "metadata": {"difficulty": "easy"}}
```

| Field      | Required | Meaning |
|------------|----------|---------|
| `task_id`  | yes      | Unique, non-empty string. |
| `tests`    | yes      | Python statements; any `AssertionError` means the sample failed. |
| `prompt`   | no       | What the model was asked. Kept for reference; never executed. |
| `setup`    | no       | Code run before the completion (imports, helpers, fixtures). |
| `samples`  | no\*     | List of completions to score. |
| `metadata` | no       | Free-form object; any key can be used with `--group-by`. |

\* Every task needs at least one sample, either inline or from a completions file.

`setup`, the completion and `tests` run in that order **in one namespace**, so tests call
whatever the completion defines. Completions are full programs (for example a whole
function definition), not function bodies.

A completions file holds one `{"task_id": ..., "completion": ...}` per line. When you pass
`--completions`, it **replaces** the inline samples, so a suite with reference solutions
can be reused to score any model without inflating its score.

Input errors name the file, line and field, and duplicate task ids, unknown task ids and
tasks without samples are rejected:

```text
evalkit: error: suite.jsonl:7: duplicate task id 'two_sum' (first defined on line 4) (field 'task_id')
evalkit: error: model.jsonl:12: unknown task id 'tow_sum' (field 'task_id')
```

## CLI reference

| Command | What it does |
|---------|--------------|
| `evalkit validate SUITE [--completions FILE]` | Checks JSON, fields and ids, and that every `setup` and `tests` compiles. Runs nothing. |
| `evalkit run SUITE [options]` | Executes every sample and prints a summary; optionally writes reports. |
| `evalkit report RESULTS.json [--format text\|markdown\|html\|json] [-o FILE]` | Re-renders a saved run. |
| `evalkit compare BEFORE.json AFTER.json [-k K] [--format text\|markdown] [--fail-on-regression]` | Per-task regressions and improvements on pass@k. |

Options for `run`:

| Option | Default | Meaning |
|--------|---------|---------|
| `--completions FILE` | | Score these completions instead of inline samples. |
| `-k K` (repeatable) | `1` | Report pass@K. pass@1 is always included. |
| `--workers N` | CPU count | Samples run in parallel. |
| `--timeout SECONDS` | `5` | Wall-clock limit per sample. |
| `--memory-mb MB` | `512` | Address-space limit per sample. |
| `--backend subprocess\|docker` | `subprocess` | Sandbox backend. |
| `--docker-image IMAGE` | `python:3.12-slim` | Image for the Docker backend. |
| `--group-by KEY` (repeatable) | | Also report pass@k by a metadata key. |
| `--out FILE` / `--html FILE` / `--markdown FILE` | | Write JSON / HTML / Markdown reports. |
| `--fail-under RATE` | | Exit 1 if pass@1 is below RATE (0–1). |
| `--no-progress`, `-q/--quiet` | | Hide the progress line / the summary. |

Live progress (count, passes, rate, ETA) is drawn on stderr when it is a terminal and is
silent otherwise, so CI logs stay clean.

### Exit codes

| Code | Meaning |
|------|---------|
| `0` | Success. |
| `1` | Quality gate failed: `--fail-under` or `compare --fail-on-regression`. |
| `2` | Invalid input: bad arguments, suite, completions or results file. |
| `3` | Sandbox backend unavailable (for example Docker is not running). |
| `130` | Interrupted with Ctrl+C. Running sandboxes are killed and a partial report is still written. |

## Python API

```python
from evalkit import Limits, SubprocessSandbox, load_suite, run_suite

tasks, samples = load_suite("suite.jsonl")
report = run_suite(tasks, samples, sandbox=SubprocessSandbox(Limits(timeout_s=5)), ks=[1, 5])
print(report.summary["pass@1"])
```

Other useful pieces:

```python
from evalkit import DockerSandbox, RunInterrupted, pass_at_k
from evalkit.report import compare_reports, load_report, to_html, to_markdown

pass_at_k(n=20, c=3, k=5)  # 0.6008...

try:
    report = run_suite(tasks, samples, sandbox=DockerSandbox(), group_by=["difficulty"])
except RunInterrupted as interrupt:  # Ctrl+C: partial results survive
    report = interrupt.report

open("report.html", "w").write(to_html(report))
```

A sandbox is anything with `run(task, sample, cancel) -> ExecutionResult`, `name`, `limits`
and `describe()` (see the `Sandbox` protocol), so you can plug in your own backend.

## How sandboxing works, and its limits

Each sample gets a fresh temporary directory and a fresh interpreter running a small
harness (`_harness.py`). The program (setup, completion, tests) is sent over stdin, so the
hidden tests are never written to disk where the code under test could read them.

**Subprocess backend (default).** `python -I -B` (isolated mode, no bytecode), an empty
environment, no shell, its own process session. Before running anything, the harness
lowers its own limits with `resource`:

| Limit | Default | Outcome when hit |
|-------|---------|------------------|
| Wall clock (enforced by the parent) | `--timeout`, 5 s | `timeout` |
| CPU time (`RLIMIT_CPU`) | timeout + 1 s | `resource_limit` (killed by `SIGXCPU`) |
| Address space (`RLIMIT_AS`) | 512 MB | `resource_limit` (`MemoryError`) |
| File size (`RLIMIT_FSIZE`) | 16 MB | `resource_limit` |
| Processes (`RLIMIT_NPROC`) | 256 | fork fails with an error |

stdout and stderr are drained continuously and truncated to 4 KB each. On timeout, and
after every sample, the whole process group is killed with `SIGKILL`, so a child that
sleeps forever does not survive. `sys.exit()` from the code under test counts as an error,
not a pass.

Harness exit codes map to statuses: `0` passed, `1` failed assertion, `2` runtime error,
`3` syntax error, `4` resource limit. A sample killed by a signal is `resource_limit`;
one killed by evalkit at the deadline is `timeout`.

> [!WARNING]
> **The subprocess backend is not a security boundary.** The code runs as your user, with
> your filesystem and your network. The limits stop accidents (runaway loops, memory,
> fork storms), not an adversary: malicious code can read your files, open sockets, call
> `os._exit(0)` or leave the process group. `RLIMIT_NPROC` is per user, not per sample,
> and `RLIMIT_AS` is ignored on macOS. **Use the Docker backend for untrusted code.**

**Docker backend (`--backend docker`).** Each sample runs in a throwaway container:

```text
docker run --rm --network=none --read-only --tmpfs=/tmp:size=64m --user=nobody \
  --cap-drop=ALL --security-opt=no-new-privileges --memory=512m --memory-swap=512m \
  --pids-limit=256 --cpus=1.0 --volume=<tempdir>:/sandbox:ro python:3.12-slim ...
```

The harness applies the same rlimits inside the container, so statuses match the
subprocess backend; the cgroup limits are the backstop. On timeout or Ctrl+C the container
is killed through the daemon, not just the CLI. evalkit checks that Docker is installed and
running before it starts (exit code `3` with an explanation otherwise) and pulls the image
once up front. Container start-up time (up to 5 s) is not charged to the sample, so the
wall-clock limit is `timeout + 5 s` for a sample that never finishes. Containers share the
host kernel: for hostile workloads add a stronger runtime such as gVisor
(`--runtime=runsc`) at the Docker level.

## How pass@k is calculated

For a task with *n* samples of which *c* pass, pass@k is the probability that at least one
of *k* samples drawn without replacement passes. evalkit uses the unbiased estimator from
[Chen et al. (2021), *Evaluating Large Language Models Trained on Code*](https://arxiv.org/abs/2107.03374):

$$
\text{pass@}k = \mathbb{E}\left[1 - \frac{\binom{n-c}{k}}{\binom{n}{k}}\right]
$$

The binomial coefficients overflow floating point for realistic *n*, so the ratio is
computed as a running product that never builds them:

$$
\frac{\binom{n-c}{k}}{\binom{n}{k}} = \prod_{i=n-c+1}^{n} \left(1 - \frac{k}{i}\right)
$$

When *n − c < k* every draw contains a passing sample and pass@k is exactly 1. The suite
score is the mean over tasks. A task with fewer than *k* samples is skipped for that *k*
with a warning rather than silently counted. The test suite checks the estimator against
the exact binomial formula across a grid of *n*, *c* and *k*.

## Report formats

| Format | Get it with | What it is for |
|--------|-------------|----------------|
| Console | `evalkit run` | pass@k, status breakdown, durations (mean and p95), groups, per-task table. |
| JSON | `--out results.json` | Stable schema (`schema_version: 1`): run config, summary, groups, warnings, per-task stats and every sample's status, duration, exit code and output. Input for `report` and `compare`. |
| Markdown | `--markdown summary.md` or `evalkit report results.json --format markdown` | A summary table ready to paste into a pull request or `$GITHUB_STEP_SUMMARY`. |
| HTML | `--html report.html` | One self-contained file with no external assets: summary cards, status bar, a sortable task table and expandable failure output. |

## Roadmap

- HumanEval/MBPP-style suites where the completion is a function body appended to the prompt.
- Store each sample's completion in the JSON report so failures can be read in context.
- Languages other than Python through per-language harnesses.
- Per-task limits (`metadata.timeout_s`) and retries for flaky infrastructure.
- Result caching keyed by completion hash, to make re-runs incremental.
- gVisor / Firecracker backends.

## Contributing

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for the development
setup and conventions, and [docs/architecture.md](docs/architecture.md) for how the
pieces fit together.

## Licence

[MIT](LICENSE)
