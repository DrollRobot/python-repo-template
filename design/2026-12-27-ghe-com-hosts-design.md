# Repos on github.com, on ghe.com, or offline

## Intent

The scripts in `scripts/` work only with repos on github.com. They must also work
with repos on `<org>.ghe.com` (GitHub Enterprise Cloud with data residency). A
project must also be able to have no GitHub host at all, for a repo that stays
offline.

## Goals

- `wait_for_ci.py`, `github_settings.py` and `security_release.py` work with a
  repo on either host. Nobody has to configure the host for them.
- `template_sync.py new` asks for the project's GitHub host. The answer can be
  "none".
- The links in a new project's files name its host. A project with no host gets
  no links to a GitHub repo.
- Existing projects sync without a change to their project config.

## Non-goals

- Developer commands kept in other repos. That is separate work.
- GitHub Enterprise Server, or any other host.
- `new_release.py`. Its own steps use only git, and `--no-remote` already covers
  an offline repo.
- Private git dependencies on ghe.com. The workflow steps for
  `private_repo_deps` keep reading them from github.com.
- Leaving the GitHub workflows out of an offline project.

## Constraints

- Each script stands alone, so each has its own copy of the host check.
- An origin URL is never printed. It can hold a token.
- ghe.com has no public repos, so nothing there can be read signed out.
- ghe.com uses the organization's subdomain as the SSH user:
  `<org>@<org>.ghe.com:owner/repo.git`.
- `gh` uses `GH_TOKEN` for github.com and for ghe.com subdomains.
- `gh api` calls github.com unless it is told otherwise.

## Approaches

- **Read the host from origin each time a script runs** (picked). There is
  nothing to configure, and it stays right when a repo moves.
- **Store the host in a setting that the scripts read.** It can disagree with
  origin, and the release scripts would need to read a config file.
- **Rely on `GH_HOST`.** The user would have to set it for each repo. It does not
  change the links or the remote checks in the scripts.

The template value below is separate. It sets the links in a project's files. The
scripts do not read it.

## Scripts

A host is accepted when it is `github.com` or one name followed by `.ghe.com`,
compared without regard to case. `api.<org>.ghe.com` and `ghe.com.example.net` are
refused. For an SSH remote on any other host, `ssh -G` gives the real host name,
and that name must pass the same check.

- **`wait_for_ci.py`**
  - Passes the host to every `gh api` call with `--hostname`.
  - `--repo` takes `OWNER/NAME` (github.com) or `HOST/OWNER/NAME`.
  - Never makes signed-out requests for a ghe.com repo. Without a `gh` login for
    the host, it exits with code 2 and prints
    `gh auth login --hostname <org>.ghe.com`.
- **`github_settings.py`**
  - Checks the `gh` login for the repo's host.
  - Passes `--hostname` to `gh api`, and `HOST/OWNER/NAME` to `gh secret set` and
    `gh variable set`. The commands it shows include them.
  - Builds the App pages' addresses on the repo's host.
  - Resolves SSH aliases, which it does not do today.
- **`security_release.py`**
  - Runs in GitHub Actions and takes the host from `GITHUB_SERVER_URL`.
    Without that variable it uses github.com.
  - Uses the host for `gh api`, for changelog links and for the merge commit's
    noreply address.

## Template value

A new value, `github_host`, holds `github.com`, `<org>.ghe.com` or `none`.

```
github_host (github.com, <org>.ghe.com, or none) [github.com]:
```

- `new` asks for it before the other GitHub values. `--set github_host=...` gives
  it without a prompt.
- The default is origin's host when the folder was cloned from an accepted host.
  Otherwise it is `github.com`, because `new` is usually run before the GitHub
  repo exists.
- With `none`, `new` does not ask for `github_user`, `repo` or `repo_owner`, and
  does not require `github_user`. It writes them as empty strings. If the host is
  changed later, `check` and `update` refuse to run until they are filled in.
- Any other value is an error, before a file is written.
- A project config without `github_host` counts as `github.com`.

What each project gets:

| Text | github.com | ghe.com | none |
| --- | --- | --- | --- |
| CI badge, clone and install commands, changelog link, `repo_url` | link | link on its host | left out |
| Links to `AGENTS.TESTING.md` and `CONTRIBUTING.md` in the docs | link | link on its host | file name, no link |
| Maintainer's profile in `SECURITY.md`, Dependabot assignees | user | user, on its host | left out |
| Address of the published docs site | link | left out | left out |

The docs site address is left out on ghe.com because GitHub's documentation does
not say what address a site gets there.

The manifest needs three additions, so `manifest_format` becomes 8:

- a value marker that names the values to leave out, such as
  `<template-only github_host="!none">`
- a default for a value that an existing project config does not have
- the values that `new` accepts for a key

## Tests

- Unit tests for each script's host check: HTTPS, both SSH forms, an alias,
  mixed case, and lookalike hosts that must be refused.
- Tests with a fake `gh` that check the host reaches every call.
- `new` for each kind of host, with a search of the result for links to the wrong
  host. For `none`, no link to a repo may be left.
- An existing project config without `github_host` syncs with no changes to its
  links.

## Not confirmed

There is no ghe.com repo to test against. These need a trial on one:

- whether Dependabot security updates run there
- whether `actions/create-github-app-token` works there
- the noreply address, assumed to be `users.noreply.<org>.ghe.com`
- creating an App from a manifest
