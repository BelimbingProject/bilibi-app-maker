import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_history.py"
sys.path.insert(0, str(ROOT / "scripts"))
import build_history


class BuildHistoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "setup.toml").write_text(
            "[platform]\ncommit = '" + "a" * 40 + "'\nurl = 'https://private.invalid/a'\n")
        self.env = {name: value for name, value in os.environ.items()
                    if name not in (build_history.DB_PATH, build_history.RUN_ID)}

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
        check, = failure["stages"]
        self.assertEqual((check["name"], check["exit_code"]), ("compile", 7))
        self.assertGreater(check["elapsed"], 0)
        self.assertGreater(check["peak_rss_bytes"], 0)
        self.assertEqual(failure["snapshot"]["source_commits"], {"platform": "a" * 40})
        self.assertNotIn("private.invalid", json.dumps(failure))
        self.assertNotIn("SystemExit", json.dumps(failure))

    def test_rust_diagnostics_are_structured_not_raw_logs(self):
        message = (
            "error[E0308]: mismatched types PRIVATE_VALUE",
            "https://rust-lang.github.io/rust-clippy/master/index.html#needless_return",
        )
        child = "import sys; print(sys.argv[1], file=sys.stderr); raise SystemExit(101)"
        clippy = self.cmd("stage", "clippy", sys.executable, "-c", child, "\n".join(message))
        result = self.run_command(*self.cmd("run", "check", *clippy))
        self.assertEqual(result.returncode, 101)
        self.assertIn(b"PRIVATE_VALUE", result.stderr)
        row, = self.rows()
        stage, = row["stages"]
        self.assertEqual(stage["diagnostic_codes"], ["E0308", "clippy::needless_return"])
        self.assertNotIn("PRIVATE_VALUE", json.dumps(row))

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
            "build_history.execute = lambda *args: os._exit(97); "
            "build_history.record(sys.argv[2], 'run', 'check', ['unused'])")
        result = self.run_command(sys.executable, "-c", script, str(SCRIPT.parent), str(self.root))
        self.assertEqual(result.returncode, 97)
        row, = self.rows()
        self.assertIsNone(row["elapsed"])
        self.assertIsNone(row["exit_code"])


if __name__ == "__main__":
    unittest.main()
