"""Local build telemetry. Build output and signed release evidence stay separate."""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import resource
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import tomllib
import uuid


RUN_ID = "BILIBI_HISTORY_RUN_ID"
DB_PATH = "BILIBI_BUILD_HISTORY"
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, started REAL NOT NULL,
    elapsed REAL, exit_code INTEGER, snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stages (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    name TEXT NOT NULL, started REAL NOT NULL, elapsed REAL,
    exit_code INTEGER, user_cpu REAL, system_cpu REAL, peak_rss_bytes INTEGER,
    free_after_bytes INTEGER, diagnostic_codes TEXT
);
CREATE INDEX IF NOT EXISTS stages_run ON stages(run_id, id);
"""


def location(root):
    return Path(os.environ.get(DB_PATH) or Path(root) / ".local/build-history.sqlite3")


def read_text(path):
    try:
        return Path(path).read_text()
    except (OSError, UnicodeError):
        return ""


def integer(value):
    return int(value) if value.isascii() and value.isdecimal() else None


def free_bytes(root):
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return None


def clock_mhz(fields, allowed_cpus, read=read_text):
    """Measure visible CPU clocks at the start, not time spent at each clock."""
    eligible = set()
    observed = []
    for row in fields:
        cpu = integer(row.get("processor", ""))
        if cpu is None or (allowed_cpus is not None and cpu not in allowed_cpus):
            continue
        eligible.add(cpu)
        mhz = row.get("cpu MHz", "")
        if re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,9})?", mhz) and float(mhz) > 0:
            observed.append(float(mhz))
    maximum = []
    for cpu in sorted(allowed_cpus if allowed_cpus is not None else eligible):
        value = integer(read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/cpuinfo_max_freq").strip())
        if value:
            maximum.append(value / 1000)
    return {
        "observed_start_mhz": ({"min": min(observed), "median": statistics.median(observed),
                                "max": max(observed), "samples": len(observed)} if observed else None),
        "reported_max_mhz": ({"min": min(maximum), "max": max(maximum),
                              "samples": len(maximum)} if maximum else None),
    }


def metadata(root):
    root = Path(root)
    files = {}
    for name in ("setup.toml", "composition/manifest.txt", "composition/Cargo.lock",
                 "maker.lock", "rust-toolchain.toml", "builder.toml"):
        try:
            files[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:
            pass
    sources = {}
    try:
        setup = tomllib.loads(read_text(root / "setup.toml"))
        entries = [("platform", setup.get("platform", {}))]
        for layer in ("domains", "extensions"):
            entries.extend((layer + "/" + row["id"], row) for row in setup.get(layer, []))
        sources = {name: row["commit"] for name, row in entries
                   if re.fullmatch(r"(?i)[a-f0-9]{40}", row.get("commit", ""))}
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    cpu = read_text("/proc/cpuinfo")
    fields = [dict(line.split(":", 1) for line in section.splitlines() if ":" in line)
              for section in cpu.strip().split("\n\n")]
    fields = [{key.strip(): value.strip() for key, value in row.items()} for row in fields]
    topology = {(row["physical id"], row["core id"]) for row in fields
                if "physical id" in row and "core id" in row}
    memory = re.search(r"^MemTotal:\s+(\d+) kB", read_text("/proc/meminfo"), re.M)
    # /proc/self/cgroup gives the effective slice on a cgroup v2 host. A
    # namespaced container may expose its own slice at the mount root.
    group = next((row[3:] for row in read_text("/proc/self/cgroup").splitlines()
                  if row.startswith("0::/")), "/")
    cgroup = Path("/sys/fs/cgroup") / group.lstrip("/")
    quota = read_text(cgroup / "cpu.max").split()
    limit = read_text(cgroup / "memory.max").strip()
    try:
        affinity = os.sched_getaffinity(0)
    except (AttributeError, OSError):
        affinity = None
    job = os.environ.get("BILIBI_JOB_ID", "")
    return {
        "os": platform.system(), "arch": platform.machine(),
        "cpu_model": next((row["model name"] for row in fields if "model name" in row), None),
        "physical_cores_visible": len(topology) or None,
        "logical_cpus_visible": os.cpu_count(),
        "affinity_cpus": len(affinity) if affinity is not None else None,
        "cpu_clock": clock_mhz(fields, affinity),
        "cgroup_cpu_max": quota if len(quota) == 2 else None,
        "memory_visible_bytes": int(memory[1]) * 1024 if memory else None,
        "cgroup_memory_max_bytes": integer(limit),
        "workspace_free_bytes": free_bytes(root),
        "cargo_build_jobs": integer(os.environ.get("CARGO_BUILD_JOBS", "")),
        "job_id": job if re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}", job) else None,
        "input_sha256": files, "source_commits": sources,
    }


def write(path, query, values, initialize=False):
    """Best effort: a missing, locked or damaged ledger cannot fail the build."""
    try:
        if initialize:
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        with sqlite3.connect(path, timeout=0.15) as db:
            db.execute("PRAGMA foreign_keys=ON")
            if initialize:
                db.executescript(SCHEMA)
            return db.execute(query, values).lastrowid
    except (OSError, sqlite3.Error):
        print("Build history unavailable; continuing without this telemetry.", file=sys.stderr)
        return None


RUST_ERROR = re.compile(rb"error\[(E[0-9]{4})\]")
CLIPPY_DOC = re.compile(rb"rust-clippy/(?:master|stable)/index\.html#([a-z_][a-z0-9_]{0,79})(?=[^a-z0-9_])")


def diagnostic_codes(chunk, found):
    for pattern, prefix in ((RUST_ERROR, ""), (CLIPPY_DOC, "clippy::")):
        for match in pattern.finditer(chunk):
            if len(found) >= 32:
                return
            found.add(prefix + match[1].decode("ascii"))


def execute(command, env, found=None):
    try:
        if found is None:
            status = subprocess.run(command, env=env).returncode
        else:
            # Pass stderr through unchanged, while retaining only allowlisted
            # Rust or Clippy identifiers. Keep enough overlap for split matches.
            with subprocess.Popen(command, env=env, stderr=subprocess.PIPE) as child:
                overlap = b""
                while chunk := child.stderr.read1(8192):
                    sys.stderr.buffer.write(chunk)
                    sys.stderr.buffer.flush()
                    diagnostic_codes(overlap + chunk, found)
                    overlap = (overlap + chunk)[-256:]
                status = child.wait()
        return 128 - status if status < 0 else status
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        print(error, file=sys.stderr)
        return 127 if isinstance(error, FileNotFoundError) else 126


def record(root, mode, label, command):
    env = os.environ.copy()
    enabled = env.get(DB_PATH) != "off"
    if not enabled:
        env.pop(RUN_ID, None)
        return execute(command, env)
    path = location(root).absolute()
    started, began = time.time(), time.monotonic()
    label_ok = re.fullmatch(r"[a-z][a-z0-9-]{0,47}", label)
    if mode == "run":
        env.pop(RUN_ID, None)
        if label_ok:
            run_id = uuid.uuid4().hex
            if write(path, "INSERT INTO runs VALUES (?, ?, ?, NULL, NULL, ?)",
                     (run_id, label, started, json.dumps(metadata(root))), initialize=True) is not None:
                env.update({RUN_ID: run_id, DB_PATH: str(path)})
        status = execute(command, env)
        if run_id := env.get(RUN_ID):
            write(path, "UPDATE runs SET elapsed=?, exit_code=? WHERE id=?",
                  (time.monotonic() - began, status, run_id))
        return status

    row = None
    if label_ok and re.fullmatch(r"[a-f0-9]{32}", env.get(RUN_ID, "")):
        row = write(path, "INSERT INTO stages(run_id,name,started) VALUES (?,?,?)",
                    (env[RUN_ID], label, started))
    found = set() if row is not None and label in ("clippy", "compile-release", "format") else None
    status = execute(command, env, found)
    if row is not None:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        rss = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        write(path, """UPDATE stages SET elapsed=?, exit_code=?, user_cpu=?,
                       system_cpu=?, peak_rss_bytes=?, free_after_bytes=?, diagnostic_codes=? WHERE id=?""",
              (time.monotonic() - began, status, usage.ru_utime, usage.ru_stime,
               rss or None, free_bytes(root), json.dumps(sorted(found)) if found is not None else None, row))
    return status


def read(root, limit=20):
    path = location(root).absolute()
    if os.environ.get(DB_PATH) == "off" or not path.is_file():
        return []
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15) as db:
        db.row_factory = sqlite3.Row
        rows = []
        for run in db.execute("SELECT * FROM runs ORDER BY started DESC LIMIT ?", (limit,)):
            entry = dict(run)
            entry["snapshot"] = json.loads(entry["snapshot"])
            entry["stages"] = [dict(row) for row in db.execute(
                """SELECT name,started,elapsed,exit_code,user_cpu,system_cpu,
                          peak_rss_bytes,free_after_bytes,diagnostic_codes FROM stages WHERE run_id=? ORDER BY id""",
                (run["id"],))]
            for stage in entry["stages"]:
                stage["diagnostic_codes"] = json.loads(stage["diagnostic_codes"] or "[]")
            rows.append(entry)
    return rows


def show(root, as_json=False):
    try:
        rows = read(root)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise ValueError("Cannot read the local build history.") from error
    if as_json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("No build history in this copy.")
    else:
        for row in rows:
            elapsed = f'{row["elapsed"]:.1f}s' if row["elapsed"] is not None else "unfinished"
            commit = row["snapshot"]["source_commits"].get("platform", "unknown")[:12]
            date = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(row["started"]))
            exit_code = row["exit_code"] if row["exit_code"] is not None else "unknown"
            print(f'{row["id"][:12]}  {date}  {row["kind"]}  {commit}  {elapsed}  exit={exit_code}')
            for stage in row["stages"]:
                duration = f'{stage["elapsed"]:.1f}s' if stage["elapsed"] is not None else "unfinished"
                codes = ", ".join(stage["diagnostic_codes"])
                print(f'  {stage["name"]}: {duration} (exit={stage["exit_code"]})'
                      + (f" [{codes}]" if codes else ""))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("mode", choices=("run", "stage"))
    parser.add_argument("label")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("expected a command")
    return record(args.root, args.mode, args.label, command)


if __name__ == "__main__":
    sys.exit(main())
