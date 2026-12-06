#!/usr/bin/env python3
"""Prove packaging determinism by repackaging the same checked program."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

import build_history
import recipe

from publish import verify_files


def main():
    tools = Path(__file__).resolve().parent.parent
    root = recipe.ROOT
    with build_history.stage_context(root, 'verify-package', dist_dir=root / 'dist', outcome_phase='verification'):
        before = verify_files(root / 'dist')
        # Keep proof under build/, never in the install archive or Git index.
        with tempfile.TemporaryDirectory(prefix='package-proof-', dir=recipe.BUILD) as temp:
            saved = Path(temp) / 'dist'
            (root / 'dist').rename(saved)
            try:
                env = os.environ.copy()
                env[build_history.DB_PATH] = 'off'
                env.pop(build_history.RUN_ID, None)
                subprocess.run([sys.executable, str(tools / 'scripts/package.py'), *sys.argv[1:]], env=env, check=True)
                after = verify_files(root / 'dist')
                if before != after:
                    raise ValueError('Packaging the same checked bytes produced different asset digests')
            except BaseException:
                if not (root / 'dist').exists():
                    saved.rename(root / 'dist')
                raise
        print('Repeated packaging produced identical SHA-256 values for all assets.')
        print('This does not claim two clean compiler builds produce identical programs.')


if __name__ == '__main__':
    main()
