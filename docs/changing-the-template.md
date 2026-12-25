# Changing the template

For the template's maintainers.

## Classifying files

- Classify every new tracked file in `template.toml`, under `[base]` or the
  feature it belongs to.
- Files only projects get live under `child/`, which `[paths]` maps to the
  project's root: `child/README.md` becomes the project's `README.md`.
- Moving a file in the template is safe as long as it still lands on the same
  project path: `update` treats the new path as the old file, and merges
  against the old path's content.
- The template's own README, `mkdocs.yml` and `docs/` (this site) are
  excluded: projects get `child/mkdocs.yml` and `child/docs/` instead. Files a
  project ships can't link to this site, because token substitution would
  rewrite the URL; they name the page instead, as `docs/<page>.md` in the
  template.

## Keeping parts of a file out of child projects

Wrap anything that must not reach projects in a `<template-only>` block: a
line holding only the tag in the file's comment syntax (`# <template-only>` ...
`# </template-only>`). Tagged blocks (`feature="mkdocs"`, `feature="!mkdocs"`,
`feature="a|b"`) reach only the projects whose features match.

A block can also depend on one of a project's values: any `[tokens]` key in
`template.toml`. `# <template-only python="3.15|all-supported">` keeps the
block only in projects whose `python` value is `3.15` or `all-supported`. Use
it for a setting that only one Python version needs. When the template moves
to a new Python release, check each such block.

A `!` before a value means every other value (needs `manifest_format = 8`).
`<template-only github_host="!none">` keeps the block in every project whose
`github_host` value is not `none`.

A block can have two conditions, and is kept only when both hold (needs
`manifest_format = 8`):
`<template-only feature="github_pages" github_host="github.com">`.

## Running commands in projects

`[new].bootstrap` lists commands `new` runs once in a new project. A feature
can also list commands that run after every `new` and `update` while it is on
(needs `manifest_format = 6`):

```toml
[features.example]
after_sync = [{ run = ["uv", "run", "scripts/example.py"] }]
```

`[base]` can list `after_sync` commands too (needs `manifest_format = 9`). They run in
every project, before the features' commands.

The commands run in manifest order, after the bootstrap. A command that fails is
reported and the rest still run; the exit code does not change. A command whose
Python script the project does not have is skipped. With
`--no-bootstrap`, or when `update` leaves conflicts, they are printed to run by
hand instead.

## Linking to a project's repo

A project's repository may be on `github.com` or `<org>.ghe.com`, or the project
may have none. It may be owned by an organization rather than the project's GitHub
user, and its name may be spelled unlike its package. Write these forms, which take
the repository's host, owner and name:

- A link to the repo: `https://github.com/DrollRobot/python-repo-template`. Put it in a
  `<template-only github_host="!none">` block, so a project with no GitHub repo
  does not get it. If the text is needed without the link, add a
  `<template-only github_host="none">` block.
- A link to its docs site: `DrollRobot.github.io/python-repo-template`. Put it in a
  `<template-only feature="github_pages" github_host="github.com">` block.
- `cd` into a clone: `cd python-repo-template`.

A link to someone else's repo stays as written. When it is a Markdown link to
github.com, `validate` reports it. Add its text, such as
`](https://github.com/astral-sh/uv`, to the `exempt` list of the
`](https://github.com/` token.

Anywhere else, `DrollRobot` is the project's GitHub user and
`python_repo_template` is the package name. A project with no GitHub repo may have
no GitHub user, so put that in a `github_host="!none"` block too.

## Tokens that match other text

A token's literal is replaced wherever it appears. A short literal, such as the
Python version `3.15`, also appears in text that means something else, such as
a dependency's version floor. Limit such a token to the files where the bare
literal is its value (needs `manifest_format = 7`):

```toml
[tokens."3.15"]
key = "python"
files = [".python-version"]
```

`files` holds globs over template paths, like `[base]`. Outside those files the
literal is left as written, and it never renames a path. Write the value there
in a longer form that has its own token, such as `python_version = "3.15"`.

`validate` fails on the bare literal anywhere outside `files`, unless the text
around it is in the token's `exempt` list. Marker lines and untagged blocks do
not count, because no project gets them. When `validate` reports one, decide
what the text means. If it is the project's value, give it a longer token. If
it is not, such as a dependency's version floor, add the text around it to
`exempt`:

```toml
exempt = ['"idna>=3.15"']
```

An exempt text reaches projects as written. `validate` also fails when another
token, or the limited token in its own files, would rewrite part of one.

## Moving to a new Python release

The template is `all-supported`: each Python version token in `template.toml`
is its `all-supported` alias text. Python ships a release in October, and the
oldest version reaches end of life in the same month. Then change the tokens,
their aliases and their literals in the files together:

- Add the new version to the CI matrix token, its alias and `ci.yml`.
- Move the oldest version to the next one in every other token and alias, and
  in `.python-version`, `pyproject.toml`, the badges, `CONTRIBUTING.md` and the
  bug report template.
- The bare version token's `exempt` list moves too. An exempt text that no
  longer holds the new literal fails to parse, and the error names it.
- Check each `<template-only python="...">` block.

`tests/test_template_manifest.py` fails on any literal left behind.

## Checking your changes

- `uv run scripts/template_sync.py validate` checks all of the above; the
  pre-commit hook and CI run it too.
- CI also makes four projects from the template (defaults, every feature off,
  every feature on, no secret storage with one pinned Python version) and runs
  lint and type checks in each. It runs all the tests with every feature on and
  off, only the config system's tests with no secret storage, and no tests with
  the default features. This takes several minutes of CPU time, so other test
  runs skip it. To run it locally:
  `uv run pytest tests/test_template_manifest.py -m live --run-sample-projects`.
- `uv run zensical build --strict` builds this site.
