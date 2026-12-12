"""Tests for the prepare step of scripts/security_release.py.

Each test builds a throwaway git repo with ``main`` and a worktree for the pull
request head. ``uv audit`` is replaced by a fake that reads the lockfile, so
nothing here uses the network. Tests that run ``uv export`` use the real ``uv``,
which reads a hand-written lockfile without resolving anything.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "security_release.py"
GIT = shutil.which("git") or "git"

_TEST_GIT_ENV = {
    "GIT_AUTHOR_NAME": "security-release-test",
    "GIT_AUTHOR_EMAIL": "security-release-test@example.invalid",
    "GIT_COMMITTER_NAME": "security-release-test",
    "GIT_COMMITTER_EMAIL": "security-release-test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}
_GIT_HOOK_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_PREFIX",
)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("security_release", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sr = _load_script()

PYPROJECT = """\
[project]
name = "proj"
version = "1.2.3"

requires-python = ">=3.11"

dependencies = ["foo>=1"]

[dependency-groups]
dev = ["devtool>=1"]
"""

_HASH = "0" * 64


def _lock(foo: str = "1.0.0", devtool: str = "1.0.0", version: str = "1.2.3") -> str:
    return f"""\
version = 1
revision = 3
requires-python = ">=3.11"

[[package]]
name = "devtool"
version = "{devtool}"
source = {{ registry = "https://pypi.org/simple" }}
sdist = {{ url = "https://example.invalid/devtool.tar.gz", hash = "sha256:{_HASH}", size = 1 }}

[[package]]
name = "foo"
version = "{foo}"
source = {{ registry = "https://pypi.org/simple" }}
sdist = {{ url = "https://example.invalid/foo.tar.gz", hash = "sha256:{_HASH}", size = 1 }}

[[package]]
name = "proj"
version = "{version}"
source = {{ virtual = "." }}
dependencies = [
    {{ name = "foo" }},
]

[package.dev-dependencies]
dev = [
    {{ name = "devtool" }},
]

[package.metadata]
requires-dist = [{{ name = "foo", specifier = ">=1" }}]

[package.metadata.requires-dev]
dev = [{{ name = "devtool", specifier = ">=1" }}]
"""


CHANGELOG = """\
# Changelog

## [Unreleased]

## [1.2.3] - 2026-11-01 - Older

- Something.

[Unreleased]: https://github.com/o/r/compare/v1.2.3...HEAD
[1.2.3]: https://github.com/o/r/releases/tag/v1.2.3
"""


@pytest.fixture(autouse=True)
def _isolated_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    for key, value in _TEST_GIT_ENV.items():
        monkeypatch.setenv(key, value)
    for key in _GIT_HOOK_VARS:
        monkeypatch.delenv(key, raising=False)
    gitconfig = tmp_path_factory.mktemp("home") / "gitconfig"
    gitconfig.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))


def sh(cwd: Path, *args: str) -> str:
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return proc.stdout


def commit(cwd: Path, message: str, **files: str) -> str:
    """Write files (keyword names use ``_`` for ``.``) and commit; return the new sha."""
    for name, text in files.items():
        (cwd / name.replace("_", ".")).write_text(text, encoding="utf-8", newline="\n")
    sh(cwd, "add", "-A")
    sh(cwd, "commit", "-q", "-m", message)
    return sh(cwd, "rev-parse", "HEAD").strip()


def fake_audit(project_dir: Path) -> str:
    """Report one vulnerability in foo 1.0.0, read from the lockfile."""
    lock = (project_dir / "uv.lock").read_text(encoding="utf-8")
    found = []
    if 'name = "foo"\nversion = "1.0.0"' in lock:
        found.append(
            {
                "dependency": {"name": "foo", "version": "1.0.0"},
                "id": "GHSA-aaaa-bbbb-cccc",
                "display_id": "GHSA-aaaa-bbbb-cccc",
                "summary": "bad thing",
            }
        )
    return json.dumps({"schema": {"version": "preview"}, "vulnerabilities": found})


class Repo:
    """A repo with ``main`` and a worktree holding the pull request head."""

    def __init__(self, root: Path, *, tag: bool = True) -> None:
        self.main = root / "main"
        self.pr = root / "pr"
        self.out = root / "out"
        self.main.mkdir()
        sh(self.main, "init", "-q", "-b", "main")
        commit(
            self.main,
            "first",
            pyproject_toml=PYPROJECT,
            uv_lock=_lock(),
            CHANGELOG_md=CHANGELOG,
        )
        if tag:
            sh(self.main, "tag", "-a", "-m", "v1.2.3", "v1.2.3")
        sh(self.main, "worktree", "add", "-q", "-b", "dependabot/uv/foo-2", str(self.pr), "main")

    def update_head(self, *, foo: str = "2.0.1", devtool: str = "1.0.0", req: str = "") -> str:
        """Commit a Dependabot-like update on the head; return its sha."""
        files = {"uv_lock": _lock(foo=foo, devtool=devtool)}
        if req:
            files["pyproject_toml"] = PYPROJECT.replace("foo>=1", req)
        return commit(self.pr, "bump", **files)

    def merge_main(self) -> str:
        """Merge ``main`` into the head; return the head's sha."""
        sh(self.pr, "merge", "-q", "--no-edit", "main")
        return sh(self.pr, "rev-parse", "HEAD").strip()

    def head(self) -> str:
        return sh(self.pr, "rev-parse", "HEAD").strip()

    def main_sha(self) -> str:
        return sh(self.main, "rev-parse", "HEAD").strip()

    def release_on_main(self, version: str) -> None:
        """Make a release commit and tag on ``main``."""
        commit(
            self.main,
            f"Release v{version}",
            pyproject_toml=PYPROJECT.replace("1.2.3", version),
            uv_lock=_lock(version=version),
        )
        sh(self.main, "tag", "-a", "-m", f"v{version}", f"v{version}")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def run(
    repo: Repo,
    *,
    main_clean: bool = True,
    autorelease: bool = True,
    container: bool = False,
    today: date = date(2026, 12, 12),
    audit: Callable[[Path], str] = fake_audit,
    main_sha: str = "",
    head_sha: str = "",
) -> Any:
    return sr.prepare(
        repo.main,
        repo.pr,
        repo.out,
        pr=7,
        head_sha=head_sha or repo.head(),
        main_sha=main_sha or repo.main_sha(),
        head_ref="dependabot/uv/foo-2",
        main_clean=main_clean,
        autorelease=autorelease,
        container=container,
        repo="o/r",
        today=today,
        run_audit=audit,
    )


@pytest.mark.integration
def test_prepare_after_main_moved_asks_to_merge_main(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    commit(repo.main, "manual change", README_md="hi\n")
    plan = run(repo)
    assert plan.action == "merge_main"
    assert plan.release is False
    assert (repo.out / "plan.json").is_file()


@pytest.mark.integration
def test_prepare_after_merging_main_uses_the_next_version(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    repo.release_on_main("1.2.4")
    repo.merge_main()
    plan = run(repo)
    assert plan.action == "commit_release"
    assert plan.version == "1.2.5"
    assert 'version = "1.2.5"' in (repo.out / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.integration
def test_prepare_without_autorelease_merges_without_a_release(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    plan = run(repo, autorelease=False)
    assert plan.action == "merge"
    assert plan.release is False
    assert plan.version is None


@pytest.mark.integration
def test_prepare_library_releases_when_a_requirement_changes(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    plan = run(repo)
    assert plan.release is True
    assert plan.action == "commit_release"
    assert plan.version == "1.2.4"


@pytest.mark.integration
def test_prepare_library_no_release_for_a_lock_only_change(repo: Repo) -> None:
    repo.update_head()
    plan = run(repo)
    assert plan.release is False
    assert plan.action == "merge"


@pytest.mark.integration
def test_prepare_container_releases_when_an_image_package_changes(repo: Repo) -> None:
    repo.update_head()
    plan = run(repo, container=True)
    assert plan.release is True
    assert plan.action == "commit_release"


@pytest.mark.integration
def test_prepare_container_no_release_for_a_dev_only_change(repo: Repo) -> None:
    repo.update_head(foo="1.0.0", devtool="2.0.0")
    plan = run(repo, container=True)
    assert plan.release is False
    assert plan.action == "merge"


@pytest.mark.integration
def test_prepare_writes_the_desired_files(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    run(repo)
    pyproject = (repo.out / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "1.2.4"' in pyproject
    assert 'dependencies = ["foo>=2"]' in pyproject
    lock = sr.lock_versions((repo.out / "uv.lock").read_text(encoding="utf-8"))
    assert lock["proj"] == "1.2.4"
    assert lock["foo"] == "2.0.1"
    changelog = (repo.out / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [1.2.4] - 2026-12-12 - Security updates" in changelog
    assert "- foo 2.0.1: fixes GHSA-aaaa-bbbb-cccc (bad thing)." in changelog
    assert "- Requires foo>=2 (was foo>=1)." in changelog
    assert "[Unreleased]: https://github.com/o/r/compare/v1.2.4...HEAD" in changelog
    plan = json.loads((repo.out / "plan.json").read_text(encoding="utf-8"))
    assert plan["action"] == "commit_release"
    assert plan["head_sha"] == repo.head()


@pytest.mark.integration
def test_prepare_merge_once_the_release_commit_is_in(repo: Repo, tmp_path: Path) -> None:
    repo.update_head(req="foo>=2")
    first = run(repo)
    assert first.action == "commit_release"
    files = {
        name.replace(".", "_"): (repo.out / name).read_text(encoding="utf-8")
        for name in sr.RELEASE_FILES
    }
    commit(repo.pr, "Release v1.2.4 (#7)", **files)
    again = run(repo, today=date(2026, 12, 13))
    assert again.action == "merge"
    assert again.release is True
    assert again.version == "1.2.4"


@pytest.mark.integration
def test_prepare_waits_when_main_is_not_clean(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    plan = run(repo, main_clean=False)
    assert plan.action == "wait"
    assert "by hand" in plan.reason
    assert "\n" not in plan.reason


@pytest.mark.integration
def test_prepare_waits_without_a_tag(tmp_path: Path) -> None:
    repo = Repo(tmp_path, tag=False)
    repo.update_head(req="foo>=2")
    plan = run(repo)
    assert plan.action == "wait"
    assert "no release tag" in plan.reason


@pytest.mark.integration
def test_prepare_waits_when_main_version_is_not_the_last_tag(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    commit(repo.main, "bump by hand", pyproject_toml=PYPROJECT.replace("1.2.3", "1.2.9"))
    repo.merge_main()
    plan = run(repo)
    assert plan.action == "wait"
    assert "1.2.9" in plan.reason


@pytest.mark.integration
def test_prepare_fails_naming_a_fixed_package_with_no_new_version(repo: Repo) -> None:
    repo.update_head(req="foo>=2")

    def audit(project_dir: Path) -> str:
        if project_dir == repo.pr:
            return json.dumps({"schema": {"version": "preview"}, "vulnerabilities": []})
        return json.dumps(
            {
                "schema": {"version": "preview"},
                "vulnerabilities": [
                    {
                        "dependency": {"name": "Zed_Pkg", "version": "1"},
                        "id": "GHSA-zzzz",
                        "summary": "s",
                    }
                ],
            }
        )

    with pytest.raises(ValueError, match="Zed_Pkg"):
        run(repo, audit=audit)


@pytest.mark.integration
def test_prepare_command_writes_the_plan_and_outputs(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo.update_head(req="foo>=2")
    github_output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    monkeypatch.setattr(sr, "uv_audit", fake_audit)
    code = sr.main(
        [
            "prepare",
            "--main-dir", str(repo.main),
            "--pr-dir", str(repo.pr),
            "--out-dir", str(repo.out),
            "--pr", "7",
            "--head-sha", repo.head(),
            "--main-sha", repo.main_sha(),
            "--head-ref", "dependabot/uv/foo-2",
            "--main-clean", "true",
            "--autorelease", "true",
            "--container", "false",
            "--repo", "o/r",
        ]
    )  # fmt: skip
    assert code == 0
    lines = github_output.read_text(encoding="utf-8").splitlines()
    assert "action=commit_release" in lines
    assert "release=true" in lines
    plan = sr.Plan.from_json((repo.out / "plan.json").read_text(encoding="utf-8"))
    assert plan.version == "1.2.4"


SHA = "a" * 40


def _plan(**changes: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "pr": 7,
        "head_sha": SHA,
        "main_sha": "b" * 40,
        "head_ref": "dependabot/uv/foo-2",
        "action": "commit_release",
        "release": True,
        "version": "1.2.4",
        "reason": "ok",
    }
    fields.update(changes)
    return fields


@pytest.mark.unit
def test_plan_round_trips_through_json() -> None:
    plan = sr.Plan(**_plan())
    assert sr.Plan.from_json(plan.to_json()) == plan


@pytest.mark.unit
@pytest.mark.parametrize(
    "changes",
    [
        {"action": "explode"},
        {"version": "1.2"},
        {"version": "v1.2.3"},
        {"version": None},
        {"head_sha": "abc"},
        {"head_sha": "g" * 40},
        {"pr": 0},
        {"pr": "7"},
        {"pr": True},
        {"head_ref": "a b"},
        {"head_ref": "a/../b"},
        {"head_ref": ""},
        {"head_ref": "-x"},
        {"head_ref": "a:b"},
        {"head_ref": "a\nb"},
        {"head_ref": "a\x00b"},
        {"version": "\N{ARABIC-INDIC DIGIT ONE}.2.3"},
        {"main_sha": "abc"},
        {"main_sha": "B" * 40},
        {"main_sha": None},
        {"release": False},
        {"action": "merge", "release": False},
        {"action": "wait"},
        {"action": "merge_main"},
        {"action": "commit_release", "release": False, "version": None},
    ],
)
def test_plan_from_json_rejects_bad_fields(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"Bad|Unknown|needs a version"):
        sr.Plan.from_json(json.dumps(_plan(**changes)))


@pytest.mark.unit
def test_plan_from_json_allows_no_version_without_a_release() -> None:
    plan = sr.Plan.from_json(json.dumps(_plan(action="merge", release=False, version=None)))
    assert plan.version is None


@pytest.mark.unit
def test_plan_from_json_rejects_bad_json_shape() -> None:
    with pytest.raises(ValueError, match="JSON object"):
        sr.Plan.from_json("[1, 2]")


@pytest.mark.unit
def test_changed_requirements_pairs_by_normalized_name() -> None:
    old = """\
[project]
dependencies = ["Foo_Bar>=1", "same>=1", "gone>=1"]
[project.optional-dependencies]
x = ["extra-one>=1"]
"""
    new = """\
[project]
dependencies = ["foo-bar>=2", "same>=1", "fresh>=3"]
[project.optional-dependencies]
x = ["extra-one>=1"]
y = ["added>=1"]
"""
    assert sr.changed_requirements(old, new) == [
        ("", "Foo_Bar>=1", "foo-bar>=2"),
        ("", "", "fresh>=3"),
        ("", "gone>=1", ""),
        ("extra:y", "", "added>=1"),
    ]


@pytest.mark.integration
def test_prepare_records_both_commits_in_the_plan(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    plan = run(repo)
    assert plan.main_sha == repo.main_sha()
    assert plan.head_sha == repo.head()
    saved = sr.Plan.from_json((repo.out / "plan.json").read_text(encoding="utf-8"))
    assert saved == plan


@pytest.mark.integration
def test_prepare_refuses_when_main_is_not_at_the_selected_commit(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    with pytest.raises(ValueError, match="main checkout"):
        run(repo, main_sha="c" * 40)


@pytest.mark.integration
def test_prepare_refuses_when_the_checkout_is_not_at_the_head_sha(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    with pytest.raises(ValueError, match="pull request checkout"):
        run(repo, head_sha="c" * 40)


@pytest.mark.integration
@pytest.mark.parametrize("autorelease", [True, False])
def test_prepare_waits_when_the_head_carries_a_version_bump_without_a_release(
    repo: Repo, autorelease: bool
) -> None:
    repo.update_head()
    commit(repo.pr, "stray bump", pyproject_toml=PYPROJECT.replace("1.2.3", "1.2.4"))
    plan = run(repo, autorelease=autorelease)
    assert plan.action == "wait"
    assert "version bump" in plan.reason
    assert plan.release is False


@pytest.mark.integration
def test_last_tag_accepts_only_release_tags(repo: Repo) -> None:
    commit(repo.main, "more", README_md="x\n")
    sh(repo.main, "tag", "-a", "-m", "p", "v2-preview")
    assert sr._last_tag(repo.main, "HEAD") == "v1.2.3"
    commit(repo.main, "more again", README_md="y\n")
    sh(repo.main, "tag", "-a", "-m", "rc", "v1.2.4-rc1")
    assert sr._last_tag(repo.main, "HEAD") is None


@pytest.mark.integration
def test_prepare_lists_a_removed_package_as_removed(repo: Repo) -> None:
    lock = _lock()
    blocks = lock.split("[[package]]\n")
    without_foo = blocks[0] + "".join(
        "[[package]]\n" + b for b in blocks[1:] if not b.startswith('name = "foo"\n')
    )
    commit(
        repo.pr,
        "drop foo",
        uv_lock=without_foo,
        pyproject_toml=PYPROJECT.replace('"foo>=1"', '"bar>=1"'),
    )
    run(repo)
    changelog = (repo.out / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "- foo removed: fixes GHSA-aaaa-bbbb-cccc (bad thing)." in changelog


@pytest.mark.integration
def test_prepare_clears_files_left_in_the_out_dir(repo: Repo) -> None:
    repo.update_head(req="foo>=2")
    assert run(repo).action == "commit_release"
    repo.update_head(foo="2.0.1", req="foo>=1")
    plan = run(repo)
    assert plan.action == "merge"
    assert not (repo.out / "uv.lock").exists()
    assert not (repo.out / "CHANGELOG.md").exists()
    assert (repo.out / "plan.json").is_file()


@pytest.mark.integration
def test_prepare_container_merges_once_the_release_commit_is_in(repo: Repo) -> None:
    repo.update_head()
    assert run(repo, container=True).action == "commit_release"
    files = {
        name.replace(".", "_"): (repo.out / name).read_text(encoding="utf-8")
        for name in sr.RELEASE_FILES
    }
    commit(repo.pr, "Release v1.2.4 (#7)", **files)
    again = run(repo, container=True, today=date(2026, 12, 14))
    assert again.action == "merge"
    assert again.release is True
    assert again.version == "1.2.4"


@pytest.mark.integration
def test_prepare_raises_when_the_ancestor_check_fails(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.update_head(req="foo>=2")
    real = sr._git

    def fake(git_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        if "merge-base" in args:
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal")
        done: subprocess.CompletedProcess[str] = real(git_dir, *args, check=check)
        return done

    monkeypatch.setattr(sr, "_git", fake)
    with pytest.raises(subprocess.CalledProcessError):
        run(repo)


@pytest.mark.unit
@pytest.mark.parametrize("code", [0, 1])
def test_uv_audit_treats_exit_0_and_1_as_normal(
    code: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str, ...]] = []

    def fake(project_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        return subprocess.CompletedProcess(args, code, "{}", "")

    monkeypatch.setattr(sr, "_run_uv", fake)
    assert sr.uv_audit(tmp_path) == "{}"
    assert "--frozen" in seen[0]
    assert "--no-build" in seen[0]


@pytest.mark.unit
def test_uv_audit_raises_on_another_exit_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake(project_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 2, "", "boom")

    monkeypatch.setattr(sr, "_run_uv", fake)
    with pytest.raises(RuntimeError, match="boom"):
        sr.uv_audit(tmp_path)


@pytest.mark.unit
def test_image_export_does_not_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[tuple[str, ...]] = []

    def fake(project_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(sr, "_run_uv", fake)
    sr._image_packages(tmp_path)
    assert "--no-build" in seen[0]
