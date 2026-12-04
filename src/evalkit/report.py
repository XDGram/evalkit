"""Render an :class:`EvalReport` as JSON, Markdown, HTML or a console summary.

Every renderer is a pure function from report to string, so the CLI decides
where output goes and tests can assert on exact text. The HTML report is a
single file with inline CSS and JS: it has to survive being attached to a
CI run or emailed around with no server and no network.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path

from evalkit.metrics import TaskStats, pass_key
from evalkit.models import ExecutionResult, Status
from evalkit.runner import EvalReport

__all__ = [
    "Comparison",
    "ReportError",
    "TaskDelta",
    "compare_reports",
    "format_comparison",
    "format_summary",
    "load_report",
    "to_html",
    "to_json",
    "to_markdown",
]

STATUS_ORDER = [s.value for s in Status]


class ReportError(ValueError):
    """A results file could not be read; the message is user-facing."""


def to_json(report: EvalReport) -> str:
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"


def load_report(path: str | Path) -> EvalReport:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ReportError(f"{path}: file not found") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ReportError(f"{path}: cannot read file ({exc})") from None
    except json.JSONDecodeError as exc:
        raise ReportError(f"{path}:{exc.lineno}: invalid JSON: {exc.msg}") from None
    if not isinstance(data, dict):
        raise ReportError(f"{path}: not an evalkit results file")
    try:
        return EvalReport.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        detail = f"missing field {exc}" if isinstance(exc, KeyError) else str(exc)
        raise ReportError(f"{path}: not a valid evalkit results file ({detail})") from None


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _seconds(value: float) -> str:
    return f"{value:.2f}s"


def _headline(report: EvalReport) -> str:
    s = report.summary
    parts = [
        f"{s['tasks']} tasks",
        f"{s['samples']} samples",
        f"{report.config.get('backend', '?')} backend",
    ]
    if "workers" in report.config:
        parts.append(f"{report.config['workers']} workers")
    parts.append(f"{report.duration_s:.1f}s")
    return " · ".join(parts)


def _table(rows: Sequence[Sequence[str]], align: str) -> list[str]:
    """Plain-text table; ``align`` holds one '<' or '>' per column."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return [
        "  ".join(f"{cell:{a}{w}}" for cell, a, w in zip(row, align, widths, strict=True)).rstrip()
        for row in rows
    ]


def format_summary(report: EvalReport, max_tasks: int = 50) -> str:
    """Human-readable summary for the terminal."""
    s = report.summary
    lines = [f"evalkit {report.evalkit_version} · {_headline(report)}"]
    if report.interrupted:
        lines.append("INTERRUPTED: partial results, only finished samples are counted")
    lines.append("")
    lines += [f"  {pass_key(k):<8} {_pct(s.get(pass_key(k))):>7}" for k in report.ks]
    lines.append("")

    total = s["samples"] or 1
    counts = s["status_counts"]
    status_rows = [["status", "count", "share"]] + [
        [name, str(counts.get(name, 0)), _pct(counts.get(name, 0) / total)] for name in STATUS_ORDER
    ]
    lines += ["  " + line for line in _table(status_rows, "<>>")]
    lines.append(
        f"  duration mean {_seconds(s['duration_mean_s'])} · p95 {_seconds(s['duration_p95_s'])}"
    )

    for key, buckets in report.groups.items():
        lines.append("")
        rows = [[key, "tasks"] + [pass_key(k) for k in report.ks]]
        rows += [
            [label, str(b["tasks"])] + [_pct(b.get(pass_key(k))) for k in report.ks]
            for label, b in buckets.items()
        ]
        lines += ["  " + line for line in _table(rows, "<>" + ">" * len(report.ks))]

    if report.tasks:
        lines.append("")
        rows = [["task", "n", "c"] + [pass_key(k) for k in report.ks]]
        for t in report.tasks[:max_tasks]:
            rows.append(
                [t.task_id, str(t.n), str(t.c)] + [_pct(t.pass_at.get(k)) for k in report.ks]
            )
        lines += ["  " + line for line in _table(rows, "<>>" + ">" * len(report.ks))]
        hidden = len(report.tasks) - max_tasks
        if hidden > 0:
            lines.append(f"  ... and {hidden} more tasks (see the JSON or HTML report)")

    if report.warnings:
        lines.append("")
        lines += [f"warning: {w}" for w in report.warnings]
    return "\n".join(lines) + "\n"


def _md_row(cells: Iterable[str]) -> str:
    return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"


def to_markdown(report: EvalReport) -> str:
    """A compact summary meant to be pasted into a pull request or issue."""
    s = report.summary
    ks = report.ks
    out = ["## evalkit results", ""]
    if report.interrupted:
        out += ["> **Interrupted:** partial results, only finished samples are counted.", ""]
    out += [_md_row(["Metric", "Value"]), _md_row(["---", "---:"])]
    out += [_md_row([pass_key(k), _pct(s.get(pass_key(k)))]) for k in ks]
    out += [
        _md_row(["Tasks", str(s["tasks"])]),
        _md_row(["Samples", str(s["samples"])]),
        _md_row(["Mean duration", _seconds(s["duration_mean_s"])]),
        _md_row(["p95 duration", _seconds(s["duration_p95_s"])]),
        "",
        _md_row(STATUS_ORDER),
        _md_row(["---:"] * len(STATUS_ORDER)),
        _md_row([str(s["status_counts"].get(name, 0)) for name in STATUS_ORDER]),
    ]
    for key, buckets in report.groups.items():
        out += ["", _md_row([key, "Tasks"] + [pass_key(k) for k in ks])]
        out.append(_md_row(["---", "---:"] + ["---:"] * len(ks)))
        out += [
            _md_row([label, str(b["tasks"])] + [_pct(b.get(pass_key(k))) for k in ks])
            for label, b in buckets.items()
        ]
    if report.tasks:
        out += ["", "<details><summary>Per-task results</summary>", ""]
        out.append(_md_row(["Task", "n", "c"] + [pass_key(k) for k in ks]))
        out.append(_md_row(["---", "---:", "---:"] + ["---:"] * len(ks)))
        out += [
            _md_row([f"`{t.task_id}`", str(t.n), str(t.c)] + [_pct(t.pass_at.get(k)) for k in ks])
            for t in report.tasks
        ]
        out += ["", "</details>"]
    backend = report.config.get("backend", "?")
    out += ["", f"<sub>evalkit {report.evalkit_version} · {backend} backend</sub>"]
    return "\n".join(out) + "\n"


_CSS = """
:root{--bg:#fff;--fg:#1f2328;--muted:#656d76;--line:#d0d7de;--card:#f6f8fa;
--passed:#1a7f37;--failed:#cf222e;--error:#bc4c00;--syntax_error:#8250df;
--timeout:#9a6700;--resource_limit:#0969da}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#8d96a0;
--line:#30363d;--card:#161b22}}
*{box-sizing:border-box}
body{margin:0;padding:2rem;font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
background:var(--bg);color:var(--fg);max-width:1100px;margin:auto}
h1{font-size:1.5rem;margin:0 0 .25rem}h2{font-size:1.1rem;margin:2rem 0 .75rem}
.muted{color:var(--muted)}
.banner{padding:.75rem 1rem;border:1px solid var(--timeout);border-radius:6px;margin:1rem 0}
.cards{display:flex;gap:1rem;flex-wrap:wrap;margin-top:1.25rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:.75rem 1.25rem;min-width:9rem}
.card b{display:block;font-size:1.6rem}
.bar{display:flex;height:12px;border-radius:6px;overflow:hidden;margin:.5rem 0}
.legend{display:flex;gap:1rem;flex-wrap:wrap}
.dot{display:inline-block;width:.7rem;height:.7rem;border-radius:50%;margin-right:.3rem}
table{border-collapse:collapse;width:100%}
th,td{padding:.4rem .6rem;border-bottom:1px solid var(--line);text-align:right}
th:first-child,td:first-child{text-align:left}
th[data-sort]{cursor:pointer;user-select:none}
th[data-sort]:hover{color:var(--resource_limit)}
th.asc::after{content:" ▲"}th.desc::after{content:" ▼"}
details{border:1px solid var(--line);border-radius:6px;margin:.5rem 0;padding:.5rem .75rem}
summary{cursor:pointer}
pre{background:var(--card);padding:.75rem;border-radius:6px;overflow:auto;
white-space:pre-wrap;word-break:break-word;margin:.4rem 0}
.status{font-weight:600}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
"""

_JS = """
document.querySelectorAll("table.sortable").forEach(function (table) {
  var heads = table.querySelectorAll("th[data-sort]");
  heads.forEach(function (th, col) {
    th.addEventListener("click", function () {
      var asc = !th.classList.contains("asc");
      heads.forEach(function (h) { h.classList.remove("asc", "desc"); });
      th.classList.add(asc ? "asc" : "desc");
      var numeric = th.dataset.sort === "num";
      var body = table.tBodies[0];
      var rows = Array.prototype.slice.call(body.rows);
      rows.sort(function (a, b) {
        var x = a.cells[col].dataset.value, y = b.cells[col].dataset.value;
        var r = numeric ? parseFloat(x) - parseFloat(y) : x.localeCompare(y);
        return asc ? r : -r;
      });
      rows.forEach(function (row) { body.appendChild(row); });
    });
  });
});
"""


def _status_span(status: str) -> str:
    return f'<span class="status" style="color:var(--{status})">{escape(status)}</span>'


def _html_task_table(tasks: Sequence[TaskStats], ks: Sequence[int]) -> str:
    heads = ['<th data-sort="text">Task</th>', '<th data-sort="num">n</th>']
    heads.append('<th data-sort="num">c</th>')
    heads += [f'<th data-sort="num">{pass_key(k)}</th>' for k in ks]
    heads.append('<th data-sort="num">Failures</th>')
    rows = []
    for t in tasks:
        failures = t.n - t.c
        cells = [
            f'<td data-value="{escape(t.task_id)}"><code>{escape(t.task_id)}</code></td>',
            f'<td data-value="{t.n}">{t.n}</td>',
            f'<td data-value="{t.c}">{t.c}</td>',
        ]
        for k in ks:
            value = t.pass_at.get(k)
            sort_value = -1 if value is None else value
            cells.append(f'<td data-value="{sort_value}">{_pct(value)}</td>')
        cells.append(f'<td data-value="{failures}">{failures}</td>')
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return (
        '<table class="sortable"><thead><tr>'
        + "".join(heads)
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _html_failure(result: ExecutionResult) -> str:
    parts = [
        f"<details><summary>sample {result.sample_index} · {_status_span(result.status.value)}"
        f' <span class="muted">· exit {result.exit_code} · {_seconds(result.duration_s)}'
        "</span></summary>"
    ]
    for label, text in (("stderr", result.stderr), ("stdout", result.stdout)):
        if text:
            parts.append(f'<div class="muted">{label}</div><pre>{escape(text)}</pre>')
    if not (result.stderr or result.stdout):
        parts.append('<p class="muted">No output captured.</p>')
    parts.append("</details>")
    return "".join(parts)


def to_html(report: EvalReport) -> str:
    """Self-contained HTML report: summary, sortable task table, expandable failures."""
    s = report.summary
    ks = report.ks
    total = s["samples"] or 1
    counts = s["status_counts"]

    cards = "".join(
        f'<div class="card"><span class="muted">{pass_key(k)}</span>'
        f"<b>{_pct(s.get(pass_key(k)))}</b></div>"
        for k in ks
    )
    cards += (
        f'<div class="card"><span class="muted">tasks / samples</span>'
        f"<b>{s['tasks']} / {s['samples']}</b></div>"
        f'<div class="card"><span class="muted">duration mean / p95</span>'
        f"<b>{_seconds(s['duration_mean_s'])} / {_seconds(s['duration_p95_s'])}</b></div>"
    )
    bar = "".join(
        f'<div title="{name}: {counts.get(name, 0)}" '
        f'style="width:{100 * counts.get(name, 0) / total:.3f}%;background:var(--{name})"></div>'
        for name in STATUS_ORDER
    )
    legend = "".join(
        f'<span><span class="dot" style="background:var(--{name})"></span>'
        f"{name} <b>{counts.get(name, 0)}</b></span>"
        for name in STATUS_ORDER
    )

    groups = ""
    for key, buckets in report.groups.items():
        head = "".join(f'<th data-sort="num">{pass_key(k)}</th>' for k in ks)
        body = "".join(
            f'<tr><td data-value="{escape(label)}">{escape(label)}</td>'
            f'<td data-value="{b["tasks"]}">{b["tasks"]}</td>'
            + "".join(
                f'<td data-value="{-1 if b.get(pass_key(k)) is None else b[pass_key(k)]}">'
                f"{_pct(b.get(pass_key(k)))}</td>"
                for k in ks
            )
            + "</tr>"
            for label, b in buckets.items()
        )
        groups += (
            f"<h2>By {escape(key)}</h2>"
            f'<table class="sortable"><thead><tr><th data-sort="text">{escape(key)}</th>'
            f'<th data-sort="num">Tasks</th>{head}</tr></thead><tbody>{body}</tbody></table>'
        )

    by_task: dict[str, list[ExecutionResult]] = {}
    for result in report.results:
        if not result.passed:
            by_task.setdefault(result.task_id, []).append(result)
    failures = "".join(
        f"<h3><code>{escape(task_id)}</code></h3>" + "".join(_html_failure(r) for r in results)
        for task_id, results in by_task.items()
    )
    if not failures:
        failures = '<p class="muted">Every sample passed.</p>'

    banner = (
        '<div class="banner"><b>Interrupted:</b> partial results, '
        "only finished samples are counted.</div>"
        if report.interrupted
        else ""
    )
    warnings = (
        "<h2>Warnings</h2><ul>"
        + "".join(f"<li>{escape(w)}</li>" for w in report.warnings)
        + "</ul>"
        if report.warnings
        else ""
    )
    meta = escape(f"evalkit {report.evalkit_version} · {_headline(report)} · {report.created_at}")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>evalkit report</title>
<style>{_CSS}</style>
</head>
<body>
<h1>evalkit report</h1>
<div class="muted">{meta}</div>
{banner}
<div class="cards">{cards}</div>
<h2>Status breakdown</h2>
<div class="bar">{bar}</div>
<div class="legend">{legend}</div>
{groups}
<h2>Tasks</h2>
<p class="muted">Click a column heading to sort.</p>
{_html_task_table(report.tasks, ks)}
<h2>Failures</h2>
{failures}
{warnings}
<script>{_JS}</script>
</body>
</html>
"""


@dataclass(frozen=True)
class TaskDelta:
    task_id: str
    before: float | None
    after: float | None

    @property
    def delta(self) -> float:
        return (self.after or 0.0) - (self.before or 0.0)


@dataclass(frozen=True)
class Comparison:
    k: int
    before: float | None
    after: float | None
    regressions: list[TaskDelta]
    improvements: list[TaskDelta]
    unchanged: list[TaskDelta]
    only_before: list[str]
    only_after: list[str]


def compare_reports(before: EvalReport, after: EvalReport, k: int = 1) -> Comparison:
    """Diff two runs task by task on pass@k; biggest movements first."""
    key = pass_key(k)
    for label, report in (("first", before), ("second", after)):
        if key not in report.summary:
            raise ReportError(f"the {label} report has no {key}; re-run with -k {k}")
    old = {t.task_id: t.pass_at.get(k) for t in before.tasks}
    new = {t.task_id: t.pass_at.get(k) for t in after.tasks}
    shared = [TaskDelta(tid, old[tid], new[tid]) for tid in old if tid in new]
    return Comparison(
        k=k,
        before=before.summary[key],
        after=after.summary[key],
        regressions=sorted((d for d in shared if d.delta < -1e-9), key=lambda d: d.delta),
        improvements=sorted((d for d in shared if d.delta > 1e-9), key=lambda d: -d.delta),
        unchanged=[d for d in shared if abs(d.delta) <= 1e-9],
        only_before=[tid for tid in old if tid not in new],
        only_after=[tid for tid in new if tid not in old],
    )


def _pts(delta: float) -> str:
    return f"{100 * delta:+.1f} pts"


def format_comparison(cmp: Comparison, markdown: bool = False) -> str:
    key = pass_key(cmp.k)
    overall = f"{key}: {_pct(cmp.before)} -> {_pct(cmp.after)}"
    if cmp.before is not None and cmp.after is not None:
        overall += f" ({_pts(cmp.after - cmp.before)})"

    def section(title: str, deltas: list[TaskDelta]) -> list[str]:
        if not deltas:
            return []
        if markdown:
            lines = [
                "",
                f"### {title} ({len(deltas)})",
                "",
                _md_row(["Task", "Before", "After", "Δ"]),
            ]
            lines.append(_md_row(["---", "---:", "---:", "---:"]))
            lines += [
                _md_row([f"`{d.task_id}`", _pct(d.before), _pct(d.after), _pts(d.delta)])
                for d in deltas
            ]
            return lines
        rows = [
            [d.task_id, _pct(d.before), "->", _pct(d.after), f"({_pts(d.delta)})"] for d in deltas
        ]
        return ["", f"{title} ({len(deltas)}):"] + ["  " + r for r in _table(rows, "<>^><")]

    lines = ["## evalkit comparison", "", f"**{overall}**"] if markdown else [overall]
    lines += section("Regressions", cmp.regressions)
    lines += section("Improvements", cmp.improvements)
    lines += ["", f"Unchanged: {len(cmp.unchanged)} tasks"]
    if cmp.only_before:
        lines.append(f"Only in first run: {', '.join(cmp.only_before)}")
    if cmp.only_after:
        lines.append(f"Only in second run: {', '.join(cmp.only_after)}")
    return "\n".join(lines) + "\n"
