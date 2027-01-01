# Nightly profile

A scheduled build makes a few choices that belong to your application, not to the maker: what its tags are called, which clock dates them, how many finished builds to keep. Put them in `nightly.toml` in the application root and review it like `setup.toml`. Your build script then reads the values from the maker tooling and carries none of them itself.

An application without scheduled builds needs no `nightly.toml`.

## The file

```toml
format = 1
repository = "YOUR-ORGANISATION/my-bilibi"

[tag]
prefix = "nightly"
timezone = "Asia/Kuala_Lumpur"

[build]
history = "nightly"
keep = 3
jobs = 12

[check]
postgres_image = "postgres:18.0-bookworm@sha256:<64 hex digits>"
```

| Key | Meaning | Needed |
| --- | --- | --- |
| `format` | The profile version. It is `1`. | Yes |
| `repository` | The application's repository, as `owner/name`. | Yes |
| `tag.prefix` | The first part of each tag: `nightly` gives `nightly-2026-12-31-0630`. | Yes |
| `tag.timezone` | The time zone that dates the tag. | Yes |
| `build.history` | The kind these runs are filed under in [local build history](../../README.md#local-build-history). | Yes |
| `build.keep` | How many finished builds to keep, from 1 to 99. | Yes |
| `build.jobs` | How many Cargo jobs a build may run at once. | No |
| `check.postgres_image` | The disposable check database's image, pinned by digest. | No |

The composition and its target stay in `setup.toml`, and the builder's tools in `builder.toml`.

## What stays out

The profile holds no secrets and nothing the operator decides on the build host:

- the schedule;
- signing keys and the signing identity;
- where a build is delivered;
- database backup and rollback.

Each value has a closed form: a name, a count or a pinned image. A password, a token or a URL has no field to go in. An unknown key is refused, and so is a section named after one of the operator's decisions, such as `[signing]` or `[schedule]`.

## Read it from a build script

Run these from the application root. `./bilibi tooling` prints the maker tooling recorded in `maker.lock`.

```bash
tools=$(./bilibi tooling)
python3 "$tools/scripts/nightly_profile.py" "$PWD" check
```

`check` validates the file and prints its values. `shell` prints them as assignments for a Bash script:

```bash
assignments=$(python3 "$tools/scripts/nightly_profile.py" "$PWD" shell) || exit $?
eval "$assignments"
echo "$BILIBI_NIGHTLY_TAG_PREFIX"
```

The names are `BILIBI_NIGHTLY_` followed by the key in capitals, such as `BILIBI_NIGHTLY_BUILD_KEEP`. A key you left out has no assignment. An invalid profile prints the fault, exits with status 2 and assigns nothing. Capture the assignments and check the command's status before `eval`: evaluating a failed command substitution directly can hide its failure even with `set -e`.

## Tags

```bash
tag=$(python3 "$tools/scripts/nightly_profile.py" "$PWD" tag)
python3 "$tools/scripts/nightly_profile.py" "$PWD" check-tag "$tag"
```

`tag` prints the tag of a build that starts now: the prefix, then the date and minute in the profile's time zone. `check-tag` refuses a tag that does not name the current minute, with five minutes' grace for one given by hand. During a repeated daylight-saving hour, the latest occurrence not in the future is used. A tag dated ahead of real time would make the next real build look already done. When delivering a finished build, add `--delivered`: a build of any age passes and only a future tag is refused.
