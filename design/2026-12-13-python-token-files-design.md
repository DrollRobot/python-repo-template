# Design: replace the Python version token only where it means the Python version

Date: 2026-12-13

## Intent

`template.toml` makes the bare string `3.15` a token for the project's Python version.
`scripts/template_sync.py` replaces every occurrence of a token's literal in every shipped file.
So every `3.15` in a shipped file becomes the project's Python version, including text where
`3.15` means something else.

Two of those places are security floors for idna that `audit-dependencies` added to
`pyproject.toml`:

- `"idna>=3.15",  # added by audit-dependencies`, in the `keyvault` extra.
- `idna = { safe-floor = "3.15", ... }`, in `[tool.audit-dependencies.transitive]`.

A project made with `python = "3.12"` gets `idna>=3.12` and `safe-floor = "3.12"`. A project
made with `python = "all-supported"` gets `3.11`. Both lose the floor, and nothing reports it.
This happened in a real project made with `--set python=3.12`, and it was fixed there by hand.

A third place is a comment in `pyproject.toml`, `# Oldest uv that can install Python 3.15`,
above `required-version = ">=0.13.7"`. In a 3.12 project it reads "Python 3.12", which is
false: uv 0.13.7 is not the oldest uv that can install Python 3.12.

The maintainer has run into this kind of collision repeatedly. The fix must stop it for good,
including after the template moves to the next Python version, when that version's string
becomes the literal.

## Goals

- A project made with any `python` value keeps both idna floors at 3.15.
- The `required-version` comment is true in every project, whatever its Python version.
- Text that contains the python literal but is not the project's Python version cannot be
  rewritten without a check failing (`validate` or a test).
- Existing projects get the floors back on their next `update`, with no manual step.

## Non-goals

- Editing or moving the idna lines. `audit-dependencies --fix` writes them.
- Changing how the other tokens (project name, GitHub user, repo links) are matched. Their
  literals are long and distinctive. They can use the new mechanism later if they need it.

## Anti-goals

- A fix that repairs today's three collisions but lets the next one through without a report.
- A check that leaves rewriting as the default when it is skipped. A skipped check must leave
  text as written, not rewrite it.
- A check whose easiest way out is to change a version floor.

## Constraints

- `.python-version` holds only the version, with nothing around it. Only the bare literal can
  match it.
- `scripts/template_sync.py` uses the standard library only.
- The manifest format number must rise (to 7; format 6 added `after_sync`). `check` and
  `update` parse the manifest as it was at a project's pin, so formats 1-6 must stay readable.
- Every file must stay valid with `<template-only>` markers in place.

## How it works today

- `substitute()` builds one regular expression from every token literal, longest first, and
  replaces each match in one pass. Nothing can exempt a piece of text.
- Six places in shipped files hold a bare `3.15`, one that is not part of a longer token such as
  `==3.15.*`. Three are the Python version: `.python-version`, mypy's
  `python_version = "3.15"` in `pyproject.toml`, and `placeholder: "3.15"` in the bug report
  form. Three are not: the two idna floors and the uv comment.
- `update` renders the base of its 3-way merge with the manifest at the project's pin. So once
  the template stops rewriting the floors, the merge sees the template change `3.12` back to
  `3.15` and applies it. A project whose copy was fixed by hand already matches and merges
  cleanly.

## Approaches

1. **Replace the bare literal only in files the token lists (chosen).** A token gets a `files`
   list. Outside those files its literal is left as written. The other real uses of the version
   get longer tokens. A list of exempt texts names the occurrences that are not the version.
   `validate` fails on any other bare occurrence. If the check is ever skipped, text that no
   token claims is left as written. The worst case is a stale `3.15` in a comment, not a lowered
   security floor.
2. **Keep replacing everywhere, and skip listed exceptions.** Same exception list and same
   check, but the bare token still applies in every file. Less code, because tokens need no
   per-file rules. If the check is skipped, unknown text is rewritten. That is how the idna
   floor was lowered, so this fails the second anti-goal.
3. **Mark exceptions inside the files.** Rejected. `audit-dependencies --fix` writes the idna
   lines, so a marker on them would have to survive that tool rewriting them. A list in
   `template.toml` does not have that problem.

The maintainer chose approach 1.

## Design

### Manifest format 7: `files` and `exempt`

- `files` (in a `[tokens]` table): a non-empty list of globs over template paths, with the same
  syntax as `[base]` rules. The token's literal is replaced only in the contents of those
  files. A token with `files` never renames a path.
- `exempt`: texts outside `files` that hold the literal but are not the token's value. Each must
  contain the literal, so a Python bump that renames the token makes stale entries fail at
  parse time. `exempt` needs `files`, because without `files` the token is replaced everywhere.
- Both keys are refused in a manifest that declares a format below 7.

### The check in `validate`

- For each token with `files`, `validate` scans every shipped text file the token does not apply
  in. It scans only lines that reach at least one project: marker lines and untagged
  `<template-only>` blocks are left out, and tagged blocks are kept.
- It matches the way `substitute()` does, longest first, against the token's literal, its exempt
  texts, and every other token that applies in that file. So `==3.15.*` or an exempt text claims
  the occurrence before the bare literal can.
- A bare match is an error naming the file and its line in the template. The message tells the
  maintainer to decide what the text means: if it is the project's value, use a longer token;
  if not, add the text around it to `exempt`.
- An exempt text found in no shipped file, and a `files` glob that matches no shipped file, are
  warnings. The real-template test fails on any warning, so stale entries are caught in CI.

### The real template

- `[tokens."3.15"]` gets `files = [".python-version"]` and three exempt texts: the two idna
  lines and the uv comment.
- New tokens `python_version = "3.15"` and `placeholder: "3.15"`, each with an `all-supported`
  alias, cover the two other real uses of the version.
- The uv comment is exempt rather than reworded. uv 0.13.7 is the oldest uv that can install
  Python 3.15, and that is true in a project on any version.

### Tests

- Fixture tests in `tests/test_template_sync.py` cover parsing, `applies_in`, path mapping,
  `new` for each kind of `python` value, the repair of an existing project through `update`,
  and each error and warning of the check.
- `tests/test_template_manifest.py` checks that a project on any Python version has the same
  `audit-dependencies` table and `keyvault` extra as the template, and that every exempt text
  reaches the project unchanged.

## Calls made without the maintainer

- The uv comment is exempt, not reworded.
- The bug report placeholder gets a token, so it shows the project's version.
- `Manifest.keys_in` is unchanged. `new` may ask for a key whose only literal sits outside its
  files. Asking for an unused value does no harm.

## Left to the builder

- Internal helper names beyond those in the plan, and how globs are compiled and cached.
- The exact wording of the docs sections, within the facts the plan lists.

The implementation plan is `design/2026-12-13-python-token-files-plan.md`.
