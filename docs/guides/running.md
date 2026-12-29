# Running your application

Run your application on your own machine with `./bilibi start`.

## Run an existing application

Clone your application's repository, prepare it, then start it:

```sh
./bilibi setup
./bilibi start
```

Setup works with or without an AI agent. On its first run in a legacy copied-tooling application it verifies the copied scripts, creates `maker.toml` and `maker.lock`, then prepares prerequisites. An application that already has a lock, including a fresh clone, uses that exact maker commit. Setup obtains missing sources, installs commit safeguards and prepares missing prerequisites. It does not build, start services or migrate a database.

Start also prepares anything missing before running the existing development launcher. Bilibi opens in your browser at the sign-in page when it is ready; use the account shown. A new copy starts with `admin@example.test` and password `bilibi-dev`. Existing copies keep their accounts, including `ai@agent.my` on earlier development copies. If no browser opens, open the address the launcher prints. Set `BILIBI_OPEN_BROWSER=0` to stop it opening. Local HTTPS may need manual trust. With no mail relay, look for password reset emails in `sources/platform/.local/mailbox`.

Use Ubuntu, Debian, Arch Linux or Omarchy, including Ubuntu or Debian on WSL2. You need Git, Bash, Python 3.11 or newer, network access and installation privileges. Setup may ask for your sudo password. Ubuntu 22.04 and Debian 11 ship older Python; install Python 3.11 or newer as `python3`, or use Ubuntu 24.04 or Debian 12.

On Arch and Omarchy, setup installs missing prerequisites with pacman and performs a full system upgrade before installing packages. It uses rustup for the pinned Rust toolchain and uses your installed stable Node 22 or newer and working npm for local development, or downloads the checked private Node 24 archive automatically if they are unavailable or unsupported. The same selection applies on Ubuntu and Debian. Zig stays pinned. PostgreSQL must be version 18. An installed Zig version that differs from the recipe stops setup with the required version. Node selection changes only the command environment, never global Node or npm. The Platform's scripts prepare the remaining development tools, including cargo-watch. See [Releasing your application](releasing.md#build-requirements) for the exact pins.

## Your workspace

```text
my-bilibi/                         # application Git repository
├── bilibi                         # standalone stable bootstrap
├── maker.toml                     # shared tooling source, after adoption
├── maker.lock                     # the maker commit every command and CI runs
├── setup.toml                     # URLs and exact component commits
├── composition/
│   ├── manifest.txt               # saved component identity
│   └── Cargo.lock                 # saved application dependency lock
├── scripts/                       # frozen legacy copy after adoption
├── sources/                       # ignored, valuable editable clones
│   └── platform/                  # independent Platform Git repository
│       └── apps/
│           ├── domains/finance/   # independent Domain Git repository
│           └── extensions/        # optional independent Extension clones
├── build/                         # ignored outputs and caches
└── .local/                        # ignored workspace state
```

| Change | Repository to commit in |
| --- | --- |
| Application versions, manifest, lock, automation and documentation | Application root |
| Platform source and its unmounted generated composition | `sources/platform/` |
| Domain or Extension source | That component's own Git root |
| Build outputs, caches, keys, runtime data and local state | Never commit |

**Keep `sources/`: these are working repositories, not disposable build output.** Domains and Extensions remain ordinary nested clones at their existing Platform mount paths. They are neither submodules nor source symlinks. Older Platform launchers use an ignored `sources/platform/target` output link pointing into `build/target`; setup refuses to replace an existing target path.

`./bilibi status` shows every Git root, branch, local change and difference from the saved versions. Start and status show one line when parts have new commits since the last build. Startup runs your local branches and edits. It does not update `setup.toml` or describe an older build record as the running development version.

The Platform keeps its existing runtime locations: `.local/dev` contains development keys, `.local/postgres18` contains the private development database, and existing media and configuration paths remain unchanged. Environment variables retain their existing meaning. Workspace `.local/` contains command coordination and temporary build checkouts and record candidates; runtime data is not moved there.

## Commands

Run commands from the application's root folder. `./bilibi help` shows the same list. Your branches, staged files and uncommitted edits are always kept.

| Command | What it does | When to use it |
| --- | --- | --- |
| `./bilibi start` | Installs anything missing, fetches the sources, runs the application, and opens it in your browser | Every time you want to run your application |
| `./bilibi own <owner>/<name>` | Creates your private GitHub repository (or uses an empty one), makes it `origin`, keeps the maker as `upstream`, sets the `gh` default and pushes `main` | Once, in a fresh clone; see "Start here" in [README.md](../../README.md#start-here) |
| `./bilibi choose` | Lists the official Domains and Extensions that are not added yet, with a line about each. Tick the ones you want and press Enter to add them and start the application. | When you want business features but don't know their names. The first `start` offers it too. |
| `./bilibi add <name>` | Adds a Domain or Extension, such as `finance`. You can also paste the `add` command that the Software page shows, or add your own private one with `--kind`, `--source` and `--commit`. | When you want a new business feature. A running copy rebuilds automatically. |
| `./bilibi start --background` | Runs the application as a background job instead of in your terminal. It installs nothing; when a tool is missing it asks you to run `./bilibi setup`. A second start reports the run that already exists. | When you want your terminal back, or an AI assistant starts the application |
| `./bilibi stop` | Shows which process it will stop, asks, then stops this copy and no other. Data is kept. `--yes` skips the question. | When you want to stop a run from another terminal |
| `./bilibi logs [<job>]` | Shows the end of the output from the background run, or from one background job, with credentials removed | When a start or a check did not do what you expected |
| `./bilibi jobs` | Lists the background jobs in this copy and how each one ended | After a long command, or after reconnecting an AI assistant |
| `./bilibi insight` | Measures processor and memory use of the running application, disk use and database size, and lists recent errors. A figure it cannot measure says why. | When the application feels slow or the disk fills up |
| `./bilibi status` | Lists the Platform, Domains and Extensions, with their branches, your uncommitted changes, and any difference from the saved versions | When you want to see what you have changed |
| `./bilibi update` | Gets your team's changes and restores the saved source versions, then takes the newest maker (`maker.lock`, or merged maker files without it) and moves the Platform and the official Domains and Extensions to the newest recommended release. It lists the maker commits, database migrations and upgrade notes for agents first, then opens one pull request. `--back` or `--to <commit>` picks an earlier maker and leaves the Platform where it is. | Before you start work, and when the maker or the Platform has a new release; see [Take maker updates](maker-updates.md) |
| `./bilibi pin` | Asks about new commits, then saves your choices in `setup.toml` and `composition/` together, without building or testing | When you want an added Domain or Extension saved now and will check later |
| `./bilibi check` | Asks about new commits, builds and tests against an empty test database, then saves your choices if it passes. | Before a release |
| `./bilibi release` | Suggests the next version, pushes its tag, waits for the GitHub build, publishes the release, downloads and checks the archive, and prints what to upload on the Software page. Refuses uncommitted files, a record without a successful check, a copy behind the default branch, or a default branch whose check for this commit has not passed. | After check passes and the record is merged |
| `./bilibi connect-private-sources` | Creates a GitHub App that can only read the private Domains and Extensions in `setup.toml`, stores it in your application repository, and opens its install page | Once, when your application first uses a private source; see [Private sources](private-sources.md) |
| `./bilibi connect-servers --server <user@host>` | Creates a GitHub App that can only read your private application repository, opens its install page, and puts it on each server | Once, before the first install from a private application repository; see [Connecting servers](connecting-servers.md) |
| `./bilibi setup` | Transitions copied tooling once, then prepares sources and prerequisites with `maker.lock`; no build, start or database migration | First preparation and safe reruns |
| `./bilibi <command> --preview` | Says what `start`, `stop`, `add`, `update`, `pin`, `check` or `release` would do, and changes nothing | Before a command you are unsure about |
| `./bilibi mcp` | Serves these commands to Claude or Codex on this computer | Your AI app starts it; see [Working with an AI assistant](ai-assistants.md) |
| `./bilibi help` | Shows the command list | Any time |

`./bilibi new` belongs to the Platform repository. In an application repository, you already own the application recipe.

Run `./bilibi update` to receive changes published to your application branch. It restores `sources/` to the commits saved in the updated `setup.toml` and restores the saved dependency lock. **Check asks before saving new versions.** Update refuses real edits, staged files, untracked files and unpushed commits, and prints the affected path and next step. It can replace verified generated composition files. It never stashes your work or forces a checkout. An application branch needs a remote upstream; source commits must be published to their declared `origin`. When the maker or the Platform has something newer, the same command then opens one pull request for it, which needs your default branch, `origin` on GitHub and the GitHub CLI (`gh`); see [Take maker updates](maker-updates.md).

## Choose business features from a list

The first time you run `./bilibi start` in a new application, before it installs or builds anything, it lists the official Domains and Extensions with one line about each:

```text
Domains:
> [ ]  1. People (people) - Employment, attendance, leave, claims, skills, ...
  [ ]  2. Finance (finance) - A company's bookkeeping: the ledger, bills and ...
```

Move with the up and down arrows (or `j` and `k`) and press space to tick an entry, or type its number. Enter adds the ticked entries. Press Enter with none ticked to skip. Press `q` or Escape to cancel without starting the build. The next start offers the list again. Each ticked entry is added exactly as `./bilibi add <id>` adds it, so the same checks and refusals apply, and start then carries on with them.

The list comes from the Platform's `catalogue.json`, the same list the **Software** page shows. Entries already in `sources/platform/apps/` are left out. Start offers the list once, and only when nothing has been added or saved yet. Run `./bilibi choose` to see it again at any time; it adds what you tick and then starts the application.

Without a terminal, such as in CI or when an AI agent runs the command, nothing asks a question. `./bilibi choose` prints the list and the `add` command to use, and adds nothing. Start prints a one-line hint and carries on.

## Add a Domain or Extension by name

Run the command from **Administration › System › Software** in your application folder. For the starter Platform, `./bilibi add finance` uses the commit in `composition/catalogue.toml`. To choose a different revision, specify its source and commit.

```sh
./bilibi add finance --kind domains --source https://github.com/BelimbingProject/bilibi-dom-finance --commit <recommended-commit>
```

Give all three flags together. The commit must be a full lowercase 40-character ID. The source can also be your own private repository: give its HTTPS address without a user name or token, and `add` reads it with the Git sign-in your computer already has. A private part is mounted but not saved for release until you run `./bilibi pin` or `./bilibi check`; [Working with an AI assistant](ai-assistants.md#add-your-own-private-extension) walks through it. Finance mounts at `sources/platform/apps/domains/finance`; Extensions mount at `sources/platform/apps/extensions/<id>`. Without these flags on a different Platform revision, `add` uses the default branch.

An existing checkout at the requested commit keeps its branch and edits. If it is at another commit, `add` refuses and prints the requested commit and fetch/checkout steps. Save your work before following those steps. A different origin, occupied path or mismatched component descriptor also causes a refusal. If a new clone lacks the requested commit, it stays available for inspection and the message explains how to retry. Start the application if it is stopped, then commit and push your component work before `./bilibi check` saves your choice.

Repeated setup does not fetch existing clones, so an unavailable remote cannot discard or block work already present. It never resets, cleans, switches or removes an existing checkout. A saved-version mismatch prints the path and next action. Check stops for uncommitted edits, except for verified generated composition files. It builds saved commits in separate checkouts. GitHub uses only the committed build record.

## Commit safeguards

Setup installs a repository-local Platform pre-commit hook that runs its own `scripts/discover-modules.py --check`. This rejects staged mounted composition and foreign path packages in the Platform lock. The application pre-commit hook validates the staged recipe, manifest and lock together; its application lock is allowed in Git. CI also validates the saved set because local hooks can be bypassed.

An existing executable pre-commit hook is preserved as `pre-commit.before-bilibi` in the same hook directory and runs first. Its failure stops the commit. Installation is repeatable. The guard finds its repository when it runs, so renaming or moving a checkout does not break it; an unmodified guard from an earlier release is replaced in place, while your own edits to an installed guard are left unchanged with a recovery message. It does not change `core.hooksPath` or global Git configuration. Tracked or symlink hooks, and hook directories outside this repository, are refused so setup cannot rewrite source files or shared hooks. For a shared hook path, configure a local hook directory (for example `git config --local core.hooksPath .git/hooks` in an ordinary clone), copy the hooks you want to retain there, inspect their relative-path assumptions, then rerun `./bilibi setup`. For a symlink hook, copy its target into that local directory as an ordinary executable first.

## Daily maker and application updates

After [one-time shared-tooling adoption](maker-updates.md#first-setup-and-migration), every command runs the maker commit recorded in `maker.lock`. `./bilibi update` first lists the maker commits between that record and official maker `main`, installs the newest one, updates your application and its saved component set, and moves the Platform to its newest recommended release. It commits the new `maker.lock` and the new saved versions on a branch and opens one pull request for you to review, as [Publishing a maker update](maker-updates.md#what-update-does) shows. Local edits or unpushed commits stop it with recovery guidance.

## Where to go next

[Settings](settings.md) explains addresses and databases. [Working with an AI assistant](ai-assistants.md) lets Claude or Codex run these commands for you. [Releasing your application](releasing.md) covers saving versions and publishing.
