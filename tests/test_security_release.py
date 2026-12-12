"""Tests for the release logic in scripts/security_release.py.

The script is loaded from its file, since scripts/ is not a package.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import shutil
import subprocess
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "security_release.py"


def _load_script() -> ModuleType:
    """Load scripts/security_release.py as a module.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("security_release", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sr = _load_script()

OLD_LOCK = """\
version = 1

[[package]]
name = "foo"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "gone"
version = "3.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "proj"
version = "1.2.3"
source = { virtual = "." }
dependencies = [
    { name = "foo" },
]

[package.metadata]
requires-dist = [{ name = "foo", specifier = ">=1" }]
"""

NEW_LOCK = OLD_LOCK.replace('name = "foo"\nversion = "1.0.0"', 'name = "foo"\nversion = "2.0.1"')
NEW_LOCK = NEW_LOCK.replace('name = "gone"\nversion = "3.0"', 'name = "fresh"\nversion = "0.1"')

CHANGELOG = """\
# Changelog

Intro.

## [Unreleased]

## [1.2.3] - 2026-11-01 - Older

### Added

- Something.

## [1.2.2] - 2026-10-01 - Oldest

- Else.

[Unreleased]: https://github.com/o/r/compare/v1.2.3...HEAD
[1.2.3]: https://github.com/o/r/compare/v1.2.2...v1.2.3
[1.2.2]: https://github.com/o/r/releases/tag/v1.2.2
"""

AUDIT_JSON = json.dumps(
    {
        "schema": {"version": "preview"},
        "summary": {"audited_packages": 2, "vulnerabilities": 2, "adverse_statuses": 0},
        "vulnerabilities": [
            {
                "dependency": {"name": "foo", "version": "1.0.0"},
                "id": "GHSA-aaaa-bbbb-cccc",
                "display_id": "GHSA-aaaa-bbbb-cccc",
                "aliases": ["CVE-2026-0001"],
                "summary": "bad thing",
                "fix_versions": ["2.0.1"],
            },
            {
                "dependency": {"name": "bar", "version": "0.1"},
                "id": "PYSEC-2026-1",
                "display_id": "",
                "summary": "worse thing",
            },
        ],
    }
)


@pytest.mark.unit
def test_script_parses_on_python_3_11() -> None:
    ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 11))


@pytest.mark.unit
def test_lock_changes_lists_changed_added_and_removed_but_not_the_project() -> None:
    changes = sr.lock_changes(OLD_LOCK.replace("1.2.3", "1.2.4"), NEW_LOCK, skip="proj")
    assert changes == [
        sr.PackageChange("foo", "1.0.0", "2.0.1"),
        sr.PackageChange("fresh", None, "0.1"),
        sr.PackageChange("gone", "3.0", None),
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("old", "new", "major"),
    [
        ("1.2.3", "1.3.0", False),
        ("1.9", "2.0", True),
        ("0.4.1", "0.4.2", False),
        ("0.4.1", "0.5.0", True),
        ("1.0.0", "1.0.0.post1", False),
    ],
)
def test_is_major(old: str, new: str, major: bool) -> None:
    assert sr.is_major(old, new) is major


@pytest.mark.unit
def test_project_requirements_includes_optional_groups() -> None:
    text = """\
[project]
name = "p"
dependencies = ["foo>=1", "bar"]

[project.optional-dependencies]
x = ["baz>=2"]

[dependency-groups]
dev = ["pytest"]
"""
    assert sr.project_requirements(text) == {
        "": ("foo>=1", "bar"),
        "extra:x": ("baz>=2",),
    }


@pytest.mark.unit
def test_set_project_version_touches_only_that_line() -> None:
    text = '[tool.x]\nversion = "9"\n\n[project]\nname = "p"\nversion = "1.0.0"  # keep\n'
    out = sr.set_project_version(text, "1.0.1")
    assert out == '[tool.x]\nversion = "9"\n\n[project]\nname = "p"\nversion = "1.0.1"  # keep\n'


@pytest.mark.unit
def test_set_project_version_keeps_windows_line_endings() -> None:
    out = sr.set_project_version('[project]\r\nversion = "1.0.0"\r\n', "1.0.1")
    assert out == '[project]\r\nversion = "1.0.1"\r\n'


@pytest.mark.unit
def test_set_project_version_without_a_version_line_raises() -> None:
    with pytest.raises(ValueError, match="version"):
        sr.set_project_version('[project]\nname = "p"\n\n[tool.x]\nversion = "9"\n', "1.0.1")


@pytest.mark.unit
def test_set_lock_version_changes_only_the_project_block() -> None:
    lock = OLD_LOCK.replace('name = "foo"\nversion = "1.0.0"', 'name = "foo"\nversion = "1.2.3"')
    out = sr.set_lock_version(lock, "proj", "1.2.4")
    assert out == lock.replace(
        'name = "proj"\nversion = "1.2.3"', 'name = "proj"\nversion = "1.2.4"'
    )
    assert 'name = "foo"\nversion = "1.2.3"' in out


@pytest.mark.unit
def test_set_lock_version_without_the_project_raises() -> None:
    with pytest.raises(ValueError, match="other"):
        sr.set_lock_version(OLD_LOCK, "other", "1.0.0")


@pytest.mark.integration
def test_set_lock_version_passes_uv_lock_check(tmp_path: Path) -> None:
    pyproject = (
        '[project]\nname = "tiny"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
        "dependencies = []\n"
    )
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")

    def uv(*args: str) -> None:
        subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            ["uv", *args, "--offline", "--no-python-downloads"],  # noqa: S607
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    uv("lock")
    lock_path = tmp_path / "uv.lock"
    (tmp_path / "pyproject.toml").write_text(
        sr.set_project_version(pyproject, "0.1.1"), encoding="utf-8"
    )
    lock_path.write_text(
        sr.set_lock_version(lock_path.read_text(encoding="utf-8"), "tiny", "0.1.1"),
        encoding="utf-8",
    )
    uv("lock", "--check")


@pytest.mark.unit
def test_next_patch_adds_one() -> None:
    assert sr.next_patch("v1.2.3") == "1.2.4"
    assert sr.next_patch("v1.2.9") == "1.2.10"


@pytest.mark.unit
@pytest.mark.parametrize("tag", ["1.2.3", "v1.2", "v1.2.3rc1", "release-1", "v1.2.3\n"])
def test_next_patch_rejects(tag: str) -> None:
    with pytest.raises(ValueError, match="release tag"):
        sr.next_patch(tag)


@pytest.mark.unit
def test_parse_audit_reads_each_advisory() -> None:
    assert sr.parse_audit(AUDIT_JSON) == {
        sr.Advisory("GHSA-aaaa-bbbb-cccc", "foo", "bad thing"),
        sr.Advisory("PYSEC-2026-1", "bar", "worse thing"),
    }


@pytest.mark.unit
def test_parse_audit_with_no_vulnerabilities_is_empty() -> None:
    assert sr.parse_audit('{"schema": {"version": "preview"}, "vulnerabilities": []}') == set()


@pytest.mark.unit
def test_parse_audit_rejects_another_schema_version() -> None:
    with pytest.raises(ValueError, match="v2"):
        sr.parse_audit('{"schema": {"version": "v2"}, "vulnerabilities": []}')


ADVISORIES = [
    sr.Advisory("GHSA-aaaa-bbbb-cccc", "foo", "bad thing"),
    sr.Advisory("PYSEC-2026-1", "bar", "worse thing"),
]


@pytest.mark.unit
def test_release_section_says_removed_for_a_package_the_update_dropped() -> None:
    s = sr.release_section("1.2.4", date(2026, 12, 12), [ADVISORIES[0]], [], {"foo": ""})
    assert "- foo removed: fixes GHSA-aaaa-bbbb-cccc (bad thing)." in s


@pytest.mark.unit
def test_release_section_security_and_changed() -> None:
    s = sr.release_section(
        "1.2.4",
        date(2026, 12, 12),
        ADVISORIES,
        [("", "foo>=2.0", "foo>=2.0.1")],
        {"foo": "2.0.1", "bar": "0.2"},
    )
    assert s.splitlines()[0] == "## [1.2.4] - 2026-12-12 - Security updates"
    assert "### Security" in s
    assert "- foo 2.0.1: fixes GHSA-aaaa-bbbb-cccc (bad thing)." in s
    assert s.index("- bar 0.2:") < s.index("- foo 2.0.1:")
    assert "### Changed" in s
    assert "- Requires foo>=2.0.1 (was foo>=2.0)." in s


@pytest.mark.unit
def test_release_section_renders_added_removed_and_extra_requirements() -> None:
    s = sr.release_section(
        "1.2.4",
        date(2026, 12, 12),
        [],
        [
            ("", "", "new>=1"),
            ("", "old>=1", ""),
            ("extra:x", "foo>=1", "foo>=2"),
        ],
        {},
    )
    assert "### Security" not in s
    assert "- Requires new>=1.\n" in s
    assert "- No longer requires old>=1.\n" in s
    assert "- Requires foo>=2 with the `x` extra (was foo>=1).\n" in s


@pytest.mark.unit
def test_release_section_with_nothing_says_no_user_facing_changes() -> None:
    s = sr.release_section("1.2.4", date(2026, 12, 12), [], [], {})
    assert s == "## [1.2.4] - 2026-12-12 - Security updates\n\nNo user-facing changes.\n"


@pytest.mark.unit
def test_add_release_goes_below_an_empty_unreleased_and_updates_links() -> None:
    section = sr.release_section("1.2.4", date(2026, 12, 12), [], [], {})
    out = sr.add_release(CHANGELOG, section, "1.2.4", "1.2.3", "o/r")
    assert "## [Unreleased]\n\n## [1.2.4] - 2026-12-12 - Security updates\n\nNo user-facing" in out
    assert "No user-facing changes.\n\n## [1.2.3] - 2026-11-01 - Older" in out
    assert "[Unreleased]: https://github.com/o/r/compare/v1.2.4...HEAD\n" in out
    assert (
        "[1.2.4]: https://github.com/o/r/compare/v1.2.3...v1.2.4\n"
        "[1.2.3]: https://github.com/o/r/compare/v1.2.2...v1.2.3\n"
    ) in out
    assert out.endswith("releases/tag/v1.2.2\n")


@pytest.mark.unit
def test_add_release_replaces_a_first_release_unreleased_link() -> None:
    text = (
        "# Changelog\n\n## [Unreleased]\n\n## [1.0.0] - 2026-01-01 - First\n\n- x.\n\n"
        "[Unreleased]: https://github.com/o/r/commits/HEAD\n"
        "[1.0.0]: https://github.com/o/r/releases/tag/v1.0.0\n"
    )
    out = sr.add_release(
        text, "## [1.0.1] - 2026-12-12 - Security updates\n", "1.0.1", "1.0.0", "o/r"
    )
    assert "[Unreleased]: https://github.com/o/r/compare/v1.0.1...HEAD\n" in out
    assert "[1.0.1]: https://github.com/o/r/compare/v1.0.0...v1.0.1\n" in out
    assert "commits/HEAD" not in out


@pytest.mark.unit
def test_add_release_refuses_a_non_empty_unreleased() -> None:
    text = CHANGELOG.replace("## [Unreleased]\n", "## [Unreleased]\n\n### Added\n\n- New.\n")
    with pytest.raises(ValueError, match="empty"):
        sr.add_release(text, "## [1.2.4] - x\n", "1.2.4", "1.2.3", "o/r")


def _released_main() -> str:
    section = sr.release_section("1.2.4", date(2026, 12, 12), [], [], {})
    return str(sr.add_release(CHANGELOG, section, "1.2.4", "1.2.3", "o/r"))


@pytest.mark.unit
def test_merge_changelogs_keeps_develop_entries_above_the_new_release() -> None:
    develop = CHANGELOG.replace("## [Unreleased]\n", "## [Unreleased]\n\n### Added\n\n- New.\n")
    out = sr.merge_changelogs(develop, _released_main(), CHANGELOG)
    order = [
        out.index("## [Unreleased]"),
        out.index("- New."),
        out.index("## [1.2.4]"),
        out.index("## [1.2.3]"),
        out.index("## [1.2.2]"),
    ]
    assert order == sorted(order)
    assert "[Unreleased]: https://github.com/o/r/compare/v1.2.4...HEAD\n" in out
    assert "[1.2.4]: https://github.com/o/r/compare/v1.2.3...v1.2.4\n" in out
    assert "[1.2.2]: https://github.com/o/r/releases/tag/v1.2.2\n" in out
    assert out.count("[1.2.3]: ") == 1
    assert out.count("## [1.2.4]") == 1


@pytest.mark.unit
def test_merge_changelogs_is_main_when_develop_has_no_entries() -> None:
    main = _released_main()
    assert sr.merge_changelogs(CHANGELOG, main, CHANGELOG) == main


# --- select: which pull request, and what else main needs -------------------------------------

GIT = shutil.which("git") or "git"
REPO = "o/r"
BOT = {"login": "dependabot[bot]"}
HEAD_SHA = "a" * 40
_TEST_GIT_ENV = {
    "GIT_AUTHOR_NAME": "release-test",
    "GIT_AUTHOR_EMAIL": "release-test@example.invalid",
    "GIT_COMMITTER_NAME": "release-test",
    "GIT_COMMITTER_EMAIL": "release-test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}
# Set when pytest runs inside a git hook; they would point git at this repo.
_GIT_HOOK_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_PREFIX",
)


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
    return proc.stdout.strip()


def a_lock(foo: str, proj: str = "1.2.3", *, extra: str = "") -> str:
    return (
        "version = 1\n\n"
        f'[[package]]\nname = "foo"\nversion = "{foo}"\n'
        'source = { registry = "https://pypi.org/simple" }\n\n'
        f"{extra}"
        f'[[package]]\nname = "my-proj"\nversion = "{proj}"\nsource = {{ virtual = "." }}\n'
    )


def a_pyproject(version: str) -> str:
    return f'[project]\nname = "My_Proj"\nversion = "{version}"\n'


def commit_release(git_dir: Path, version: str, foo: str) -> str:
    """Commit a version and lock on main, and return the new commit's sha."""
    (git_dir / "pyproject.toml").write_text(a_pyproject(version), encoding="utf-8")
    (git_dir / "uv.lock").write_text(a_lock(foo, version), encoding="utf-8")
    sh(git_dir, "add", "-A")
    sh(git_dir, "commit", "-m", f"release {version}")
    return sh(git_dir, "rev-parse", "HEAD")


@pytest.fixture
def main_repo(tmp_path: Path) -> Path:
    """A checkout of main at the released v1.2.3."""
    git_dir = tmp_path / "main"
    git_dir.mkdir()
    sh(git_dir, "init", "-b", "main")
    commit_release(git_dir, "1.2.3", "1.0.0")
    sh(git_dir, "tag", "-a", "v1.2.3", "-m", "v1.2.3")
    return git_dir


def merged_dependabot_pr(number: int = 7) -> dict[str, Any]:
    return {
        "number": number,
        "user": BOT,
        "base": {"ref": "main"},
        "merged_at": "2026-12-12T00:00:00Z",
    }


class FakeGh:
    """Answers the calls the script makes from a table of paths."""

    def __init__(self) -> None:
        self.routes: dict[str, Any] = {}
        self.files: dict[str, str] = {}
        self.calls: list[str] = []

    def api(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        self.calls.append(f"{method} {path}")
        if "/compare/" in path and path not in self.routes:
            return {"behind_by": 0}
        return self.routes[path]

    def api_list(self, path: str, key: str | None = None) -> list[Any]:
        self.calls.append(f"LIST {path}")
        return list(self.routes[path])

    def raw(self, path: str) -> str:
        self.calls.append(f"RAW {path}")
        return self.files[path]

    def graphql(self, query: str, variables: Mapping[str, Any]) -> Any:
        raise AssertionError("select does not use graphql")


def a_pr(number: int = 7, **changes: Any) -> dict[str, Any]:
    """An open Dependabot pull request into main; top-level keys in ``changes`` replace."""
    pr: dict[str, Any] = {
        "number": number,
        "user": BOT,
        "base": {"ref": "main"},
        "head": {"ref": "dependabot/uv/foo-1.1.0", "sha": f"{number:x}" * 40},
        "draft": False,
        "commits": 1,
        "merged_at": None,
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(pr.get(key), dict):
            pr[key] = {**pr[key], **value}
        else:
            pr[key] = value
    return pr


def serve_pr(
    gh: FakeGh,
    pr: Mapping[str, Any],
    head_lock: str | None = None,
    touched: tuple[str, ...] = ("pyproject.toml", "uv.lock"),
) -> None:
    """Teach the fake the pull request's commits and its lockfile."""
    number, sha = pr["number"], pr["head"]["sha"]
    gh.routes[f"/repos/{REPO}/pulls/{number}/commits"] = [{"sha": sha, "author": BOT}]
    gh.routes[f"/repos/{REPO}/commits/{sha}"] = {"files": [{"filename": n} for n in touched]}
    gh.files[f"/repos/{REPO}/contents/uv.lock?ref={sha}"] = head_lock or a_lock("1.1.0")


@pytest.mark.unit
def test_why_not_accepts_a_dependabot_security_update(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr)
    assert sr.why_not(gh, REPO, pr, main_repo, "my-proj") is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"user": {"login": "someone"}}, "not opened by Dependabot"),
        ({"base": {"ref": "develop"}}, "does not target main"),
        ({"head": {"ref": "dependabot/github_actions/x"}}, "GitHub Actions updates wait"),
        ({"draft": True}, "draft"),
    ],
)
def test_why_not_refuses(main_repo: Path, change: dict[str, Any], reason: str) -> None:
    gh, pr = FakeGh(), a_pr(**change)
    serve_pr(gh, pr)
    assert reason in str(sr.why_not(gh, REPO, pr, main_repo, "my-proj"))


@pytest.mark.unit
def test_why_not_refuses_a_dependabot_commit_outside_the_two_files(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr, touched=("uv.lock", "src/x.py"))
    reason = sr.why_not(gh, REPO, pr, main_repo, "my-proj")
    assert reason is not None
    assert "src/x.py" in reason


@pytest.mark.unit
def test_why_not_ignores_commits_by_others(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr(commits=2)
    serve_pr(gh, pr)
    gh.routes[f"/repos/{REPO}/pulls/7/commits"].append(
        {"sha": "b" * 40, "author": {"login": "app[bot]"}}
    )
    assert sr.why_not(gh, REPO, pr, main_repo, "my-proj") is None


@pytest.mark.unit
def test_why_not_refuses_a_major_update(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr, head_lock=a_lock("2.0.0"))
    reason = sr.why_not(gh, REPO, pr, main_repo, "my-proj")
    assert reason is not None
    assert "major" in reason
    assert "foo" in reason


@pytest.mark.unit
def test_lock_version_sets_collects_every_entry_of_a_name() -> None:
    lock = a_lock("1.0.0", extra='[[package]]\nname = "foo"\nversion = "2.0.0"\n\n')
    assert sr.lock_version_sets(lock)["foo"] == frozenset({"1.0.0", "2.0.0"})


@pytest.mark.unit
def test_why_not_refuses_a_changed_package_listed_twice(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    old = '[[package]]\nname = "numpy"\nversion = "1.26.0"\n\n'
    new = '[[package]]\nname = "numpy"\nversion = "2.0.0"\n\n'
    (main_repo / "uv.lock").write_text(a_lock("1.0.0", extra=old + new), encoding="utf-8")
    sh(main_repo, "commit", "-qam", "dup")
    # the first entry jumps a major version; the last entry stays the same
    serve_pr(gh, pr, head_lock=a_lock("1.0.0", extra=new + new))
    reason = sr.why_not(gh, REPO, pr, main_repo, "my-proj")
    assert reason is not None
    assert "numpy" in reason


@pytest.mark.unit
def test_why_not_allows_a_duplicated_package_that_did_not_change(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    dup = '[[package]]\nname = "numpy"\nversion = "1.26.0"\n\n'
    dup2 = '[[package]]\nname = "numpy"\nversion = "2.0.0"\n\n'
    (main_repo / "uv.lock").write_text(a_lock("1.0.0", extra=dup + dup2), encoding="utf-8")
    sh(main_repo, "commit", "-qam", "dup")
    serve_pr(gh, pr, head_lock=a_lock("1.0.1", extra=dup + dup2))
    assert sr.why_not(gh, REPO, pr, main_repo, "my-proj") is None


@pytest.mark.unit
@pytest.mark.parametrize("claimed", [2, 250])
def test_why_not_waits_when_the_commit_list_is_incomplete(main_repo: Path, claimed: int) -> None:
    gh, pr = FakeGh(), a_pr(commits=claimed)
    serve_pr(gh, pr)
    reason = sr.why_not(gh, REPO, pr, main_repo, "my-proj")
    assert reason is not None
    assert "cut short" in reason


@pytest.mark.unit
def test_why_not_allows_a_new_transitive_package(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    extra = '[[package]]\nname = "newdep"\nversion = "5.0"\n\n'
    serve_pr(gh, pr, head_lock=a_lock("1.0.1", extra=extra))
    assert sr.why_not(gh, REPO, pr, main_repo, "my-proj") is None


@pytest.mark.unit
def test_why_not_ignores_the_projects_own_version_change(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr, head_lock=a_lock("1.0.1", proj="9.0.0"))
    assert sr.why_not(gh, REPO, pr, main_repo, "my-proj") is None


@pytest.mark.unit
def test_why_not_reads_files_through_the_api_at_the_head_sha(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr)
    sr.why_not(gh, REPO, pr, main_repo, "my-proj")
    assert f"RAW /repos/{REPO}/contents/uv.lock?ref={pr['head']['sha']}" in gh.calls


@pytest.mark.unit
def test_dependabot_pr_for_uses_github_not_the_author_name() -> None:
    gh = FakeGh()
    gh.routes[f"/repos/{REPO}/commits/{HEAD_SHA}/pulls"] = []
    assert sr.dependabot_pr_for(gh, REPO, HEAD_SHA) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "change",
    [
        {"user": {"login": "someone"}},
        {"base": {"ref": "develop"}},
        {"merged_at": None},
    ],
)
def test_dependabot_pr_for_needs_a_merged_dependabot_pr_into_main(
    change: dict[str, Any],
) -> None:
    gh = FakeGh()
    pr = copy.deepcopy(merged_dependabot_pr())
    pr.update(change)
    gh.routes[f"/repos/{REPO}/commits/{HEAD_SHA}/pulls"] = [pr]
    assert sr.dependabot_pr_for(gh, REPO, HEAD_SHA) is None


@pytest.mark.unit
def test_dependabot_pr_for_returns_the_number() -> None:
    gh = FakeGh()
    gh.routes[f"/repos/{REPO}/commits/{HEAD_SHA}/pulls"] = [merged_dependabot_pr(12)]
    assert sr.dependabot_pr_for(gh, REPO, HEAD_SHA) == 12


@pytest.mark.unit
def test_main_clean_since_every_commit_from_a_dependabot_pr(main_repo: Path) -> None:
    gh = FakeGh()
    for version in ("1.2.4", "1.2.5"):
        sha = commit_release(main_repo, version, "1.0.1")
        gh.routes[f"/repos/{REPO}/commits/{sha}/pulls"] = [merged_dependabot_pr()]
    assert sr.main_clean_since(gh, REPO, "v1.2.3", sha, main_repo) is True


@pytest.mark.unit
def test_main_clean_since_a_direct_push_is_not_clean(main_repo: Path) -> None:
    gh = FakeGh()
    first = commit_release(main_repo, "1.2.4", "1.0.1")
    second = commit_release(main_repo, "1.2.5", "1.0.1")
    gh.routes[f"/repos/{REPO}/commits/{first}/pulls"] = [merged_dependabot_pr()]
    gh.routes[f"/repos/{REPO}/commits/{second}/pulls"] = []
    assert sr.main_clean_since(gh, REPO, "v1.2.3", second, main_repo) is False


@pytest.mark.unit
def test_main_clean_since_without_a_tag_is_not_clean(main_repo: Path) -> None:
    sha = sh(main_repo, "rev-parse", "HEAD")
    assert sr.main_clean_since(FakeGh(), REPO, None, sha, main_repo) is False


@pytest.mark.unit
def test_main_clean_since_a_tagged_head_is_clean(main_repo: Path) -> None:
    sha = sh(main_repo, "rev-parse", "HEAD")
    assert sr.main_clean_since(FakeGh(), REPO, "v1.2.3", sha, main_repo) is True


OPEN_MAIN = f"/repos/{REPO}/pulls?base=main&state=open&sort=created&direction=asc"
OPEN_DEVELOP = f"/repos/{REPO}/pulls?base=develop&state=open"


def push_world(main_repo: Path, *, from_dependabot: bool, version: str = "1.2.4") -> FakeGh:
    """Put a release-looking commit on main, and a fake that knows where it came from."""
    gh = FakeGh()
    sha = commit_release(main_repo, version, "1.0.1")
    gh.routes[f"/repos/{REPO}/commits/{sha}/pulls"] = (
        [merged_dependabot_pr()] if from_dependabot else []
    )
    gh.routes[OPEN_MAIN] = []
    gh.routes[OPEN_DEVELOP] = []
    return gh


@pytest.mark.unit
def test_select_on_pull_request_target_takes_that_pr(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr)
    chosen = sr.select(gh, REPO, "pull_request_target", {"pull_request": pr}, main_repo)
    assert chosen.pr == 7
    assert chosen.head_sha == pr["head"]["sha"]
    assert chosen.head_ref == "dependabot/uv/foo-1.1.0"
    assert chosen.main_sha == sh(main_repo, "rev-parse", "HEAD")
    assert chosen.tag_version is None
    assert chosen.merge_back is False
    assert chosen.main_clean is True


@pytest.mark.unit
def test_select_on_pull_request_target_reports_why_it_waits(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr(draft=True)
    serve_pr(gh, pr)
    chosen = sr.select(gh, REPO, "pull_request_target", {"pull_request": pr}, main_repo)
    assert chosen.pr is None
    assert "draft" in chosen.reason


@pytest.mark.unit
def test_select_on_push_takes_the_oldest_qualifying_pr(main_repo: Path) -> None:
    gh = FakeGh()
    gh.routes[f"/repos/{REPO}/commits/{sh(main_repo, 'rev-parse', 'HEAD')}/pulls"] = []
    skipped, first, second = a_pr(3, user={"login": "someone"}), a_pr(5), a_pr(6)
    gh.routes[OPEN_MAIN] = [skipped, first, second]
    for pr in (skipped, first, second):
        serve_pr(gh, pr)
    chosen = sr.select(gh, REPO, "push", {}, main_repo)
    assert chosen.pr == 5
    assert chosen.head_sha == first["head"]["sha"]


@pytest.mark.unit
def test_select_on_push_with_nothing_qualifying(main_repo: Path) -> None:
    gh = FakeGh()
    gh.routes[f"/repos/{REPO}/commits/{sh(main_repo, 'rev-parse', 'HEAD')}/pulls"] = []
    gh.routes[OPEN_MAIN] = [a_pr(3, user={"login": "someone"})]
    chosen = sr.select(gh, REPO, "workflow_dispatch", {}, main_repo)
    assert chosen.pr is None
    assert chosen.head_sha is None
    assert "#3" in chosen.reason


@pytest.mark.unit
def test_select_on_push_finds_an_untagged_release(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    chosen = sr.select(gh, REPO, "push", {}, main_repo)
    assert chosen.tag_version == "1.2.4"
    assert chosen.main_clean is True


@pytest.mark.unit
def test_select_no_tag_when_the_tag_exists(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    sh(main_repo, "tag", "v1.2.4")
    assert sr.select(gh, REPO, "push", {}, main_repo).tag_version is None


@pytest.mark.unit
def test_select_no_tag_for_a_merge_without_a_release(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True, version="1.2.3")
    assert sr.select(gh, REPO, "push", {}, main_repo).tag_version is None


@pytest.mark.unit
def test_select_no_tag_for_a_manual_release(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=False)
    chosen = sr.select(gh, REPO, "push", {}, main_repo)
    assert chosen.tag_version is None
    assert chosen.main_clean is False


@pytest.mark.unit
def test_select_on_push_wants_a_merge_back_after_a_dependabot_merge(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    first = sh(main_repo, "rev-parse", "HEAD~1")
    sh(main_repo, "update-ref", "refs/remotes/origin/develop", first)
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is True


@pytest.mark.unit
def test_select_wants_a_merge_back_when_develop_is_missing(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is True


@pytest.mark.unit
def test_select_no_merge_back_when_develop_has_main(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    sh(main_repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is False


@pytest.mark.unit
def test_select_no_merge_back_after_a_manual_release(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=False)
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is False


@pytest.mark.unit
def test_select_no_merge_back_while_one_is_open(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    gh.routes[OPEN_DEVELOP] = [
        {"head": {"ref": "security-merge-back/1.2.4", "repo": {"full_name": REPO}}}
    ]
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is False


@pytest.mark.unit
def test_select_a_fork_cannot_block_the_merge_back(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    gh.routes[OPEN_DEVELOP] = [
        {"head": {"ref": "security-merge-back/1.2.4", "repo": {"full_name": "someone/r"}}},
        {"head": {"ref": "security-merge-back/1.2.5", "repo": None}},
    ]
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is True


@pytest.mark.unit
def test_select_a_git_error_is_not_read_as_develop_lacking_main(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    # develop points at a commit whose object is gone, so merge-base fails with 128
    (main_repo / ".git" / "refs" / "remotes" / "origin").mkdir(parents=True, exist_ok=True)
    (main_repo / ".git" / "refs" / "remotes" / "origin" / "develop").write_text(
        "b" * 40 + "\n", encoding="utf-8"
    )
    with pytest.raises(subprocess.CalledProcessError):
        sr.select(gh, REPO, "push", {}, main_repo)


@pytest.mark.unit
def test_select_on_push_lists_stale_prs_and_takes_a_current_one(main_repo: Path) -> None:
    gh = FakeGh()
    main_sha = sh(main_repo, "rev-parse", "HEAD")
    gh.routes[f"/repos/{REPO}/commits/{main_sha}/pulls"] = []
    stale, current, other = a_pr(5), a_pr(6), a_pr(8)
    gh.routes[OPEN_MAIN] = [stale, current, other]
    for pr in (stale, current, other):
        serve_pr(gh, pr)
    gh.routes[f"/repos/{REPO}/compare/{main_sha}...{stale['head']['sha']}"] = {"behind_by": 2}
    chosen = sr.select(gh, REPO, "push", {}, main_repo)
    assert chosen.stale_prs == (5,)
    assert chosen.pr == 6
    assert chosen.outputs()["stale_prs"] == "5"


@pytest.mark.unit
def test_select_on_push_with_only_stale_prs_picks_none(main_repo: Path) -> None:
    gh = FakeGh()
    main_sha = sh(main_repo, "rev-parse", "HEAD")
    gh.routes[f"/repos/{REPO}/commits/{main_sha}/pulls"] = []
    first, second = a_pr(5), a_pr(6)
    gh.routes[OPEN_MAIN] = [first, second]
    for pr in (first, second):
        serve_pr(gh, pr)
        gh.routes[f"/repos/{REPO}/compare/{main_sha}...{pr['head']['sha']}"] = {"behind_by": 1}
    chosen = sr.select(gh, REPO, "push", {}, main_repo)
    assert chosen.pr is None
    assert chosen.stale_prs == (5, 6)
    assert chosen.outputs()["stale_prs"] == "5 6"


@pytest.mark.unit
def test_select_on_pull_request_target_has_no_stale_prs(main_repo: Path) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr)
    main_sha = sh(main_repo, "rev-parse", "HEAD")
    gh.routes[f"/repos/{REPO}/compare/{main_sha}...{pr['head']['sha']}"] = {"behind_by": 3}
    chosen = sr.select(gh, REPO, "pull_request_target", {"pull_request": pr}, main_repo)
    assert chosen.pr == 7
    assert chosen.stale_prs == ()
    assert chosen.outputs()["stale_prs"] == ""


@pytest.mark.unit
def test_select_ignores_other_open_pull_requests_into_develop(main_repo: Path) -> None:
    gh = push_world(main_repo, from_dependabot=True)
    gh.routes[OPEN_DEVELOP] = [{"head": {"ref": "feature/x", "repo": {"full_name": REPO}}}]
    assert sr.select(gh, REPO, "push", {}, main_repo).merge_back is True


@pytest.mark.unit
def test_select_rejects_an_unknown_event(main_repo: Path) -> None:
    with pytest.raises(ValueError, match="schedule"):
        sr.select(FakeGh(), REPO, "schedule", {}, main_repo)


@pytest.mark.unit
def test_selection_outputs_are_strings() -> None:
    chosen = sr.Selection(
        pr=7,
        head_sha="abc",
        head_ref="dependabot/uv/x",
        main_sha="def",
        main_clean=True,
        tag_version=None,
        merge_back=False,
        reason="line one\nline two",
    )
    assert chosen.outputs() == {
        "pr": "7",
        "head_sha": "abc",
        "head_ref": "dependabot/uv/x",
        "main_sha": "def",
        "main_clean": "true",
        "tag_version": "",
        "merge_back": "false",
        "reason": "line one line two",
        "stale_prs": "",
    }


@pytest.mark.unit
def test_write_outputs_appends_key_value_lines(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.write_text("old=1\n", encoding="utf-8")
    sr.write_outputs({"a": "1", "b": ""}, str(out))
    assert out.read_text(encoding="utf-8") == "old=1\na=1\nb=\n"


@pytest.mark.unit
def test_write_outputs_prints_without_a_file(capsys: pytest.CaptureFixture[str]) -> None:
    sr.write_outputs({"a": "1"}, None)
    assert capsys.readouterr().out == "a=1\n"


@pytest.mark.unit
def test_write_outputs_refuses_a_newline(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="newline"):
        sr.write_outputs({"a": "x\ny=1"}, str(tmp_path / "out"))


@pytest.mark.unit
def test_main_select_writes_outputs_and_prints_the_reason(
    main_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gh, pr = FakeGh(), a_pr()
    serve_pr(gh, pr)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pr}), encoding="utf-8")
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sr, "find_gh", lambda: gh)
    code = sr.main(
        [
            "select",
            "--event-name",
            "pull_request_target",
            "--event-path",
            str(event),
            "--repo",
            REPO,
            "--git-dir",
            str(main_repo),
        ]
    )
    assert code == 0
    assert "pr=7\n" in out.read_text(encoding="utf-8")
    assert "#7" in capsys.readouterr().out


class _Proc:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


@pytest.fixture
def gh_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace the subprocess call; each call is recorded, and the reply is in ``_REPLY``."""
    calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        calls.append({"argv": argv, **kwargs})
        return _Proc(_REPLY["text"])

    _REPLY["text"] = ""
    monkeypatch.setattr(sr.subprocess, "run", fake_run)
    return calls


_REPLY = {"text": ""}


@pytest.mark.unit
def test_gh_graphql_sends_the_body_on_stdin(gh_calls: list[dict[str, Any]]) -> None:
    _REPLY["text"] = '{"data": {"x": 1}}'
    result = sr.Gh("gh").graphql("query { x }", {"a": 1})
    assert result == {"data": {"x": 1}}
    assert gh_calls[0]["argv"] == ["gh", "api", "graphql", "--input", "-"]
    assert json.loads(gh_calls[0]["input"]) == {"query": "query { x }", "variables": {"a": 1}}


@pytest.mark.unit
def test_gh_api_list_flattens_pages_and_wrapped_lists(gh_calls: list[dict[str, Any]]) -> None:
    _REPLY["text"] = "[[1, 2], [3]]"
    assert sr.Gh("gh").api_list("/x?state=open") == [1, 2, 3]
    assert gh_calls[0]["argv"][:4] == ["gh", "api", "--paginate", "--slurp"]
    assert gh_calls[0]["argv"][4] == "/x?state=open&per_page=100"
    _REPLY["text"] = '[{"runs": [1]}, {"runs": [2]}]'
    assert sr.Gh("gh").api_list("/y", key="runs") == [1, 2]
    assert gh_calls[1]["argv"][4] == "/y?per_page=100"


@pytest.mark.unit
def test_gh_raw_asks_for_the_raw_body(gh_calls: list[dict[str, Any]]) -> None:
    _REPLY["text"] = "file body"
    assert sr.Gh("gh").raw("/repos/o/r/contents/uv.lock?ref=abc") == "file body"
    argv = gh_calls[0]["argv"]
    assert argv[-1] == "/repos/o/r/contents/uv.lock?ref=abc"
    assert "Accept: application/vnd.github.raw+json" in argv


@pytest.mark.unit
def test_gh_failure_carries_the_http_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        return _Proc(returncode=1, stderr="gh: Not Found (HTTP 404)")

    monkeypatch.setattr(sr.subprocess, "run", fake_run)
    with pytest.raises(sr.GhError) as raised:
        sr.Gh("gh").api("GET", "/x")
    assert raised.value.status == 404
