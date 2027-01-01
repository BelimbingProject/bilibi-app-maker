#!/usr/bin/env python3
"""Prepare reusable local Git mirrors and run a recipe with file-only Git."""
import argparse
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from time import sleep
import tomllib

PREFIX = re.compile(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/(?:[A-Za-z0-9_-]+/)+")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
GIT_PATH_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_NAMESPACE", "GIT_QUARANTINE_PATH"}
# Git says these when waiting cannot help, so the exclusive lock is not held for the backoff.
PERMANENT = ("Authentication failed", "Repository not found", "could not read Username",
             "could not read Password")


def repo_name(value):
    if not NAME.fullmatch(value) or value.endswith(".git"):
        raise ValueError(f"Invalid repository name: {value!r}")
    return value


def recipe_repos(recipe_path, prefix):
    with recipe_path.open("rb") as stream:
        recipe = tomllib.load(stream)
    repos = {}
    for entry in [recipe["platform"], *recipe.get("domains", []), *recipe.get("extensions", [])]:
        url = entry["url"]
        if not url.startswith(prefix) or not url.endswith(".git"):
            raise ValueError("Recipe URL is outside the configured Git mirror namespace")
        name = repo_name(url[len(prefix):-4])
        commit = entry["commit"]
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError(f"{name}: commit must be a full lowercase 40-character commit ID")
        repos.setdefault(name, set()).add(commit)
    return repos


def clean_git_environment(base):
    return {key: value for key, value in base.items() if key not in GIT_PATH_ENV}


def offline_environment(mirror_dir, prefix, base):
    env = {key: value for key, value in clean_git_environment(base).items()
           if key not in {"GIT_CONFIG", "GIT_CONFIG_PARAMETERS"}
           and not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    env.update(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0=f"url.{mirror_dir.resolve().as_uri()}/.insteadOf",
               GIT_CONFIG_VALUE_0=prefix, GIT_TERMINAL_PROMPT="0")
    return env


def git(*args, cwd=None):
    env = clean_git_environment(os.environ)
    # Untranslated messages, so PERMANENT matches whatever the scheduler's locale is.
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(["git", *args], cwd=cwd, env=env, timeout=180, text=True,
                          check=True, capture_output=True).stdout.strip()


def is_mirror_of(location, origin):
    try:
        return (git("rev-parse", "--is-bare-repository", cwd=location) == "true"
                and git("config", "--local", "--get", "remote.origin.url", cwd=location) == origin
                and git("config", "--local", "--get", "remote.origin.fetch", cwd=location)
                == "+refs/*:refs/*")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def sync_one(mirror_dir, origin, name, pins=()):
    location = mirror_dir / f"{name}.git"
    if location.is_symlink():
        raise ValueError(f"{location}: refusing a symlink instead of a mirror")
    existing = location.exists()
    # Checked once, outside the retries: waiting does not turn a folder into the right mirror.
    if existing and not is_mirror_of(location, origin):
        raise ValueError(f"{location}: not a bare mirror of the requested origin")
    pin_refs = [f"+{pin}:refs/bilibi/pins/{pin}" for pin in sorted(pins)]
    for attempt in range(5):
        try:
            if existing:
                # Update ordinary refs and every required pin together, or keep the last good refs.
                git("fetch", "--atomic", "--no-prune", "--no-prune-tags", "--no-auto-maintenance",
                    "origin", "+refs/*:refs/*", "^refs/bilibi/pins/*", *pin_refs, cwd=location)
            else:
                with tempfile.TemporaryDirectory(prefix=".mirror-", dir=mirror_dir) as tmp:
                    staged = Path(tmp) / "repository.git"
                    git("clone", "--mirror", "--", origin, str(staged))
                    # This namespace belongs to the mirror, not the origin.
                    refs = git("for-each-ref", "--format=%(refname)", "refs/bilibi/pins/", cwd=staged)
                    for ref in refs.splitlines():
                        git("update-ref", "-d", ref, cwd=staged)
                    if pin_refs:
                        git("fetch", "--atomic", "--no-prune", "--no-prune-tags", "--no-auto-maintenance",
                            "origin", *pin_refs, cwd=staged)
                    staged.rename(location)
            return True
        except subprocess.TimeoutExpired:
            detail = ""
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr or ""
        sys.stderr.write(detail)
        print(f"{name}: mirror attempt {attempt + 1}/5 failed", file=sys.stderr)
        if any(marker in detail for marker in PERMANENT):
            print(f"{name}: the origin refused access or has no such repository; not retrying",
                  file=sys.stderr)
            break
        if attempt < 4:
            sleep(10 * 2 ** attempt)
    print(f"{name}: mirror refresh failed; previous refs were kept if present", file=sys.stderr)
    return False


def lock_exclusive(lock, path, wait):
    """Take the sync lock, giving up after `wait` seconds instead of hanging silently."""
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{path}: still locked after {wait:g} seconds by an offline run "
                                   "or another sync; no mirror was refreshed") from None
            time.sleep(min(1, max(0.05, wait)))


def run_offline(mirror_dir, prefix, command):
    """Run the command as a child under the shared lock; return its shell-style exit code."""
    path = mirror_dir / ".sync.lock"
    try:
        lock = path.open("a")
    except FileNotFoundError:
        print(f"{mirror_dir}: mirror directory does not exist; run sync first", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"{path}: cannot open the mirror lock: {exc.strerror}", file=sys.stderr)
        return 1
    # Only this process holds the lock. The child does not inherit it, so a background
    # process the command leaves behind cannot block the next sync.
    with lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        child = None
        pending = []

        def forward(signum, _frame):
            if child is None:
                pending.append(signum)
            else:
                child.send_signal(signum)

        forwarded = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        previous = {signum: signal.signal(signum, forward) for signum in forwarded}
        try:
            try:
                # This limits Git transport, not the network of arbitrary builds and subprocesses.
                child = subprocess.Popen(command, env=offline_environment(mirror_dir, prefix, os.environ))
            except FileNotFoundError:
                print(f"{command[0]}: command not found", file=sys.stderr)
                return 127
            except OSError as exc:
                print(f"{command[0]}: cannot run: {exc.strerror}", file=sys.stderr)
                return 126
            for signum in pending:
                child.send_signal(signum)
            code = child.wait()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    return 128 - code if code < 0 else code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror-dir", required=True, type=Path)
    parser.add_argument("--origin-prefix", required=True,
                        help="The one HTTPS owner namespace every mirrored repository lives under")
    commands = parser.add_subparsers(dest="mode", required=True)
    sync = commands.add_parser("sync", help="Refresh the bare Git mirrors before the build")
    sync.add_argument("--recipe", type=Path, required=True)
    sync.add_argument("--extra", action="append", default=[], metavar="REPO")
    sync.add_argument("--lock-wait", type=float, default=600, metavar="SECONDS",
                      help="How long to wait for offline runs to finish (default: 600)")
    run = commands.add_parser("run", help="Run a command with Git limited to file transport")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not PREFIX.fullmatch(args.origin_prefix):
        parser.error("--origin-prefix must be an HTTPS repository namespace ending in /")
    mirror_dir = args.mirror_dir.resolve()
    if args.mode == "run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("expected a command after run --")
        return run_offline(mirror_dir, args.origin_prefix, command)
    try:
        repos = recipe_repos(args.recipe, args.origin_prefix)
        for name in args.extra:
            repos.setdefault(repo_name(name), set())
        mirror_dir.mkdir(parents=True, exist_ok=True)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        print(f"Invalid mirror configuration: {exc}", file=sys.stderr)
        return 2
    ok = True
    path = mirror_dir / ".sync.lock"
    try:
        with path.open("a") as lock:
            lock_exclusive(lock, path, max(0, args.lock_wait))
            for name in sorted(repos):
                try:
                    ok = sync_one(mirror_dir, args.origin_prefix + name + ".git", name, repos[name]) and ok
                except (OSError, ValueError) as exc:
                    print(exc, file=sys.stderr)
                    ok = False
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
