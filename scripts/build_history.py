"""Local build telemetry. Build output and signed release evidence stay separate."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import platform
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

import build_compare
import build_pipeline
import cargo_telemetry

RUN_ID = "BILIBI_HISTORY_RUN_ID"
DB_PATH = "BILIBI_BUILD_HISTORY"
REPORTS_PATH = "BILIBI_BUILD_REPORTS"

DIAGNOSTIC_STAGES = frozenset({"clippy", "compile-release", "compile", "format", "test"})
CARGO_STAGES = frozenset({"clippy", "compile-release", "compile", "test"})
TARGET_MEASURED_STAGES = frozenset({"clippy", "compile-release", "compile", "test"})
ARTIFACT_MEASURED_STAGES = frozenset({"package", "verify-package", "sign", "draft", "publish"})
LABEL_RE = re.compile(r"[a-z][a-z0-9-]{0,47}")
RUN_ID_RE = re.compile(r"[a-f0-9]{32}")
HEX40_RE = re.compile(r"(?i)[a-f0-9]{40}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, started REAL NOT NULL,
    elapsed REAL, exit_code INTEGER, snapshot TEXT NOT NULL,
    ended REAL, release_tag TEXT, outcomes TEXT
);
CREATE TABLE IF NOT EXISTS stages (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    name TEXT NOT NULL, started REAL NOT NULL, elapsed REAL,
    exit_code INTEGER, user_cpu REAL, system_cpu REAL, peak_rss_bytes INTEGER,
    free_after_bytes INTEGER, diagnostic_codes TEXT,
    ended REAL, cgroup_peak_bytes INTEGER, io_in_blocks INTEGER, io_out_blocks INTEGER,
    free_before_bytes INTEGER, target_before_bytes INTEGER, target_after_bytes INTEGER,
    cache_after_bytes INTEGER, artifact_bytes INTEGER, failure_kind TEXT, cargo_summary TEXT
);
CREATE INDEX IF NOT EXISTS stages_run ON stages(run_id, id);
"""

MIGRATIONS = {
    "runs": (("ended", "REAL"), ("release_tag", "TEXT"), ("outcomes", "TEXT")),
    "stages": (
        ("ended", "REAL"), ("cgroup_peak_bytes", "INTEGER"), ("io_in_blocks", "INTEGER"),
        ("io_out_blocks", "INTEGER"), ("free_before_bytes", "INTEGER"),
        ("target_before_bytes", "INTEGER"), ("target_after_bytes", "INTEGER"),
        ("cache_after_bytes", "INTEGER"), ("artifact_bytes", "INTEGER"),
        ("failure_kind", "TEXT"), ("cargo_summary", "TEXT"),
    ),
}


def diagnostic_codes(chunk, found):
    cargo_telemetry.diagnostic_codes(chunk, found)


def _resolve_path(root, raw, default_sub):
    if not raw:
        return Path(root) / default_sub
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (Path(root) / candidate).absolute()


def location(root):
    return _resolve_path(root, os.environ.get(DB_PATH), ".local/build-history.sqlite3")


def reports_location(root):
    if os.environ.get(REPORTS_PATH):
        return _resolve_path(root, os.environ[REPORTS_PATH], "")
    db = location(root).absolute()
    return db.parent / "build-reports" if db.name == "build-history.sqlite3" else db.with_suffix(".reports")


def target_location(root):
    build_dir = _resolve_path(root, os.environ.get("BILIBI_BUILD_DIR"), "build")
    return _resolve_path(root, os.environ.get("CARGO_TARGET_DIR"), str(build_dir / "target"))


def read_text(path):
    try:
        return Path(path).read_text()
    except (OSError, UnicodeError):
        return ""


def integer(value):
    return int(value) if value.isascii() and value.isdecimal() else None


def disk_stats(path):
    path = Path(path)
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return {"total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        return {"total": None, "used": None, "free": None}


def free_bytes(root):
    return disk_stats(root)["free"]


def dir_bytes(path, timeout=2.0):
    """Measure directory size with a short timeout; unavailable/missing returns None, never 0."""
    path = Path(path)
    if not path.is_dir() or path.is_symlink() or not shutil.which("du"):
        return None
    try:
        result = subprocess.run(["du", "-sb", "--", str(path)], capture_output=True, text=True, timeout=timeout, check=False)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.split()[0])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None
    return None


def cache_sizes(root):
    build_dir = _resolve_path(root, os.environ.get("BILIBI_BUILD_DIR"), "build")
    sizes = {}
    for name in ("zig-cache", "zigbuild-cache", "npm-cache", "native-tools"):
        size = dir_bytes(build_dir / name, timeout=1.5)
        if size is not None:
            sizes[name] = size
    return sum(sizes.values()) if sizes else None


def _cgroup_dir():
    group = next((row[3:] for row in read_text("/proc/self/cgroup").splitlines() if row.startswith("0::/")), "/")
    candidate = Path("/sys/fs/cgroup") / group.lstrip("/")
    return candidate if (candidate / "cpu.max").exists() or (candidate / "memory.max").exists() else Path("/sys/fs/cgroup")


def _cgroup_peak_bytes():
    cgroup = _cgroup_dir()
    for path in (cgroup / "memory.peak", Path("/sys/fs/cgroup/memory.peak")):
        value = integer(read_text(path).strip())
        if value is not None:
            return value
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


def _trigger_and_runner(cgroup_path):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        event = os.environ.get("GITHUB_EVENT_NAME") or "ci"
        runner_env = os.environ.get("RUNNER_ENVIRONMENT", "")
        if runner_env in ("github-hosted", "self-hosted"):
            runner_type = runner_env
        elif os.environ.get("BILIBI_RUNNER") or os.environ.get("RUNNER_NAME", "") not in ("", "GitHub Actions"):
            runner_type = "self-hosted"
        else:
            runner_type = "ci"
        return f"github:{event}", runner_type
    if any(os.environ.get(key, "").lower() not in ("", "0", "false") for key in ("CI",)):
        return "ci", "ci"
    job = os.environ.get("BILIBI_JOB_ID", "")
    trigger = "job" if re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}", job) else "local"
    in_container = (
        Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or any(token in str(cgroup_path) for token in ("docker", "containerd", "kubepods", "lxc", "podman"))
    )
    return trigger, ("container" if in_container else "local-host")


def _probe_version(*args, cwd=None):
    try:
        # A probe must not start a toolchain install: its timeout would leave it half done.
        res = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=1.0, check=False,
                             env={**os.environ, "RUSTUP_AUTO_INSTALL": "0"})
        return res.stdout.strip().splitlines()[0] if res.returncode == 0 and res.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _toolchain_info(root, include_evidence=True, since_epoch=None):
    root = Path(root)
    info = {}
    try:
        rust_toml = tomllib.loads(read_text(root / "rust-toolchain.toml"))
        if channel := (rust_toml.get("toolchain") or {}).get("channel"):
            info["pinned_rust"] = channel
    except (ValueError, TypeError, AttributeError):
        pass
    builder = {}
    try:
        builder = tomllib.loads(read_text(root / "builder.toml"))
        for key in ("node", "zig", "cargo_zigbuild", "postgres"):
            if key in builder:
                info[f"pinned_{key}"] = builder[key]
    except (ValueError, TypeError, AttributeError):
        pass
    if include_evidence:
        build_dir = _resolve_path(root, os.environ.get("BILIBI_BUILD_DIR"), "build")
        for evidence_name in ("build-toolchain.json", "native-builder.json"):
            evidence_path = build_dir / "evidence" / evidence_name
            try:
                if not evidence_path.is_file():
                    continue
                if since_epoch is not None and evidence_path.stat().st_mtime < since_epoch - 1.0:
                    continue
                loaded = json.loads(evidence_path.read_text())
                for key in ("rustc", "node", "node_selection", "npm", "zig", "cargo_zigbuild", "host", "host_glibc"):
                    if loaded.get(key) is not None:
                        info.setdefault(key, loaded[key])
            except (OSError, UnicodeError, ValueError, TypeError):
                pass
    if "rustc" not in info and (ver := _probe_version("rustc", "--version", cwd=root)):
        info["rustc"] = ver
    if "cargo" not in info and (ver := _probe_version("cargo", "--version", cwd=root)):
        info["cargo"] = ver
    if "node" not in info and (ver := _probe_version("node", "--version", cwd=root)):
        info["node"] = ver
    return info, builder


def _maker_commit(root):
    try:
        lock = json.loads(read_text(root / "maker.lock"))
        commit = str(lock.get("commit") or "")
        if HEX40_RE.fullmatch(commit):
            return commit
    except (ValueError, TypeError):
        pass
    tools_root = Path(__file__).resolve().parent.parent
    try:
        res = subprocess.run(["git", "-C", str(tools_root), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=1.0, check=False)
        head = res.stdout.strip()
        if res.returncode == 0 and HEX40_RE.fullmatch(head):
            return head
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _input_provenance(root):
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
                   if HEX40_RE.fullmatch(row.get("commit", ""))}
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    composition = {}
    try:
        manifest = tomllib.loads(read_text(root / "composition/manifest.txt"))
        if manifest:
            composition = {
                "platform_version": manifest.get("platform_version"),
                "platform_tag": manifest.get("platform_tag"),
                "containers": {
                    k: {"version": v.get("version"), "code": v.get("code")}
                    for k, v in sorted((manifest.get("containers") or {}).items())
                    if isinstance(v, dict)
                },
            }
    except (ValueError, TypeError, AttributeError):
        pass
    features = sorted(k for k in sources if k != "platform")
    if extra_features := os.environ.get("CARGO_FEATURES", "").strip():
        features.extend(f"cargo:{item}" for item in extra_features.replace(",", " ").split() if item)
    return {
        "input_sha256": files,
        "source_commits": sources,
        "composition": composition,
        "features": features,
        "maker_commit": _maker_commit(root),
    }


def metadata(root, kind=None, include_evidence=False):
    root = Path(root)
    provenance = _input_provenance(root)

    cpu = read_text("/proc/cpuinfo")
    fields = [dict(line.split(":", 1) for line in section.splitlines() if ":" in line)
              for section in cpu.strip().split("\n\n")]
    fields = [{key.strip(): value.strip() for key, value in row.items()} for row in fields]
    topology = {(row["physical id"], row["core id"]) for row in fields
                if "physical id" in row and "core id" in row}
    meminfo = read_text("/proc/meminfo")
    memory = re.search(r"^MemTotal:\s+(\d+) kB", meminfo, re.M)
    mem_avail = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo, re.M)
    swap_total = re.search(r"^SwapTotal:\s+(\d+) kB", meminfo, re.M)

    cgroup = _cgroup_dir()
    quota = read_text(cgroup / "cpu.max").split()
    limit = read_text(cgroup / "memory.max").strip() or read_text("/sys/fs/cgroup/memory.max").strip()
    swap_limit = read_text(cgroup / "memory.swap.max").strip() or read_text("/sys/fs/cgroup/memory.swap.max").strip()
    try:
        affinity = os.sched_getaffinity(0)
    except (AttributeError, OSError):
        affinity = None
    job = os.environ.get("BILIBI_JOB_ID", "")
    trigger, runner_type = _trigger_and_runner(cgroup)
    toolchain, builder = _toolchain_info(root, include_evidence=include_evidence)
    ws_disk = disk_stats(root)
    target_dir = target_location(root)
    tgt_disk = disk_stats(target_dir)
    return {
        "os": platform.system(), "arch": platform.machine(),
        "trigger": trigger, "runner_type": runner_type,
        "cpu_model": next((row["model name"] for row in fields if "model name" in row), None),
        "physical_cores_visible": len(topology) or None,
        "logical_cpus_visible": os.cpu_count(),
        "affinity_cpus": len(affinity) if affinity is not None else None,
        "cpu_clock": clock_mhz(fields, affinity),
        "cgroup_cpu_max": quota if len(quota) == 2 else None,
        "memory_visible_bytes": int(memory[1]) * 1024 if memory else None,
        "memory_available_bytes": int(mem_avail[1]) * 1024 if mem_avail else None,
        "swap_visible_bytes": int(swap_total[1]) * 1024 if swap_total else None,
        "cgroup_memory_max_bytes": integer(limit),
        "cgroup_swap_max_bytes": integer(swap_limit),
        "cgroup_memory_peak_bytes": _cgroup_peak_bytes(),
        "workspace_free_bytes": ws_disk["free"],
        "workspace_used_bytes": ws_disk["used"],
        "workspace_total_bytes": ws_disk["total"],
        "target_free_bytes": tgt_disk["free"],
        "target_used_bytes": tgt_disk["used"],
        "target_total_bytes": tgt_disk["total"],
        "target_bytes": dir_bytes(target_dir, timeout=1.5),
        "cache_bytes": cache_sizes(root),
        "cargo_build_jobs": integer(os.environ.get("CARGO_BUILD_JOBS", "")),
        "job_id": job if re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}", job) else None,
        "target": builder.get("target") or "x86_64-unknown-linux-gnu",
        "glibc": builder.get("glibc"),
        "profile": "release" if kind in ("build", "check", "package", "release") else None,
        "toolchain": toolchain,
        **provenance,
        "is_release_authority": False,
    }


def refresh_snapshot(root, source_root=None, run_id=None):
    """Update the active run's source/lockfile provenance (e.g. after selecting a candidate)."""
    if os.environ.get(DB_PATH) == "off":
        return
    rid = run_id or os.environ.get(RUN_ID, "")
    if not RUN_ID_RE.fullmatch(rid):
        return
    try:
        path = location(root).absolute()
        if not path.is_file():
            return
        provenance = _input_provenance(source_root or root)

        def update(db):
            row = db.execute("SELECT snapshot FROM runs WHERE id=?", (rid,)).fetchone()
            if not row:
                return
            snap = json.loads(row[0])
            snap.update(provenance)
            db.execute("UPDATE runs SET snapshot=? WHERE id=?", (json.dumps(snap), rid))

        _run_with_db(path, update)
    except Exception:
        pass


def _ensure_columns(db):
    for table, columns in MIGRATIONS.items():
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for name, col_type in columns:
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}")


def write(path, query, values, initialize=False):
    """Best effort: a missing, locked or damaged ledger cannot fail the build."""
    try:
        if initialize:
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        with contextlib.closing(sqlite3.connect(path, timeout=0.15)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            if initialize:
                db.executescript(SCHEMA)
            _ensure_columns(db)
            return db.execute(query, values).lastrowid
    except (OSError, sqlite3.Error):
        print("Build history unavailable; continuing without this telemetry.", file=sys.stderr)
        return None


def _run_with_db(path, fn):
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=0.15)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            _ensure_columns(db)
            return fn(db)
    except (OSError, sqlite3.Error):
        return None


def _dist_evidence(dist_dir):
    if not dist_dir:
        return {}
    folder = Path(dist_dir)
    if not folder.is_dir():
        return {}
    evidence = {}
    artifact_size = dir_bytes(folder, timeout=1.5)
    if artifact_size is not None:
        evidence["artifact_bytes"] = artifact_size
    sums_path = folder / "SHA256SUMS"
    if sums_path.is_file():
        try:
            raw = sums_path.read_bytes()
            evidence["sha256sums_sha256"] = hashlib.sha256(raw).hexdigest()
            checksums = {}
            for line in raw.decode("utf-8", errors="replace").splitlines():
                if "  " in line:
                    sha, name = line.split("  ", 1)
                    if re.fullmatch(r"[0-9a-f]{64}", sha):
                        checksums[name] = sha
            if checksums:
                evidence["checksums"] = checksums
        except OSError:
            pass
    proofs = sorted(p.name for p in folder.iterdir() if p.is_file() and p.name.endswith(".proof.json"))
    if proofs:
        evidence["proofs"] = proofs
    return evidence


def record_outcome(root, phase, status, release_tag=None, dist_dir=None, run_id=None):
    """Record a distinct build/package/verification/signing/deployment outcome on the active run."""
    if os.environ.get(DB_PATH) == "off":
        return
    rid = run_id or os.environ.get(RUN_ID, "")
    if not RUN_ID_RE.fullmatch(rid):
        return
    try:
        path = location(root).absolute()
        if not path.is_file():
            return

        def update(db):
            row = db.execute("SELECT release_tag, outcomes FROM runs WHERE id=?", (rid,)).fetchone()
            if not row:
                return
            current_tag, raw_outcomes = row
            try:
                outcomes = json.loads(raw_outcomes) if raw_outcomes else {}
            except ValueError:
                outcomes = {}
            outcomes[phase] = status
            evidence = _dist_evidence(dist_dir)
            if evidence:
                outcomes.update(evidence)
            tag = release_tag or current_tag
            db.execute("UPDATE runs SET release_tag=?, outcomes=? WHERE id=?",
                       (tag, json.dumps(outcomes, sort_keys=True), rid))

        _run_with_db(path, update)
    except Exception:
        pass


def execute(command, env, found=None, tracker=None):
    try:
        if found is None and tracker is None:
            status = subprocess.run(command, env=env).returncode
        else:
            # Pass stderr through unchanged (except injected fingerprint lines when
            # tracker strips them), retaining allowlisted diagnostics and dirty reasons.
            with subprocess.Popen(command, env=env, stderr=subprocess.PIPE) as child:
                overlap = b""
                for raw_line in iter(child.stderr.readline, b""):
                    emit = raw_line
                    if tracker is not None:
                        try:
                            emit = tracker.process_line(raw_line)
                        except Exception:
                            tracker = None
                            emit = raw_line
                    if emit:
                        sys.stderr.buffer.write(emit)
                        sys.stderr.buffer.flush()
                    if found is not None:
                        try:
                            cargo_telemetry.diagnostic_codes(overlap + raw_line, found)
                            overlap = (overlap + raw_line)[-256:]
                        except Exception:
                            found = None
                status = child.wait()
        return 128 - status if status < 0 else status
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        print(error, file=sys.stderr)
        return 127 if isinstance(error, FileNotFoundError) else 126


def _build_final_outcomes(db, run_id, kind, status, raw_outcomes):
    try:
        outcomes = json.loads(raw_outcomes) if raw_outcomes else {}
    except ValueError:
        outcomes = {}
    phase = "build" if kind in ("build", "check") else kind
    outcomes.setdefault(phase, "succeeded" if status == 0 else "failed")
    failed = db.execute(
        "SELECT name, failure_kind FROM stages WHERE run_id=? AND exit_code IS NOT NULL AND exit_code != 0 ORDER BY id LIMIT 1",
        (run_id,),
    ).fetchone()
    if failed:
        outcomes["failed_stage"] = failed[0]
        if failed[1]:
            outcomes["failed_stage_kind"] = failed[1]
    return outcomes


def start_run(root, label, release_tag=None):
    env = os.environ.copy()
    if env.get(DB_PATH) == "off":
        env.pop(RUN_ID, None)
        return None, env, time.time(), time.monotonic()
    started, began = time.time(), time.monotonic()
    env.pop(RUN_ID, None)
    run_id = None
    try:
        path = location(root).absolute()
        if LABEL_RE.fullmatch(label):
            candidate = uuid.uuid4().hex
            if write(path, "INSERT INTO runs(id, kind, started, elapsed, exit_code, snapshot, release_tag) VALUES (?, ?, ?, NULL, NULL, ?, ?)",
                     (candidate, label, started, json.dumps(metadata(root, kind=label, include_evidence=False)), release_tag), initialize=True) is not None:
                run_id = candidate
                env.update({RUN_ID: run_id, DB_PATH: str(path)})
                if env.get(REPORTS_PATH):
                    env[REPORTS_PATH] = str(reports_location(root).absolute())
    except Exception:
        print("Build history unavailable; continuing without this telemetry.", file=sys.stderr)
        env.pop(RUN_ID, None)
        run_id = None
    return run_id, env, started, began


def finish_run(root, run_id, label, status, began=None, release_tag=None):
    if not run_id:
        return
    try:
        path = location(root).absolute()
        ended = time.time()

        def update(db):
            row = db.execute("SELECT started, snapshot, release_tag, outcomes FROM runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            started, raw_snap, current_tag, raw_outcomes = row
            elapsed = time.monotonic() - began if began is not None else max(0.0, ended - started)
            try:
                snap = json.loads(raw_snap) if raw_snap else {}
            except ValueError:
                snap = {}
            toolchain, builder = _toolchain_info(root, include_evidence=True, since_epoch=started)
            snap["toolchain"] = toolchain
            if builder.get("target"):
                snap["target"] = builder["target"]
            if builder.get("glibc") is not None:
                snap["glibc"] = builder["glibc"]
            outcomes = _build_final_outcomes(db, run_id, label, status, raw_outcomes)
            db.execute(
                "UPDATE runs SET elapsed=?, exit_code=?, ended=?, snapshot=?, release_tag=?, outcomes=? WHERE id=?",
                (elapsed, status, ended, json.dumps(snap), release_tag or current_tag,
                 json.dumps(outcomes, sort_keys=True), run_id),
            )

        _run_with_db(path, update)
    except Exception:
        pass


@contextlib.contextmanager
def run_context(root, label, release_tag=None):
    """Wrap an in-process Python command in a telemetry run unless a parent run already owns it."""
    if os.environ.get(DB_PATH) == "off" or RUN_ID_RE.fullmatch(os.environ.get(RUN_ID, "")):
        yield os.environ.copy()
        return
    run_id, env, _started, began = start_run(root, label, release_tag=release_tag)
    status = 0
    old_run = os.environ.get(RUN_ID)
    old_db = os.environ.get(DB_PATH)
    old_reports = os.environ.get(REPORTS_PATH)
    if run_id:
        os.environ[RUN_ID] = run_id
        os.environ[DB_PATH] = env[DB_PATH]
        if REPORTS_PATH in env:
            os.environ[REPORTS_PATH] = env[REPORTS_PATH]
    try:
        yield env
    except SystemExit as exc:
        code = exc.code
        status = 0 if code is None else (code if isinstance(code, int) else 1)
        raise
    except KeyboardInterrupt:
        status = 130
        raise
    except BaseException:
        status = 1
        raise
    finally:
        finish_run(root, run_id, label, status, began, release_tag=release_tag)
        if old_run is None:
            os.environ.pop(RUN_ID, None)
        else:
            os.environ[RUN_ID] = old_run
        if old_db is None:
            os.environ.pop(DB_PATH, None)
        else:
            os.environ[DB_PATH] = old_db
        if old_reports is None:
            os.environ.pop(REPORTS_PATH, None)
        else:
            os.environ[REPORTS_PATH] = old_reports


@contextlib.contextmanager
def stage_context(root, label, dist_dir=None, outcome_phase=None, release_tag=None):
    """Record an in-process Python stage under the active run (or standalone run if none)."""
    if os.environ.get(DB_PATH) == "off" or not LABEL_RE.fullmatch(label):
        yield
        return
    owns_run = not RUN_ID_RE.fullmatch(os.environ.get(RUN_ID, ""))
    with (run_context(root, label, release_tag=release_tag) if owns_run else contextlib.nullcontext()):
        path = None
        row = None
        r_before = None
        started, began = time.time(), time.monotonic()
        try:
            path = location(root).absolute()
            rid = os.environ.get(RUN_ID, "")
            free_before = free_bytes(root)
            if RUN_ID_RE.fullmatch(rid):
                row = write(path, "INSERT INTO stages(run_id,name,started,free_before_bytes) VALUES (?,?,?,?)",
                            (rid, label, started, free_before))
            r_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        except Exception:
            row = None
            r_before = None
        status = 0
        try:
            yield
        except SystemExit as exc:
            code = exc.code
            status = 0 if code is None else (code if isinstance(code, int) else 1)
            raise
        except KeyboardInterrupt:
            status = 130
            raise
        except BaseException:
            status = 1
            raise
        finally:
            if row is not None and path is not None and r_before is not None:
                try:
                    r_after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    user_cpu = max(0.0, r_after.ru_utime - r_before.ru_utime)
                    system_cpu = max(0.0, r_after.ru_stime - r_before.ru_stime)
                    io_in = max(0, getattr(r_after, "ru_inblock", 0) - getattr(r_before, "ru_inblock", 0))
                    io_out = max(0, getattr(r_after, "ru_oublock", 0) - getattr(r_before, "ru_oublock", 0))
                    artifact = dir_bytes(dist_dir, timeout=1.5) if (dist_dir and label in ARTIFACT_MEASURED_STAGES) else None
                    _, failure_kind = cargo_telemetry.classify_diagnostics((), label, status)
                    write(path, """UPDATE stages SET elapsed=?, ended=?, exit_code=?, user_cpu=?, system_cpu=?,
                                   cgroup_peak_bytes=?, io_in_blocks=?, io_out_blocks=?, free_after_bytes=?,
                                   artifact_bytes=?, failure_kind=? WHERE id=?""",
                          (time.monotonic() - began, time.time(), status, user_cpu, system_cpu,
                           _cgroup_peak_bytes(), io_in, io_out, free_bytes(root), artifact, failure_kind, row))
                except Exception:
                    pass
            if outcome_phase:
                try:
                    record_outcome(root, outcome_phase, "succeeded" if status == 0 else "failed",
                                   release_tag=release_tag, dist_dir=dist_dir if status == 0 else None)
                except Exception:
                    pass


def record(root, mode, label, command, release_tag=None):
    env = os.environ.copy()
    if env.get(DB_PATH) == "off":
        env.pop(RUN_ID, None)
        return execute(command, env)
    if mode == "run":
        run_id, env, _started, began = start_run(root, label, release_tag=release_tag)
        status = execute(command, env)
        finish_run(root, run_id, label, status, began, release_tag=release_tag)
        return status

    started, began = time.time(), time.monotonic()
    path = None
    target_dir = None
    row = None
    found = None
    tracker = None
    previous_timings = None
    r_before = None
    stage_env = env.copy()
    rid = env.get(RUN_ID, "")
    try:
        path = location(root).absolute()
        free_before = free_bytes(root)
        target_dir = target_location(root) if label in TARGET_MEASURED_STAGES else None
        target_before = dir_bytes(target_dir, timeout=1.5) if target_dir else None
        if LABEL_RE.fullmatch(label) and RUN_ID_RE.fullmatch(rid):
            row = write(path, "INSERT INTO stages(run_id,name,started,free_before_bytes,target_before_bytes) VALUES (?,?,?,?,?)",
                        (rid, label, started, free_before, target_before))
        found = set() if row is not None and label in DIAGNOSTIC_STAGES else None
        if row is not None and label in CARGO_STAGES:
            previous_timings = cargo_telemetry.snapshot_timings(target_dir)
            injected = False
            if "CARGO_LOG" not in stage_env:
                stage_env["CARGO_LOG"] = cargo_telemetry.CARGO_FINGERPRINT_LOG
                injected = True
            keep_trace = stage_env.get("BILIBI_BUILD_TRACE") == "1"
            tracker = cargo_telemetry.FingerprintTracker(
                strip_injected=injected and not keep_trace,
                keep_trace=keep_trace,
                root=root,
                target_dir=target_dir,
            )
        r_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    except Exception:
        row = None
        found = None
        tracker = None
        previous_timings = None
        r_before = None
        stage_env = env
    status = execute(command, stage_env, found=found, tracker=tracker)
    if row is not None and path is not None and r_before is not None:
        try:
            r_after = resource.getrusage(resource.RUSAGE_CHILDREN)
            rss = r_after.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
            user_cpu = max(0.0, r_after.ru_utime - r_before.ru_utime)
            system_cpu = max(0.0, r_after.ru_stime - r_before.ru_stime)
            io_in = max(0, getattr(r_after, "ru_inblock", 0) - getattr(r_before, "ru_inblock", 0))
            io_out = max(0, getattr(r_after, "ru_oublock", 0) - getattr(r_before, "ru_oublock", 0))
            codes, failure_kind = cargo_telemetry.classify_diagnostics(found or (), label, status)
            cargo_json = None
            if label in CARGO_STAGES:
                summary = {}
                report_html = cargo_telemetry.find_timing_report(target_dir, started, previous=previous_timings)
                if report_html is not None:
                    parsed = cargo_telemetry.parse_timings_html(read_text(report_html))
                    summary.update(parsed)
                if tracker is not None and tracker.summary_reason():
                    summary["first_dirty_reason"] = tracker.summary_reason()
                report_rel, trace_rel = cargo_telemetry.save_report_and_trace(
                    reports_location(root), rid, label,
                    timing_html_path=report_html,
                    trace_lines=tracker.trace_lines if tracker else None,
                )
                if report_rel:
                    summary["report_path"] = report_rel
                if trace_rel:
                    summary["trace_path"] = trace_rel
                if summary:
                    cargo_json = json.dumps(summary, sort_keys=True)
            target_after = dir_bytes(target_dir, timeout=1.5) if target_dir else None
            cache_after = cache_sizes(root) if label in ("install-assets", "compile-release", "package") else None
            dist_size = dir_bytes(Path(root) / "dist", timeout=1.5) if label in ARTIFACT_MEASURED_STAGES else None
            write(path, """UPDATE stages SET elapsed=?, ended=?, exit_code=?, user_cpu=?,
                           system_cpu=?, peak_rss_bytes=?, cgroup_peak_bytes=?, io_in_blocks=?, io_out_blocks=?,
                           free_after_bytes=?, target_after_bytes=?, cache_after_bytes=?, artifact_bytes=?,
                           diagnostic_codes=?, failure_kind=?, cargo_summary=? WHERE id=?""",
                  (time.monotonic() - began, time.time(), status, user_cpu, system_cpu,
                   rss or None, _cgroup_peak_bytes(), io_in, io_out,
                   free_bytes(root), target_after, cache_after, dist_size,
                   json.dumps(codes) if found is not None else None, failure_kind, cargo_json, row))
        except Exception:
            pass
    return status


def read(root, limit=20):
    path = location(root).absolute()
    if os.environ.get(DB_PATH) == "off" or not path.is_file():
        return []
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
        db.row_factory = sqlite3.Row
        run_cols = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
        stage_cols = {row[1] for row in db.execute("PRAGMA table_info(stages)")}
        query = "SELECT * FROM runs ORDER BY started DESC" + (" LIMIT ?" if limit is not None else "")
        params = (limit,) if limit is not None else ()
        rows = []
        for run in db.execute(query, params):
            entry = dict(run)
            entry["snapshot"] = json.loads(entry["snapshot"])
            entry["started_utc"] = build_compare.utc_iso(entry["started"])
            entry["ended"] = entry.get("ended") if "ended" in run_cols else None
            entry["ended_utc"] = build_compare.utc_iso(entry["ended"])
            entry["release_tag"] = entry.get("release_tag") if "release_tag" in run_cols else None
            raw_outcomes = entry.get("outcomes") if "outcomes" in run_cols else None
            entry["outcomes"] = json.loads(raw_outcomes) if raw_outcomes else {}
            entry["outcome"] = ("unfinished" if entry.get("exit_code") is None else
                                ("succeeded" if entry["exit_code"] == 0 else "failed"))
            entry["is_release_authority"] = False
            stages = []
            for row in db.execute("SELECT * FROM stages WHERE run_id=? ORDER BY id", (run["id"],)):
                s = dict(row)
                s.pop("id", None)
                s.pop("run_id", None)
                s["diagnostic_codes"] = json.loads(s.get("diagnostic_codes") or "[]")
                s["started_utc"] = build_compare.utc_iso(s["started"])
                s["ended"] = s.get("ended") if "ended" in stage_cols else None
                s["ended_utc"] = build_compare.utc_iso(s["ended"])
                s["outcome"] = ("unfinished" if s.get("exit_code") is None else
                                ("succeeded" if s["exit_code"] == 0 else "failed"))
                if s.get("free_before_bytes") is not None and s.get("free_after_bytes") is not None:
                    s["free_delta_bytes"] = s["free_after_bytes"] - s["free_before_bytes"]
                else:
                    s["free_delta_bytes"] = None
                if s.get("target_before_bytes") is not None and s.get("target_after_bytes") is not None:
                    s["target_delta_bytes"] = s["target_after_bytes"] - s["target_before_bytes"]
                else:
                    s["target_delta_bytes"] = None
                raw_cargo = s.pop("cargo_summary", None)
                s["cargo"] = json.loads(raw_cargo) if raw_cargo else None
                stages.append(s)
            entry["stages"] = stages
            rows.append(entry)
    return rows


def readable(root, limit=None):
    """read() for people and tools: any storage failure becomes one plain ValueError."""
    try:
        return read(root, limit=limit)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise ValueError("Cannot read the local build history.") from error


def compare(root, run_a, run_b):
    rows = readable(root)
    return build_compare.compare_runs(build_compare.find_run(rows, run_a), build_compare.find_run(rows, run_b))


def pipeline(root, shown=build_pipeline.SHOWN_RUNS):
    """The pipeline view as data: runs by kind, usual step times, last good build."""
    return build_pipeline.summarize(readable(root), shown)


def last_good_build(root):
    """One line for status; None when the history cannot be read."""
    try:
        return build_pipeline.last_good_line(pipeline(root))
    except ValueError:
        return None


def show(root, as_json=False, run_id=None, html=False):
    if html:
        print(build_pipeline.write_html(reports_location(root), pipeline(root)))
    elif run_id or as_json:
        rows = readable(root, None if run_id else 20)
        if run_id:
            row = build_compare.find_run(rows, run_id)
            print(json.dumps(row, indent=2) if as_json else build_compare.render_run(row))
        else:
            print(json.dumps(rows, indent=2))
    else:
        print(build_pipeline.render_text(pipeline(root)))


def show_compare(root, run_a, run_b, as_json=False):
    diff = compare(root, run_a, run_b)
    print(json.dumps(diff, indent=2) if as_json else build_compare.render_comparison(diff))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if len(argv) >= 2 and argv[1] in ("begin", "finish", "show", "compare"):
        root = Path(argv[0])
        sub = argv[1]
        if sub == "begin":
            p = argparse.ArgumentParser(description=__doc__)
            p.add_argument("label")
            p.add_argument("--tag")
            p.add_argument("--github-env", type=Path)
            args = p.parse_args(argv[2:])
            run_id, env, _, _ = start_run(root, args.label, release_tag=args.tag)
            if run_id:
                if args.github_env:
                    with args.github_env.open("a", encoding="utf-8") as stream:
                        stream.write(f"{RUN_ID}={run_id}\n{DB_PATH}={env[DB_PATH]}\n")
                        if REPORTS_PATH in env:
                            stream.write(f"{REPORTS_PATH}={env[REPORTS_PATH]}\n")
                else:
                    print(run_id)
            return 0
        if sub == "finish":
            p = argparse.ArgumentParser(description=__doc__)
            p.add_argument("run_id")
            p.add_argument("label")
            p.add_argument("exit_code", type=int)
            p.add_argument("--tag")
            args = p.parse_args(argv[2:])
            if RUN_ID_RE.fullmatch(args.run_id) and os.environ.get(DB_PATH) != "off":
                finish_run(root, args.run_id, args.label, args.exit_code, release_tag=args.tag)
            return 0
        if sub == "show":
            p = argparse.ArgumentParser(description=__doc__)
            p.add_argument("--json", action="store_true")
            p.add_argument("run_id", nargs="?")
            args = p.parse_args(argv[2:])
            show(root, as_json=args.json, run_id=args.run_id)
            return 0
        if sub == "compare":
            p = argparse.ArgumentParser(description=__doc__)
            p.add_argument("run_a")
            p.add_argument("run_b")
            p.add_argument("--json", action="store_true")
            args = p.parse_args(argv[2:])
            show_compare(root, args.run_a, args.run_b, as_json=args.json)
            return 0

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("mode", choices=("run", "stage"))
    parser.add_argument("label")
    parser.add_argument("--tag")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("expected a command")
    return record(args.root, args.mode, args.label, command, release_tag=args.tag)


if __name__ == "__main__":
    sys.exit(main())
