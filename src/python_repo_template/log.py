"""Logging setup for python_repo_template.

The template manages this file: a template sync replaces local edits. Change its behavior with
the options of :func:`configure_logging`.

Only the entry point (``main()``) configures logging. Other modules get their loggers with
``logging.getLogger(__name__)`` and never add handlers.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

PACKAGE = __name__.rpartition(".")[0]
"""The package's import name. Loggers named after its modules are the project's own."""

FORMAT_ALIASES: tuple[str, ...] = ("full", "short", "message", "json")
"""Names an output's ``format`` can take in place of a ``%``-style format string."""

FULL_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s.%(funcName)s | %(message)s"
SHORT_FORMAT = "%(asctime)s %(levelname)-8s %(message)s"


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
