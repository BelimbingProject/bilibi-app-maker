"""Give each local check a new database on this launcher's private cluster."""
import contextlib
from pathlib import Path
import subprocess
import sys
import uuid


def private_port(platform):
    try:
        port = int((Path(platform) / '.local/postgres18/port').read_text())
    except (OSError, ValueError):
        return None
    return port if 0 < port <= 65535 else None


@contextlib.contextmanager
def prepare(platform, env):
    """Only clean up a database created here. An explicit target belongs to the caller."""
    port = private_port(platform)
    if not port or env.get('DATABASE_URL'):
        yield
        return
    base = f'postgresql://bilibi:bilibi@127.0.0.1:{port}'
    env['DATABASE_URL'] = f'{base}/bilibi'
    if env.get('BILIBI_CHECK_DATABASE_URL'):
        yield
        return

    # A remembered port can have been taken by a different checkout.
    def sql(statement):
        return subprocess.run(['psql', '-XwAtq', '-v', 'ON_ERROR_STOP=1', '-c', statement],
                              text=True, capture_output=True, check=False,
                              env={**env, 'PGHOST': '127.0.0.1', 'PGPORT': str(port), 'PGUSER': 'bilibi',
                                   'PGPASSWORD': 'bilibi', 'PGDATABASE': 'postgres', 'PGCONNECT_TIMEOUT': '5'})

    def ours():
        data = sql('SHOW data_directory')
        return not data.returncode and Path(data.stdout.strip()).resolve() == (platform / '.local/postgres18/data').resolve()

    if not ours():
        raise ValueError('Start this copy with ./bilibi start, or set BILIBI_CHECK_DATABASE_URL '
                         'to an empty PostgreSQL 18 database (docs/guides/releasing.md).')
    name = 'bilibi_check_' + uuid.uuid4().hex
    if sql(f'CREATE DATABASE {name}').returncode:
        raise ValueError(f'Could not create a check database on port {port}. Set BILIBI_CHECK_DATABASE_URL '
                         'to an empty PostgreSQL 18 database (docs/guides/releasing.md).')
    try:
        env['BILIBI_CHECK_DATABASE_URL'] = f'{base}/{name}'
        yield
    finally:
        if not ours() or sql(f'DROP DATABASE {name}').returncode:
            print(f'Could not remove the temporary database {name} on port {port}. '
                  'See docs/guides/releasing.md.', file=sys.stderr)
