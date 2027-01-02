# Warm a nightly build

Fill the Cargo and npm download caches from the saved composition before an
offline build. Run it from the application root, after its sources are
materialized:

```sh
tools=$(./bilibi tooling)
export BILIBI_TOOL_APPLICATION_ROOT=$PWD

"$tools/scripts/builder.sh" "$tools/scripts/warm.sh"
```

`warm.sh` restores the saved build record, installs the UI assets with
`npm ci --ignore-scripts`, and fetches every locked Cargo dependency with
`cargo fetch --locked`. It does not compile, run tests, or change
`setup.toml` or `composition/`. It fills the Cargo and npm download caches and the
`node_modules` folder, so a following build does not need to download them
again.

It uses the composition in `setup.toml` and the target the maker supports. It
fetches no single Cargo `--target`, because an offline build can also resolve
crates that only another target uses. `CARGO_TARGET_DIR`, `BILIBI_BUILD_DIR`
and `BILIBI_SOURCE_DIR` keep their usual meanings.

To select new source pins, save them in the recipe and materialize them before
warming, for example with the tooling described in
[Local source mirrors for nightly jobs](nightly-mirrors.md):

```sh
python3 "$tools/scripts/nightly_mirrors.py" --mirror-dir "$HOME/bilibi-mirrors" \
  --origin-prefix https://github.com/BelimbingProject/ run -- \
  python3 "$tools/scripts/recipe.py" materialize
```

Warming only prepares caches; it does not make the network offline. Run the
build itself under the mirror runner and an offline Cargo/npm environment, for
example `CARGO_NET_OFFLINE=true` and `npm_config_offline=true`, and keep the
build host's container network policy for everything else.

The run is recorded in the local build history as `warm`, with the stages
`restore`, `install-assets` and `fetch-crates`. A failed stage stops the run
and keeps its exit code. Set `BILIBI_BUILD_HISTORY=off` to disable the record.
