"""Save the timings of every pytest run under .local/pytest-timing/.

pytest-timing measures the tests and writes one JSON file per run. Its settings
hold a single output path, so each run would replace the last one. The hooks
here choose a new path for each run, and add a row to a history file.

    .local/pytest-timing/
        history.csv                         one row per run, oldest first
        all/2026-12-23T154512_0fa8def.json  a run of the whole suite
        all/latest.html                     chart of the newest run in this folder
        not-live/                           runs with -m "not live"
        partial/                            runs of named files or tests

Compare two runs, test by test:

    uv run pytest-timing compare <before.json> <after.json>

tests/conftest.py imports the two hooks, which is what makes pytest call them.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

import pytest

RESULTS_DIR = Path(".local") / "pytest-timing"
HISTORY_COLUMNS = (
    "started",
    "commit",
    "uncommitted_changes",
    "folder",
    "finished",
    "tests",
    "failures",
    "wall_seconds",
    "cpu_seconds",
    "slowest_seconds",
    "slowest_test",
    "arguments",
    "file",
)
_FAILURES = ("failed", "error")


class _Recording(NamedTuple):
    """Where one run is saved, and what is known about it before it starts."""

    json_path: Path
    history_path: Path
    details: dict[str, str]


_RECORDING = pytest.StashKey[_Recording]()


def run_folder(markexpr: str, *, whole_suite: bool) -> str:
    """Name the folder for a run, so that each folder holds comparable runs.

    Args:
        markexpr: The run's ``-m`` expression, or an empty string.
        whole_suite: Whether nothing but ``-m`` narrows down the tests.

    Returns:
        ``partial``, ``all``, or the expression with a hyphen between its words.
    """
    if not whole_suite:
        return "partial"
    return re.sub(r"[^A-Za-z0-9_]+", "-", markexpr).strip("-") or "all"


def measurements(doc: dict[str, Any]) -> dict[str, str | int | float]:
    """Read the history columns that come from a saved run.

    Args:
        doc: The parsed JSON that pytest-timing wrote.

    Returns:
        Values by column name. ``cpu_seconds`` adds up every test's CPU time,
        child processes included. It is blank when no test was measured, and on
        Windows, where pytest-timing leaves the child processes out.
    """
    tests = doc["tests"]
    cpu = [t["cpu"] for t in tests if t.get("cpu")]
    cpu_is_complete = bool(cpu) and all(c["coverage"] == "tree" for c in cpu)
    slowest = max(tests, key=lambda t: t["stop"] - t["start"], default=None)
    return {
        "finished": "yes" if doc["run"]["complete"] else "no",
        "tests": len(tests),
        "failures": sum(t["outcome"] in _FAILURES for t in tests),
        "wall_seconds": round(doc["summary"]["wall"], 2),
        "cpu_seconds": round(sum(c["work"] for c in cpu), 2) if cpu_is_complete else "",
        "slowest_seconds": round(slowest["stop"] - slowest["start"], 2) if slowest else 0,
        "slowest_test": slowest["nodeid"] if slowest else "",
    }


def _git(root: Path, *args: str) -> str | None:
    """Return a git command's output, or None when git cannot answer."""
    git = shutil.which("git")
    if git is None:
        return None
    result = subprocess.run(  # noqa: S603  (git path from shutil.which, fixed arguments)
        [git, *args], cwd=root, capture_output=True, encoding="utf-8", check=False
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _runs_whole_suite(config: pytest.Config) -> bool:
    """Return whether nothing but ``-m`` narrows down which tests run."""
    narrowing = ("keyword", "deselect", "ignore", "ignore_glob", "lf")
    return config.args_source is pytest.Config.ArgsSource.TESTPATHS and not any(
        config.getoption(name, None) for name in narrowing
    )


def _is_recorded(config: pytest.Config) -> bool:
    """Return whether the run this process belongs to should be saved."""
    return (
        config.pluginmanager.hasplugin("timing")  # not turned off with -p no:timing
        and "PYTEST_CURRENT_TEST" not in os.environ  # not started by a test
        and not config.getoption("collectonly")
        and not config.getoption("timing_json_file")
    )


@pytest.hookimpl(tryfirst=True)  # before pytest-timing reads its output paths
def pytest_configure(config: pytest.Config) -> None:
    """Choose where pytest-timing writes this run."""
    if not _is_recorded(config):
        return
    if hasattr(config, "workerinput"):
        # An xdist worker reads the original command line, not the options set
        # below in the main process. It must be told to measure its tests. The
        # main process saves the results.
        config.option.timing = True
        return
    root = config.rootpath
    folder = run_folder(config.getoption("markexpr"), whole_suite=_runs_whole_suite(config))
    started = datetime.now().astimezone()
    commit = _git(root, "rev-parse", "--short", "HEAD") or "no-commit"
    results = root / RESULTS_DIR
    json_path = results / folder / f"{started:%Y-%m-%dT%H%M%S}_{commit}.json"
    config.option.timing_json_file = str(json_path)
    config.option.timing_html_file = str(results / folder / "latest.html")
    config.stash[_RECORDING] = _Recording(
        json_path=json_path,
        history_path=results / "history.csv",
        details={
            "started": started.isoformat(timespec="seconds"),
            "commit": commit,
            "uncommitted_changes": "yes" if _git(root, "status", "--porcelain") else "no",
            "folder": folder,
            "arguments": shlex.join(config.invocation_params.args),
            "file": json_path.name,
        },
    )


def pytest_unconfigure(config: pytest.Config) -> None:
    """Add this run to the history, once pytest-timing has written its JSON."""
    recording = config.stash.get(_RECORDING, None)
    if recording is None or not recording.json_path.is_file():
        return
    doc = json.loads(recording.json_path.read_text(encoding="utf-8"))
    is_new = not recording.history_path.exists()
    with recording.history_path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, HISTORY_COLUMNS, lineterminator="\n")
        if is_new:
            writer.writeheader()
        writer.writerow(recording.details | measurements(doc))
