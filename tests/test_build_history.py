import contextlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_history.py"
sys.path.insert(0, str(ROOT / "scripts"))
import build_history
import cargo_telemetry


SAMPLE_TIMING_HTML = """
<html><body><table>
<tr><td>Fresh units:</td><td>14</td></tr>
<tr><td>Dirty units:</td><td>2</td></tr>
<tr><td>Total units:</td><td>16</td></tr>
<tr><td>Total time:</td><td>1.75s</td></tr>
</table>
<script>
const UNIT_DATA = [
  {
    "i": 0,
    "name": "bilibi_core",
    "version": "0.1.0",
    "mode": "todo",
    "target": "",
    "features": ["default"],
    "start": 0.1,
    "duration": 0.9,
    "unblocked_units": [1],
    "unblocked_rmeta_units": [],
    "sections": [["frontend", {"start": 0.0, "end": 0.5}], ["codegen", {"start": 0.5, "end": 0.9}]]
  },
  {
    "i": 1,
    "name": "bilibi_core",
    "version": "0.1.0",
    "mode": "todo",
    "target": " bilibi-web \\"bin\\"",
    "features": ["default"],
    "start": 1.0,
    "duration": 0.75,
    "unblocked_units": [],
    "unblocked_rmeta_units": [],
    "sections": null
  }
];
</script></body></html>
"""


class BuildHistoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "setup.toml").write_text(
            "[platform]\ncommit = '" + "a" * 40 + "'\nurl = 'https://private.invalid/a'\n")
        self.env = {name: value for name, value in os.environ.items()
                    if name not in (build_history.DB_PATH, build_history.RUN_ID,
                                    build_history.REPORTS_PATH, "BILIBI_BUILD_TRACE", "CARGO_LOG")}

    def cmd(self, mode, name, *args):
        return [sys.executable, str(SCRIPT), str(self.root), mode, name, "--", *args]

    def run_command(self, *args, env=None):
        return subprocess.run(args, env=self.env if env is None else env, capture_output=True)

    def rows(self):
        path = self.root / ".local/build-history.sqlite3"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        return build_history.read(self.root)

    def test_success_failure_and_stage_metadata(self):
        stage = self.cmd("stage", "compile", sys.executable, "-c", "raise SystemExit(7)")
        result = self.run_command(*self.cmd("run", "check", *stage))
        self.assertEqual(result.returncode, 7)
        result = self.run_command(*self.cmd("run", "build", sys.executable, "-c", "print('ok')"))
        self.assertEqual((result.returncode, result.stdout), (0, b"ok\n"))
        success, failure = self.rows()
        self.assertEqual((success["exit_code"], failure["exit_code"]), (0, 7))
        self.assertEqual((success["outcome"], failure["outcome"]), ("succeeded", "failed"))
        self.assertFalse(success["is_release_authority"])
        self.assertEqual(failure["outcomes"]["failed_stage"], "compile")
        check, = failure["stages"]
        self.assertEqual((check["name"], check["exit_code"]), ("compile", 7))
        self.assertGreater(check["elapsed"], 0)
        self.assertGreater(check["peak_rss_bytes"], 0)
        self.assertIsNotNone(check["started_utc"])
        self.assertIsNotNone(check["ended_utc"])
        self.assertEqual(failure["snapshot"]["source_commits"], {"platform": "a" * 40})
        self.assertIn("trigger", failure["snapshot"])
        self.assertIn("runner_type", failure["snapshot"])
        self.assertIsNone(failure["snapshot"]["target_bytes"])
        self.assertNotIn("private.invalid", json.dumps(failure))
        self.assertNotIn("SystemExit", json.dumps(failure))

    def test_rust_diagnostics_are_structured_not_raw_logs_and_clippy_distinguishes_rust_errors(self):
        message = (
            "error[E0308]: mismatched types PRIVATE_VALUE",
            "https://rust-lang.github.io/rust-clippy/master/index.html#needless_return",
        )
        child = "import sys; print(sys.argv[1], file=sys.stderr); raise SystemExit(101)"
        clippy_both = self.cmd("stage", "clippy", sys.executable, "-c", child, "\n".join(message))
        result = self.run_command(*self.cmd("run", "check", *clippy_both))
        self.assertEqual(result.returncode, 101)
        self.assertIn(b"PRIVATE_VALUE", result.stderr)

        clippy_rust = self.cmd("stage", "clippy", sys.executable, "-c", child, "error[E0308]: bad type")
        self.run_command(*self.cmd("run", "check", *clippy_rust))

        clippy_lint = self.cmd("stage", "clippy", sys.executable, "-c", child,
                               "https://rust-lang.github.io/rust-clippy/rust-1.99.0/index.html#needless_return\n"
                               "  = note: `-D clippy::needless-return` implied by `-D warnings`")
        self.run_command(*self.cmd("run", "check", *clippy_lint))

        lint_row, rust_row, both_row = self.rows()
        self.assertEqual(both_row["stages"][0]["diagnostic_codes"], ["E0308", "clippy::needless_return"])
        self.assertEqual(both_row["stages"][0]["failure_kind"], "rust_error_and_clippy_lint")
        self.assertEqual(rust_row["stages"][0]["failure_kind"], "rust_error")
        self.assertEqual(lint_row["stages"][0]["diagnostic_codes"], ["clippy::needless_return"])
        self.assertEqual(lint_row["stages"][0]["failure_kind"], "clippy_lint")
        self.assertNotIn("PRIVATE_VALUE", json.dumps(both_row))

    def test_cargo_timings_distinguishes_units_packages_targets_and_dirty_reason(self):
        target_dir = self.root / "build/target"
        timings_dir = target_dir / "cargo-timings"
        timings_dir.mkdir(parents=True)
        child = (
            "import os, pathlib, sys; "
            "p = pathlib.Path(sys.argv[1]) / 'cargo-timing-20261206T000000Z-abc.html'; "
            "p.write_text(sys.argv[2]); "
            "fp = ('   0.010s  INFO prepare_target: cargo::compiler::fingerprint: fingerprint dirty for bilibi_core v0.1.0\\n' "
            "'   0.011s  INFO prepare_target: cargo::compiler::fingerprint:     dirty: FsStatusOutdated(stale: \\\"' + sys.argv[3] + '/src/lib.rs\\\")\\n'); "
            "sys.stderr.write(fp + '   Compiling bilibi_core v0.1.0\\n')"
        )
        stage = self.cmd("stage", "compile-release", sys.executable, "-c", child,
                         str(timings_dir), SAMPLE_TIMING_HTML, str(self.root))
        result = self.run_command(*self.cmd("run", "build", *stage))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertNotIn(b"cargo::compiler::fingerprint", result.stderr)
        self.assertIn(b"Compiling bilibi_core", result.stderr)

        row, = self.rows()
        cargo = row["stages"][0]["cargo"]
        self.assertEqual(cargo["fresh_units"], 14)
        self.assertEqual(cargo["dirty_units"], 2)
        self.assertEqual(cargo["total_units"], 16)
        self.assertEqual(cargo["compiled_units"], 2)
        self.assertEqual(cargo["compiled_package_count"], 1)
        self.assertEqual(cargo["compiled_target_count"], 2)
        self.assertEqual(cargo["compiled_packages"], ["bilibi_core"])
        self.assertEqual(cargo["section_totals_s"], {"codegen": 0.4, "frontend": 0.5})
        self.assertIn("<workspace>/src/lib.rs", cargo["first_dirty_reason"])
        report = self.root / ".local/build-reports" / cargo["report_path"]
        self.assertTrue(report.is_file())
        self.assertNotIn("UNIT_DATA", json.dumps(row))
        self.assertIsNone(cargo.get("trace_path"))

        # With BILIBI_BUILD_TRACE=1, trace log is stored on disk too.
        self.run_command(*self.cmd("run", "build", *stage), env={**self.env, "BILIBI_BUILD_TRACE": "1"})
        traced, _ = self.rows()
        trace_path = self.root / ".local/build-reports" / traced["stages"][0]["cargo"]["trace_path"]
        self.assertTrue(trace_path.is_file())
        self.assertIn("FsStatusOutdated", trace_path.read_text())

    def test_report_retention_bounds_disk_independently(self):
        reports = self.root / ".local/build-reports"
        for i in range(5):
            folder = reports / f"{i:032x}"
            folder.mkdir(parents=True)
            (folder / "compile-release.html").write_text("x" * 100)
            os.utime(folder, (1000 + i, 1000 + i))
        cargo_telemetry.prune_reports(reports, keep_runs=2, max_bytes=10_000, preserve_run_id=None)
        remaining = sorted(p.name for p in reports.iterdir())
        self.assertEqual(remaining, [f"{3:032x}", f"{4:032x}"])

    def test_distinct_outcomes_release_linkage_and_comparison(self):
        dist = self.root / "dist"
        dist.mkdir()
        (dist / "bilibi-setup-v1.0.0-x86_64-unknown-linux-gnu.tar.gz").write_bytes(b"pkg")
        (dist / "bilibi-setup-v1.0.0-x86_64-unknown-linux-gnu.tar.gz.proof.json").write_text("{}\n")
        (dist / "SHA256SUMS").write_text("0" * 64 + "  bilibi-setup-v1.0.0-x86_64-unknown-linux-gnu.tar.gz\n")

        stage = self.cmd("stage", "compile-release", sys.executable, "-c", "pass")
        self.run_command(*self.cmd("run", "build", *stage))
        first = self.rows()[0]

        # Record a second run with distinct package/signing/deployment outcomes and updated source pin.
        (self.root / "setup.toml").write_text(
            "[platform]\ncommit = '" + "b" * 40 + "'\nurl = 'https://private.invalid/a'\n")
        run_id, env, _started, began = build_history.start_run(self.root, "release", release_tag="setup-v1.0.0")
        old_run, old_db = os.environ.get(build_history.RUN_ID), os.environ.get(build_history.DB_PATH)
        os.environ[build_history.RUN_ID] = run_id
        os.environ[build_history.DB_PATH] = env[build_history.DB_PATH]
        try:
            with build_history.stage_context(self.root, "package", dist_dir=dist,
                                             outcome_phase="package", release_tag="setup-v1.0.0"):
                pass
            with build_history.stage_context(self.root, "sign", dist_dir=dist,
                                             outcome_phase="signing", release_tag="setup-v1.0.0"):
                pass
        finally:
            build_history.finish_run(self.root, run_id, "release", 0, began, release_tag="setup-v1.0.0")
            if old_run is None:
                os.environ.pop(build_history.RUN_ID, None)
            else:
                os.environ[build_history.RUN_ID] = old_run
            if old_db is None:
                os.environ.pop(build_history.DB_PATH, None)
            else:
                os.environ[build_history.DB_PATH] = old_db

        second, _ = self.rows()
        self.assertEqual(second["release_tag"], "setup-v1.0.0")
        self.assertEqual(second["outcomes"]["package"], "succeeded")
        self.assertEqual(second["outcomes"]["signing"], "succeeded")
        self.assertEqual(second["outcomes"]["proofs"], ["bilibi-setup-v1.0.0-x86_64-unknown-linux-gnu.tar.gz.proof.json"])
        self.assertIn("bilibi-setup-v1.0.0-x86_64-unknown-linux-gnu.tar.gz", second["outcomes"]["checksums"])

        diff = build_history.compare(self.root, first["id"][:12], second["id"][:12])
        self.assertFalse(diff["sources"]["same_inputs"])
        self.assertTrue(diff["sources"]["commits"]["platform"]["changed"])
        cli = subprocess.run([sys.executable, str(SCRIPT), str(self.root), "compare",
                              first["id"][:12], second["id"][:12], "--json"],
                             env=self.env, capture_output=True, text=True, check=True)
        parsed = json.loads(cli.stdout)
        self.assertEqual(parsed["b"]["release_tag"], "setup-v1.0.0")

    def test_migrates_legacy_schema_without_losing_rows(self):
        db_path = self.root / ".local/build-history.sqlite3"
        db_path.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(db_path)) as db, db:
            db.executescript("""
                CREATE TABLE runs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, started REAL NOT NULL,
                    elapsed REAL, exit_code INTEGER, snapshot TEXT NOT NULL);
                CREATE TABLE stages (id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                    name TEXT NOT NULL, started REAL NOT NULL, elapsed REAL, exit_code INTEGER,
                    user_cpu REAL, system_cpu REAL, peak_rss_bytes INTEGER,
                    free_after_bytes INTEGER, diagnostic_codes TEXT);
            """)
            db.execute("INSERT INTO runs VALUES ('" + "1" * 32 + "', 'check', 100.0, 2.5, 0, '{\"source_commits\":{}}')")
            db.execute("INSERT INTO stages(run_id,name,started,elapsed,exit_code) VALUES ('" + "1" * 32 + "', 'format', 100.0, 0.5, 0)")
        os.chmod(db_path, 0o600)
        self.run_command(*self.cmd("run", "build", sys.executable, "-c", "pass"))
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["id"], "1" * 32)
        self.assertEqual(rows[1]["stages"][0]["name"], "format")

    def test_unavailable_store_does_not_mask_command_failure(self):
        result = self.run_command(*self.cmd("run", "check", sys.executable, "-c", "raise SystemExit(9)"),
                                  env={**self.env, build_history.DB_PATH: str(self.root)})
        self.assertEqual(result.returncode, 9)
        self.assertIn(b"continuing", result.stderr)

    def test_cpu_clock_only_samples_available_cpus_and_leaves_unknowns_null(self):
        fields = [
            {"processor": "0", "cpu MHz": "2100.25"},
            {"processor": "1", "cpu MHz": "3400"},
            {"processor": "2", "cpu MHz": "2700"},
            {"processor": "3", "cpu MHz": "unavailable"},
        ]
        def read(path):
            return {"cpu0": "4400000\n", "cpu1": "5000000",
                    "cpu2": "4200000"}.get(Path(path).parts[-3], "")
        clocks = build_history.clock_mhz(fields, {0, 2, 3}, read)
        self.assertEqual(clocks["observed_start_mhz"],
                         {"min": 2100.25, "median": 2400.125, "max": 2700, "samples": 2})
        self.assertEqual(clocks["reported_max_mhz"], {"min": 4200, "max": 4400, "samples": 2})
        self.assertEqual(build_history.clock_mhz([], None, lambda path: ""),
                         {"observed_start_mhz": None, "reported_max_mhz": None})

    def test_opt_out_and_no_implicit_creation(self):
        result = self.run_command(*self.cmd("run", "check", sys.executable, "-c", "pass"),
                                  env={**self.env, build_history.DB_PATH: "off"})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(build_history.read(self.root), [])
        self.assertFalse((self.root / ".local").exists())

    def test_interruption_is_not_reported_as_success(self):
        script = (
            "import os, sys; sys.path.insert(0, sys.argv[1]); import build_history; "
            "build_history.execute = lambda *args, **kw: os._exit(97); "
            "build_history.record(sys.argv[2], 'run', 'check', ['unused'])")
        result = self.run_command(sys.executable, "-c", script, str(SCRIPT.parent), str(self.root))
        self.assertEqual(result.returncode, 97)
        row, = self.rows()
        self.assertIsNone(row["elapsed"])
        self.assertIsNone(row["exit_code"])
        self.assertEqual(row["outcome"], "unfinished")

    def test_toolchain_refreshed_at_finish_and_ignores_stale_evidence(self):
        evidence = self.root / "build/evidence"
        evidence.mkdir(parents=True)
        stale = evidence / "build-toolchain.json"
        stale.write_text(json.dumps({"rustc": "rustc 0.0.0-stale"}))
        old_time = time.time() - 3600
        os.utime(stale, (old_time, old_time))

        run_id, env, _started, began = build_history.start_run(self.root, "check")
        initial, = self.rows()
        self.assertNotEqual(initial["snapshot"]["toolchain"].get("rustc"), "rustc 0.0.0-stale")

        fresh = {
            "rustc": "rustc 1.90.0",
            "node": "v24.6.0",
            "node_selection": "pinned",
            "npm": "10.9.0",
            "zig": "0.14.0",
            "cargo_zigbuild": "cargo-zigbuild 0.19.8",
            "host": "Linux-test-x86_64",
            "host_glibc": ["glibc", "2.39"],
        }
        (evidence / "native-builder.json").write_text(json.dumps(fresh))
        build_history.finish_run(self.root, run_id, "check", 0, began)
        finished, = self.rows()
        toolchain = finished["snapshot"]["toolchain"]
        for key, value in fresh.items():
            self.assertEqual(toolchain[key], value)

    def test_version_probe_does_not_install_a_missing_toolchain(self):
        # Stands in for rustup's proxy, which installs a missing pinned toolchain
        # unless RUSTUP_AUTO_INSTALL=0.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        installed = self.root / "installed"
        rustc = bin_dir / "rustc"
        rustc.write_text(f'#!/bin/sh\n[ "$RUSTUP_AUTO_INSTALL" = 0 ] && exit 1\n: > "{installed}"\n')
        rustc.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
            os.environ.pop("RUSTUP_AUTO_INSTALL", None)
            build_history.start_run(self.root, "check")
        self.assertFalse(installed.exists())

    def test_timing_report_does_not_leak_across_stages(self):
        timings_dir = self.root / "build/target/cargo-timings"
        timings_dir.mkdir(parents=True)
        (timings_dir / "cargo-timing-20261206T000000Z-prev.html").write_text(SAMPLE_TIMING_HTML)

        failing = self.cmd("stage", "compile-release", sys.executable, "-c", "raise SystemExit(2)")
        result = self.run_command(*self.cmd("run", "check", *failing))
        self.assertEqual(result.returncode, 2)
        row, = self.rows()
        self.assertIsNone(row["stages"][0]["cargo"])

    def test_collection_errors_do_not_fail_build_or_mask_exit_code(self):
        malformed_html = """
        <script>const UNIT_DATA = [{"name": "a", "duration": null, "sections": [["fe", {"start": null, "end": "bad"}]]}];</script>
        """
        parsed = cargo_telemetry.parse_timings_html(malformed_html)
        self.assertEqual(parsed["compiled_packages"], ["a"])

        with mock.patch.object(build_history, "metadata", side_effect=RuntimeError("boom")):
            code = build_history.record(self.root, "run", "check", [sys.executable, "-c", "raise SystemExit(6)"])
        self.assertEqual(code, 6)

        run_id, env, _started, began = build_history.start_run(self.root, "check")
        try:
            with mock.patch.dict(os.environ, {build_history.RUN_ID: run_id, build_history.DB_PATH: env[build_history.DB_PATH]}):
                with mock.patch.object(cargo_telemetry, "parse_timings_html", side_effect=RuntimeError("boom")):
                    timings_dir = self.root / "build/target/cargo-timings"
                    timings_dir.mkdir(parents=True, exist_ok=True)
                    child = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('<html></html>')"
                    code = build_history.record(
                        self.root, "stage", "compile-release",
                        [sys.executable, "-c", child, str(timings_dir / "cargo-timing-new.html")],
                    )
        finally:
            build_history.finish_run(self.root, run_id, "check", 0, began)
        self.assertEqual(code, 0)

    def test_relative_reports_path_resolves_against_root_after_cd(self):
        with mock.patch.dict(os.environ, {build_history.REPORTS_PATH: "custom-reports", build_history.DB_PATH: ""}):
            run_id, env, _started, began = build_history.start_run(self.root, "check")
            try:
                self.assertEqual(env[build_history.REPORTS_PATH], str((self.root / "custom-reports").absolute()))
                sub = self.root / "sources/platform"
                sub.mkdir(parents=True)
                old_cwd = os.getcwd()
                try:
                    os.chdir(sub)
                    self.assertEqual(build_history.reports_location(self.root), (self.root / "custom-reports").absolute())
                finally:
                    os.chdir(old_cwd)
            finally:
                build_history.finish_run(self.root, run_id, "check", 0, began)

    def test_verify_package_isolates_repackaging_from_active_telemetry(self):
        (self.root / "dist").mkdir()
        (self.root / "build").mkdir()
        (self.root / "dist/SHA256SUMS").write_text("")
        spec = importlib.util.spec_from_file_location("verify_package_under_test", ROOT / "scripts/verify-package.py")
        verify_package = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {"BILIBI_TOOL_APPLICATION_ROOT": str(self.root)}):
            spec.loader.exec_module(verify_package)
        verify_package.recipe.ROOT = self.root
        verify_package.recipe.BUILD = self.root / "build"

        run_id, env, _started, began = build_history.start_run(self.root, "release", release_tag="setup-v1.0.0")
        with mock.patch.dict(os.environ, {build_history.RUN_ID: run_id, build_history.DB_PATH: env[build_history.DB_PATH]}):
            build_history.record_outcome(self.root, "package", "succeeded", release_tag="setup-v1.0.0")

            orig_run = subprocess.run

            def fake_run(cmd, **kwargs):
                if any("package.py" in str(arg) for arg in cmd):
                    child_env = kwargs.get("env") or {}
                    self.assertEqual(child_env.get(build_history.DB_PATH), "off")
                    self.assertNotIn(build_history.RUN_ID, child_env)
                    with mock.patch.dict(os.environ, child_env, clear=True):
                        with build_history.stage_context(self.root, "package", outcome_phase="package"):
                            raise RuntimeError("repackaging failed")
                return orig_run(cmd, **kwargs)

            with mock.patch.object(verify_package.subprocess, "run", side_effect=fake_run):
                with mock.patch.object(sys, "argv", ["verify-package.py", "--tag", "setup-v1.0.0", "--repository", "o/r"]):
                    with self.assertRaises(RuntimeError):
                        verify_package.main()
        build_history.finish_run(self.root, run_id, "release", 1, began, release_tag="setup-v1.0.0")

        row, = self.rows()
        self.assertEqual([s["name"] for s in row["stages"]], ["verify-package"])
        self.assertEqual(row["outcomes"]["package"], "succeeded")
        self.assertEqual(row["outcomes"]["verification"], "failed")

    def test_removed_outcome_subcommand_and_limit_flag(self):
        for args in (["show", "--limit", "5"], ["outcome", "build", "succeeded"]):
            res = subprocess.run([sys.executable, str(SCRIPT), str(self.root), *args],
                                 env=self.env, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)


if __name__ == "__main__":
    unittest.main()
