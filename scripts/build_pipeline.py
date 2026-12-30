"""The pipeline view of recorded builds: one row per run, one column per step.

Pure functions over the rows that build_history.read() returns. Nothing here
reads the database or the disk, except write_html(), which writes one file.
"""
import html
import os
from pathlib import Path
import statistics
import time

SHOWN_RUNS = 20
USUAL_RUNS = 10
USUAL_MINIMUM = 3
SLOW_FACTOR = 2.0
HTML_NAME = "builds.html"


def duration(seconds):
    if seconds is None:
        return "-"
    seconds = int(round(seconds))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}"
    return f"{minutes}m{secs:02d}" if minutes else f"{secs}s"


def _minute(epoch):
    return time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(epoch))


def _steps(runs):
    names = []
    for run in runs:
        for stage in run["stages"]:
            if stage["name"] not in names:
                names.append(stage["name"])
    return names


def _usual(good_runs, steps):
    """The middle value of each step, and of the whole run, over the newest good runs."""
    usual = {}
    for step in steps:
        values = [stage["elapsed"] for run in good_runs for stage in run["stages"]
                  if stage["name"] == step and stage.get("elapsed") is not None]
        if len(values) >= USUAL_MINIMUM:
            usual[step] = statistics.median(values)
    totals = [run["elapsed"] for run in good_runs if run.get("elapsed") is not None]
    return usual, statistics.median(totals) if len(totals) >= USUAL_MINIMUM else None


def _cell(stage, usual):
    elapsed = stage.get("elapsed")
    failed = stage.get("outcome") == "failed"
    typical = usual.get(stage["name"])
    return {
        "step": stage["name"],
        "elapsed": elapsed,
        "outcome": stage.get("outcome"),
        "exit_code": stage.get("exit_code"),
        "failure_kind": stage.get("failure_kind"),
        "codes": list(stage.get("diagnostic_codes") or []) if failed else [],
        "slow": bool(not failed and elapsed is not None and typical and elapsed > SLOW_FACTOR * typical),
    }


def _run_entry(run, steps, usual, usual_total):
    by_step = {stage["name"]: stage for stage in run["stages"]}
    cells = [_cell(by_step[step], usual) if step in by_step else None for step in steps]
    failed = next((cell for cell in cells if cell and cell["outcome"] == "failed"), None)
    elapsed = run.get("elapsed")
    return {
        "id": run["id"],
        "kind": run["kind"],
        "started_utc": run.get("started_utc"),
        "outcome": run["outcome"],
        "exit_code": run.get("exit_code"),
        "elapsed": elapsed,
        "release_tag": run.get("release_tag"),
        "failed_step": failed["step"] if failed else None,
        "slow": bool(run["outcome"] == "succeeded" and elapsed is not None and usual_total
                     and elapsed > SLOW_FACTOR * usual_total),
        "cells": cells,
    }


def _headline(run):
    return None if run is None else {
        "id": run["id"], "kind": run["kind"], "started_utc": run.get("started_utc"),
        "started": run["started"], "outcome": run["outcome"], "elapsed": run.get("elapsed"),
        "release_tag": run.get("release_tag"),
    }


def summarize(rows, shown=SHOWN_RUNS):
    """Group the runs by kind, newest first, with usual times and the last good build.

    `rows` is everything build_history.read() returned, newest first. A step is
    slow when it took more than twice its usual time, the middle value of the
    last ten good runs of that kind, once there are three good runs to judge by.
    """
    kinds = []
    for run in rows:
        if run["kind"] not in kinds:
            kinds.append(run["kind"])
    groups = []
    for kind in kinds:
        runs = [run for run in rows if run["kind"] == kind]
        good = [run for run in runs if run["outcome"] == "succeeded"][:USUAL_RUNS]
        shown_runs = runs[:shown]
        steps = _steps(shown_runs)
        usual, usual_total = _usual(good, steps)
        groups.append({
            "kind": kind,
            "steps": steps,
            "usual": {step: usual.get(step) for step in steps},
            "usual_total": usual_total,
            "usual_from": len(good),
            "runs": [_run_entry(run, steps, usual, usual_total) for run in shown_runs],
        })
    good = next((run for run in rows if run["outcome"] == "succeeded"), None)
    return {
        "is_release_authority": False,
        "last_good": _headline(good),
        "last_build": _headline(rows[0] if rows else None),
        "kinds": groups,
    }


def last_good_line(summary):
    """One line for status: when the last good build was, and how the newest one went."""
    good, last = summary["last_good"], summary["last_build"]
    if last is None:
        return "No builds recorded in this copy."
    parts = []
    if good is None:
        parts.append("Last good build: none recorded")
    else:
        parts.append(f"Last good build: {_minute(good['started'])} ({good['kind']} {good['id'][:12]}, "
                     f"{duration(good['elapsed'])})")
    parts.append(f"last build: {_minute(last['started'])} ({last['kind']} {last['id'][:12]}, {last['outcome']})")
    return "; ".join(parts)


def _cell_text(cell):
    if cell is None:
        return "-"
    text = duration(cell["elapsed"]) if cell["elapsed"] is not None else "unfinished"
    if cell["outcome"] == "failed":
        detail = ", ".join(cell["codes"]) or cell["failure_kind"] or f"exit {cell['exit_code']}"
        return f"FAIL {text} ({detail})"
    return text + (" !" if cell["slow"] else "")


def render_text(summary):
    if not summary["kinds"]:
        return "No build history in this copy."
    lines = []
    for group in summary["kinds"]:
        steps = group["steps"]
        header = ["started (UTC)", "id", "result", *steps, "total"]
        table = [header]
        for run in group["runs"]:
            result = run["outcome"] if run["outcome"] != "failed" else f"failed at {run['failed_step'] or 'start'}"
            total = duration(run["elapsed"]) if run["elapsed"] is not None else "unfinished"
            table.append([run["started_utc"][:16].replace("T", " "), run["id"][:8], result,
                          *[_cell_text(cell) for cell in run["cells"]],
                          total + (" !" if run["slow"] else "")])
        usual = ["usual", "", f"middle of {group['usual_from']}",
                 *[duration(group["usual"][step]) if group["usual"][step] is not None else "-" for step in steps],
                 duration(group["usual_total"]) if group["usual_total"] is not None else "-"]
        table.append(usual)
        widths = [max(len(row[i]) for row in table) for i in range(len(header))]
        lines.append(f"{group['kind']}:")
        for index, row in enumerate(table):
            if index == len(table) - 1:
                lines.append("  " + "  ".join("-" * width for width in widths))
            lines.append("  " + "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
        lines.append("")
    lines.append(f"! = more than {SLOW_FACTOR:g} times the usual time; usual is the middle value of the last "
                 f"{USUAL_RUNS} good runs of that kind, shown once there are {USUAL_MINIMUM}.")
    lines.append(last_good_line(summary))
    return "\n".join(lines)


STYLE = """
body{font:14px/1.4 system-ui,sans-serif;margin:1.5rem;color:#1b1f23;background:#fff}
h1{font-size:1.25rem}h2{font-size:1rem;margin:1.5rem 0 .5rem}
table{border-collapse:collapse}th,td{border:1px solid #d0d7de;padding:.25rem .5rem;text-align:left;vertical-align:top}
th{background:#f6f8fa}td.num{white-space:nowrap}
.ok{background:#dafbe1}.fail{background:#ffd7d5}.slow{background:#fff1c2}.none{background:#f6f8fa;color:#6e7781}
.bar{display:block;height:.35rem;margin-top:.2rem;background:#2da44e;min-width:1px}
.fail .bar{background:#cf222e}.slow .bar{background:#bf8700}
.usual td{font-style:italic;background:#f6f8fa}
code{font:12px ui-monospace,monospace}
"""


def _td(cell, longest):
    if cell is None:
        return '<td class="none">-</td>'
    css = "fail" if cell["outcome"] == "failed" else "slow" if cell["slow"] else "ok"
    label = html.escape(_cell_text(cell))
    width = 0 if not cell["elapsed"] or not longest else max(1, round(100 * cell["elapsed"] / longest))
    return f'<td class="num {css}">{label}<span class="bar" style="width:{width}%"></span></td>'


def render_html(summary):
    parts = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
             "<title>Builds in this copy</title>", f"<style>{STYLE}</style></head><body>",
             "<h1>Builds in this copy</h1>",
             f"<p>{html.escape(last_good_line(summary))}</p>"]
    if not summary["kinds"]:
        parts.append("<p>No build history in this copy.</p>")
    for group in summary["kinds"]:
        steps = group["steps"]
        longest = {step: max([run["cells"][i]["elapsed"] or 0 for run in group["runs"] if run["cells"][i]]
                             + [group["usual"][step] or 0])
                   for i, step in enumerate(steps)}
        parts.append(f"<h2>{html.escape(group['kind'])}</h2><table><thead><tr><th>Started (UTC)</th><th>Run</th>"
                     "<th>Result</th>" + "".join(f"<th>{html.escape(step)}</th>" for step in steps)
                     + "<th>Total</th></tr></thead><tbody>")
        for run in group["runs"]:
            css = "fail" if run["outcome"] == "failed" else "slow" if run["slow"] else "ok"
            result = run["outcome"] if run["outcome"] != "failed" else f"failed at {run['failed_step'] or 'start'}"
            total = duration(run["elapsed"]) if run["elapsed"] is not None else "unfinished"
            parts.append(
                f'<tr><td class="num">{html.escape(run["started_utc"][:16].replace("T", " "))}</td>'
                f'<td><code>{html.escape(run["id"][:8])}</code></td><td class="{css}">{html.escape(result)}</td>'
                + "".join(_td(cell, longest[step]) for cell, step in zip(run["cells"], steps))
                + f'<td class="num {css}">{html.escape(total)}</td></tr>')
        usual = "".join(f'<td class="num">{html.escape(duration(group["usual"][step]) if group["usual"][step] is not None else "-")}</td>'
                        for step in steps)
        total = duration(group["usual_total"]) if group["usual_total"] is not None else "-"
        parts.append(f'<tr class="usual"><td>Usual</td><td></td><td>middle of {group["usual_from"]}</td>{usual}'
                     f'<td class="num">{html.escape(total)}</td></tr></tbody></table>')
    parts.append(f"<p>Yellow: more than {SLOW_FACTOR:g} times the usual time. Red: the step that failed, with its "
                 "error codes. The usual time is the middle value of the last "
                 f"{USUAL_RUNS} good runs of that kind. Local history only; not release evidence.</p></body></html>")
    return "\n".join(parts) + "\n"


def write_html(directory, summary):
    """Write the grid as one file in `directory` and return its path."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / HTML_NAME
    temporary = directory / f".{HTML_NAME}.{os.getpid()}"
    temporary.write_text(render_html(summary), encoding="utf-8")
    os.replace(temporary, path)
    return path
