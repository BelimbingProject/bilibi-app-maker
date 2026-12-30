#!/usr/bin/env python3
"""Build the composed release while leaving walkthrough fixtures to their own CI."""
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    if len(sys.argv) != 2:
        raise SystemExit('usage: release_build.py <target>')
    metadata = json.loads(subprocess.check_output(
        ['cargo', 'metadata', '--locked', '--no-deps', '--format-version', '1'], text=True
    ))
    workspace = Path(metadata['workspace_root']).resolve()
    members = set(metadata['workspace_members'])
    excluded = []
    for package in metadata['packages']:
        if package['id'] not in members:
            continue
        manifest = Path(package['manifest_path']).resolve()
        try:
            parts = manifest.relative_to(workspace).parts
        except ValueError:
            continue
        if any(parts[i:i + 2] == ('fixtures', 'walkthrough') for i in range(len(parts) - 1)):
            excluded.append(package['name'])
    command = ['cargo', 'zigbuild', '--workspace', '--release', '--target', sys.argv[1], '--locked', '--timings']
    for package in sorted(excluded):
        command.extend(['--exclude', package])
    os.execvp(command[0], command)


if __name__ == '__main__':
    main()
