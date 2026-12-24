"""Tests for tests/timing_recorder.py, which saves every run's timings."""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests import timing_recorder as recorder

ROOT = Path(__file__).resolve().parent.parent

SAMPLE_CONFTEST = "from tests.timing_recorder import pytest_configure, pytest_unconfigure\n"
SAMPLE_INI = "[pytest]\ntestpaths = checks\nmarkers =\n    live: needs a network\n"
SAMPLE_TESTS = """\
import time

import pytest


@pytest.fixture(scope="module")
def shared():
    time.sleep(0.01)


def test_quick(shared):
    pass


def test_slow():
    time.sleep(0.2)


@pytest.mark.live
def test_live():
    assert False
"""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("markexpr", "whole_suite", "folder"),
    [
        ("", True, "all"),
        ("not live", True, "not-live"),
        ("not slow and not live", True, "not-slow-and-not-live"),
        ("(live or slow)", True, "live-or-slow"),
        ("", False, "partial"),
        ("not live", False, "partial"),
    ],
)
def test_run_folder_names_the_kind_of_run(markexpr: str, whole_suite: bool, folder: str) -> None:
    assert recorder.run_folder(markexpr, whole_suite=whole_suite) == folder


@pytest.mark.unit
def test_measurements_total_the_run_and_name_its_slowest_test() -> None:
    doc = {
        "run": {"complete": False},
        "summary": {"wall": 12.3456},
        "tests": [
            {
                "nodeid": "a::one",
                "outcome": "passed",
                "start": 0.0,
                "stop": 2.0,
                "cpu": {"work": 1.25, "coverage": "tree"},
            },
            {
                "nodeid": "a::two",
                "outcome": "failed",
                "start": 2.0,
                "stop": 9.5,
                "cpu": {"work": 0.5, "coverage": "tree"},
            },
            {"nodeid": "a::three", "outcome": "error", "start": 9.5, "stop": 10.0},
        ],
    }
    assert recorder.measurements(doc) == {
        "finished": "no",
        "tests": 3,
        "failures": 2,
        "wall_seconds": 12.35,
        "cpu_seconds": 1.75,
        "slowest_seconds": 7.5,
        "slowest_test": "a::two",
    }


@pytest.mark.unit
def test_measurements_of_a_run_with_no_tests() -> None:
    doc = {"run": {"complete": True}, "summary": {"wall": 0.1}, "tests": []}
    row = recorder.measurements(doc)
    assert (row["tests"], row["slowest_seconds"], row["slowest_test"]) == (0, 0, "")


@pytest.mark.unit
@pytest.mark.parametrize(
    "measured",
    [
        {},
        # On Windows the plugin sees only the test process, not the ones it starts.
        {"cpu": {"work": 0.1, "coverage": "self"}},
    ],
    ids=["not-measured", "without-child-processes"],
)
def test_cpu_time_that_is_missing_or_incomplete_is_left_blank(measured: dict[str, object]) -> None:
    test = {"nodeid": "a::one", "outcome": "passed", "start": 0.0, "stop": 2.0} | measured
    doc = {"run": {"complete": True}, "summary": {"wall": 2.0}, "tests": [test]}
    assert recorder.measurements(doc)["cpu_seconds"] == ""


def _sample_project(tmp_path: Path) -> tuple[Path, dict[str, str], str]:
    """Make a committed sample project that records its runs.

    Returns:
        The project's folder, the environment to run it in, and its short commit.
    """
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    project = tmp_path / "sample"
    (project / "checks").mkdir(parents=True)
    (project / "conftest.py").write_text(SAMPLE_CONFTEST, encoding="utf-8")
    (project / "pytest.ini").write_text(SAMPLE_INI, encoding="utf-8")
    (project / "checks" / "test_sample.py").write_text(SAMPLE_TESTS, encoding="utf-8")
    (project / ".gitignore").write_text(".local\n__pycache__\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTEST_"))}
    env |= {
        "PYTHONPATH": str(ROOT),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "timing-test",
        "GIT_AUTHOR_EMAIL": "timing-test@example.invalid",
        "GIT_COMMITTER_NAME": "timing-test",
        "GIT_COMMITTER_EMAIL": "timing-test@example.invalid",
    }
    commit = ""
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["commit", "-q", "-m", "c"],
        ["rev-parse", "--short", "HEAD"],
    ):
        commit = subprocess.run(  # noqa: S603  (git path from shutil.which, fixed arguments)
            [git, *args], cwd=project, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()
    return project, env, commit


def _run_pytest(project: Path, env: dict[str, str], *args: str) -> None:
    result = subprocess.run(  # noqa: S603  (fixed interpreter and arguments)
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=project,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode in (0, 1), result.stdout + result.stderr


def _history(project: Path) -> list[dict[str, str]]:
    path = project / ".local" / "pytest-timing" / "history.csv"
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.mark.integration
def test_each_run_is_saved_and_added_to_the_history(tmp_path: Path) -> None:
    project, env, commit = _sample_project(tmp_path)
    _run_pytest(project, env, "-n", "2")
    (project / "notes.txt").write_text("not committed", encoding="utf-8")
    _run_pytest(project, env, "-m", "not live")
    _run_pytest(project, env, "checks/test_sample.py::test_quick")

    full, offline, partial = _history(project)
    assert list(full) == list(recorder.HISTORY_COLUMNS)
    assert [r["folder"] for r in (full, offline, partial)] == ["all", "not-live", "partial"]
    assert [r["tests"] for r in (full, offline, partial)] == ["3", "2", "1"]
    assert [r["failures"] for r in (full, offline, partial)] == ["1", "0", "0"]
    assert [r["uncommitted_changes"] for r in (full, offline, partial)] == ["no", "yes", "yes"]
    assert {r["commit"] for r in (full, offline, partial)} == {commit}
    assert {r["finished"] for r in (full, offline, partial)} == {"yes"}
    assert full["slowest_test"] == "checks/test_sample.py::test_slow"
    assert offline["arguments"].endswith("-m 'not live'")

    results = project / ".local" / "pytest-timing"
    for row in (full, offline, partial):
        saved = results / row["folder"] / row["file"]
        assert saved.name.endswith(f"_{commit}.json")
        tests = json.loads(saved.read_text(encoding="utf-8"))["tests"]
        assert len(tests) == int(row["tests"])
        # The first run uses parallel workers, which must measure as well.
        # pytest-timing 0.4.0 cannot read memory use on Windows.
        measured = {"cpu"} if sys.platform == "win32" else {"cpu", "memory"}
        assert all(measured <= t.keys() for t in tests)
        assert (row["cpu_seconds"] == "") == (sys.platform == "win32")
        quick = next(t for t in tests if t["nodeid"].endswith("::test_quick"))
        assert "shared" in json.dumps(quick["fixtures"])
        assert (results / row["folder"] / "latest.html").is_file()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("extra_env", "args"),
    [
        ({"PYTEST_CURRENT_TEST": "outer.py::test (call)"}, ()),  # started by a test
        ({}, ("--collect-only",)),
        ({}, ("-p", "no:timing")),
        ({}, ("--timing-json-file=own.json",)),
    ],
    ids=["nested", "collect-only", "plugin-off", "own-path"],
)
def test_runs_that_are_not_recorded(
    tmp_path: Path, extra_env: dict[str, str], args: tuple[str, ...]
) -> None:
    project, env, _commit = _sample_project(tmp_path)
    _run_pytest(project, env | extra_env, *args)
    assert not (project / ".local").exists()
