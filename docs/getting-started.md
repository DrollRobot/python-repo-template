# Getting started

Making a project from the template takes three steps; the last sections cover
what depends on the features you keep.

## 1. Clone the template

```bash
git clone https://github.com/DrollRobot/python-repo-template.git
```

## 2. Create the project

From the template folder:

```bash
uv run scripts/template_sync.py new ../<new repo name>
```

It asks which optional features to keep, and which license to use: MIT (the
default), Apache 2.0, GPL 3.0, proprietary, or none, which leaves out the
`LICENSE` file. Next it asks for the project's remote URL, which is optional:

- **With a URL** on `github.com` or `<org>.ghe.com`, `new` adds it as `origin`, and
  the links in the project's files point to that repo. The repo does not have to
  exist yet.
- **Without one**, the project gets no links to a GitHub repo. To put it on
  GitHub later, see [Configuration](configuration.md#put-an-offline-project-on-github).

Then it asks for each value that `--set` didn't give and the project's files use:

- the project name (default: the directory's name). Any of `My Widget`,
  `my-widget` or `my_widget` gives both the `my_widget` package and the
  `my-widget` distribution.
- your GitHub user (no default). It asks only when the project has a remote URL.
- the Python version.
- whatever the chosen license names: the copyright holder and year, and for
  the proprietary license, also the company.

The Python version defaults to `all-supported`, which the template itself
uses. The project supports every Python version still maintained (3.11 to 3.15
today). It develops and type-checks on the oldest, and CI tests all of them. A
version such as `3.13` pins the project to exactly that Python
(`requires-python = "==3.13.*"`, CI on 3.13 alone).

`-y` takes every default without asking; `--feature NAME=false` turns a
feature off. The target must not exist, or be empty, or be an empty git
repository (as cloning a newly created GitHub repo leaves). An empty clone
already has a remote, so `new` uses that and does not ask for the URL. It writes the
project, creates an empty `.local/` folder for files kept out of git, runs
`git init` on `main`, and stages everything.

Then it bootstraps the project, running the commands under `[new]` in
`template.toml`: it sets the version to 0.1.0, runs `uv sync` (writing
`uv.lock`), scans for secrets into `.secrets.baseline`, installs the pre-commit
and pre-push hooks, and stages the result. It commits nothing.
`--no-bootstrap` skips this and prints the commands instead; if a command
fails, `new` stops there and prints the ones left.

## 3. Finish the setup

In the new project:

```bash
cd ../my-widget
uv run detect-secrets audit .secrets.baseline    # mark each finding real or false
git grep -n FIXME                                # placeholders left for you to fill in
git commit
git switch -c develop                            # work lands here; main takes releases
uv run scripts/github_settings.py                # once the repo is on GitHub
```

The pre-commit hooks refuse a push until every finding in the commits being pushed is audited.
Pull requests and Dependabot target `develop`; a release merges it into `main`.
The last command applies the repo's [GitHub settings](github-settings.md), such as
the rules that protect `main`.

Then write some code. To bring in the template's later changes, see
[Usage](usage.md).

## If you turned on github_pages

The docs site is public on the internet, even if the repo is private. Once `main`
is on GitHub, apply the repo's settings and publish the site:

```bash
uv run scripts/github_settings.py
gh workflow run docs.yml --ref main
```

The workflow in `.github/workflows/docs.yml` republishes the site on every
push to `main`.

## If the project has private git dependencies

CI and Dependabot need credentials to read them: see
[Private dependencies](private-dependencies.md).

## If you want to run the project as an Azure Container Job

With `container_job` on, the package runs as one or more scheduled Azure
Container Apps jobs: see [Container job](container-job.md).

## If the project has settings

With `config_system` on, the package reads its settings from a per-user
`config.toml`: see [Config system](config-system.md).
