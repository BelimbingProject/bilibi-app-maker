"""The one pull request ./bilibi update opens: the newest maker and the newest recommended Platform.

workspace.update() restores the saved sources first and then calls propose(). Nothing reaches the default
branch except through that pull request. The functions take the workspace module as `ws` and use its ROOT,
run and Git helpers; they cannot import it, because workspace.py runs as __main__.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib

import platform_move
import recipe

BRANCHES = ('maker-update-', 'platform-update-')
# Set by the ./bilibi bootstrap when it moves maker.lock. It names a file holding the new maker.lock; this
# module commits it on the pull request's branch and deletes the file, which tells the bootstrap it was taken.
LOCK_FILE = 'BILIBI_MAKER_LOCK'
# Set by the bootstrap for --to and --back: the maker was chosen by hand, so the Platform stays where it is.
MAKER_ONLY = 'BILIBI_MAKER_ONLY'


def success(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, stdout=subprocess.DEVNULL, check=False).returncode == 0


def platform_plan(ws):
    """(moved setup, record files to commit, release) or None when the Platform stays."""
    saved, _ = recipe.recipe()
    with tempfile.TemporaryDirectory(prefix='bilibi-platform-') as folder:
        objects = platform_move.Objects(folder)
        moved, lines, release = platform_move.plan(saved, objects)
        if moved is None:
            print(lines[0])
            return None
        # The terminal shows the migrations and every note in full; the pull request links notes too long for GitHub.
        print(platform_move.report(saved, moved, objects, lines, limit=None), flush=True)
    return moved, ws.pin(moved), release


def maker_section(lock):
    """What the maker.lock move brings, from the changes the bootstrap recorded in the lock itself."""
    changes = lock.get('changes', {})
    text = f'Moves `maker.lock` to maker commit {lock["commit"][:12]}. CI runs this pull request with that maker.\n\n'
    for title, key in (('Maker commits brought in', 'adds'), ('Maker commits taken out', 'removes')):
        if changes.get(key):
            # A code block: "#12" and "@name" in maker subjects must not link into this repository.
            text += f'{title} ({len(changes[key])}):\n\n```\n' + '\n'.join(changes[key][:200]) + '\n```\n\n'
    if changes.get('compare'):
        text += f'Compare in the maker: {changes["compare"]}\n'
    return text


def request(ws, repository, default, branch, published):
    """What the update brings, where to compare it, and how to merge: all an owner needs to review."""
    sections, titles = [], []
    merges = ws.run('git', 'rev-list', '--merges', '--parents', f'{published}..HEAD', capture=True).split()
    if merges:
        # The newest merge on the branch is the maker's tip; its first parent is this application.
        tip = merges[2]
        fork = ws.run('git', 'merge-base', published, tip, capture=True).strip()
        commits = ws.run('git', 'log', '--oneline', f'{published}..{tip}', capture=True).splitlines()
        listed = commits[:200] + ([f'... and {len(commits) - 200} more'] if len(commits) > 200 else [])
        sections.append('Merges the maker\'s improvements into this application.\n\n'
                        '**Merge this pull request with a merge commit, not a squash.** A squash drops the link to the '
                        'maker, and the next update would bring the same changes in again.\n\n'
                        f'Maker commits ({len(commits)}):\n\n```\n' + '\n'.join(listed) + '\n```\n\n'
                        f'Compare in the maker: {ws.MAKER.removesuffix(".git")}/compare/{fork}...{tip}\n')
        titles.append(f'merge maker updates ({tip[:7]})')
    if not success('diff', '--quiet', published, 'HEAD', '--', 'maker.lock', cwd=ws.ROOT):
        lock = json.loads(ws.run('git', 'show', 'HEAD:maker.lock', capture=True))
        sections.append(maker_section(lock))
        titles.append(f'move the maker to {lock["commit"][:7]}')
    old, _ = recipe.validate_recipe(tomllib.loads(ws.run('git', 'show', f'{published}:setup.toml', capture=True)))
    new, _ = recipe.recipe()
    if old['platform'] != new['platform']:
        with tempfile.TemporaryDirectory(prefix='bilibi-platform-') as folder:
            text = platform_move.report(old, new, platform_move.Objects(folder))
        sections.append(text)
        crossed = re.findall(r'^### Platform (v\S+)$', text, re.M)
        titles.append(f'move the Platform to {crossed[-1]}' if crossed else 'move the Platform')
    if not titles:
        raise ValueError(f'{ws.ROOT}: branch {branch} brings nothing new; run {ws.git_step(ws.ROOT, "switch", default)} '
                         'and rerun ./bilibi update')
    title = ' and '.join(titles)
    title = title[0].upper() + title[1:]
    merge_note = ', and merge it with a merge commit, not a squash' if merges else ''
    by_hand = f'open https://github.com/{repository}/compare/{default}...{branch}?expand=1 yourself{merge_note}'
    try:
        ws.run('git', 'push', '--set-upstream', 'origin', branch)
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{ws.ROOT}: the update is ready on branch {branch}, but the push to origin failed; fix the '
                         f'cause shown above, then rerun ./bilibi update from this branch') from error
    opened = subprocess.run(['gh', 'pr', 'create', '--repo', repository, '--base', default, '--head', branch,
                             '--title', title, '--body', '\n'.join(sections)], cwd=ws.ROOT, check=False).returncode == 0
    ws.run('git', 'switch', default)
    if not opened:
        raise ValueError(f'{ws.ROOT}: branch {branch} is pushed, but the pull request was not opened; {by_hand}')
    print(f'Opened one pull request: {title}. Review it, then merge it{merge_note.removeprefix(", and merge it")}. '
          'After it merges, run ./bilibi update.')


def origin_head(ws):
    """(owner/name of origin, its default branch, the commit it points at), after checking that gh can open the pull request."""
    repository = ws.application_repository('update')
    if not shutil.which('gh'):
        raise ValueError('Install the GitHub CLI (gh) and sign in with gh auth login, then rerun ./bilibi update.')
    try:
        listing = ws.run('git', 'ls-remote', '--symref', 'origin', 'HEAD', capture=True).splitlines()
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{ws.ROOT}: cannot reach origin; check with {ws.git_step(ws.ROOT, "ls-remote", "origin")}, '
                         'then rerun ./bilibi update') from error
    default = next((line.split()[1].removeprefix('refs/heads/') for line in listing if line.startswith('ref: ')), None)
    published = next((line.split()[0] for line in listing if not line.startswith('ref: ')), None)
    if not default or not published:
        raise ValueError(f'{ws.ROOT}: origin has no default branch yet; push your application first '
                         '(see "Start here" in README.md), then rerun ./bilibi update')
    return repository, default, published


def resume(ws):
    """Publish a branch this command made earlier, when only that remains: a merge finished by hand or a failed push."""
    branch = ws.run('git', 'branch', '--show-current', capture=True).strip()
    if not branch.startswith(BRANCHES):
        return False
    repository, default, published = origin_head(ws)
    head = ws.run('git', 'rev-parse', 'HEAD', capture=True).strip()
    if head == published or not success('merge-base', '--is-ancestor', published, 'HEAD', cwd=ws.ROOT):
        return False
    request(ws, repository, default, branch, published)
    return True


def maker_merge(ws):
    """The maker commit to merge into an application that still carries copied maker files, or None."""
    if ws.remote_url('upstream') != ws.MAKER:
        action = 'set-url' if ws.remote_url('upstream') else 'add'
        raise ValueError(f'{ws.ROOT}: the upstream remote must be exactly {ws.MAKER}; inspect with '
                         f'{ws.git_step(ws.ROOT, "remote", "-v")}, then run '
                         f'{ws.git_step(ws.ROOT, "remote", action, "upstream", ws.MAKER)} and rerun ./bilibi update')
    try:
        ws.run('git', 'fetch', '--no-tags', 'upstream', '+refs/heads/main:refs/remotes/upstream/main')
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{ws.ROOT}: cannot fetch the maker; check with {ws.git_step(ws.ROOT, "ls-remote", "upstream")}, '
                         'then rerun ./bilibi update') from error
    tip = ws.run('git', 'rev-parse', 'upstream/main', capture=True).strip()
    if success('merge-base', '--is-ancestor', tip, 'HEAD', cwd=ws.ROOT):
        print('Already up to date with the maker.')
        return None
    if not success('merge-base', 'HEAD', tip, cwd=ws.ROOT):
        raise ValueError(f'{ws.ROOT}: this history is not linked to the maker, so its updates cannot merge; '
                         f'follow "If your history is not linked to the maker yet" in {ws.MAKER_GUIDE} once, '
                         'then rerun ./bilibi update')
    return tip


def propose(ws):
    """Pin the newest recommended Platform and take the newest maker on a new branch; open one pull request.

    Nothing just fetched from the maker or the Platform is run here. When there is nothing new, nothing changes."""
    pending = os.environ.get(LOCK_FILE)
    lock = json.loads(Path(pending).read_text()) if pending else None
    adopted = (ws.ROOT / 'maker.lock').exists()
    tip = None if adopted else maker_merge(ws)
    # Pin before anything changes here: a Platform problem stops the update with nothing to undo.
    platform = None if os.environ.get(MAKER_ONLY) else platform_plan(ws)
    if tip is None and platform is None and lock is None:
        print('Nothing was changed.')
        return
    repository, default, published = origin_head(ws)
    branch = ws.run('git', 'branch', '--show-current', capture=True).strip()
    head = ws.run('git', 'rev-parse', 'HEAD', capture=True).strip()
    if branch != default or head != published:
        raise ValueError(f'{ws.ROOT}: the maker and Platform move starts from an up-to-date {default} branch; run '
                         f'{ws.git_step(ws.ROOT, "switch", default)}, push any commits of your own, '
                         'then rerun ./bilibi update')
    name = f'maker-update-{lock["commit"][:7]}' if lock else f'maker-update-{tip[:7]}' if tip else f'platform-update-{platform[2]}'
    if success('show-ref', '--verify', '--quiet', f'refs/heads/{name}', cwd=ws.ROOT):
        raise ValueError(f'{ws.ROOT}: branch {name} already exists from an earlier update, so its pull request is probably '
                         f'still waiting for review; merge it, then run ./bilibi update. To continue an update that stopped, run '
                         f'{ws.git_step(ws.ROOT, "switch", name)} and ./bilibi update; to start over, remove the branch with '
                         f'{ws.git_step(ws.ROOT, "branch", "-D", name)} and rerun ./bilibi update')
    ws.run('git', 'switch', '--create', name)
    if platform:
        for record, data in platform[1].items():
            (ws.ROOT / record).write_bytes(data)
        ws.run('git', 'add', '--', *ws.RECORD_FILES)
        ws.run('git', '-c', 'core.hooksPath=/dev/null', 'commit', '--quiet', '-m', f'Move the Platform to {platform[2]}')
    if lock:
        (ws.ROOT / 'maker.lock').write_bytes(Path(pending).read_bytes())
        ws.run('git', 'add', '--', 'maker.lock')
        ws.run('git', '-c', 'core.hooksPath=/dev/null', 'commit', '--quiet', '-m', f'Move the maker to {lock["commit"][:7]}')
        Path(pending).unlink()
    if tip:
        # The merged scripts are not run here: they first reach a machine through the reviewed pull request.
        merged = subprocess.run(['git', 'merge', '--no-ff', '--no-edit', '-m', f'Merge maker updates ({tip[:7]})', tip],
                                cwd=ws.ROOT, check=False).returncode == 0
        if not merged:
            stopped_merge(ws, name, default)
    request(ws, repository, default, name, published)


def stopped_merge(ws, branch, default):
    conflicts = [path for path in ws.run('git', 'diff', '--name-only', '--diff-filter=U', '-z', capture=True).split('\0') if path]
    abort = (f'{ws.git_step(ws.ROOT, "merge", "--abort")}, {ws.git_step(ws.ROOT, "switch", default)} and '
             f'{ws.git_step(ws.ROOT, "branch", "-D", branch)}')
    if not conflicts:
        raise ValueError(f'{ws.ROOT}: the merge did not finish, for the reason shown above; to go back, run {abort}')
    record = [path for path in conflicts if path in ws.RECORD_FILES]
    raise ValueError(
        f'{ws.ROOT}: the maker and your application changed the same lines. The merge is paused on branch {branch}; '
        'nothing was pushed.\nConflicted files:\n' + ''.join(f'  {path}\n' for path in conflicts)
        + (f'{", ".join(record)}: your application\'s own saved versions; keep yours with '
           f'{ws.git_step(ws.ROOT, "checkout", "--ours", "--", *record)}.\n' if record else '')
        + 'To finish: edit each file to keep what you need from both sides, then run '
        f'{ws.git_step(ws.ROOT, "add", "--all")}, {ws.git_step(ws.ROOT, "commit", "--no-edit")} and ./bilibi update again '
        'to push and open the pull request.\n'
        f'To give up and go back: {abort}.')
