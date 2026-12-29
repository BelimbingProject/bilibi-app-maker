# Releasing your application

Check the versions you want to use, then release the saved build record to your servers.

## Check your versions

For example, fix Finance in `sources/platform/apps/domains/finance`, then commit and push it to `origin`. After the first local start, run the check in a second terminal.

```sh
./bilibi check
```

Check compares each local Platform, Domain and Extension checkout with the last saved build record. For each part that changed, it asks:

```text
finance has new commits since the last build (abc1234 -> def5678). Build with them? (y/n)
```

Say **yes** to use those commits and save them, or **no** to build that part's saved version. You can choose separately for each part. A newly added part shows `not included` as its previous version. Your local branches stay where they are.

**Commit and push your source edits first.** Check stops for uncommitted edits or commits that cannot be fetched from `origin`. It allows only verified generated composition files in the Platform checkout. With no terminal, a changed part stops the command; `./bilibi check --yes` accepts all new pushed commits in a script.

When you accept a change, the command fetches a candidate from the declared HTTPS remotes without reusing local Git objects. It checks assets, resolves dependencies in the recorded builder and validates the record and lock. It builds and checks a separate checkout of that candidate, and only after the command succeeds does it replace `setup.toml`, `composition/manifest.txt` and `composition/Cargo.lock`. A failed candidate, compilation or check leaves the previous saved set intact. Release is allowed only when the current record matches the record from the last successful check; otherwise run `./bilibi check` first.

To save your choices now and test later, run `./bilibi pin`. It asks the same question, fetches the same candidate and replaces the same three files together, but it builds and tests nothing, so a release still needs a passed `./bilibi check` of that record. Pin is how a newly added private Domain or Extension gets into `setup.toml`.

Each source URL must use HTTPS without credentials and each commit must be a full lowercase 40-character ID. Domains and Extensions also need their declared `id`. Domains and Extensions are optional. Keep each part's `origin` at the URL in the saved record.

The release build excludes workspace packages under `fixtures/walkthrough`; they are proof programs, not application artifacts. Check still formats and lints all workspace targets.

Checks with no accepted changes restore the saved dependency lock. They do not choose new dependencies. The release workflow on GitHub always builds only the committed record, even if `--yes` is supplied. It never asks about local sources or updates the record.

### Check database

By default, each check creates a new database on the private PostgreSQL 18 server started by `./bilibi start`. It removes that database when the check finishes, even on failure.

If you set `DATABASE_URL`, provide a separate empty PostgreSQL 18 database in `BILIBI_CHECK_DATABASE_URL`. Check leaves the tables in a database you supply. Use a fresh name each time. For example, to keep a check database on the private server, run these commands from the application folder.

```sh
port=$(cat "${BILIBI_SOURCE_DIR:-sources}/platform/.local/postgres18/port")
name=bilibi_check_$(date +%s)
PGPASSWORD=bilibi createdb -h 127.0.0.1 -p "$port" -U bilibi "$name" &&
  BILIBI_CHECK_DATABASE_URL="postgresql://bilibi:bilibi@127.0.0.1:$port/$name" ./bilibi check
```

When you finish inspecting that database, remove it with `PGPASSWORD=bilibi dropdb -h 127.0.0.1 -p "$port" -U bilibi "$name"`.

`DATABASE_URL` remains your development connection and is never an implicit check target. Check refuses the same database or a database with existing tables or views. The boot check uses a Dev copy for loopback HTTP. Set `SETUP_CI_PORT` if the default check port, 38971, is occupied.

`BILIBI_SOURCE_DIR` overrides the source directory; `BILIBI_BUILD_DIR` still overrides outputs and caches. `CARGO_TARGET_DIR` overrides Cargo output. Use absolute paths outside editable sources for outputs. The native builder uses these paths directly. Record candidates use a separate checkout beside the build directory and share tools and compiler caches. Your editable sources stay untouched.

## Release your application

**Build in development or GitHub Actions; servers install the finished release.**

### Three version lines

An application uses three separate version lines, each belonging to its own repository:

| Line | Repository | Tag | Purpose |
| --- | --- | --- | --- |
| **Platform** | [`BelimbingProject/bilibi`](https://github.com/BelimbingProject/bilibi) | `vX.Y.Z` | Bilibi Base and Core modules |
| **Domain / Extension** | Each component's repository | `vX.Y.Z` (component's own) | One business area or integration |
| **Application release** | Your application repository | `app-vX.Y.Z` (e.g. `app-v1.2.4`) | The composed application built for your servers |

In Staging and Production, the status bar shows the plain version (`v1.2.4`) with a tooltip naming it as an application release and its release date. Dev keeps its working-build form, and a nightly build is labelled as a nightly rather than a release.

### Before your first release

Do these once, in your application repository's Settings on GitHub:

- Enable **release immutability**, so a published release can never be changed.
- Protect `main` and the `app-v*` tags (keep `setup-v*` protected if you have older releases) so only release maintainers can change them.
- Allow GitHub Actions to run.

Operator signing requires a saved Platform revision that includes the `scripts/lib/release-proof.py` signer introduced in [Platform PR #892](https://github.com/BelimbingProject/bilibi/pull/892). See [the maker recipe](../../setup.toml) for its current Platform pin.

Create a GitHub Actions environment named `release-signing`. Under **Deployment branches and tags**, choose **Selected branches and tags** and allow only tags matching `app-v*`. Store `BILIBI_RELEASE_SIGNING_KEY` only as a secret in that environment. Remove any repository or organization Actions secret of the same name exposed to this repository.
Generate a dedicated Ed25519 key in memory, save only its public half, and send the private half straight to GitHub:

```sh
set +x
BILIBI_RELEASE_SIGNING_KEY=$(openssl genpkey -algorithm Ed25519)
printf '%s\n' "$BILIBI_RELEASE_SIGNING_KEY" | openssl pkey -pubout > operator-release.pub
printf '%s\n' "$BILIBI_RELEASE_SIGNING_KEY" | gh secret set BILIBI_RELEASE_SIGNING_KEY --env release-signing
unset BILIBI_RELEASE_SIGNING_KEY
```

Keep `operator-release.pub` through a separate trusted channel and give it to each server's one-time `install-server.sh trust --operator-key` command.
Pin the workflow identity as `owner/repository/.github/workflows/release.yml` and copy the immutable repository number from GitHub Settings.
The private key exists only in the CI secret and release-job memory; never put it in a file, log, release archive or server.

```sh
sudo scripts/install-server.sh trust production --operator-key operator-release.pub \
  --repo owner/repository --repo-id 123456789 \
  --workflow owner/repository/.github/workflows/release.yml --minimum-tag app-v1.0.0
```

On your computer, sign in to GitHub with `gh auth login`, using an account that can publish releases and read the repository's settings. Release also needs Node.js 20 or newer with npm; `./bilibi setup` prepares it.

### Existing apps

After `./bilibi update`, migrate your application-owned workflows in the same reviewed change. Keep your application's source credentials, build and validation steps.

1. In [`check.yml`](../../.github/workflows/check.yml), use the maker's unsigned `app-release` artifact upload. Remove any signing step, signing secret input and operator-proof output from this reusable workflow.
2. In [`release.yml`](../../.github/workflows/release.yml), name the workflow `Release application`, trigger on `app-v*` tags (matching `^app-v[0-9]+\.[0-9]+\.[0-9]+$`), and use `app-v0.0.0-test` for manual dispatch. Copy the `sign` job after `build` and the `app-release` / `app-release-signed` artifact names. It runs on release tag pushes, uses the protected `release-signing` environment and signs the checked artifact with the signer bundled from the saved Platform. Remove any signing-secret pass-through from `build`.
3. Update the `release-signing` GitHub environment and tag protection rule to allow `app-v*` tags.
4. Copy the maker's `attest` job dependencies, condition, artifact selection, optional provenance step and availability output. In `draft`, depend on `sign` and `attest`, copy the same artifact selection and require either proof before creating the draft. Manual validation still uses the unsigned artifact.

### Release

After check succeeds, commit `setup.toml`, `composition/manifest.txt` and `composition/Cargo.lock` (an adopted application also has `maker.lock` committed, which check covers but never changes). Review that commit and merge it into the application's default branch. Then run one command from the default branch:

```sh
./bilibi release
```

Release walks you through every step and prints what it is doing:

1. **Checks your checkout.** It refuses a Domain or Extension that is added in `sources/` but not saved, because the release would leave it out. It also refuses any uncommitted file, a commit that is not on the remote default branch, a record that differs from your last successful `./bilibi check`, a copy that is behind the remote default branch, and a default branch whose **Check setup** run for this exact commit is missing, still running or did not pass.
2. **Suggests the next version.** For example, after `app-v1.2.3` (or an earlier `setup-v1.2.3`) it offers `app-v1.2.4`; the first release is `app-v1.0.0`. Press Enter to accept it, type another version such as `app-v1.3.0`, or type `no` to stop without changing anything.
3. **Pushes the tag** to `origin`. This starts the **Release application** build on GitHub.
4. **Waits for the build** and shows its link. The build takes a while. You can stop waiting with Ctrl+C; the build carries on, and `./bilibi release --tag app-v1.2.4` continues from where you left off.
   To decide about publishing later, run `./bilibi release --draft`: it stops here, with the built release waiting as a draft on GitHub, and `./bilibi release --tag app-v1.2.4` publishes it. An AI assistant always releases this way, so publishing is a second confirmation.
5. **Publishes the release.** It downloads every asset into `.local/releases/app-v1.2.4/`, checks each one against `SHA256SUMS` and GitHub's own digests, checks that the tag and recipe name this commit, and then publishes the draft with `scripts/publish.py`. GitHub must then report the release as immutable.
6. **Tells you what to install.** It prints the exact archive to upload, its SHA-256, and the steps on each server's Software page. [Installing a release](installing.md) explains those steps.

The printed instructions end like this:

```text
Install it on each server, Staging first, then Production:
  1. On the server, open Software. Set GitHub repository to your-company/my-bilibi and accept it
     (once per server; connect its repository-scoped GitHub App when the repository is private).
  2. Open Software -> Releases and upload this file:
       /home/you/my-bilibi/.local/releases/app-v1.2.4/bilibi-app-v1.2.4-x86_64-unknown-linux-gnu.tar.gz
     SHA-256 ..., checked against SHA256SUMS and GitHub.
  3. Review the versions it lists, then confirm the install with a fresh 2FA code.
```

**If the build fails,** release prints the link to the failed run and stops. If the fix needs no new commit, such as a missing secret, choose **Re-run all jobs** on that run, then run `./bilibi release --tag <the same version>` to continue. A fix that changes files needs a new commit, a new check and a new version.

**In a script,** name the version and confirm it up front: `./bilibi release --tag app-v1.2.4 --yes`. Without a terminal, release refuses to guess.

The application version belongs to your repository. It is separate from the Platform and Domain versions. Release never selects or commits source versions, and **never moves a published tag or replaces a published asset.**

An `app-vX.Y.Z-test` version runs the same build and checks, but stays a draft. Release prints how to delete the draft and its tag after testing.

### What happens on GitHub

**Release application** runs only for an `app-vX.Y.Z` tag whose commit is on the repository's default branch. It repeats the combined gates, checks the compiled program's reported composition, packages it, and signs every installable asset when `BILIBI_RELEASE_SIGNING_KEY` is configured. Each `.proof.json` sidecar uses the Platform's ADR 35 DSSE and Ed25519 format and binds the asset to this repository, immutable repository number, workflow, tag, kind and target. The workflow still asks GitHub for build provenance when that feature is available. A valid operator proof is sufficient when GitHub attestations are unavailable; without either proof the draft is refused. Only the draft job has `contents: write`; only the attestation job can request an identity token and write attestations. It uploads every asset and compares each digest with GitHub's recorded SHA-256. A rerun refuses an existing release instead of replacing its files.

Publishing is your own action, never the workflow's. This keeps an administration credential out of Actions: checking GitHub's immutability setting requires administration read permission, which `./bilibi release` uses through your own `gh auth login` session. It installs the locked `gh-axi` helper from `scripts/github-tools` under `.local/github-tools` the first time.

Every server checks the one proof policy pinned during setup before it unpacks or installs an asset. A GitHub-pinned server verifies build provenance from `.github/workflows/release.yml`; an operator-pinned server verifies the matching `.proof.json` offline against `operator-release.pub`. Downloads stay under `.local/releases/` until you delete them.

## What the release contains

| Asset | Purpose |
| --- | --- |
| `bilibi-app-v<version>-x86_64-unknown-linux-gnu.tar.gz` | The existing upload format: root-level `bilibi-web`, `manifest.txt`, `Cargo.lock`, `release.json`, `bundle.json` and `SHA256SUMS`. |
| `bilibi-installer-x86_64-unknown-linux-gnu` | The matching installer, outside the app archive. |
| `bilibi-server-tools.tar.gz` | The matching server installation script, libraries, service templates and waiting page. |
| `<installable asset>.proof.json` | The optional operator-key proof beside each application archive, installer and server-tools archive. |
| `recipe.json` | Application repository, `app-v…` tag and commit; every source URL and commit; Platform, Domains, Extensions, toolchain, builder, target and dynamic dependencies. |
| `builder-packages.txt` | The build host's installed package versions (pacman on Arch, dpkg on Ubuntu and Debian). |
| `publication.json` | The build run link, actual Rust, Node, Zig and cargo-zigbuild versions, and build host details. |
| `SHA256SUMS` | SHA-256 for every other release asset. The app archive has a separate checksum list for its payload. |

GitHub stores the signed provenance separately from the release assets. Servers verify each selected asset against that provenance, the application repository and `.github/workflows/release.yml` before they unpack or install it.

`release.json` includes both `reference` and `commit` for containers because the existing upload preview and installer result use those different names. Extension identities are recorded and checked against the program; the current Platform upload preview does not display Extensions.

`release.json` also records `setup.built_at`, the UTC instant when the archive was packaged, as `YYYY-MM-DDTHH:MM:SSZ`. The status bar reads it to show a nightly's build time (`build mmdd-hhmm`) instead of only its date. `package.py --built-at` fixes the value (the default is the current time), and the release workflow passes one value to both packaging and its determinism check so the same bytes package identically. Alongside `app-vX.Y.Z`, `package.py` accepts a `nightly-YYYY-MM-DD` or `nightly-YYYY-MM-DD-HHMM` tag for nightly builds.

## Build requirements

Only Linux x86-64 (`x86_64-unknown-linux-gnu`) is supported by this maker today. `rust-toolchain.toml` pins Rust 1.99.0. `builder.toml` pins Node 24.6.0, Zig 0.14.1 and cargo-zigbuild 0.24.1, including download checksums. PostgreSQL 18 runs natively for check.

Install the native prerequisites on Ubuntu or Debian: `sudo apt-get install build-essential binutils python3-venv curl postgresql-client-18`. PostgreSQL 18 packages may need the [PostgreSQL apt repository](https://www.postgresql.org/download/linux/ubuntu/). Run `./bilibi setup` to prepare the tools. Local setup, start and check use installed stable Node 22+ with working npm, matching the Platform asset package and locked dependencies. If unavailable or unsupported, they automatically select the checksum-verified Node archive (including npm) under the build directory. They never change global Node/npm. Rust, Zig and cargo-zigbuild retain their pins. An installed Zig or cargo-zigbuild mismatch still stops preparation.

Arch Linux and Omarchy are supported too. Run `./bilibi setup`; it installs missing native prerequisites with pacman, including rustup, build tools, Python and PostgreSQL 18. Node follows the same local selection policy; Zig keeps the exact version above, independently of Arch's rolling packages. If pacman offers a different PostgreSQL major, setup stops and asks for PostgreSQL 18 packages. Setup never creates a system PostgreSQL cluster.

Local commands and the GitHub release workflow both call `scripts/builder.sh`. That wrapper prepares native tools and records their actual versions and host packages. Internal artifact builds and CI always use the checked pinned Node archive, even when installed Node differs. Local check passes the internal `--development` option. Compiled binary hashes are bound to their build toolchain evidence; packaging requires pinned build evidence matching those bytes, and cannot relabel a local Node build after changing PATH. GitHub rebuilds the reviewed record before packaging. Cargo picks its own job count; set `CARGO_BUILD_JOBS` to limit it on a small machine. It keeps temporary compiler files under the build directory. The release workflow uses no containers; PostgreSQL runs as a disposable native cluster.

Cargo-zigbuild links release programs with Zig for `x86_64-unknown-linux-gnu.2.36`. This keeps the Debian 12 glibc baseline even when your computer uses newer glibc. We keep GNU Linux linkage to preserve the runtime libraries used by the Platform. Both release binaries are checked with `objdump`; any required glibc version above 2.36 fails the build. The recipe records the baseline, the actual required version and dynamic dependencies for each binary. Check the actual target server's libraries before promotion. Distributed programs do not use `target-cpu=native`.

To validate release packaging from a pull request, run the **Release application** workflow manually on that branch. It builds, checks, packages and attempts to attest an `app-v0.0.0-test` artifact without creating a Git tag on GitHub or publishing a release.

Archives have sorted entries, fixed modes, zero ownership, recipe-commit timestamps and no gzip timestamp. The workflow repackages the same program and compares every asset digest. This proves deterministic packaging. **The program is built from the recorded recipe; two clean compiler builds have not yet proved identical output bytes.** The workflow records the checked run time; compare a cold run with a later run that restores the cache. Cache keys include the source map, composition, toolchain and builder; cache hits still run every check.

## Where to go next

[Private sources](private-sources.md) covers access for checks. [Installing a release](installing.md) puts the tested archive on a server.

Read the Platform's [server installation guide](https://github.com/BelimbingProject/bilibi/blob/main/docs/server-install.md) for a fresh server and [Software guide](https://github.com/BelimbingProject/bilibi/blob/main/apps/base/software/README.md) for install and Undo. GitHub documents [immutable releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases) and the [asset digest API](https://docs.github.com/en/rest/releases/assets).
