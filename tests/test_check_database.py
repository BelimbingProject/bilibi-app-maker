"""Local check databases belong to one checkout and one invocation."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import check_database


class CheckDatabaseTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.platform = Path(root)
        self.data = self.platform / '.local/postgres18/data'
        self.data.mkdir(parents=True)
        (self.data.parent / 'port').write_text('5459\n')
        self.sql = self.enterContext(mock.patch.object(subprocess, 'run'))
        self.sql.return_value = subprocess.CompletedProcess([], 0, str(self.data))

    def test_two_checks_get_distinct_databases_and_clean_up_even_on_failure(self):
        names = []
        for fail in (False, True):
            env = {}
            try:
                with check_database.prepare(self.platform, env):
                    self.assertTrue(env['DATABASE_URL'].endswith(':5459/bilibi'))
                    url = env['BILIBI_CHECK_DATABASE_URL']
                    self.assertIn(':5459/bilibi_check_', url)
                    names.append(url.split('/')[-1])
                    if fail:
                        raise RuntimeError('check failed')
            except RuntimeError:
                self.assertTrue(fail)
        self.assertNotEqual(*names)
        statements = [call.args[0][-1] for call in self.sql.call_args_list]
        for name in names:
            self.assertIn('CREATE DATABASE ' + name, statements)
            self.assertIn('DROP DATABASE ' + name, statements)

    def test_explicit_targets_are_never_created_or_dropped(self):
        for key in ('BILIBI_CHECK_DATABASE_URL', 'DATABASE_URL'):
            env = {key: 'postgresql://localhost/custom'}
            with check_database.prepare(self.platform, env):
                self.assertEqual(env[key], 'postgresql://localhost/custom')
        self.sql.assert_not_called()

    def test_a_different_server_on_the_remembered_port_is_left_alone(self):
        self.sql.return_value.stdout = '/another/cluster'
        with self.assertRaisesRegex(ValueError, 'bilibi start'):
            with check_database.prepare(self.platform, {}):
                self.fail('Check must stop')
        self.sql.assert_called_once()
        self.assertEqual(self.sql.call_args.args[0][-1], 'SHOW data_directory')
