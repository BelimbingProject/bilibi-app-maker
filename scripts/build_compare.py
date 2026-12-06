"""Structured inspection and comparison of recorded build runs."""
import time


def utc_iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch)) if epoch is not None else None


def find_run(rows, query):
    """Locate a run by exact ID or unique prefix."""
    if not query:
        raise ValueError("Specify a build run ID.")
    exact = [row for row in rows if row["id"] == query]
    if exact:
        return exact[0]
    matches = [row for row in rows if row["id"].startswith(query)]
    if not matches:
        raise ValueError(f"No build run matching '{query}' in this copy.")
    if len(matches) > 1:
        raise ValueError(f"Multiple build runs match '{query}'; give a longer ID prefix.")
    return matches[0]


def _pair(a, b):
    delta = (b - a) if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool) else None
    return {"a": a, "b": b, "changed": a != b, **({"delta": round(delta, 4) if isinstance(delta, float) else delta} if delta is not None else {})}


def _dict_diff(left, right):
    keys = sorted(set(left or {}) | set(right or {}))
    return {key: _pair((left or {}).get(key), (right or {}).get(key)) for key in keys}


def _stage_summary(stage):
    if stage is None:
        return None
    cpu = None
    if stage.get("user_cpu") is not None or stage.get("system_cpu") is not None:
        cpu = round((stage.get("user_cpu") or 0.0) + (stage.get("system_cpu") or 0.0), 4)
    cargo = stage.get("cargo") or {}
    return {
        "elapsed": stage.get("elapsed"),
        "exit_code": stage.get("exit_code"),
        "outcome": stage.get("outcome"),
        "failure_kind": stage.get("failure_kind"),
        "cpu_seconds": cpu,
        "peak_rss_bytes": stage.get("peak_rss_bytes"),
        "cgroup_peak_bytes": stage.get("cgroup_peak_bytes"),
        "target_delta_bytes": stage.get("target_delta_bytes"),
        "diagnostic_codes": stage.get("diagnostic_codes") or [],
        "cargo": {
            "fresh_units": cargo.get("fresh_units"),
            "dirty_units": cargo.get("dirty_units"),
            "total_units": cargo.get("total_units"),
            "compiled_package_count": cargo.get("compiled_package_count"),
            "compiled_target_count": cargo.get("compiled_target_count"),
            "first_dirty_reason": cargo.get("first_dirty_reason"),
        } if cargo else None,
    }


def _ordered_stage_names(stages_a, stages_b):
    seen = []
    for group in (stages_a, stages_b):
        for stage in group:
            if stage["name"] not in seen:
                seen.append(stage["name"])
    return seen


def _run_header(row):
    snap = row["snapshot"]
    return {
        "id": row["id"],
        "kind": row["kind"],
        "started_utc": row.get("started_utc") or utc_iso(row["started"]),
        "ended_utc": row.get("ended_utc") or utc_iso(row.get("ended")),
        "elapsed": row.get("elapsed"),
        "exit_code": row.get("exit_code"),
        "outcome": row.get("outcome"),
        "release_tag": row.get("release_tag"),
        "outcomes": row.get("outcomes") or {},
        "trigger": snap.get("trigger"),
        "runner_type": snap.get("runner_type"),
        "job_id": snap.get("job_id"),
    }


def compare_runs(run_a, run_b):
    """Compare two build runs across sources, configuration, hardware, and stages."""
    snap_a, snap_b = run_a["snapshot"], run_b["snapshot"]
    sources_diff = _dict_diff(snap_a.get("source_commits"), snap_b.get("source_commits"))
    maker_diff = _pair(snap_a.get("maker_commit"), snap_b.get("maker_commit"))
    inputs_diff = _dict_diff(snap_a.get("input_sha256"), snap_b.get("input_sha256"))
    changed_inputs = {k: v for k, v in inputs_diff.items() if v["changed"]}

    config_keys = ("target", "glibc", "profile", "features", "cargo_build_jobs")
    config = {key: _pair(snap_a.get(key), snap_b.get(key)) for key in config_keys}
    config["toolchain"] = _dict_diff(snap_a.get("toolchain"), snap_b.get("toolchain"))

    hw_keys = (
        "os", "arch", "cpu_model", "physical_cores_visible", "logical_cpus_visible",
        "affinity_cpus", "cgroup_cpu_max", "memory_visible_bytes", "cgroup_memory_max_bytes",
        "swap_visible_bytes", "cgroup_swap_max_bytes", "cgroup_memory_peak_bytes",
        "workspace_free_bytes", "target_bytes", "cache_bytes",
    )
    hardware = {key: _pair(snap_a.get(key), snap_b.get(key)) for key in hw_keys}
    hardware["cpu_clock"] = _pair(snap_a.get("cpu_clock"), snap_b.get("cpu_clock"))

    by_name_a = {stage["name"]: stage for stage in run_a["stages"]}
    by_name_b = {stage["name"]: stage for stage in run_b["stages"]}
    stages = []
    for name in _ordered_stage_names(run_a["stages"], run_b["stages"]):
        sa, sb = _stage_summary(by_name_a.get(name)), _stage_summary(by_name_b.get(name))
        ea = sa["elapsed"] if sa else None
        eb = sb["elapsed"] if sb else None
        delta = round(eb - ea, 4) if ea is not None and eb is not None else None
        pct = round((delta / ea) * 100.0, 1) if delta is not None and ea else None
        stages.append({
            "name": name,
            "a": sa,
            "b": sb,
            "elapsed_delta": delta,
            "elapsed_pct": pct,
        })

    same_sources = not any(v["changed"] for v in sources_diff.values()) and not maker_diff["changed"]
    same_inputs = same_sources and not changed_inputs

    return {
        "is_release_authority": False,
        "a": _run_header(run_a),
        "b": _run_header(run_b),
        "sources": {
            "same_source_commits": same_sources,
            "same_inputs": same_inputs,
            "maker_commit": maker_diff,
            "commits": sources_diff,
            "changed_input_sha256": changed_inputs,
        },
        "configuration": config,
        "hardware": hardware,
        "stages": stages,
    }


def _fmt_bytes(value):
    if value is None:
        return "unknown"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return str(value)


def render_list(rows):
    if not rows:
        return "No build history in this copy."
    lines = []
    for row in rows:
        snap = row["snapshot"]
        elapsed = f'{row["elapsed"]:.1f}s' if row.get("elapsed") is not None else "unfinished"
        commit = (snap.get("source_commits") or {}).get("platform", "unknown")[:12]
        date = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(row["started"]))
        exit_code = row["exit_code"] if row.get("exit_code") is not None else "unknown"
        tag = f'  tag={row["release_tag"]}' if row.get("release_tag") else ""
        trigger = f'  {snap["trigger"]}/{snap["runner_type"]}' if snap.get("trigger") else ""
        lines.append(f'{row["id"][:12]}  {date}  {row["kind"]}  {commit}  {elapsed}  exit={exit_code}{tag}{trigger}')
        for stage in row["stages"]:
            duration = f'{stage["elapsed"]:.1f}s' if stage.get("elapsed") is not None else "unfinished"
            codes = ", ".join(stage.get("diagnostic_codes") or [])
            extra = []
            if stage.get("failure_kind"):
                extra.append(stage["failure_kind"])
            if codes:
                extra.append(codes)
            cargo = stage.get("cargo") or {}
            if cargo.get("dirty_units") is not None or cargo.get("fresh_units") is not None:
                extra.append(f'units {cargo.get("dirty_units", "?")} dirty/{cargo.get("fresh_units", "?")} fresh')
            lines.append(f'  {stage["name"]}: {duration} (exit={stage["exit_code"]})'
                         + (f' [{" ; ".join(extra)}]' if extra else ""))
    return "\n".join(lines)


def render_run(row):
    snap = row["snapshot"]
    lines = [
        f'Run {row["id"]} ({row["kind"]})',
        f'  Started: {row.get("started_utc") or utc_iso(row["started"])}  Ended: {row.get("ended_utc") or "unfinished"}',
        f'  Outcome: {row.get("outcome")}  Exit: {row.get("exit_code")}  Elapsed: {row["elapsed"]:.2f}s' if row.get("elapsed") is not None else f'  Outcome: {row.get("outcome")}  Exit: {row.get("exit_code")}  Elapsed: unfinished',
        f'  Trigger: {snap.get("trigger") or "unknown"}  Runner: {snap.get("runner_type") or "unknown"}  Job: {snap.get("job_id") or "none"}',
    ]
    if row.get("release_tag"):
        lines.append(f'  Release tag: {row["release_tag"]}')
    if row.get("outcomes"):
        parts = ", ".join(f"{k}={v}" for k, v in sorted(row["outcomes"].items()) if isinstance(v, str))
        if parts:
            lines.append(f"  Outcomes: {parts}")
    lines.append(
        f'  Target: {snap.get("target") or "unknown"}  Profile: {snap.get("profile") or "unknown"}  '
        f'Jobs: {snap.get("cargo_build_jobs") or "auto"}'
    )
    lines.append(
        f'  Hardware: {snap.get("os")} {snap.get("arch")}, cores={snap.get("physical_cores_visible")}, '
        f'logical={snap.get("logical_cpus_visible")}, affinity={snap.get("affinity_cpus")}, '
        f'RAM={_fmt_bytes(snap.get("memory_visible_bytes"))}, cgroup_mem={_fmt_bytes(snap.get("cgroup_memory_max_bytes"))}'
    )
    if snap.get("source_commits"):
        lines.append("  Sources: " + ", ".join(f"{k}={v[:12]}" for k, v in sorted(snap["source_commits"].items())))
    if snap.get("maker_commit"):
        lines.append(f'  Maker: {snap["maker_commit"][:12]}')
    lines.append("  Stages:")
    for stage in row["stages"]:
        dur = f'{stage["elapsed"]:.2f}s' if stage.get("elapsed") is not None else "unfinished"
        rss = _fmt_bytes(stage.get("peak_rss_bytes"))
        cg = _fmt_bytes(stage.get("cgroup_peak_bytes"))
        detail = f'  - {stage["name"]}: {dur} exit={stage["exit_code"]} rss={rss} cgroup_peak={cg}'
        if stage.get("failure_kind"):
            detail += f' failure={stage["failure_kind"]}'
        if stage.get("diagnostic_codes"):
            detail += f' codes={",".join(stage["diagnostic_codes"])}'
        cargo = stage.get("cargo") or {}
        if cargo:
            detail += (
                f' cargo(dirty={cargo.get("dirty_units")}, fresh={cargo.get("fresh_units")}, '
                f'pkgs={cargo.get("compiled_package_count")}, targets={cargo.get("compiled_target_count")})'
            )
            if cargo.get("first_dirty_reason"):
                detail += f' dirty_reason={cargo["first_dirty_reason"]}'
        lines.append(detail)
    return "\n".join(lines)


def render_comparison(diff):
    a, b = diff["a"], diff["b"]
    ea = f'{a["elapsed"]:.2f}s' if a["elapsed"] is not None else "unfinished"
    eb = f'{b["elapsed"]:.2f}s' if b["elapsed"] is not None else "unfinished"
    lines = [
        f'Compare {a["id"][:12]} ({a["kind"]}, {ea}, exit={a["exit_code"]}) -> '
        f'{b["id"][:12]} ({b["kind"]}, {eb}, exit={b["exit_code"]})',
        f'  Inputs: {"identical" if diff["sources"]["same_inputs"] else "changed"} '
        f'(same_source_commits={diff["sources"]["same_source_commits"]})',
    ]
    for name, item in diff["sources"]["commits"].items():
        if item["changed"]:
            lines.append(f'    source {name}: {(item["a"] or "none")[:12]} -> {(item["b"] or "none")[:12]}')
    if diff["sources"]["maker_commit"]["changed"]:
        mc = diff["sources"]["maker_commit"]
        lines.append(f'    maker: {(mc["a"] or "none")[:12]} -> {(mc["b"] or "none")[:12]}')
    for name, item in diff["sources"]["changed_input_sha256"].items():
        lines.append(f'    digest {name}: {(item["a"] or "none")[:12]} -> {(item["b"] or "none")[:12]}')
    for key, item in diff["configuration"].items():
        if key != "toolchain" and item["changed"]:
            lines.append(f'  Config {key}: {item["a"]} -> {item["b"]}')
    for key, item in diff["configuration"]["toolchain"].items():
        if item["changed"]:
            lines.append(f'  Toolchain {key}: {item["a"]} -> {item["b"]}')
    for key, item in diff["hardware"].items():
        if item["changed"] and key != "workspace_free_bytes":
            lines.append(f'  Hardware {key}: {item["a"]} -> {item["b"]}')
    lines.append("  Stages:")
    for stage in diff["stages"]:
        sa, sb = stage["a"], stage["b"]
        ta = f'{sa["elapsed"]:.2f}s' if sa and sa["elapsed"] is not None else ("-" if sa is None else "unfinished")
        tb = f'{sb["elapsed"]:.2f}s' if sb and sb["elapsed"] is not None else ("-" if sb is None else "unfinished")
        delta = ""
        if stage["elapsed_delta"] is not None:
            pct = f' ({stage["elapsed_pct"]:+.1f}%)' if stage["elapsed_pct"] is not None else ""
            delta = f'  delta={stage["elapsed_delta"]:+.2f}s{pct}'
        lines.append(f'    {stage["name"]}: {ta} -> {tb}{delta}')
    return "\n".join(lines)
