"""Tests for the copied repo templates that other tests start from."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests import _repo_templates
from tests._repo_templates import copy_repos


@pytest.fixture
def isolated_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep git away from this machine's config and ``GIT_*`` variables."""
    for name in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(name)
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n\tname = Tester\n\temail = tester@example.invalid\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def git(cwd: Path, *args: str) -> str:
    """Run git in ``cwd`` and return its output, failing the test if git fails."""
    result = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        ["git", *args],  # noqa: S607  (PATH lookup is deliberate)
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


@pytest.mark.integration
@pytest.mark.usefixtures("isolated_git")
def test_a_copy_uses_its_own_remote_and_worktree(tmp_path: Path) -> None:
    builds: list[Path] = []

    def build(root: Path) -> None:
        builds.append(root)
        git(root, "init", "-q", "--bare", "-b", "develop", str(root / "origin.git"))
        git(root, "clone", "-q", str(root / "origin.git"), str(root / "repo"))
        git(root / "repo", "commit", "-q", "--allow-empty", "-m", "chore: init")
        git(root / "repo", "worktree", "add", "-q", "-b", "side", str(root / "tree"))

    first, second = tmp_path / "first", tmp_path / "second"
    for dest in (first, second):
        dest.mkdir()
        copy_repos(dest, "moved", build)

    assert len(builds) == 1
    git(second / "repo", "push", "-q", "origin", "side")
    assert git(second / "origin.git", "log", "-1", "--format=%s", "side") == "chore: init"
    assert git(first / "origin.git", "for-each-ref") == ""
    assert git(builds[0] / "origin.git", "for-each-ref") == ""
    git(second / "tree", "commit", "-q", "--allow-empty", "-m", "feat: side")
    assert git(second / "repo", "log", "-1", "--format=%s", "side") == "feat: side"
    assert git(first / "repo", "log", "-1", "--format=%s", "side") == "chore: init"


@pytest.mark.unit
def test_xdist_workers_share_one_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[Path] = []

    def build(root: Path) -> None:
        builds.append(root)
        (root / "file").write_text("x", encoding="utf-8")

    for worker in ("gw0", "gw1"):
        dest = tmp_path / f"popen-{worker}" / "dest"
        dest.mkdir(parents=True)
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        copy_repos(dest, "shared", build)
        assert (dest / "file").read_text(encoding="utf-8") == "x"

    assert len(builds) == 1


@pytest.mark.unit
def test_a_lock_that_is_never_released_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setattr(_repo_templates, "_WAIT_SECONDS", 0.0)
    (tmp_path / "template-stuck.lock").touch()

    with pytest.raises(TimeoutError, match=r"template-stuck\.lock"):
        copy_repos(dest, "stuck", lambda root: None)


@pytest.mark.unit
def test_a_failed_build_is_not_copied(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()

    def fail(root: Path) -> None:
        (root / "half").write_text("x", encoding="utf-8")
        raise RuntimeError("build failed")

    for _ in range(2):
        with pytest.raises(RuntimeError, match="build failed"):
            copy_repos(dest, "failing", fail)
    assert list(dest.iterdir()) == []
