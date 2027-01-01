"""The nightly profile accepts only closed-form, non-secret application choices."""
import copy
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zoneinfo

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/nightly_profile.py'
sys.path.insert(0, str(ROOT / 'scripts'))
import build_history
import nightly_profile

IMAGE = 'postgres:18.0-bookworm@sha256:' + '3f' * 32
TEXT = f'''format = 1
repository = "example-org/my-bilibi"

[tag]
prefix = "nightly"
timezone = "Asia/Kuala_Lumpur"

[build]
history = "trial-nightly"
keep = 3
jobs = 12

[check]
postgres_image = "{IMAGE}"
'''
KUALA_LUMPUR = zoneinfo.ZoneInfo('Asia/Kuala_Lumpur')


def at(*parts):
    return datetime(*parts, tzinfo=KUALA_LUMPUR).timestamp()


class NightlyProfileTest(unittest.TestCase):
    def setUp(self):
        self.data = tomllib.loads(TEXT)
        self.profile = nightly_profile.validate(self.data)

    def refused(self, message, change):
        data = copy.deepcopy(self.data)
        change(data)
        with self.assertRaisesRegex(ValueError, message):
            nightly_profile.validate(data)

    def test_reads_every_choice_and_leaves_optional_ones_out(self):
        self.assertEqual(nightly_profile.flat(self.profile), [
            ('repository', 'example-org/my-bilibi'), ('tag.prefix', 'nightly'),
            ('tag.timezone', 'Asia/Kuala_Lumpur'), ('build.history', 'trial-nightly'),
            ('build.keep', 3), ('build.jobs', 12), ('check.postgres_image', IMAGE)])
        del self.data['check'], self.data['build']['jobs']
        names = [name for name, _ in nightly_profile.flat(nightly_profile.validate(self.data))]
        self.assertEqual(names, ['repository', 'tag.prefix', 'tag.timezone', 'build.history', 'build.keep'])

    def test_history_label_is_one_the_recorder_accepts(self):
        self.assertEqual(nightly_profile.HISTORY.pattern, build_history.LABEL_RE.pattern)

    def test_refuses_another_format_and_missing_choices(self):
        self.refused('format = 1', lambda d: d.update(format=2))
        self.refused('format = 1', lambda d: d.pop('format'))
        self.refused('needs repository', lambda d: d.pop('repository'))
        self.refused(r'needs a \[tag\] section', lambda d: d.pop('tag'))
        self.refused('needs build.keep', lambda d: d['build'].pop('keep'))
        self.refused('tag must be a section', lambda d: d.update(tag='nightly'))

    def test_operator_decisions_and_unknown_keys_have_no_place(self):
        for name in ('schedule', 'signing', 'destination', 'database', 'backup', 'rollback', 'token'):
            self.refused(f'{name} stays under operator control', lambda d, name=name: d.update({name: {}}))
        self.refused('build.key stays under operator control', lambda d: d['build'].update(key='operator.pem'))
        self.refused('Unknown nightly.toml key: colour', lambda d: d.update(colour='red'))
        self.refused('Unknown nightly.toml key: tag.suffix', lambda d: d['tag'].update(suffix='x'))

    def test_no_value_can_carry_a_secret_or_an_unpinned_image(self):
        self.refused('repository is not valid',
                     lambda d: d.update(repository='https://user:hunter2@github.com/example-org/my-bilibi'))
        self.refused('tag.prefix is not valid', lambda d: d['tag'].update(prefix='nightly; rm -rf /'))
        self.refused('not a known time zone', lambda d: d['tag'].update(timezone='Mars/Olympus'))
        self.refused('tag.timezone is not valid', lambda d: d['tag'].update(timezone='../../etc/passwd'))
        self.refused('build.history is not valid', lambda d: d['build'].update(history='Trial Nightly'))
        self.refused('check.postgres_image is not valid',
                     lambda d: d['check'].update(postgres_image='postgres:18'))
        self.refused('check.postgres_image is not valid',
                     lambda d: d['check'].update(postgres_image='postgresql://postgres:pw@db/app'))
        for value in (0, 100, True, '3', 2.0):
            self.refused('build.keep must be a whole number', lambda d, value=value: d['build'].update(keep=value))
        self.refused('build.jobs must be a whole number', lambda d: d['build'].update(jobs=0))

    def test_shell_assignments_are_plain_words(self):
        self.assertEqual(nightly_profile.shell(self.profile).splitlines(), [
            'BILIBI_NIGHTLY_REPOSITORY=example-org/my-bilibi', 'BILIBI_NIGHTLY_TAG_PREFIX=nightly',
            'BILIBI_NIGHTLY_TAG_TIMEZONE=Asia/Kuala_Lumpur', 'BILIBI_NIGHTLY_BUILD_HISTORY=trial-nightly',
            'BILIBI_NIGHTLY_BUILD_KEEP=3', 'BILIBI_NIGHTLY_BUILD_JOBS=12',
            f'BILIBI_NIGHTLY_CHECK_POSTGRES_IMAGE={IMAGE}'])

    def test_tag_names_the_minute_in_the_profile_time_zone(self):
        # 22:30 UTC on the 30th is already 06:30 on the 31st in Kuala Lumpur.
        now = datetime(2026, 12, 30, 22, 30, 59, tzinfo=zoneinfo.ZoneInfo('UTC')).timestamp()
        tag = nightly_profile.tag_for(self.profile, now)
        self.assertEqual(tag, 'nightly-2026-12-31-0630')
        self.assertEqual(nightly_profile.check_tag(self.profile, tag, now), tag)

    def test_tag_must_be_this_minute_and_never_ahead(self):
        now = at(2026, 11, 30, 6, 0, 30)

        def refused(message, tag, **options):
            with self.assertRaisesRegex(ValueError, message):
                nightly_profile.check_tag(self.profile, tag, now, **options)

        nightly_profile.check_tag(self.profile, 'nightly-2026-11-30-0556', now)
        refused('dated ahead', 'nightly-2026-11-30-0601')
        refused('dated ahead', 'nightly-2026-12-01-0600', delivered=True)
        refused('is not the current Asia/Kuala_Lumpur time', 'nightly-2026-11-30-0555')
        nightly_profile.check_tag(self.profile, 'nightly-2026-11-01-0600', now, delivered=True)
        refused('must be nightly-YYYY-MM-DD-HHMM', 'nightly-2026-11-30')
        refused('must be nightly-YYYY-MM-DD-HHMM', 'weekly-2026-11-30-0600')
        refused('must be nightly-YYYY-MM-DD-HHMM', 'nightly-2026-11-30-0600\n')
        refused('not a real date and time', 'nightly-2026-02-30-0600')
        refused('not a real date and time', 'nightly-2026-11-30-2460')

    def test_tag_handles_repeated_local_minutes(self):
        self.data['tag']['timezone'] = 'America/New_York'
        profile = nightly_profile.validate(self.data)
        utc = zoneinfo.ZoneInfo('UTC')

        def instant(hour, minute, second=0):
            return datetime(2026, 11, 1, hour, minute, second, tzinfo=utc).timestamp()

        tag = 'nightly-2026-11-01-0130'
        for now in (instant(5, 30, 59), instant(6, 30, 59)):
            self.assertEqual(nightly_profile.tag_for(profile, now), tag)
            self.assertEqual(nightly_profile.check_tag(profile, tag, now), tag)
        # In the first hour, the second occurrence is still future, so it cannot
        # make an old tag current. In the second, the later occurrence wins.
        with self.assertRaisesRegex(ValueError, 'is not the current'):
            nightly_profile.check_tag(profile, tag, instant(5, 35))
        self.assertEqual(nightly_profile.check_tag(profile, tag, instant(6, 34, 59)), tag)
        with self.assertRaisesRegex(ValueError, 'is not the current'):
            nightly_profile.check_tag(profile, tag, instant(6, 35))
        self.assertEqual(nightly_profile.check_tag(profile, tag, instant(6, 35), delivered=True), tag)
        for delivered in (False, True):
            with self.assertRaisesRegex(ValueError, 'dated ahead'):
                nightly_profile.check_tag(profile, tag, instant(5, 29), delivered=delivered)

    def test_documented_shell_example_stops_if_profile_is_invalid(self):
        guide = (ROOT / 'docs/guides/nightly-profile.md').read_text()
        example = next(block.split('```', 1)[0] for block in guide.split('```bash\n')[1:]
                       if 'assignments=' in block)
        with tempfile.TemporaryDirectory() as tmp:
            def run():
                return subprocess.run(['bash', '-c', 'set -e\ntools=$1\n' + example + '\necho reached',
                                       'bash', str(ROOT)], cwd=tmp, capture_output=True, text=True)

            missing = run()
            self.assertEqual((missing.returncode, missing.stdout), (2, ''))
            self.assertIn('No nightly.toml', missing.stderr)
            (Path(tmp) / 'nightly.toml').write_text(TEXT)
            valid = run()
            self.assertEqual((valid.returncode, valid.stdout), (0, 'nightly\nreached\n'))

    def test_command_reports_a_fault_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            def run(*args):
                return subprocess.run([sys.executable, str(SCRIPT), tmp, *args], capture_output=True, text=True)

            missing = run('check')
            self.assertEqual((missing.returncode, missing.stdout), (2, ''))
            self.assertIn('No nightly.toml', missing.stderr)
            (Path(tmp) / 'nightly.toml').write_text(TEXT)
            self.assertEqual(run('check').stdout.splitlines()[0], 'repository = example-org/my-bilibi')
            self.assertIn('BILIBI_NIGHTLY_TAG_PREFIX=nightly\n', run('shell').stdout)
            tag = run('tag').stdout.strip()
            self.assertEqual(run('check-tag', tag).stdout.strip(), tag)
            ahead = run('check-tag', 'nightly-2999-01-01-0000', '--delivered')
            self.assertEqual(ahead.returncode, 2)
            self.assertNotIn('Traceback', ahead.stderr)
            (Path(tmp) / 'nightly.toml').write_text(TEXT + '\n[signing]\nkey = "operator.pem"\n')
            refused = run('shell')
            self.assertEqual((refused.returncode, refused.stdout), (2, ''))
            self.assertIn('signing stays under operator control', refused.stderr)
            (Path(tmp) / 'nightly.toml').write_text('format = \n')
            self.assertIn('not valid TOML', run('check').stderr)


if __name__ == '__main__':
    unittest.main()
