# Configuration

A project's settings are in its project config, `.template.toml`. `new` writes it. Edit the
`[values]`, `[features]` and `[overrides]` tables by hand. `update` changes only the pinned
template commit, and adds the features the template gained since then to `[features]`.

## Values

`new` asks for each value, or takes it from `--set KEY=VALUE`. Every occurrence of a token in
the template's files is replaced by the project's value. `github_host`, `repo` and `repo_owner`
come from the remote URL that `new` asks for. `--set` for one of them wins over the URL.

| Value | What it sets | Default |
| --- | --- | --- |
| `project` | The project name. `My Widget`, `my-widget` and `my_widget` all give the package `my_widget` and the distribution `my-widget`. | The folder's name. |
| `github_host` | The GitHub host in links: `github.com`, `<org>.ghe.com`, or `none` for a project with no GitHub repo. A project config without it counts as `github.com`. | The remote URL's host, else `none`. |
| `github_user` | Your GitHub user. | None. `new` refuses to run without it, unless `github_host` is `none`. |
| `repo` | The GitHub repository's name, used in links. | The name in the remote URL, else the folder's name. |
| `repo_owner` | The GitHub user or organization that owns the repository, used in links. | The owner in the remote URL, else `github_user`. |
| `python` | The Python version. `all-supported` supports every maintained Python version, develops and type-checks on the oldest, and runs CI on all of them. A version such as `3.13` sets `requires-python = "==3.13.*"` and runs CI on that version only. | `all-supported` |
| `copyright_holder` | The name in the license. `new` asks for it only when the chosen license uses it. | `<COPYRIGHT HOLDER>`, left in the license as text to replace. |
| `copyright_year` | The year in the license. `new` asks for it only when the chosen license uses it. | `<COPYRIGHT YEAR>`, left in the license as text to replace. |
| `company` | The company in the proprietary license. `new` asks for it only when the proprietary license is chosen. | `<COMPANY>`, left in the license as text to replace. |

To change a value in an existing project, edit it in `[values]` and run `update`. `update`
rewrites the managed files. It keeps the project copy of every merge file and seed file, so
change the value in those by hand. [Usage](usage.md#move-to-another-python-version) gives the
steps for the `python` value.

### Put an offline project on GitHub

A project made without a remote URL has `github_host = "none"` and no links to a GitHub repo. To
add them:

1. Add the remote: `git remote add origin <url>`.
2. In `[values]`, set `github_host`, `github_user`, `repo_owner` and `repo`.
3. Run `update`. If the repo is on GitHub, it also applies the
   [GitHub settings](github-settings.md).
4. Copy the links you want into the merge files and seed files by hand, from a project made
   with a remote URL. They are in `README.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`,
   `mkdocs.yml`, `docs/` and `.github/dependabot.yml`. With `security_autorelease` on,
   `CHANGELOG.md` must have its `[Unreleased]:` link line, because each release updates it.

## Features

`new` asks whether to turn on each feature, or takes the choice from
`--feature NAME=true|false`. A feature that requires another one is off when that one is off.

| Feature | What it adds | Default |
| --- | --- | --- |
| `mkdocs` | A Zensical docs site, built locally. | on |
| `github_pages` | Publishes the docs site to GitHub Pages. The site is public, even for a private repo. Requires `mkdocs`. See [GitHub settings](github-settings.md#github-pages). | off |
| `config_system` | A per-user `config.toml` for the package's own settings, with a config command. See [Config system](config-system.md). | on |
| `secret_storage` | Secret backends for the config system. Requires `config_system`. | on |
| `logging` | Logging setup with terminal, file, memory and end-of-run outputs. See [Logging](logging.md). | on |
| `rich` | A style module for panels, tables and progress bars on the terminal. See [Terminal output](rich.md). | off |
| `keyring` | The OS keyring secret backend. Requires `secret_storage`. | on |
| `keyvault` | The Azure Key Vault secret backend. Requires `secret_storage`. | on |
| `private_repo_deps` | CI and Dependabot steps that read private git dependencies. See [Private dependencies](private-dependencies.md). | on |
| `remote_disposable_scripts` | A pair of scripts that mark a remote target as disposable and check the mark before destructive remote tests run. | on |
| `ascii_only` | A test that fails on non-ASCII characters in the repo's files. | on |
| `pytest_timing` | Saves each test's time, CPU and memory on every test run, and prints a chart of the run. Uses pytest-timing, which is alpha software. | off |
| `security_policy` | `SECURITY.md`, and [private vulnerability reporting](github-settings.md#private-vulnerability-reporting) in a public repo. | on |
| `container_job` | Runs the package as one or more scheduled Azure Container Apps jobs. See [Container job](container-job.md). | off |
| `release_branches` | Moves a `v4` or `v0.2` branch to each release, for projects that import this one. See [GitHub settings](github-settings.md#rulesets-for-release-branches). | off |
| `security_automerge` | Merges Dependabot security fixes once CI passes. See [Security auto-merge](security-automerge.md). | off |
| `security_autorelease` | Releases a patch version with each security fix that reaches the package's users. Requires `security_automerge`. | off |
| `license` | A `LICENSE` file, with one of the four licenses below. Off gives no `LICENSE` file. | on |
| `license_mit` | The MIT license. | chosen |
| `license_apache` | The Apache License 2.0. | not chosen |
| `license_gnu` | The GNU General Public License v3.0. | not chosen |
| `license_proprietary` | A proprietary license, all rights reserved. | not chosen |

To change a feature in an existing project, set it in `[features]` and run `update`.
`update` handles only part of the change:

- **Turning a feature on:** `update` writes the feature's managed files and merge files. It
  also adds the feature's text to the managed files that have some. It does not write the
  feature's seed files. It does not add the feature's text to the merge files the project
  already has. Copy those files, and that text, from a project made with the feature on.
- **Turning a feature off:** the feature's files stay in the project, and syncs stop changing
  them. Delete them, and the feature's text in other files, by hand.

## Overrides

An override gives one file a different strategy from the one in `template.toml`. Add it
under `[overrides]`, keyed by the file's path in the template or in the project:

```toml
[overrides]
".gitignore" = "merge"                    # merge the template's changes into your copy
"src/my_widget/config/cli.py" = "ignore"  # syncs leave this file alone
```

The strategies are `managed`, `merge`, `seed` and `ignore`. [Usage](usage.md#what-a-sync-does-to-each-file)
says what a sync does with each one.
