# Inline secret suppressions: check only added lines, with a project allow list

## Intent

A project must be able to choose where a detect-secrets inline suppression
comment is allowed, such as agent instructions that quote the comment. Today it
cannot: the commit hook and the test suite both scan every file in the repo,
and the only exemption list (`EXEMPT_PATHS`) sits in a managed file that
template sync overwrites.

## Goals

- The `no-inline-secret-suppressions` commit hook checks only the lines a
  commit adds (`git diff --cached`).
- A suppression already committed is never flagged again.
- The hook skips files that match a pattern in `pyproject.toml`:

  ```toml
  [tool.secrets-inline-suppressions]
  allow = ["*.md", "docs/*"]
  ```

  New projects start with `*.md` and `docs/*`.

## Non-goals

- No whole-repo scan anywhere. The pytest gate that scans every file git would
  commit is removed, so CI no longer scans for suppressions.
- The Claude Code steering hook that stops agents writing the comment is not
  changed.

## Approaches

- **A: commit past the check once** (`SKIP=no-inline-secret-suppressions`). No
  record of where suppressions are allowed, and an agent can skip it the same
  way.
- **B: allow list in `pyproject.toml`** (picked). The choice is recorded and
  reviewed in diffs. `pyproject.toml` is a `merge` file, so template sync keeps
  a project's own patterns. `.pre-commit-config.yaml` was ruled out because it
  is `managed`.

## Builder's calls

- Patterns use `fnmatch.fnmatchcase` on the repo-relative POSIX path, so `*`
  also matches `/`: `*.md` matches Markdown files in any folder.
- No table or no `allow` key means no file is allowed.
- The diff is read with rename detection, so moving a file that holds a
  suppression does not flag it.
- The check stays in `tests/test_no_inline_suppressions_for_secrets.py`, run
  as a script by the hook. The file keeps the unit tests for the patterns and
  the diff parsing.
