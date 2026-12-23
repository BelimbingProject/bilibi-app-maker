"""Exercise release selection with Cargo's real workspace metadata and builder."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/release_build.py'


class ReleaseBuildTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cargo'), 'Cargo is required')
    def test_builds_products_and_excludes_walkthroughs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Cargo.toml').write_text(
                '[workspace]\nresolver="2"\nmembers=['
                '"web", "installer", "fixtures/walkthrough", '
                '"apps/domains/example/fixtures/walkthrough"]\n'
            )
            for path, name, source in [
                ('web', 'test-web', 'fn main() {}'),
                ('installer', 'test-installer', 'fn main() {}'),
                ('fixtures/walkthrough', 'test-platform-proof', 'compile_error!("proof built");'),
                ('apps/domains/example/fixtures/walkthrough', 'test-domain-proof', 'compile_error!("proof built");'),
            ]:
                package = root / path
                (package / 'src').mkdir(parents=True)
                (package / 'Cargo.toml').write_text(
                    f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n'
                )
                (package / 'src/main.rs').write_text(source + '\n')
            # The CI test phase runs before the pinned Rust toolchain is installed.
            # A rustup shim can exist without a usable toolchain in this directory.
            cargo_version = subprocess.run(['cargo', '--version'], cwd=root, capture_output=True, text=True)
            if cargo_version.returncode:
                self.skipTest(f'Cargo toolchain is unavailable: {cargo_version.stderr.strip()}')
            lock = subprocess.run(['cargo', 'generate-lockfile'], cwd=root, capture_output=True, text=True)
            self.assertEqual(lock.returncode, 0, lock.stderr)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            cargo = bin_dir / 'cargo'
            cargo.write_text('#!/bin/sh\nif [ "$1" = zigbuild ]; then shift; exec "$REAL_CARGO" build "$@"; fi\nexec "$REAL_CARGO" "$@"\n')
            cargo.chmod(0o755)
            env = {**os.environ, 'REAL_CARGO': shutil.which('cargo'), 'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}', 'CARGO_TARGET_DIR': str(root / 'target')}
            subprocess.run([sys.executable, str(SCRIPT), 'x86_64-unknown-linux-gnu'], cwd=root, env=env, check=True, capture_output=True)
            release = root / 'target/x86_64-unknown-linux-gnu/release'
            self.assertTrue((release / 'test-web').is_file())
            self.assertTrue((release / 'test-installer').is_file())
            self.assertFalse((release / 'test-platform-proof').exists())
            self.assertFalse((release / 'test-domain-proof').exists())
            (root / 'installer/src/main.rs').write_text('compile_error!("product broken");\n')
            broken = subprocess.run([sys.executable, str(SCRIPT), 'x86_64-unknown-linux-gnu'], cwd=root, env=env, capture_output=True)
            self.assertNotEqual(broken.returncode, 0)
            self.assertIn(b'product broken', broken.stderr)


if __name__ == '__main__':
    unittest.main()
