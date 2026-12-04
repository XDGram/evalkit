# Architecture

evalkit is a straight pipeline. Each stage is a small module with one job, and the
stages talk through the plain dataclasses in `models.py`, so any stage can be used or
replaced on its own.

```mermaid
flowchart LR
    subgraph input [Input]
        suite[suite.jsonl]
        comps[completions.jsonl]
    end

    suite --> loader
    comps -.optional.-> loader
    loader["loader.py<br/>load_suite()"] -->|"list[Task], list[Sample]"| runner

    subgraph exec [Execution]
        runner["runner.py<br/>run_suite()<br/>ThreadPoolExecutor"]
        runner -->|"run(task, sample, cancel)"| sandbox
        sandbox["sandbox.py<br/>SubprocessSandbox | DockerSandbox"]
        sandbox -->|"program as JSON on stdin"| harness["_harness.py<br/>rlimits + exec"]
        harness -->|"exit code 0-4, stdout, stderr"| sandbox
        sandbox -->|ExecutionResult| runner
    end

    runner -->|"results (ordered)"| metrics["metrics.py<br/>pass@k, status counts,<br/>durations, groups"]
    metrics --> report_obj[EvalReport]
    runner --> report_obj

    report_obj --> rendering["report.py"]
    rendering --> console[console summary]
    rendering --> json[results.json]
    rendering --> md[Markdown]
    rendering --> html[report.html]
    json -->|"evalkit report / compare"| rendering

    cli["cli.py"] -.drives.-> loader
    cli -.drives.-> runner
    cli -.drives.-> rendering
```

## Modules

| Module | Responsibility |
|--------|----------------|
| `models.py` | `Task`, `Sample`, `ExecutionResult` and the `Status` enum. Immutable, JSON-friendly. |
| `loader.py` | Parses JSONL suites and completion files. Every error names the file, line and field. |
| `sandbox.py` | `Limits`, the `Sandbox` protocol and the two process-based backends. |
| `_harness.py` | Runs inside the sandbox. Standard library only, because it is copied into the sandbox and started with `python -I`. |
| `runner.py` | Fans samples out to a thread pool, shows progress, handles Ctrl+C, builds `EvalReport`. |
| `metrics.py` | The pass@k estimator and all aggregate statistics. Pure functions. |
| `report.py` | Renders reports and compares runs. Pure functions from report to string. |
| `cli.py` | Argument parsing, file output and exit codes. The only module that prints. |

## Key decisions

**Threads, not processes, for parallelism.** Every worker spends its time blocked on a
child process, so the GIL never matters, and threads avoid pickling and pool start-up.

**One interpreter per sample.** Starting Python costs about 30 ms, which is cheap
compared with the guarantees: no state leaks between samples, and limits applied with
`setrlimit` affect only that sample.

**The harness limits itself.** `resource.setrlimit` is called inside the child before any
untrusted code runs, rather than through `preexec_fn`, which is unsafe with threads. The
parent only enforces the wall clock and kills the process group.

**Exit codes are the protocol.** The harness reports its outcome through its exit code,
so there is nothing for the code under test to forge on stdout, and output truncation can
never lose the result. `sys.exit()` from untrusted code is caught and reported as an error.

**Programs travel over stdin.** The hidden tests are never written to the sandbox's
working directory, so a completion cannot simply open and read them.

**Cancellation is cooperative and prompt.** The runner passes a `threading.Event` to every
`Sandbox.run`. Backends poll it every 50 ms while waiting and kill their process group (or
container) when it is set. That is how Ctrl+C stops everything in well under a second and
still leaves the finished results for a partial report.

**Deterministic output.** Results are sorted by task order and sample index, whatever
order they finished in, so reports from parallel and sequential runs are identical apart
from timings.
