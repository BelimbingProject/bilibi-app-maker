"""Prepare reusable local Git mirrors and run a recipe with file-only Git."""
import argparse
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import sleep
import tomllib

PREFIX = re.compile(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/(?:[A-Za-z0-9_-]+/)+")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
GIT_PATH_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_NAMESPACE", "GIT_QUARANTINE_PATH"}


def repo_name(value):
    if not NAME.fullmatch(value) or value.endswith(".git"):
        raise ValueError(f"Invalid repository name: {value!r}")
    return value


def recipe_repos(recipe_path, prefix):
    with recipe_path.open("rb") as stream:
        recipe = tomllib.load(stream)
    names = set()
    for entry in [recipe["platform"], *recipe.get("domains", []), *recipe.get("extensions", [])]:
        url = entry["url"]
        if not url.startswith(prefix) or not url.endswith(".git"):
            raise ValueError("Recipe URL is outside the configured Git mirror namespace")
        names.add(repo_name(url[len(prefix):-4]))
    return names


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
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.check_output(["git", *args], cwd=cwd, env=env, timeout=180,
                                   text=True).strip()


def sync_one(mirror_dir, origin, name):
    location = mirror_dir / f"{name}.git"
    for attempt in range(5):
        try:
            if location.is_symlink():
                raise ValueError(f"{location}: refusing a symlink instead of a mirror")
            if location.exists():
                if (git("rev-parse", "--is-bare-repository", cwd=location) != "true"
                        or git("config", "--local", "--get", "remote.origin.url", cwd=location) != origin
                        or git("config", "--local", "--get", "remote.origin.fetch", cwd=location)
                        != "+refs/*:refs/*"):
                    raise ValueError(f"{location}: not a bare mirror of the requested origin")
                # Keep old refs during errors, even when Git maintenance or pruning is configured.
                git("fetch", "--atomic", "--no-prune", "--no-prune-tags", "--no-auto-maintenance",
                    "origin", cwd=location)
            else:
                with tempfile.TemporaryDirectory(prefix=".mirror-", dir=mirror_dir) as tmp:
                    staged = Path(tmp) / "repository.git"
                    git("clone", "--mirror", "--", origin, str(staged))
                    staged.rename(location)
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            print(f"{name}: mirror attempt {attempt + 1}/5 failed", file=sys.stderr)
            if attempt < 4:
                sleep(10 * 2 ** attempt)
    print(f"{name}: mirror refresh failed; previous refs were kept if present", file=sys.stderr)
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror-dir", required=True, type=Path)
    parser.add_argument("--origin-prefix", required=True)
    commands = parser.add_subparsers(dest="mode", required=True)
    sync = commands.add_parser("sync", help="Refresh the bare Git mirrors before the build")
    sync.add_argument("--recipe", type=Path, required=True)
    sync.add_argument("--extra", action="append", default=[], metavar="REPO")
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
        # This limits Git transport, not the network of arbitrary builds and subprocesses.
        try:
            with (mirror_dir / ".sync.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                # Keep the shared lock held until the foreground command exits.
                os.set_inheritable(lock.fileno(), True)
                os.execvpe(command[0], command, offline_environment(mirror_dir, args.origin_prefix, os.environ))
        except FileNotFoundError:
            return 127
        except OSError as exc:
            print(exc, file=sys.stderr)
            return 126
    try:
        names = recipe_repos(args.recipe, args.origin_prefix) | {repo_name(name) for name in args.extra}
        mirror_dir.mkdir(parents=True, exist_ok=True)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        print(f"Invalid mirror configuration: {exc}", file=sys.stderr)
        return 2
    ok = True
    try:
        with (mirror_dir / ".sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for name in sorted(names):
                try:
                    ok = sync_one(mirror_dir, args.origin_prefix + name + ".git", name) and ok
                except (OSError, ValueError) as exc:
                    print(exc, file=sys.stderr)
                    ok = False
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
