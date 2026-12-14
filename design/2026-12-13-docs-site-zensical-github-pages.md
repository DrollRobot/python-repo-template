# Design: docs site built with Zensical, publishing to GitHub Pages as its own feature

Date: 2026-12-13

## Intent

The `mkdocs` feature ships a docs site setup to every project made from the
template, and the template uses the same setup for its own site. This design
changes three things about it.

**Building and publishing become two features.** Today `mkdocs` both builds the
site and publishes it to GitHub Pages. Some projects want a docs site that is
never published to Pages: private company repos, whose docs will later go to a
private site hosted elsewhere. A Pages site is public on the internet, even when
its repo is private. So `mkdocs` keeps the site and its local build, and a new
feature, `github_pages`, off by default, brings the publishing workflow.

**Publishing.** The Docs workflow publishes with `mkdocs gh-deploy`, which
pushes the built site to a `gh-pages` branch. To push, its only job holds
`contents: write`, and that same job installs and runs every docs dependency. A
hijacked release of any one of them would get a token that can push to any
branch of the project. The template moves to GitHub's own Pages actions: the
job that runs the docs tools can only read the repo, and the job that publishes
can only publish to Pages and runs no code from the repo.

**Site builder.** The site is built with MkDocs and the Material for MkDocs
theme. Material for MkDocs reaches end of life on May 5, 2027. Its maintainers
name Zensical, built by the same team, as its successor. The template moves to
Zensical, which reads the existing `mkdocs.yml`.

## Goals

- A project can have a docs site without publishing it to GitHub Pages.
- Publishing to Pages happens only in projects that chose it.
- No job in the template's Docs workflow can push to the repo.
- With `github_pages` on, the site still publishes on its own when a change
  reaches `main`.
- The template and its projects build their docs with Zensical before Material
  for MkDocs reaches end of life.
- An existing project keeps its `mkdocs.yml` as it is. `template_sync.py update`
  brings the new packages, commands and workflow.
- The API reference page that projects build with mkdocstrings keeps working.
- The setup docs give the one Pages setting a project needs. The changelog
  states exactly what an existing project's maintainer must do.
- A test fails if a later edit gives a job in the Docs workflow more access.

## Non-goals

- Publishing to any host but GitHub Pages. A private site comes later, as its
  own publishing feature with its own workflow.
- A CI job that builds the site without publishing it. Contributors build with
  `--strict` before each release, as today.
- Moving to `zensical.toml`. That comes later, once Zensical offers a converter
  or sets an end date for `mkdocs.yml`.
- Renaming the `mkdocs` feature. Its config file is still `mkdocs.yml`.
- Changing what the docs pages say, beyond the commands and setup they name.
- Commit pins and `persist-credentials: false` in `ci.yml`, `audit.yml` and
  `image.yml`.
- A security linter for every workflow (such as zizmor).
- Preview builds of the docs on pull requests.

## Anti-goals (failure even if it works)

- A project publishes its docs to the internet without choosing to.
- A project without `github_pages` links to a docs URL that does not exist.
- A job that runs third-party code (the site builder, its extensions, docs
  dependencies) holds a token that can write to the repo or request an OpenID
  Connect (OIDC) sign-in token.
- A run started by hand on a branch other than `main` publishes the site.
- A later edit widens a job's access and no test fails.
- An existing project must edit its `mkdocs.yml` to keep its docs building.
- An existing project's site stops updating after a sync, and nothing tells the
  maintainer what to do.

## Facts that shape the design

### GitHub Pages

- A Pages site is public on the internet, even when its repo is private. Only
  GitHub Enterprise Cloud can limit who sees it.
- Private repos on GitHub Free cannot use Pages.
- `mkdocs gh-deploy` pushes the built site to the `gh-pages` branch with the
  job's `GITHUB_TOKEN`, so the job needs `contents: write`. With that
  permission the token can push to any branch and create tags.
- When a repo's Pages source is "GitHub Actions", `actions/deploy-pages`
  publishes an artifact that `actions/upload-pages-artifact` made. It needs only
  `pages: write` and `id-token: write`. Neither permission lets the job change
  the repo's files. If the Pages source is not "GitHub Actions", the deploy
  fails.
- `id-token: write` lets a job request an OIDC token that names the repo. Cloud
  accounts set up to trust the repo (as `image.yml` does for Azure, with
  `container_job`) check that token, so only jobs that need one should be able
  to request it.
- `GITHUB_TOKEN` permissions can be set for each job.
- `astral-sh/setup-uv` v7 turns on its cache by default on GitHub-hosted runners.
  Other workflows that run on the same branch can save files into that cache.
- GitHub creates a `github-pages` environment for Actions deploys. Its list of
  branches that may deploy can be checked in the repo's settings.
- The Pages source is a repo setting. A workflow's `GITHUB_TOKEN` cannot change
  it, so each repo's maintainer sets it once.

### Zensical

- Material for MkDocs prints at every `mkdocs` run: end of life on May 5, 2027,
  with critical fixes and security updates until then, and Zensical as its
  maintained successor.
- Zensical 0.1.6 is MIT licensed. PyPI has one wheel for every CPython from 3.11
  on (`cp311-abi3`), so it installs on Python 3.15 without building from source.
- Zensical is on its 0.x line. Its docs say its public interfaces may change,
  with a migration path for each breaking change.
- Zensical reads an existing `mkdocs.yml`. Its own format, `zensical.toml`, is
  where it is heading. Its docs name no converter and no end date for
  `mkdocs.yml`. The only MkDocs setting it does not support is `hooks`.
- Zensical has no `gh-deploy`. Its docs publish to GitHub Pages with
  `actions/upload-pages-artifact` and `actions/deploy-pages`, and advise against
  CI caches.
- Zensical does not run MkDocs plugins. It supports a set of them rebuilt inside
  Zensical, and silently ignores settings for any other plugin.
- mkdocstrings is supported since Zensical 0.0.11. It needs the
  `mkdocstrings-python` package, which installs `mkdocstrings` and MkDocs 1.6.1
  with it. Zensical calls mkdocstrings through its own compatibility code.
- Zensical accepts `theme: name: material`. Its default theme `variant` is
  `modern`, a new look with the Inter and JetBrains Mono fonts. `classic` keeps
  Material's look.
- By default each page links its fonts from `fonts.googleapis.com`, so every
  visitor's browser contacts Google. `theme.font: false` turns that off, and
  pages use the visitor's system fonts.
- `zensical build` writes to `site/`. `--strict` fails the build on link and
  anchor problems. `zensical serve` serves a preview on `localhost:8000`.
- Throwaway check on 2026-12-13, Zensical 0.1.6 on Python 3.15.2: the template's
  site and a project site with its mkdocstrings reference page both built with
  `zensical build --strict` from their unchanged `mkdocs.yml` files, with no
  issues. With `font: false` added, no page linked Google Fonts.

### Template

- `mkdocs` is on by default. A feature can `requires` another, and can set
  `default = false`.
- `template_sync.py update` asks about each feature the project has not chosen
  yet. With `-y`, or when not asked, it records the feature's default.
- `docs.yml` and `child/mkdocs.yml` are classified `merge` under
  `[features.mkdocs]` in `template.toml`. `docs.yml` holds a
  `<template-only feature="private_repo_deps">` block that projects edit.
- The project README's "Documentation:" line and the issue chooser's docs link
  in `.github/ISSUE_TEMPLATE/config.yml` point at the Pages URL, inside
  `<template-only feature="mkdocs">` blocks.
- `pyproject.toml` is `merge`. The `docs` dependency group sits inside a
  `<template-only feature="mkdocs">` block. Each project locks its own
  `uv.lock`.
- `.github/dependabot.yml` lists each Python dependency below 1.0 in an ignore
  rule for minor updates, and `pyproject.toml` bounds it to its current minor
  version. Both are removed at 1.0.
- MkDocs commands appear in `CONTRIBUTING.md`, `AGENTS.RELEASING.md`,
  `docs/changing-the-template.md`, `docs/getting-started.md`, `README.md`,
  `child/docs/index.md` and `.gitignore`.

## Approaches considered

### What happens in a repo without Pages

**A. One feature; the workflow checks the Pages setting and skips publishing
with a warning.** Dropped: every project still carries a publishing workflow,
and a docs site for a private repo is one setting away from going public.

**B. One feature; the deploy fails until Pages is set.** Dropped: private repos
on GitHub Free, which cannot use Pages, would fail on every push to `main`.

**C. One feature; publish only when a repo variable is set.** Dropped: a second
manual step, and an existing project's site would stop updating with no
warning.

**D. Two features: `mkdocs` builds, `github_pages` publishes (chosen).** A
project that turns on `github_pages` asked for Pages, so a failed deploy is a
setup problem its maintainer can fix, and it fails loudly.

### Publishing

**E. Keep `mkdocs gh-deploy`.** Dropped: the job that runs third-party docs code
keeps a token that can push to any branch. Zensical has no `gh-deploy` either.

**F. Keep the `gh-pages` branch, but push with a deploy key or GitHub App
token.** Dropped: either one can still write the repo's files, and every project
gets one more secret to manage.

**G. GitHub's Pages actions, in one job.** Dropped: the job that runs the docs
build's third-party code could also request an OIDC token.

**H. GitHub's Pages actions, in two jobs (chosen).** A build job that can only
read the repo, and a deploy job that holds the Pages permissions and runs no
code from the repo.

### Site builder

**I. Stay on MkDocs and Material for MkDocs until end of life.** Dropped: the
move must happen before May 2027 anyway, and this change already brings the
publishing Zensical needs.

**J. Zensical, keeping `mkdocs.yml` (chosen).** Swap the packages and the
commands. Existing projects keep their `mkdocs.yml` as it is.

**K. Zensical with `zensical.toml` now.** Dropped: every existing project would
rewrite its own `mkdocs.yml` by hand, with no converter, and the format may
still change before 1.0.

## Design

The work lands as two commits. The first adds `github_pages` and switches
publishing, still building with MkDocs: it is worth keeping on its own. The
second moves the build to Zensical, which depends on the first.

### Features

- `[features.mkdocs]`: the site. `child/mkdocs.yml`, `child/docs/`, the `docs`
  dependency group, the local build and preview commands, and the `/site`
  ignore line. Its description stops mentioning GitHub Pages.
- `[features.github_pages]`, new: `requires = ["mkdocs"]`, `default = false`.
  Its description says the site is public on the internet, even for a private
  repo. It brings:
  - `.github/workflows/docs.yml` (`merge`, moved from `mkdocs`).
  - `tests/test_docs_workflow.py` (`managed`).
  - The README "Documentation:" line and the issue chooser's docs link: their
    `<template-only>` blocks change from `feature="mkdocs"` to
    `feature="github_pages"`.

### Docs workflow: triggers

- Every push to `main`, with no path filter (design call). `main` takes only
  releases and security merges, so each push is worth a rebuild. A security fix
  to a docs package, which lands as a change to `pyproject.toml` and `uv.lock`
  only, reaches the live site with the merge that brings it.
- `workflow_dispatch`, to publish by hand, for example right after the Pages
  source is set.

### Docs workflow: permissions

- Workflow level: `permissions: {}`.
- `build`: `contents: read`.
- `deploy`: `pages: write` and `id-token: write`.

### Docs workflow: build job

1. Check out the repo with `persist-credentials: false`, so the token is not
   left in the checkout's git config.
2. Install uv with `enable-cache: false`. The published build reads no files
   that another workflow saved.
3. The private-deps steps, unchanged, inside their template-only block.
4. `uv sync --locked --no-default-groups --group docs`. `--locked` installs
   only the versions and file hashes in `uv.lock`. `--no-default-groups` leaves
   out the `dev` group, so no dev tool runs in the job whose output is
   published.
5. Build the site into `site/`: `uv run mkdocs build` in the first commit,
   `uv run zensical build --strict` in the second (design call: a broken link
   stops the publish, as `--strict` already does before a release).
6. `actions/upload-pages-artifact` with `path: site/`.

### Docs workflow: deploy job

- `needs: build`.
- Runs only when `github.ref == 'refs/heads/main'`. A run started by hand on
  another branch builds the site but does not publish it.
- `environment: github-pages`, with the published URL as the environment URL.
- One step: `actions/deploy-pages`. No checkout and no `run` steps.
- If the Pages source is not "GitHub Actions", the deploy fails with GitHub's
  error, and the run fails.

### Docs workflow: shared settings

- Every action is pinned to a full commit SHA with a `# vX.Y.Z` comment, as in
  `security-merge.yml`. The built site is published, so a changed build action
  could change the site. Dependabot keeps the pins current.
- `concurrency: group: pages`, `cancel-in-progress: false`, so a deploy that
  has started is never cut off.

### Docs workflow: test

`tests/test_docs_workflow.py` reads `docs.yml` and checks the permissions,
the deploy job's branch condition and single step, the commit pins,
`persist-credentials: false`, the turned-off cache, both triggers, and, once on
Zensical, that the build runs `uv run zensical build --strict`. It ships
with `github_pages`, so it runs in every project that publishes, against that
project's own `docs.yml`. It parses YAML with PyYAML, so `types-pyyaml` is added
to the `docs` dependency group for mypy.

### Site builder: packages

In the `docs` group, `zensical>=0.1.6,<0.2` and `mkdocstrings-python>=2.0.11,<3`
replace `mkdocs`, `mkdocs-material` and `mkdocstrings[python]`. As for every
dependency below 1.0, `dependabot.yml` gets an ignore rule for Zensical's minor
updates, inside a `<template-only feature="mkdocs">` block. Dependabot offers its
patch releases. A new minor release shows up under "Held back by upper bounds"
when `audit-dependencies` runs at release time. The floor lines that
`audit-dependencies` added stay.

### Site builder: `mkdocs.yml` and `child/mkdocs.yml`

- `theme: name: material` stays. Zensical accepts it.
- No `variant` line: the site takes Zensical's default `modern` look (design
  call: the user asked for the current tooling, and `classic` exists only to
  keep the old look).
- `theme: font: false` (design call: visitors' browsers then contact no third
  party when they open the docs). This is the only change to the files.

### Site builder: commands and docs

- `uv run mkdocs build --strict` becomes `uv run zensical build --strict`, and
  `uv run mkdocs serve` becomes `uv run zensical serve`, in `CONTRIBUTING.md`,
  `AGENTS.RELEASING.md` and `docs/changing-the-template.md`.
- `README.md`, `child/docs/index.md` and the `.gitignore` comment name Zensical
  instead of MkDocs.

### New projects

- `docs/getting-started.md`: the "If you kept mkdocs" section becomes "If you
  turned on github_pages". It says the site is public, then gives the setting:
  set the Pages source to "GitHub Actions", then run the Docs workflow by hand
  once `main` is on GitHub.
- The template-only notes at the top of `docs.yml` describe the same setting.

### Existing projects

- `template_sync.py update` asks whether to turn on `github_pages`, or records
  it as off with `-y`.
  - On: `update` merges the new `docs.yml` with the project's edits. The
    maintainer sets the Pages source to "GitHub Actions". Until then, every push
    to `main` fails at the deploy, and GitHub keeps serving the old `gh-pages`
    branch.
  - Off: the issue chooser stops linking the docs URL. The README is a seed
    file, which `update` never rewrites, so its "Documentation:" line stays.
    `update` also leaves a disabled feature's files alone, so the old
    `docs.yml` stays; it now fails, since Material for MkDocs is gone. GitHub
    keeps serving the old `gh-pages` branch. The changelog entry, marked
    breaking, tells the maintainer to delete `docs.yml` and the README line,
    and to unpublish the site and delete the `gh-pages` branch.
- `update` merges the new `child/mkdocs.yml` and `docs` dependency group. The
  project then runs `uv lock` and commits its `uv.lock`, as for any dependency
  change.
- `CHANGELOG.md`, Changed, two entries:
  - Publishing is now the `github_pages` feature, off by default, using
    GitHub's Pages actions. To keep publishing: turn `github_pages` on when
    `update` asks, set the Pages source to "GitHub Actions", then delete the
    `gh-pages` branch. To stop publishing: leave it off and delete `docs.yml`.
  - Zensical replaces MkDocs and Material for MkDocs, `mkdocs.yml` stays, and
    the new build and preview commands.

## Remaining risk

- Code that runs in the build job can still change what the published site
  shows. `uv sync --locked` and the commit pins limit which code runs there. The
  design accepts this risk: a docs site has to be built by the docs tools.
- Zensical is 0.x. A minor release may need changes to the template. The `<0.2`
  bound keeps it out until someone moves the bound by hand.
- Zensical silently ignores settings for plugins it does not support, so a
  project that adds one gets no warning, even with `--strict`.

## Left to the builder

- Moving a pin to a newer release of the same major version, if one exists at
  build time.
- How the test file is laid out, following AGENTS.TESTING.md.
- Running `audit-dependencies --fix` after the package change, if the tool is
  installed, with the limits in AGENTS.RELEASING.md.
