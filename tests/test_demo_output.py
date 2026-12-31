"""Tests for scripts/demo_output.py: it prints every style and every log format."""

from __future__ import annotations

import importlib.util
import io
import logging
import re
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from python_repo_template.style import Role

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_output.py"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("demo_output", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = _load_script()


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Undo what the demo's configure_logging calls changed."""
    hooks, level = (sys.excepthook, threading.excepthook), logging.getLogger().level
    yield
    sys.excepthook, threading.excepthook = hooks
    logging.getLogger().setLevel(level)


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _run(capsys: pytest.CaptureFixture[str]) -> str:
    assert demo.main(["--delay", "0"]) == 0
    return capsys.readouterr().err


def test_shows_every_role(capsys: pytest.CaptureFixture[str]) -> None:
    text = _run(capsys)

    for role in Role:
        assert f"{role.name}: " in text
    assert "RESULT: " in text


def test_shows_the_boxes_and_progress_bar_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    screen = _Tty()
    monkeypatch.setattr(sys, "stderr", screen)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr("rich.console.WINDOWS", False)

    assert demo.main(["--delay", "0"]) == 0

    text = ANSI.sub("", screen.getvalue())
    assert "\N{BOX DRAWINGS LIGHT ARC DOWN AND RIGHT}" in text
    assert "100%" in text


# <template-only feature="logging">
def test_shows_every_log_format(capsys: pytest.CaptureFixture[str]) -> None:
    text = _run(capsys)

    assert re.search(r"\d\d:\d\d:\d\d \| INFO     \| ", text)  # short
    assert re.search(r"T\d\d:\d\d:\d\d\.\d{3}\S* \| INFO     \| ", text)  # full
    assert '"level": "INFO"' in text  # json
    assert "\nWARNING: " in text  # message
    assert "problem(s) logged during this run:" in text  # end of run
    assert "Traceback (most recent call last):" in text


def test_leaves_no_handlers_behind(capsys: pytest.CaptureFixture[str]) -> None:
    before = list(logging.getLogger().handlers)

    _run(capsys)

    assert logging.getLogger().handlers == before


# </template-only>
