#!/usr/bin/env python3
"""Package checked bytes in the existing Bilibi upload format."""
import argparse
from datetime import datetime, timezone
import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile

import build_history
import recipe
import native_builder

# The most a file upload on the Software page accepts.
UPLOAD_LIMIT = 64 * 1024 * 1024


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()


def archive(path, files, epoch):
    with path.open('wb') as sink, gzip.GzipFile(fileobj=sink, mode='wb', filename='', mtime=0, compresslevel=9) as zipped:
        with tarfile.open(fileobj=zipped, mode='w', format=tarfile.USTAR_FORMAT) as tar:
            for name, (contents, mode) in sorted(files.items()):
                header = tarfile.TarInfo(name)
                header.size = len(contents)
                header.mode = mode
                header.mtime = epoch
                header.uid = header.gid = 0
                header.uname = header.gname = ''
                tar.addfile(header, io.BytesIO(contents))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--repository', required=True)
    # Wall-clock UTC time of this packaging step. verify-package repeats a package with the same value.
    parser.add_argument('--built-at', help='ISO 8601 UTC time such as 2026-11-29T22:00:00Z (default: now)')
    args = parser.parse_args()
    if args.built_at is None:
        args.built_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    elif not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', args.built_at):
        parser.error('Use --built-at as YYYY-MM-DDTHH:MM:SSZ in UTC')
    if not re.fullmatch(r'(?:app-v\d+\.\d+\.\d+(?:-test)?|nightly-\d{4}-\d{2}-\d{2}(?:-\d{4})?)', args.tag):
        parser.error('Tag must be app-vX.Y.Z, app-vX.Y.Z-test, nightly-YYYY-MM-DD or nightly-YYYY-MM-DD-HHMM')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', args.repository):
        parser.error('Repository must be owner/name')
    with build_history.stage_context(recipe.ROOT, 'package', dist_dir=recipe.ROOT / 'dist',
                                     outcome_phase='package', release_tag=args.tag):
        _package(args)


def _package(args):
    if recipe.run('git', 'status', '--porcelain', cwd=recipe.ROOT, capture=True).strip():
        raise ValueError('Commit the recipe and scripts before packaging')
    recipe.check_sources()
    record = recipe.check_record()
    recipe.run('python3', 'scripts/discover-modules.py', '--check')
    if recipe.digest(recipe.PLATFORM / 'Cargo.lock') != record['cargo_lock_sha256']:
        raise ValueError('The build lock no longer matches the saved build record')
    builder = recipe.read(recipe.ROOT / 'builder.toml')
    toolchain = recipe.read(recipe.ROOT / 'rust-toolchain.toml')
    rust = recipe.run('rustc', '--version', capture=True).strip()
    node = recipe.run('node', '--version', capture=True).strip()
    if rust.split()[1] != toolchain['toolchain']['channel'] or node != 'v' + builder['node']:
        raise ValueError('Compiler or Node differs from rust-toolchain.toml or builder.toml')
    binary_dir = Path(os.environ.get('CARGO_TARGET_DIR', recipe.BUILD / 'target')) / recipe.TARGET / 'release'
    built_toolchain = native_builder.qualified_toolchain(builder, binary_dir)
    binary = binary_dir / 'bilibi-web'
    libraries = native_builder.verify_binaries(builder)
    status = recipe.checked_status(binary)
    commit = recipe.run('git', 'rev-parse', 'HEAD', cwd=recipe.ROOT, capture=True).strip()
    if recipe.run('git', 'rev-list', '-1', args.tag, cwd=recipe.ROOT, capture=True).strip() != commit:
        raise ValueError('The application tag must name the checked-out recipe commit')
    epoch = int(recipe.run('git', 'show', '-s', '--format=%ct', 'HEAD', cwd=recipe.ROOT, capture=True))
    tag_date = recipe.run('git', 'for-each-ref', '--format=%(taggerdate:iso-strict)',
                          f'refs/tags/{args.tag}', cwd=recipe.ROOT, capture=True).strip()
    if not tag_date:
        raise ValueError('The application release tag must be annotated and carry its release date')
    released = datetime.fromisoformat(tag_date).astimezone(timezone.utc).date().isoformat()
    sources, _ = recipe.recipe()
    setup = {'repository': args.repository, 'commit': commit, 'tag': args.tag, 'released': released,
             'sources': sources, 'built_at': args.built_at}
    metadata = {
        'format': 1, 'setup': setup, 'toolchain': toolchain, 'builder': builder,
        'platform': {'version': record['platform_version'], 'commit': record['platform'], 'release': record.get('platform_tag')},
        'domains': [], 'extensions': [], 'status': status,
        'built_for': {'target': recipe.TARGET, 'os': 'linux', 'arch': 'x86_64',
                      'system_library': 'glibc ' + builder['glibc'],
                      'glibc_required': libraries['bilibi-web']['glibc_required']},
        'dynamic_dependencies': libraries['bilibi-web']['dynamic_dependencies'],
        'binaries': libraries,
        'cargo_lock_sha256': record['cargo_lock_sha256'],
    }
    for name, item in sorted(record.get('containers', {}).items()):
        layer, container = name.split('/')
        # reference is the legacy upload preview's commit key. Keep commit too,
        # which is the installer result's existing composition vocabulary.
        metadata[layer].append({'id': container, 'version': item.get('version'),
                                'commit': item['head'], 'reference': item['head']})
    contents = {name: ((recipe.ROOT / 'composition' / name).read_bytes(), 0o644)
                for name in ('manifest.txt', 'Cargo.lock')}
    contents['bilibi-web'] = (binary.read_bytes(), 0o755)
    contents['release.json'] = (json_bytes(metadata), 0o644)
    contents['bundle.json'] = (json_bytes({'format': 1, 'from': f'https://github.com/{args.repository}',
                                          'sha256': recipe.digest(binary), 'setup': setup}), 0o644)
    import hashlib
    sums = ''.join(f'{hashlib.sha256(data).hexdigest()}  {name}\n' for name, (data, _) in sorted(contents.items()))
    contents['SHA256SUMS'] = (sums.encode(), 0o644)
    if sum(len(data) for data, _ in contents.values()) > 1024 * 1024 * 1024:
        raise ValueError('Payload exceeds the existing Bilibi unpack limit of 1 GiB')
    output = recipe.ROOT / 'dist'
    if output.exists() and any(output.iterdir()):
        raise ValueError('dist must be empty; move the previous release aside first')
    output.mkdir(exist_ok=True)
    app_asset = output / f'bilibi-{args.tag}-{recipe.TARGET}.tar.gz'
    archive(app_asset, contents, epoch)
    # A server installs a release from GitHub or the terminal at any size up to
    # the unpack limit above; only the Software page's file upload stops at 64 MiB.
    if app_asset.stat().st_size > UPLOAD_LIMIT:
        print(f'{app_asset.name} is {app_asset.stat().st_size / 1024 / 1024:.0f} MiB, over the 64 MiB a Software page '
              'upload accepts. Servers install it from GitHub (Software -> Releases) or with install-server.sh release.',
              file=sys.stderr)
    installer = output / f'bilibi-installer-{recipe.TARGET}'
    installer.write_bytes((binary_dir / 'bilibi-installer').read_bytes())
    installer.chmod(0o755)
    # Include the scripts install-server.sh sources, and its referenced service,
    # sudoers, Caddy and waiting-page assets, from the exact Platform revision.
    tool_files = {}
    for path in sorted((recipe.PLATFORM / 'scripts').rglob('*')):
        if path.is_file() and not path.is_symlink():
            relative = str(path.relative_to(recipe.PLATFORM))
            # Only tracked server tooling; never local credentials or caches.
            tracked = subprocess.run(['git', 'ls-files', '--error-unmatch', relative], cwd=recipe.PLATFORM,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if tracked.returncode == 0 and (relative == 'scripts/install-server.sh' or
                                           relative == 'scripts/waiting-page.html' or
                                           relative.startswith(('scripts/lib/', 'scripts/server/'))):
                tool_files[relative] = (path.read_bytes(), 0o755 if path.suffix == '.sh' else 0o644)
    archive(output / 'bilibi-server-tools.tar.gz', tool_files, epoch)
    (output / 'recipe.json').write_bytes(json_bytes(metadata))
    (output / 'builder-packages.txt').write_bytes((recipe.BUILD / 'evidence/builder-packages.txt').read_bytes())
    (output / 'publication.json').write_bytes(json_bytes({
        'format': 1, 'setup': setup,
        'run': f'{os.environ.get("GITHUB_SERVER_URL", "https://github.com")}/{args.repository}/actions/runs/{os.environ.get("GITHUB_RUN_ID", "local")}',
        'attempt': os.environ.get('GITHUB_RUN_ATTEMPT'),
        'native_builder': built_toolchain,
    }))
    (output / 'SHA256SUMS').write_text(''.join(f'{recipe.digest(path)}  {path.name}\n' for path in sorted(output.iterdir())))
    print(app_asset)


if __name__ == '__main__':
    main()
