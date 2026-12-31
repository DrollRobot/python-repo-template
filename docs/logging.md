# Logging

With the `logging` feature on, a project's package gets `src/<package>/log.py`,
which sets up logging for the whole program. The template manages the file:
every sync replaces it, so a project changes how it logs through the options of
`configure_logging()`, not by editing it.

The examples below are for a project named `my-widget`: package `my_widget`.

## Setting it up

Only the entry point sets up logging. Every other module gets its logger with
`logging.getLogger(__name__)` and never adds handlers.

A new project's `main()` already does this:

```python
from my_widget import log

parser = argparse.ArgumentParser()
log.add_verbosity_arguments(parser)  # adds -v/--verbose and -q/--quiet
args = parser.parse_args()
log.configure_logging(terminal=log.TerminalOutput(level=log.terminal_level(args)))
```

`main.py` is written once, when the project is made. A project made before the
feature existed gets `log.py` on its next sync, and adds these lines to its own
`main()`.

`-v` shows DEBUG messages on the terminal. `-q` shows only warnings and errors.

## Outputs

`configure_logging()` takes a setting for each of four outputs. Each has its
own level and format. Passing `None` turns an output off.

| Output | Argument | On by default | Level | Format |
|---|---|---|---|---|
| Terminal | `terminal=TerminalOutput(...)` | yes | INFO | `short` |
| File | `file=FileOutput(...)` | yes | DEBUG | `full` |
| Memory | `memory=MemoryOutput(...)` | no | DEBUG | none |
| End-of-run | `end_of_run=EndOfRunOutput(...)` | no | WARNING | `short` |

- **Terminal** writes to standard error, so standard output stays free for the
  program's own output.
- **File** writes to the operating system's per-user log folder, unless
  `FileOutput(path=...)` names another file:

    | OS | Location |
    |---|---|
    | Windows | `%LOCALAPPDATA%\my_widget\Logs\my_widget.log` |
    | Linux | `~/.local/state/my_widget/log/my_widget.log` |
    | macOS | `~/Library/Logs/my_widget/my_widget.log` |

    A file larger than 5 MB is rotated when logging is set up, keeping three
    old files (`my_widget.log.1` to `.3`). If another run has the file open,
    rotation is skipped and the new run adds to the same file. If the file
    cannot be opened, the program runs without it and logs a warning.

- **Memory** keeps the run's records for the program to read with
  `log.memory_records(min_level)`, for example to put the errors in a ticket.
  `MemoryOutput(max_records=500)` keeps only the newest 500. Without a limit it
  keeps every record, which can use a lot of memory in a long run at DEBUG.
- **End-of-run** prints the run's records at its level again when the program
  ends, after a line such as `2 problem(s) logged during this run:`, so
  warnings and errors are not lost in the scroll. It also runs after a crash.
  `log.print_end_of_run()` prints them earlier.

```python
log.configure_logging(
    terminal=log.TerminalOutput(level=logging.INFO, hide_library_info=True),
    file=log.FileOutput(format="json"),
    memory=log.MemoryOutput(level=logging.ERROR),
    end_of_run=log.EndOfRunOutput(),
)
```

## Formats

Each output's `format` is one of these names, or a `%`-style format string such
as `"%(levelname)s %(message)s"`, whose `%(asctime)s` is ISO 8601 time:

```
full     2026-12-15T10:42:07.123-05:00 | INFO     | my_widget.sync.run | Checked 42 tenants
short    10:42:07 | INFO     | Checked 42 tenants
message  Checked 42 tenants
json     {"time": "2026-12-15T10:42:07.123-05:00", "level": "INFO", "logger": "my_widget.sync", "function": "run", "message": "Checked 42 tenants"}
```

- `message` puts the level in front of warnings and errors only, as in
  `WARNING: Token expires in 2 days`.
- `json` writes one object per line, with an `exception` key for a traceback.
  Tools such as Azure Log Analytics search it by field.

On the terminal and in the end-of-run output, the level word of a problem is
colored: WARNING yellow, ERROR red, CRITICAL bright red. DEBUG and INFO are
plain. Color is used only when the output goes to a screen, never in `json`, and
never when the `NO_COLOR` environment variable is set.

### With the `rich` feature

With the [`rich`](rich.md) feature on too, the terminal and end-of-run lines
change on a screen:

- The level word of a problem takes the color of its role in `style.py`.
- A long message wraps under the start of the message. It is not wrapped when
  the message starts past the middle of the screen, as it often does in `full`,
  or when the message is not last in a custom format.
- A traceback is not wrapped, except by `rich` while a progress bar is showing.
- A line logged while a progress bar is showing appears above the bar.

```
10:42:07 | WARNING  | Token for contoso expires in 2 days. Renew it before
                      the next run.
```

`NO_COLOR` turns off the color and keeps the wrapping. The log file, the memory
output, `json` output and redirected output do not change.

## Keeping secrets out of the logs

- **Values from a credential store are hidden.** Each value `get_secret` reads
  from keyring or Key Vault is replaced with `***` in every output, in messages
  and tracebacks. Values shorter than 6 characters are not hidden, because they
  would mask ordinary text. Values that come from an environment variable or a
  command-line override are not hidden.
- **The azure and msal libraries are held at INFO.** At DEBUG they write whole
  requests and token responses, which could put access tokens and Key Vault
  secrets in the log file. `configure_logging(limit_sensitive_loggers=False)`
  turns this off.
- **Other handlers are not touched.** A handler a project adds itself, or
  pytest's log capture, gets the original record.

## Other libraries

`hide_library_info=True` on an output drops INFO and DEBUG records from loggers
outside the package. Their warnings and errors still get through. Use it to
keep the terminal quiet while the file keeps everything.

## Crashes

An uncaught exception, in the main thread or any other, is logged at CRITICAL
with its traceback, so the log file records the crash.

## Leaving it out

Decline `logging` at `new`. The project then gets no `log.py`, and its `main()`
does not set up logging.
