"""Tests for the logging module (src/python_repo_template/log.py)."""

from __future__ import annotations

import json
import logging
import re
import sys

import pytest

from python_repo_template import log

pytestmark = pytest.mark.unit

# 2026-12-15 10:42:07.123 UTC.
FIXED_TIME = 1797331327.123


def _record(level: int = logging.INFO, exc_info: bool = False) -> logging.LogRecord:
    """Build the spec's example record: "Checked 42 tenants" from my_pkg.sync.run."""
    info = None
    if exc_info:
        try:
            raise ValueError("bad input")
        except ValueError:
            info = sys.exc_info()
    record = logging.LogRecord(
        "my_pkg.sync", level, __file__, 1, "Checked %d tenants", (42,), info, func="run"
    )
    record.created = FIXED_TIME
    record.msecs = 123.0
    return record


ISO = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d"


# ---------------------------------------------------------------------------
# Formats
# ---------------------------------------------------------------------------


def test_full_alias_matches_the_spec() -> None:
    line = log.make_formatter("full").format(_record())
    assert re.fullmatch(ISO + r" \| INFO     \| my_pkg\.sync\.run \| Checked 42 tenants", line)


def test_full_alias_uses_the_records_milliseconds() -> None:
    line = log.make_formatter("full").format(_record())
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.123", line)


def test_short_alias_matches_the_spec() -> None:
    line = log.make_formatter("short").format(_record())
    assert re.fullmatch(r"\d\d:\d\d:\d\d INFO     Checked 42 tenants", line)


def test_message_alias_prints_only_the_message_below_warning() -> None:
    assert log.make_formatter("message").format(_record()) == "Checked 42 tenants"


def test_message_alias_prefixes_warnings_and_above() -> None:
    formatter = log.make_formatter("message")
    assert formatter.format(_record(logging.WARNING)) == "WARNING: Checked 42 tenants"
    assert formatter.format(_record(logging.ERROR)) == "ERROR: Checked 42 tenants"


def test_json_alias_has_the_spec_fields() -> None:
    data = json.loads(log.make_formatter("json").format(_record()))
    assert set(data) == {"time", "level", "logger", "function", "message"}
    assert re.fullmatch(ISO, data["time"])
    assert (data["level"], data["logger"], data["function"], data["message"]) == (
        "INFO",
        "my_pkg.sync",
        "run",
        "Checked 42 tenants",
    )


def test_json_alias_adds_the_exception_text() -> None:
    data = json.loads(log.make_formatter("json").format(_record(exc_info=True)))
    assert "Traceback" in data["exception"]
    assert "ValueError: bad input" in data["exception"]


def test_json_alias_is_one_line_with_a_traceback() -> None:
    line = log.make_formatter("json").format(_record(exc_info=True))
    assert "\n" not in line


def test_a_format_string_uses_iso_time() -> None:
    line = log.make_formatter("%(asctime)s - %(message)s").format(_record())
    assert re.fullmatch(ISO + " - Checked 42 tenants", line)


def test_an_unknown_alias_raises_naming_the_aliases() -> None:
    with pytest.raises(ValueError, match="full, short, message, json"):
        log.make_formatter("fancy")
