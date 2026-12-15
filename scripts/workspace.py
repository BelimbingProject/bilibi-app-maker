#!/usr/bin/env python3
"""Application workspace commands; component repositories own their local work."""
import argparse
import contextlib
import copy
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid

import app_state
import arch_prerequisites
import build_history
import choose as guide
import github_release
import jobs
import native_builder
import platform_upgrade
import previews
import private_sources
import server_access
import recipe
import publish

ROOT, PLATFORM, BUILD = recipe.ROOT, recipe.PLATFORM, recipe.BUILD
TOOLS = Path(__file__).resolve().parent.parent
RECORD_FILES = ('setup.toml', 'composition/manifest.txt', 'composition/Cargo.lock')
OFFICIAL = re.compile(r'https://github\.com/BelimbingProject/[A-Za-z0-9][A-Za-z0-9_.-]*(?:\.git)?')
MAKER = 'https://github.com/BelimbingProject/bilibi-app-maker.git'
MAKER_GUIDE = 'docs/guides/maker-updates.md'
GITHUB_ORIGIN = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)'
                           r'([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+?)(?:\.git)?/?')


def run(*args, cwd=ROOT, capture=False):
    return recipe.run(*map(str, args), cwd=cwd, capture=capture)


def repositories():
    yield 'platform', PLATFORM
    if PLATFORM.is_dir():
        for layer in ('domains', 'extensions'):
            parent = PLATFORM / 'apps' / layer
            if parent.is_dir():
                for folder in sorted(parent.iterdir()):
                    if folder.is_dir() and folder.name != 'src' and not folder.name.startswith('.'):
                        yield f'apps/{layer}/{folder.name}', folder


def part_name(name):
    return 'Platform' if name == 'platform' else name.rsplit('/', 1)[-1]


def entries(setup):
    return {'platform': setup['platform'], **{
        f'apps/{layer}/{source["id"]}': source
        for layer in ('domains', 'extensions') for source in setup.get(layer, [])}}


def moved_notice():
    _, saved = recipe.recipe()
    saved = dict(saved)
    moved = []
    for name, folder in repositories():
        if folder.exists():
            recipe.checkout(folder)
            head = run('git', 'rev-parse', 'HEAD', cwd=folder, capture=True).strip()
            if name not in saved or head != saved[name]['commit']:
                moved.append(part_name(name))
    if moved:
        verb = 'has' if len(moved) == 1 else 'have'
        print(f'{", ".join(moved)} {verb} new commits since the last build. Run ./bilibi check to choose versions.')


def current_state():
    """This copy as data, read without changing anything; see app_state.state()."""
    state = app_state.state(ROOT, PLATFORM, repositories, lambda: recipe.recipe()[1])
    state['last_good_build'] = build_history.last_good_build(ROOT)
    return state


def unsaved_refusal(names):
    it, verb = ('it', 'is') if len(names) == 1 else ('them', 'are')
    return (f'{", ".join(names)} {verb} added here but not in the saved versions, so a release would leave {it} '
            f'out. Commit and push {it}, then run ./bilibi check to save and test {it} (./bilibi pin saves without '
            f'testing), commit the record and release again. If you do not want {it} in this application, move '
            f'{it} out of sources/ yourself.')


def status():
    _, sources = recipe.recipe()
    saved = dict(sources)
    print(f'Application: {ROOT}')
    print(run('git', 'status', '--short', '--branch', capture=True), end='')
    found = set()
    for name, folder in repositories():
        found.add(name)
        print(f'\n{name}: {folder}')
        if not folder.exists():
            print('Missing; run ./bilibi setup.')
            continue
        recipe.checkout(folder)
        head = run('git', 'rev-parse', 'HEAD', cwd=folder, capture=True).strip()
        print(run('git', 'status', '--short', '--branch', cwd=folder, capture=True), end='')
        print(f'Commit: {head}')
        origin = run('git', 'remote', 'get-url', 'origin', cwd=folder, capture=True).strip()
        entry = saved.get(name)
        if entry is None:
            print('Not in the saved build record. Run ./bilibi check to include it.')
        elif head != entry['commit'] or origin != entry['url']:
            print(f'Saved: {entry["commit"]} from {entry["url"]}. Run ./bilibi check to choose versions.')
        else:
            print('Matches saved source revision (working changes shown above).')
    moved_notice()
    for name in saved.keys() - found:
        print(f'\n{name}: {PLATFORM / name} — missing; run ./bilibi setup.')
    running = app_state.run_state(ROOT, PLATFORM)['state']
    where = app_state.address(ROOT, PLATFORM)['url']
    print(f'\nRun: {running}' + (f' at {where}' if running != 'stopped' else f'; ./bilibi start serves {where}'))
    if last_build := build_history.last_good_build(ROOT):
        print(last_build)


def hooks():
    spec = importlib.util.spec_from_file_location('hooks', TOOLS / 'scripts/install-hooks.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.install(PLATFORM, ['python3', 'scripts/discover-modules.py', '--check'])
    module.install(ROOT, ['python3', 'bilibi', 'check-staged'],
                   replaces=[['python3', 'scripts/workspace.py', 'check-staged']])


def output_paths():
    BUILD.mkdir(parents=True, exist_ok=True)
    target = Path(os.environ.get('CARGO_TARGET_DIR', BUILD / 'target')).resolve()
    if target.is_relative_to(recipe.SOURCES):
        raise ValueError('CARGO_TARGET_DIR must be outside sources/; use build/target for outputs')
    target.mkdir(parents=True, exist_ok=True)
    # A symlink does not match Platform's directory-only /target/ ignore.
    # Keep this machine-local output link ignored without changing component source.
    exclude = Path(run('git', 'rev-parse', '--git-path', 'info/exclude', cwd=PLATFORM, capture=True).strip())
    if not exclude.is_absolute():
        exclude = PLATFORM / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ''
    if '/target' not in existing.splitlines():
        with exclude.open('a') as stream:
            stream.write('\n# Bilibi workspace output link\n/target\n')
    # Older supported Platform launchers address target/debug directly. This is
    # an output link only: no editable source repository is mounted by symlink.
    link = PLATFORM / 'target'
    if link.is_symlink() and link.resolve() == target:
        pass
    elif link.exists() or link.is_symlink():
        raise ValueError(f'{link}: existing output path left unchanged. Move it to {target} deliberately, then remove the old path and rerun ./bilibi setup.')
    else:
        link.symlink_to(target, target_is_directory=True)
    os.environ['CARGO_TARGET_DIR'] = str(target)


def setup():
    for tool in ('git', 'bash'):
        if not shutil.which(tool):
            raise ValueError(f'Install {tool}, then rerun ./bilibi setup.')
    recipe.materialize()
    hooks()
    output_paths()
    # Keep selected tools in this process: Platform setup and start inherit PATH.
    os.environ['PATH'] = str(Path.home() / '.cargo/bin') + os.pathsep + os.environ['PATH']
    config = native_builder.read(ROOT / 'builder.toml')
    if arch_prerequisites.is_arch():
        native_builder.prepare(config, development=True)
    else:
        # Platform setup supplies the remaining prerequisites on Ubuntu/Debian.
        native_builder.select_node(config, BUILD / 'native-tools', development=True)
    os.environ['BILIBI_FRONT_DOOR'] = '1'
    run('bash', TOOLS / 'scripts/dev-setup.sh', PLATFORM)
    run('bash', TOOLS / 'scripts/builder.sh', '--development', '--setup')
    print('Setup complete. Local sources and runtime data are preserved. Run ./bilibi start.')


def git_step(folder, *args):
    return shlex.join(['git', '-C', str(folder), *args])


def update_clean(folder, generated=None, command='update'):
    """Only byte-for-byte known generated output may be replaced by update."""
    recipe.checkout(folder)
    changes = run('git', 'status', '--porcelain=v1', '-z', '--untracked-files=all', cwd=folder, capture=True)
    allowed = []
    for entry in changes.split('\0'):
        if not entry:
            continue
        path = entry[3:]
        if (entry[:2] == ' M' and generated and path in generated
                and not (folder / path).is_symlink()
                and (folder / path).is_file()
                and (folder / path).read_bytes() == generated[path]
                and not run('git', 'diff', '--summary', '--', path, cwd=folder, capture=True)):
            allowed.append(path)
            continue
        raise ValueError(f'{folder}: uncommitted work ({path}); inspect with '
                         f'{git_step(folder, "status", "--short")}, then commit or stash it yourself and rerun ./bilibi {command}')
    return allowed


def generated_output(command="update"):
    if not PLATFORM.exists():
        return {}
    discovery = recipe.discovery_module()
    try:
        result = {str(path.relative_to(PLATFORM)): text.encode()
                  for path, text in discovery.outputs(PLATFORM, discovery.discovered(PLATFORM)).items()}
    except Exception as error:
        raise ValueError(f'{PLATFORM}: cannot verify generated composition ({error}); run '
                         f'{git_step(PLATFORM, "status", "--short")} and python3 '
                         f'{shlex.quote(str(PLATFORM / "scripts/discover-modules.py"))} --check; '
                         f'resolve the reported source mismatch, then rerun ./bilibi {command}') from error
    # Accept the saved application lock or an intact previously restored build record.
    lock = PLATFORM / 'Cargo.lock'
    for saved in (ROOT / 'composition', PLATFORM / '.local/composition'):
        try:
            if (recipe.digest(saved / 'Cargo.lock') == recipe.read(saved / 'manifest.txt')['cargo_lock_sha256']
                    and lock.read_bytes() == (saved / 'Cargo.lock').read_bytes()):
                result['Cargo.lock'] = lock.read_bytes()
        except (OSError, ValueError, KeyError):
            pass
    return result


def origin_serves(url, commit):
    """A commit held only by a tag or pull request ref is published; an empty scratch repository cannot have it locally."""
    with tempfile.TemporaryDirectory(prefix='bilibi-served-') as scratch:
        run('git', 'init', '--quiet', scratch, cwd=ROOT)
        return subprocess.run(['git', 'fetch', '--quiet', '--depth=1', url, commit], cwd=scratch,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode == 0


def update():
    """Fast-forward the application, then restore its saved source composition."""
    update_clean(ROOT)
    branch = run('git', 'branch', '--show-current', capture=True).strip()
    if not branch:
        raise ValueError(f'{ROOT}: detached HEAD; run {git_step(ROOT, "switch", "<application-branch>")} and rerun ./bilibi update')
    remote = subprocess.run(['git', 'config', '--get', f'branch.{branch}.remote'], cwd=ROOT,
                            text=True, stdout=subprocess.PIPE, check=False).stdout.strip()
    if remote in ('', '.'):
        raise ValueError(f'{ROOT}: no remote upstream; run {git_step(ROOT, "push", "--set-upstream", "origin", branch)} and rerun ./bilibi update')
    try:
        run('git', 'fetch', '--no-tags', remote)
        upstream = run('git', 'rev-parse', '--symbolic-full-name', '@{upstream}', capture=True).strip()
        target = run('git', 'rev-parse', upstream, capture=True).strip()
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{ROOT}: cannot fetch the application upstream; run {git_step(ROOT, "fetch", remote)}, '
                         'check the branch upstream with git branch -vv, then rerun ./bilibi update') from error
    ahead = run('git', 'rev-list', f'{upstream}..HEAD', capture=True).strip()
    if ahead:
        raise ValueError(f'{ROOT}: commits are not in {upstream}; inspect with {git_step(ROOT, "log", "--oneline", f"{upstream}..HEAD")}, '
                         f'then publish with {git_step(ROOT, "push")} (reconcile any divergence yourself) and rerun ./bilibi update')
    # Read the incoming recipe without changing the application checkout first.
    try:
        with tempfile.TemporaryDirectory(prefix='bilibi-update-') as temp:
            candidate = Path(temp)
            (candidate / 'composition').mkdir()
            for name in ('setup.toml', 'composition/manifest.txt', 'composition/Cargo.lock'):
                data = subprocess.check_output(['git', 'show', f'{target}:{name}'], cwd=ROOT)
                (candidate / name).write_bytes(data)
            _, sources = recipe.recipe(candidate)
            recipe.check_record(candidate)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise ValueError(f'{ROOT}/setup.toml and composition/: incoming saved composition is invalid ({error}); '
                         f'inspect with {git_step(ROOT, "show", target + ":setup.toml")}, '
                         'ask the application maintainer to publish a consistent recipe, manifest and lock, then retry') from error
    saved = dict(sources)
    mounted = list(repositories())
    for _, folder in mounted:
        if folder.is_symlink() or folder.resolve() != folder or (folder.exists() and not folder.is_dir()):
            raise ValueError(f'{folder}: conflicting source path; move it aside deliberately and rerun ./bilibi update')
        if folder.exists():
            recipe.checkout(folder)
    for name, folder in mounted:
        if folder.exists():
            if name != 'platform':
                update_clean(folder)
            else:
                # Reject edits to discovery itself before importing it. The
                # generated bytes provisionally allowed here are verified below.
                pending = {path: (folder / path).read_bytes() for path in recipe.GENERATED
                           if (folder / path).is_file() and not (folder / path).is_symlink()}
                update_clean(folder, pending)
    generated = generated_output()
    replacements = []
    for name, folder in mounted:
        if not folder.exists() and not folder.is_symlink():
            continue
        allowed = update_clean(folder, generated if name == 'platform' else None)
        if name not in saved:
            raise ValueError(f'{folder}: not in the incoming setup.toml; move this clone outside sources/ yourself, '
                             'or run ./bilibi check and release the application record before retrying')
        source = saved[name]
        origin = subprocess.run(['git', 'remote', 'get-url', 'origin'], cwd=folder,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False).stdout.strip()
        if origin != source['url']:
            action = 'set-url' if origin else 'add'
            raise ValueError(f'{folder}: origin differs from setup.toml; inspect with {git_step(folder, "remote", "-v")}; '
                             f'if the saved URL is correct, run {git_step(folder, "remote", action, "origin", source["url"])} and retry')
        replacements.append((folder, source, allowed))
    # Fetch only after every existing repository has passed the edit checks.
    for folder, source, _ in replacements:
        try:
            run('git', 'fetch', '--prune', '--tags', 'origin', cwd=folder)
            unpublished = run('git', 'rev-list', 'HEAD', '--not', '--remotes=origin', cwd=folder, capture=True).strip()
            if unpublished and not origin_serves(source['url'], run('git', 'rev-parse', 'HEAD', cwd=folder, capture=True).strip()):
                raise ValueError(f'{folder}: unpushed commits; inspect with {git_step(folder, "log", "--oneline", "HEAD", "--not", "--remotes=origin")}, '
                                 f'then publish with {git_step(folder, "push", "origin", "HEAD:<branch>")} and rerun ./bilibi update')
            run('git', 'fetch', 'origin', source['commit'], cwd=folder)
        except subprocess.CalledProcessError as error:
            raise ValueError(f'{folder}: cannot obtain saved commit {source["commit"]}; run '
                             f'{git_step(folder, "fetch", "origin", source["commit"])}; verify setup.toml with its owner, then retry') from error
    head = run('git', 'rev-parse', 'HEAD', capture=True).strip()
    if head != target:
        run('git', '-c', 'core.hooksPath=/dev/null', 'merge', '--ff-only', '--no-autostash', target)
        # Re-read the application recipe after pulling. Adopted workspaces keep
        # the maker tooling the bootstrap installed for this update through this handoff.
        os.execv(sys.executable, [sys.executable, str(TOOLS / 'scripts/workspace.py'), 'update'])
    for folder, source, allowed in replacements:
        # These bytes were proven to be generated, and the index was clean.
        for path in allowed:
            (folder / path).write_bytes(subprocess.check_output(['git', 'show', f'HEAD:{path}'], cwd=folder))
        if run('git', 'rev-parse', 'HEAD', cwd=folder, capture=True).strip() != source['commit']:
            run('git', '-c', 'core.hooksPath=/dev/null', 'checkout', '--detach', source['commit'], cwd=folder)
    recipe.materialize()
    recipe.restore()
    print('Updated application and restored saved source commits and composition. Run ./bilibi check to choose new versions.')


def remote_url(name):
    return subprocess.run(['git', 'remote', 'get-url', name], cwd=ROOT, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=False).stdout.strip()


def application_repository(command):
    """The owner/name of this application's own repository on GitHub, from origin."""
    origin = GITHUB_ORIGIN.fullmatch(remote_url('origin'))
    if not origin or origin[1].lower() == 'belimbingproject/bilibi-app-maker':
        raise ValueError(f'{ROOT}: origin must be your own application repository on GitHub; see "Start here" in '
                         f'README.md to connect it, then rerun ./bilibi {command}')
    return origin[1]


def connect_private_sources():
    if ci_build():
        raise ValueError('./bilibi connect-private-sources runs on your computer: it opens GitHub in your browser.')
    private_sources.connect(application_repository('connect-private-sources'))


def connect_servers(given):
    if ci_build():
        raise ValueError('./bilibi connect-servers runs on your computer: it opens GitHub in your browser.')
    server_access.connect(application_repository('connect-servers'), given)


def pin(moved, command='upgrade'):
    """The three record files for moved versions, prepared in a candidate as ./bilibi check does, without a build.

    The candidate uses the tooling that is running now: the reviewed default branch, or the
    maker.lock tooling. Nothing just fetched from the maker is run."""
    BUILD.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=BUILD.name + '-upgrade-', dir=BUILD.parent) as temp:
        candidate = Path(temp)
        copy_build_files(candidate)
        (candidate / 'setup.toml').write_text(serialize({'domains': [], 'extensions': [], **moved}))
        env = candidate_environment()
        env['BILIBI_BUILD_DIR'] = str(BUILD)
        try:
            subprocess.run(['python3', str(candidate / 'scripts/recipe.py'), 'materialize'], env=env, check=True)
            subprocess.run(['bash', str(candidate / 'scripts/builder.sh'), '--development', 'python3',
                            'scripts/recipe.py', 'record-candidate'], env=env, check=True)
            recipe.check_record(candidate)
        except (ValueError, subprocess.CalledProcessError) as error:
            what = 'the new Platform versions' if command == 'upgrade' else 'these versions'
            raise ValueError(f'{ROOT}: cannot pin {what} ({error}); nothing was changed. Fix the '
                             f'cause shown above, then rerun ./bilibi {command}') from error
        return {name: (candidate / name).read_bytes() for name in RECORD_FILES}


def upgrade_request(repository, default, branch, published):
    """What the upgrade brings, where to compare it, and how to merge: all an owner needs to review."""
    sections, titles = [], []
    merges = run('git', 'rev-list', '--merges', '--parents', f'{published}..HEAD', capture=True).split()
    if merges:
        # The newest merge on the branch is the maker's tip; its first parent is this application.
        tip = merges[2]
        fork = run('git', 'merge-base', published, tip, capture=True).strip()
        commits = run('git', 'log', '--oneline', f'{published}..{tip}', capture=True).splitlines()
        listed = commits[:200] + ([f'... and {len(commits) - 200} more'] if len(commits) > 200 else [])
        # A code block: "#12" and "@name" in maker subjects must not link into this repository.
        sections.append('Merges the maker\'s improvements into this application.\n\n'
                        '**Merge this pull request with a merge commit, not a squash.** A squash drops the link to the '
                        'maker, and the next upgrade would bring the same changes in again.\n\n'
                        f'Maker commits ({len(commits)}):\n\n```\n' + '\n'.join(listed) + '\n```\n\n'
                        f'Compare in the maker: {MAKER.removesuffix(".git")}/compare/{fork}...{tip}\n')
        titles.append(f'Merge maker updates ({tip[:7]})')
    old, _ = recipe.validate_recipe(tomllib.loads(run('git', 'show', f'{published}:setup.toml', capture=True)))
    new, _ = recipe.recipe()
    if old['platform'] != new['platform']:
        with tempfile.TemporaryDirectory(prefix='bilibi-platform-') as folder:
            text = platform_upgrade.report(old, new, platform_upgrade.Objects(folder))
        sections.append(text)
        crossed = re.findall(r'^### Platform (v\S+)$', text, re.M)
        titles.append(f'move the Platform to {crossed[-1]}' if crossed else 'move the Platform')
    if not titles:
        raise ValueError(f'{ROOT}: branch {branch} brings nothing new; run {git_step(ROOT, "switch", default)} '
                         'and rerun ./bilibi upgrade')
    title = ' and '.join(titles)
    title = title[0].upper() + title[1:]
    merge_note = ', and merge it with a merge commit, not a squash' if merges else ''
    by_hand = f'open https://github.com/{repository}/compare/{default}...{branch}?expand=1 yourself{merge_note}'
    try:
        run('git', 'push', '--set-upstream', 'origin', branch)
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{ROOT}: the upgrade is ready on branch {branch}, but the push to origin failed; fix the '
                         f'cause shown above, then rerun ./bilibi upgrade from this branch') from error
    opened = subprocess.run(['gh', 'pr', 'create', '--repo', repository, '--base', default, '--head', branch,
                             '--title', title, '--body', '\n'.join(sections)], cwd=ROOT, check=False).returncode == 0
    run('git', 'switch', default)
    if not opened:
        raise ValueError(f'{ROOT}: branch {branch} is pushed, but the pull request was not opened; {by_hand}')
    print(f'Opened one pull request: {title}. Review it, then merge it{merge_note.removeprefix(", and merge it")}. '
          'After it merges, run ./bilibi update.')


def upgrade_platform():
    """The moved setup and the record files to commit, or None when the Platform stays."""
    saved, _ = recipe.recipe()
    with tempfile.TemporaryDirectory(prefix='bilibi-platform-') as folder:
        objects = platform_upgrade.Objects(folder)
        moved, lines, release = platform_upgrade.plan(saved, objects)
        if moved is None:
            print(lines[0])
            return None
        # The terminal shows every note in full; the pull request links any that are too long for GitHub.
        print(platform_upgrade.report(saved, moved, objects, lines, limit=None), flush=True)
    return moved, pin(moved), release


def upgrade():
    """Merge the maker's reviewed-by-pull-request updates and move the Platform; never run what was just fetched."""
    adopted = (ROOT / 'maker.lock').exists()
    update_clean(ROOT, command='upgrade')
    if not adopted and remote_url('upstream') != MAKER:
        action = 'set-url' if remote_url('upstream') else 'add'
        raise ValueError(f'{ROOT}: the upstream remote must be exactly {MAKER}; inspect with '
                         f'{git_step(ROOT, "remote", "-v")}, then run {git_step(ROOT, "remote", action, "upstream", MAKER)} '
                         'and rerun ./bilibi upgrade')
    repository = application_repository('upgrade')
    if not shutil.which('gh'):
        raise ValueError('Install the GitHub CLI (gh) and sign in with gh auth login, then rerun ./bilibi upgrade.')
    try:
        listing = run('git', 'ls-remote', '--symref', 'origin', 'HEAD', capture=True).splitlines()
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{ROOT}: cannot reach origin; check with {git_step(ROOT, "ls-remote", "origin")}, '
                         'then rerun ./bilibi upgrade') from error
    default = next((line.split()[1].removeprefix('refs/heads/') for line in listing if line.startswith('ref: ')), None)
    published = next((line.split()[0] for line in listing if not line.startswith('ref: ')), None)
    if not default or not published:
        raise ValueError(f'{ROOT}: origin has no default branch yet; push your application first '
                         '(see "Start here" in README.md), then rerun ./bilibi upgrade')
    branch = run('git', 'branch', '--show-current', capture=True).strip()
    head = run('git', 'rev-parse', 'HEAD', capture=True).strip()
    if (branch.startswith(('maker-upgrade-', 'platform-upgrade-')) and head != published
            and subprocess.run(['git', 'merge-base', '--is-ancestor', published, 'HEAD'], cwd=ROOT, check=False).returncode == 0):
        # A merge that stopped on a conflict was finished by hand, or a push failed; only publishing remains.
        return upgrade_request(repository, default, branch, published)
    if branch != default or head != published:
        raise ValueError(f'{ROOT}: upgrade starts from an up-to-date {default} branch; run '
                         f'{git_step(ROOT, "switch", default)} and ./bilibi update, push any commits of your own, '
                         'then rerun ./bilibi upgrade')
    tip = None
    if adopted:
        print('Maker: this application takes maker updates in maker.lock with ./bilibi update, so upgrade merges no maker files.')
    else:
        try:
            run('git', 'fetch', '--no-tags', 'upstream', '+refs/heads/main:refs/remotes/upstream/main')
        except subprocess.CalledProcessError as error:
            raise ValueError(f'{ROOT}: cannot fetch the maker; check with {git_step(ROOT, "ls-remote", "upstream")}, '
                             'then rerun ./bilibi upgrade') from error
        tip = run('git', 'rev-parse', 'upstream/main', capture=True).strip()
        if subprocess.run(['git', 'merge-base', '--is-ancestor', tip, 'HEAD'], cwd=ROOT, check=False).returncode == 0:
            print('Already up to date with the maker.')
            tip = None
        elif subprocess.run(['git', 'merge-base', 'HEAD', tip], cwd=ROOT, stdout=subprocess.DEVNULL, check=False).returncode:
            raise ValueError(f'{ROOT}: this history is not linked to the maker, so its updates cannot merge; '
                             f'follow "If your history is not linked to the maker yet" in {MAKER_GUIDE} once, '
                             'then rerun ./bilibi upgrade')
    # Pin before anything changes here: a Platform problem stops the upgrade with nothing to undo.
    platform = upgrade_platform()
    if tip is None and platform is None:
        print('Nothing was changed.')
        return
    branch = f'maker-upgrade-{tip[:7]}' if tip else f'platform-upgrade-{platform[2]}'
    if subprocess.run(['git', 'show-ref', '--verify', '--quiet', f'refs/heads/{branch}'], cwd=ROOT, check=False).returncode == 0:
        raise ValueError(f'{ROOT}: branch {branch} already exists from an earlier upgrade; continue it with '
                         f'{git_step(ROOT, "switch", branch)} and ./bilibi upgrade, or remove it with '
                         f'{git_step(ROOT, "branch", "-D", branch)} and rerun ./bilibi upgrade')
    run('git', 'switch', '--create', branch)
    if platform:
        for name, data in platform[1].items():
            (ROOT / name).write_bytes(data)
        run('git', 'add', '--', *RECORD_FILES)
        run('git', '-c', 'core.hooksPath=/dev/null', 'commit', '--quiet', '-m', f'Move the Platform to {platform[2]}')
    if tip:
        # The merged scripts are not run here: they first reach a machine through the reviewed pull request.
        merged = subprocess.run(['git', 'merge', '--no-ff', '--no-edit', '-m', f'Merge maker updates ({tip[:7]})', tip],
                                cwd=ROOT, check=False).returncode == 0
        if not merged:
            conflicts = [path for path in run('git', 'diff', '--name-only', '--diff-filter=U', '-z', capture=True).split('\0') if path]
            abort = (f'{git_step(ROOT, "merge", "--abort")}, {git_step(ROOT, "switch", default)} and '
                     f'{git_step(ROOT, "branch", "-D", branch)}')
            if not conflicts:
                raise ValueError(f'{ROOT}: the merge did not finish, for the reason shown above; to go back, run {abort}')
            record = [path for path in conflicts if path in RECORD_FILES]
            raise ValueError(
                f'{ROOT}: the maker and your application changed the same lines. The merge is paused on branch {branch}; '
                'nothing was pushed.\nConflicted files:\n' + ''.join(f'  {path}\n' for path in conflicts)
                + (f'{", ".join(record)}: your application\'s own saved versions; keep yours with '
                   f'{git_step(ROOT, "checkout", "--ours", "--", *record)}.\n' if record else '')
                + 'To finish: edit each file to keep what you need from both sides, then run '
                f'{git_step(ROOT, "add", "--all")}, {git_step(ROOT, "commit", "--no-edit")} and ./bilibi upgrade again '
                'to push and open the pull request.\n'
                f'To give up and go back: {abort}.')
    upgrade_request(repository, default, branch, published)


REPOSITORY_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+')


def is_maker(url):
    match = GITHUB_ORIGIN.fullmatch(url)
    return bool(match) and match[1].lower() == 'belimbingproject/bilibi-app-maker'


def own_step(*args):
    print(f'  $ {shlex.join(args)}', flush=True)
    run(*args)


def own(repository):
    """Turn a clone of the maker into the owner's own repository, linked to the maker for updates."""
    if not REPOSITORY_NAME.fullmatch(repository) or repository.endswith('.git'):
        raise ValueError(f'{repository}: give your repository as <owner>/<name>, such as your-company/my-bilibi')
    if is_maker(f'https://github.com/{repository}'):
        raise ValueError(f'{repository} is the maker itself; give a repository of your own, such as your-company/my-bilibi')
    url = f'https://github.com/{repository}.git'
    origin, upstream = remote_url('origin'), remote_url('upstream')
    target = GITHUB_ORIGIN.fullmatch(origin)
    # A rerun after a failed step finds origin already connected and finishes the rest.
    connected = bool(target) and target[1].lower() == repository.lower() and is_maker(upstream)
    if not connected and not (is_maker(origin) and not upstream):
        if origin and not is_maker(origin):
            raise ValueError(f'{ROOT}: origin is already {origin}, not the maker, so this copy is already connected to a '
                             f'repository; nothing was changed. Inspect with {git_step(ROOT, "remote", "-v")}. To move it to '
                             f'{repository} instead, run {git_step(ROOT, "remote", "set-url", "origin", url)}, '
                             f'gh repo set-default {repository} and {git_step(ROOT, "push", "-u", "origin", "main")}')
        raise ValueError(f'{ROOT}: own starts from a fresh clone, where origin is the maker and there is no upstream '
                         f'remote; nothing was changed. Inspect with {git_step(ROOT, "remote", "-v")}, and see '
                         '"Start here" in README.md to connect your repository by hand')
    if subprocess.run(['git', 'rev-parse', '--verify', '--quiet', 'refs/heads/main'], cwd=ROOT,
                      stdout=subprocess.DEVNULL, check=False).returncode:
        raise ValueError(f'{ROOT}: there is no main branch to push; nothing was changed. Run '
                         f'{git_step(ROOT, "switch", "main")} and rerun ./bilibi own {repository}')
    if not shutil.which('gh'):
        raise ValueError(f'Install the GitHub CLI (gh) and sign in with gh auth login, then rerun ./bilibi own {repository}.')
    found = subprocess.run(['gh', 'repo', 'view', repository, '--json', 'isEmpty,visibility'], cwd=ROOT,
                           text=True, capture_output=True, check=False)
    if found.returncode and 'Could not resolve to a Repository' not in found.stderr:
        raise ValueError(f'gh could not look up {repository}: {found.stderr.strip()}\nNothing was changed. '
                         f'Check that gh is signed in with gh auth status, then rerun ./bilibi own {repository}.')
    details = None if found.returncode else json.loads(found.stdout)
    if details and not details['isEmpty'] and not connected:
        raise ValueError(f'{repository} already has commits on GitHub, and own only fills an empty repository, so '
                         'nothing there is overwritten; nothing was changed. Choose a new name, such as '
                         f'{repository}-app, and rerun ./bilibi own')

    print(f'Step 1 of 3: your repository {repository} on GitHub')
    if details is None:
        own_step('gh', 'repo', 'create', repository, '--private')
    else:
        print(f'  {repository} already exists ({details["visibility"].lower()}, '
              f'{"empty" if details["isEmpty"] else "has commits"}), so own uses it.')
    print('Step 2 of 3: point origin at your repository and keep the maker as upstream')
    if connected:
        print(f'  origin is already {origin}, and upstream is the maker.')
    else:
        own_step('git', 'remote', 'rename', 'origin', 'upstream')
        if remote_url('upstream') != MAKER:
            # ./bilibi upgrade and update accept only this exact maker address.
            own_step('git', 'remote', 'set-url', 'upstream', MAKER)
        own_step('git', 'remote', 'add', 'origin', url)
    # Without a default, gh would open later pull requests against the maker.
    own_step('gh', 'repo', 'set-default', repository)
    print('Step 3 of 3: push main to your repository')
    own_step('git', 'push', '--set-upstream', 'origin', 'main')
    print(f'This copy is now yours. origin is {url}, where you push; upstream is the maker, where later '
          'improvements come from. Next, run ./bilibi setup to take maker updates with ./bilibi update; '
          'see "Start here" in README.md.')


def catalogue():
    if not (PLATFORM / 'catalogue.json').is_file():
        raise ValueError(f'{PLATFORM}/catalogue.json is missing; this Platform has no catalogue. Use ./bilibi add with the command the Software page shows.')
    return json.loads((PLATFORM / 'catalogue.json').read_text())


def choose(then_start=True):
    """List the catalogue, add what the person confirms, then start with it."""
    recipe.materialize()
    hooks()
    added = guide.guided(catalogue(), {name for name, _ in repositories()}, add)
    if added and then_start:
        start()
    return added


def first_start():
    """The first start of a new application, at a terminal: offer the list once."""
    marker = ROOT / '.local/guided-start'
    saved, _ = recipe.recipe()
    if marker.exists() or saved.get('domains') or saved.get('extensions'):
        return
    recipe.materialize()
    if any(name != 'platform' for name, _ in repositories()) or not (PLATFORM / 'catalogue.json').is_file():
        return
    if not guide.interactive():
        print('Add business features with ./bilibi add <id>; ./bilibi choose lists them.', flush=True)
        return
    marker.parent.mkdir(exist_ok=True)
    marker.write_text('The first ./bilibi start offered the Domain and Extension list. Run ./bilibi choose to see it again.\n')
    choose(then_start=False)


def start_background():
    """Start this copy as a background job, or report the run it already has."""
    plan = previews.preview(sys.modules[__name__], 'start')
    if plan.get('nothing'):
        print(plan['nothing'])
        return None
    if plan.get('blocked'):
        raise ValueError(plan['blocked'])
    job = jobs.launch(ROOT, ['start'], kind='run')
    print(f'Starting in the background as job {job["id"]}; it will serve {plan["target"]["address"]}. '
          './bilibi status shows when it is ready, ./bilibi logs shows its output, and ./bilibi stop stops it.')
    return job


def stop(yes=False):
    """Stop this copy's own run, and nothing else: one recorded process, never a name."""
    plan = previews.preview(sys.modules[__name__], 'stop')
    if plan.get('nothing'):
        print(plan['nothing'])
        return
    if plan.get('blocked'):
        raise ValueError(plan['blocked'] + ' Nothing was stopped.')
    confirm(plan, yes)
    run = app_state.read_json(ROOT / '.local/run.json')
    if not app_state.alive(run):
        print('This copy stopped by itself in the meantime.')
        return
    os.kill(run['pid'], signal.SIGTERM)
    deadline = time.monotonic() + 60
    while app_state.alive(run) and time.monotonic() < deadline:
        time.sleep(0.2)
    if app_state.alive(run):
        raise ValueError(f'Process {run["pid"]} was asked to stop but is still shutting down after a minute. Nothing '
                         'was forced; run ./bilibi status to see whether it has stopped.')
    print('Stopped this copy. Its database, keys, uploaded files and sources are kept; ./bilibi start runs it again.')


def confirm(plan, yes):
    """Show the preview and ask at the terminal; --yes is the answer where there is no terminal."""
    print(previews.render(plan), flush=True)
    if yes:
        return
    if not sys.stdin.isatty():
        raise ValueError(f'There is no keyboard to confirm this. Run ./bilibi {" ".join(plan["command"])} to go ahead.')
    try:
        answer = input('Go ahead? (y/n) ').strip().lower()
    except EOFError:
        answer = ''
    if answer not in ('y', 'yes'):
        raise ValueError('Stopped; nothing was changed.')


def start():
    app_state.record_run(ROOT)
    first_start()
    setup()
    status()
    print('\nStarting local sources with the development seed. Run ./bilibi check before a release to choose new commits.', flush=True)
    # A development run must not compile a stale release record as its identity.
    # Keep the old machine-local record for inspection rather than deleting it.
    record = PLATFORM / '.local/composition'
    if (record / 'manifest.txt').exists():
        backup = PLATFORM / '.local' / ('composition-before-development-' + uuid.uuid4().hex)
        record.rename(backup)
    os.chdir(PLATFORM)
    os.environ.setdefault('BILIBI_APPLICATION_ROOT', str(ROOT))
    os.execvp('bash', ['bash', '-c', 'if [[ -f $HOME/.cargo/env ]]; then source "$HOME/.cargo/env"; fi; exec bash scripts/start-app.sh'])


def add_explicit(component, kind, source, commit):
    """Keep Software's explicit-source contract in step with Platform add."""
    if component in {'base', 'core', 'web', 'src'}:
        raise ValueError('use a component ID from catalogue.json, for example: ./bilibi add finance')
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('--commit must be a full 40-character lowercase commit ID')
    official = bool(OFFICIAL.fullmatch(source))
    if not official and previews.source_problem(source):
        raise ValueError(previews.source_problem(source))
    recipe.materialize()
    hooks()
    folder = PLATFORM / 'apps' / kind / component
    if folder.exists() or folder.is_symlink():
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f'{folder} is occupied; move it aside deliberately before adding {component}')
        if Path(run('git', 'rev-parse', '--show-toplevel', cwd=folder, capture=True).strip()).resolve() != folder.resolve():
            raise ValueError(f'{folder} is not its own Git checkout; move it aside deliberately')
        actual = run('git', 'remote', 'get-url', 'origin', cwd=folder, capture=True).strip().removesuffix('.git')
        if actual != source.removesuffix('.git'):
            raise ValueError(f'{folder} has a different origin; inspect it with git -C {folder} remote -v '
                             'and reconcile it deliberately; no files or remotes were changed')
        if run('git', 'rev-parse', 'HEAD', cwd=folder, capture=True).strip() != commit:
            raise ValueError(f'{folder} is not at commit {commit}. Commit or stash its work, then run: '
                             f'git -C {folder} fetch origin && git -C {folder} checkout --detach {commit}; '
                             'nothing was changed')
        print(f'Keeping existing checkout, branch and edits: {folder}', flush=True)
    else:
        try:
            run('git', 'clone', '--', source.removesuffix('.git') + '.git', folder)
        except subprocess.CalledProcessError:
            raise ValueError(f'Cannot clone {source} with your existing Git sign-in; see the Git message above. Nothing '
                             f'was added. Check that you can read it with git ls-remote {source}; for GitHub, sign in '
                             'with gh auth login and gh auth setup-git, then retry') from None
        try:
            run('git', 'checkout', '--detach', commit, cwd=folder)
        except subprocess.CalledProcessError:
            raise ValueError(f'{source} has no commit {commit}; the new clone was kept at {folder}. '
                             f'Check the commit in Software, then remove that clone (rm -rf {folder}) and retry') from None
    descriptor = tomllib.loads((folder / 'bilibi.container.toml').read_text())
    if descriptor.get('id') != component or descriptor.get('layer') != {'domains': 'domain', 'extensions': 'extension'}[kind]:
        raise ValueError(f'{folder}/bilibi.container.toml does not match the requested component; '
                         'checkout retained for inspection')
    print(f'Added {component} at {folder}. Run ./bilibi start. Commit and push component edits before ./bilibi check.')
    if not official:
        print(f'{component} is a private source: it is mounted, but not saved for release yet. Run ./bilibi pin to save '
              f'it in setup.toml. {previews.PRIVATE_NOTE}')


def add(component, kind=None, source=None, commit=None):
    if not re.fullmatch(r'[a-z][a-z0-9]*(?:_[a-z0-9]+)*', component):
        if kind is not None:
            raise ValueError('use a component ID from catalogue.json, for example: ./bilibi add finance')
        raise ValueError('Use a component ID such as finance or supply_chain.')
    if kind is not None:
        return add_explicit(component, kind, source, commit)
    # Obtain missing sources and install the guard even before the first start.
    recipe.materialize()
    hooks()
    listed = catalogue()
    matches = [(layer, facts) for layer in ('domains', 'extensions')
               if (facts := listed.get(layer, {}).get(component)) is not None]
    if len(matches) != 1:
        raise ValueError(f'{component}: choose an unambiguous official Domain or Extension from the Software page')
    layer, facts = matches[0]
    url = facts['repository'].removesuffix('.git') + '.git'
    if not re.fullmatch(r'https://github\.com/BelimbingProject/[A-Za-z0-9_.-]+\.git', url):
        raise ValueError(f'{component}: the catalogue entry is not an official BelimbingProject repository')
    folder = PLATFORM / 'apps' / layer / component
    if folder.exists() or folder.is_symlink():
        raise ValueError(f'{folder}: already exists; local work left unchanged. Run ./bilibi status.')
    # Select the remote's default branch; build can later record this commit.
    listing = run('git', 'ls-remote', url, 'HEAD', capture=True).split()
    if not listing:
        raise ValueError(f'{component}: remote has no HEAD')
    recipe.clone({'url': url, 'commit': listing[0]}, folder)
    print(f'Added {component} at {folder}. Run ./bilibi start. Commit and push component edits before ./bilibi check.')


def selected_recipe():
    setup, _ = recipe.recipe()
    selected = {'format': 1, 'targets': setup['targets'], 'domains': [], 'extensions': []}
    pending = []
    mounted = list(repositories())
    missing = set(entries(setup)) - {name for name, _ in mounted}
    if missing:
        raise ValueError(f'{part_name(sorted(missing)[0])} is missing. Run ./bilibi setup.')
    for name, folder in mounted:
        if not folder.exists():
            raise ValueError(f'{part_name(name)} is missing. Run ./bilibi setup.')
        recipe.checkout(folder)
        changes = run('git', 'status', '--porcelain', '--untracked-files=all', cwd=folder, capture=True)
        for line in changes.splitlines():
            if name != 'platform' or line[3:] not in recipe.GENERATED or line[:2] != ' M':
                raise ValueError(f"{part_name(name)} has changes that aren't committed. Commit and push them first. ({folder}: {line})")
            pending.append(line[3:])
        source = {'url': run('git', 'remote', 'get-url', 'origin', cwd=folder, capture=True).strip(),
                  'commit': run('git', 'rev-parse', 'HEAD', cwd=folder, capture=True).strip()}
        if name == 'platform':
            selected['platform'] = source
        else:
            _, layer, identity = name.split('/')
            selected[layer].append({'id': identity, **source})
    if pending:
        generated = generated_output('check')
        if any(path not in generated or (PLATFORM / path).read_bytes() != generated[path]
               or (PLATFORM / path).is_symlink()
               or run('git', 'diff', '--summary', '--', path, cwd=PLATFORM, capture=True) for path in pending):
            raise ValueError("Platform has changes that aren't committed. Commit and push them first.")
    return selected


def serialize(setup):
    # JSON strings are also TOML basic strings for validated source URLs and IDs.
    lines = ['format = 1', 'targets = ' + json.dumps(setup['targets']), '', '[platform]']
    for key, value in setup['platform'].items():
        lines.append(f'{key} = {json.dumps(value)}')
    for layer in ('domains', 'extensions'):
        for source in setup[layer]:
            lines.extend(['', f'[[{layer}]]'])
            lines.extend(f'{key} = {json.dumps(value)}' for key, value in source.items())
    return '\n'.join(lines) + '\n'


def ci_build():
    return any(os.environ.get(key, '').lower() not in ('', '0', 'false')
               for key in ('CI', 'GITHUB_ACTIONS'))


def choose_versions(yes=False):
    before = {name: (ROOT / name).read_bytes() for name in RECORD_FILES}
    saved, _ = recipe.recipe()
    observed = selected_recipe()
    recipe.validate_recipe(observed)
    old, current = entries(saved), entries(observed)
    moved = []
    # Check every part before asking or saving anything.
    for name, source in current.items():
        previous = old.get(name)
        if previous and source['url'] != previous['url']:
            raise ValueError(f'{part_name(name)} has a different origin from the saved build record. '
                             'Restore its origin before building.')
        if previous != source:
            if not origin_serves(source['url'], source['commit']):
                raise ValueError(f'{part_name(name)} has commits that are not pushed or cannot be fetched from origin. '
                                 'Push them first and check your access to origin.')
            moved.append((name, source, previous))
    if moved and not yes and (ci_build() or not sys.stdin.isatty()):
        names = ', '.join(part_name(name) for name, _, _ in moved)
        verb = 'has' if len(moved) == 1 else 'have'
        raise ValueError(f'{names} {verb} new commits since the last build. '
                         'There is no keyboard. Run this command with --yes to build with them.')
    selected = copy.deepcopy(saved)
    for layer in ('domains', 'extensions'):
        selected.setdefault(layer, [])
    accepted = False
    for name, source, previous in moved:
        previous_short = previous['commit'][:7] if previous else 'not included'
        question = (f'{part_name(name)} has new commits since the last build '
                    f'({previous_short} -> {source["commit"][:7]}). Build with them? (y/n) ')
        answer = 'y' if yes else ''
        while answer not in ('y', 'yes', 'n', 'no'):
            try:
                answer = input(question).strip().lower()
            except EOFError:
                raise ValueError('No answer was received. Run this command with --yes to accept new commits.') from None
        if answer in ('y', 'yes'):
            accepted = True
            if name == 'platform':
                selected['platform'] = source
            else:
                layer = name.split('/')[1]
                selected[layer] = [item for item in selected[layer] if item['id'] != source['id']] + [source]
    return selected, observed, before, accepted


def copy_build_files(candidate):
    for name in ('scripts', 'composition'):
        shutil.copytree((TOOLS if name == 'scripts' else ROOT) / name, candidate / name,
                        ignore=shutil.ignore_patterns('__pycache__', 'node_modules'))
    for name in ('setup.toml', 'builder.toml', 'rust-toolchain.toml'):
        shutil.copyfile(ROOT / name, candidate / name)
    # The build fingerprint covers the maker an adopted application records.
    # Only ./bilibi update moves maker.lock; a build never rewrites it.
    if (ROOT / 'maker.lock').is_file():
        shutil.copyfile(ROOT / 'maker.lock', candidate / 'maker.lock')


def candidate_environment():
    env = dict(os.environ)
    # A candidate must never restore over the developer's local source branches.
    for key in ('BILIBI_SOURCE_DIR', 'BILIBI_BUILD_DIR', 'CARGO_TARGET_DIR', 'BILIBI_TOOL_APPLICATION_ROOT'):
        env.pop(key, None)
    return env


def pin_command(yes=False):
    """Save the mounted versions in the three record files together, without building them."""
    selected, observed, before, accepted = choose_versions(yes)
    if not accepted:
        print('Nothing was pinned: the saved versions are unchanged.')
        return
    files = pin(selected, command='pin')
    if selected_recipe() != observed:
        raise ValueError('Sources changed while pinning. The previous saved versions were kept. Run ./bilibi pin again.')
    write_record(files, before)
    print('Pinned: setup.toml, composition/manifest.txt and composition/Cargo.lock now name the versions above. '
          'Nothing was built or tested: run ./bilibi check before a release, then commit the three files.')
    private = [source['url'] for _, source in recipe.recipe()[1] if not OFFICIAL.fullmatch(source['url'])]
    if private:
        print(f'Private sources saved: {", ".join(private)}. {previews.PRIVATE_NOTE}')


def _run_stage(candidate, name, cmd, env):
    if build_history.RUN_ID in env:
        subprocess.run(['python3', str(candidate / 'scripts/build_history.py'), str(ROOT), 'stage', name, '--', *cmd],
                       env=env, check=True)
    else:
        subprocess.run(cmd, env=env, check=True)


def check(yes=False):
    script = 'scripts/check.sh'
    target = Path(os.environ.get('CARGO_TARGET_DIR', BUILD / 'target')).resolve()
    if target.is_relative_to(recipe.SOURCES):
        raise ValueError('CARGO_TARGET_DIR must be outside sources/; use build/target for outputs')
    selected, observed, before, accepted = choose_versions(yes)
    recipe.check_record()
    BUILD.mkdir(parents=True, exist_ok=True)
    with build_history.run_context(ROOT, 'check') as run_env:
        with tempfile.TemporaryDirectory(prefix=BUILD.name + '-recipe-', dir=BUILD.parent) as temp:
            candidate = Path(temp)
            copy_build_files(candidate)
            env = candidate_environment()
            for key in (build_history.RUN_ID, build_history.DB_PATH, build_history.REPORTS_PATH):
                if key in run_env:
                    env[key] = run_env[key]
            env['BILIBI_BUILD_DIR'] = str(BUILD)
            env['CARGO_TARGET_DIR'] = str(target)
            if accepted:
                (candidate / 'setup.toml').write_text(serialize(selected))
                build_history.refresh_snapshot(ROOT, candidate)
                _run_stage(candidate, 'materialize-candidate',
                           ['python3', str(candidate / 'scripts/recipe.py'), 'materialize'], env)
                _run_stage(candidate, 'record-candidate',
                           ['bash', str(candidate / 'scripts/builder.sh'), '--development', 'python3', 'scripts/recipe.py', 'record-candidate'], env)
                recipe.check_record(candidate)
                build_history.refresh_snapshot(ROOT, candidate)
            # Reuse downloads and compiler output, but obtain source from the candidate record.
            _run_stage(candidate, 'materialize',
                       ['python3', str(candidate / 'scripts/recipe.py'), 'materialize'], env)
            _run_stage(candidate, 'verify-remote',
                       ['python3', str(candidate / 'scripts/recipe.py'), 'verify-remote'], env)
            subprocess.run(['bash', str(candidate / 'scripts/builder.sh'), '--development', script], env=env, check=True)
            if accepted:
                save_record(candidate, observed, before)
            mark_successful_check(candidate)


def release_checks(tag=None):
    """The local half of ./bilibi release: a clean, checked, reviewed record. Returns (repository, branch)."""
    if tag:
        publish.validate_tag(tag)
    # Refuse unrelated staged, unstaged, renamed, deleted and untracked files.
    changed = set(run('git', 'diff', '--name-only', '-z', 'HEAD', capture=True).split('\0'))
    changed.update(run('git', 'diff', '--cached', '--name-only', '-z', capture=True).split('\0'))
    changed.update(run('git', 'ls-files', '--others', '--exclude-standard', '-z', capture=True).split('\0'))
    changed.discard('')
    if changed:
        raise ValueError('Commit the successful build record, review it on the default branch, and push it before releasing. Changed files: '
                         + ', '.join(sorted(changed)) + '.')
    saved, _ = recipe.recipe()
    unsaved = [part_name(name) for name, _ in repositories() if name not in entries(saved)]
    if unsaved:
        raise ValueError(unsaved_refusal(unsaved))
    if not successful_check_matches():
        raise ValueError('Run ./bilibi check first.')
    recipe.check_record()
    repository = github_release.repository_name(remote_url('origin'), GITHUB_ORIGIN)
    return repository, publish.require_default_branch(ROOT)


def record_fingerprint(root):
    digest = hashlib.sha256()
    for name in RECORD_FILES + (('maker.lock',) if (root / 'maker.lock').exists() else ()):
        digest.update(name.encode() + b'\0' + (root / name).read_bytes() + b'\0')
    return digest.hexdigest()


def successful_check_matches():
    try:
        saved = (ROOT / '.local/successful-check').read_text().strip()
    except OSError:
        return False
    return saved == record_fingerprint(ROOT)


def mark_successful_check(candidate):
    local = ROOT / '.local'
    marker = local / 'successful-check'
    with tempfile.NamedTemporaryFile(prefix='.bilibi-successful-check-', dir=local, mode='w', delete=False) as stream:
        pending = Path(stream.name)
        stream.write(record_fingerprint(candidate) + '\n')
    try:
        pending.replace(marker)
    finally:
        pending.unlink(missing_ok=True)


def save_record(candidate, observed, before):
    recipe.recipe(candidate)
    recipe.check_record(candidate)
    if selected_recipe() != observed:
        raise ValueError('Sources changed while building. The previous build record was kept. Run ./bilibi check again.')
    # Concurrent hand edits must never be overwritten by the prepared candidate.
    write_record({name: (candidate / name).read_bytes() for name in before}, before)
    print('Saved the checked build versions. Commit and review this record on the default branch, '
          'then run ./bilibi release.')


def write_record(files, before):
    """Replace the three record files together; any failure puts the earlier ones back."""
    if any((ROOT / name).read_bytes() != data for name, data in before.items()):
        raise ValueError('The build record changed while building. Your changes were kept. Run the command again.')
    try:
        for name in before:
            replacement = ROOT / name
            with tempfile.NamedTemporaryFile(prefix='.bilibi-record-', dir=replacement.parent, delete=False) as stream:
                pending = Path(stream.name)
                stream.write(files[name])
            try:
                pending.chmod(replacement.stat().st_mode & 0o777)
                pending.replace(replacement)
            finally:
                pending.unlink(missing_ok=True)
    except BaseException:
        for name, data in before.items():
            (ROOT / name).write_bytes(data)
        raise


def check_staged():
    with tempfile.TemporaryDirectory(prefix='bilibi-index-') as temp:
        index = Path(temp)
        (index / 'composition').mkdir()
        for name in ('setup.toml', 'composition/manifest.txt', 'composition/Cargo.lock'):
            (index / name).write_text(run('git', 'show', ':' + name, capture=True))
        recipe.check_record(index)


def show_jobs(as_json):
    found = jobs.listing(ROOT, 20)
    if as_json:
        print(json.dumps(found, indent=1))
    elif not found:
        print('No background jobs have run in this copy.')
    for job in ([] if as_json else found):
        began = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(job['started_at']))
        print(f'{job["id"]}  {job["state"]:<11}  {began}  ./bilibi {" ".join(job["command"])}')


def show_logs(identity, lines):
    """The end of a job's output, or of this copy's current run; credentials are removed."""
    run = app_state.run_state(ROOT, PLATFORM)
    if identity is None:
        identity = run.get('job') or next((job['id'] for job in jobs.listing(ROOT, 30) if job['kind'] == 'run'), None)
        if identity is None:
            print(f'Run: {run["state"]}. ' + ('Its output is in the terminal that runs ./bilibi start.'
                                              if run['state'] != 'stopped' else 'No background run has been recorded here.'))
            if run.get('output'):
                print(run['output'])
            return
    job = jobs.read(ROOT, identity)
    if job is None:
        raise ValueError(f'There is no job {identity} in this copy; ./bilibi jobs lists them.')
    print(f'Job {job["id"]} (./bilibi {" ".join(job["command"])}): {job["state"]}'
          + (f', exit code {job["exit_code"]}' if job.get('exit_code') is not None else ''))
    print(jobs.log(ROOT, identity, lines))


COMMANDS = ('help', 'start', 'stop', 'choose', 'update', 'upgrade', 'own', 'add', 'status', 'setup', 'pin', 'check',
            'release', 'connect-private-sources', 'connect-servers', 'logs', 'jobs', 'builds', 'insight', 'mcp')


# Commands that can run for more than about ten seconds say how long they took.
# start is not here: it hands over to the Platform, which prints its own "Started in" line.
TIMED = ('setup', 'add', 'update', 'upgrade', 'pin', 'check', 'release')


# A ValueError is a refusal (bad arguments, "run check first"). A refusal that
# comes at once did no real work, so it prints no timing line, like the Platform.
REFUSAL_SECONDS = 10


@contextlib.contextmanager
def timed(command):
    """Print '<command> finished in N s' or '<command> failed after N s'.

    Whatever ends the command (an error, SystemExit, Ctrl+C) still passes through
    unchanged, so its exit status and signal handling stay as they were."""
    began = time.monotonic()
    try:
        yield
    except BaseException as error:
        elapsed = time.monotonic() - began
        failed = not (isinstance(error, SystemExit) and error.code in (None, 0))
        if not (isinstance(error, ValueError) and elapsed < REFUSAL_SECONDS):
            print(f'{command} {"failed after" if failed else "finished in"} {elapsed:.1f} s', flush=True)
        raise
    print(f'{command} finished in {time.monotonic() - began:.1f} s', flush=True)


def main():
    parser = argparse.ArgumentParser(prog='./bilibi', description=__doc__)
    parser.add_argument('command', nargs='?', choices=(*COMMANDS, 'check-staged'), metavar='{' + ','.join(COMMANDS) + '}')
    parser.add_argument('component', nargs='?')
    parser.add_argument('--kind', choices=('domains', 'extensions'), help='add: component mount kind; give with --source and --commit')
    parser.add_argument('--source', help='add: HTTPS repository URL without credentials, from Software or your own')
    parser.add_argument('--commit', help='add: exact full lowercase commit ID')
    parser.add_argument('--yes', action='store_true', help='check, pin: use all new pushed commits without asking; '
                        'stop: stop without asking; release: release --tag without asking')
    parser.add_argument('--tag', help='release: the version, such as app-v1.0.0 (default: suggested)')
    parser.add_argument('--draft', action='store_true', help='release: build the release but leave it a draft; '
                        'release --tag again publishes it')
    parser.add_argument('--preview', action='store_true', help='show what the command would do and change nothing')
    parser.add_argument('--background', action='store_true', help='start: run as a background job')
    parser.add_argument('--json', action='store_true', help='status, jobs, builds, insight: print data for a program')
    parser.add_argument('--compare', nargs=2, metavar=('ID1', 'ID2'), help='builds: compare two build run IDs')
    parser.add_argument('--html', action='store_true', help='builds: write the pipeline grid to one HTML file '
                        'under .local/build-reports/')
    parser.add_argument('--lines', type=int, default=200, help='logs: how many lines to show (default 200)')
    parser.add_argument('--server', action='append', help='connect-servers: user@host[:/path/to/install-server.sh]; '
                        'repeat for each server')
    args = parser.parse_args()
    if args.yes and args.command not in ('check', 'release', 'pin', 'stop'):
        parser.error('--yes is only for ./bilibi check, pin, stop and release')
    if args.tag is not None and args.command != 'release':
        parser.error('--tag is only for ./bilibi release')
    if args.draft and args.command != 'release':
        parser.error('--draft is only for ./bilibi release')
    if args.background and args.command != 'start':
        parser.error('--background is only for ./bilibi start')
    if args.json and args.command not in ('status', 'jobs', 'builds', 'insight'):
        parser.error('--json is only for ./bilibi status, jobs, builds and insight')
    if args.compare is not None and args.command != 'builds':
        parser.error('--compare is only for ./bilibi builds')
    if args.html and (args.command != 'builds' or args.compare is not None or args.component is not None or args.json):
        parser.error('--html is only for ./bilibi builds, with no run ID, --compare or --json')
    if args.command == 'builds' and args.compare is not None and args.component is not None:
        parser.error('Use either ./bilibi builds <id> or ./bilibi builds --compare <id1> <id2>')
    if args.preview and args.command not in previews.OPERATIONS:
        parser.error('--preview is for: ' + ', '.join(name for name in previews.OPERATIONS if name in COMMANDS))
    if args.command == 'release' and args.yes and args.tag is None:
        parser.error('Use ./bilibi release --tag app-vX.Y.Z --yes to release without asking')
    supplied = (args.kind is not None, args.source is not None, args.commit is not None)
    if any(supplied) and args.command != 'add':
        parser.error('--kind, --source and --commit are only for ./bilibi add')
    if any(supplied) and not all(supplied):
        raise ValueError('--kind, --source and --commit go together; give all three or none')
    if args.command == 'own' and args.component is None:
        parser.error('Use ./bilibi own <owner>/<name>, such as ./bilibi own your-company/my-bilibi')
    if (args.command not in ('add', 'own', 'logs', 'builds') and args.component is not None
            or args.command == 'add' and args.component is None):
        parser.error('Use ./bilibi add <component> [--kind domains|extensions --source <url> --commit <sha>], '
                     './bilibi own <owner>/<name>, ./bilibi logs [<job>] or ./bilibi builds [<id>]; other commands take no arguments')
    if args.command in (None, 'help'):
        print('This is a Bilibi application: your own product, built on Bilibi.\n'
              'To change Bilibi itself, work in https://github.com/BelimbingProject/bilibi instead.\n\n'
              'Usage: ./bilibi <command>\n'
              'setup, add, update, upgrade, pin, check and release end by saying how long they took.\n\n'
              'Run your application on this computer\n'
              '  start         Install anything missing and run the application. The first\n'
              '                start opens it in your browser.\n'
              '  choose        List the official Domains and Extensions, tick the ones you\n'
              '                want, then add them and start. The first start offers it.\n'
              '  add <name>    Add a Domain or Extension, such as: ./bilibi add finance\n'
              '                Or paste the add command that the Software page shows.\n'
              '                For your own private one, give --kind, --source and --commit.\n'
              '                Then run ./bilibi start again to use it.\n'
              '  stop          Stop this copy\'s run, and only this copy\'s. Data is kept.\n'
              '  logs [<job>]  Show the end of this copy\'s run output, or of a background job.\n'
              '  status        List the Platform, Domains and Extensions, with their branches,\n'
              '                your uncommitted changes, and any difference from the saved versions.\n\n'
              'Make it yours\n'
              '  own <owner>/<name>\n'
              '                Once, in a fresh clone: create your private GitHub repository\n'
              '                (or use an empty one), make it origin, keep the maker as\n'
              '                upstream, and push main.\n\n'
              'Work with your team\n'
              '  update        Get your team\'s changes and saved source versions. After\n'
              '                first setup it first moves maker.lock to the newest\n'
              '                maker and lists the maker commits; commit maker.lock in a PR.\n'
              '                --to <commit> or --back returns to an earlier maker.\n'
              '\n'
              'Before a release\n'
              '  pin           Save the versions you have mounted, including a private Domain\n'
              '                or Extension, in setup.toml and composition/ together, without\n'
              '                building. Check still has to pass before a release.\n'
              '  check         Choose versions, then build and test against an empty test\n'
              '                database, and save the successful release record.\n'
              '                For scripts, use check --yes to accept new commits.\n'
              '  release       After committing and reviewing the checked record: suggest\n'
              '                the next version, push its tag, wait for the GitHub build,\n'
              '                publish it and download the file to upload on Software.\n'
              '                For scripts, use release --tag app-vX.Y.Z --yes.\n'
              '                --draft stops before publishing; release --tag publishes.\n'
              '  connect-private-sources\n'
              '                Let GitHub checks read private Domains and Extensions: creates\n'
              '                a read-only GitHub App and stores it in this repository.\n'
              '                docs/guides/private-sources.md explains each step.\n'
              '  connect-servers --server <user@host>\n'
              '                Let servers read a private application\'s releases for good:\n'
              '                creates a read-only GitHub App and puts it on each server.\n'
              '                docs/guides/connecting-servers.md explains each step.\n\n'
              'Stay current with the maker\n'
              '  upgrade       Move the Platform and official Domains and Extensions to the newest\n'
              '                recommended release, show its upgrade notes and, without maker.lock,\n'
              '                merge the maker\'s files: one pull request for you to review.\n'
              '                docs/guides/maker-updates.md explains update and upgrade.\n\n'
              'With an AI assistant\n'
              '  mcp           Serve these commands to Claude or Codex on this computer;\n'
              '                docs/guides/ai-assistants.md shows the registration.\n'
              '  <command> --preview\n'
              '                Show what start, stop, add, update, pin, check, release or\n'
              '                upgrade would do, and change nothing.\n'
              '  builds [<id>|--compare <id1> <id2>|--html] [--json]\n'
              '                Show local builds step by step with usual times, one run,\n'
              '                a comparison, or write the grid as one HTML file.\n'
              '  start --background, jobs, insight\n'
              '                Run in the background, list background jobs, and show the\n'
              '                run\'s processor, memory, disk and database use.\n'
              '  status --json The same facts as status, for a program.\n\n'
              'Less often\n'
              '  setup         Adopt shared tooling once, then prepare sources and prerequisites.\n'
              '                Reruns use maker.lock; no build, start or database migration.\n'
              '  help          Show this list.')
        return
    if args.preview:
        arguments = {'component': args.component, 'kind': args.kind, 'source': args.source,
                     'commit': args.commit, 'tag': args.tag}
        allowed = previews.OPERATIONS[args.command]
        print(previews.render(previews.preview(sys.modules[__name__], args.command,
                                               {key: arguments[key] for key in allowed})))
        return
    if args.command == 'status':
        print(json.dumps(current_state(), indent=1)) if args.json else status()
        return
    if args.command == 'mcp':
        import mcp_server
        mcp_server.serve(sys.modules[__name__])
        return
    if args.command == 'builds':
        if args.compare is not None:
            build_history.show_compare(ROOT, args.compare[0], args.compare[1], args.json)
        else:
            build_history.show(ROOT, args.json, run_id=args.component, html=args.html)
        return
    if args.command == 'jobs':
        show_jobs(args.json)
        return
    if args.command == 'logs':
        show_logs(args.component, args.lines)
        return
    if args.command == 'insight':
        import insight
        measured = insight.measure(ROOT, PLATFORM, BUILD)
        print(json.dumps(measured, indent=1) if args.json else insight.render(measured))
        return
    if args.command == 'stop':
        # Not under the workspace lock: a start that is still preparing holds it.
        stop(args.yes)
        return
    if args.command == 'start' and args.background:
        start_background()
        return
    if args.command == 'check-staged':
        check_staged()
        return
    if args.command == 'connect-private-sources':
        connect_private_sources()
        return
    if args.command == 'connect-servers':
        connect_servers(args.server)
        return
    with timed(args.command) if args.command in TIMED else contextlib.nullcontext():
        repository, branch = work(args)
        if args.command == 'release':
            # The tagged commit is fixed now; waiting for GitHub must not block start or status.
            github_release.release(TOOLS, ROOT, repository, branch, args.tag, args.yes, draft=args.draft)


def work(args):
    local = ROOT / '.local'
    local.mkdir(exist_ok=True)
    with (local / 'workspace.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == 'release':
            return release_checks(args.tag)
        elif args.command == 'add':
            add(args.component, args.kind, args.source, args.commit)
        elif args.command == 'own':
            own(args.component)
        elif args.command == 'check':
            check(args.yes)
        elif args.command == 'pin':
            pin_command(args.yes)
        else:
            globals()[args.command]()
    return None, None


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
