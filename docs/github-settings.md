# GitHub settings

Every project has `scripts/github_settings.py`. It gives the project's GitHub repo the settings
that the template's workflows need, and the ones that fit the project's features. It reads the
features from the [project config](configuration.md#features).

## Run it

You need the [GitHub CLI](https://cli.github.com/) (`gh`), logged in as an admin of the repo.
From the project's checkout:

```bash
uv run scripts/github_settings.py
```

It asks `y/n` before each change, and shows each `gh` command that changes the repo. It reports
a setting that already matches and does not ask about it. The settings are all or nothing:
answering `n` stops the script. It lists the changes it already made, and does not undo them.
`-y` answers every `y/n` prompt with `y`.

It also runs on its own:

- after `template_sync.py new` and `template_sync.py update`. Right after `new` the repo is often
  not on GitHub yet, so the script prints an error there. Run it again once the repo exists.
- during `scripts/new_release.py`, which passes on its own `-y`.

If it fails or is stopped there, the sync or the release carries on.

To leave the script out of a project, delete it and its test `tests/test_github_settings.py`, and
[override](configuration.md#overrides) both as `ignore`. The sync and the release then skip it.

A project with no `origin` remote is skipped. So is one whose `origin` is not on GitHub, when its
project config has `github_host = "none"`. A clone with no project config gets only the
settings that every project gets.

## The settings

| Setting | Applies when |
| --- | --- |
| [Dependabot alerts](#dependabot-alerts) | always |
| [Dependabot security updates](#dependabot-security-updates) | always |
| [Ruleset `template: main`](#ruleset-main) | always, if the plan has rulesets |
| [Ruleset `template: develop`](#ruleset-develop) | always, if the plan has rulesets |
| [Ruleset `template: tag create`](#ruleset-tag-create) | always, if the plan has rulesets |
| [Ruleset `template: tag protect`](#ruleset-tag-protect) | always, if the plan has rulesets |
| [Merge methods](#merge-methods) | `security_automerge` is on |
| [Issues](#issues) | `security_automerge` is on |
| [Release App](#release-app) | `security_automerge` is on, or `release_branches` is on and the plan has rulesets |
| [Ruleset `template: release branch protect`](#rulesets-for-release-branches) | `release_branches` is on, if the plan has rulesets |
| [Ruleset `template: release branch move`](#rulesets-for-release-branches) | `release_branches` is on, if the plan has rulesets |
| [GitHub Pages](#github-pages) | `github_pages` and `mkdocs` are on, if the plan has Pages |
| [Private vulnerability reporting](#private-vulnerability-reporting) | `security_policy` is on, in a public repo |

Turning a feature off undoes none of its settings, with one exception: the release App can no
longer create `v*` tags.

### Dependabot alerts

GitHub compares the packages in `uv.lock` with its list of known vulnerabilities, and shows an
alert for each match. Security updates need the alerts.

### Dependabot security updates

Dependabot opens a pull request that fixes a vulnerable package, once a fixed version exists.
GitHub opens these against `main`, not `develop`.

With `security_automerge` on, they are merged for you. Without it, merge the pull request
yourself, then merge `main` into `develop`.

### Rulesets

The script changes only the rulesets named here. It leaves your own rulesets alone. When
one of them differs from what the script sets, the next run puts it back. To add a rule,
make a ruleset of your own.

Private repos on GitHub Free have no rulesets. The script skips them and says so.

The rulesets have not been tried on ghe.com. They name the admin role by its id on github.com,
which may differ there.

#### Ruleset: main

A change reaches `main` only through a pull request that passes the `CI summary` check and is up
to date with `main`. Releases are made from `main`, so what is on it must have passed CI in
exactly that state. Repo admins can skip the rules, which `new_release.py` needs to push a
release.

#### Ruleset: develop

The same as for `main`, but the pull request does not have to be up to date. That way, merging
one pull request does not make every other one run CI again.

#### Ruleset: tag create

Only repo admins can create `v*` tags, because a tag marks a release. With `security_automerge`
on, the release App can create them too.

The script leaves this ruleset alone when it cannot tell whether the release App needs to create
tags. That is so when the feature is on but the App's id is not known, and in a clone with no
project config whose repo has a release App.

#### Ruleset: tag protect

Nobody can move or delete a `v*` tag, admins included. A version always means the same code.

#### Rulesets for release branches

With `release_branches` on, `.github/workflows/release-branch.yml` moves a branch to each
release tag: `v4` for tag `v4.2.0`, and `v0.2` for tag `v0.2.3`. A project that imports yours
depends on that branch:

```toml
[tool.uv.sources]
my-library = { git = "https://github.com/OWNER/my-library.git", branch = "v4" }
```

- `release branch move`: only repo admins and the release App can create or move these branches,
  because importing projects install what is on them. The script leaves this ruleset out while
  the App is not registered and installed.
- `release branch protect`: nobody can delete or rewrite them, admins included.

A release on an older line, such as `v4.1.1` after `v4.2.0`, does not move the branch backward.
The workflow run fails instead.

### Merge methods

Allows squash merges and merge commits. The workflow squashes security pull requests into
`main`, and merges `main` back into `develop` with a merge commit.

### Issues

Turns on Issues. The workflow reports a failed run by opening an issue.

### Release App

Registers a GitHub App that the release workflows sign in as, when the repo has none. This step needs a
terminal and a browser. See [Security auto-merge](security-automerge.md#turn-it-on).

### GitHub Pages

Sets the Pages source to "GitHub Actions", because `.github/workflows/docs.yml` builds and
publishes the site. The site is public on the internet, even if the repo is private.

Skipped for a private repo on a plan without Pages.

### Private vulnerability reporting

Lets anyone report a vulnerability to you in private, from the repo's Security tab. `SECURITY.md`
tells people to do that.

Skipped for a private repo, where GitHub does not offer it.
