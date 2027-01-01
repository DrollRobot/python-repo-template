"""Integration tests for .github/workflows/release-branch.yml against real git.

Each test builds a bare repository standing in for GitHub and a clone of it, then
runs the workflow's command in the clone the way the runner does: checked out at
the release tag, with GITHUB_REF_NAME naming that tag.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import NamedTuple

import pytest

GIT = shutil.which("git") or ""

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(not GIT, reason="git is not installed"),
]

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release-branch.yml"


class Repos(NamedTuple):
    """The throwaway repositories, and the environment git runs in."""

    work: Path
    origin: Path
    env: dict[str, str]


def _git(repos: Repos, cwd: Path, *args: str) -> str:
    """Run git, failing the test if it fails.

    Args:
        repos: The repositories, for the isolated environment.
        cwd: The repository to run in.
        *args: git arguments.

    Returns:
        git's stdout, stripped.
    """
    result = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [GIT, *args], cwd=cwd, env=repos.env, check=True, capture_output=True, encoding="utf-8"
    )
    return result.stdout.strip()


def _workflow_command() -> str:
    """Read the script of the workflow's ``run: |`` block, its last key.

    Returns:
        The shell script.
    """
    _, found, block = WORKFLOW.read_text(encoding="utf-8").partition("run: |\n")
    assert found
    return textwrap.dedent(block)


def _release(repos: Repos, tag: str) -> subprocess.CompletedProcess[str]:
    """Check out ``tag`` and run the workflow's command for it.

    The command runs through a git alias, so that it gets git's own ``sh`` on
    every OS.

    Args:
        repos: The repositories.
        tag: The release tag that was pushed.

    Returns:
        The finished process, with its output captured.
    """
    _git(repos, repos.work, "checkout", "--quiet", tag)
    return subprocess.run(  # noqa: S603  (fixed argv list; the command is the repo's own)
        [GIT, "-c", f"alias.workflow=!{_workflow_command()}", "workflow"],
        cwd=repos.work,
        env={**repos.env, "GITHUB_REF_NAME": tag},
        capture_output=True,
        encoding="utf-8",
    )


def _commit(repos: Repos, tag: str) -> str:
    """Commit on the current branch and tag the commit.

    Args:
        repos: The repositories.
        tag: The tag to create.

    Returns:
        The commit's hash.
    """
    _git(repos, repos.work, "commit", "--quiet", "--allow-empty", "-m", tag)
    _git(repos, repos.work, "tag", "-a", tag, "-m", tag)
    return _git(repos, repos.work, "rev-parse", "HEAD")


def _branch(repos: Repos, name: str) -> str:
    """Return the commit a branch of origin points at.

    Args:
        repos: The repositories.
        name: The branch name.

    Returns:
        The commit's hash.
    """
    return _git(repos, repos.origin, "rev-parse", f"refs/heads/{name}")


@pytest.fixture
def repos(tmp_path: Path) -> Repos:
    """Build an empty origin and a clone of it, cut off from the host's git config.

    Args:
        tmp_path: The test's temporary directory.

    Returns:
        The repositories.
    """
    empty_config = tmp_path / "gitconfig"
    empty_config.touch()
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(empty_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    made = Repos(tmp_path / "work", tmp_path / "origin.git", env)
    _git(made, tmp_path, "init", "--quiet", "--bare", str(made.origin))
    _git(made, tmp_path, "clone", "--quiet", str(made.origin), str(made.work))
    return made


def test_a_release_creates_its_major_branch_and_later_releases_move_it(repos: Repos) -> None:
    first = _commit(repos, "v4.1.0")
    second = _commit(repos, "v4.2.0")

    assert _release(repos, "v4.1.0").returncode == 0
    assert _branch(repos, "v4") == first
    assert _release(repos, "v4.2.0").returncode == 0
    assert _branch(repos, "v4") == second


def test_a_new_major_release_leaves_the_older_branch_alone(repos: Repos) -> None:
    old = _commit(repos, "v4.2.0")
    new = _commit(repos, "v5.0.0")

    assert _release(repos, "v4.2.0").returncode == 0
    assert _release(repos, "v5.0.0").returncode == 0
    assert (_branch(repos, "v4"), _branch(repos, "v5")) == (old, new)


def test_below_1_0_each_minor_version_has_its_own_branch(repos: Repos) -> None:
    first = _commit(repos, "v0.2.9")
    patch = _commit(repos, "v0.2.10")
    minor = _commit(repos, "v0.3.0")

    assert _release(repos, "v0.2.9").returncode == 0
    assert _branch(repos, "v0.2") == first
    assert _release(repos, "v0.2.10").returncode == 0
    assert _release(repos, "v0.3.0").returncode == 0
    assert (_branch(repos, "v0.2"), _branch(repos, "v0.3")) == (patch, minor)


def test_a_release_on_an_older_line_does_not_move_the_branch_backward(repos: Repos) -> None:
    _commit(repos, "v4.1.0")
    newest = _commit(repos, "v4.2.0")
    _git(repos, repos.work, "checkout", "--quiet", "-b", "fix", "v4.1.0")
    _commit(repos, "v4.1.1")
    assert _release(repos, "v4.2.0").returncode == 0

    assert _release(repos, "v4.1.1").returncode != 0
    assert _branch(repos, "v4") == newest
