"""Logging setup for python_repo_template.

The template manages this file: a template sync replaces local edits. Change its behavior with
the options of :func:`configure_logging`.

Only the entry point (``main()``) configures logging. Other modules get their loggers with
``logging.getLogger(__name__)`` and never add handlers.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import copy
import json
import logging
import os
import sys
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import TextIO

import platformdirs

# <template-only feature="rich">
from python_repo_template.style import Output, Role

# </template-only>
PACKAGE = __name__.rpartition(".")[0]
"""The package's import name. Loggers named after its modules are the project's own."""

FORMAT_ALIASES: tuple[str, ...] = ("full", "short", "message", "json")
"""Names an output's ``format`` can take in place of a ``%``-style format string."""

FULL_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s.%(funcName)s | %(message)s"
SHORT_FORMAT = "%(asctime)s | %(levelname)-8s | %(message)s"


def _iso_time(record: logging.LogRecord) -> str:
    """Return the record's creation time as local ISO 8601 with milliseconds and UTC offset.

    Args:
        record: The record.

    Returns:
        The time, such as ``2026-12-15T10:42:07.123-05:00``.
    """
    created = datetime.fromtimestamp(record.created).astimezone()
    return created.isoformat(timespec="milliseconds")


class _IsoFormatter(logging.Formatter):
    """A formatter whose ``%(asctime)s`` is local ISO 8601 time with the UTC offset."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        """Return the record's time as ISO 8601, or with ``datefmt`` when one was given.

        Args:
            record: The record being formatted.
            datefmt: A ``strftime`` format, or None for ISO 8601.

        Returns:
            The formatted time.
        """
        if datefmt is not None:
            return super().formatTime(record, datefmt)
        return _iso_time(record)


class _MessageFormatter(logging.Formatter):
    """Print only the message, with the level in front for WARNING and above."""

    def format(self, record: logging.LogRecord) -> str:
        """Format ``record`` as its message, prefixed ``LEVEL: `` for problems.

        Args:
            record: The record.

        Returns:
            The line, with any traceback after it.
        """
        line = super().format(record)
        if record.levelno >= logging.WARNING:
            return f"{record.levelname}: {line}"
        return line


class _JsonFormatter(logging.Formatter):
    """Write each record as one JSON object on one line."""

    def format(self, record: logging.LogRecord) -> str:
        """Format ``record`` as JSON with time, level, logger, function and message.

        Args:
            record: The record.

        Returns:
            One line of JSON. An ``exception`` key holds the traceback when there is one.
        """
        data = {
            "time": _iso_time(record),
            "level": record.levelname,
            "logger": record.name,
            "function": record.funcName,
            "message": record.getMessage(),
        }
        exception = record.exc_text
        if record.exc_info and not exception:
            exception = self.formatException(record.exc_info)
        if exception:
            data["exception"] = exception
        return json.dumps(data, ensure_ascii=False)


def make_formatter(spec: str) -> logging.Formatter:
    """Return the formatter for an alias name or a ``%``-style format string.

    Args:
        spec: One of :data:`FORMAT_ALIASES`, or a format string such as
            ``"%(asctime)s %(message)s"``. A format string's ``%(asctime)s`` is ISO 8601 time.

    Returns:
        The formatter.

    Raises:
        ValueError: If ``spec`` is neither an alias nor a format string.
    """
    if spec == "full":
        return _IsoFormatter(FULL_FORMAT)
    if spec == "short":
        return _IsoFormatter(SHORT_FORMAT, datefmt="%H:%M:%S")
    if spec == "message":
        return _MessageFormatter("%(message)s")
    if spec == "json":
        return _JsonFormatter()
    if "%(" in spec:
        return _IsoFormatter(spec)
    raise ValueError(
        f"Unknown log format {spec!r}. Use one of {', '.join(FORMAT_ALIASES)}, "
        "or a format string such as '%(levelname)s %(message)s'."
    )


LEVEL_COLORS: dict[int, str] = {
    logging.WARNING: "\x1b[33m",  # yellow
    logging.ERROR: "\x1b[31m",  # red
    logging.CRITICAL: "\x1b[91m",  # bright red
}
"""ANSI color of the level word on the terminal, by level. DEBUG and INFO have none."""

RESET = "\x1b[0m"
"""ANSI code that ends a color."""


class _ColorFormatter(logging.Formatter):
    """Wrap a formatter and color the level word of each line it formats."""

    def __init__(self, inner: logging.Formatter) -> None:
        """Wrap ``inner``.

        Args:
            inner: The formatter that builds the line.
        """
        super().__init__()
        self.inner = inner

    def format(self, record: logging.LogRecord) -> str:
        """Format ``record`` with ``inner``, with its level word in the level's color.

        The level name is swapped for a placeholder of the same length before formatting, so
        padding such as ``%(levelname)-8s`` stays right and a level name inside the message is
        left alone.

        Args:
            record: The record.

        Returns:
            The line.
        """
        color = LEVEL_COLORS.get(record.levelno)
        if color is None:
            return self.inner.format(record)
        placeholder = "\x00" * len(record.levelname)
        stand_in = copy.copy(record)
        stand_in.levelname = placeholder
        line = self.inner.format(stand_in)
        return line.replace(placeholder, f"{color}{record.levelname}{RESET}")


def _console_supports_ansi() -> bool:
    """Say whether the console shows ANSI color, turning it on in a Windows console.

    Returns:
        True outside Windows. On Windows, True when standard error is a console and its ANSI
        processing is on or could be turned on.
    """
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    enable_virtual_terminal_processing = 0x0004
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-12)  # STD_ERROR_HANDLE
    mode = wintypes.DWORD()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    if mode.value & enable_virtual_terminal_processing:
        return True
    return bool(kernel32.SetConsoleMode(handle, mode.value | enable_virtual_terminal_processing))


def _is_screen(stream: object, spec: str) -> bool:
    """Say whether lines written to ``stream`` in format ``spec`` are read on a screen.

    Args:
        stream: Where the lines go.
        spec: The output's format. JSON is read by programs, so it stays as it is.

    Returns:
        True when ``stream`` is a terminal that understands ANSI codes and ``spec`` is not
        ``json``.
    """
    isatty = getattr(stream, "isatty", None)
    if spec == "json" or not (callable(isatty) and isatty()):
        return False
    return _console_supports_ansi()


def _use_color(stream: object, spec: str) -> bool:
    """Say whether lines written to ``stream`` in format ``spec`` get color.

    Args:
        stream: Where the lines go.
        spec: The output's format.

    Returns:
        True when the lines are read on a screen and ``NO_COLOR`` is unset or empty.
    """
    return not os.environ.get("NO_COLOR") and _is_screen(stream, spec)


# <template-only feature="rich">
_ROLES: dict[int, Role] = {
    logging.WARNING: Role.ATTENTION,
    logging.ERROR: Role.BAD,
    logging.CRITICAL: Role.BAD,
}
"""The palette role of the level word on the terminal, by level. DEBUG and INFO have none."""


class _StyledFormatter(_ColorFormatter):
    """Wrap a formatter, and color and wrap the lines it formats with ``style.py``."""

    def __init__(self, inner: logging.Formatter, output: Output) -> None:
        """Wrap ``inner``.

        Args:
            inner: The formatter that builds the line.
            output: Styles the line for the stream it goes to.
        """
        super().__init__(inner)
        self.output = output

    def format(self, record: logging.LogRecord) -> str:
        """Format ``record``, with its level word colored and a long message wrapped.

        A long message continues under the start of the message. A traceback is not wrapped.

        Args:
            record: The record.

        Returns:
            The line.
        """
        placeholder = "\x00" * len(record.levelname)
        stand_in = copy.copy(record)
        stand_in.levelname = placeholder
        bare = copy.copy(stand_in)  # without traceback or stack
        bare.exc_info = bare.exc_text = bare.stack_info = None
        empty = copy.copy(bare)  # without the message, to measure what comes before it
        empty.msg, empty.args = "", None
        full = self.inner.format(stand_in)
        head = self.inner.format(bare)
        prefix = self.inner.format(empty)
        if not full.startswith(head):
            head = full
        start = head.find(placeholder)
        line = self.output.log_line(
            head.replace(placeholder, record.levelname),
            mark=slice(start, start + len(placeholder)) if start >= 0 else None,
            role=_ROLES.get(record.levelno),
            indent=len(prefix) if head.startswith(prefix) else 0,
        )
        return line + full[len(head) :].replace(placeholder, record.levelname)


# </template-only>
def _screen_formatter(formatter: logging.Formatter, stream: TextIO, spec: str) -> logging.Formatter:
    """Return the formatter for lines written to ``stream``.

    Args:
        formatter: The formatter that builds the line.
        stream: Where the lines go.
        spec: The output's format.

    Returns:
        ``formatter`` itself, or one that wraps it to style the lines for a screen.
    """
    styled: logging.Formatter | None = None
    # <template-only feature="rich">
    if _is_screen(stream, spec):
        styled = _StyledFormatter(formatter, Output(stream))
    # </template-only>
    if styled is None and _use_color(stream, spec):
        styled = _ColorFormatter(formatter)
    return styled or formatter


@dataclass(frozen=True)
class TerminalOutput:
    """Settings for the terminal output, which writes to standard error.

    Attributes:
        level: Lowest level written.
        format: A name from :data:`FORMAT_ALIASES`, or a ``%``-style format string.
        hide_library_info: Drop records below WARNING from loggers outside the package.
    """

    level: int = logging.INFO
    format: str = "short"
    hide_library_info: bool = False


@dataclass(frozen=True)
class FileOutput:
    """Settings for the file output.

    Attributes:
        level: Lowest level written.
        format: A name from :data:`FORMAT_ALIASES`, or a ``%``-style format string.
        hide_library_info: Drop records below WARNING from loggers outside the package.
        path: The log file. None writes to :func:`default_log_file`.
    """

    level: int = logging.DEBUG
    format: str = "full"
    hide_library_info: bool = False
    path: Path | None = None


@dataclass(frozen=True)
class MemoryOutput:
    """Settings for the memory output, which keeps the run's records for the program to read.

    Read them with :func:`memory_records`.

    Attributes:
        level: Lowest level kept.
        hide_library_info: Drop records below WARNING from loggers outside the package.
        max_records: Keep only the newest this many records. None keeps every record, which
            can use a lot of memory in a long run at DEBUG.
    """

    level: int = logging.DEBUG
    hide_library_info: bool = False
    max_records: int | None = None


@dataclass(frozen=True)
class EndOfRunOutput:
    """Settings for the end-of-run output.

    It collects records during the run and prints them again on standard error when the run
    ends, so warnings and errors are not lost in the scroll.

    Attributes:
        level: Lowest level collected.
        format: A name from :data:`FORMAT_ALIASES`, or a ``%``-style format string.
        hide_library_info: Drop records below WARNING from loggers outside the package.
    """

    level: int = logging.WARNING
    format: str = "short"
    hide_library_info: bool = False


DEFAULT_TERMINAL = TerminalOutput()
DEFAULT_FILE = FileOutput()

LIMITED_LOGGERS: tuple[str, ...] = ("azure", "msal")
"""Library loggers held at INFO and above while ``limit_sensitive_loggers`` is on.

At DEBUG, azure-core writes whole requests and responses, and msal writes token responses. A
DEBUG log file could then hold access tokens and Key Vault secrets.
"""

HANDLER_PREFIX = f"{PACKAGE}."
"""Start of the name of every handler this module adds, so it can find and replace them."""

MAX_LOG_BYTES = 5 * 1024 * 1024
"""A log file larger than this is rotated when logging is set up."""

LOG_BACKUPS = 3
"""How many rotated files are kept: ``<name>.1`` (newest) to ``<name>.3``."""


class _OwnRecordsFilter(logging.Filter):
    """Pass the package's own records, and records at WARNING or above from any logger."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Say whether an output keeps ``record``.

        Args:
            record: The record.

        Returns:
            True for the package's loggers, ``__main__`` (``python -m``), and any WARNING or
            above.
        """
        name = record.name
        own = name in (PACKAGE, "__main__") or name.startswith(f"{PACKAGE}.")
        return own or record.levelno >= logging.WARNING


MIN_SECRET_LENGTH = 6
"""Shortest value :func:`register_secret` accepts. A shorter one would mask ordinary text."""

REDACTED = "***"
"""What a registered secret is replaced with."""

_SECRETS: tuple[str, ...] = ()
"""The texts to hide, longest first.

Replaced whole, never changed in place, so a thread that is logging keeps a consistent copy
while another thread registers a secret.
"""

_SECRETS_LOCK = threading.Lock()
"""Held while :func:`register_secret` replaces :data:`_SECRETS`."""


def register_secret(value: str) -> None:
    """Hide ``value`` in every output of this module from now on.

    ``get_secret`` in the config system registers each value it reads from a credential
    backend. Handlers this module did not add get the original record.

    The value is also hidden as it appears inside a logged ``repr`` (a dict or list logged with
    ``%r``) and inside JSON, where a backslash or a quote mark in it is escaped.

    Args:
        value: The secret. Values shorter than :data:`MIN_SECRET_LENGTH` are ignored.
    """
    global _SECRETS  # replaced whole, see _SECRETS
    forms = {value, repr(value)[1:-1], json.dumps(value)[1:-1]}
    forms = {form for form in forms if len(form) >= MIN_SECRET_LENGTH}
    if not forms:
        return
    with _SECRETS_LOCK:
        _SECRETS = tuple(sorted(forms.union(_SECRETS), key=len, reverse=True))


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    """Replace each of ``secrets`` in ``text``, in order.

    Args:
        text: The text.
        secrets: The texts to hide, longest first, so a secret that contains another is
            replaced whole.

    Returns:
        The text with each secret replaced by :data:`REDACTED`.
    """
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text


def _redacted(record: logging.LogRecord) -> logging.LogRecord:
    """Return ``record``, or a copy of it with the registered secrets replaced.

    The copy has the finished message in ``msg`` and no ``args``, and its traceback as text in
    ``exc_text``. The original record is left as it is for other handlers.

    Args:
        record: The record.

    Returns:
        ``record`` itself when it holds no registered secret, otherwise the redacted copy.
    """
    secrets = _SECRETS  # one consistent copy for this record
    if not secrets:
        return record
    try:
        message = record.getMessage()
    except Exception:
        # A record whose arguments do not fit its message. The handler reports it when it
        # formats the record.
        return record
    exc_text = record.exc_text
    if record.exc_info and not exc_text:
        exc_text = logging.Formatter().formatException(record.exc_info)
    parts = (message, exc_text or "", record.stack_info or "")
    if not any(secret in part for part in parts for secret in secrets):
        return record
    clean = copy.copy(record)
    clean.msg = _redact(message, secrets)
    clean.args = None
    clean.exc_info = None
    clean.exc_text = _redact(exc_text, secrets) if exc_text else None
    clean.stack_info = _redact(record.stack_info, secrets) if record.stack_info else None
    return clean


class _Redacting(logging.Handler):
    """Mixin for this module's handlers: write a redacted copy of each record."""

    def emit(self, record: logging.LogRecord) -> None:
        """Write ``record`` with the registered secrets replaced.

        Args:
            record: The record.
        """
        super().emit(_redacted(record))


class _FileHandler(_Redacting, logging.FileHandler):
    """The file output's handler."""


class _StreamHandler(_Redacting, logging.StreamHandler):  # type: ignore[type-arg]
    """The terminal output's handler."""


# <template-only feature="rich">
class _LiveStreamHandler(_StreamHandler):
    """Write above a rich progress bar, which replaces standard error while it shows.

    Any other replacement of standard error, such as ``contextlib.redirect_stderr``, is left
    alone.
    """

    def emit(self, record: logging.LogRecord) -> None:
        """Write ``record`` above the progress bar, if one is showing.

        Args:
            record: The record.
        """
        configured = self.stream
        if hasattr(sys.stderr, "rich_proxied_file"):
            self.stream = sys.stderr
        try:
            super().emit(record)
        finally:
            self.stream = configured


# </template-only>
class _RecordBuffer(logging.Handler):
    """Keep copies of the records it receives, the newest ``max_records`` when one is set."""

    def __init__(self, max_records: int | None = None, format_spec: str = "") -> None:
        """Create an empty buffer.

        Args:
            max_records: Most records kept, or None for no limit.
            format_spec: The output's format, which decides whether its lines get color.
        """
        super().__init__()
        self.records: deque[logging.LogRecord] = deque(maxlen=max_records)
        self.format_spec = format_spec

    def emit(self, record: logging.LogRecord) -> None:
        """Keep a copy of ``record``, with the registered secrets replaced.

        Args:
            record: The record.
        """
        self.records.append(copy.copy(_redacted(record)))


_end_of_run_registered = False
"""Whether :func:`print_end_of_run` is registered with :mod:`atexit` yet."""

_original_excepthook: Callable[
    [type[BaseException], BaseException, TracebackType | None], object
] = sys.__excepthook__
_original_thread_excepthook: Callable[[threading.ExceptHookArgs], object] = threading.__excepthook__
_hooks_saved = False
"""Whether the hooks in place before the first :func:`configure_logging` call are saved."""


def _terminal_is_on() -> bool:
    """Say whether the terminal output is set up.

    Returns:
        True when :func:`configure_logging` added a terminal handler.
    """
    name = HANDLER_PREFIX + "terminal"
    return any(handler.name == name for handler in logging.getLogger().handlers)


def _log_uncaught(
    exc_type: type[BaseException], exc_value: BaseException, tb: TracebackType | None
) -> None:
    """Log an uncaught exception with its traceback, as ``sys.excepthook``.

    ``KeyboardInterrupt`` goes to the original hook and is not logged. When the terminal output
    is off, the original hook also runs, so the person still sees the traceback.

    Args:
        exc_type: The exception's class.
        exc_value: The exception.
        tb: Its traceback.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        _original_excepthook(exc_type, exc_value, tb)
        return
    logging.getLogger(PACKAGE).critical("Uncaught exception", exc_info=(exc_type, exc_value, tb))
    if not _terminal_is_on():
        _original_excepthook(exc_type, exc_value, tb)


def _log_thread_exception(args: threading.ExceptHookArgs) -> None:
    """Log an exception that ended a thread, as ``threading.excepthook``.

    ``SystemExit`` goes to the original hook, which ignores it. When the terminal output is
    off, the original hook also runs.

    Args:
        args: The exception and the thread it ended.
    """
    if issubclass(args.exc_type, SystemExit) or args.exc_value is None:
        _original_thread_excepthook(args)
        return
    name = args.thread.name if args.thread is not None else "unknown"
    logging.getLogger(PACKAGE).critical(
        "Uncaught exception in thread %s",
        name,
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )
    if not _terminal_is_on():
        _original_thread_excepthook(args)


def default_log_file() -> Path:
    r"""Return the default log file, in the OS per-user log folder.

    Returns:
        ``<user log folder>/<package>.log``, such as
        ``%LOCALAPPDATA%\<package>\Logs\<package>.log`` on Windows.
    """
    return Path(platformdirs.user_log_dir(PACKAGE, appauthor=False)) / f"{PACKAGE}.log"


def _rotate_at_start(
    path: Path, max_bytes: int = MAX_LOG_BYTES, backups: int = LOG_BACKUPS
) -> bool:
    """Rotate ``path`` when it is larger than ``max_bytes``.

    Rotation happens only here, when logging is set up, never while a run is writing. On
    Windows a file another run has open cannot be renamed, so rotation is then skipped and the
    new run adds to the same file. The live file is moved aside first, so the backups are only
    shifted once the rotation is sure to succeed.

    Args:
        path: The log file.
        max_bytes: Size above which the file is rotated.
        backups: How many rotated files to keep.

    Returns:
        False when a rename failed, True otherwise.
    """
    aside = path.with_name(f"{path.name}.rotating")
    try:
        if not path.is_file() or path.stat().st_size <= max_bytes:
            return True
        os.replace(path, aside)  # fails here when another run has the file open
    except OSError:
        return False
    try:
        for number in range(backups - 1, 0, -1):
            older = path.with_name(f"{path.name}.{number}")
            if older.exists():
                os.replace(older, path.with_name(f"{path.name}.{number + 1}"))
        os.replace(aside, path.with_name(f"{path.name}.1"))
    except OSError:
        with contextlib.suppress(OSError):
            os.replace(aside, path)  # put the run's file back
        return False
    return True


def _install(
    handler: logging.Handler,
    name: str,
    level: int,
    formatter: logging.Formatter | None,
    hide_library_info: bool,
) -> None:
    """Name, set up and add one managed handler to the root logger.

    Args:
        handler: The handler.
        name: Its name after :data:`HANDLER_PREFIX`.
        level: Its level.
        formatter: Its formatter, or None to keep the handler's own.
        hide_library_info: Add the filter that drops other loggers' records below WARNING.
    """
    handler.set_name(HANDLER_PREFIX + name)
    handler.setLevel(level)
    if formatter is not None:
        handler.setFormatter(formatter)
    if hide_library_info:
        handler.addFilter(_OwnRecordsFilter())
    logging.getLogger().addHandler(handler)


def remove_managed_handlers() -> None:
    """Remove and close the handlers :func:`configure_logging` added.

    Handlers added by anything else, such as pytest's log capture, stay.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        if (handler.name or "").startswith(HANDLER_PREFIX):
            root.removeHandler(handler)
            handler.close()


def configure_logging(
    *,
    terminal: TerminalOutput | None = DEFAULT_TERMINAL,
    file: FileOutput | None = DEFAULT_FILE,
    memory: MemoryOutput | None = None,
    end_of_run: EndOfRunOutput | None = None,
    limit_sensitive_loggers: bool = True,
) -> Path | None:
    """Set up logging for the run. Call it once, from the entry point.

    A second call replaces the handlers the first call added, and leaves every other handler
    alone.

    Args:
        terminal: Terminal output settings, or None for no terminal output.
        file: File output settings, or None for no log file.
        memory: Memory output settings, or None to keep no records in memory.
        end_of_run: End-of-run output settings, or None to print nothing again at the end.
        limit_sensitive_loggers: Hold the :data:`LIMITED_LOGGERS` at INFO and above. When
            False, their levels are left as they are.

    Returns:
        The log file in use, or None when there is none. There is none when ``file`` is None,
        and when the file cannot be opened. In that case a WARNING goes to the other outputs.

    Raises:
        ValueError: If an output's ``format`` is not an alias or a format string. Nothing is
            changed.
    """
    terminal_formatter = make_formatter(terminal.format) if terminal else None
    if terminal_formatter and terminal:
        terminal_formatter = _screen_formatter(terminal_formatter, sys.stderr, terminal.format)
    file_formatter = make_formatter(file.format) if file else None
    end_of_run_formatter = make_formatter(end_of_run.format) if end_of_run else None

    remove_managed_handlers()
    outputs = (terminal, file, memory, end_of_run)
    levels = [output.level for output in outputs if output is not None]
    logging.getLogger().setLevel(min(levels, default=logging.WARNING))
    if limit_sensitive_loggers:
        for name in LIMITED_LOGGERS:
            logging.getLogger(name).setLevel(logging.INFO)

    # Problems found while setting up are logged once the outputs exist.
    notes: list[tuple[int, str, tuple[object, ...]]] = []
    log_file = None
    if file is not None:
        target = file.path or default_log_file()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not _rotate_at_start(target):
                notes.append(
                    (logging.DEBUG, "Log rotation skipped: could not rename %s", (target,))
                )
            handler = _FileHandler(target, mode="a", encoding="utf-8")
        except OSError as error:
            notes.append(
                (logging.WARNING, "Not writing a log file: could not open %s: %s", (target, error))
            )
        else:
            _install(handler, "file", file.level, file_formatter, file.hide_library_info)
            log_file = target
    if terminal is not None:
        stream_handler: type[_StreamHandler] = _StreamHandler
        # <template-only feature="rich">
        if _is_screen(sys.stderr, terminal.format):
            stream_handler = _LiveStreamHandler
        # </template-only>
        _install(
            stream_handler(sys.stderr),
            "terminal",
            terminal.level,
            terminal_formatter,
            terminal.hide_library_info,
        )
    if memory is not None:
        _install(
            _RecordBuffer(memory.max_records),
            "memory",
            memory.level,
            None,
            memory.hide_library_info,
        )
    if end_of_run is not None:
        _install(
            _RecordBuffer(format_spec=end_of_run.format),
            "end_of_run",
            end_of_run.level,
            end_of_run_formatter,
            end_of_run.hide_library_info,
        )
        global _end_of_run_registered  # one registration per process
        if not _end_of_run_registered:
            atexit.register(print_end_of_run)
            _end_of_run_registered = True

    global _original_excepthook, _original_thread_excepthook, _hooks_saved
    if not _hooks_saved:  # a second call must not save this module's own hooks
        _original_excepthook, _original_thread_excepthook = sys.excepthook, threading.excepthook
        _hooks_saved = True
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_thread_exception

    logger = logging.getLogger(PACKAGE)
    for level, message, args in notes:
        logger.log(level, message, *args)
    return log_file


def _buffer(name: str) -> _RecordBuffer | None:
    """Return a managed record buffer on the root logger.

    Args:
        name: ``memory`` or ``end_of_run``.

    Returns:
        The buffer, or None when that output is off.
    """
    for handler in logging.getLogger().handlers:
        if handler.name == HANDLER_PREFIX + name and isinstance(handler, _RecordBuffer):
            return handler
    return None


def memory_records(min_level: int = logging.NOTSET) -> list[logging.LogRecord]:
    """Return the records the memory output has kept, oldest first.

    Args:
        min_level: Return only records at this level or above.

    Returns:
        A new list. It is empty when the memory output is off.
    """
    buffer = _buffer("memory")
    if buffer is None:
        return []
    return [record for record in buffer.records if record.levelno >= min_level]


def print_end_of_run() -> None:
    """Print the end-of-run output's records on standard error, then forget them.

    :func:`configure_logging` registers this with :mod:`atexit`, so it runs when the program
    ends, also after an uncaught exception. Call it yourself to print the records earlier. A
    later call prints only records logged since. It prints nothing when there are no records,
    or when the end-of-run output is off.
    """
    buffer = _buffer("end_of_run")
    if buffer is None or not buffer.records:
        return
    lines = [f"{len(buffer.records)} problem(s) logged during this run:"]
    formatter = buffer.formatter or logging.Formatter()
    formatter = _screen_formatter(formatter, sys.stderr, buffer.format_spec)
    lines += [formatter.format(record) for record in buffer.records]
    buffer.records.clear()
    sys.stderr.write("\n".join(lines) + "\n")
    sys.stderr.flush()


def add_verbosity_arguments(parser: argparse.ArgumentParser) -> None:
    """Add ``-v/--verbose`` and ``-q/--quiet`` to ``parser``. They cannot be used together.

    Pass the parsed arguments to :func:`terminal_level`.

    Args:
        parser: The command's argument parser.
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "-v", "--verbose", action="store_true", help="Show debug messages on the terminal."
    )
    group.add_argument(
        "-q", "--quiet", action="store_true", help="Show only warnings and errors on the terminal."
    )


def terminal_level(args: argparse.Namespace) -> int:
    """Return the terminal output's level for the parsed ``-v`` and ``-q`` flags.

    Args:
        args: Arguments parsed by a parser that :func:`add_verbosity_arguments` set up.

    Returns:
        DEBUG for ``-v``, WARNING for ``-q``, and INFO otherwise.
    """
    if args.verbose:
        return logging.DEBUG
    if args.quiet:
        return logging.WARNING
    return logging.INFO
