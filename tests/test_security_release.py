"""Tests for the release logic in scripts/security_release.py.

The script is loaded from its file, since scripts/ is not a package.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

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
@pytest.mark.parametrize("tag", ["1.2.3", "v1.2", "v1.2.3rc1", "release-1"])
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
