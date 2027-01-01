"""Regression tests for offline nightly Git tools; no real remote calls."""
import contextlib
import fcntl
import io
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import nightly_mirrors as mirrors


class NightlyMirrors(unittest.TestCase):
    prefix = "https://example.invalid/team/"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = self.root / "local mirrors"
        self.local.mkdir()
        self.recipe = self.root / "setup.toml"
        self.write_recipe("a" * 40)

    def write_recipe(self, commit, extra=""):
        self.recipe.write_text(
            'format = 1\ntargets = ["x86_64-unknown-linux-gnu"]\n[platform]\n'
            f'url = "{self.prefix}platform.git"\ncommit = "{commit}"\n' + extra
        )

    def git(self, *args, **kwargs):
        return subprocess.run(["git", *args], check=True, text=True, capture_output=True, **kwargs).stdout.strip()

    def create_origin(self):
        work = self.root / "work"
        self.git("init", "-b", "main", str(work))
        self.git("-C", str(work), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-m", "fixture")
        return work, self.git("-C", str(work), "rev-parse", "HEAD")

    def run_offline(self, *command, env=None):
        return subprocess.run(
            [sys.executable, str(Path(mirrors.__file__).resolve()),
             "--mirror-dir", str(self.local), "--origin-prefix", self.prefix, "run", "--", *command],
            capture_output=True, text=True, timeout=10, env=env,
        )

    def test_cached_commit_works_without_network(self):
        work, commit = self.create_origin()
        self.git("clone", "--mirror", str(work), str(self.local / "platform.git"))
        got = self.run_offline("git", "ls-remote", self.prefix + "platform.git", "refs/heads/main")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.split()[0], commit)

    def test_app_maker_materializes_pinned_recipe_and_keeps_canonical_origin(self):
        work, commit = self.create_origin()
        self.git("clone", "--mirror", str(work), str(self.local / "platform.git"))
        self.write_recipe(commit)
        env = {**os.environ, "BILIBI_TOOL_APPLICATION_ROOT": str(self.root),
               "BILIBI_SOURCE_DIR": str(self.root / "sources"), "BILIBI_BUILD_DIR": str(self.root / "build")}
        recipe_script = str(Path(mirrors.__file__).resolve().with_name("recipe.py"))
        for _ in range(2):
            got = self.run_offline(sys.executable, recipe_script, "materialize", env=env)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertNotIn("differs", got.stdout)
        checkout = self.root / "sources" / "platform"
        self.assertEqual(self.git("-C", str(checkout), "rev-parse", "HEAD"), commit)
        self.assertEqual(self.git("-C", str(checkout), "config", "--get", "remote.origin.url"),
                         self.prefix + "platform.git")

    def test_unmapped_remote_is_denied(self):
        got = self.run_offline("git", "ls-remote", "https://example.invalid/other/platform.git")
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("transport 'https' not allowed", got.stderr)

    def test_missing_mirror_does_not_fall_back_online(self):
        got = self.run_offline("git", "ls-remote", self.prefix + "missing.git")
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("missing.git", got.stderr)

    def test_propagates_command_failure(self):
        self.assertEqual(self.run_offline(sys.executable, "-c", "raise SystemExit(23)").returncode, 23)

    def test_recipe_reads_unique_platform_domain_extension_repos(self):
        with self.recipe.open("a") as f:
            f.write(f'[[domains]]\nurl = "{self.prefix}billing.git"\ncommit = "{"b" * 40}"\n'
                    f'[[extensions]]\nurl = "{self.prefix}billing.git"\ncommit = "{"c" * 40}"\n')
        self.assertEqual(mirrors.recipe_repos(self.recipe, self.prefix),
                         {"platform": {"a" * 40}, "billing": {"b" * 40, "c" * 40}})
        with self.recipe.open("a") as f:
            f.write('[[extensions]]\nurl = "' + self.prefix + '../other.git"\ncommit = "' + 'd' * 40 + '"\n')
        with self.assertRaises(ValueError):
            mirrors.recipe_repos(self.recipe, self.prefix)

    def test_refresh_keeps_last_good_refs_when_origin_is_unavailable(self):
        work, commit = self.create_origin()
        origin = self.prefix + "platform.git"
        mirror = self.local / "platform.git"
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1",
                                     "GIT_CONFIG_KEY_0": f"url.{work.as_uri()}.insteadOf",
                                     "GIT_CONFIG_VALUE_0": origin}):
            self.assertTrue(mirrors.sync_one(self.local, origin, "platform"))
            # Verify a genuine fetch and the updated ref.
            self.git("-C", str(work), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "commit", "--allow-empty", "-m", "second")
            after = self.git("-C", str(work), "rev-parse", "HEAD")
            self.assertNotEqual(commit, after)
            self.assertTrue(mirrors.sync_one(self.local, origin, "platform"))
            work.rename(self.root / "unavailable")
            with patch.object(mirrors, "sleep") as sleep:
                self.assertFalse(mirrors.sync_one(self.local, origin, "platform"))
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 20, 40, 80])
            self.assertEqual(self.git("--git-dir", str(mirror), "rev-parse", "refs/heads/main"), after)

    def mirrored(self):
        """An origin, its URL, and patched Git config that reaches it without a network."""
        work, commit = self.create_origin()
        self.write_recipe(commit)
        origin = self.prefix + "platform.git"
        patcher = patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1",
                                          "GIT_CONFIG_KEY_0": f"url.{work.as_uri()}.insteadOf",
                                          "GIT_CONFIG_VALUE_0": origin})
        patcher.start()
        self.addCleanup(patcher.stop)
        return work, origin

    def sync(self, *args):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = mirrors.main(["--mirror-dir", str(self.local), "--origin-prefix", self.prefix,
                                 "sync", "--recipe", str(self.recipe), *args])
        return code, stderr.getvalue()

    def test_unadvertised_pins_are_kept_and_materialize_offline(self):
        work, _origin = self.mirrored()

        def orphan(message):
            return self.git("-C", str(work), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "commit-tree", "HEAD^{tree}", "-m", message)

        first, second = orphan("first orphan"), orphan("second orphan")
        tip = self.git("-C", str(work), "rev-parse", "HEAD")
        # An origin ref in the reserved namespace must not replace a cached pin.
        self.git("-C", str(work), "update-ref", f"refs/bilibi/pins/{first}", tip)
        self.write_recipe(first)
        self.assertEqual(self.sync(), (0, ""))
        mirror = self.local / "platform.git"
        self.assertEqual(self.git("--git-dir", str(mirror), "rev-parse", f"refs/bilibi/pins/{first}"), first)

        # Two recipe entries may name the same repository at different pins.
        self.write_recipe(first, f'[[domains]]\nid = "example"\nurl = "{self.prefix}platform.git"\n'
                                f'commit = "{second}"\n')
        self.assertEqual(self.sync(), (0, ""))
        self.git("--git-dir", str(mirror), "gc", "--prune=now")
        for commit in (first, second):
            self.assertEqual(self.git("--git-dir", str(mirror), "rev-parse", f"refs/bilibi/pins/{commit}"), commit)
        # A later recipe still keeps the old pinned ref, despite the origin's conflicting ref.
        self.write_recipe(second)
        self.assertEqual(self.sync(), (0, ""))
        self.assertEqual(self.git("--git-dir", str(mirror), "rev-parse", f"refs/bilibi/pins/{first}"), first)
        self.write_recipe(first, f'[[domains]]\nid = "example"\nurl = "{self.prefix}platform.git"\n'
                                f'commit = "{second}"\n')
        env = {**os.environ, "BILIBI_TOOL_APPLICATION_ROOT": str(self.root),
               "BILIBI_SOURCE_DIR": str(self.root / "sources"), "BILIBI_BUILD_DIR": str(self.root / "build")}
        recipe_script = str(Path(mirrors.__file__).resolve().with_name("recipe.py"))
        got = self.run_offline(sys.executable, recipe_script, "materialize", env=env)
        self.assertEqual(got.returncode, 0, got.stderr)
        for folder, commit in ((self.root / "sources/platform", first),
                               (self.root / "sources/platform/apps/domains/example", second)):
            self.assertEqual(self.git("-C", str(folder), "rev-parse", "HEAD"), commit)

    def test_missing_pin_fails_without_publishing_or_advancing_refs(self):
        work, _origin = self.mirrored()
        good = self.git("-C", str(work), "rev-parse", "HEAD")
        bad = "f" * 40
        self.write_recipe(bad)
        with patch.object(mirrors, "sleep"):
            code, stderr = self.sync()
        self.assertEqual(code, 1)
        self.assertIn("platform: mirror refresh failed", stderr)
        self.assertFalse((self.local / "platform.git").exists())

        self.write_recipe(good)
        self.assertEqual(self.sync(), (0, ""))
        self.git("-C", str(work), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-m", "new branch tip")
        self.write_recipe(bad)
        with patch.object(mirrors, "sleep"):
            code, _stderr = self.sync()
        self.assertEqual(code, 1)
        mirror = self.local / "platform.git"
        self.assertEqual(self.git("--git-dir", str(mirror), "rev-parse", "refs/heads/main"), good)
        self.assertEqual(self.git("--git-dir", str(mirror), "rev-parse", f"refs/bilibi/pins/{good}"), good)

    def test_invalid_pin_is_rejected_before_touching_mirrors(self):
        self.write_recipe("--bad")
        code, stderr = self.sync()
        self.assertEqual(code, 2)
        self.assertIn("commit must be a full lowercase 40-character commit ID", stderr)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_existing_mirror_of_another_origin_or_refspec_is_refused_without_retry(self):
        _work, origin = self.mirrored()
        mirror = self.local / "platform.git"
        self.assertTrue(mirrors.sync_one(self.local, origin, "platform"))
        for key, value in (("remote.origin.url", self.prefix + "other.git"),
                           ("remote.origin.fetch", "+refs/heads/*:refs/heads/*")):
            saved = self.git("--git-dir", str(mirror), "config", "--get", key)
            self.git("--git-dir", str(mirror), "config", key, value)
            with patch.object(mirrors, "sleep") as sleep, self.assertRaisesRegex(ValueError, "not a bare mirror"):
                mirrors.sync_one(self.local, origin, "platform")
            sleep.assert_not_called()
            self.git("--git-dir", str(mirror), "config", key, saved)
        self.assertTrue(mirrors.sync_one(self.local, origin, "platform"))

    def test_folder_that_is_not_a_repository_is_refused_without_retry(self):
        (self.local / "platform.git").mkdir()
        with patch.object(mirrors, "sleep") as sleep, self.assertRaisesRegex(ValueError, "not a bare mirror"):
            mirrors.sync_one(self.local, self.prefix + "platform.git", "platform")
        sleep.assert_not_called()

    def test_symlinked_mirror_path_is_refused(self):
        _work, origin = self.mirrored()
        self.assertTrue(mirrors.sync_one(self.local, origin, "platform"))
        (self.local / "platform.git").rename(self.root / "elsewhere.git")
        (self.local / "platform.git").symlink_to(self.root / "elsewhere.git")
        with self.assertRaisesRegex(ValueError, "symlink"):
            mirrors.sync_one(self.local, origin, "platform")

    def test_refused_origin_is_not_retried(self):
        failure = subprocess.CalledProcessError(128, "git", stderr="fatal: Authentication failed for 'origin'\n")
        with patch.object(mirrors, "git", side_effect=failure) as git, patch.object(mirrors, "sleep") as sleep, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertFalse(mirrors.sync_one(self.local, self.prefix + "platform.git", "platform"))
        self.assertEqual(git.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("not retrying", stderr.getvalue())

    def test_sync_rejects_an_invalid_extra_before_touching_mirrors(self):
        code, stderr = self.sync("--extra", "../escape")
        self.assertEqual(code, 2)
        self.assertIn("Invalid mirror configuration", stderr)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_sync_exits_nonzero_on_partial_failure_and_keeps_the_good_mirrors(self):
        _work, _origin = self.mirrored()
        with patch.object(mirrors, "sleep"):
            code, stderr = self.sync("--extra", "absent")
        self.assertEqual(code, 1)
        self.assertIn("absent: mirror refresh failed", stderr)
        self.assertTrue((self.local / "platform.git" / "HEAD").is_file())
        self.assertFalse((self.local / "absent.git").exists())
        # An existing mirror with the wrong origin also fails the run, and the others still refresh.
        self.git("--git-dir", str(self.local / "platform.git"), "config", "remote.origin.url", self.prefix + "other.git")
        self.assertEqual(self.sync()[0], 1)

    def test_sync_gives_up_on_a_held_lock_and_names_it(self):
        with (self.local / ".sync.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_SH)
            code, stderr = self.sync("--lock-wait", "0.1")
        self.assertEqual(code, 1)
        self.assertIn(str(self.local / ".sync.lock"), stderr)
        self.assertEqual([p.name for p in self.local.iterdir()], [".sync.lock"])

    def test_background_process_left_by_the_command_does_not_keep_the_lock(self):
        got = self.run_offline("sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.addCleanup(os.kill, int(got.stdout), signal.SIGKILL)
        os.kill(int(got.stdout), 0)  # still running
        with (self.local / ".sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_run_holds_the_shared_lock_while_the_command_runs(self):
        probe = ("import fcntl,sys\n"
                 "with open(sys.argv[1], 'a') as lock:\n"
                 "    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                 "    except BlockingIOError: sys.exit(7)\n")
        got = self.run_offline(sys.executable, "-c", probe, str(self.local / ".sync.lock"))
        self.assertEqual(got.returncode, 7, got.stderr)

    def test_run_explains_a_missing_mirror_directory_and_a_missing_command(self):
        got = self.run_offline("no-such-command-for-this-test")
        self.assertEqual(got.returncode, 127)
        self.assertIn("no-such-command-for-this-test: command not found", got.stderr)
        shutil.rmtree(self.local)
        got = self.run_offline("true")
        self.assertEqual(got.returncode, 1)
        self.assertIn("mirror directory does not exist; run sync first", got.stderr)
        self.assertFalse(self.local.exists())

    def test_run_forwards_termination_and_reports_the_signal(self):
        marker = self.root / "started"
        child = ("import pathlib,signal,sys,time\n"
                 "signal.signal(signal.SIGTERM, lambda *_: sys.exit(42))\n"
                 "pathlib.Path(sys.argv[1]).touch()\ntime.sleep(30)\n")
        for script, expected in ((child, 42), (child.replace("signal.signal(", "("), 128 + signal.SIGTERM)):
            marker.unlink(missing_ok=True)
            runner = subprocess.Popen(
                [sys.executable, str(Path(mirrors.__file__).resolve()), "--mirror-dir", str(self.local),
                 "--origin-prefix", self.prefix, "run", "--", sys.executable, "-c", script, str(marker)])
            self.addCleanup(runner.kill)
            for _ in range(200):
                if marker.exists():
                    break
                time.sleep(0.05)
            runner.send_signal(signal.SIGTERM)
            self.assertEqual(runner.wait(timeout=10), expected)


if __name__ == "__main__":
    unittest.main()
