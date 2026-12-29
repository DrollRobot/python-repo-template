# Usage

`scripts/template_sync.py` creates projects from the template and syncs them with it. Run it
from a checkout of the template. Each command takes the path to the project as its argument.

```bash
uv run scripts/template_sync.py new ../my-widget       # create a project
uv run scripts/template_sync.py check ../my-widget     # show what a sync would change
uv run scripts/template_sync.py update ../my-widget    # sync the project
```

Every project holds one file from the template's sync tool, `.template.toml`, the project
config. It records the pinned template commit: the template commit that the project was last
created or synced from. It also holds the project's values, its feature choices and its
overrides. [Configuration](configuration.md) lists each setting in it.

The sync tool reads the project config from the project's root first, then from
`.local/.template.toml`. Git ignores `.local/`, so a project that keeps its config there has
no file from the template in its history.

## Create a project: new

`new` writes the template's files into a new folder, as a new project.
[Getting started](getting-started.md) walks through the questions it asks and the steps
after it.

| Argument | What it does |
| --- | --- |
| `DIR` | The folder to create. It must not exist, or must be empty, or must be an empty git repository. |
| `--remote-url URL` | Gives the project's git remote instead of asking for it: a repo on `github.com` or `<org>.ghe.com`, over HTTPS or SSH. `new` adds it as `origin` and points the project's links to it. |
| `--set KEY=VALUE` | Gives a value instead of asking for it. Repeat it for each value. |
| `--feature NAME=true\|false` | Turns a feature on or off instead of asking. Repeat it for each feature. |
| `-y`, `--yes` | Asks nothing. Every value and feature you did not give takes its default. Without `--remote-url`, the project has no remote. |
| `--no-bootstrap` | Skips the commands listed under `[new]` in `template.toml` and prints them instead. |
| `--no-submodules` | Skips `git submodule add`. Use it with no network. |
| `--force` | Runs even when the template checkout has uncommitted changes. |

## See what a sync would change: check

`check` compares the project with the template's current commit. It writes nothing.

```bash
git -C ../python-repo-template pull
uv run scripts/template_sync.py check ../my-widget
```

It lists each file a sync would change, and each managed file that was edited in the project
(drift).

| Argument | What it does |
| --- | --- |
| `DIR` | The project. |
| `--all` | Also lists the files that are up to date. |
| `--strict` | Exits with code 1 when a sync would change any file. Without it, `check` exits with 1 only on drift. |

## Sync a project: update

`update` brings the template's changes since the pinned template commit into the project. It
then records the template's current commit as the new pinned template commit. Commit your work
in the project first, then review the result with `git diff` before you commit it.

```bash
uv run scripts/template_sync.py update ../my-widget
```

| Argument | What it does |
| --- | --- |
| `DIR` | The project. |
| `--seed` | Also writes the seed files the template added since the pinned template commit. |
| `-y`, `--yes` | Asks nothing. A feature the template added since the pinned template commit takes its default. |
| `--force` | Runs even when the project or the template checkout has uncommitted changes. |
| `--all` | Also lists the files that are up to date. |

## What a sync does to each file

`template.toml` gives each file a strategy:

- **Managed** files belong to the template. `update` replaces the project copy with the
  template copy. `check` reports an edit in the project as drift.
- **Merge** files are edited by both the template and the project, such as `pyproject.toml`,
  `AGENTS.md` and `.gitignore`. `update` merges the template's changes into the project copy.
  When both sides changed the same lines, it writes conflict markers into the file, as git
  does. `update` also restores a merge file that the project does not have. To keep one
  deleted, set it to `ignore` under [`[overrides]`](configuration.md#overrides).
- **Seed** files, such as `README.md` and `src/<package>/main.py`, are written once, by `new`.
  The project owns them after that. `update --seed` writes the seed files the template added
  since the pinned template commit.

## Fork a managed file

To keep your own version of a managed file, give it an override in the project config. For
example, add this under `[overrides]` in `.template.toml`:

```toml
"src/my_widget/config/cli.py" = "merge"
```

With `merge`, `update` merges the template's changes into your copy. With `ignore`, `update`
leaves the file alone.

## Move to another Python version

A project keeps the Python version it was created with when the template moves to a newer one.
To move it:

1. Change `python` in `.template.toml`.
2. Run `update`. It rewrites the managed files that name the version.
3. Make the same change by hand in the merge files that name the version: `pyproject.toml`,
   `.python-version` and `CONTRIBUTING.md`. `update` keeps the project copy of each one.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Clean, or the sync was applied. |
| 1 | Drift, conflicts, a sync that would change files (`check --strict`), or a failed `new` bootstrap command. |
| 2 | An error in `template.toml`, in `.template.toml`, or in the arguments. |
