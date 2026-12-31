# Design: rich as an optional template feature

Date: 2026-12-31

## Intent

One of the maintainer's command-line tools prints with `rich`, and keeps every style decision
in `style.py`, so that other packages can copy it. The template will ship that module as an
optional feature. New projects then get the same look without copying code by hand. With the `logging` feature also
on, log lines on the terminal use the same colors, and the log file stays as it is today.

## Goals

- A `rich` template feature, off by default, because it adds a dependency.
- `style.py` and its tests reach projects through template sync.
- The `short` log format separates time, level and message with pipes, with `rich` and without
  it: `10:42:07 | INFO     | Checked 42 tenants`.
- With `rich` and `logging` on, terminal log lines keep that layout:
  - The level colors come from the `style.py` palette.
  - A long message wraps under the start of the message text.
  - A log line written while a progress bar is showing appears above the bar, on its own line.
- INFO is plain text on the terminal, with `rich` and without it.

## Non-goals

- Panels, tables or status markers for log records.
- Showing fewer log messages on the terminal.
- New styles. The maintainer will change styles later.
- Changing the tool `style.py` comes from. It gets the template's copy if it turns the feature
  on.

## Anti-goals

- Any change to the log file, the memory output or JSON output.
- Color or boxes in piped or redirected output.
- A registered secret in a terminal log line.

## Constraints

- The template supports Python 3.11. `style.py` uses `type Line = ...`, which needs 3.12, so the
  template's copy has to define it another way. It must also pass the lint of a project pinned
  to a later Python.
- `style.py` imports only the standard library and `rich`.
- `log.py` must work in a project that has `logging` without `rich`.
- The new dependency and files are classified in `template.toml`, and `validate` passes.

## Approaches

- **One line per record with the rich palette (chosen).** The smallest change to what projects
  see. Long messages and progress bars are handled.
- **A terminal that looks like the tool `style.py` comes from.** Boxes and a progress bar from the
  program, warnings and errors as one line each, and no INFO lines without `-v`. The maintainer
  was not sure about it and will try styles later.
- **`rich`'s own `RichHandler`.** Its look would not come from `style.py`, so there would be two
  places that set the style.

## Decided design

- `src/<package>/style.py`, managed, is that tool's module, with `tests/test_style.py`.
- The blank lines between entries in a panel, which that tool adds outside `style.py`, move
  into `style.py`.
- The terminal and end-of-run outputs of `log.py` color log lines through `style.py` when the
  `rich` feature is on.

## Left to the builder

- Which palette role each level gets. WARNING stays yellow, ERROR and CRITICAL stay red.
- How log lines reach the console of a live progress bar.
- What wraps for the `full` format, custom format strings and tracebacks.
- The names of the new `style.py` methods.
- The documentation and changelog entries.
