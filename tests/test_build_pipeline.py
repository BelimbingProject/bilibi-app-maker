import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_history
import build_pipeline

DAY = 86400
EPOCH = 1_800_000_000


def stage(name, elapsed, exit_code=0, codes=(), kind=None):
    return {"name": name, "elapsed": elapsed, "exit_code": exit_code,
            "outcome": "succeeded" if exit_code == 0 else "failed",
            "diagnostic_codes": list(codes), "failure_kind": kind}


def run(number, kind, stages, exit_code=0):
    started = EPOCH + number * DAY
    return {"id": f"{number:032x}", "kind": kind, "started": started,
            "started_utc": build_history.build_compare.utc_iso(started),
            "elapsed": sum(s["elapsed"] for s in stages), "exit_code": exit_code, "release_tag": None,
            "outcome": "unfinished" if exit_code is None else "succeeded" if exit_code == 0 else "failed",
            "stages": stages}


def good(number, lint=200.0, release=900.0, kind="check"):
    return run(number, kind, [stage("clippy", lint), stage("compile-release", release), stage("package", 60.0)])


class SummaryTest(unittest.TestCase):
    def history(self):
        """Newest first: one slow day, one failed day, then eight ordinary days."""
        rows = [good(n, lint=200.0 + n, release=900.0 + n) for n in range(1, 9)]
        rows.append(run(9, "check", [stage("clippy", 210.0),
                                     stage("compile-release", 30.0, 101, ["E0308", "clippy::needless_return"],
                                           "rust_error_and_clippy_lint")], exit_code=101))
        rows.append(good(10, lint=420.0, release=2000.0))
        return list(reversed(rows))

    def test_usual_is_the_middle_value_of_the_last_ten_good_runs(self):
        group, = build_pipeline.summarize(self.history())["kinds"]
        self.assertEqual(group["steps"], ["clippy", "compile-release", "package"])
        self.assertEqual(group["usual_from"], 9)
        self.assertEqual(group["usual"]["package"], 60.0)
        # Nine good runs: eight ordinary days and the slow day; the failed run is not counted.
        self.assertEqual(group["usual"]["clippy"], 205.0)
        self.assertEqual(group["usual"]["compile-release"], 905.0)

    def test_failed_step_carries_its_error_codes_and_slow_steps_are_marked(self):
        group, = build_pipeline.summarize(self.history())["kinds"]
        slow, failed, *_ = group["runs"]
        self.assertEqual((slow["slow"], [c and c["slow"] for c in slow["cells"]]), (True, [True, True, False]))
        self.assertEqual(failed["failed_step"], "compile-release")
        self.assertEqual(failed["cells"][1]["codes"], ["E0308", "clippy::needless_return"])
        self.assertFalse(failed["cells"][1]["slow"])
        self.assertEqual(failed["cells"][2], None)

    def test_too_few_good_runs_give_no_usual_time_and_no_slow_mark(self):
        group, = build_pipeline.summarize([good(2, lint=9999.0), good(1)])["kinds"]
        self.assertEqual(group["usual"]["clippy"], None)
        self.assertFalse(any(cell["slow"] for entry in group["runs"] for cell in entry["cells"]))

    def test_last_good_and_last_build_lines(self):
        summary = build_pipeline.summarize(self.history())
        self.assertEqual(summary["last_good"]["id"], f"{10:032x}")
        history = [row for row in self.history() if row["id"] != f"{10:032x}"]
        line = build_pipeline.last_good_line(build_pipeline.summarize(history))
        self.assertRegex(line, r"^Last good build: 20\d\d-\d\d-\d\d \d\d:\d\dZ \(check 000000000000, 19m36\); "
                               r"last build: .* \(check 000000000000, failed\)$")
        failed = [row for row in history if row["outcome"] == "failed"]
        self.assertIn("Last good build: none recorded", build_pipeline.last_good_line(build_pipeline.summarize(failed)))
        self.assertEqual(build_pipeline.last_good_line(build_pipeline.summarize([])), "No builds recorded in this copy.")

    def test_each_kind_has_its_own_columns_and_usual_times(self):
        rows = self.history() + [run(20, "release", [stage("check-main", 5.0), stage("wait-build", 100.0)])]
        kinds = {group["kind"]: group for group in build_pipeline.summarize(sorted(rows, key=lambda r: -r["started"]))["kinds"]}
        self.assertEqual(kinds["release"]["steps"], ["check-main", "wait-build"])
        self.assertEqual(kinds["check"]["steps"], ["clippy", "compile-release", "package"])

    def test_text_view_shows_marks_failure_and_usual_line(self):
        text = build_pipeline.render_text(build_pipeline.summarize(self.history()))
        self.assertIn("FAIL 30s (E0308, clippy::needless_return)", text)
        self.assertIn("failed at compile-release", text)
        self.assertRegex(text, r"7m00 !")
        self.assertRegex(text, r"usual\s+middle of 9\s+3m25\s+15m05\s+1m00")
        self.assertIn("Last good build: ", text.splitlines()[-1])
        self.assertEqual(build_pipeline.render_text(build_pipeline.summarize([])), "No build history in this copy.")

    def test_html_is_one_static_page_with_colours_and_bars(self):
        summary = build_pipeline.summarize(self.history())
        summary["kinds"][0]["runs"][0]["cells"][0]["step"] = "<b>x</b>"
        page = build_pipeline.render_html(summary)
        self.assertNotRegex(page.lower(), r"<script|<link|<img|<iframe|https?://|@import|url\(")
        for css in ('class="num ok"', 'class="num fail"', 'class="num slow"', 'class="bar"'):
            self.assertIn(css, page)
        self.assertIn("E0308, clippy::needless_return", page)
        self.assertNotIn("<b>x</b>", page)
        self.assertRegex(page, r'style="width:\d+%"')
        with tempfile.TemporaryDirectory() as folder:
            path = build_pipeline.write_html(Path(folder) / "build-reports", summary)
            self.assertEqual(path.name, "builds.html")
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["builds.html"])


class StoredHistoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.saved = {name: os.environ.pop(name, None) for name in (build_history.DB_PATH, build_history.REPORTS_PATH)}
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) for k, v in self.saved.items() if v is not None])
        build_history.write(build_history.location(self.root), "SELECT 1", (), initialize=True)
        with contextlib.closing(sqlite3.connect(build_history.location(self.root))) as db, db:
            for n in range(1, 5):
                row = good(n)
                db.execute("INSERT INTO runs (id, kind, started, elapsed, exit_code, snapshot) VALUES (?,?,?,?,?,?)",
                           (row["id"], row["kind"], row["started"], row["elapsed"], 0, json.dumps({})))
                for item in row["stages"]:
                    db.execute("INSERT INTO stages (run_id, name, started, elapsed, exit_code, diagnostic_codes) "
                               "VALUES (?,?,?,?,?,?)", (row["id"], item["name"], row["started"], item["elapsed"], 0, "[]"))

    def test_pipeline_reads_through_build_history_and_writes_one_file_under_build_reports(self):
        summary = build_history.pipeline(self.root)
        self.assertEqual(len(summary["kinds"][0]["runs"]), 4)
        self.assertIn("Last good build: ", build_history.last_good_build(self.root))
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            build_history.show(self.root, html=True)
        self.assertEqual(printed.getvalue().strip(), str(self.root / ".local/build-reports/builds.html"))
        self.assertTrue((self.root / ".local/build-reports/builds.html").is_file())

    def test_no_history_is_a_plain_message_and_status_has_no_line(self):
        empty = Path(tempfile.mkdtemp(dir=self.temp.name))
        self.assertEqual(build_history.pipeline(empty)["kinds"], [])
        self.assertEqual(build_history.last_good_build(empty), "No builds recorded in this copy.")


if __name__ == "__main__":
    unittest.main()
