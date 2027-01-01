# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow `major.minor.patch`, but minor releases may include breaking
changes (see the [README](README.md)).

## [Unreleased]

### Added

- `release_branches`: moves a `v4` or `v0.2` branch to each release tag, so
  importing projects get new releases without editing a tag. Only admins and the
  release App can move the branch. Off by default.
- `rich`: a style module for terminal output. With `logging`, log lines wrap and take its
  colors. Off by default.
- With `rich`, `scripts/demo_output.py` prints every terminal style and log format.
- `pytest_timing`: saves each test's time, CPU and memory on every test run. Off
  by default.
- The scripts work with repos on `<org>.ghe.com`.
- `new --remote-url` sets the project's `origin` and links. Leave it out for an
  offline project.
- Every project gets `scripts/github_settings.py`. It applies the GitHub
  settings of the project's features after each sync and on each release.
- `github_settings.py share-library` and `add-library` set up CI and Dependabot
  access to private libraries.

### Changed

- INFO log lines on the terminal are no longer colored.
- The terminal separates time, level and message with pipes.
- The release script tests are marked `slow`, so test runs before a commit or push skip them.
- Every project gets Dependabot security pull requests, against `main`. If the
  project has private dependencies, uncomment `registries` in the new `uv` entry
  of `dependabot.yml`.
- The rulesets named `security-automerge: ...` are renamed to `template: ...`.
- Private dependencies can be in several accounts: each library has its own App,
  key and workflow steps. On a sync conflict, a project whose libraries are all in
  one account can keep its own steps, except in `image.yml`, where it takes the
  template's side and fills in the new steps.
- The `Dockerfile` takes the build secret `gitconfig`, a git config file, in
  place of `gh_token`. Change your own `docker build --secret` commands.
- `new` without a remote URL leaves out the GitHub links. It no longer asks for
  `repo` and `repo_owner`.
- `new --set repo=` or `--set repo_owner=` also needs `--remote-url` or
  `--set github_host=`.
- `scripts/github_settings.py` works when `origin` uses an SSH host alias.
- `AGENTS.RELEASING.md` has agents run `audit-dependencies --fix --format json`.
  Install the latest version of `audit-dependencies` on machines that make
  releases.

### Fixed

- A new project's `.template.toml` names the checkout `../python-repo-template`. In existing
  projects, change `python_repo_template` there by hand.

## [2.4.0] - 2026-12-24 - Logging module and opt-in coverage

### Added

- `logging`: a managed logging module with terminal, file, memory and
  end-of-run outputs, secret redaction and `-v`/`-q`. An existing project adds
  the [setup lines](docs/logging.md#setting-it-up) to its own `main()`.

### Changed

- Ruff checks logging calls (rules `G` and `LOG`). In an existing project, fix
  the calls it reports, such as f-strings in log messages.
- Test runs measure coverage only with `--cov`, which CI passes. A project's
  coverage goal moves from `--cov-fail-under` in pytest's `addopts` to
  `fail_under` under `[tool.coverage.report]` in `pyproject.toml`.

### Removed

- `.claude/settings.json`, with its rules that stop Claude Code from editing
  `uv.lock` and `.secrets.baseline`. `update` deletes a project's copy, unless
  the project edited it. To keep the rules, copy them to your own
  `~/.claude/settings.json` first.
- `AGENTS.WORKTREE.md`, the agent instructions for worktrees. `update` deletes a
  project's copy, unless the project edited it.

### Changed

- `update` restores missing merge files, such as those of a newly enabled
  feature or `CONTRIBUTING.md`. To keep one deleted, set
  `"<path>" = "ignore"` under `[overrides]` in `.template.toml`.

## [2.3.0] - 2026-12-19 - All supported Pythons, new docs pages and suppression settings

### Changed

- A new project supports every maintained Python version by default
  (`all-supported`: 3.11 to 3.15, CI on each). Give `new` a version such as
  `3.15` to pin one instead. Existing projects keep their version.
- `template_sync.py` runs on Python 3.11 and newer, in place of 3.14 and newer.
- `scripts/github_settings.py` asks `y/n` before each change and shows the
  command it runs. Answering `n` stops it. `-y` answers every `y/n` prompt, and
  `new_release.py -y` passes `-y` on. For each GitHub page it prints the
  address and asks `[o]pen in browser / [d]one`, even with `-y`.
- An automatic security release is titled "Automated release: Dependabot
  Security update". Its changelog section has one Security entry per updated
  package, with the old and new version and the advisories it fixes, such as
  "Updates requests from 2.31.0 to 2.32.4 to fix PYSEC-2026-1872." It no longer
  writes a separate Changed list, or "No user-facing changes." in a container
  project.
- A project chooses where inline detect-secrets suppressions are allowed, in
  `[tool.secrets-inline-suppressions] allow` in `pyproject.toml`. New projects
  allow them in `*.md` and `docs/*`. The commit hook checks only the lines a
  commit adds, and the test suite and CI no longer scan the whole repository.
  To keep an existing project's suppressions banned everywhere, set
  `allow = []`.
- A new project with `mkdocs` on gets Getting started, Configuration, Usage and
  Development docs pages, and its README links to the docs in place of
  repeating them. With `mkdocs` off, the README holds those four sections.
  Existing projects keep their README and docs.
- The template's GitHub repo is renamed `python-repo-template`. Its docs site
  is now at <https://drollrobot.github.io/python-repo-template/>. The old docs
  address returns 404. GitHub redirects the old repo links.

### Fixed

- `update` adds a file that a project did not get before and now gets, such as
  `CONTRIBUTING.md` in a project that had `contributing_guide` off. It used to
  report the file as deleted locally and leave it out.
- `scripts/wait_for_ci.py` finds the repository from an SSH remote that uses a
  host alias from `~/.ssh/config`, such as `work:owner/repo.git`, without
  `--repo`.
- `scripts/github_settings.py` registers the release GitHub App. GitHub no
  longer refuses it with "Invalid GitHub App configuration: url wasn't
  supplied".

## [2.2.0] - 2026-12-13 - Security auto-merge, Zensical docs and push-time secret audits

### Added

- `ascii_only`: a pre-commit hook runs the non-ASCII check on every commit.
- pytest runs personal tests in `.local/tests`, kept out of git, along with
  `tests/`.
- Optional automatic merge of Dependabot security fixes.
- Optional automatic patch release with each security fix that reaches users.
- `template.toml`: a token can be limited to some files with `files`.
  `validate` fails on its literal anywhere else, unless the text is listed in
  `exempt`.
- `template.toml`: a feature can list `after_sync` commands, which `new` and
  `update` run in the project.

### Changed

- Tests run in parallel by default (`pytest-xdist`). Pass `-n 0` to run them
  in series.
- Agents skip `slow` tests before each commit, and run the full suite before a
  push or a release (`AGENTS.TESTING.md`).
- Unaudited detect-secrets findings block the push instead of the commit, even
  a finding that a later commit removed. Commit the audit labels before you
  push.
- **Breaking:** publishing the docs site is now the `github_pages` feature, off
  by default, and uses GitHub's Pages actions: no workflow job can push to the
  repo. To keep publishing an existing project, turn `github_pages` on when
  `update` asks (for `update -y`, first add `github_pages = true` under
  `[features]` in `.template.toml`), set the repo's Pages source to
  "GitHub Actions" (Settings, Pages), then delete the `gh-pages` branch. To stop
  publishing, leave it off, unpublish the site (Settings, Pages), delete the
  `gh-pages` branch and `.github/workflows/docs.yml`, and remove the
  `Documentation:` line from `README.md`: `update` removes none of these.
- `mkdocs`: the docs site builds with Zensical instead of MkDocs and Material
  for MkDocs, which reaches end of life on May 5, 2027. `mkdocs.yml` stays.
  Build with `uv run zensical build --strict`, and preview with
  `uv run zensical serve`. The site has Zensical's new look and loads no fonts
  from Google.

### Fixed

- The sync steps in a new project's `.template.toml` name the template's
  checkout `../python_repo_template`, the folder `git clone` makes, not
  `../template`. In an existing project, change the four lines by hand: `update`
  does not rewrite them.
- Projects on a Python version other than the template's keep its security
  floors; `update` restores them.

## [2.1.0] - 2026-12-12 - Releases, multi-job containers and optional secrets

### Added

- `config_system`: optional secrets, with `secret(required=False)`.
- `scripts/new_release.py` releases a project, running optional steps in
  `scripts/release/`.
- `scripts/wait_for_ci.py` waits for a pushed commit's GitHub Actions jobs.
- `container_job`: a repo can run several jobs from one image.
- `container_job`: an optional storage account for job output.
- `container_job`: the script removes resources its config no longer lists.
- An optional test that fails on non-ASCII characters (`ascii_only`).
- `<template-only>` blocks can depend on a project value, such as its Python
  version.
- `new` creates an empty `.local/` folder.
- Dependabot assigns its pull requests to your GitHub user.

### Changed

- **Breaking:** before its next `update`, an existing project needs
  `repo = "<repository name>"` and `repo_owner = "<owner>"` under `[values]`
  in `.template.toml`.
- **Breaking:** `container_job`: the script and its config moved from
  `scripts/` to `container_deploy/`. Commit your config as
  `container_deploy/container_job.toml`.
- **Breaking:** `container_job`: new config layout, versioned by
  `config_format`. Move `[job].ci_identity` to `[ci].identity`,
  `[key_vault].secrets` to each `[[identity]]`, and `[alert].rule` to each
  `[[job]]`'s `alert_rule`.
- **Breaking:** `container_job`: the image workflow reads the repo variable
  `CONTAINER_APP_JOBS` in place of `CONTAINER_APP_JOB`. The script sets it.
- **Breaking:** `container_job`: jobs run on Azure's default network, which
  costs less. To move: set `config_format = 2`, delete the `vnet*` and
  `subnet*` keys, give `environment` a new name, and allow all networks on the
  Key Vault firewall. Delete the jobs, re-run the script, and redeploy each
  image. Then delete the old environment and virtual network.
- Commit rules moved from `AGENTS.COMMITTING.md` into `CONTRIBUTING.md`, which
  every project now has. `update` removes the old file and the
  `contributing_guide` option.
- `config_system`: a secret with no storage name in `config.toml` uses its
  default name.
- CI installs the newest uv allowed by `required-version`.
- Dependabot and `uv lock --upgrade` no longer pick up breaking upgrades.
- `AGENTS.RELEASING.md` audits with `audit-dependencies --fix` and finishes
  the changelog from `[Unreleased]`.

### Fixed

- `update` keeps a project's private git dependency settings.
- `.gitignore` ignores env files again, except `.env.example`.
- Projects without `secret_storage` no longer get its tests.
- `config_system`: `show` prints every setting even when some are invalid.
- `config_system`: missing-value errors name the right `set` command.
- `new` and `update` write `.template.toml` with LF line endings on Windows.
- `CONTRIBUTING.md` gives the right clone URL and targets `develop`.
- CI, the security audit and the image build run on every pull request.
- `new`'s next steps create the `develop` branch.
- Agent rules cover only a project's own features.
- `mkdocs`: the docs home page installs from the project's repo.
- `uv sync` works on Windows without a C compiler.

### Security

- **Breaking:** `container_job`: each repo's registry roles reach only its own
  image. An existing registry needs role assignment mode "RBAC Registry + ABAC
  Repository Permissions"; the script prints the command to switch it.
- `container_job`: jobs pull their image by digest, not by tag.
- Security floors for 15 transitive dependencies.
- `filelock` raised to `>=4.3.0` (GHSA-22wc-j8c9-7gxg and others).

## [2.0.0] - 2026-11-09 - Template sync

### Added

- `scripts/template_sync.py`, which creates projects from the template (`new`)
  and keeps them in sync with it (`check`, `update`), as `template.toml`
  directs. Template changes reach a project as updates to the files the
  template owns and as 3-way merges into shared files such as `pyproject.toml`.
- `new` asks which optional features, license and Python version the project
  uses, and asks only for the values those choices need. It then bootstraps
  the project: lockfile, secrets baseline and git hooks.
- A project's Python version can be the newest (the default), one pinned
  version, or every supported version for a library. CI tests each version the
  project supports.
- An optional `container_job` feature, for packages that run as a scheduled
  Azure Container Apps job: the image build, a deployment workflow with weekly
  rebuilds, and a script that creates and updates the job's Azure resources.
- Dependabot support for private git dependencies.
- A documentation site for the template, published to GitHub Pages.
- The template's own `LICENSE` (MIT).

### Changed

- **Breaking:** a project is created by running `template_sync.py new` from a
  template checkout, instead of by cloning the template and running its setup
  scripts.
- The template targets Python 3.15, with uv 0.13.
- Pre-commit hooks run from the project's virtual environment, so their
  versions come from `uv.lock` and update with the other dependencies.
- Dependabot opens major-version updates as separate PRs.

### Removed

- **Breaking:** the setup scripts (`scripts/template_setup/`) and
  `scripts/compare_to_template.py`. `template_sync.py` replaces them.
- **Breaking:** the dev helper scripts (worktree, release and editor helpers).
  They are now standalone commands that work in any repo.

### Fixed

- The config tests pass whatever `CREDENTIAL_BACKEND` a project sets.

### Security

- A missing repo list no longer widens the private-dependency token to every
  repo the GitHub App is installed on.
- Upgraded `certifi`, `filelock` and `virtualenv`, and set a `virtualenv`
  floor, to clear known vulnerabilities.

## [1.16.0] - 2026-10-12 - Config open and init --force

### Added

- `config open` opens config.toml.
- `config init --force` replaces the existing config.toml with a new one.
- A dead-code check (vulture) in pre-push and CI.

### Changed

- The private-repo token variable and secret are renamed to `GH_APP_CLIENT_ID`
  and `GH_APP_PRIVATE_KEY`.

### Fixed

- The config error now says to pick a profile when none is selected.
- The CI secret scan no longer fails in projects with private dependencies.
- The CI secret scan no longer fails after a secret is removed on Windows.
- `remove_secret_storage.py` no longer fails on Python versions before 3.14.

### Security

- Upgraded `pyjwt` to 2.15.1 (GHSA-42vr-xj54-vc7v).

## [1.15.0] - 2026-09-20 - Live schema gating

### Changed

- **Breaking:** the shared config test object split in two. `ConfigTestObject`
  is now secret-free and `SecretTestObject` carries the secret;
  `NoSecretsTestObject` is gone. Tests in a synced project that name either
  must move to one of the two.
- `remove_secret_storage.py` checks the schema before deleting anything and
  refuses while `Settings` still declares a secret field, naming the fields to
  fix. `--force` deletes anyway.
- `remove_secret_storage.py` also rewrites the config package docstring,
  which described the machinery it had just deleted and pointed at
  `credential_backend` - a key config.toml rejects once the dispatcher is
  gone. It prints two more follow-ups: set `CREDENTIAL_BACKEND = "none"`, and
  expect `config/cli.py` coverage to drop because its secret commands can
  never run.
- `compare_to_template.py` prints its update offers one line per file, and
  compares `config/__init__.py` leniently once secret storage is removed.

### Fixed

- The config CLI gates on the live schema instead of an import-time snapshot,
  so the secret commands, `init`'s backend prompt, and the `"none"`-policy
  notice follow the project's own `Settings`.
- The shipped config tests no longer read the project's own
  `CREDENTIAL_BACKEND` where they mean the schema they installed themselves,
  so a project that sets it to `"none"` gets a green suite instead of three
  failures.
- The two shipped secrets guards no longer inherit git's hook environment,
  which made both fail when committing from a worktree.

## [1.14.0] - 2026-09-07 - Claude Code hooks removed

### Removed

- The Claude Code hooks and everything that wired them: the hook scripts,
  `wire_hook.py` and `choose_shell.py`, the `[claude]` setup table, the
  `compare_to_template.py` gates, and the hook tests. A setup config that still
  carries the `[claude]` table keeps working; its keys no longer do anything.

### Fixed

- `.secrets.baseline` is tracked in the repository, so a fresh clone and CI have
  the baseline the detect-secrets hook and the audit gate need.
- `compare_to_template.py` no longer compares `.secrets.baseline`, which every
  project scans and audits for itself.

### Security

- Raised the `mkdocs-material` floor to `>=9.7.7` (GHSA-xvg9-69gf-fjrf: DOM XSS
  in search suggestions).

## [1.13.0] - 2026-09-01 - Configurable secret storage

### Added

- A `CREDENTIAL_BACKEND` policy in the settings schema: `"none"` (no secrets at
  all), a backend name (used without prompting), or `"prompt"`.
- Per-secret storage names, held in reserved `<field>_secret_name` config keys
  that `init` and `set-secret` write.
- `option()` and `secret()` field factories in the schema. `secret()` takes no
  value and keeps the resolved secret out of `repr()`.
- Removable secret storage: the `[features].secret_storage` flag and
  `remove_secret_storage.py` drop the dispatcher, every backend, and their
  tests, while the rest of the config system keeps working.
- `README.md.FIXME` and `reset_readme.py`, so setup replaces the template's
  README as it already replaced the changelog.
- `--no-remote` on the release and worktree scripts, for repositories with no
  origin.
- detect-secrets as a CI gate: an `audit.yml` job scans every tracked file and
  fails on any baseline entry that is unaudited or confirmed real.
- A ban on inline allowlist pragmas, enforced by a Claude Code hook and by
  `tests/test_no_inline_suppressions_for_secrets.py`, which scans the whole
  repository.

### Changed

- Which backend stores secrets is the user's choice, not the developer's. The
  hardcoded `keyring` default is gone, `set`/`unset` accept the reserved backend
  keys, `init` prompts for one, and each backend declares its own config keys --
  so deleting a backend file also removes its keys from the legal config.
- The CLI asks for a secret's name and its value separately, masking only the
  value, and never asks for a value on a read-only backend such as keyvault.
- `keyring` and `keyvault` moved from dependency groups to extras, so an end
  user of an installed package can opt into a backend.
- `scripts/setup.toml` renamed to `scripts/template_setup.toml`, to keep it
  distinct from the per-user runtime `config.toml`. Rename yours when adopting
  the updated scripts.
- `compare_to_template.py` diffs the content of `config/schema.py`, leniently.

### Fixed

- The azure SDK is no longer forced onto every downstream install; it ships in
  the `keyvault` extra alone.
- Hook wiring travels between machines. Hooks are wired in exec form and run
  under `uv run --no-project`, instead of relying on a shell and an interpreter
  name that is missing or a stub on other platforms.

### Security

- Secret values can no longer originate in source: `secret()` cannot express a
  default, and the resolver rejects a schema that gives one.
- `.claude/settings.json` denies regenerating `.secrets.baseline` from scratch,
  which would discard its audit history.

## [1.12.0] - 2026-07-20 - Setup from one config file

### Added

- `scripts/setup.toml` drives the whole template setup: every choice lives in
  one file that `setup_new_project.py` validates at once, previews, and applies
  with a single confirmation.
- A pre-push pre-commit stage running `uv lock --locked`, `uv audit`, and the
  offline test suite. The commit-time hooks no longer re-run on push.
- Destructive tests split into `destructive_local` and `destructive_remote`,
  each with its own flag and proof-of-disposability check, so opting into one
  cannot arm the other.

### Changed

- `compare_to_template.py` reads the feature choices and excludes a declined
  feature's files entirely, instead of marking them optional.
- The committed VS Code workspace hides less from the explorer and drops its
  auto-approve stubs.

### Fixed

- The offline test filter named the retired `integration` marker instead of
  `live`, letting live tests into offline runs.
- Setup no longer leaves behind tests for hooks it deleted.
- Credential setup stops hiding non-secret fields; only passwords and client
  secrets are masked.

## [1.11.0] - 2026-07-13 - Command hook parity

### Added

- The bash command hook gained the checks its PowerShell counterpart already
  had, and both gained opt-in debug logging via `CLAUDE_HOOK_DEBUG_LOG`.

### Changed

- Both command hooks block a leading `cd` outright, and the bash hook accepts
  `bash script.sh` as the single script-invocation form.

## [1.10.0] - 2026-07-12 - Dependency floors and worktree guards

### Added

- `scripts/update_floors.py`, which raises each direct dependency's `>=` floor
  to the newest version its upper bound allows and reports the majors a cap
  holds back.
- A `remove_worktree.py` preflight that aborts when a config file copied into
  the worktree (rather than symlinked) has diverged, so force-removal cannot
  discard it.
- GitHub App token authentication in the docs workflow, matching `ci.yml` and
  `audit.yml`.

### Changed

- `complete_worktree.py` takes the PR title from `PR.md` front-matter instead of
  the last commit subject, and aborts when it is missing.
- `compare_to_template.py` version-checks every `scripts/*.py` helper, not only
  itself.

### Fixed

- A worktree opened from a repository with an active venv no longer inherits the
  parent `.venv`.
- Restored Python 3.10 compatibility in the dev scripts and the stub guard, via
  the `tomli` backport.

### Security

- Raised the `pytest` floor to `>=9.0.3` (GHSA-6w46-j5rx-g56g) and the
  `python-dotenv` floor to `>=1.2.2` (GHSA-mf9w-mj56-hr94).

## [1.9.0] - 2026-07-06 - Side-by-side template diffs

### Changed

- `compare_to_template.py` opens drift as side-by-side diffs in VS Code, with
  `--diff-tool` to choose the editor and a fallback to terminal unified diffs.
  `README.md` is compared for existence only, since every project rewrites it.

## [1.8.1] - 2026-07-06 - Cross-platform type check

### Fixed

- The Windows-only `os.startfile` call in the file-opening helpers is guarded on
  `sys.platform`, so mypy passes off Windows.

## [1.8.0] - 2026-07-06 - Settings and gitignore helpers

### Added

- `scripts/open_claude_settings.py` and `scripts/open_gitignore.py`, which open
  the project, local, and global copies of those files in a resolved editor.

### Changed

- CI's `check` job runs on Linux, macOS, and Windows, so the cross-platform
  helpers are exercised everywhere. Branch protection now expects the per-OS
  status checks.

### Fixed

- `_cli.py`'s Windows ANSI console setup is guarded on `sys.platform`, so mypy
  passes off Windows.

## [1.7.0] - 2026-07-04 - Template drift detection

### Added

- `scripts/compare_to_template.py`, which replays the setup transformations and
  reports where a generated project has drifted from the template.
- `tests/test_mypy_stub_guard.py`, which fails when mypy config silences an
  import whose type stubs are published on PyPI.
- A committed `.claude/settings.json` with deny rules, so agents cannot
  hand-edit `uv.lock`.

### Changed

- `scripts/` is type-checked and coverage-measured, and mypy's targets live in
  `pyproject.toml` so the docs, CI, and pre-commit cannot drift apart.
- The setup steps that own `.claude/settings.json` refuse to run on an
  unreadable or invalid file, instead of starting fresh and discarding its
  contents.

### Fixed

- Ruff's py314 formatter had rewritten `except (A, B):` into the PEP 758 form, a
  syntax error on Python 3.13 that broke the copied helper scripts and hooks.

## [1.6.0] - 2026-06-29 - Private dependencies in CI

### Added

- A commented GitHub App token block in the CI and audit workflows for
  installing private dependencies, documented in the README.
- An opt-in hook that asks for approval before Claude writes to its auto-memory
  directory.

## [1.5.1] - 2026-06-25 - Worktree safety

### Added

- Cross-device PR handoff in `complete_worktree.py`, for a device with no
  authenticated `gh`: the PR body travels to another device as a git note.

### Changed

- `new_worktree.py` syncs the base branch with origin before creating the
  worktree, and `remove_worktree.py` warns before discarding uncommitted changes
  or unpushed commits.
- The worktree scripts reject malformed slugs instead of building an invalid
  branch name.

### Removed

- The `WT_HOME`, `WT_BASE`, and `WT_PREFIX` overrides. The worktree directory
  and branch prefix are now fixed.

## [1.5.0] - 2026-06-17 - Optional docs, licenses, Python 3.14

### Added

- `remove_mkdocs.py`, which drops the documentation site and every reference to
  it, for projects that do not want one.
- `set_version.py` and `reset_changelog.py` setup steps, which reset the
  project's version and replace the template's changelog history.
- A proprietary (internal-use) license option.

### Changed

- Setup asks whether to install the Claude Code hooks at all; declining removes
  them instead of wiring any.
- The default Python target rose from 3.13 to 3.14 everywhere it is declared.

### Removed

- `pydantic-settings`, an unused runtime dependency.

## [1.4.0] - 2026-06-16 - Modular credentials

### Added

- `choose_shell.py` and `set_python_version.py` setup steps.
- A `__version__` on every dev helper script, so copies can be compared across
  repositories.
- `--no-version` on `push_new_tag_to_main.py`, which merges, tags, and pushes
  without changing the version.

### Changed

- `push_new_tag_to_main.py` fast-forwards the source branch and `main` before
  merging, so a release cannot be cut from a stale branch.
- Credentials are modular: the Key Vault backend moved into its own lazily
  loaded module, the default backend is keyring, and settings load from `.env`.

## [1.3.0] - 2026-06-12 - Release script arguments

### Added

- `-y/--yes` on `push_new_tag_to_main.py`, for non-interactive releases.

### Changed

- `push_new_tag_to_main.py` takes the bump level as a positional argument
  instead of `--bump`.

## [1.2.1] - 2026-06-11 - Worktree picker

### Added

- `remove_worktree.py` shows a picker of open worktrees when run without a slug.

### Changed

- Template cleanup removes the dev-script tests while keeping the scripts.

### Fixed

- `complete_worktree.py`'s clean-tree check exempts an uncommitted `PR.md`.

## [1.2.0] - 2026-06-11 - Interactive worktree scripts

### Added

- `-y/--yes` on the worktree scripts, and a `CLAUDE.md` redirecting to
  `AGENTS.md`.

### Changed

- `new_worktree.py` is interactive like the other helpers: a setup summary,
  per-step confirmations, and streamed output.

## [1.1.0] - 2026-06-10 - Python template setup suite

### Added

- `scripts/template_setup/`, the suite that turns the template into a new
  project: rename it, strip the template headers, set the GitHub user, choose a
  license, sweep the FIXMEs, reinitialize git, then remove itself. Every step
  previews its changes and asks before applying.
- A startup warning when the scripts run under plain Git Bash, where interactive
  prompts can freeze.

### Changed

- The worktree and release helpers were rewritten from PowerShell and shell into
  stdlib-only Python sharing an interactive `_cli` module.
- The standalone shell and PowerShell unwanted-strings scanners became a single
  pytest scan.

## [1.0.2] - 2026-06-09 - Worktrees and string scanning

### Added

- `New-Worktree.ps1`, for creating git worktrees.
- An unwanted-strings scan, as a shell scanner and a pytest test.

### Fixed

- The dev and release scripts derive the package name instead of hardcoding it.
- A delay between `uv` commands, avoiding intermittent "uv.exe busy" errors on
  Windows.

## [1.0.1] - 2026-06-02 - Initial release

Initial release: a Python project template scaffold.

### Added

- A `src/`-layout package managed with uv, with `pyproject.toml`, pre-commit,
  ruff, and mypy configured.
- GitHub issue and pull-request templates, Dependabot config, and the CI, audit,
  and docs workflows.
- Selectable MIT, Apache-2.0, and GNU licenses, and a MkDocs documentation site.
- Dev scripts for keyring-based credential setup and release tagging, and test
  scaffolding for settings and keyring-backed credentials.
- `AGENTS.md` agent instructions.

[Unreleased]: https://github.com/DrollRobot/python-repo-template/compare/v2.4.0...HEAD
[2.4.0]: https://github.com/DrollRobot/python-repo-template/compare/v2.3.0...v2.4.0
[2.3.0]: https://github.com/DrollRobot/python-repo-template/compare/v2.2.0...v2.3.0
[2.2.0]: https://github.com/DrollRobot/python-repo-template/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/DrollRobot/python-repo-template/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.16.0...v2.0.0
[1.16.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.15.0...v1.16.0
[1.15.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.14.0...v1.15.0
[1.14.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.13.0...v1.14.0
[1.13.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.12.0...v1.13.0
[1.12.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.11.0...v1.12.0
[1.11.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.10.0...v1.11.0
[1.10.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.9.0...v1.10.0
[1.9.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.8.1...v1.9.0
[1.8.1]: https://github.com/DrollRobot/python-repo-template/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.5.1...v1.6.0
[1.5.1]: https://github.com/DrollRobot/python-repo-template/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/DrollRobot/python-repo-template/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/DrollRobot/python-repo-template/compare/v1.0.2...v1.1.0
[1.0.2]: https://github.com/DrollRobot/python-repo-template/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/DrollRobot/python-repo-template/releases/tag/v1.0.1
