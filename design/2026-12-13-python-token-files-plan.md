# Limit the python token to listed files - Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The bare `3.15` token is replaced only in `.python-version`, so a project on another
Python version keeps the template's idna security floors, and `validate` fails on any new text
that holds a bare `3.15` without saying what it means.

**Architecture:** A `[tokens]` table gains two keys (manifest format 6). `files` lists the
template paths (globs) where the token's literal is replaced. Everywhere else it is left as
written. `exempt` lists texts outside those files that hold the literal but are not the value.
`validate` fails on every other bare occurrence of a limited literal in text that reaches a
project. The real template then limits `3.15` to `.python-version`, and adds longer tokens for
the two other places that really are the Python version.

**Tech Stack:** Python 3.14+, standard library only (`scripts/template_sync.py` runs stand-alone
through uv). pytest.

**Spec:** `design/2026-12-13-python-token-files-design.md`.

**Format number:** this plan was written against a checkout where the newest manifest format
was 5. The branch starts from `origin/develop`, where format 6 already exists (`after_sync`).
So `files` and `exempt` are format 7: read every format number below as one higher (6 is 7,
5 is 6, "formats 1-5" is "formats 1-6"). Line numbers below may also be off.

**Approach chosen:** Option 1 of two. Option 2 kept the bare token in every file and skipped
listed exceptions. It was rejected because text no token claims would be rewritten if the
check were ever skipped, which is how the idna floor was lowered. With option 1, text no token
claims is left as written.

## Global Constraints

- Done when: a project made with any `python` value keeps both idna floors at 3.15.
- Done when: the `required-version` comment is true in every project, whatever its Python
  version.
- Done when: text that contains the python literal but is not the project's Python version
  cannot be rewritten without a check failing (`validate` or a test).
- `MANIFEST_FORMAT` becomes 6. Formats 1-5 stay readable, because `check` and `update` parse the
  manifest at a project's pin. `files` and `exempt` are rejected in a manifest that declares a
  format below 6.
- Do not edit the idna lines in `pyproject.toml`. `audit-dependencies --fix` writes them.
- `scripts/template_sync.py` stays standard library only.
- ASCII only. Lines of 100 characters at most. Type hints on every signature. Google-style
  docstrings on every function and class.
- Every test carries a scope tag (`unit`, `integration` or `e2e`).
- Never write `python_repo_template`, `python-repo-template` or `DrollRobot` in shipped text
  outside a template-only block.
- Commit with `ssh-add -T "$(git config user.signingkey)" && git commit`. Conventional Commits,
  per `CONTRIBUTING.md#commits`. End each message with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Before each commit: `uv run ruff check .`, `uv run ruff format .`, `uv run mypy`,
  `uv run vulture`, `uv run pytest -m "not slow and not live"`. All must pass.

## Review Focus

1. A `<template-only python="3.15|all-supported">` marker line holds the literal, but marker
   lines never reach a project. `validate` must not fail on it. Test: Task 2,
   `test_limited_token_validate_skips_text_no_project_gets`.
2. The literal inside an untagged `<template-only>` block (like the prose in `AGENTS.md`) never
   ships, so it must pass. Inside a feature-tagged block it ships to some projects, so it must
   fail. Tests: Task 2, `test_limited_token_validate_skips_text_no_project_gets` and
   `test_limited_token_validate_rejects_a_literal_in_a_feature_block`.
3. An existing project pinned to a format-5 template commit already got `idna>=3.12`. Its next
   `update` must restore `3.15` with no conflict, whether its copy is untouched or was fixed by
   hand. Test: Task 1, `test_limited_token_update_restores_what_an_unlimited_token_rewrote`.
4. When the template moves to the next Python, the token is renamed (`3.15` to `3.16`). Any
   exempt text still holding the old version must be reported, not silently kept. Test: Task 2,
   `test_limited_token_exempt_rejects_mistakes` (the "does not hold the literal" case).
5. A limited token must never rename a path. Test: Task 1,
   `test_limited_token_never_renames_a_path`.

---

### Task 1: Replace a limited token only in the files it lists

**Files:**
- Modify: `scripts/template_sync.py` (module docstring; format history at lines 91-103; `Token`
  at 674-747; `Manifest` at 825-903; `map_path` at 579-585; `_parse_token` at 950-983;
  `build_plan` at 2016-2054; `cmd_new` at 2758)
- Modify: `docs/changing-the-template.md` (new section)
- Modify: `CHANGELOG.md` (`Unreleased` > `Added`)
- Test: `tests/test_template_sync.py` (new section after the value-markers section, which ends
  near line 1975; update `test_newer_format_is_refused_before_its_keys` at line 844)

**Interfaces:**
- Produces: `Token.files: tuple[str, ...] = ()`, a new field after `refs`. It holds globs over
  template paths, with the same syntax as `[base]` rules (`glob_to_regex`). Empty means every
  file.
- Produces: `Token.applies_in(self, path: str) -> bool`. True when `files` is empty or any glob
  matches `path`.
- Produces: `Manifest.replacements_in(self, replacements: Mapping[str, str], path: str) ->
  dict[str, str]`. Returns the entries whose token applies in the file at template path `path`.
  The keys of `replacements` must be this manifest's literals.
- Produces: test constants `LIMITED_TOKENS`, `MANIFEST_LIMITED`, `PYPROJECT_LIMITED`,
  `FILES_LIMITED` and fixture `fxl`. Task 2 uses them.

- [ ] **Step 1: Add the fixture and write the failing tests**

```python
# ---------------------------------------------------------------------------
# Tokens limited to files (format 6)
# ---------------------------------------------------------------------------

LIMITED_TOKENS = """\
[tokens."3.14"]
key = "python"
aliases = { all-supported = "3.11" }
files = [".python-version"]

[tokens."==3.14.*"]
key = "python"
format = "=={}.*"
aliases = { all-supported = ">=3.11" }

[tokens.'python_version = "3.14"']
key = "python"
format = 'python_version = "{}"'
aliases = { all-supported = 'python_version = "3.11"' }
"""
MANIFEST_LIMITED = f"""\
manifest_format = 6
exclude = ["template.toml"]

{LIMITED_TOKENS}
[base]
managed = [".python-version"]
merge = ["pyproject.toml"]
"""
PYPROJECT_LIMITED = (
    '[project]\nrequires-python = "==3.14.*"\ndependencies = [\n    "idna>=3.14",\n]\n\n'
    '[tool.mypy]\npython_version = "3.14"\n'
)
FILES_LIMITED = {".python-version": "3.14\n", "pyproject.toml": PYPROJECT_LIMITED}


@pytest.fixture
def fxl(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_LIMITED, FILES_LIMITED)
```

Tests, all in that section:

- `test_limited_token_files_are_parsed` (unit): parse `MANIFEST_LIMITED`.
  `tokens["3.14"].files == (".python-version",)` and `tokens["==3.14.*"].files == ()`.
- `test_limited_token_files_rejects_mistakes` (unit), parametrized over `(fmt, files, message)`.
  The text is `f'manifest_format = {fmt}\n[tokens."3.14"]\nkey = "python"\nfiles = {files}\n'`.
  Use `pytest.raises(ts.ConfigError, match=re.escape(message))`:
  - `(5, '[".python-version"]', "files needs manifest_format = 6")`
  - `(6, "[]", "files must be a non-empty list of non-empty strings")`
  - `(6, '[""]', "files must be a non-empty list of non-empty strings")`
  - `(6, '".python-version"', "files must be a non-empty list of non-empty strings")`
- `test_limited_token_applies_in` (unit), parametrized over `(files, path, applies)`, asserting
  `ts.Token("python", files=files).applies_in(path) is applies`:
  - `((), "any/file.txt", True)`
  - `((".python-version",), ".python-version", True)`
  - `((".python-version",), "pyproject.toml", False)`
  - `((".python-version",), "sub/.python-version", False)`
  - `(("docs/*.md",), "docs/a.md", True)`
  - `(("docs/*.md",), "docs/sub/a.md", False)`
- `test_limited_token_replacements_in` (unit): `manifest = parse_manifest(MANIFEST_LIMITED)`,
  `r = manifest.replacements({"python": "3.12"})`.
  `manifest.replacements_in(r, ".python-version")["3.14"] == "3.12"`.
  `"3.14" not in manifest.replacements_in(r, "pyproject.toml")`.
  `manifest.replacements_in(r, "pyproject.toml")["==3.14.*"] == "==3.12.*"`.
- `test_limited_token_never_renames_a_path` (unit): same manifest and `r`.
  `ts.map_path("notes/3.14/a.txt", manifest, r) == "notes/3.14/a.txt"`.
- `test_limited_token_new` (integration), parametrized over `(value, dev, requires)`:
  `(None, "3.14", "==3.14.*")`, `("3.12", "3.12", "==3.12.*")`,
  `("all-supported", "3.11", ">=3.11")`. Run `new` with `-y`, plus `--set python=<value>` when
  given.
  `fxl.read(".python-version") == f"{dev}\n"`.
  `fxl.read("pyproject.toml") == PYPROJECT_LIMITED.replace('"==3.14.*"', f'"{requires}"')
  .replace('python_version = "3.14"', f'python_version = "{dev}"')`, so the idna line is
  unchanged.
- `test_limited_token_update_restores_what_an_unlimited_token_rewrote` (integration),
  parametrized over `hand_fixed` in `[False, True]`:
  - Build the format-5 manifest with
    `re.sub(r"^(files|exempt) = .*\n", "", MANIFEST_LIMITED, flags=re.MULTILINE)
    .replace("manifest_format = 6", "manifest_format = 5")`.
  - Create `Fixture(tmp_path, that, FILES_LIMITED)`. Run `new -y --set python=3.12`. Assert
    `'"idna>=3.12"' in fx.read("pyproject.toml")`. Then `fx.child_commit()`.
  - If `hand_fixed`, call `fx.edit_child("pyproject.toml", ...)` with `"idna>=3.12"` replaced by
    `"idna>=3.14"`.
  - `fx.set_manifest(MANIFEST_LIMITED)`. Run `fx.update()` and assert code 0.
  - `'"idna>=3.14"'` and `'python_version = "3.12"'` are in `fx.read("pyproject.toml")`.
    `"<<<<<<<"` is not. `fx.read(".python-version") == "3.12\n"`.
- Update `test_newer_format_is_refused_before_its_keys`: format 6 becomes 7, and
  `"reads formats up to 5"` becomes `"reads formats up to 6"`.

- [ ] **Step 2: Run the tests and check they fail**

Run: `uv run pytest tests/test_template_sync.py -k "limited or newer_format" -n 0`
Expected: FAIL. The manifest is refused with "manifest_format = 6, but this tool reads formats up
to 5", and `Token` has no `files`.

- [ ] **Step 3: Implement**

In `scripts/template_sync.py`:
- `MANIFEST_FORMAT = 6`. Add a history line:
  `#   6  token files and exempt: a literal replaced only in listed files`.
- `Token.files` and `Token.applies_in(path)`, as in Interfaces. Compile each glob with
  `glob_to_regex`.
- `_parse_token`: add `"files"` to the keys `_reject_unknown` accepts. Raise
  `f"{tw}: files needs manifest_format = 6"` when `fmt < 6`. Raise
  `f"{tw}: files must be a non-empty list of non-empty strings"` for anything but a non-empty
  list of non-empty strings. Store the list as a tuple.
- `Manifest.replacements_in(replacements, path)`, as in Interfaces.
- `map_path`: drop the literals whose token has `files` before calling `substitute`. A limited
  token rewrites the contents of its files and never a path.
- `build_plan`: filter `theirs` with `manifest.replacements_in(replacements, path)`. Filter
  `base` with the manifest its replacements came from. In the `try`, set
  `pin_scope = pin_manifest`. In the `except`, set `pin_replacements, pin_scope = replacements,
  manifest`. Then use `pin_scope.replacements_in(pin_replacements, pin_path)`.
- `cmd_new`, inner `write`: pass `manifest.replacements_in(replacements, path)` to `normalise`.
- `Manifest.keys_in` stays as it is. It may ask `new` for a key whose only literal sits outside
  its files. Asking for an unused value does no harm.
- Module docstring, in the paragraph on what a token may do: add that a token may be limited to
  some files (`files`), outside which its literal is left as written.

In `docs/changing-the-template.md`, add a section "Tokens that match other text" after "Linking
to a project's repo". It states these facts: a token's literal is replaced wherever it appears.
A short literal, such as the Python version `3.15`, also appears in text that means something
else. `files` limits the token to the listed files (globs over template paths). Outside them,
write the value in a longer form that has its own token, such as `python_version = "3.15"`.

In `CHANGELOG.md`, under `Unreleased` > `Added`, add:
`` - `template.toml`: a token can be limited to some files with `files`. ``

- [ ] **Step 4: Run the tests and check they pass**

Run: `uv run pytest tests/test_template_sync.py -n 0`
Expected: PASS, every test in the file.

- [ ] **Step 5: Run the pre-commit checks from Global Constraints, then commit**

```bash
git add scripts/template_sync.py tests/test_template_sync.py docs/changing-the-template.md CHANGELOG.md
ssh-add -T "$(git config user.signingkey)" && git commit
```
Subject: `feat(template-sync): replace a token only in the files it lists`

---

### Task 2: Fail validate on a limited literal outside its files

**Files:**
- Modify: `scripts/template_sync.py` (`Token`, `_parse_token`, a new `shippable_lines` after
  `apply_markers`, `_validate_tokens` at 2218-2241, a new `_validate_limited_tokens`,
  `cmd_validate` at 2244-2318, module docstring)
- Modify: `docs/changing-the-template.md` (the Task 1 section)
- Modify: `CHANGELOG.md` (rewrite the Task 1 entry)
- Test: `tests/test_template_sync.py` (the Task 1 section)

**Interfaces:**
- Consumes: `Token.files`, `Token.applies_in`, `MANIFEST_LIMITED`, `PYPROJECT_LIMITED`, `fxl`
  (Task 1).
- Produces: `Token.exempt: tuple[str, ...] = ()`, a new field after `files`.
- Produces: `shippable_lines(text: str) -> list[tuple[int, str]]`. It returns
  `(line number, line)` for each line that reaches at least one project. Line numbers count from
  1 in the template file. Marker lines and the lines of untagged blocks are left out. The lines
  of tagged blocks are kept. It does not check that markers balance, because `cmd_validate`
  reports that already.
- Produces: `_validate_limited_tokens(manifest: Manifest, shipped: Mapping[str, str]) ->
  tuple[list[str], list[str]]`, returning (errors, warnings). `shipped` maps each shipped text
  file's template path to its raw text.

- [ ] **Step 1: Write the failing tests**

In `LIMITED_TOKENS`, add `exempt = ['"idna>=3.14"']` after the `files` line of the `"3.14"`
table.

- `test_limited_token_exempt_is_parsed` (unit):
  `parse_manifest(MANIFEST_LIMITED).tokens["3.14"].exempt == ('"idna>=3.14"',)`.
- `test_limited_token_exempt_rejects_mistakes` (unit), parametrized over `(fmt, lines,
  message)`. The text is `f'manifest_format = {fmt}\n[tokens."3.14"]\nkey = "python"\n{lines}\n'`.
  Use `match=re.escape(message)`:
  - `(5, "exempt = ['x 3.14']", "exempt needs manifest_format = 6")`
  - `(6, "exempt = ['x 3.14']", "exempt needs files")`
  - `(6, 'files = [".python-version"]\nexempt = "x 3.14"',
    "exempt must be a list of non-empty strings")`
  - Python bump: `(6, 'files = [".python-version"]\nexempt = [\'"idna>=3.13"\']',
    "exempt text '\"idna>=3.13\"' does not hold the literal")`
- `test_shippable_lines` (unit):
  ```python
  text = (
      "a\n# <template-only>\nb\n# </template-only>\n"
      '# <template-only feature="x">\nc\n# </template-only>\nd'
  )
  assert ts.shippable_lines(text) == [(1, "a"), (6, "c"), (8, "d")]
  ```
- `test_limited_token_validate_ok` (integration): `fxl.validate()` returns code 0, and
  `"warning:"` is not in its output.
- `test_limited_token_validate_rejects_a_stray_literal` (integration): in `pyproject.toml`,
  replace `'    "idna>=3.14",\n'` with `'    "idna>=3.14",\n    "foo>=3.14",\n'` (call
  `fxl.edit_template`). Then
  `assert_rejected(fxl, "pyproject.toml:5: '3.14' is replaced only in .python-version")`.
- `test_limited_token_validate_skips_text_no_project_gets` (integration): append this to
  `PYPROJECT_LIMITED` with `fxl.edit_template`:
  `'\n# <template-only python="3.14|all-supported">\n[tool.build]\n# </template-only>\n'
  '# <template-only>\n# moved to 3.14\n# </template-only>\n'`. `validate` returns code 0.
- `test_limited_token_validate_rejects_a_literal_in_a_feature_block` (integration):
  `fxl.set_manifest(MANIFEST_LIMITED + '\n[features.x]\ndescription = "x"\n')`. Append
  `'# <template-only feature="x">\n# needs 3.14\n# </template-only>\n'` to
  `PYPROJECT_LIMITED`. Then
  `assert_rejected(fxl, "pyproject.toml:10: '3.14' is replaced only in .python-version")`.
- `test_limited_token_validate_warns_about_unused_entries` (integration): set a manifest whose
  `"3.14"` table has `files = [".python-version", "missing/*"]` and
  `exempt = ['"idna>=3.14"', "gone 3.14"]`. `validate` returns code 0, and its output contains:
  - `"[tokens] '3.14': exempt text 'gone 3.14' appears in no shipped file"`
  - `"[tokens] '3.14': files pattern 'missing/*' matches no shipped file"`

- [ ] **Step 2: Run the tests and check they fail**

Run: `uv run pytest tests/test_template_sync.py -k "limited or shippable" -n 0`
Expected: FAIL. `exempt` is an unknown key, and `shippable_lines` does not exist.

- [ ] **Step 3: Implement**

- `_parse_token`: accept `"exempt"`. Check in this order, because the tests depend on it. Raise
  `f"{tw}: exempt needs manifest_format = 6"` when `fmt < 6`. Raise
  `f"{tw}: exempt needs files"` when `files` is absent: without `files` the token is replaced
  everywhere, so an exemption means nothing. Raise
  `f"{tw}: exempt must be a list of non-empty strings"`. For each text that does not contain the
  literal, raise `f"{tw}: exempt text {text!r} does not hold the literal"`.
- `shippable_lines`, as in Interfaces. Build it on `marker_on`.
- `cmd_validate`: build `shipped: dict[str, str]` (template path to text) for the same files
  `shipped_text` holds today, and pass it to `_validate_tokens` and `_validate_limited_tokens`.
  Remove `shipped_text`.
- `_validate_tokens(manifest, shipped)`: the "appears in no shipped file or path" warning works
  as before for a token without `files`, searching each file's text and path. For a token with
  `files`, it searches only the text of the files the token applies in.
- `_validate_limited_tokens`. The signature does not fix the algorithm, so use this one. It
  matches the way `substitute` matches, longest literal first, so a longer token or an exempt
  text takes the occurrence first:
  ```
  for literal, token in manifest.tokens.items() with token.files:
      for path, text in shipped.items() where not token.applies_in(path):
          alternatives = {literal, *token.exempt,
                          *(other literals whose token applies_in(path))}
          pattern = alternation of re.escape(each), longest first
          for n, line in shippable_lines(text):
              for m in pattern.finditer(line):
                  m[0] == literal         -> error
                  m[0] in token.exempt    -> record that exempt text as used
      warning for each exempt text never recorded
      warning for each files glob that matches no path in shipped
  ```
  Use these messages:
  - Error: `f"{path}:{n}: {literal!r} is replaced only in {', '.join(token.files)}; if this is
    the {token.key} value, write it in a form another token covers, else add the text around it
    to the token's exempt list"`
  - Warning: `f"[tokens] {literal!r}: exempt text {text!r} appears in no shipped file"`
  - Warning: `f"[tokens] {literal!r}: files pattern {pattern!r} matches no shipped file"`
- Module docstring: add that `validate` fails on a limited literal outside its files, unless
  the text around it is listed in `exempt`.

In `docs/changing-the-template.md`, extend the Task 1 section. It states these facts:
`validate` fails on the bare literal anywhere outside `files`, unless the text around it is in
the token's `exempt` list. Marker lines and untagged blocks do not count, because no project
gets them. When `validate` reports one, decide what the text means. If it is the project's
value, give it a longer token. If it is not, such as a dependency's version floor, add the text
around it to `exempt`.

In `CHANGELOG.md`, rewrite the Task 1 entry as:
`` - `template.toml`: a token can be limited to some files with `files`. `validate` fails on its literal anywhere else, unless the text is listed in `exempt`. ``

- [ ] **Step 4: Run the tests and check they pass**

Run: `uv run pytest tests/test_template_sync.py -n 0`, then
`uv run scripts/template_sync.py validate`.
Expected: all tests PASS. `validate` prints `template.toml: ok` with no warnings, because the
real template does not use `files` yet.

- [ ] **Step 5: Run the pre-commit checks from Global Constraints, then commit**

```bash
git add scripts/template_sync.py tests/test_template_sync.py docs/changing-the-template.md CHANGELOG.md
ssh-add -T "$(git config user.signingkey)" && git commit
```
Subject: `feat(template-sync): fail validate on a limited token's literal elsewhere`

---

### Task 3: Limit the real template's `3.15` token to `.python-version`

**Files:**
- Modify: `template.toml` (lines 17 and 82-110)
- Modify: `tests/test_template_manifest.py` (`test_real_template_python_versions`, lines
  315-351)
- Modify: `AGENTS.md` (the "Template maintenance" template-only block, lines 31-59)
- Modify: `docs/changing-the-template.md` ("Moving to a new Python release")
- Modify: `CHANGELOG.md` (`Unreleased` > `Fixed`)

**Interfaces:**
- Consumes: `files`, `exempt` and `validate`'s check (Tasks 1 and 2).

- [ ] **Step 1: Write the failing test**

In `test_real_template_python_versions`, after the existing asserts:
- Let `manifest = ts.load_manifest(real_template)` and
  `exempt = manifest.tokens[newest].exempt`.
- Load the template's own `pyproject.toml` with `tomllib`. Assert that the project's
  `["tool"]["audit-dependencies"]` and `["project"]["optional-dependencies"]["keyvault"]`
  equal the template's.
- In the stray-version loop, remove each exempt text from the file's text before
  `PYTHON_VERSION.findall`, and record which exempt texts were found. After the loop, assert
  that every exempt text was found in some project file. This covers the uv comment.
- Change the comment above the loop: versions in exempt texts keep the template's own version
  by design.

- [ ] **Step 2: Run the test and check it fails**

Run: `uv run pytest tests/test_template_manifest.py -k python_versions -n 0`
Expected: FAIL for `3.12` and `all-supported`. The `audit-dependencies` table differs
(`safe-floor = "3.12"` or `"3.11"`), and `manifest.tokens[newest]` has no exempt texts.

- [ ] **Step 3: Change `template.toml`**

- `manifest_format = 6`.
- The `"3.15"` table becomes:
  ```toml
  [tokens."3.15"]
  key = "python"
  aliases = { all-supported = "3.11" }
  # A bare 3.15 is replaced only here. Elsewhere, write the version in a form a
  # longer token below covers. validate fails on any other bare 3.15, unless the
  # text around it is listed in exempt.
  files = [".python-version"]
  exempt = [
    '"idna>=3.15"',                           # a security floor, not a Python version
    'idna = { safe-floor = "3.15"',           # the same floor
    "Oldest uv that can install Python 3.15", # true in every project
  ]
  ```
- Add two tokens after `"==3.15.*"`:
  ```toml
  [tokens.'python_version = "3.15"']
  key = "python"
  format = 'python_version = "{}"'
  aliases = { all-supported = 'python_version = "3.11"' }

  [tokens.'placeholder: "3.15"']
  key = "python"
  format = 'placeholder: "{}"'
  aliases = { all-supported = 'placeholder: "3.11"' }
  ```
- In the comment above the python tokens, after "move every literal and alias here", add: and
  remove the exempt texts that no longer hold the new literal (the parse error names them).

The uv comment stays exempt rather than reworded. uv 0.13.7 is the oldest uv that can install
Python 3.15, and that is true in a project on any version.

- [ ] **Step 4: Validate and run the tests**

Run: `uv run scripts/template_sync.py validate`
Expected: `template.toml: ok`, no warnings, no errors. An error naming a file and line means a
bare `3.15` was missed. Decide what that text means before changing anything.

Run: `uv run pytest tests/test_template_manifest.py tests/test_template_sync.py -n 0`
Expected: PASS.

- [ ] **Step 5: Update the docs and the changelog**

- `AGENTS.md`, "Template maintenance" block, after the tokens bullet, add: `validate` fails on a
  token's literal outside the files that token lists in `files`. Decide what the text means. If
  it is the project's value, write it in a form a longer token covers. If not, add the text
  around it to that token's `exempt` list. Never exempt a real Python version. Never change a
  version floor to get past the check.
- `docs/changing-the-template.md`, "Moving to a new Python release": add the `exempt` list to
  what moves together. The parse error names exempt texts that no longer hold the literal.
- `CHANGELOG.md`, `Unreleased` > `Fixed`, add:
  `- Projects on a Python version other than the template's keep its security floors; `update` restores them.`

- [ ] **Step 6: Run the live gates**

Run: `uv run pytest tests/test_template_manifest.py -m live`
Expected: PASS. It makes the sample projects, including the library (`all-supported`), and
runs each one's gates.

- [ ] **Step 7: Run the pre-commit checks from Global Constraints, then commit**

```bash
git add template.toml tests/test_template_manifest.py AGENTS.md docs/changing-the-template.md CHANGELOG.md
ssh-add -T "$(git config user.signingkey)" && git commit
```
Subject: `fix(template): keep the idna security floors in every project`
