# python-repo-template

My goal with this project is to create a baseline for new python projects with the
most commonly used tools and community best practices.

It's mostly for personal use. But maybe others will have suggestions? Or find it
useful themselves?

NOTE: Versions follow `major.minor.patch`, but minor releases often include breaking changes.
Check the [changelog](https://github.com/DrollRobot/python-repo-template/blob/main/CHANGELOG.md)'s **Breaking** entries before syncing.

NOTE: I am not a professional developer! This is very much a learning project.

# Tool choices
Based on personal preference, and what I understand are the most widely used
tools in the Python ecosystem.

- **uv** for dependency management and virtual environments. Fast. Allows very simple
   package install directly from Github.
- **pre-commit** for git hooks to run checks before commits.
- **ruff** for linting and formatting. Fast.
- **mypy** for static type checking.
- **vulture** for dead code detection.
- **pytest** for testing. Runs tests in parallel with **pytest-xdist**.
- **Zensical and mkdocs** for documentation, with optional publishing to GitHub
   Pages. (Zensical is beta, replacing mkdocs-material)
- **keyring** for local credential storage (optional backend). Cross-platform. Allows
   never keeping secrets in the repo.
- **Azure Keyvault** for remote secret storage (optional backend).
- **detect-secrets** for real-time secret scanning. Helps prevent accidental leaks.
- **GitHub Actions** for CI and docs deployment. Free for public repos, and widely used.
- **VSCode** for development. Most popular IDE. Lots of documentation. Many extensions.

# Features

- **Template sync.** A script creates a project from the template, asking which optional
  features to include. Later, it brings the template's changes into the project. It merges
  them into files the project has also edited, such as `pyproject.toml`.
  See the [usage](https://drollrobot.github.io/python-repo-template/usage/) docs.
- **Configuration system.** An optional feature that allows keeping a project's settings
  in a `config.toml` file in the OS's user config folder. A config command creates and
  edits the file. The config system integrates with the chosen secrets backend, keyring or
  Keyvault.
  See the [config system](https://drollrobot.github.io/python-repo-template/config-system/)
  docs.
- **Logging.** An optional feature that sets up logging to the terminal and to a file in the
  OS's user log folder. It hides secrets read from the secrets backend, and adds `-v` and
  `-q` to the command line.
  See the [logging](https://drollrobot.github.io/python-repo-template/logging/) docs.
- **Terminal output.** An optional feature that adds a `rich` style module: panels, tables, a
  status line and a progress bar. Piped output stays plain text.
  See the [terminal output](https://drollrobot.github.io/python-repo-template/rich/) docs.
- **Azure container jobs.** An optional feature that runs the package as one or more
  scheduled Azure Container Apps jobs. CI builds the image and points the jobs at it.
  See the [container job](https://drollrobot.github.io/python-repo-template/container-job/)
  docs.
- **Automatic security releases.** Optional features that merge Dependabot security fixes
  once CI passes, and release a patch version when a fix reaches the package's users. No
  manual steps after a one-time setup. See the
  [security auto-merge](https://drollrobot.github.io/python-repo-template/security-automerge/)
  docs.

# Documentation

- [Getting started](getting-started.md): create a project from the template.
- [Configuration](configuration.md): every value, feature and override in a
  project's `.template.toml`.
- [Usage](usage.md): the `new`, `check` and `update` commands, and bringing the
  template's later changes into a project.
- [Development](development.md): set up, test and contribute to the template.
- [Config system](config-system.md): how a project's settings and secrets work.
- [Logging](logging.md): set up a project's log outputs, formats and secret hiding.
- [Terminal output](rich.md): print panels, tables and progress bars in one style.
- [GitHub settings](github-settings.md): the settings a project's GitHub repo gets,
  and the script that applies them.
- [Private dependencies](private-dependencies.md): let CI and Dependabot read
  private git dependencies.
- [Container job](container-job.md): run the package as one or more scheduled
  Azure Container Apps jobs.
- [Security auto-merge](security-automerge.md): merge, and optionally release,
  Dependabot security fixes on their own.
- [Changing the template](changing-the-template.md): for the template's
  maintainers.

The source is at
[github.com/DrollRobot/python-repo-template](https://github.com/DrollRobot/python-repo-template).
