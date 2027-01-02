"""The shared nightly warm step fills Cargo and npm caches from the saved composition."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/warm.sh'
sys.path.insert(0, str(ROOT / 'scripts'))
import build_history

ORIGIN = 'https://example.invalid/team/platform.git'
DISCOVERY = '''def version_at_head(label, folder):
    return None

if __name__ == '__main__':
    pass
'''


class WarmTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='bilibi-warm-test-')
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.app = self.temp / 'app'
        self.app.mkdir()
        self.log = self.temp / 'commands.log'
        self.git_env = {
            **os.environ,
            'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
            'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid',
        }
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith('GIT_') and key not in (
                        'BILIBI_HISTORY_RUN_ID', 'BILIBI_BUILD_HISTORY', 'BILIBI_BUILD_REPORTS',
                        'BILIBI_SOURCE_DIR', 'BILIBI_BUILD_DIR', 'CARGO_TARGET_DIR')}

    def command(self, *args, env=None, **options):
        return subprocess.run(args, env=env, capture_output=True, text=True, **options)

    def git(self, folder, *args):
        result = self.command('git', '-C', str(folder), *args, env=self.git_env, check=True)
        return result.stdout.strip()

    def write_program(self, name, extra=''):
        path = self.temp / 'bin' / name
        path.parent.mkdir(exist_ok=True)
        path.write_text('#!/bin/sh\n'
                         f'printf "{name}" >> "$WARM_LOG"\n'
                         'printf " %s" "$@" >> "$WARM_LOG"\n'
                         'printf "\\n" >> "$WARM_LOG"\n'
                         + extra +
                         'exit 0\n')
        path.chmod(0o755)

    def fixture(self):
        platform = self.app / 'sources/platform'
        platform.mkdir(parents=True)
        self.git(platform, 'init', '-b', 'main')
        (platform / 'scripts').mkdir()
        (platform / 'scripts/discover-modules.py').write_text(DISCOVERY)
        for layer in ('domains', 'extensions'):
            (platform / 'apps' / layer).mkdir(parents=True)
        (platform / '.gitignore').write_text('/.local/\n__pycache__/\n')
        (platform / 'Cargo.lock').write_text('# Platform lock\n')
        self.git(platform, 'add', '.')
        self.git(platform, 'commit', '-m', 'Platform')
        self.git(platform, 'remote', 'add', 'origin', ORIGIN)
        commit = self.git(platform, 'rev-parse', 'HEAD')

        composition = self.app / 'composition'
        composition.mkdir()
        lock = b'# Composition lock\n'
        (composition / 'Cargo.lock').write_bytes(lock)
        (composition / 'manifest.txt').write_text(
            f'platform = "{commit}"\nplatform_version = "0.1.0"\n'
            f'cargo_lock_sha256 = "{hashlib.sha256(lock).hexdigest()}"\n'
        )
        (self.app / 'setup.toml').write_text(
            'format = 1\ntargets = ["x86_64-unknown-linux-gnu"]\n\n'
            f'[platform]\nurl = "{ORIGIN}"\ncommit = "{commit}"\n'
        )
        self.write_program('npm')
        self.write_program('cargo', 'if [ "$1" = fetch ] && [ -n "${FAKE_CARGO_FETCH_EXIT:-}" ]; then '
                                     'exit "$FAKE_CARGO_FETCH_EXIT"; fi\n')
        (self.temp / 'bin/node').write_text('#!/bin/sh\necho v24.6.0\n')
        (self.temp / 'bin/node').chmod(0o755)

    def warm_env(self, **extra):
        return {
            **self.env,
            'PATH': f'{self.temp / "bin"}{os.pathsep}{os.environ["PATH"]}',
            'WARM_LOG': str(self.log),
            'BILIBI_TOOL_APPLICATION_ROOT': str(self.app),
            'BILIBI_SOURCE_DIR': str(self.app / 'sources'),
            'BILIBI_BUILD_DIR': str(self.app / 'build'),
            'BILIBI_BUILD_HISTORY': str(self.app / '.local/history.sqlite3'),
            **extra,
        }

    def commands(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def rows(self):
        with mock.patch.dict(os.environ, {'BILIBI_BUILD_HISTORY': str(self.app / '.local/history.sqlite3')}):
            return build_history.read(self.app)

    def record(self):
        return {str(path.relative_to(self.app)): path.read_bytes()
                for path in [self.app / 'setup.toml', *sorted((self.app / 'composition').iterdir())]}

    def test_warms_assets_and_crates_without_changing_the_saved_record(self):
        self.fixture()
        before = self.record()
        result = self.command('bash', str(SCRIPT), env=self.warm_env(), timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Cargo and npm caches are ready', result.stdout)

        commands = self.commands()
        assets = 'npm ci --prefix apps/base/ui/assets --no-audit --no-fund --ignore-scripts'
        crates = 'cargo fetch --locked'
        self.assertIn(assets, commands)
        self.assertIn(crates, commands)
        self.assertLess(commands.index(assets), commands.index(crates))
        self.assertNotIn('--target', commands[commands.index(crates)].split())
        self.assertEqual(self.record(), before)

        run, = self.rows()
        self.assertEqual((run['kind'], run['exit_code'], run['outcome']), ('warm', 0, 'succeeded'))
        self.assertEqual(run['outcomes']['warm'], 'succeeded')
        self.assertEqual([(stage['name'], stage['exit_code']) for stage in run['stages']],
                         [('restore', 0), ('install-assets', 0), ('fetch-crates', 0)])

    def test_failed_cargo_fetch_keeps_its_exit_code_and_is_recorded(self):
        self.fixture()
        result = self.command('bash', str(SCRIPT), env=self.warm_env(FAKE_CARGO_FETCH_EXIT='9'), timeout=30)
        self.assertEqual(result.returncode, 9)
        self.assertNotIn('Cargo and npm caches are ready', result.stdout)
        run, = self.rows()
        self.assertEqual((run['kind'], run['exit_code'], run['outcome']), ('warm', 9, 'failed'))
        self.assertEqual(run['outcomes']['warm'], 'failed')
        self.assertEqual(run['outcomes']['failed_stage'], 'fetch-crates')
        self.assertEqual([(stage['name'], stage['exit_code']) for stage in run['stages']],
                         [('restore', 0), ('install-assets', 0), ('fetch-crates', 9)])

    def test_failed_restore_stops_before_fetching(self):
        self.fixture()
        (self.app / 'sources/platform/notes').write_text('uncommitted\n')
        result = self.command('bash', str(SCRIPT), env=self.warm_env(), timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unexpected working tree change', result.stderr)
        self.assertNotIn('npm ci --prefix apps/base/ui/assets --no-audit --no-fund --ignore-scripts',
                         self.commands())
        self.assertNotIn('cargo fetch --locked', self.commands())
        run, = self.rows()
        self.assertEqual((run['kind'], run['outcome']), ('warm', 'failed'))


if __name__ == '__main__':
    unittest.main()
