# Application repositories

Your application has its own repository for its versions, automation and documentation.

## Where do my changes go?

| You changed… | Commit it in | Send it to |
| --- | --- | --- |
| Your application: its recipe, automation or docs | This folder | `origin`, your repository |
| Bilibi itself | `sources/platform/` | A pull request to [`BelimbingProject/bilibi`](https://github.com/BelimbingProject/bilibi), pushed from your fork |
| A Domain or Extension | Its folder under `sources/platform/apps/` | That component's own repository |

In `sources/`, leave each folder's `origin` as it is: `./bilibi` checks it against `setup.toml`. To send a pull request to a repository you can't push to, add your fork as another remote, such as `fork`, and push there.

## Which repository?

Bilibi has three kinds of repository:

| Repository | What it holds | Start there to |
| --- | --- | --- |
| `bilibi-app-maker` (this one) | Where every application starts: its starting files and the `./bilibi` commands | Make your own product |
| [`bilibi`](https://github.com/BelimbingProject/bilibi) | Bilibi's source code: the Platform | Change Bilibi itself, or build a Domain or Extension for everyone |
| Your application, such as `your-company/my-bilibi` | One product: the Bilibi, Domain and Extension versions it uses, and its releases | Work on your product, once you have made it |

You clone the maker, and your clone becomes your application. It keeps the maker's working parts as they are, such as the `./bilibi` commands, the checks and the release scripts. You replace its sample parts with your own, such as the `YOUR-ORGANISATION` names in these guides. After one-time adoption, shared tooling is a versioned dependency invoked by the standalone root bootstrap. `maker.lock` records the maker version. `./bilibi update` updates the application and its saved component set, then moves to the newest maker and moves the Platform to its newest recommended release, all through one pull request: see [Take maker updates](maker-updates.md).

If you started in `bilibi` instead, `./bilibi new <name>` there turns what you built into an application like this one.

## What the maker will do

Today the maker gives you a running Bilibi, a list to choose its business features from (`./bilibi choose`, also offered on the first start), and the commands to build, check and release it. After you commit your application licence on `main`, create your repository with `./bilibi own <owner/name>` (see [Start here](../../README.md#start-here)), and connecting private Domains and Extensions takes another, `./bilibi connect-private-sources` (see [Private sources](private-sources.md)). The maker will take over the remaining manual steps, one command each:

| Step | Today | Planned |
| --- | --- | --- |
| Release and install | `./bilibi release` suggests the version, pushes the tag, waits for the build, publishes it and tells you what to upload on the Software page | Nothing more planned |
| Stay current | `./bilibi update` updates the application and saved source versions, then takes the newest maker (`maker.lock`, or merged maker files in an application that has not adopted shared tooling) and moves the Platform with its official Domains and Extensions to the newest recommended release, showing the maker commits, database migrations and upgrade notes for agents, in one pull request | Nothing more planned |

## Where to go next

[Running your application](running.md) covers the workspace and commands. [Taking maker updates](maker-updates.md) keeps your application’s tools current.
