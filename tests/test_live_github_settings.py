"""Live: scripts/github_settings.py against this repository on GitHub. It only reads.

Run with:  uv run pytest -m live tests/test_live_github_settings.py -s --no-cov

Every gh command goes through a guard that runs GET requests and GraphQL queries, and records
every other command without running it. So the settings run makes each lookup on the real host and
changes nothing. GitHub's checks of a write, such as of a ruleset's contents, are not tested.

The test skips when the checkout has no GitHub origin, or when the gh login cannot administer
the repository. It passes wherever the script finishes, warnings included.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = [pytest.mark.live, pytest.mark.integration]

ROOT = Path(__file__).resolve().parent.parent


def _load_script() -> ModuleType:
    """Load scripts/github_settings.py as a module of its own, apart from the offline tests'.

    Returns:
        The loaded module.
    """
    name = "github_settings_live"
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "github_settings.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gs = _load_script()


def _reads_only(args: tuple[str, ...], stdin: str | None) -> bool:
    """Whether a gh command changes nothing.

    Args:
        args: Arguments after ``gh``.
        stdin: Text sent on standard input.

    Returns:
        True for a GET request and for a GraphQL query without a mutation.
    """
    if args[0] != "api":
        return False
    method, path = args[args.index("-X") + 1], args[args.index("-X") + 2]
    if method == "GET":
        return True
    return path == "graphql" and "mutation" not in json.loads(stdin or "{}").get(
        "query", "mutation"
    )


@pytest.fixture
def writes() -> list[tuple[str, ...]]:
    """The gh commands the guard did not run."""
    return []


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch, writes: list[tuple[str, ...]]) -> Any:
    """A ``Gh`` for the origin's host that can only read."""
    try:
        host, _ = gs.resolve_repo(ROOT)
        client = gs.find_gh(host)
    except gs.SettingsError as err:
        pytest.skip(str(err))
    real_run = client.run

    def read_only(*args: str, stdin: str | None = None) -> str:
        """Run a command that reads; record any other and reply with nothing."""
        if _reads_only(args, stdin):
            return str(real_run(*args, stdin=stdin))
        writes.append(args)
        return ""

    monkeypatch.setattr(client, "run", read_only)
    return client


@pytest.fixture
def repo(gh: Any) -> Any:
    """The origin repository, as the script reads it."""
    _, name = gs.resolve_repo(ROOT)
    try:
        return gs.read_repo(gh, name)
    except gs.SettingsError as err:
        pytest.skip(str(err))


@pytest.fixture
def _unattended(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Answer each y/n prompt with 'y', and leave no terminal to register an App in."""
    monkeypatch.setattr("sys.stdin", io.StringIO())
    gs.set_assume_yes(True)
    gs._applied.clear()
    yield
    gs.set_assume_yes(False)
    gs._applied.clear()


@pytest.mark.usefixtures("_unattended")
def test_a_settings_run_finishes(gh: Any, repo: Any, writes: list[tuple[str, ...]]) -> None:
    warnings, _ = gs.apply_settings(gh, repo, gs.read_features(ROOT))

    for command in writes:
        print("not run: gh", *command)
    for warning in warnings:
        gs.warn(warning)
