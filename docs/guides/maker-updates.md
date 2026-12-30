# Taking maker updates

`./bilibi update` is the one command that keeps your application current. It gets your team's changes, takes the newest maker, and moves the Platform to its newest recommended release together with the official Domains and Extensions that go with it. Nothing reaches your default branch directly: everything it changes comes to you in one pull request that you review and merge.

Here is a normal morning for an application that has done the [one-time adoption](#first-setup-and-migration). Start from your default branch, such as `main`:

```sh
./bilibi update
```

```text
Maker 3f2a1c9e0b7d -> 8c41d07a95e2
Brings in 2 maker commit(s):
  8c41d07 Explain the build cache in setup output
  b19e4f2 Retry Platform downloads once
Compare: https://github.com/BelimbingProject/bilibi-app-maker/compare/3f2a1c9e…...8c41d07a…
Installed maker commit 8c41d07a…; tooling sha256 5d0e…
Updated application and restored saved source commits and composition. Run ./bilibi check to choose new versions.
Moves the Platform to its newest recommended release, with the official Domains and Extensions:

- Platform -> v0.3.0 (5b1c0e9d2a47)
- finance -> 0.3.0 (8d20f61ab3c4)
- shop_rules: not an official component, so it stays at 41ac9e07b2d5; its owner updates it using the upgrade notes below

The saved build record (setup.toml and composition/) is pinned to these versions. CI builds and tests them on this pull request.

## Database migrations

Installed sites keep their data: a migration converts the existing rows when the new version first starts, and none runs until you merge this and start or install it. Read each one before you merge.

### Platform

A apps/base/audit/migrations/0042_add_actor_kind.sql

### finance

No migration files change.

## Upgrade notes for agents

What changed in each Platform release this update crosses. Use them to update your own Domains and Extensions before merging.

### Platform v0.2.0
...
### Platform v0.3.0
...
Opened one pull request: Move the maker to 8c41d07 and move the Platform to v0.3.0. Review it, then merge it. After it merges, run ./bilibi update.
```

Notice what happened, in order. Before any new maker code ran, update listed the maker commits it was about to bring in, with a link that shows the full difference on GitHub. Then it installed that maker version, fast-forwarded your application to your team's latest pushed commit, and restored the Platform, Domain and Extension commits saved in `setup.toml`. Then it chose the newest recommended Platform and showed, for every part that moves, the database migration files it brings and the upgrade notes for agents from every Platform release it crosses, here v0.2.0 and v0.3.0. Last, it opened the pull request. The same migrations and notes are in the pull request, so you, or the agent you work with, can update your own Domains and Extensions there before merging.

Notice also what did **not** happen: nothing was built, no database changed, nothing from the Platform ran on your computer, and your default branch stayed as it was. CI builds and tests the new versions on the pull request, and a migration runs only after you merge it and start or install the new version.

## What update does

In order, `./bilibi update` does these things:

1. **Moves to the newest maker** (adopted applications). It downloads official maker `main`, lists the maker commits between your `maker.lock` and it, and installs that maker's tooling. An application that still carries copied maker files merges the maker's `main` into the pull request's branch instead, in step 5.
2. **Restores your team's changes.** It fast-forwards your application to the latest commit your team pushed and checks out the Platform, Domain and Extension commits saved in `setup.toml`. It refuses uncommitted or unpushed work and never stashes or discards it.
3. **Chooses the new Platform versions.** It reads the Platform catalogue, the list of releases that the Bilibi team publishes, and picks the newest Platform release. For each official Domain and Extension in `setup.toml`, it picks the newest release that supports that Platform release, preferring one the Bilibi team tested with it.
4. **Shows what the move does to stored data.** It prints the maker commits, the database migration files each moved part brings, and the upgrade notes for agents, before it changes a file. Installed sites keep their data: a schema change ships a migration that converts the existing rows, so read each listed migration before you merge.
5. **Pins and branches.** It writes the new versions into `setup.toml` and `composition/`, the same saved build record that `./bilibi check` writes, but without building. It creates a branch such as `maker-update-8c41d07` (named after the maker commit) or `platform-update-v0.3.0`, commits the Platform move and the new `maker.lock` on it, and merges the maker's `main` there if your application has no `maker.lock`.
6. **Opens one pull request** in your repository, pushes the branch to `origin`, and returns you to your default branch, unchanged. The description lists the maker commits, links to the same changes in the maker, and includes the migrations and the upgrade notes.

To start, your checkout needs no uncommitted work, `origin` must be your own GitHub repository, the GitHub CLI (`gh`) must be installed and signed in, and you must be on your default branch level with `origin`. An application without `maker.lock` also needs `upstream` to be exactly `https://github.com/BelimbingProject/bilibi-app-maker.git`. Otherwise `update` stops, changes nothing, and prints what to fix. When the maker and the Platform have nothing new, it restores your sources, says `Nothing was changed.` and needs no pull request, `gh` or default branch.

**Merge a pull request that merges maker files with a merge commit, not a squash.** A squash drops the link to the maker, and the next update brings the same changes in again.

Use `./bilibi update --preview` first to see this list for your copy; it changes nothing.

## Which kind of application

| | Adopted (has `maker.toml` and `maker.lock`) | Not adopted (still carries copied maker files) |
| --- | --- | --- |
| Maker | `maker.lock` moves to the newest maker; no maker files are merged | The maker's `main` is merged into the branch |
| Platform | Moves to its newest recommended release | Moves to its newest recommended release |
| Result | One pull request: the new `maker.lock` and the new saved versions | One pull request: the merged maker files and the new saved versions |

Both end in one pull request, and both leave your default branch alone until you merge it.

## Why maker.lock?

`maker.lock` is the one record of which maker version your application uses. Because the same file decides what runs everywhere, your laptop, a teammate's fresh clone, CI and the release build all run the same maker commit:

| Where | Which maker runs |
| --- | --- |
| `./bilibi start`, `choose`, `status`, `check`, `release`, `setup`, `add` | The commit in `maker.lock` in your checkout |
| A teammate's fresh clone | The commit in `maker.lock` they cloned; never the newest maker |
| The pre-commit hook | The commit in `maker.lock`, if it is already installed; otherwise the hook does nothing |
| CI and release (`./bilibi tooling`) | The commit in `maker.lock` in the commit being checked |
| `./bilibi update` | The newest official maker `main`, which it records in `maker.lock` in a pull request |

**Only `./bilibi update` moves `maker.lock`.** Check and release never rewrite it. A release tags the record together with `maker.lock`, so you can always see which maker built a release.

To enable operator-signed releases, also follow the [workflow migration for existing apps](releasing.md#existing-apps).

## Publishing a maker update

Because the new `maker.lock` arrives in a pull request, your team and CI keep running the old maker until you merge it, like any other application change. The pull request diff for `maker.lock` shows the new commit, the list of maker commits it brings in or removes, and the compare link. Reviewers can open that link to read every maker change, and CI checks the application with the new maker before anyone merges. Once it merges, teammates get the same maker from their next `./bilibi update`.

Until you merge it, a later `./bilibi update` finds the branch it already made and tells you to continue it or delete it, so an open pull request is never opened twice.

## Going back to an earlier maker

When a new maker version breaks something for you, go back to the maker you used before:

```sh
./bilibi update --back
```

This returns to the previous maker commit recorded in your application history. It lists the maker commits it removes, and the resulting `maker.lock` change goes through a pull request like a forward update. Choosing a maker by hand leaves the Platform where it is, so the pull request holds only `maker.lock`.

To choose an exact version, give its commit ID, at least 7 characters:

```sh
./bilibi update --to 3f2a1c9
```

**Going back uses the same checks as going forward**: the commit must be on official maker `main`, and it must support this bootstrap. Then tell the maker team what broke, so the next update fixes it.

## What the checks prove

We trust the maker because of how changes reach it: **official maker `main` accepts changes only through pull requests, and every maker pull request is reviewed before it merges.** Your application then reviews each `maker.lock` change in its own pull request. The bootstrap adds checks that keep the code you run equal to that reviewed code:

- It downloads only from `https://github.com/BelimbingProject/bilibi-app-maker.git` over HTTPS, and refuses a different `upstream` remote or a changed cache remote.
- It runs only commits that are on official maker `main`, never an unmerged branch.
- It checks the downloaded Git objects with `git fsck` each time it downloads.
- It installs each maker version into its own folder, in full, before running anything from it.
- It records a SHA-256 of the tooling files in `maker.lock`.

The SHA-256 is a fingerprint, not a signature. It proves that the installed files have not changed since they were installed from that maker commit, and it lets CI check that `maker.lock` names the same files. It says nothing about who wrote the code; that trust comes from review on maker `main` and in your application.

The maker versions live inside your checkout Git folder, at `git rev-parse --git-path bilibi-maker`. Ordinary commands compare the installed folder with the SHA-256 in `maker.lock` and run it without going online. Only `update`, the first setup without a lock, and the first run of a locked maker version on a machine download maker tooling. Repeated setup with installed tooling works offline and keeps its lock.

> [!WARNING]
> Git settings in your own configuration, such as a proxy or `http.sslVerify=false`, also apply to these downloads, just as they do for `git clone`. Do not point Git URL rewrites at servers you do not trust.

## When the Platform stays

Update never moves a part back, and it moves the Platform only together with its official Domains and Extensions. So the Platform stays at its saved commit, with a message saying why, when:

- it is already at, or past, the newest release, for example on an unreleased commit newer than the release;
- an official Domain or Extension in your application has no release for the new Platform yet;
- your saved commit is not in the history of the release, or the Platform comes from a repository that is not official.

Domains and Extensions that are not in the catalogue, such as your own, keep their saved commits. Their owners update them using the upgrade notes. When neither the maker nor the Platform has anything new, update says so and changes nothing.

## When the merge stops on a conflict

This happens only in an application without `maker.lock`. If the merge stops on a conflict, update stops on the new branch before pushing and lists the conflicted files. Keep what you need from both sides (for `setup.toml` and `composition/`, keep yours, which already holds the new Platform versions), run `git add --all` and `git commit --no-edit`, then run `./bilibi update` again. The message also prints the commands that undo the merge.

## If the pull request does not open

When the push or `gh pr create` fails, the branch stays on your computer, and the message gives the exact link to open the pull request yourself. After you fix the cause, switch to that branch and run `./bilibi update` again: it publishes the branch and opens the pull request without redoing the move.

## First setup and migration

Run `./bilibi setup` to prepare a new application or an older application with copied tooling. Without `maker.toml` and `maker.lock`, it first transitions to shared tooling, writes those files, then runs prerequisite setup. With a lock, it skips the transition and prepares with that exact commit, including in a fresh clone. If prerequisites fail after the transition, the files remain for inspection and a retry uses the same pin. Setup never selects a newer pin on a rerun; use `./bilibi update` for that. It does not build, start services or migrate a database. Review and commit `bilibi`, `maker.toml` and `maker.lock`, then push through the usual review process of your application. From then on, daily work uses `./bilibi update`.

For an older application with copied tooling, start from a **clean checkout** with no unresolved merge, and keep a copy of any work and runtime data first. Point `upstream` at the official maker (add it if it is missing):

```sh
git remote set-url upstream https://github.com/BelimbingProject/bilibi-app-maker.git
git fetch upstream main
git rev-parse upstream/main
```

Review that exact maker commit. Then install only its standalone bootstrap, keeping a copy of the old entry point in Git metadata:

```sh
git show HEAD:bilibi > .git/bilibi-before-adoption
git show upstream/main:bilibi > .git/bilibi-reviewed-bootstrap
# Inspect .git/bilibi-reviewed-bootstrap before executing it.
cp .git/bilibi-reviewed-bootstrap bilibi
chmod +x bilibi
./bilibi setup
git diff -- bilibi maker.toml
git add bilibi maker.toml maker.lock
git commit -m "Adopt versioned shared maker tooling"
```

These example `.git/` paths assume an ordinary clone; in a linked worktree, get each path with `git rev-parse --git-path <name>` instead. Publish the adoption commit through your normal review. Once it reaches your tracking branch and the checkout is clean, run `./bilibi update`.

First setup checks every retained maker-owned path under `scripts/` against the verified official maker main history. Both the Git blob and file mode must match an official version of that same path. Older copies, later official copies imported without merging ancestry, and officially retired files are supported. A managed path removed from application history without an official deletion precedent also requires an explicit port; setup must not silently restore behavior that the application deliberately removed.

A changed managed script stops setup before prerequisites, names the path and prints an inspection command. Port that behavior into application configuration or propose it upstream, then retry; setup does not guess how to preserve changed managed behavior. A failure in this check leaves application files unchanged.

Paths never present in official maker history are application-owned helpers: setup reports and retains them, along with their existing CI callers. There is no blanket permission to trust modified managed tooling. An old entry point cannot get a new updater by itself, which is why replacing it with the reviewed bootstrap is this one deliberate step. Reconcile any existing merge conflicts by hand first; do not reset the checkout to make adoption pass.

`setup.toml`, `composition/`, `builder.toml`, `rust-toolchain.toml`, `.env`, the product README and application source stay yours. Adoption leaves the copied scripts and workflows in place for inspection, but `./bilibi` no longer runs those scripts. Before removing any frozen copies, adapt your existing CI to obtain `tools=$(./bilibi tooling)`, set `BILIBI_TOOL_APPLICATION_ROOT` to the application root, and call managed scripts through `"$tools/scripts/..."`. Keep application-owned helpers at their application paths, and retain their callers, cleanup steps, source credentials and runner/cache choices. Review that CI change separately; copying generic maker workflows over application CI can lose application behavior. Do not merge maker `main` into an adopted application for routine tooling updates. Commands in a checkout without `maker.toml` or `maker.lock` still use local scripts until its first explicit `./bilibi setup`; that command opts into shared tooling.

## Failures and recovery

This workflow is for the current development stage, before production use. It does not deploy, migrate a database, stop a running app or roll back application data. Each failure says what stopped and what to do next:

- **Uncommitted, staged or untracked work** in the application or a component stops update and names the checkout. A `maker.lock` edited by hand counts: restore it with `git restore maker.lock`. Commit or stash it yourself, then rerun. Update never stashes, resets or discards your edits. It writes `maker.lock` and the saved versions only on its own branch, never in your working branch.
- **Unpushed or diverged application commits** stop the fast-forward. Publish or reconcile them yourself. Unpushed component commits are refused too.
- **A network failure** stops update before anything changes, and `maker.lock` stays as it was. Other commands keep working offline with the installed maker.
- **A step fails after the maker was installed**: the output shows the application and maker commits, `maker.lock` stays as it was and no branch is made. Fix the reported problem and rerun the same command.
- **An interrupted download or installation** is never used. Rerun the same command. Leftover `install-*` folders in the maker cache can stay for inspection.
- **A changed installed folder** is refused before anything runs. Move **only the folder named in the error** aside and rerun; the command installs it again from Git. Do not remove application sources, databases, keys or the whole checkout.
- **A `maker.lock` with a commit that is not on official `main`**, or a SHA-256 that does not match its files, is refused, and nothing runs. Restore it from your application history with `git restore maker.lock`, or choose a version with `./bilibi update --to`.
- **A wrong maker remote or an unsupported `maker.toml`** is refused. Inspect `git remote -v` and the configuration, and set it deliberately to the official BelimbingProject repository. Never use the obsolete `BelimbingApp` organisation.
- **A maker version that needs a newer bootstrap** (a different tooling format) is refused, and `maker.lock` stays as it was. A future protocol change comes with a reviewed bootstrap change.

## Older source layout

A workspace that still uses `build/platform` needs a separate, deliberate source-layout migration before adoption. Keep that directory, its Git history, local edits, keys and database, because in that layout `build/` is not disposable output. Move sources only after checking paths and stopping the processes of that workspace, then validate with separate disposable data. The updater does not guess how to move an older runtime.

## Where to go next

[Running your application](running.md) lists every command. [Releasing your application](releasing.md) explains how a release records the build and `maker.lock`.
