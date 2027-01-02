# Bilibi app maker

The Bilibi app maker is the starting copy for your own application built on Bilibi. For example, you can combine the Bilibi Platform, Finance and your own private Extension in one application. The application records the exact versions of these parts, so you can release it to your servers and take Bilibi updates later.

**Status:** version 0.1, in active development.

## What the app maker does

The Platform has two layers of shared modules for the application you want to build. Base has no business logic: it is the plumbing, such as sign-in, permissions and audit, so every application includes it. Core holds the modules that deal with business records, such as companies, people and products. Because every business is unique, Core modules are on demand: you take only the Core modules that the Domains and Extensions in your application use. A Domain is one business area, such as Finance, whereas an Extension adds your own features. See [ADR 25](https://github.com/BelimbingProject/bilibi/blob/main/docs/architecture/decisions/25-core-modules-on-demand.md) for the reasoning.

This is where the Bilibi app maker comes in. It takes the Platform and the Domains and Extensions you choose, links only the Core modules they use, and records the exact version of every part. It then builds your application into the smallest footprint possible, with no bloat. You get an application that serves exactly what you need, and you can release the same versions to your servers.

## When to use it

Use Bilibi app maker to run your own Bilibi on your servers. For developing and contributing to Bilibi, use the [Platform repository](https://github.com/BelimbingProject/bilibi). 

> [!NOTE]
> In your application, replace this introduction and **Start here** with your own introduction. The linked guides describe your application as they are.

## Start here

1. Clone the maker into a folder named after your company. Bilibi uses the folder name for the first local company. To choose another name, put `BILIBI_DEV_COMPANY=Acme` in `.env` before the first start.

```sh
git clone https://github.com/BelimbingProject/bilibi-app-maker Acme
cd Acme
./bilibi setup
./bilibi start
```

Your copy opens at `https://bilibi.localhost`. If you run more than one Bilibi on this computer, give each its own name with `BILIBI_DEV_HOST=<name>.localhost` in `.env` beside `./bilibi`; see [Settings](docs/guides/settings.md).

Leave `./bilibi start` running; it rebuilds when the code changes. Refresh the browser to see the change. Run `./bilibi update` any time, including in another terminal while start is running, to bring your application and sources to their saved commits. After the one-time adoption below, it first moves `maker.lock` to the newest maker and lists the maker commits, so you can publish that change in a pull request.

Setup records the official maker in `maker.toml` and `maker.lock`, then prepares sources and prerequisites such as Rust, PostgreSQL and Node. It does not build, start services or migrate a database. Repeated setup uses the same lock; `./bilibi update` deliberately takes newer maker and application versions. The first start builds Bilibi, so it takes a while. On the first start, Bilibi opens in your browser at the sign-in page. Later starts print its address. The sign-in page fills in `admin@example.test` for a new copy. The initial password is `bilibi-dev`. Existing copies keep their accounts. If you skip the business features, you start with the Platform alone.

2. Add the business features you want. A Domain is one business area, such as Finance; an Extension adapts or connects one. The first `./bilibi start` lists them, with a line about each, before it builds anything. Move with the arrow keys and tick with space, or type an item's number, then press Enter to add them. Enter with no ticks skips this step. Press `q` to cancel the start. To see the list again later:

```sh
./bilibi choose
```

If you know the name, add it from another terminal. A running copy rebuilds automatically. If it is stopped, run `./bilibi start` after adding the feature.

```sh
./bilibi add finance
```

The first start, `./bilibi choose` and `./bilibi add finance` use the Domain revisions in `composition/catalogue.toml` for the supplied Platform. If you move to another Platform commit, new additions follow their default branches. A command with an explicit commit always uses that commit.

With the supplied Platform, **Administration › System › Software** shows the same pins and an `add` command for each available Domain.

You can also let Claude or Codex run these commands for you. The assistant shows what each command will do, and you confirm before anything changes: see [Working with an AI assistant](docs/guides/ai-assistants.md).

3. Make it yours. Your application gets its own private repository on GitHub, for example `your-company/my-bilibi`. Before you push, choose your application's licence. A private application usually starts with `Copyright (c) <year> <owner>. All rights reserved.` in its root `LICENSE`; an open-source application should use a licence you choose. The maker's MIT licence is not your application's licence, so keep it separately. If your copy still has a root `LICENSE` (you cloned the maker directly), move it with:

```sh
mkdir -p licenses
git mv LICENSE licenses/bilibi-app-maker.txt
```

Put your chosen licence text in the root `LICENSE`, then save it as a commit so the push below carries it:

```sh
git add LICENSE licenses
git commit -m "Set application licence"
```

Then make the repository yours with one command. It needs the [GitHub CLI](https://cli.github.com/) (`gh`), signed in with `gh auth login`:

```sh
./bilibi own your-company/my-bilibi
```

```text
Step 1 of 3: your repository your-company/my-bilibi on GitHub
  $ gh repo create your-company/my-bilibi --private
Step 2 of 3: point origin at your repository and keep the maker as upstream
  $ git remote rename origin upstream
  $ git remote set-url upstream https://github.com/BelimbingProject/bilibi-app-maker.git
  $ git remote add origin https://github.com/your-company/my-bilibi.git
  $ gh repo set-default your-company/my-bilibi
Step 3 of 3: push main to your repository
  $ git push --set-upstream origin main
```

Each step prints the command it runs, so you can see what happened. If `your-company/my-bilibi` already exists and is empty, `own` uses it instead of creating it; if it already has commits, `own` stops, so nothing there is overwritten. `gh repo set-default` matters more than it looks: without it, `gh` would open your later pull requests against the maker. If a step fails, fix the cause it shows and run the same command again; it finishes the remaining steps.

`own` is for a fresh clone. If `origin` already points somewhere other than the maker, it changes nothing and prints the commands to connect your repository by hand.

Now adopt the maker's shared tooling, and push that too:

```sh
./bilibi setup
git add bilibi maker.toml maker.lock
git commit -m "Adopt versioned shared maker tooling"
git push
```

Your folder now has two remotes. `origin` is your application, where you push. `upstream` is the maker. `./bilibi update` is the one command that keeps you current: it takes the newest maker (recorded in `maker.lock`, or merged into an application that still carries copied maker files) and moves the Platform to its newest recommended release, all through one pull request. See [Take maker updates](docs/guides/maker-updates.md).

> [!WARNING]
> Clone the maker as shown. A copy made any other way, such as a downloaded ZIP file, has none of the maker's history. First setup requires a Git checkout and verifies retained managed scripts against official maker history. Customized managed scripts need an explicit port before setup can continue.

4. Check and release the versions you tested. Commit and push changes in each part's own repository first. Check uses supported installed Node, with automatic private fallback; GitHub builds releases with pinned tools. Check creates a temporary database on your local PostgreSQL 18 server. If you set `DATABASE_URL`, [supply a separate empty database](docs/guides/releasing.md#check-database).

```sh
./bilibi check
./bilibi release
```

Check asks about each part with new commits. Say yes to use them and save the build record only after all checks pass, or no to build its saved version. Commit the successful build record and merge it into your application's default branch. Release then suggests the next `app-vX.Y.Z` version (separate from the Platform `vX.Y.Z` and each Domain/Extension's own version), pushes an annotated tag whose UTC date identifies the release, waits for GitHub to build exactly those reviewed versions, publishes the release, and prints the file to upload on each server's Software page. The package records that date with the application tag for the status bar, which shows the plain version (`v1.2.4`) and its release date in the tooltip. [Release your application](docs/guides/releasing.md#release-your-application) and [Install a release](docs/guides/installing.md#install-a-release) explain each step.

## Guides

- [Settings](docs/guides/settings.md): local addresses, databases and settings for each instance.
- [Running your application](docs/guides/running.md): requirements, workspace, commands and commit safeguards.
- [Releasing your application](docs/guides/releasing.md): build, check and release your application.
- [Installing a release](docs/guides/installing.md): put a tested release on Staging and Production.
- [Working with an AI assistant](docs/guides/ai-assistants.md): `./bilibi mcp` lets Claude or Codex run your application's commands on your computer, with a preview and your confirmation before each change. It is separate from the `/mcp` inside a running Bilibi, which does business work.
- [Private sources](docs/guides/private-sources.md): `./bilibi connect-private-sources` lets checks read your private Domains and Extensions.
- [Local source mirrors for nightly jobs](docs/guides/nightly-mirrors.md): keep bare Git mirrors of your sources, so a scheduled build resolves its pinned commits without reaching GitHub.
- [Connecting servers](docs/guides/connecting-servers.md): `./bilibi connect-servers` lets your servers read a private application's releases without a token that expires.
- [Nightly profile](docs/guides/nightly-profile.md): `nightly.toml` holds a scheduled build's own choices, such as its tag name and time zone, with no secrets.
- [Warm a nightly build](docs/guides/nightly-warm.md): fill the Cargo and npm caches from the saved composition before an offline build.
- [Taking maker updates](docs/guides/maker-updates.md): `./bilibi update` takes the newest maker and Platform in one pull request (`maker.lock`, going back, one-time adoption, recovery).
- [Application repositories](docs/guides/about.md): where changes belong and what the maker provides.

## CI runners

The workflows use GitHub-hosted runners by default. To use a self-hosted runner, set the repository or organization variable `BILIBI_RUNNER` to its runner label, for example `self-hosted`. Every job uses that label. Without the variable, each job keeps its GitHub-hosted default.

Use a Linux x86-64 runner with Docker installed and available to the runner user. The check job starts a disposable PostgreSQL 18 service container, so the runner must be able to pull `postgres:18` and reach its published localhost port. GitHub Actions removes the container after the job. No sudo or PostgreSQL server installation is needed on the runner.

For the build and check, install Git, curl, rustup, a C compiler, binutils (`objdump`), the PostgreSQL client (`psql`), Python 3 with `venv`, and `/usr/bin/time`. The runner also needs network access to GitHub and the tool and package downloads used by the build. See [Build requirements](docs/guides/releasing.md#build-requirements) for the pinned tools and native prerequisites.

Only run trusted code on a self-hosted runner: pull requests can run workflow code with the runner user's access to the machine and Docker.

## File length

CI warns about a Rust file over 800 lines that is new or got longer in your pull request. It fails only when the pull request body gives no reason for a listed file.

- Under `## File length` in the pull request body, add one line per listed file: `<path>: keep: <reason>` or `<path>: split: <what was split along which responsibility>`.
- Split by responsibility (one screen, one job), never by line count and never into `part1`/`part2`.
- Run `python3 scripts/file-length-ratchet.py` to see the list locally; it compares your branch with `origin/main`.
- Files under `fixtures/`, `examples/`, `migrations/` and `generated/` are skipped.
- CI runs it as `.github/workflows/file-length.yml`; editing the body re-runs it. The same script is copied unchanged from the Bilibi Platform into every Bilibi repository.

### Local build history

`./bilibi builds` prints the recent build, check, package and release attempts as a pipeline: newest first, one row per run, one column per step. A step that failed is marked with its compiler error codes. Under each table, a line gives the usual time of every step (the middle value of the last ten good runs of that kind, once there are three), and a step that took more than twice its usual time is marked `!`. The last line says when the last good build was and how the newest one went; `./bilibi status` prints the same line.

Pass a run ID or unique prefix (`./bilibi builds <id>`) to inspect one run, or `./bilibi builds --compare <id1> <id2>` to compare two runs across sources, configuration, hardware constraints and stage timings. Add `--json` to the list or to either of those forms for structured output.

`./bilibi builds --html` writes the same grid to one file, `.local/build-reports/builds.html`, with a coloured cell and a small bar for every step. The file has no script and loads nothing from the network, so you can open it in any browser or send it as it is. It is rewritten each time.

App Maker writes compact run and stage metadata to `.local/build-history.sqlite3` in the application checkout and keeps large Cargo timing HTML reports and optional trace logs on disk under `.local/build-reports/` (override with `BILIBI_BUILD_REPORTS`). Report retention is bounded independently of job log retention (`BILIBI_BUILD_HISTORY_KEEP_REPORTS`, default `20` runs, and `BILIBI_BUILD_HISTORY_MAX_REPORT_BYTES`, default `256 MiB`).

Each run records trigger and runner type, Platform/Domain/Extension/Maker commits, configuration and lockfile digests, target/profile/toolchain identity, CPU and memory visible to the build, Linux affinity and cgroup CPU/memory/swap limits, start-of-build CPU clock snapshots and hardware-reported maximum clocks when available, disk free/used space and bounded target/cache/artifact sizes, and per-stage elapsed time, UTC start/end timestamps, CPU user/system time, peak RSS, cgroup peak memory, child block I/O and size deltas. Peak RSS is not total concurrent build memory. CPU clock snapshots are not averages under load. Unavailable metrics are recorded as `null` (unknown), never zero. A run with no final status may still be running or may have been interrupted.

Cargo stages (`clippy`, `compile-release`) record compiled vs reused (`fresh_units` / `dirty_units`) unit counts, distinct compiled packages and targets from Cargo timing reports, and the first dirty fingerprint reason when available. Set `BILIBI_BUILD_TRACE=1` when diagnosing a bottleneck to save full Cargo fingerprint trace logs beside the timing HTML report. Build, package, verification, signing and deployment outcomes stay distinct and link release tags, `SHA256SUMS` digests and `.proof.json` filenames when present.

The history stores no command arguments, source repository URLs, connection strings or raw compiler log text. Rust compiler error codes and Clippy lint names are recorded separately so a Rust type error during Clippy is distinguished from a Clippy lint; other failures keep their stage and exit code. History does not replace signed release records and is not release authority. Set `BILIBI_BUILD_HISTORY=off` to disable it, or point that variable at a local database file to keep history across disposable checkouts. Do not use a shared-network filesystem. Collection failures do not change a build outcome.

## Rerunning failed PR jobs

The author of an open pull request can comment `/rerun-failed RUN_ID`, replacing
`RUN_ID` with the number in the failed workflow run's URL. The run must be a
pull-request workflow for the PR's current head; GitHub limits reruns to 30 days.
The command reruns the failed jobs and their dependent jobs.
