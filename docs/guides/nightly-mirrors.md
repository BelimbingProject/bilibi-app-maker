# Local source mirrors for nightly jobs

Use the same reviewed App Maker tooling for connected preparation and offline
source selection. The example below uses the application's existing
`setup.toml` to discover its Platform, Domains and Extensions. Run it from the
application root. It calls the maker tooling recorded in `maker.lock`, the way
the check workflow does, so an adopted application does not run its frozen
copies under `scripts/`:

```sh
tools=$(./bilibi tooling)
export BILIBI_TOOL_APPLICATION_ROOT=$PWD

python3 "$tools/scripts/nightly_mirrors.py" --mirror-dir "$HOME/bilibi-mirrors" \
  --origin-prefix https://github.com/BelimbingProject/ sync --recipe setup.toml

python3 "$tools/scripts/nightly_mirrors.py" --mirror-dir "$HOME/bilibi-mirrors" \
  --origin-prefix https://github.com/BelimbingProject/ run -- \
  python3 "$tools/scripts/recipe.py" materialize
```

`./bilibi tooling` installs that tooling if it is missing, so run it while the
builder is still connected.

Every mirrored repository must live under the one `--origin-prefix`. A
composition that takes the Platform from one owner and a Domain or Extension
from another is not supported yet: `sync` rejects its recipe, and `run` cannot
reach the other owner's repositories.

Pass `--extra repo-name` to sync a repository outside the composition, such as
the application or tool source.

`sync` exits nonzero if any repository fails to refresh but keeps its previous
refs; treat that exit as a warning if your scheduler should build from the last
good mirror. It retries a failed fetch or clone with backoff, except when the
origin refuses access or has no such repository.

`run` holds a shared lock until its command exits, and `sync` waits for running
commands to finish. If they have not finished after `--lock-wait` seconds (600
by default), `sync` names the lock file and exits nonzero without refreshing
anything. `run` needs a mirror directory that `sync` has created. A missing
mirror or pin during an offline run is an error; Git does not retry upstream.

This is a Git transport restriction, not general network isolation. Keep the
builder's existing container network policy for Cargo, npm, and other programs.
The application still owns the schedule, composition, signing, and deployment.

The recipe still records the canonical HTTPS origin and exact source commit.
The local path is only a transport rewrite and is not saved in the recipe.
