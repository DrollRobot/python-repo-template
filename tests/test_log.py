"""Tests for the logging module (src/python_repo_template/log.py)."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import io
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import platformdirs
import pytest

from python_repo_template import log

pytestmark = pytest.mark.unit

OWN = f"{log.PACKAGE}.tests"
"""A logger name inside the project's package."""


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Undo everything configure_logging changed, so tests do not leak handlers or hooks."""
    excepthook, thread_hook = sys.excepthook, threading.excepthook
    root_level = logging.getLogger().level
    yield
    log.remove_managed_handlers()
    logging.getLogger().setLevel(root_level)
    for name in log.LIMITED_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    sys.excepthook, threading.excepthook = excepthook, thread_hook


def _file(tmp_path: Path, **kwargs: object) -> log.FileOutput:
    """Return a file output writing to ``tmp_path/x.log``, never the real log folder."""
    return log.FileOutput(path=tmp_path / "x.log", **kwargs)  # type: ignore[arg-type]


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
    assert re.fullmatch(r"\d\d:\d\d:\d\d \| INFO     \| Checked 42 tenants", line)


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


# ---------------------------------------------------------------------------
# configure_logging: terminal and file outputs
# ---------------------------------------------------------------------------


def test_default_log_file_is_in_the_user_log_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[object, ...]] = []

    def fake_user_log_dir(*args: object, **kwargs: object) -> str:
        calls.append((*args, kwargs))
        return str(tmp_path)

    monkeypatch.setattr(platformdirs, "user_log_dir", fake_user_log_dir)
    assert log.default_log_file() == tmp_path / f"{log.PACKAGE}.log"
    assert calls == [(log.PACKAGE, {"appauthor": False})]


def test_the_defaults_are_the_spec_values() -> None:
    assert log.TerminalOutput(logging.INFO, "short", False) == log.DEFAULT_TERMINAL
    assert log.FileOutput(logging.DEBUG, "full", False, None) == log.DEFAULT_FILE


def test_terminal_writes_short_lines_to_stderr_at_info(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log.configure_logging(file=_file(tmp_path))
    logging.getLogger(OWN).debug("hidden")
    logging.getLogger(OWN).info("shown")
    captured = capsys.readouterr()
    assert re.fullmatch(r"\d\d:\d\d:\d\d \| INFO     \| shown\n", captured.err)
    assert captured.out == ""


@pytest.mark.integration
def test_file_gets_debug_lines_in_full_format(tmp_path: Path) -> None:
    path = log.configure_logging(terminal=None, file=_file(tmp_path))
    logging.getLogger(OWN).debug("deep")
    assert path == tmp_path / "x.log"
    assert "| DEBUG    | " in path.read_text(encoding="utf-8")


@pytest.mark.integration
def test_the_default_file_is_used_when_no_path_is_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platformdirs, "user_log_dir", lambda *a, **k: str(tmp_path / "Logs"))
    path = log.configure_logging(terminal=None)
    logging.getLogger(OWN).info("in the default file")
    assert path == tmp_path / "Logs" / f"{log.PACKAGE}.log"
    assert "in the default file" in path.read_text(encoding="utf-8")


def test_each_output_takes_its_own_level_and_format(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = log.configure_logging(
        terminal=log.TerminalOutput(level=logging.WARNING, format="message"),
        file=_file(tmp_path, level=logging.INFO, format="%(levelname)s/%(message)s"),
    )
    logging.getLogger(OWN).debug("d")
    logging.getLogger(OWN).info("i")
    logging.getLogger(OWN).warning("w")
    assert capsys.readouterr().err == "WARNING: w\n"
    assert path is not None
    assert path.read_text(encoding="utf-8") == "INFO/i\nWARNING/w\n"


def test_none_turns_an_output_off(capsys: pytest.CaptureFixture[str]) -> None:
    assert log.configure_logging(terminal=None, file=None) is None
    logging.getLogger(OWN).warning("nowhere")
    assert capsys.readouterr().err == ""


def test_root_level_is_the_lowest_output_level(tmp_path: Path) -> None:
    log.configure_logging(terminal=log.TerminalOutput(level=logging.ERROR), file=None)
    assert logging.getLogger().level == logging.ERROR
    log.configure_logging(file=_file(tmp_path))
    assert logging.getLogger().level == logging.DEBUG


def test_an_unknown_format_fails_before_anything_changes(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown log format"):
        log.configure_logging(terminal=log.TerminalOutput(format="fancy"), file=_file(tmp_path))
    assert not (tmp_path / "x.log").exists()


@pytest.mark.integration
def test_a_second_call_replaces_the_first(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log.configure_logging(file=log.FileOutput(path=tmp_path / "a.log"))
    log.configure_logging(file=log.FileOutput(path=tmp_path / "b.log"))
    logging.getLogger(OWN).info("once")
    assert capsys.readouterr().err.count("once") == 1
    assert "once" not in (tmp_path / "a.log").read_text(encoding="utf-8")
    assert "once" in (tmp_path / "b.log").read_text(encoding="utf-8")


def test_other_handlers_are_left_alone(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    log.configure_logging(terminal=None, file=_file(tmp_path))
    log.configure_logging(terminal=None, file=_file(tmp_path))
    logging.getLogger(OWN).warning("seen by caplog")
    assert [r.getMessage() for r in caplog.records] == ["seen by caplog"]


@pytest.mark.integration
def test_an_unwritable_file_is_skipped_with_a_warning(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("", encoding="utf-8")
    assert log.configure_logging(file=log.FileOutput(path=blocker / "x.log")) is None
    err = capsys.readouterr().err
    assert "WARNING" in err
    assert "Not writing a log file: could not open" in err
    assert str(blocker / "x.log") in err


@pytest.mark.integration
def test_the_file_is_utf8(tmp_path: Path) -> None:
    path = log.configure_logging(terminal=None, file=_file(tmp_path))
    logging.getLogger(OWN).info("caf\u00e9 \u2713")
    assert path is not None
    assert "caf\u00e9 \u2713" in path.read_text(encoding="utf-8")


@pytest.mark.integration
def test_the_file_is_appended_to(tmp_path: Path) -> None:
    (tmp_path / "x.log").write_text("earlier run\n", encoding="utf-8")
    log.configure_logging(terminal=None, file=_file(tmp_path))
    logging.getLogger(OWN).info("this run")
    text = (tmp_path / "x.log").read_text(encoding="utf-8")
    assert text.startswith("earlier run\n")
    assert "this run" in text


MAX_BYTES = 5 * 1024 * 1024


@pytest.mark.integration
def test_rotation_happens_at_setup(tmp_path: Path) -> None:
    path = tmp_path / "x.log"
    path.write_bytes(b"x" * (MAX_BYTES + 1))
    log.configure_logging(terminal=None, file=log.FileOutput(path=path))
    assert (tmp_path / "x.log.1").stat().st_size == MAX_BYTES + 1
    assert path.stat().st_size < 1024


@pytest.mark.integration
def test_a_file_at_the_limit_is_not_rotated(tmp_path: Path) -> None:
    path = tmp_path / "x.log"
    path.write_bytes(b"x" * MAX_BYTES)
    log.configure_logging(terminal=None, file=log.FileOutput(path=path))
    assert not (tmp_path / "x.log.1").exists()


@pytest.mark.integration
def test_rotation_keeps_three_backups(tmp_path: Path) -> None:
    path = tmp_path / "x.log"
    for name in ("x.log.1", "x.log.2", "x.log.3"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    path.write_bytes(b"x" * (MAX_BYTES + 1))
    log.configure_logging(terminal=None, file=log.FileOutput(path=path))
    assert (tmp_path / "x.log.2").read_text(encoding="utf-8") == "x.log.1"
    assert (tmp_path / "x.log.3").read_text(encoding="utf-8") == "x.log.2"
    assert not (tmp_path / "x.log.4").exists()


@pytest.mark.integration
def test_rotation_in_use_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "x.log"
    path.write_bytes(b"x" * (MAX_BYTES + 1))

    def in_use(src: object, dst: object) -> None:
        raise PermissionError("The process cannot access the file")

    monkeypatch.setattr(os, "replace", in_use)
    assert log.configure_logging(terminal=None, file=log.FileOutput(path=path)) == path
    logging.getLogger(OWN).info("appended")
    text = path.read_text(encoding="utf-8")
    assert "Log rotation skipped" in text
    assert "appended" in text


@pytest.mark.integration
def test_rotation_in_use_keeps_every_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "x.log"
    for name in ("x.log.1", "x.log.2", "x.log.3"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    path.write_bytes(b"x" * (MAX_BYTES + 1))
    real_replace = os.replace

    def live_file_in_use(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(src) == path:
            raise PermissionError("The process cannot access the file")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", live_file_in_use)
    log.configure_logging(terminal=None, file=log.FileOutput(path=path))
    for name in ("x.log.1", "x.log.2", "x.log.3"):
        assert (tmp_path / name).read_text(encoding="utf-8") == name


def test_limited_loggers_are_held_at_info() -> None:
    assert log.LIMITED_LOGGERS == ("azure", "msal")
    log.configure_logging(terminal=None, file=None)
    assert logging.getLogger("azure").level == logging.INFO
    assert logging.getLogger("msal").level == logging.INFO


def test_limited_loggers_drop_debug_before_any_output(tmp_path: Path) -> None:
    path = log.configure_logging(terminal=None, file=_file(tmp_path))
    logging.getLogger("azure.core.pipeline").debug("request body")
    logging.getLogger("azure.core.pipeline").info("request sent")
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "request body" not in text
    assert "request sent" in text


def test_turning_the_limit_off_leaves_their_levels_alone() -> None:
    logging.getLogger("azure").setLevel(logging.DEBUG)
    log.configure_logging(terminal=None, file=None, limit_sensitive_loggers=False)
    assert logging.getLogger("azure").level == logging.DEBUG


def test_hide_library_info_drops_other_loggers_below_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure_logging(
        terminal=log.TerminalOutput(format="message", hide_library_info=True), file=None
    )
    logging.getLogger("urllib3").info("lib info")
    logging.getLogger("urllib3").warning("lib warning")
    logging.getLogger(OWN).info("own info")
    logging.getLogger(log.PACKAGE).info("package info")
    logging.getLogger("__main__").info("main info")
    assert capsys.readouterr().err.splitlines() == [
        "WARNING: lib warning",
        "own info",
        "package info",
        "main info",
    ]


def test_hide_library_info_does_not_match_a_longer_package_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure_logging(
        terminal=log.TerminalOutput(format="message", hide_library_info=True), file=None
    )
    logging.getLogger(f"{log.PACKAGE}_extras").info("other package")
    assert capsys.readouterr().err == ""


def test_hide_library_info_is_per_output(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = log.configure_logging(
        terminal=log.TerminalOutput(hide_library_info=True), file=_file(tmp_path)
    )
    logging.getLogger("urllib3").info("lib info")
    assert "lib info" not in capsys.readouterr().err
    assert path is not None
    assert "lib info" in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Memory and end-of-run outputs
# ---------------------------------------------------------------------------


def _messages(records: list[logging.LogRecord]) -> list[str]:
    """Return each record's message."""
    return [record.getMessage() for record in records]


def test_memory_and_end_of_run_defaults_are_the_spec_values() -> None:
    assert log.MemoryOutput(logging.DEBUG, False, None) == log.MemoryOutput()
    assert log.EndOfRunOutput(logging.WARNING, "short", False) == log.EndOfRunOutput()


def test_memory_is_off_by_default() -> None:
    log.configure_logging(terminal=None, file=None)
    logging.getLogger(OWN).error("not kept")
    assert log.memory_records() == []


def test_memory_keeps_records_at_its_level() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput(level=logging.INFO))
    logger = logging.getLogger(OWN)
    logger.debug("d")
    logger.info("i")
    logger.error("e")
    assert _messages(log.memory_records()) == ["i", "e"]


def test_memory_records_filters_by_level() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    logging.getLogger(OWN).info("i")
    logging.getLogger(OWN).error("e")
    assert _messages(log.memory_records(logging.ERROR)) == ["e"]


def test_memory_keeps_debug_by_default() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    logging.getLogger(OWN).debug("d")
    assert _messages(log.memory_records()) == ["d"]


def test_memory_max_records_keeps_the_newest() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput(max_records=2))
    for number in range(5):
        logging.getLogger(OWN).info("n%d", number)
    assert _messages(log.memory_records()) == ["n3", "n4"]


def test_memory_hide_library_info() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput(hide_library_info=True))
    logging.getLogger("urllib3").info("lib info")
    logging.getLogger(OWN).info("own info")
    assert _messages(log.memory_records()) == ["own info"]


def test_reconfiguring_starts_an_empty_memory() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    logging.getLogger(OWN).info("first run")
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    assert log.memory_records() == []


def test_memory_records_returns_a_copy() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    logging.getLogger(OWN).info("kept")
    log.memory_records().clear()
    assert _messages(log.memory_records()) == ["kept"]


def test_end_of_run_prints_problems_again(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(file=None, end_of_run=log.EndOfRunOutput())
    logger = logging.getLogger(OWN)
    logger.info("fine")
    logger.warning("careful")
    logger.error("broken")
    capsys.readouterr()
    log.print_end_of_run()
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == "2 problem(s) logged during this run:"
    assert re.fullmatch(r"\d\d:\d\d:\d\d \| WARNING  \| careful", lines[1])
    assert re.fullmatch(r"\d\d:\d\d:\d\d \| ERROR    \| broken", lines[2])
    assert len(lines) == 3


def test_end_of_run_takes_its_own_level_and_format(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(
        terminal=None,
        file=None,
        end_of_run=log.EndOfRunOutput(level=logging.ERROR, format="message"),
    )
    logging.getLogger(OWN).warning("careful")
    logging.getLogger(OWN).error("broken")
    log.print_end_of_run()
    assert capsys.readouterr().err == "1 problem(s) logged during this run:\nERROR: broken\n"


def test_end_of_run_works_with_the_terminal_off(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    logging.getLogger(OWN).warning("careful")
    assert capsys.readouterr().err == ""
    log.print_end_of_run()
    assert "careful" in capsys.readouterr().err


def test_end_of_run_prints_once(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    logging.getLogger(OWN).warning("careful")
    log.print_end_of_run()
    capsys.readouterr()
    log.print_end_of_run()
    assert capsys.readouterr().err == ""


def test_end_of_run_prints_nothing_without_problems(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    logging.getLogger(OWN).info("fine")
    log.print_end_of_run()
    assert capsys.readouterr().err == ""


def test_print_end_of_run_without_the_output_does_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure_logging(terminal=None, file=None)
    logging.getLogger(OWN).warning("careful")
    log.print_end_of_run()
    assert capsys.readouterr().err == ""


@pytest.mark.integration
def test_the_end_of_run_header_never_reaches_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = log.configure_logging(
        terminal=None, file=_file(tmp_path), end_of_run=log.EndOfRunOutput()
    )
    logging.getLogger(OWN).warning("careful")
    log.print_end_of_run()
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "problem(s) logged" not in text
    assert text.count("careful") == 1


def test_end_of_run_is_registered_with_atexit_once(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: list[object] = []
    monkeypatch.setattr(atexit, "register", registered.append)
    monkeypatch.setattr(log, "_end_of_run_registered", False)
    log.configure_logging(terminal=None, file=None)
    assert registered == []
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    assert registered == [log.print_end_of_run]


# ---------------------------------------------------------------------------
# Secret redaction
# ---------------------------------------------------------------------------

SECRET = "hunter2-very-secret"  # noqa: S105  (a fake value for the redaction tests)


@pytest.fixture(autouse=True)
def _forget_secrets() -> Iterator[None]:
    """Clear the registered secrets after each test."""
    yield
    log._SECRETS = ()


@pytest.mark.integration
def test_a_registered_secret_is_hidden_in_every_output(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = log.configure_logging(
        file=_file(tmp_path), memory=log.MemoryOutput(), end_of_run=log.EndOfRunOutput()
    )
    log.register_secret(SECRET)
    logging.getLogger("azure.core").warning("token %s", SECRET)
    log.print_end_of_run()
    assert path is not None
    outputs = {
        "terminal and end-of-run": capsys.readouterr().err,
        "file": path.read_text(encoding="utf-8"),
        "memory": log.memory_records()[0].getMessage(),
    }
    for name, text in outputs.items():
        assert SECRET not in text, name
        assert "token ***" in text, name


def test_a_secret_in_the_message_text_is_hidden(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(file=None)
    log.register_secret(SECRET)
    logging.getLogger(OWN).info(f"token {SECRET} and {SECRET} again")  # noqa: G004
    assert capsys.readouterr().err.endswith("token *** and *** again\n")


@pytest.mark.integration
def test_a_secret_in_a_traceback_is_hidden(tmp_path: Path) -> None:
    path = log.configure_logging(terminal=None, file=_file(tmp_path))
    log.register_secret(SECRET)
    try:
        raise ValueError(f"bad token {SECRET}")
    except ValueError:
        logging.getLogger(OWN).exception("failed")
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert SECRET not in text
    assert "ValueError: bad token ***" in text


def test_a_secret_in_a_traceback_is_hidden_in_json(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(terminal=log.TerminalOutput(format="json"), file=None)
    log.register_secret(SECRET)
    try:
        raise ValueError(f"bad token {SECRET}")
    except ValueError:
        logging.getLogger(OWN).exception("failed")
    data = json.loads(capsys.readouterr().err)
    assert "ValueError: bad token ***" in data["exception"]


def test_a_secret_in_stack_info_is_hidden(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(file=None)
    log.register_secret(SECRET)
    # The stack text quotes this source line, comment and all.
    logging.getLogger(OWN).info("here", stack_info=True)  # hunter2-very-secret
    err = capsys.readouterr().err
    assert "Stack (most recent call last)" in err
    assert SECRET not in err
    assert f"# {log.REDACTED}" in err


def test_other_handlers_get_the_original_record(caplog: pytest.LogCaptureFixture) -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    log.register_secret(SECRET)
    logging.getLogger(OWN).warning("token %s", SECRET)
    assert caplog.records[0].args == (SECRET,)
    assert log.memory_records()[0].getMessage() == "token ***"


def test_records_without_a_secret_keep_their_arguments() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    log.register_secret(SECRET)
    logging.getLogger(OWN).info("count %d", 3)
    assert log.memory_records()[0].args == (3,)


def test_short_values_are_not_registered(capsys: pytest.CaptureFixture[str]) -> None:
    assert log.MIN_SECRET_LENGTH == 6
    log.configure_logging(file=None)
    log.register_secret("12345")
    log.register_secret("")
    logging.getLogger(OWN).info("order 12345")
    assert capsys.readouterr().err.endswith("order 12345\n")


def test_a_value_at_the_minimum_length_is_registered(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(file=None)
    log.register_secret("123456")
    logging.getLogger(OWN).info("order 123456")
    assert capsys.readouterr().err.endswith("order ***\n")


def test_the_longer_of_two_overlapping_secrets_is_hidden_whole(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure_logging(file=None)
    log.register_secret("abcdef")
    log.register_secret("abcdefghij")
    logging.getLogger(OWN).info("value abcdefghij")
    assert capsys.readouterr().err.endswith("value ***\n")


def test_registering_while_logging_never_raises() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput(max_records=1))
    log.register_secret(SECRET)
    stop = threading.Event()

    def register() -> None:
        number = 0
        while not stop.is_set():
            log.register_secret(f"secret-{number:08d}")
            number += 1

    thread = threading.Thread(target=register)
    thread.start()
    try:
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            logging.getLogger(OWN).info("hello %s", "world")
    finally:
        stop.set()
        thread.join()


ESCAPED = "pa\\ss\"wo'rd-x"  # a fake secret with a backslash and both quote marks


def test_a_secret_is_hidden_in_a_logged_dict() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    log.register_secret(ESCAPED)
    logging.getLogger(OWN).info("settings %r", {"pw": ESCAPED})
    message = log.memory_records()[0].getMessage()
    assert message == "settings {'pw': '***'}"


def test_a_secret_is_hidden_in_logged_json() -> None:
    log.configure_logging(terminal=None, file=None, memory=log.MemoryOutput())
    log.register_secret(ESCAPED)
    logging.getLogger(OWN).info("body %s", json.dumps({"pw": ESCAPED}))
    assert log.memory_records()[0].getMessage() == 'body {"pw": "***"}'


# ---------------------------------------------------------------------------
# Color
# ---------------------------------------------------------------------------

ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Tty(io.StringIO):
    """A text stream that says it is a terminal."""

    def isatty(self) -> bool:
        """Say this stream is a terminal."""
        return True


def _tty(monkeypatch: pytest.MonkeyPatch) -> _Tty:
    """Replace standard error with a fake terminal that supports ANSI color.

    Call it in the test body: pytest puts its own standard error back when the body starts,
    which would undo a fixture's replacement.
    """
    stream = _Tty()
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(log, "_console_supports_ansi", lambda: True)
    return stream


def _colored(word: str, text: str) -> bool:
    """Say whether ``word`` is wrapped in a color."""
    return re.search(rf"\x1b\[[0-9;]+m{word}\x1b\[0m", text) is not None


def test_the_plain_color_formatter_uses_the_ansi_colors() -> None:
    formatter = log._ColorFormatter(log.make_formatter("message"))
    assert formatter.format(_record(logging.WARNING)) == (
        "\x1b[33mWARNING\x1b[0m: Checked 42 tenants"
    )


def test_the_colors_are_the_spec_values() -> None:
    assert log.LEVEL_COLORS == {
        logging.WARNING: "\x1b[33m",
        logging.ERROR: "\x1b[31m",
        logging.CRITICAL: "\x1b[91m",
    }
    assert log.RESET == "\x1b[0m"


def test_info_has_no_color(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(file=None)
    logging.getLogger(OWN).info("hello")
    assert not ANSI.search(tty.getvalue())


@pytest.mark.parametrize("level", [logging.WARNING, logging.ERROR, logging.CRITICAL])
def test_each_level_has_its_color(monkeypatch: pytest.MonkeyPatch, level: int) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(file=None)
    logging.getLogger(OWN).log(level, "hello")
    assert _colored(logging.getLevelName(level), tty.getvalue())


def test_debug_has_no_color(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(terminal=log.TerminalOutput(level=logging.DEBUG), file=None)
    logging.getLogger(OWN).debug("hello")
    assert not ANSI.search(tty.getvalue())


def test_color_keeps_the_padding(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(file=None)
    logging.getLogger(OWN).info("hello")
    assert re.fullmatch(r"\d\d:\d\d:\d\d \| INFO     \| hello\n", ANSI.sub("", tty.getvalue()))


def test_a_level_name_inside_the_message_is_not_colored(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(terminal=log.TerminalOutput(format="message"), file=None)
    logging.getLogger(OWN).info("INFO about the run")
    logging.getLogger(OWN).warning("WARNING again")
    assert _colored("WARNING", tty.getvalue())
    assert ANSI.sub("", tty.getvalue()) == "INFO about the run\nWARNING: WARNING again\n"


def test_json_is_never_colored(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(terminal=log.TerminalOutput(format="json"), file=None)
    logging.getLogger(OWN).warning("hello")
    assert not ANSI.search(tty.getvalue())
    assert json.loads(tty.getvalue())["level"] == "WARNING"


def test_no_color_when_not_a_tty(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("hello")
    assert not ANSI.search(capsys.readouterr().err)


def test_no_color_when_no_color_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("hello")
    assert not ANSI.search(tty.getvalue())


def test_an_empty_no_color_does_not_turn_color_off(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "")
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("hello")
    assert ANSI.search(tty.getvalue())


def test_no_color_when_the_console_cannot_show_it(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    monkeypatch.setattr(log, "_console_supports_ansi", lambda: False)
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("hello")
    assert not ANSI.search(tty.getvalue())


@pytest.mark.integration
def test_the_file_never_gets_color(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _tty(monkeypatch)
    path = log.configure_logging(file=_file(tmp_path))
    logging.getLogger(OWN).warning("hello")
    assert path is not None
    assert not ANSI.search(path.read_text(encoding="utf-8"))


def test_memory_records_never_get_color(monkeypatch: pytest.MonkeyPatch) -> None:
    _tty(monkeypatch)
    log.configure_logging(file=None, memory=log.MemoryOutput())
    logging.getLogger(OWN).warning("hello")
    assert log.memory_records()[0].levelname == "WARNING"


def test_end_of_run_is_colored_on_a_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    logging.getLogger(OWN).error("broken")
    log.print_end_of_run()
    assert _colored("ERROR", tty.getvalue())


def test_end_of_run_is_not_colored_off_a_tty(capsys: pytest.CaptureFixture[str]) -> None:
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    logging.getLogger(OWN).error("broken")
    log.print_end_of_run()
    assert not ANSI.search(capsys.readouterr().err)


def test_redirect_stderr_does_not_capture_terminal_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    log.configure_logging(file=None)
    captured = io.StringIO()
    with contextlib.redirect_stderr(captured):
        logging.getLogger(OWN).warning("careful")
    assert captured.getvalue() == ""
    assert "careful" in tty.getvalue()


# <template-only feature="rich">
# ---------------------------------------------------------------------------
# rich terminal lines
# ---------------------------------------------------------------------------

SCREEN = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@pytest.fixture(autouse=True)
def _modern_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep rich from drawing for an old Windows console, as a CI runner would make it."""
    monkeypatch.setattr("rich.console.WINDOWS", False)


def test_a_long_message_wraps_under_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    monkeypatch.setenv("COLUMNS", "60")
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("word " * 12)
    first, *rest = SCREEN.sub("", tty.getvalue()).rstrip("\n").split("\n")
    assert first[8:].startswith(" | WARNING  | word")
    assert rest
    assert all(part.startswith(" " * 22 + "word") for part in rest)


def test_no_color_still_wraps(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "60")
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("word " * 12)
    assert not ANSI.search(tty.getvalue())
    assert "\n" + " " * 22 + "word" in tty.getvalue()


def test_a_wrapped_secret_stays_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _tty(monkeypatch)
    monkeypatch.setenv("COLUMNS", "60")
    monkeypatch.setattr(log, "_SECRETS", ())
    log.register_secret("abcdefghij" * 5)
    log.configure_logging(file=None)
    logging.getLogger(OWN).warning("the key is %s", "abcdefghij" * 5)
    text = SCREEN.sub("", tty.getvalue())
    assert "***" in text
    assert "abcdefghij" not in text


def test_a_log_line_during_a_progress_bar_gets_its_own_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from python_repo_template.style import Output

    tty = _tty(monkeypatch)
    log.configure_logging(file=None)
    with Output(sys.stderr).progress() as bar:
        bar.stage("Working", 2)
        logging.getLogger(OWN).warning("careful")
    text = SCREEN.sub("", tty.getvalue().replace("\x1b[2K", "\n"))
    assert re.search(r"(?m)^\d\d:\d\d:\d\d \| WARNING  \| careful\s*$", text)


def test_redirected_log_lines_stay_on_standard_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from python_repo_template.style import Output

    screen = _Tty()
    monkeypatch.setattr(sys, "stdout", screen)
    log.configure_logging(file=None)
    with Output(sys.stdout).progress() as bar:
        bar.stage("Working", 2)
        logging.getLogger(OWN).warning("careful")
    assert "careful" not in screen.getvalue()
    assert "careful" in capsys.readouterr().err


# </template-only>
# ---------------------------------------------------------------------------
# Uncaught exceptions
# ---------------------------------------------------------------------------


def _crash(error: BaseException) -> None:
    """Pass ``error`` to sys.excepthook, as Python does for an uncaught exception."""
    try:
        raise error
    except BaseException:
        exc_type, exc_value, tb = sys.exc_info()
        assert exc_type is not None
        assert exc_value is not None
        sys.excepthook(exc_type, exc_value, tb)


@pytest.mark.integration
def test_an_uncaught_exception_reaches_the_file(tmp_path: Path) -> None:
    path = log.configure_logging(terminal=None, file=_file(tmp_path))
    _crash(RuntimeError("boom"))
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "| CRITICAL | " in text
    assert "Uncaught exception" in text
    assert "RuntimeError: boom" in text
    assert "Traceback (most recent call last)" in text


def test_the_traceback_is_printed_once_when_the_terminal_is_on(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure_logging(file=None)
    _crash(RuntimeError("boom"))
    err = capsys.readouterr().err
    assert err.count("RuntimeError: boom") == 1
    assert "CRITICAL | Uncaught exception" in err


def test_the_default_hook_still_runs_when_the_terminal_is_off(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure_logging(terminal=None, file=None)
    _crash(RuntimeError("boom"))
    err = capsys.readouterr().err
    assert "RuntimeError: boom" in err
    assert "Uncaught exception" not in err


@pytest.mark.integration
def test_keyboard_interrupt_is_not_logged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = log.configure_logging(file=_file(tmp_path))
    _crash(KeyboardInterrupt())
    assert path is not None
    assert "Uncaught exception" not in path.read_text(encoding="utf-8")
    assert "KeyboardInterrupt" in capsys.readouterr().err


@pytest.mark.integration
def test_a_thread_exception_is_logged(tmp_path: Path) -> None:
    path = log.configure_logging(file=_file(tmp_path))

    def fail() -> None:
        raise RuntimeError("thread boom")

    thread = threading.Thread(target=fail, name="worker-1")
    thread.start()
    thread.join()
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "Uncaught exception in thread worker-1" in text
    assert "RuntimeError: thread boom" in text


@pytest.mark.integration
def test_reconfiguring_does_not_chain_hooks(tmp_path: Path) -> None:
    log.configure_logging(terminal=None, file=_file(tmp_path))
    path = log.configure_logging(terminal=None, file=_file(tmp_path))
    _crash(RuntimeError("boom"))
    assert path is not None
    assert path.read_text(encoding="utf-8").count("Uncaught exception") == 1


def test_a_hook_installed_before_setup_still_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(log, "_hooks_saved", False)
    monkeypatch.setattr(sys, "excepthook", lambda t, v, tb: seen.append(str(v)))
    log.configure_logging(terminal=None, file=None)
    _crash(RuntimeError("boom"))
    assert seen == ["boom"]


# ---------------------------------------------------------------------------
# Command-line flags
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    """Return a parser with the verbosity flags."""
    parser = argparse.ArgumentParser()
    log.add_verbosity_arguments(parser)
    return parser


@pytest.mark.parametrize(
    ("argv", "level"),
    [
        ([], logging.INFO),
        (["-v"], logging.DEBUG),
        (["--verbose"], logging.DEBUG),
        (["-q"], logging.WARNING),
        (["--quiet"], logging.WARNING),
    ],
)
def test_terminal_level_from_flags(argv: list[str], level: int) -> None:
    assert log.terminal_level(_parser().parse_args(argv)) == level


def test_verbose_and_quiet_together_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _parser().parse_args(["-v", "-q"])
    assert "not allowed with argument" in capsys.readouterr().err
