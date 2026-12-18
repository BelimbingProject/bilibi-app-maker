# Local source mirrors for nightly jobs

Use the same reviewed App Maker tooling for connected preparation and offline
source selection. The example below uses the application's existing
`setup.toml` to discover its Platform, Domains and Extensions:

```sh
python3 scripts/nightly_mirrors.py --mirror-dir "$HOME/bilibi-mirrors" \
  --origin-prefix https://github.com/BelimbingProject/ sync --recipe setup.toml

python3 scripts/nightly_mirrors.py --mirror-dir "$HOME/bilibi-mirrors" \
  --origin-prefix https://github.com/BelimbingProject/ run -- \
  python3 scripts/recipe.py materialize
```

Pass `--extra repo-name` to sync a repository outside the composition, such as
the application or tool source. A run takes a shared lock while it resolves
sources. To refresh then use the last good copy after a failed fetch, handle
the sync command's nonzero exit explicitly in the scheduler; it never discards
a usable mirror on an unsuccessful fetch. A missing mirror or pin during an
offline run is an error; Git does not retry upstream.

This is a Git transport restriction, not general network isolation. Keep the
builder's existing container network policy for Cargo, npm, and other programs.
The application still owns the schedule, composition, signing, and deployment.

The recipe still records the canonical HTTPS origin and exact source commit.
The local path is only a transport rewrite and is not saved in the recipe.
