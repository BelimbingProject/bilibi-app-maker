"""Regression tests for offline nightly Git tools; no real remote calls."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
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
        self.recipe.write_text('[platform]\nurl = "' + self.prefix + 'platform.git"\n')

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
        self.recipe.write_text(
            'format = 1\ntargets = ["x86_64-unknown-linux-gnu"]\n[platform]\n'
            f'url = "{self.prefix}platform.git"\ncommit = "{commit}"\n'
        )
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
            f.write('[[domains]]\nurl = "' + self.prefix + 'billing.git"\n'
                    '[[extensions]]\nurl = "' + self.prefix + 'billing.git"\n')
        self.assertEqual(mirrors.recipe_repos(self.recipe, self.prefix), {"platform", "billing"})
        with self.recipe.open("a") as f:
            f.write('[[extensions]]\nurl = "' + self.prefix + '../other.git"\n')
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


if __name__ == "__main__":
    unittest.main()
