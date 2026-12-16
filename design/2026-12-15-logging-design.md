# Design: a managed logging module in the template

Date: 2026-12-15

## Intent

The template has no logging setup. Projects made from it each wrote their own. Five projects
have a `_logger.py`, in four diverging versions. Eight
more call `logging.basicConfig` with their own format, and two write their own file handler.
Every `_logger.py` copy sends the terminal and the file through one format, so each terminal
line starts with about 60 characters of timestamp, level and call site before the message.

The template will ship one logging module that every project gets and keeps in sync. The
maintainer reviewed the features of the existing copies one by one and chose what goes in. The
module was designed for this purpose and is not a copy of an existing `_logger.py`.

## Goals

- New projects get logging set up in `main()`, with a readable terminal format and a detailed
  log file.
- Fixes to the module reach every synced project through `template_sync.py update`.
- Each project adjusts behavior through setup options, without editing the module.
- No secret read from a credential backend reaches any of the module's outputs: the
  terminal, the file, memory or end-of-run.

## Non-goals

- Logging settings in config.toml. A project that wants them reads them itself and passes them
  to the setup function. The template ships no config fields for logging.
- Moving the five existing projects off their `_logger.py`. Each project does that on its own,
  after the module ships.
- Splitting long lines for the Windows console. Python 3.6 and later split console writes
  themselves (PEP 528). Add it only if a test on a real console shows truncation.
- A separate logging package in its own repo (see Approaches).

## Anti-goals

- A secret from a credential backend in the log file, in memory, or on the terminal.
- Projects editing `log.py` to get behavior they need. That is drift, and it means an option
  is missing.
- Breaking pytest's log capture. Setup replaces only the handlers it added itself.

## Approaches

- **A managed module in the template (chosen).** `src/<package>/log.py` is classified
  `managed` under a new `logging` feature. Synced projects get every fix on their next update.
  The maintainer's projects already take template syncs (they have `.template.toml`).
- **A separate package in its own repo.** It would reach projects not made from the template.
  Rejected: it needs a second repo to release and keep secure, and private-dependency setup in
  every project's CI.
- **A seed file each project owns.** Rejected: this is how the five copies drifted into four
  versions.

## Decided design

### Outputs

The setup function, `configure_logging()`, takes a setting for each of four outputs. Passing
`None` turns an output off.

| Output | On by default | Default level | Default format |
|---|---|---|---|
| Terminal | yes | INFO | `short` |
| File | yes | DEBUG | `full` |
| Memory | no | DEBUG | none: it keeps `LogRecord` objects |
| End-of-run | no | WARNING | `short` |

- **Terminal** writes to standard error, so standard output stays free for the program's own
  output.
- **File** writes to `platformdirs.user_log_dir(<package>, appauthor=False) / "<package>.log"`
  unless setup passes another path.
- **Memory** keeps records in the process. It takes an optional limit on how many records it
  keeps. The program reads the records through a function in `log.py`.
- **End-of-run** collects records at its level during the run, and prints them again on
  standard error when the run ends. It is a separate output from memory, with its own level.

### Formats

Each output takes an alias name or a `%`-style format string. Example line in each alias:

```
full     2026-12-15T10:42:07.123-05:00 | INFO     | my_pkg.sync.run | Checked 42 tenants
short    10:42:07 INFO     Checked 42 tenants
message  Checked 42 tenants
json     {"time": "2026-12-15T10:42:07.123-05:00", "level": "INFO", "logger": "my_pkg.sync", "function": "run", "message": "Checked 42 tenants"}
```

- `full` timestamps are local ISO 8601 with milliseconds and the UTC offset.
- `message` prints only the message, and prefixes WARNING and above with the level, as in
  `WARNING: Token expires in 2 days`.
- `json` writes one JSON object per line. Tools such as Log Analytics search it by field.

### Color

- Color applies only to the terminal and end-of-run outputs.
- It is used only when standard error is a terminal, and never when the `NO_COLOR`
  environment variable is set.
- Colors: INFO cyan, WARNING yellow, ERROR red, CRITICAL bright red. DEBUG has no color.

### Filters

- **Hide other libraries' INFO lines.** Each output has this option, off by default. When on,
  that output drops records below WARNING from loggers outside the project's package.
- **Limit the azure and msal loggers to INFO and above.** This option applies to the whole
  logger and is on by default. It sets the level on the `azure` and `msal` loggers, so their
  DEBUG records are dropped before any output receives them. At DEBUG, azure-core writes
  whole requests and responses, and msal writes token responses. That could put tokens and
  Key Vault secrets in the log file.
- **Hide secret values.** `get_secret` (`src/<package>/config/secrets.py`) registers each value
  it returns with `log.py`. That covers every secret read from a credential backend, such as
  keyring or Key Vault. Each of the module's own outputs replaces registered values with `***`
  in messages and tracebacks. The call in `secrets.py` sits in a
  `<template-only feature="logging">` block, so projects without the logging feature do not
  get it.
  - Secret fields filled from an explicit override or an environment variable
    (`_resolve_field` in `config/resolve.py`) skip `get_secret` and are not hidden, by
    decision. The maintainer reads secrets only from credential backends, and logging override
    and environment values helps debugging.
  - Handlers the module did not add, such as pytest's log capture, receive the original
    record. Redaction works on each output's copy of the record, so `record.msg` and
    `record.args` stay intact for everyone else.

### Uncaught exceptions

`configure_logging()` installs a hook that writes an uncaught exception to the logger with its
traceback. Without it, a crash prints only to the terminal and the log file has no record.

### Command-line flags

`log.py` provides `-v` and `-q` for `argparse`: `-v` sets the terminal to DEBUG, and `-q` sets
it to WARNING. The template's `main()` adds them and calls `configure_logging()`, in a
`<template-only feature="logging">` block. `main.py` is a `seed` file, so only new projects get
this wiring. Existing projects add it by hand.

### Lint rules

Add ruff's `G` and `LOG` rule sets to `pyproject.toml` for all projects. They flag f-strings in
log calls and other logging mistakes.

## Constraints

- Setup replaces only the handlers it added, found by a name prefix. pytest's log capture and
  other external handlers stay. The existing copies already do this.
- platformdirs is installed today only through the `config_system` feature. Its dependency
  line in `pyproject.toml` becomes `<template-only feature="config_system|logging">`.
- New files are classified in `template.toml`. `validate` and the live template tests
  (`uv run pytest tests/test_template_manifest.py -m live`) must pass.
- Project rules from AGENTS.md apply: docstrings, type hints, 100-character lines, tests per
  AGENTS.TESTING.md.

## Calls made in the conversation, open to the maintainer

- The terminal and file outputs are on by default. Memory and end-of-run are off.
- End-of-run uses the `short` format by default.
- Only the level word is colored, not the whole line.
- **Overlapping runs.** On Windows, a second run cannot rotate a log file that another run has
  open. The file is rotated only when a run starts. If another process has the file open,
  rotation is skipped and the run adds to the same file.

## Left to the builder

- The exact signature of `configure_logging()` and the types for each output's settings.
- The function that reads memory records, and whether it filters by level.
- How end-of-run is triggered at exit, such as `atexit` or an explicit call from `main()`.
  It must also run after an uncaught exception.
- Rotation size and backup count. The existing copies use 5 MB and 3 backups.
- The minimum length of a value that gets redacted. Without one, a short secret such as `1234`
  would mask ordinary text.
- Enabling ANSI color on older Windows consoles.
- Where the module is documented (CONTRIBUTING.md, AGENTS.md, the template's docs site) and
  the changelog entry.
