"""Tests for scripts/template_sync.py.

Builds throwaway template and child git repositories under pytest's tmp_path.
Git identity and config are pinned through environment variables for each
test, so the user's own config (signing, default branch, ...) can't interfere,
and nothing here reads or writes it.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import template_sync as ts

GIT = shutil.which("git") or "git"

_TEST_GIT_ENV = {
    "GIT_AUTHOR_NAME": "template-sync-test",
    "GIT_AUTHOR_EMAIL": "template-sync-test@example.invalid",
    "GIT_COMMITTER_NAME": "template-sync-test",
    "GIT_COMMITTER_EMAIL": "template-sync-test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    # Local-path submodule URLs are refused by default (CVE-2022-39253).
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "protocol.file.allow",
    "GIT_CONFIG_VALUE_0": "always",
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
    """Run git in ``cwd`` and return its stdout."""
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return proc.stdout


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8", newline="\n")


def commit_all(root: Path, msg: str = "c") -> str:
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", msg)
    return sh(root, "rev-parse", "HEAD").strip()


def run(*argv: object) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ts.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


def statuses(out: str) -> dict[str, str]:
    """Map each file in a printed plan to its status."""
    result = {}
    for line in out.splitlines():
        parts = line.split()
        if (
            line.startswith("  ")
            and len(parts) >= 2
            and not line.startswith("  note:")
            and not parts[0].startswith("submodule")
        ):
            result[parts[1]] = parts[0]
    return result


def tty(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> mock.Mock:
    """Pretend stdin is a terminal that gives ``answers``; return the input() mock."""
    ask = mock.Mock(side_effect=answers)
    monkeypatch.setattr("sys.stdin", mock.Mock(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", ask)
    return ask


# ---------------------------------------------------------------------------
# Fixture templates
# ---------------------------------------------------------------------------

MANIFEST = """\
manifest_format = 2
exclude = ["template.toml", "tool/**", "GUIDE.md"]

[tokens]
"demo-template" = "project"
"<HOLDER>" = "holder"

[paths]
"child/" = ""

[base]
managed = [".gitignore", ".gitmodules", "ci.yml"]
merge = ["Makefile", "child/GUIDE.md", "NOTES.md"]
seed = ["README.md", "LICENSE", "src/*.py", "demo-template.txt", "logo.png"]

[features.docs]
description = "docs site"
managed = ["docs.yml"]
seed = ["docs/index.md"]

[features.docs_extra]
requires = ["docs"]
merge = ["docs/extra.md"]
"""

# The same template in format 1, before [paths]: without child/GUIDE.md, the only
# file that needs the mapping or a negated marker.
MANIFEST_V1 = (
    MANIFEST.replace("manifest_format = 2", "manifest_format = 1")
    .replace('[paths]\n"child/" = ""\n\n', "")
    .replace('"child/GUIDE.md", ', "")
)

# An option the template gains after a project was created from it.
LINT_FEATURE = (
    '\n[features.lint]\ndescription = "lint config"\ndefault = false\nmanaged = ["lint.yml"]\n'
)

FILES = {
    ".gitignore": "out/\n",
    "ci.yml": "name: ci\n# <template-only>\nvalidate: true\n# </template-only>\nrun: make\n",
    "Makefile": (
        "all:\n\techo demo-template\n# <template-only>\ntemplate-x:\n\techo x\n# </template-only>\n"
    ),
    "NOTES.md": "# Notes\n\nline one\n\nline two\n\nline three\n",
    "README.md": "# demo-template\n\nSee `<template-only>` for how markers work.\n",
    "LICENSE": "Copyright <HOLDER>\n",
    "src/part.py": "print(1)\n",
    "demo-template.txt": "{}\n",
    "docs.yml": (
        'docs: true\n# <template-only feature="docs_extra">\nextra: true\n# </template-only>\n'
    ),
    "docs/index.md": "# docs\n",
    "docs/extra.md": "extra\n",
    "tool/sync.py": "print('not shipped')\n",
    # The template's own guide stays here; children get child/GUIDE.md in its place.
    "GUIDE.md": "# the template's guide\n",
    "child/GUIDE.md": (
        "# guide\n"
        '<!-- <template-only feature="docs"> -->\nsee docs\n<!-- </template-only> -->\n'
        '<!-- <template-only feature="!docs"> -->\nall here\n<!-- </template-only> -->\n'
    ),
}
LOGO = b"\x89PNG\0\0binary"

# A format-3 template: one project name in two spellings, a required handle,
# mutually exclusive licenses, and a block kept by either of two features.
MANIFEST_V3 = """\
manifest_format = 3
exclude = ["template.toml"]

[tokens]
"demo_template" = { key = "project", transform = "snake" }
"demo-template" = { key = "project", transform = "kebab" }
"Octocat" = { key = "github_user", required = true }
"<HOLDER>" = "holder"

[base]
managed = ["pyproject.toml", "README.md"]
seed = ["LICENSE", "pkg/demo_template/__init__.py"]

[features.license_mit]
description = "MIT license"
conflicts = ["license_apache"]

[features.license_apache]
default = false

[features.alpha]
default = false
managed = ["scripts/alpha.py"]

[features.beta]
default = false
managed = ["scripts/beta.py"]
"""

FILES_V3 = {
    "pyproject.toml": (
        '[project]\nname = "demo-template"\n\n[tool.lint]\npaths = [\n  "src",\n'
        '  # <template-only feature="alpha|beta">\n  "scripts",\n  # </template-only>\n]\n'
    ),
    "README.md": "# demo-template\n\nby Octocat: https://github.com/Octocat/demo-template\n",
    "LICENSE": (
        '<template-only feature="license_mit">\nMIT, <HOLDER>\n</template-only>\n'
        '<template-only feature="license_apache">\nApache-2.0, <HOLDER>\n</template-only>\n'
    ),
    "pkg/demo_template/__init__.py": 'NAME = "demo-template"\n',
    "scripts/alpha.py": "print('alpha')\n",
    "scripts/beta.py": "print('beta')\n",
}


class Fixture:
    """A template repo, and the path a child is created at, under one directory."""

    def __init__(
        self,
        base: Path,
        manifest: str = MANIFEST,
        files: dict[str, str] | None = None,
        name: str = "demo-template",
    ) -> None:
        self.dir = base
        self.template = base / name
        self.template.mkdir()
        sh(self.template, "init", "-q")
        write(self.template, "template.toml", manifest)
        for rel, text in (FILES if files is None else files).items():
            write(self.template, rel, text)
        if files is None:
            (self.template / "logo.png").write_bytes(LOGO)
        self.head = commit_all(self.template, "template")
        self.child = base / "widget"

    def new(self, *extra: object) -> tuple[int, str, str]:
        return run(
            "--template", self.template, "new", self.child, "-y", "--set", "holder=Jane", *extra
        )

    def check(self, *extra: object) -> tuple[int, str, str]:
        return run("--template", self.template, "check", self.child, *extra)

    def update(self, *extra: object) -> tuple[int, str, str]:
        return run("--template", self.template, "update", self.child, *extra)

    def validate(self) -> tuple[int, str, str]:
        return run("--template", self.template, "validate")

    def template_commit(self, msg: str = "template") -> str:
        self.head = commit_all(self.template, msg)
        return self.head

    def child_commit(self, msg: str = "child") -> str:
        return commit_all(self.child, msg)

    def pin(self) -> str:
        config = next(rel for rel in ts.CHILD_CONFIG_PATHS if (self.child / rel).is_file())
        commit: str = tomllib.loads((self.child / config).read_text())["template"]["commit"]
        return commit

    def read(self, rel: str) -> str:
        return (self.child / rel).read_text("utf-8")

    def exists(self, rel: str) -> bool:
        return (self.child / rel).exists()

    def edit_child(self, rel: str, text: str, *, commit: bool = True) -> None:
        write(self.child, rel, text)
        if commit:
            self.child_commit()

    def edit_template(self, rel: str, text: str) -> None:
        write(self.template, rel, text)
        self.template_commit()

    def set_manifest(self, text: str) -> None:
        write(self.template, "template.toml", text)
        self.template_commit("manifest")

    def add_lint_feature(self) -> None:
        write(self.template, "template.toml", MANIFEST + LINT_FEATURE)
        write(self.template, "lint.yml", "lint: true\n")
        self.template_commit("add lint")


@pytest.fixture
def fx(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path)


@pytest.fixture
def synced(fx: Fixture) -> Fixture:
    """The fixture template with a child created from it and committed."""
    code, _out, err = fx.new()
    assert code == 0, err
    fx.child_commit("initial")
    return fx


@pytest.fixture
def fx3(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_V3, FILES_V3)


def assert_rejected(fx: Fixture, fragment: str) -> None:
    code, _out, err = fx.validate()
    assert code == 2, err
    assert fragment in err


# ---------------------------------------------------------------------------
# Pure functions
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("src/*.py", "src/a.py", True),
        ("src/*.py", "src/x/a.py", False),
        ("**/*.md", "a.md", True),
        ("**/*.md", "x/y/a.md", True),
        ("tool/**", "tool/a/b", True),
        ("tool/**", "tools/a", False),
        ("?.txt", "a.txt", True),
        ("?.txt", "ab.txt", False),
        ("a.b", "aXb", False),
    ],
)
def test_glob_to_regex(pattern: str, path: str, expected: bool) -> None:
    assert (ts.glob_to_regex(pattern).match(path) is not None) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "line",
    [
        "# <template-only>",
        "// <template-only>",
        "<!-- <template-only> -->",
        "  #  <template-only>  ",
        "/* <template-only> */",
        "; <template-only>",
        "<template-only>",
    ],
)
def test_marker_on_comment_syntaxes(line: str) -> None:
    assert ts.marker_on(line) == ("open", ())


def feature_tag(expr: str) -> ts.Condition:
    return ts.Condition("feature", expr)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('# <template-only feature="docs">', ("open", (feature_tag("docs"),))),
        ('# <template-only feature="!docs">', ("open", (feature_tag("!docs"),))),
        ('# <template-only feature="a|!b|c">', ("open", (feature_tag("a|!b|c"),))),
        ('# <template-only python="3.15">', ("open", (ts.Condition("python", "3.15"),))),
        (
            '# <template-only python="3.15|all-supported">',
            ("open", (ts.Condition("python", "3.15|all-supported"),)),
        ),
        ('# <template-only features="x">', ("open", (ts.Condition("features", "x"),))),
        ("<!-- </template-only> -->", ("close", ())),
        ("See `<template-only>` for markers", None),
        ("- wrap it in <template-only> markers", None),
        ("`# <template-only>`", None),
        ("# <template-only> extra", None),
        ("# <template-only feature=docs>", None),
        ('# <template-only feature="!!docs">', None),
        ('# <template-only feature="! docs">', None),
        ('# <template-only feature="a|">', None),
        ('# <template-only feature="|a">', None),
        ('# <template-only feature="a||b">', None),
        ('# <template-only python="">', None),
        ('# <template-only python="3.15|">', None),
        ('# <template-only python="3 15">', None),
        ('# <template-only 1python="3.15">', None),
        ('# <template-only python="!3.15">', ("open", (ts.Condition("python", "!3.15"),))),
        (
            '# <template-only feature="docs" python="3.15">',
            ("open", (feature_tag("docs"), ts.Condition("python", "3.15"))),
        ),
        ('# <template-only python="!!3.15">', None),
        ('# <template-only python="! 3.15">', None),
        ('# <template-only feature="docs"python="3.15">', None),
        ('# <template-only feature="a" python="3.15" host="x">', None),
    ],
)
def test_marker_on(line: str, expected: tuple[str, tuple[ts.Condition, ...]] | None) -> None:
    assert ts.marker_on(line) == expected


@pytest.mark.unit
def test_condition_terms_and_str() -> None:
    tag = ts.Condition("python", "3.15|all-supported")
    assert tag.terms == ["3.15", "all-supported"]
    assert str(tag) == 'python="3.15|all-supported"'


@pytest.mark.unit
@pytest.mark.parametrize(
    ("feature", "enabled", "kept"),
    [
        (None, set(), False),
        ("a", {"a"}, True),
        ("a", set(), False),
        ("!a", set(), True),
        ("!a", {"a"}, False),
        ("a|b", {"b"}, True),
        ("a|b", set(), False),
        ("!a|b", set(), True),
        ("!a|b", {"a"}, False),
        ("!a|b", {"a", "b"}, True),
    ],
)
def test_block_kept(feature: str | None, enabled: set[str], kept: bool) -> None:
    tags = (feature_tag(feature),) if feature else ()
    assert ts.block_kept(tags, frozenset(enabled), {}) is kept


@pytest.mark.unit
@pytest.mark.parametrize(
    ("values", "kept"),
    [
        ({"python": "3.15"}, True),
        ({"python": "all-supported"}, True),
        ({"python": "3.13"}, False),
        ({"python": "3.150"}, False),
        ({}, False),
        # new has not asked for the values yet: keep the block, so its tokens count.
        (None, True),
    ],
)
def test_block_kept_by_value(values: dict[str, str] | None, kept: bool) -> None:
    tag = ts.Condition("python", "3.15|all-supported")
    assert ts.block_kept((tag,), frozenset({"python"}), values) is kept


@pytest.mark.unit
@pytest.mark.parametrize(
    ("values", "kept"),
    [
        ({"github_host": "github.com"}, True),
        ({"github_host": "octo.ghe.com"}, True),
        ({"github_host": "none"}, False),
        ({}, True),
        (None, True),
    ],
)
def test_a_negated_value_block_leaves_out_that_value(
    values: dict[str, str] | None, kept: bool
) -> None:
    tags = (ts.Condition("github_host", "!none"),)
    assert ts.block_kept(tags, frozenset(), values) is kept


@pytest.mark.unit
@pytest.mark.parametrize(
    ("enabled", "host", "kept"),
    [
        ({"pages"}, "github.com", True),
        ({"pages"}, "none", False),
        (set(), "github.com", False),
    ],
)
def test_both_conditions_of_a_marker_must_hold(enabled: set[str], host: str, kept: bool) -> None:
    marker = ts.marker_on('# <template-only feature="pages" github_host="github.com">')
    assert marker is not None
    assert ts.block_kept(marker[1], frozenset(enabled), {"github_host": host}) is kept


@pytest.mark.unit
def test_apply_markers_reports_each_condition_of_a_marker() -> None:
    text = '# <template-only feature="x" python="!3.15">\nb\n# </template-only>\n'
    tags = {feature_tag("x"), ts.Condition("python", "!3.15")}
    assert ts.apply_markers(text, None, None, where="t") == (text, tags)
    assert ts.apply_markers(text, frozenset({"x"}), {"python": "3.13"}, where="t")[0] == "b\n"
    assert ts.apply_markers(text, frozenset({"x"}), {"python": "3.15"}, where="t")[0] == ""


@pytest.mark.unit
def test_apply_markers() -> None:
    text = (
        "a\n# <template-only>\nb\n# </template-only>\nc\n"
        '# <template-only feature="x">\nd\n# </template-only>\n'
    )
    assert ts.apply_markers(text, frozenset(), {}, where="t")[0] == "a\nc\n"
    assert ts.apply_markers(text, frozenset({"x"}), {}, where="t")[0] == "a\nc\nd\n"
    assert ts.apply_markers(text, None, None, where="t") == (text, {feature_tag("x")})


@pytest.mark.unit
@pytest.mark.parametrize(
    ("python", "expected"),
    [("3.15", "a\n\nb\n\nc\n"), ("3.13", "a\n\nc\n"), (None, "a\n\nb\n\nc\n")],
)
def test_apply_markers_value_block(python: str | None, expected: str) -> None:
    text = 'a\n\n# <template-only python="3.15">\nb\n# </template-only>\n\nc\n'
    values = None if python is None else {"python": python}
    assert ts.apply_markers(text, frozenset(), values, where="t")[0] == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "enabled", "expected"),
    [
        # A dropped block between blank lines leaves one blank line, not two; at
        # the top of a file it leaves none. A kept block keeps its spacing.
        ("a\n\n# <template-only>\nb\n# </template-only>\n\nc\n", set(), "a\n\nc\n"),
        ("# <template-only>\nb\n# </template-only>\n\nc\n", set(), "c\n"),
        ("a\n# <template-only>\nb\n# </template-only>\n\nc\n", set(), "a\n\nc\n"),
        (
            'a\n\n# <template-only feature="x">\nb\n# </template-only>\n\nc\n',
            {"x"},
            "a\n\nb\n\nc\n",
        ),
        # A negated block is kept exactly when the feature is declined.
        ('a\n# <template-only feature="!x">\nb\n# </template-only>\nc\n', set(), "a\nb\nc\n"),
        ('a\n# <template-only feature="!x">\nb\n# </template-only>\nc\n', {"x"}, "a\nc\n"),
        # An any-of block is kept when either feature is on. Indented markers count.
        (
            '[\n  # <template-only feature="x|y">\n  "s",\n  # </template-only>\n]\n',
            {"y"},
            '[\n  "s",\n]\n',
        ),
        (
            '[\n  # <template-only feature="x|y">\n  "s",\n  # </template-only>\n]\n',
            set(),
            "[\n]\n",
        ),
    ],
)
def test_apply_markers_blocks(text: str, enabled: set[str], expected: str) -> None:
    assert ts.apply_markers(text, frozenset(enabled), {}, where="t")[0] == expected


@pytest.mark.unit
def test_apply_markers_reports_tags() -> None:
    text = (
        '# <template-only feature="!x">\nb\n# </template-only>\n'
        '# <template-only feature="y|z">\n# </template-only>\n'
        '# <template-only python="3.15">\n# </template-only>\n'
    )
    tags = {feature_tag("!x"), feature_tag("y|z"), ts.Condition("python", "3.15")}
    assert ts.apply_markers(text, None, None, where="t") == (text, tags)


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad",
    [
        "# <template-only>\nx\n",
        "x\n# </template-only>\n",
        "# <template-only>\n# <template-only>\n# </template-only>\n",
    ],
)
def test_apply_markers_unbalanced(bad: str) -> None:
    with pytest.raises(ts.ConfigError):
        ts.apply_markers(bad, frozenset(), {}, where="t")


@pytest.mark.unit
def test_substitute() -> None:
    assert ts.substitute("abc ab", {"ab": "X", "abc": "Y"}) == "Y X"
    # Single pass: a replacement is never itself re-substituted.
    assert ts.substitute("foo", {"foo": "bar", "bar": "baz"}) == "bar"
    assert ts.substitute("plain", {}) == "plain"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "transform", "expected"),
    [
        ("My Widget", "snake", "my_widget"),
        ("My Widget", "kebab", "my-widget"),
        ("My Widget", "upper", "MY_WIDGET"),
        ("my-widget", "snake", "my_widget"),
        ("my_widget", "kebab", "my-widget"),
        ("  spaced  out ", "kebab", "spaced-out"),
        ("As Typed", None, "As Typed"),
    ],
)
def test_transform_value(value: str, transform: str | None, expected: str) -> None:
    assert ts.transform_value(value, transform) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "transform"), [("9lives", "snake"), ("", "kebab"), ("a.b", "snake")]
)
def test_transform_value_rejects_invalid_names(value: str, transform: str) -> None:
    with pytest.raises(ValueError, match=f"{transform} name"):
        ts.transform_value(value, transform)


@pytest.mark.unit
def test_with_feature_choices() -> None:
    features = {
        "docs": ts.Feature("docs", "docs site", False, ()),
        "lint": ts.Feature("lint", "", True, ()),
    }
    # A config written when the template had no features: the placeholder comment goes.
    placeholder = (
        f'[values]\nproject = "x"\n\n[features]\n{ts.NO_FEATURES_COMMENT}\n\n'
        '[overrides]\n"a" = "ignore"\n'
    )
    out = ts.with_feature_choices(placeholder, features, {"docs": False})
    assert ts.NO_FEATURES_COMMENT not in out
    assert "# docs site\ndocs = false\n\n[overrides]\n" in out
    assert tomllib.loads(out) == {
        "values": {"project": "x"},
        "features": {"docs": False},
        "overrides": {"a": "ignore"},
    }
    # Appended after existing choices, or in a new table if there is none.
    out = ts.with_feature_choices("[features]\ndocs = true\n", features, {"lint": True})
    assert out == "[features]\ndocs = true\nlint = true\n"
    out = ts.with_feature_choices('[values]\nproject = "x"\n', features, {"docs": True})
    assert tomllib.loads(out)["features"] == {"docs": True}


def _decide(
    strategy: str, base: bytes | None, theirs: bytes | None, mine: bytes | None
) -> ts.FileResult:
    return ts.decide(ts.FileResult("p", "p", strategy), base, theirs, mine, ("a", "b", "c"))


@pytest.mark.unit
def test_decide_managed() -> None:
    assert _decide("managed", b"1", b"1", b"1").status == "ok"
    r = _decide("managed", b"1", b"2", b"1")
    assert (r.status, r.change, r.content) == ("update", True, b"2")
    r = _decide("managed", b"1", b"1", b"9")
    assert (r.status, r.error, r.content) == ("drift", True, b"1")
    assert "also changed" in _decide("managed", b"1", b"2", b"9").note
    assert _decide("managed", None, b"2", None).status == "new"
    r = _decide("managed", b"1", b"2", None)
    assert (r.status, r.error, r.content) == ("drift", True, b"2")
    assert _decide("managed", b"1", None, b"1").status == "delete"
    assert _decide("managed", b"1", None, b"9").status == "drift"
    assert _decide("managed", b"1", None, None).status == "ok"


@pytest.mark.unit
def test_decide_merge() -> None:
    assert _decide("merge", b"1\n", b"1\n", b"9\n").status == "local"
    assert _decide("merge", b"1\n", b"2\n", b"1\n").status == "update"
    assert _decide("merge", b"1\n", b"2\n", b"2\n").status == "ok"  # child already took it
    assert _decide("merge", b"1\n", None, b"9\n").status == "removed-upstream"
    for theirs in (b"1\n", b"2\n"):  # unchanged and changed since the pin
        r = _decide("merge", b"1\n", theirs, None)
        assert (r.status, r.change, r.error, r.content) == ("restore", True, False, theirs)
        assert '"ignore"' in r.note
    assert _decide("merge", None, b"2\n", b"9\n").status == "local"
    base = b"a\n\nb\n\nc\n"
    r = _decide("merge", base, b"a\n\nb\n\nC\n", b"A\n\nb\n\nc\n")
    assert (r.status, r.content) == ("merged", b"A\n\nb\n\nC\n")
    r = _decide("merge", base, b"a\n\nB\n\nc\n", b"a\n\nX\n\nc\n")
    assert (r.status, r.error) == ("conflict", True)
    assert r.content is not None
    assert b"<<<<<<< a" in r.content
    r = _decide("merge", b"1\n", b"2\n", b"<<<<<<< a\n1\n=======\n2\n>>>>>>> c\n")
    assert r.status == "markers"
    r = _decide("merge", b"1\0", b"2\0", b"3\0")
    assert (r.status, r.error) == ("conflict", True)


@pytest.mark.unit
def test_decide_seed() -> None:
    assert _decide("seed", None, b"1", None).status == "seed-available"
    assert _decide("seed", b"1", b"2", None).status == "ok"
    assert _decide("seed", b"1", b"2", b"9").status == "ok"


_FEATURES_V3 = """\
manifest_format = 3
[features.mit]
conflicts = ["apache", "gnu"]
[features.apache]
default = false
[features.gnu]
default = false
[features.docs]
[features.docs_extra]
requires = ["docs"]
"""


@pytest.mark.unit
def test_conflicts_are_symmetric() -> None:
    manifest = ts.parse_manifest(_FEATURES_V3, Path("."), where="t")
    assert manifest.features["mit"].conflicts == ("apache", "gnu")
    assert manifest.features["apache"].conflicts == ("mit",)
    assert manifest.features["docs"].conflicts == ()


@pytest.mark.unit
def test_effective_features_explicit_choice_beats_conflicting_default() -> None:
    manifest = ts.parse_manifest(_FEATURES_V3, Path("."), where="t")
    on, notes = ts.effective_features(manifest, {"apache": True})
    assert on == {"apache", "docs", "docs_extra"}
    assert notes == ["feature mit turned off: it conflicts with apache"]
    on, notes = ts.effective_features(manifest, {"docs": False})
    assert on == {"mit"}
    assert notes == ["feature docs_extra turned off: it requires docs"]


@pytest.mark.unit
def test_effective_features_rejects_two_conflicting_choices() -> None:
    manifest = ts.parse_manifest(_FEATURES_V3, Path("."), where="t")
    with pytest.raises(ts.ConfigError, match="both on: apache and mit"):
        ts.effective_features(manifest, {"apache": True, "mit": True})


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "message"),
    [
        (_FEATURES_V3.replace('"apache", "gnu"', '"nope"'), "conflicts with 'nope'"),
        (_FEATURES_V3.replace('"apache", "gnu"', '"mit"'), "conflicts with 'mit'"),
        (_FEATURES_V3.replace("manifest_format = 3", "manifest_format = 2"), "conflicts needs"),
        (
            'manifest_format = 3\n[tokens]\n"x" = { key = "k", transform = "camel" }\n',
            "transform must",
        ),
        ('manifest_format = 3\n[tokens]\n"x" = { key = "k", required = "yes" }\n', "required must"),
        ('manifest_format = 3\n[tokens]\n"x" = { key = "k", extra = 1 }\n', "unknown key(s) extra"),
        ('manifest_format = 3\n[tokens]\n"x" = { transform = "snake" }\n', "key must"),
        ('manifest_format = 3\n[tokens]\n"x" = 1\n', "a key name or a table"),
        ('manifest_format = 2\n[tokens]\n"x" = { key = "k" }\n', "tables need manifest_format = 3"),
    ],
)
def test_parse_manifest_rejects_format_3_mistakes(text: str, message: str) -> None:
    with pytest.raises(ts.ConfigError) as excinfo:
        ts.parse_manifest(text, Path("."), where="t")
    assert message in str(excinfo.value)


@pytest.mark.unit
def test_replacements_apply_transforms() -> None:
    manifest = ts.parse_manifest(MANIFEST_V3, Path("."), where="t")
    values = {"project": "My Widget", "github_user": "jane", "holder": "Jane Doe"}
    assert manifest.replacements(values) == {
        "demo_template": "my_widget",
        "demo-template": "my-widget",
        "Octocat": "jane",
        "<HOLDER>": "Jane Doe",
    }
    assert manifest.required_keys == {"github_user"}
    with pytest.raises(ts.ConfigError, match=r"\[values\] project: '1st' gives the snake name"):
        manifest.replacements({**values, "project": "1st"})


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_validate_ok(fx: Fixture) -> None:
    code, out, err = fx.validate()
    assert code == 0, err
    assert "classified" in out
    assert "features: docs (default on), docs_extra (default on)" in out


@pytest.mark.integration
def test_unclassified_file(fx: Fixture) -> None:
    write(fx.template, "stray.txt", "x\n")
    fx.template_commit()
    assert_rejected(fx, "stray.txt: not classified")


@pytest.mark.integration
def test_ambiguous_file(fx: Fixture) -> None:
    fx.set_manifest(MANIFEST.replace('"ci.yml"]', '"ci.yml", "*.yml"]'))
    assert_rejected(fx, "several rules")


@pytest.mark.integration
def test_merge_binary(fx: Fixture) -> None:
    fx.set_manifest(
        MANIFEST.replace(', "logo.png"]', "]").replace('"NOTES.md"]', '"NOTES.md", "logo.png"]')
    )
    assert_rejected(fx, "binary files cannot be `merge`")


@pytest.mark.integration
def test_unbalanced_marker(fx: Fixture) -> None:
    write(fx.template, "ci.yml", "# <template-only>\nx\n")
    fx.template_commit()
    assert_rejected(fx, "never closed")


@pytest.mark.integration
@pytest.mark.parametrize("tag", ["nope", "!nope", "docs|nope"])
def test_undeclared_feature_marker(fx: Fixture, tag: str) -> None:
    fx.set_manifest(MANIFEST.replace("manifest_format = 2", "manifest_format = 3"))
    write(fx.template, "ci.yml", f'# <template-only feature="{tag}">\nx\n# </template-only>\n')
    fx.template_commit()
    assert_rejected(fx, f'feature="{tag}"> names an undeclared feature: nope')


@pytest.mark.integration
def test_path_clash(fx: Fixture) -> None:
    # Ship the template's own GUIDE.md too, and it collides with child/GUIDE.md.
    fx.set_manifest(
        MANIFEST.replace(', "GUIDE.md"]', "]").replace('"ci.yml"]', '"ci.yml", "GUIDE.md"]')
    )
    assert_rejected(fx, "GUIDE.md: shipped from several template files: GUIDE.md, child/GUIDE.md")


@pytest.mark.integration
@pytest.mark.parametrize(
    "entry",
    ['"child" = ""', '"../child/" = ""', '"./child/" = ""', '"child/" = "/abs/"', '"child/" = 1'],
)
def test_bad_paths(fx: Fixture, entry: str) -> None:
    fx.set_manifest(MANIFEST.replace('"child/" = ""', entry))
    assert_rejected(fx, "[paths]")


@pytest.mark.integration
def test_stale_paths_warns(fx: Fixture) -> None:
    fx.set_manifest(MANIFEST.replace('"child/" = ""', '"child/" = ""\n"nowhere/" = "x/"'))
    code, out, err = fx.validate()
    assert code == 0, err
    assert "[paths] 'nowhere/' matches no shipped file" in out


@pytest.mark.integration
def test_requires_unknown(fx: Fixture) -> None:
    fx.set_manifest(MANIFEST.replace('requires = ["docs"]', 'requires = ["nope"]'))
    assert_rejected(fx, "unknown feature")


@pytest.mark.integration
def test_requires_cycle(fx: Fixture) -> None:
    fx.set_manifest(
        MANIFEST.replace(
            'description = "docs site"\n', 'description = "docs site"\nrequires = ["docs_extra"]\n'
        )
    )
    assert_rejected(fx, "cycle")


@pytest.mark.integration
def test_unknown_key(fx: Fixture) -> None:
    fx.set_manifest(MANIFEST + "\n[bogus]\nx = 1\n")
    assert_rejected(fx, "unknown key")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("10", "manifest_format = 10, but this tool reads formats up to 9"),
        ("0", "positive integer"),
        ("true", "positive integer"),
        ('"2"', "positive integer"),
    ],
)
def test_bad_format(fx: Fixture, value: str, message: str) -> None:
    fx.set_manifest(MANIFEST.replace("manifest_format = 2", f"manifest_format = {value}"))
    assert_rejected(fx, message)


@pytest.mark.integration
def test_newer_format_is_refused_before_its_keys(fx: Fixture) -> None:
    # A format-10 manifest with a key this tool has never heard of: the number is what's reported.
    fx.set_manifest(
        MANIFEST.replace("manifest_format = 2", "manifest_format = 10") + "\n[future]\nx = 1\n"
    )
    code, _out, err = fx.validate()
    assert code == 2, err
    assert "reads formats up to 9" in err
    assert "unknown key" not in err


@pytest.mark.integration
def test_format_1_manifest(fx: Fixture) -> None:
    write(fx.template, "template.toml", MANIFEST_V1)
    sh(fx.template, "rm", "-q", "child/GUIDE.md")
    fx.template_commit("format 1")
    code, _out, err = fx.validate()
    assert code == 0, err
    # What format 2 added is refused under format 1.
    fx.set_manifest(MANIFEST_V1 + '\n[paths]\n"child/" = ""\n')
    assert_rejected(fx, "[paths] needs manifest_format = 2")
    fx.set_manifest(MANIFEST_V1)
    write(fx.template, "ci.yml", '# <template-only feature="!docs">\nx\n# </template-only>\n')
    fx.template_commit()
    assert_rejected(fx, 'ci.yml: negated markers (feature="!name") need manifest_format = 2')


@pytest.mark.integration
def test_any_of_markers_need_format_3(fx: Fixture) -> None:
    write(
        fx.template,
        "ci.yml",
        '# <template-only feature="docs|docs_extra">\nx\n# </template-only>\n',
    )
    fx.template_commit()
    assert_rejected(fx, 'ci.yml: any-of markers (feature="a|b") need manifest_format = 3')
    fx.set_manifest(MANIFEST.replace("manifest_format = 2", "manifest_format = 3"))
    code, _out, err = fx.validate()
    assert code == 0, err


@pytest.mark.integration
@pytest.mark.parametrize(
    ("tag", "message"),
    [
        ('holder="!x"', 'negated value markers (key="!value") need manifest_format = 8'),
        (
            'feature="docs" feature="!docs_extra"',
            "markers with two conditions need manifest_format = 8",
        ),
    ],
)
def test_validate_needs_format_8_for_the_new_markers(fx: Fixture, tag: str, message: str) -> None:
    write(fx.template, "ci.yml", f"# <template-only {tag}>\nx\n# </template-only>\n")
    fx.template_commit()
    fx.set_manifest(MANIFEST.replace("manifest_format = 2", "manifest_format = 7"))
    assert_rejected(fx, f"ci.yml: {message}")
    fx.set_manifest(MANIFEST.replace("manifest_format = 2", "manifest_format = 8"))
    code, _out, err = fx.validate()
    assert code == 0, err


@pytest.mark.integration
def test_stale_pattern_warns(fx: Fixture) -> None:
    fx.set_manifest(MANIFEST.replace('"ci.yml"]', '"ci.yml", "nothing.txt"]'))
    code, out, err = fx.validate()
    assert code == 0, err
    assert "'nothing.txt' matches no tracked file" in out


@pytest.mark.integration
def test_check_on_template_itself(fx: Fixture) -> None:
    code, _out, err = run("--template", fx.template, "check", fx.template)
    assert code == 2
    assert "template itself" in err


@pytest.mark.integration
def test_validate_format_3(fx3: Fixture) -> None:
    code, out, err = fx3.validate()
    assert code == 0, err
    assert "license_mit (default on), license_apache (default off)" in out


@pytest.mark.integration
def test_validate_rejects_inconsistent_token_spellings(fx3: Fixture) -> None:
    fx3.set_manifest(MANIFEST_V3.replace('"demo-template" = {', '"Demo-Template" = {'))
    assert_rejected(fx3, "[tokens] 'Demo-Template': rendering the template's own project value")


# ---------------------------------------------------------------------------
# new
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_new_layout(synced: Fixture) -> None:
    fx = synced
    for rel in (
        ".gitignore", "ci.yml", "Makefile", "NOTES.md", "README.md", "LICENSE", "src/part.py",
        "widget.txt", "docs.yml", "docs/index.md", "docs/extra.md", "logo.png", ".template.toml",
        "GUIDE.md",
    ):  # fmt: skip
        assert fx.exists(rel), rel
    for rel in ("template.toml", "tool/sync.py", "tool", "demo-template.txt", "child"):
        assert not fx.exists(rel), rel
    assert (fx.child / ".local").is_dir()
    assert fx.read("GUIDE.md") == "# guide\nsee docs\n"
    assert fx.read("ci.yml") == "name: ci\nrun: make\n"
    assert fx.read("Makefile") == "all:\n\techo widget\n"
    assert fx.read("README.md") == "# widget\n\nSee `<template-only>` for how markers work.\n"
    assert fx.read("LICENSE") == "Copyright Jane\n"
    assert fx.read("docs.yml") == "docs: true\nextra: true\n"
    assert (fx.child / "logo.png").read_bytes() == LOGO
    cfg = tomllib.loads(fx.read(".template.toml"))
    assert cfg["template"]["commit"] == fx.head
    assert cfg["values"] == {"project": "widget", "holder": "Jane"}
    assert cfg["features"] == {"docs": True, "docs_extra": True}
    assert sh(fx.child, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"


@pytest.mark.integration
def test_new_stages_everything(fx: Fixture) -> None:
    code, out, err = fx.new()
    assert code == 0, err
    assert "nothing is committed" in out
    staged = sh(fx.child, "diff", "--cached", "--name-only").split()
    assert ".template.toml" in staged
    assert "widget.txt" in staged
    assert sh(fx.child, "rev-list", "--all").strip() == ""


@pytest.mark.integration
def test_new_refuses_nonempty_target(synced: Fixture) -> None:
    code, _out, err = synced.new()
    assert code == 2
    assert "not an empty directory" in err


@pytest.mark.integration
def test_new_into_empty_git_repo(fx: Fixture) -> None:
    # As left by cloning a repository just created, empty, on GitHub.
    fx.child.mkdir()
    sh(fx.child, "init", "-q")
    sh(fx.child, "remote", "add", "origin", "https://example.invalid/widget.git")
    code, _out, err = fx.new()
    assert code == 0, err
    assert fx.read("LICENSE") == "Copyright Jane\n"
    assert (
        sh(fx.child, "remote", "get-url", "origin").strip() == "https://example.invalid/widget.git"
    )


@pytest.mark.integration
def test_new_refuses_repo_with_history(fx: Fixture) -> None:
    fx.child.mkdir()
    sh(fx.child, "init", "-q")
    sh(fx.child, "commit", "-q", "--allow-empty", "-m", "first")
    code, _out, err = fx.new()
    assert code == 2
    assert "not an empty directory" in err


@pytest.mark.integration
def test_new_feature_off_and_defaults(fx: Fixture) -> None:
    other = fx.dir / "other"
    code, out, err = run("--template", fx.template, "new", other, "-y", "--feature", "docs=false")
    assert code == 0, err
    assert "feature docs_extra turned off" in out
    for rel in ("docs.yml", "docs/index.md", "docs/extra.md"):
        assert not (other / rel).exists(), rel
    assert (other / "GUIDE.md").read_text() == "# guide\nall here\n"
    cfg = tomllib.loads((other / ".template.toml").read_text())
    assert cfg["features"] == {"docs": False, "docs_extra": False}
    # Unset values: project defaults to the directory name, anything else to the placeholder.
    assert cfg["values"] == {"project": "other", "holder": "<HOLDER>"}
    assert (other / "LICENSE").read_text() == "Copyright <HOLDER>\n"


@pytest.mark.integration
def test_new_prompts_for_features(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    other = fx.dir / "other"
    # docs: Enter takes the default (on); docs_extra: an unclear answer is asked again.
    ask = tty(monkeypatch, ["", "maybe", "n"])
    code, _out, err = run(
        "--template", fx.template, "new", other, "--set", "project=other", "--set", "holder=Jane"
    )
    assert code == 0, err
    assert ask.call_count == 3
    assert ask.call_args_list[0].args[0].startswith("docs (docs site) [Y/n]")
    cfg = tomllib.loads((other / ".template.toml").read_text())
    assert cfg["features"] == {"docs": True, "docs_extra": False}


@pytest.mark.integration
def test_new_skips_a_feature_whose_requirement_is_declined(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = fx.dir / "other"
    # docs: no. docs_extra requires docs, so it is never asked.
    ask = tty(monkeypatch, ["n"])
    code, _out, err = run(
        "--template", fx.template, "new", other, "--set", "project=other", "--set", "holder=Jane"
    )
    assert code == 0, err
    assert ask.call_count == 1
    cfg = tomllib.loads((other / ".template.toml").read_text())
    assert cfg["features"] == {"docs": False, "docs_extra": False}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("answers", "asked", "chosen"),
    [
        # Declining config skips secrets, which requires it, and keyring, which
        # requires secrets.
        (["n", ""], ["config", "docs"], {"config": False, "secrets": False, "keyring": False}),
        (["", "", "", ""], ["config", "secrets", "keyring", "docs"], {}),
    ],
)
def test_resolve_features_asks_requirements_first_and_skips_their_dependents(
    monkeypatch: pytest.MonkeyPatch, answers: list[str], asked: list[str], chosen: dict[str, bool]
) -> None:
    # Declared dependents first, so the order asked in can't be declaration order.
    text = (
        'manifest_format = 3\n[features.keyring]\nrequires = ["secrets"]\n'
        '[features.secrets]\nrequires = ["config"]\n[features.config]\n[features.docs]\n'
    )
    manifest = ts.parse_manifest(text, Path("."), where="t")
    ask = tty(monkeypatch, answers)
    result = ts.resolve_features(manifest, {}, yes=False)
    assert [c.args[0].split(" ", 1)[0] for c in ask.call_args_list] == asked
    assert result == {name: chosen.get(name, True) for name in manifest.features}


@pytest.mark.integration
def test_new_refuses_dirty_template(fx: Fixture) -> None:
    write(fx.template, "ci.yml", "changed\n")
    code, _out, err = run("--template", fx.template, "new", fx.dir / "other", "-y")
    assert code == 2
    assert "uncommitted changes" in err


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == "win32", reason="no executable bit on Windows")
def test_new_takes_executable_bit_from_the_index(fx: Fixture) -> None:
    (fx.template / "ci.yml").chmod(0o755)
    fx.template_commit("executable")
    assert sh(fx.template, "ls-files", "-s", "ci.yml").startswith("100755")
    code, _out, err = fx.new()
    assert code == 0, err
    assert (fx.child / "ci.yml").stat().st_mode & 0o100
    assert not (fx.child / "NOTES.md").stat().st_mode & 0o100


@pytest.mark.integration
def test_new_format_3(fx3: Fixture) -> None:
    child = fx3.dir / "widget"
    code, out, err = run(
        "--template", fx3.template, "new", child, "-y",
        "--set", "project=My Widget", "--set", "github_user=jane", "--set", "holder=Jane Doe",
    )  # fmt: skip
    assert code == 0, err
    assert (child / "pkg/my_widget/__init__.py").read_text() == 'NAME = "my-widget"\n'
    assert not (child / "pkg/demo_template").exists()
    assert (child / "README.md").read_text() == (
        "# my-widget\n\nby jane: https://github.com/jane/my-widget\n"
    )
    assert (child / "LICENSE").read_text() == "MIT, Jane Doe\n"
    # Neither alpha nor beta: the any-of block is gone.
    assert '"scripts"' not in (child / "pyproject.toml").read_text()
    cfg = tomllib.loads((child / ".template.toml").read_text())
    assert cfg["values"] == {"github_user": "jane", "holder": "Jane Doe", "project": "My Widget"}
    assert cfg["features"] == {
        "license_mit": True, "license_apache": False, "alpha": False, "beta": False
    }  # fmt: skip
    assert "features on: license_mit" in out


@pytest.mark.integration
def test_new_required_value_has_no_default(fx3: Fixture) -> None:
    code, _out, err = run("--template", fx3.template, "new", fx3.dir / "w", "-y")
    assert code == 2
    assert "github_user has no default: pass --set github_user=VALUE" in err
    assert not (fx3.dir / "w").exists()
    code, _out, err = run(
        "--template", fx3.template, "new", fx3.dir / "w", "-y", "--set", "github_user="
    )
    assert code == 2
    assert "github_user needs a non-empty value" in err


@pytest.mark.integration
def test_new_rejects_a_value_its_transform_cannot_spell(fx3: Fixture) -> None:
    code, _out, err = run(
        "--template", fx3.template, "new", fx3.dir / "w", "-y",
        "--set", "github_user=jane", "--set", "project=1st",
    )  # fmt: skip
    assert code == 2
    assert "project: '1st' gives the snake name '1st'" in err
    assert not (fx3.dir / "w").exists()


@pytest.mark.integration
def test_new_prompts_format_3(fx3: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    child = fx3.dir / "widget"
    # Features first. license_mit: Enter keeps it, so license_apache is never
    # asked. alpha no, beta yes. Then values: github_user is required, so Enter
    # asks again; holder and project take defaults.
    ask = tty(monkeypatch, ["", "n", "y", "", "jane", "", ""])
    code, _out, err = run("--template", fx3.template, "new", child)
    assert code == 0, err
    prompts = [c.args[0] for c in ask.call_args_list]
    assert prompts[0].startswith("license_mit (MIT license) [Y/n]")
    assert not [p for p in prompts if p.startswith("license_apache")]
    assert prompts[1].startswith("alpha [y/N]")
    assert prompts[3:5] == ["github_user (required): ", "github_user (required): "]
    assert '"scripts"' in (child / "pyproject.toml").read_text()
    cfg = tomllib.loads((child / ".template.toml").read_text())
    assert cfg["values"]["project"] == "widget"
    assert cfg["features"] == {
        "license_mit": True, "license_apache": False, "alpha": False, "beta": True
    }  # fmt: skip


@pytest.mark.integration
@pytest.mark.parametrize(
    ("answers", "company"),
    [
        # Features, then values (company, holder). license_mit kept, alpha and
        # beta declined: no file names <COMPANY>.
        (["", "", "", "Jane"], None),
        # alpha ships a file that names it.
        (["", "y", "", "Acme", "Jane"], "Acme"),
        # license_apache's block of LICENSE names it.
        (["n", "y", "", "", "Acme", "Jane"], "Acme"),
    ],
)
def test_new_asks_only_for_values_its_files_use(
    fx3: Fixture, monkeypatch: pytest.MonkeyPatch, answers: list[str], company: str | None
) -> None:
    holder = '"<HOLDER>" = "holder"\n'
    manifest = MANIFEST_V3.replace(holder, f'{holder}"<COMPANY>" = "company"\n')
    apache = "Apache-2.0, <HOLDER>"
    write(fx3.template, "template.toml", manifest)
    write(fx3.template, "LICENSE", FILES_V3["LICENSE"].replace(apache, f"{apache}, <COMPANY>"))
    write(fx3.template, "scripts/alpha.py", "print('<COMPANY>')\n")
    fx3.template_commit()
    ask = tty(monkeypatch, answers)
    code, _out, err = run(
        "--template", fx3.template, "new", fx3.child,
        "--set", "github_user=jane", "--set", "project=widget",
    )  # fmt: skip
    assert code == 0, err
    assert ask.call_count == len(answers)
    asked = [c.args[0] for c in ask.call_args_list]
    assert any(p.startswith("company") for p in asked) is (company is not None)
    # An unasked value keeps its placeholder, as Enter at its prompt would.
    values = tomllib.loads(fx3.read(".template.toml"))["values"]
    assert values["company"] == (company or "<COMPANY>")


@pytest.mark.unit
def test_resolve_values_asks_for_a_required_key_even_when_unused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        'manifest_format = 3\n[tokens]\n"Octocat" = { key = "github_user", required = true }\n'
        '"<HOLDER>" = "holder"\n'
    )
    manifest = ts.parse_manifest(text, Path("."), where="t")
    ask = tty(monkeypatch, ["jane"])
    values = ts.resolve_values(manifest, {}, Path("widget"), yes=False, ask=set())
    assert ask.call_args_list == [mock.call("github_user (required): ")]
    assert values == {"github_user": "jane", "holder": "<HOLDER>"}


@pytest.mark.integration
def test_new_declining_the_default_license_asks_the_next(
    fx3: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = fx3.dir / "widget"
    ask = tty(monkeypatch, ["n", "y", "", ""])
    code, _out, err = run(
        "--template", fx3.template, "new", child, "--set", "github_user=jane",
        "--set", "project=widget", "--set", "holder=Jane",
    )  # fmt: skip
    assert code == 0, err
    assert ask.call_args_list[1].args[0].startswith("license_apache [y/N]")
    assert (child / "LICENSE").read_text() == "Apache-2.0, Jane\n"


@pytest.mark.integration
def test_new_explicit_feature_turns_off_conflicting_default(fx3: Fixture) -> None:
    child = fx3.dir / "widget"
    code, out, err = run(
        "--template", fx3.template, "new", child, "-y", "--set", "github_user=jane",
        "--feature", "license_apache=true",
    )  # fmt: skip
    assert code == 0, err
    assert "feature license_mit turned off: it conflicts with license_apache" in out
    assert (child / "LICENSE").read_text() == "Apache-2.0, <HOLDER>\n"
    assert tomllib.loads((child / ".template.toml").read_text())["features"]["license_mit"] is False


@pytest.mark.integration
def test_new_refuses_two_conflicting_features(fx3: Fixture) -> None:
    code, _out, err = run(
        "--template", fx3.template, "new", fx3.dir / "w", "-y", "--set", "github_user=jane",
        "--feature", "license_apache=true", "--feature", "license_mit=true",
    )  # fmt: skip
    assert code == 2
    assert "conflicting features are both on: license_apache and license_mit" in err


@pytest.mark.integration
@pytest.mark.parametrize(
    ("flags", "kept"), [((), False), (("alpha",), True), (("alpha", "beta"), True)]
)
def test_new_any_of_block(fx3: Fixture, flags: tuple[str, ...], kept: bool) -> None:
    child = fx3.dir / "widget"
    features = [arg for name in flags for arg in ("--feature", f"{name}=true")]
    code, _out, err = run(
        "--template", fx3.template, "new", child, "-y", "--set", "github_user=jane", *features
    )
    assert code == 0, err
    assert ('"scripts"' in (child / "pyproject.toml").read_text()) is kept


# ---------------------------------------------------------------------------
# check / update
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_check_clean(synced: Fixture) -> None:
    code, out, err = synced.check()
    assert code == 0, err
    assert "child pin is current" in out
    assert "0 pending change(s); 0 error(s)" in out


@pytest.mark.integration
def test_check_reads_crlf_child_files_as_lf(synced: Fixture) -> None:
    # A Windows checkout with core.autocrlf: line endings alone are not drift.
    (synced.child / "ci.yml").write_bytes(synced.read("ci.yml").replace("\n", "\r\n").encode())
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out) == {}


@pytest.mark.integration
def test_update_managed_and_merge(synced: Fixture) -> None:
    fx = synced
    fx.edit_template(".gitignore", "out/\n*.log\n")
    fx.edit_template("NOTES.md", "# Notes\n\nline one\n\nline two\n\nline 3\n")
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out) == {".gitignore": "update", "NOTES.md": "update"}
    assert "2 commit(s) behind" in out
    assert fx.check("--strict")[0] == 1

    code, out, err = fx.update()
    assert code == 0, err
    assert fx.read(".gitignore") == "out/\n*.log\n"
    assert "line 3" in fx.read("NOTES.md")
    assert fx.pin() == fx.head
    assert f"-> {fx.head[:7]}" in out
    fx.child_commit()
    code, out, err = fx.check()
    assert code == 0, err
    assert "child pin is current" in out


@pytest.mark.integration
def test_update_records_new_feature(synced: Fixture) -> None:
    fx = synced
    fx.add_lint_feature()
    code, out, err = fx.check()
    assert code == 0, err
    assert "[features] lint is unset, so its default (off) applies" in out
    code, out, err = fx.update()  # not a terminal: takes the default
    assert code == 0, err
    assert "recorded in .template.toml: lint = false" in out
    assert tomllib.loads(fx.read(".template.toml"))["features"]["lint"] is False
    assert not fx.exists("lint.yml")
    fx.child_commit()
    code, out, err = fx.check()
    assert code == 0, err
    assert "lint is unset" not in out


def _name_a_retired_feature(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retire ``old_guide`` and record it in the child's config, as an old child would."""
    monkeypatch.setitem(ts.RETIRED_FEATURES, "old_guide", "the guide is now always included")
    text = fx.read(".template.toml").replace(
        "[features]\n", "[features]\n# the old guide\nold_guide = true\n", 1
    )
    write(fx.child, ".template.toml", text)
    fx.child_commit("name a retired feature")


@pytest.mark.integration
@pytest.mark.regression
def test_check_skips_a_retired_feature(synced: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = synced
    _name_a_retired_feature(fx, monkeypatch)
    code, _out, err = fx.check()
    assert code == 0, err
    assert "unknown key" not in err


@pytest.mark.integration
@pytest.mark.regression
def test_update_removes_a_retired_feature_and_says_why(
    synced: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = synced
    _name_a_retired_feature(fx, monkeypatch)
    code, out, err = fx.update()
    assert code == 0, err
    assert "removed from .template.toml: old_guide (the guide is now always included)" in out
    text = fx.read(".template.toml")
    assert "old_guide" not in text
    assert "# the old guide" not in text
    assert b"\r" not in (fx.child / ".template.toml").read_bytes()


@pytest.mark.unit
def test_without_retired_features_touches_only_the_features_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(ts.RETIRED_FEATURES, "gone", "why")
    text = (
        '[values]\ngone = "a value, not a feature"\n\n'
        "[features]\n"
        + "\n".join(ts.FEATURES_COMMENT)
        + "\n# about gone\ngone = true\nkept = false\n"
    )
    new, removed = ts.without_retired_features(text)
    assert removed == ["gone"]
    assert new == (
        '[values]\ngone = "a value, not a feature"\n\n'
        "[features]\n" + "\n".join(ts.FEATURES_COMMENT) + "\nkept = false\n"
    )


@pytest.mark.unit
def test_no_retired_feature_is_a_live_feature() -> None:
    manifest = ts.load_manifest(Path(__file__).resolve().parent.parent)
    assert set(ts.RETIRED_FEATURES).isdisjoint(manifest.features)


def _retire_lint(fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retire the lint feature and make lint.yml a managed file of every project."""
    monkeypatch.setitem(ts.RETIRED_FEATURES, "lint", "lint.yml is now part of every project")
    fx.set_manifest(MANIFEST.replace('"ci.yml"]', '"ci.yml", "lint.yml"]'))


@pytest.mark.integration
@pytest.mark.regression
def test_update_writes_a_file_of_a_retired_feature_the_project_had_off(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx.add_lint_feature()
    code, _out, err = fx.new()  # lint is off by default
    assert code == 0, err
    fx.child_commit("initial")
    _retire_lint(fx, monkeypatch)
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out)["lint.yml"] == "new"
    code, _out, err = fx.update()
    assert code == 0, err
    assert fx.read("lint.yml") == "lint: true\n"


@pytest.mark.integration
@pytest.mark.regression
def test_update_merges_a_file_of_a_retired_feature_the_project_had_on(
    fx: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx.add_lint_feature()
    code, _out, err = fx.new("--feature", "lint=true")
    assert code == 0, err
    fx.child_commit("initial")
    _retire_lint(fx, monkeypatch)
    fx.edit_template("lint.yml", "lint: strict\n")
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out)["lint.yml"] == "update"


@pytest.mark.integration
@pytest.mark.regression
def test_update_writes_a_file_moved_out_of_a_feature_the_project_has_off(fx: Fixture) -> None:
    code, _out, err = fx.new("--feature", "docs=false")
    assert code == 0, err
    fx.child_commit("initial")
    fx.set_manifest(
        MANIFEST.replace('"ci.yml"]', '"ci.yml", "docs.yml"]').replace(
            'managed = ["docs.yml"]\n', ""
        )
    )
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out)["docs.yml"] == "new"
    code, _out, err = fx.update()
    assert code == 0, err
    assert fx.exists("docs.yml")


@pytest.mark.integration
@pytest.mark.regression
def test_update_writes_a_file_that_was_excluded(synced: Fixture) -> None:
    synced.set_manifest(
        MANIFEST.replace('"tool/**", ', "").replace('"ci.yml"]', '"ci.yml", "tool/sync.py"]')
    )
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out)["tool/sync.py"] == "new"
    code, _out, err = synced.update()
    assert code == 0, err
    assert synced.read("tool/sync.py") == "print('not shipped')\n"


@pytest.mark.integration
def test_child_config_is_written_with_lf(synced: Fixture) -> None:
    # Children commit LF (.gitattributes). Only a Windows run can catch a CRLF write.
    fx = synced
    assert b"\r" not in (fx.child / ".template.toml").read_bytes()
    fx.add_lint_feature()  # update records the new feature, then bumps the pin
    code, _out, err = fx.update()
    assert code == 0, err
    assert b"\r" not in (fx.child / ".template.toml").read_bytes()


@pytest.mark.integration
def test_update_asks_about_new_feature(synced: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = synced
    fx.add_lint_feature()
    ask = tty(monkeypatch, ["y"])
    code, out, err = fx.update()
    assert code == 0, err
    assert ask.call_count == 1
    assert ask.call_args.args[0].startswith("lint (lint config) [y/N]")
    assert "hasn't chosen yet" in out
    assert tomllib.loads(fx.read(".template.toml"))["features"]["lint"] is True
    assert fx.read("lint.yml") == "lint: true\n"


@pytest.mark.integration
def test_update_records_new_feature_off_when_it_conflicts(fx3: Fixture) -> None:
    fx3.child = fx3.dir / "widget"
    code, _out, err = run(
        "--template", fx3.template, "new", fx3.child, "-y", "--set", "github_user=jane",
        "--feature", "license_apache=true",
    )  # fmt: skip
    assert code == 0, err
    fx3.child_commit()
    # The template gains a third license, on by default.
    fx3.set_manifest(
        MANIFEST_V3 + '\n[features.license_gnu]\nconflicts = ["license_mit", "license_apache"]\n'
    )
    code, out, err = fx3.update()
    assert code == 0, err
    assert "recorded in .template.toml: license_gnu = false" in out


@pytest.mark.integration
def test_update_records_new_feature_off_when_its_requirement_is_off(fx: Fixture) -> None:
    code, _out, err = fx.new("--feature", "docs=false")
    assert code == 0, err
    fx.child_commit()
    # The template gains a feature, on by default, that requires docs.
    fx.set_manifest(MANIFEST + '\n[features.docs_search]\nrequires = ["docs"]\n')
    code, out, err = fx.update()  # not a terminal: takes the default
    assert code == 0, err
    assert "recorded in .template.toml: docs_search = false" in out
    assert tomllib.loads(fx.read(".template.toml"))["features"]["docs_search"] is False


@pytest.mark.integration
def test_managed_drift_is_restored(synced: Fixture) -> None:
    synced.edit_child(".gitignore", "out/\nmine/\n")
    code, out, _err = synced.check()
    assert code == 1
    assert statuses(out)[".gitignore"] == "drift"
    code, _out, err = synced.update()
    assert code == 0, err
    assert synced.read(".gitignore") == "out/\n"


@pytest.mark.integration
@pytest.mark.regression
def test_update_writes_the_merge_files_of_a_feature_turned_on(fx: Fixture) -> None:
    code, _out, err = fx.new("--feature", "docs_extra=false")
    assert code == 0, err
    fx.child_commit("initial")
    cfg = fx.read(".template.toml").replace("docs_extra = false", "docs_extra = true")
    fx.edit_child(".template.toml", cfg)
    _code, out, _err = fx.check()
    assert statuses(out)["docs/extra.md"] == "restore"
    code, _out, err = fx.update()
    assert code == 0, err
    assert fx.read("docs/extra.md") == "extra\n"


@pytest.mark.integration
@pytest.mark.regression
def test_update_restores_a_missing_merge_file(synced: Fixture) -> None:
    # A project whose pin moved past a file it never got looks like this too.
    (synced.child / "NOTES.md").unlink()
    synced.child_commit("no notes")
    assert synced.check("--strict")[0] == 1
    code, _out, err = synced.update()
    assert code == 0, err
    assert synced.read("NOTES.md") == FILES["NOTES.md"]


@pytest.mark.integration
def test_override_keeps_a_merge_file_deleted(synced: Fixture) -> None:
    (synced.child / "NOTES.md").unlink()
    synced.edit_child(".template.toml", synced.read(".template.toml") + '"NOTES.md" = "ignore"\n')
    code, out, err = synced.check("--strict")
    assert code == 0, err
    assert statuses(out)["NOTES.md"] == "ignored"
    code, _out, err = synced.update()
    assert code == 0, err
    assert not synced.exists("NOTES.md")


@pytest.mark.integration
def test_merge_keeps_local_edit(synced: Fixture) -> None:
    synced.edit_child("NOTES.md", "# Notes\n\nline ONE\n\nline two\n\nline three\n")
    synced.edit_template("NOTES.md", "# Notes\n\nline one\n\nline two\n\nline THREE\n")
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out)["NOTES.md"] == "merged"
    code, _out, err = synced.update()
    assert code == 0, err
    assert synced.read("NOTES.md") == "# Notes\n\nline ONE\n\nline two\n\nline THREE\n"


@pytest.mark.integration
def test_merge_local_only_is_not_drift(synced: Fixture) -> None:
    synced.edit_child("NOTES.md", "# Notes\n\nmine\n")
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out)["NOTES.md"] == "local"
    synced.update()
    assert synced.read("NOTES.md") == "# Notes\n\nmine\n"


@pytest.mark.integration
def test_format_bump_keeps_reading_the_pin(fx: Fixture) -> None:
    # A child pinned under format 1. The bump to 2 lands with ci.yml's removal, and only
    # the manifest at the pin knows ci.yml was managed -- so that manifest must stay readable.
    write(fx.template, "template.toml", MANIFEST_V1)
    sh(fx.template, "rm", "-q", "child/GUIDE.md")
    fx.template_commit("format 1")
    code, _out, err = fx.new()
    assert code == 0, err
    fx.child_commit()
    write(fx.template, "template.toml", MANIFEST.replace(', "ci.yml"]', "]"))
    write(fx.template, "child/GUIDE.md", FILES["child/GUIDE.md"])
    sh(fx.template, "rm", "-q", "ci.yml")
    fx.template_commit("format 2")
    code, out, err = fx.check()
    assert code == 0, err
    assert "no readable" not in out
    assert statuses(out) == {"ci.yml": "delete", "child/GUIDE.md": "new"}


@pytest.mark.integration
def test_mapped_path(synced: Fixture) -> None:
    fx = synced
    fx.edit_template("GUIDE.md", "# the template's guide, reworded\n")
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out) == {}
    fx.edit_template("child/GUIDE.md", FILES["child/GUIDE.md"].replace("# guide", "# Guide"))
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out) == {"child/GUIDE.md": "update"}
    assert "child/GUIDE.md -> GUIDE.md" in out
    code, _out, err = fx.update()
    assert code == 0, err
    assert fx.read("GUIDE.md") == "# Guide\nsee docs\n"
    assert not fx.exists("child")


@pytest.mark.integration
def test_template_only_edits_are_invisible(synced: Fixture) -> None:
    synced.edit_template(
        "Makefile",
        "all:\n\techo demo-template\n"
        "# <template-only>\ntemplate-y:\n\techo y\n# </template-only>\n",
    )
    code, out, err = synced.check()
    assert code == 0, err
    assert "Makefile" not in statuses(out)


@pytest.mark.integration
def test_conflict_cycle(synced: Fixture) -> None:
    fx = synced
    fx.edit_child("NOTES.md", "# Notes\n\nline one\n\nchild two\n\nline three\n")
    fx.edit_template("NOTES.md", "# Notes\n\nline one\n\ntemplate two\n\nline three\n")
    old_pin = fx.pin()
    code, out, _err = fx.update()
    assert code == 1
    assert statuses(out)["NOTES.md"] == "conflict"
    notes = fx.read("NOTES.md")
    assert "<<<<<<< yours" in notes
    assert (
        f"||||||| template@{old_pin[:7]}" in notes
    )  # --diff3: the base is labelled with the old pin
    assert f">>>>>>> template@{fx.head[:7]}" in notes
    assert fx.pin() == fx.head
    fx.child_commit("conflicted")
    code, out, _err = fx.check()
    assert code == 1
    assert statuses(out)["NOTES.md"] == "markers"
    code, _out, err = fx.update()
    assert code == 2
    assert "resolve the conflict markers" in err
    fx.edit_child("NOTES.md", "# Notes\n\nline one\n\nboth two\n\nline three\n")
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out)["NOTES.md"] == "local"


@pytest.mark.integration
def test_new_and_seed_files(synced: Fixture) -> None:
    fx = synced
    write(fx.template, "template.toml", MANIFEST.replace('"ci.yml"]', '"ci.yml", "extra.yml"]'))
    write(fx.template, "extra.yml", "extra: 1\n")
    write(fx.template, "src/other.py", "print(2)\n")
    fx.template_commit()
    code, out, err = fx.check()
    assert code == 0, err
    assert statuses(out) == {"extra.yml": "new", "src/other.py": "seed-available"}
    assert fx.check("--strict")[0] == 1
    code, _out, err = fx.update("--seed")
    assert code == 0, err
    assert fx.read("extra.yml") == "extra: 1\n"
    assert fx.read("src/other.py") == "print(2)\n"


@pytest.mark.integration
def test_seed_offer_closes_with_the_pin(synced: Fixture) -> None:
    synced.edit_template("src/other.py", "print(2)\n")
    code, _out, err = synced.update()
    assert code == 0, err
    assert not synced.exists("src/other.py")
    synced.child_commit()
    code, out, err = synced.check()
    assert code == 0, err
    assert "src/other.py" not in out


@pytest.mark.integration
def test_delete_upstream(synced: Fixture) -> None:
    write(synced.template, "template.toml", MANIFEST.replace(', "ci.yml"]', "]"))
    sh(synced.template, "rm", "-q", "ci.yml")
    synced.template_commit("drop ci")
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out)["ci.yml"] == "delete"
    code, _out, err = synced.update()
    assert code == 0, err
    assert not synced.exists("ci.yml")


@pytest.mark.integration
def test_delete_upstream_but_edited_locally(synced: Fixture) -> None:
    synced.edit_child("ci.yml", "name: ci\nrun: make mine\n")
    write(synced.template, "template.toml", MANIFEST.replace(', "ci.yml"]', "]"))
    sh(synced.template, "rm", "-q", "ci.yml")
    synced.template_commit("drop ci")
    code, out, _err = synced.check()
    assert code == 1
    assert statuses(out)["ci.yml"] == "drift"
    synced.update()
    assert synced.exists("ci.yml")


@pytest.mark.integration
def test_overrides(synced: Fixture) -> None:
    cfg = synced.read(".template.toml") + '".gitignore" = "merge"\n"ci.yml" = "ignore"\n'
    synced.edit_child(".template.toml", cfg, commit=False)
    synced.edit_child(".gitignore", "out/\nmine/\n", commit=False)
    synced.edit_child("ci.yml", "whatever\n")
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out) == {".gitignore": "local", "ci.yml": "ignored"}


@pytest.mark.integration
def test_feature_requires_propagates(synced: Fixture) -> None:
    cfg = synced.read(".template.toml").replace("docs = true", "docs = false")
    synced.edit_child(".template.toml", cfg)
    code, out, err = synced.check("--all")
    assert code == 0, err
    assert "note: feature docs_extra turned off: it requires docs" in out
    for rel in ("docs.yml", "docs/index.md", "docs/extra.md"):
        assert rel not in statuses(out)


@pytest.mark.integration
def test_update_refuses_dirty_child(synced: Fixture) -> None:
    synced.edit_child("NOTES.md", "dirty\n", commit=False)
    code, _out, err = synced.update()
    assert code == 2
    assert "uncommitted changes" in err
    code, _out, err = synced.update("--force")
    assert code == 0, err


@pytest.mark.integration
def test_update_refuses_dirty_template_but_check_warns(synced: Fixture) -> None:
    write(synced.template, "ci.yml", "changed\n")
    code, out, err = synced.check()
    assert code == 0, err  # the working-tree change reads as a pending update
    assert statuses(out)["ci.yml"] == "update"
    assert "warning: template has uncommitted changes" in err
    code, _out, err = synced.update()
    assert code == 2
    assert "uncommitted changes" in err


@pytest.mark.integration
def test_check_without_config(synced: Fixture) -> None:
    (synced.child / ".template.toml").unlink()
    code, _out, err = synced.check()
    assert code == 2
    assert "no .template.toml or .local/.template.toml" in err
    assert "[template]" in err
    assert "project = " in err


@pytest.mark.integration
def test_config_in_local(synced: Fixture) -> None:
    fx = synced
    # Untracked in .local/, so the project's history holds nothing of the sync's.
    write(fx.child, ".git/info/exclude", ".local/\n")  # the fixture's .gitignore doesn't
    sh(fx.child, "rm", "-q", "--cached", ".template.toml")
    (fx.child / ".template.toml").rename(fx.child / ".local/.template.toml")
    fx.child_commit("keep the config local")
    fx.add_lint_feature()
    fx.edit_template(".gitignore", "out/\n*.log\n")
    code, out, err = fx.update()
    assert code == 0, err
    assert "recorded in .local/.template.toml: lint = false" in out
    assert tomllib.loads(fx.read(".local/.template.toml"))["features"]["lint"] is False
    assert fx.pin() == fx.head
    assert not fx.exists(".template.toml")
    assert sh(fx.child, "status", "--porcelain").split() == ["M", ".gitignore"]


@pytest.mark.integration
def test_root_config_wins_over_local(synced: Fixture) -> None:
    write(synced.child, ".local/.template.toml", "not toml [\n")
    code, out, err = synced.check()
    assert code == 0, err
    assert "note: .local/.template.toml is not read: .template.toml takes precedence" in out


@pytest.mark.integration
def test_check_rejects_bad_config(synced: Fixture) -> None:
    synced.edit_child(
        ".template.toml", synced.read(".template.toml").replace("holder = ", "holdr = ")
    )
    code, _out, err = synced.check()
    assert code == 2
    assert "missing holder" in err


@pytest.mark.integration
def test_submodule(synced: Fixture) -> None:
    fx = synced
    lib = fx.dir / "lib"
    lib.mkdir()
    sh(lib, "init", "-q")
    write(lib, "lib.py", "x\n")
    sha = commit_all(lib, "lib")
    sh(fx.template, "submodule", "--quiet", "add", lib.as_posix(), "vendor/lib")
    fx.template_commit("submodule")
    other = fx.dir / "other"
    code, out, err = run("--template", fx.template, "new", other, "-y")
    assert code == 0, err
    assert f"submodule vendor/lib @ {sha[:7]}" in out
    assert (other / ".gitmodules").read_text() == (fx.template / ".gitmodules").read_text()
    assert (other / "vendor/lib/lib.py").exists()
    index = sh(other, "ls-files", "-s", "vendor/lib")
    assert "160000" in index
    assert sha in index
    # Nothing committed yet: the submodule is staged, not missing.
    code, out, err = run("--template", fx.template, "check", other, "--all")
    assert code == 0, err
    assert f"submodule vendor/lib: in sync at {sha[:7]}" in out
    commit_all(other, "initial")
    code, out, err = run("--template", fx.template, "check", other, "--all")
    assert code == 0, err
    assert f"submodule vendor/lib: in sync at {sha[:7]}" in out
    # Created without submodules, it really is missing, and check says how to add it.
    bare = fx.dir / "bare"
    code, _out, err = run("--template", fx.template, "new", bare, "-y", "--no-submodules")
    assert code == 0, err
    code, out, err = run("--template", fx.template, "check", bare)
    assert code == 0, err
    assert "submodule vendor/lib: not in the child (git submodule add " in out


# ---------------------------------------------------------------------------
# Token formats and aliases: one version value, many spellings
# ---------------------------------------------------------------------------

VERSION_TOKENS = """\
"3.14" = { key = "python", aliases = { all-supported = "3.11" } }
"==3.14.*" = { key = "python", format = "=={}.*", aliases = { all-supported = ">=3.11" } }
[tokens.'python: ["3.14"]']
key = "python"
format = 'python: ["{}"]'
aliases = { all-supported = 'python: ["3.11", "3.12", "3.13", "3.14"]' }
"""
MANIFEST_VERSIONS = f"""\
manifest_format = 3
exclude = ["template.toml"]

[tokens]
{VERSION_TOKENS}
[base]
managed = ["ci.yml", ".python-version"]
merge = ["pyproject.toml"]
"""
FILES_VERSIONS = {
    "ci.yml": 'name: ci\nmatrix:\n  python: ["3.14"]\nrun: test\n',
    ".python-version": "3.14\n",
    "pyproject.toml": (
        '[project]\nrequires-python = "==3.14.*"\n\n[tool.mypy]\npython_version = "3.14"\n'
    ),
}


@pytest.fixture
def fxv(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_VERSIONS, FILES_VERSIONS)


@pytest.mark.unit
def test_token_render_and_unformat() -> None:
    token = ts.Token("python", format="=={}.*", aliases={"all-supported": ">=3.11"})
    assert token.render("3.13") == "==3.13.*"
    assert token.render("all-supported") == ">=3.11"
    assert token.unformat("==3.14.*") == "3.14"
    assert token.unformat("3.14") is None
    assert ts.Token("project", transform="kebab", format="pkg-{}").render("My App") == "pkg-my-app"
    assert ts.Token("python").unformat("3.14") == "3.14"


@pytest.mark.unit
def test_placeholder_values_unformat_the_first_literal() -> None:
    text = 'manifest_format = 3\n[tokens]\n"==3.14.*" = { key = "python", format = "=={}.*" }\n'
    manifest = ts.parse_manifest(text, Path("."), where="t")
    assert manifest.placeholder_values() == {"python": "3.14"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('"x" = { key = "k", format = "no placeholder" }', "format must be a string"),
        ('"x" = { key = "k", format = "{}{}" }', "format must be a string"),
        ('"x" = { key = "k", aliases = ["a"] }', "aliases must be a table"),
        ('"x" = { key = "k", aliases = { a = 1 } }', "aliases must be a table"),
    ],
)
def test_parse_manifest_rejects_bad_formats_and_aliases(entry: str, message: str) -> None:
    with pytest.raises(ts.ConfigError, match=message):
        ts.parse_manifest(f"manifest_format = 3\n[tokens]\n{entry}\n", Path("."), where="t")


@pytest.mark.integration
def test_validate_versions(fxv: Fixture) -> None:
    code, _out, err = fxv.validate()
    assert code == 0, err


@pytest.mark.integration
def test_validate_rejects_a_literal_that_is_not_a_rendering(fxv: Fixture) -> None:
    fxv.set_manifest(MANIFEST_VERSIONS.replace('"==3.14.*" = {', '"==3.13.*" = {'))
    assert_rejected(fxv, "[tokens] '==3.13.*': rendering the template's own python value")


@pytest.mark.integration
def test_validate_rejects_aliases_missing_from_one_spelling(fxv: Fixture) -> None:
    fxv.set_manifest(
        MANIFEST_VERSIONS.replace(
            '"3.14" = { key = "python", aliases = { all-supported = "3.11" } }',
            '"3.14" = { key = "python" }',
        )
    )
    assert_rejected(fxv, "[tokens] '3.14': no aliases all-supported")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("value", "python_version", "requires", "matrix"),
    [
        (None, "3.14", "==3.14.*", '["3.14"]'),
        ("3.12", "3.12", "==3.12.*", '["3.12"]'),
        ("all-supported", "3.11", ">=3.11", '["3.11", "3.12", "3.13", "3.14"]'),
    ],
)
def test_new_versions(
    fxv: Fixture, value: str | None, python_version: str, requires: str, matrix: str
) -> None:
    extra = ("--set", f"python={value}") if value else ()
    code, _out, err = run("--template", fxv.template, "new", fxv.child, "-y", *extra)
    assert code == 0, err
    assert fxv.read(".python-version") == f"{python_version}\n"
    assert fxv.read("pyproject.toml") == (
        f'[project]\nrequires-python = "{requires}"\n\n'
        f'[tool.mypy]\npython_version = "{python_version}"\n'
    )
    assert f"  python: {matrix}\n" in fxv.read("ci.yml")
    assert tomllib.loads(fxv.read(".template.toml"))["values"] == {"python": value or "3.14"}


@pytest.mark.integration
def test_new_prompt_names_the_aliases(fxv: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    ask = tty(monkeypatch, ["3.13"])
    code, _out, err = run("--template", fxv.template, "new", fxv.child)
    assert code == 0, err
    assert ask.call_args.args[0] == "python (or all-supported) [3.14]: "
    assert fxv.read(".python-version") == "3.13\n"


@pytest.mark.integration
def test_update_across_a_version_bump_keeps_the_pinned_version(fxv: Fixture) -> None:
    # A project pinned to 3.12. The template moves to 3.15 and changes another line
    # of the managed ci.yml in the same commit: the pin's text must be rendered with
    # the pin's tokens, or the project's ci.yml would read as edited (drift).
    code, _out, err = run(
        "--template", fxv.template, "new", fxv.child, "-y", "--set", "python=3.12"
    )
    assert code == 0, err
    fxv.child_commit()
    fxv.set_manifest(MANIFEST_VERSIONS.replace("3.14", "3.15"))
    for rel, text in FILES_VERSIONS.items():
        write(fxv.template, rel, text.replace("3.14", "3.15").replace("run: test", "run: test -x"))
    fxv.template_commit("python 3.15")
    code, out, err = fxv.check()
    assert code == 0, err
    assert statuses(out) == {"ci.yml": "update"}
    code, _out, err = fxv.update()
    assert code == 0, err
    assert fxv.read("ci.yml") == 'name: ci\nmatrix:\n  python: ["3.12"]\nrun: test -x\n'
    assert fxv.read(".python-version") == "3.12\n"


# The same template, but its own value is all-supported: each literal is its
# alias text.
MATRIX_ALL = '["3.11", "3.12", "3.13", "3.14"]'
MANIFEST_ALL_SUPPORTED = f"""\
manifest_format = 3
exclude = ["template.toml"]

[tokens]
"3.11" = {{ key = "python", aliases = {{ all-supported = "3.11" }} }}
">=3.11" = {{ key = "python", format = "=={{}}.*", aliases = {{ all-supported = ">=3.11" }} }}
[tokens.'python: {MATRIX_ALL}']
key = "python"
format = 'python: ["{{}}"]'
aliases = {{ all-supported = 'python: {MATRIX_ALL}' }}

[base]
managed = ["ci.yml", ".python-version"]
merge = ["pyproject.toml"]
"""
FILES_ALL_SUPPORTED = {
    "ci.yml": f"name: ci\nmatrix:\n  python: {MATRIX_ALL}\nrun: test\n",
    ".python-version": "3.11\n",
    "pyproject.toml": (
        '[project]\nrequires-python = ">=3.11"\n\n[tool.mypy]\npython_version = "3.11"\n'
    ),
}


@pytest.fixture
def fxa(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_ALL_SUPPORTED, FILES_ALL_SUPPORTED)


@pytest.mark.unit
def test_placeholder_values_name_the_alias_a_literal_spells() -> None:
    manifest = ts.parse_manifest(MANIFEST_ALL_SUPPORTED, Path("."), where="t")
    assert manifest.placeholder_values() == {"python": "all-supported"}


@pytest.mark.integration
def test_validate_an_all_supported_template(fxa: Fixture) -> None:
    code, _out, err = fxa.validate()
    assert code == 0, err


@pytest.mark.integration
@pytest.mark.parametrize(
    ("value", "python_version", "requires", "matrix"),
    [
        (None, "3.11", ">=3.11", MATRIX_ALL),
        ("3.13", "3.13", "==3.13.*", '["3.13"]'),
    ],
)
def test_new_from_an_all_supported_template(
    fxa: Fixture, value: str | None, python_version: str, requires: str, matrix: str
) -> None:
    extra = ("--set", f"python={value}") if value else ()
    code, _out, err = run("--template", fxa.template, "new", fxa.child, "-y", *extra)
    assert code == 0, err
    assert fxa.read(".python-version") == f"{python_version}\n"
    assert fxa.read("pyproject.toml") == (
        f'[project]\nrequires-python = "{requires}"\n\n'
        f'[tool.mypy]\npython_version = "{python_version}"\n'
    )
    assert f"  python: {matrix}\n" in fxa.read("ci.yml")
    values = tomllib.loads(fxa.read(".template.toml"))["values"]
    assert values == {"python": value or "all-supported"}


@pytest.mark.integration
def test_new_prompt_leaves_the_default_out_of_the_aliases(
    fxa: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = tty(monkeypatch, [""])
    code, _out, err = run("--template", fxa.template, "new", fxa.child)
    assert code == 0, err
    assert ask.call_args.args[0] == "python [all-supported]: "
    assert fxa.read(".python-version") == "3.11\n"


@pytest.mark.integration
@pytest.mark.regression
@pytest.mark.parametrize("value", ["3.14", "3.12", "all-supported"])
def test_update_when_the_template_becomes_all_supported(fxv: Fixture, value: str) -> None:
    # Projects made while the template pinned the newest version keep their own
    # value when the template switches to all-supported literals: no file changes.
    code, _out, err = run(
        "--template", fxv.template, "new", fxv.child, "-y", "--set", f"python={value}"
    )
    assert code == 0, err
    fxv.child_commit()
    before = {rel: fxv.read(rel) for rel in FILES_VERSIONS}
    fxv.set_manifest(MANIFEST_ALL_SUPPORTED)
    for rel, text in FILES_ALL_SUPPORTED.items():
        write(fxv.template, rel, text)
    fxv.template_commit("all-supported")
    code, out, err = fxv.check()
    assert code == 0, err
    assert set(statuses(out).values()) <= {"ok"}
    code, _out, err = fxv.update()
    assert code == 0, err
    assert {rel: fxv.read(rel) for rel in FILES_VERSIONS} == before


# ---------------------------------------------------------------------------
# Value markers: blocks kept by a project's value (format 5)
# ---------------------------------------------------------------------------

# The versions template in format 5, with a setting that only projects on its own
# Python, or on every supported one, get.
MANIFEST_VALUE_MARKERS = MANIFEST_VERSIONS.replace("manifest_format = 3", "manifest_format = 5")
BUILD_FIX = "[tool.build]\nfix = true\n"
PYPROJECT_VALUE_BLOCK = (
    '[project]\nrequires-python = "==3.14.*"\n\n'
    f'# <template-only python="3.14|all-supported">\n{BUILD_FIX}# </template-only>\n\n'
    '[tool.mypy]\npython_version = "3.14"\n'
)
FILES_VALUE_MARKERS = {**FILES_VERSIONS, "pyproject.toml": PYPROJECT_VALUE_BLOCK}


@pytest.fixture
def fxm(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_VALUE_MARKERS, FILES_VALUE_MARKERS)


@pytest.mark.integration
def test_validate_value_markers(fxm: Fixture) -> None:
    code, _out, err = fxm.validate()
    assert code == 0, err


@pytest.mark.integration
def test_value_markers_need_format_5(fxm: Fixture) -> None:
    fxm.set_manifest(MANIFEST_VALUE_MARKERS.replace("manifest_format = 5", "manifest_format = 4"))
    assert_rejected(fxm, 'pyproject.toml: value markers (key="value") need manifest_format = 5')


@pytest.mark.integration
def test_validate_rejects_a_value_marker_naming_no_token_key(fxm: Fixture) -> None:
    fxm.edit_template("pyproject.toml", PYPROJECT_VALUE_BLOCK.replace("python=", "pythn="))
    assert_rejected(fxm, "names an undeclared value key: pythn")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("value", "kept"), [(None, True), ("3.12", False), ("all-supported", True)]
)
def test_new_keeps_a_value_block_only_for_the_listed_values(
    fxm: Fixture, value: str | None, kept: bool
) -> None:
    extra = ("--set", f"python={value}") if value else ()
    code, _out, err = run("--template", fxm.template, "new", fxm.child, "-y", *extra)
    assert code == 0, err
    text = fxm.read("pyproject.toml")
    assert (BUILD_FIX in text) is kept
    assert "template-only" not in text
    assert "\n\n\n" not in text  # a dropped block leaves one blank line, not two


@pytest.mark.integration
@pytest.mark.parametrize(("value", "kept"), [(None, True), ("3.12", False)])
def test_update_drops_a_block_that_gains_a_value_marker(
    fxv: Fixture, value: str | None, kept: bool
) -> None:
    # The setting first ships to every project. Then the template ties it to its
    # own Python: a project on another version loses it at its next update.
    unmarked = re.sub(r"# </?template-only.*\n", "", PYPROJECT_VALUE_BLOCK)
    fxv.edit_template("pyproject.toml", unmarked)
    extra = ("--set", f"python={value}") if value else ()
    code, _out, err = run("--template", fxv.template, "new", fxv.child, "-y", *extra)
    assert code == 0, err
    fxv.child_commit()
    assert BUILD_FIX in fxv.read("pyproject.toml")
    write(fxv.template, "template.toml", MANIFEST_VALUE_MARKERS)
    write(fxv.template, "pyproject.toml", PYPROJECT_VALUE_BLOCK)
    fxv.template_commit("tie the setting to python 3.14")
    code, _out, err = fxv.update()
    assert code == 0, err
    assert (BUILD_FIX in fxv.read("pyproject.toml")) is kept


@pytest.mark.integration
def test_new_asks_for_a_key_only_a_value_marker_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No python literal ships, so only the marker makes new ask for python. The
    # block's own tokens are asked for too: new asks before it knows the answer.
    manifest = (
        'manifest_format = 5\nexclude = ["template.toml"]\n\n[tokens]\n'
        '"3.14" = "python"\n"<HOLDER>" = "holder"\n\n[base]\nmanaged = ["notes.txt"]\n'
    )
    notes = 'top\n# <template-only python="3.14">\nby <HOLDER>\n# </template-only>\n'
    fx = Fixture(tmp_path, manifest, {"notes.txt": notes})
    ask = tty(monkeypatch, ["Jane", "3.13"])
    code, _out, err = run("--template", fx.template, "new", fx.child)
    assert code == 0, err
    assert [c.args[0].split(" ", 1)[0] for c in ask.call_args_list] == ["holder", "python"]
    assert fx.read("notes.txt") == "top\n"


# ---------------------------------------------------------------------------
# Tokens limited to files (format 7)
# ---------------------------------------------------------------------------

# The bare version is replaced only in .python-version. Elsewhere it means the
# Python version only in a longer form that has its own token.
LIMITED_TOKENS = """\
[tokens."3.14"]
key = "python"
aliases = { all-supported = "3.11" }
files = [".python-version"]
exempt = ['"idna>=3.14"']

[tokens."==3.14.*"]
key = "python"
format = "=={}.*"
aliases = { all-supported = ">=3.11" }

[tokens.'python_version = "3.14"']
key = "python"
format = 'python_version = "{}"'
aliases = { all-supported = 'python_version = "3.11"' }
"""
MANIFEST_LIMITED = f"""\
manifest_format = 7
exclude = ["template.toml"]

{LIMITED_TOKENS}
[base]
managed = [".python-version"]
merge = ["pyproject.toml"]
"""
PYPROJECT_LIMITED = (
    '[project]\nrequires-python = "==3.14.*"\ndependencies = [\n    "idna>=3.14",\n]\n\n'
    '[tool.mypy]\npython_version = "3.14"\n'
)
FILES_LIMITED = {".python-version": "3.14\n", "pyproject.toml": PYPROJECT_LIMITED}


@pytest.fixture
def fxl(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_LIMITED, FILES_LIMITED)


@pytest.mark.unit
def test_limited_token_files_are_parsed() -> None:
    manifest = ts.parse_manifest(MANIFEST_LIMITED, Path("."), where="t")
    assert manifest.tokens["3.14"].files == (".python-version",)
    assert manifest.tokens["==3.14.*"].files == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fmt", "files", "message"),
    [
        (6, '[".python-version"]', "files needs manifest_format = 7"),
        (7, "[]", "files must be a non-empty list of non-empty strings"),
        (7, '[""]', "files must be a non-empty list of non-empty strings"),
        (7, '".python-version"', "files must be a non-empty list of non-empty strings"),
    ],
)
def test_limited_token_files_rejects_mistakes(fmt: int, files: str, message: str) -> None:
    text = f'manifest_format = {fmt}\n[tokens."3.14"]\nkey = "python"\nfiles = {files}\n'
    with pytest.raises(ts.ConfigError, match=re.escape(message)):
        ts.parse_manifest(text, Path("."), where="t")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("files", "path", "applies"),
    [
        ((), "any/file.txt", True),
        ((".python-version",), ".python-version", True),
        ((".python-version",), "pyproject.toml", False),
        ((".python-version",), "sub/.python-version", False),
        (("docs/*.md",), "docs/a.md", True),
        (("docs/*.md",), "docs/sub/a.md", False),
    ],
)
def test_limited_token_applies_in(files: tuple[str, ...], path: str, applies: bool) -> None:
    assert ts.Token("python", files=files).applies_in(path) is applies


@pytest.mark.unit
def test_limited_token_replacements_in() -> None:
    manifest = ts.parse_manifest(MANIFEST_LIMITED, Path("."), where="t")
    replacements = manifest.replacements({"python": "3.12"})
    assert manifest.replacements_in(replacements, ".python-version")["3.14"] == "3.12"
    in_pyproject = manifest.replacements_in(replacements, "pyproject.toml")
    assert "3.14" not in in_pyproject
    assert in_pyproject["==3.14.*"] == "==3.12.*"


@pytest.mark.unit
def test_limited_token_never_renames_a_path() -> None:
    manifest = ts.parse_manifest(MANIFEST_LIMITED, Path("."), where="t")
    replacements = manifest.replacements({"python": "3.12"})
    assert ts.map_path("notes/3.14/a.txt", manifest, replacements) == "notes/3.14/a.txt"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("value", "dev", "requires"),
    [
        (None, "3.14", "==3.14.*"),
        ("3.12", "3.12", "==3.12.*"),
        ("all-supported", "3.11", ">=3.11"),
    ],
)
def test_limited_token_new(fxl: Fixture, value: str | None, dev: str, requires: str) -> None:
    extra = ("--set", f"python={value}") if value else ()
    code, _out, err = run("--template", fxl.template, "new", fxl.child, "-y", *extra)
    assert code == 0, err
    assert fxl.read(".python-version") == f"{dev}\n"
    # The idna floor holds the bare literal outside .python-version: left as written.
    assert fxl.read("pyproject.toml") == PYPROJECT_LIMITED.replace(
        '"==3.14.*"', f'"{requires}"'
    ).replace('python_version = "3.14"', f'python_version = "{dev}"')


@pytest.mark.integration
@pytest.mark.parametrize("hand_fixed", [False, True])
def test_limited_token_update_restores_what_an_unlimited_token_rewrote(
    tmp_path: Path, hand_fixed: bool
) -> None:
    # A project made while the bare literal was replaced in every file got the
    # wrong floor. Once the template limits the token, the project's next update
    # brings the floor back, whether its copy is untouched or was fixed by hand.
    unlimited = re.sub(r"^(files|exempt) = .*\n", "", MANIFEST_LIMITED, flags=re.MULTILINE)
    fx = Fixture(
        tmp_path, unlimited.replace("manifest_format = 7", "manifest_format = 6"), FILES_LIMITED
    )
    code, _out, err = run("--template", fx.template, "new", fx.child, "-y", "--set", "python=3.12")
    assert code == 0, err
    assert '"idna>=3.12"' in fx.read("pyproject.toml")
    fx.child_commit()
    if hand_fixed:
        fixed = fx.read("pyproject.toml").replace('"idna>=3.12"', '"idna>=3.14"')
        fx.edit_child("pyproject.toml", fixed)
    fx.set_manifest(MANIFEST_LIMITED)
    code, _out, err = fx.update()
    assert code == 0, err
    text = fx.read("pyproject.toml")
    assert '"idna>=3.14"' in text
    assert 'python_version = "3.12"' in text
    assert "<<<<<<<" not in text
    assert fx.read(".python-version") == "3.12\n"


@pytest.mark.unit
def test_limited_token_exempt_is_parsed() -> None:
    manifest = ts.parse_manifest(MANIFEST_LIMITED, Path("."), where="t")
    assert manifest.tokens["3.14"].exempt == ('"idna>=3.14"',)
    assert manifest.tokens["==3.14.*"].exempt == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fmt", "lines", "message"),
    [
        (6, "exempt = ['x 3.14']", "exempt needs manifest_format = 7"),
        (7, "exempt = ['x 3.14']", "exempt needs files"),
        (
            7,
            'files = [".python-version"]\nexempt = "x 3.14"',
            "exempt must be a list of non-empty strings",
        ),
        # After a Python bump renames the token, an exempt text still on the old
        # version is stale: it no longer holds the literal.
        (
            7,
            'files = [".python-version"]\nexempt = [\'"idna>=3.13"\']',
            "exempt text '\"idna>=3.13\"' does not hold the literal",
        ),
    ],
)
def test_limited_token_exempt_rejects_mistakes(fmt: int, lines: str, message: str) -> None:
    text = f'manifest_format = {fmt}\n[tokens."3.14"]\nkey = "python"\n{lines}\n'
    with pytest.raises(ts.ConfigError, match=re.escape(message)):
        ts.parse_manifest(text, Path("."), where="t")


@pytest.mark.unit
def test_shippable_lines() -> None:
    text = (
        "a\n# <template-only>\nb\n# </template-only>\n"
        '# <template-only feature="x">\nc\n# </template-only>\nd'
    )
    assert ts.shippable_lines(text) == [(1, "a"), (6, "c"), (8, "d")]


@pytest.mark.integration
def test_limited_token_validate_ok(fxl: Fixture) -> None:
    code, out, err = fxl.validate()
    assert code == 0, err
    assert "warning:" not in out


@pytest.mark.integration
def test_limited_token_validate_rejects_a_stray_literal(fxl: Fixture) -> None:
    stray = PYPROJECT_LIMITED.replace(
        '    "idna>=3.14",\n', '    "idna>=3.14",\n    "foo>=3.14",\n'
    )
    fxl.edit_template("pyproject.toml", stray)
    assert_rejected(fxl, "pyproject.toml:5: '3.14' is replaced only in .python-version")


@pytest.mark.integration
def test_limited_token_validate_skips_text_no_project_gets(fxl: Fixture) -> None:
    # A value marker holds the literal, and so does an untagged block: no project
    # gets either line.
    fxl.edit_template(
        "pyproject.toml",
        PYPROJECT_LIMITED
        + '\n# <template-only python="3.14|all-supported">\n[tool.build]\n# </template-only>\n'
        "# <template-only>\n# moved to 3.14\n# </template-only>\n",
    )
    code, _out, err = fxl.validate()
    assert code == 0, err


@pytest.mark.integration
def test_limited_token_validate_rejects_a_literal_in_a_feature_block(fxl: Fixture) -> None:
    # A feature block reaches the projects that keep the feature.
    write(fxl.template, "template.toml", MANIFEST_LIMITED + '\n[features.x]\ndescription = "x"\n')
    write(
        fxl.template,
        "pyproject.toml",
        PYPROJECT_LIMITED + '# <template-only feature="x">\n# needs 3.14\n# </template-only>\n',
    )
    fxl.template_commit("feature block")
    assert_rejected(fxl, "pyproject.toml:10: '3.14' is replaced only in .python-version")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("old", "new", "token"),
    [
        # A shorter token matches inside the exempt text.
        (
            "[base]",
            '[tokens.">=3.14"]\nkey = "python"\nformat = ">={}"\n'
            'aliases = { all-supported = ">=3.11" }\n\n[base]',
            ">=3.14",
        ),
        # The exempt text sits in a file the limited token itself applies in.
        ('files = [".python-version"]', 'files = [".python-version", "pyproject.toml"]', "3.14"),
    ],
)
def test_limited_token_validate_rejects_an_exempt_text_a_token_rewrites(
    fxl: Fixture, old: str, new: str, token: str
) -> None:
    # An exempt text must reach projects as written, or the floor it holds is lowered.
    fxl.set_manifest(MANIFEST_LIMITED.replace(old, new))
    assert_rejected(
        fxl,
        f"pyproject.toml:4: exempt text '\"idna>=3.14\"' would be rewritten by the token {token!r}",
    )


@pytest.mark.integration
def test_limited_token_validate_warns_about_unused_entries(fxl: Fixture) -> None:
    fxl.set_manifest(
        MANIFEST_LIMITED.replace(
            'files = [".python-version"]', 'files = [".python-version", "missing/*"]'
        ).replace("exempt = ['\"idna>=3.14\"']", "exempt = ['\"idna>=3.14\"', 'gone 3.14']")
    )
    code, out, err = fxl.validate()
    assert code == 0, err
    assert "[tokens] '3.14': exempt text 'gone 3.14' appears in no shipped file" in out
    assert "[tokens] '3.14': files pattern 'missing/*' matches no shipped file" in out


# ---------------------------------------------------------------------------
# Formats that name other keys: repo links, spelled apart from the project
# ---------------------------------------------------------------------------

# The format-3 template plus a repo name, which links use. Its literals hold the
# whole link part: the bare name is also the project's snake spelling.
MANIFEST_REPO = MANIFEST_V3.replace("manifest_format = 3", "manifest_format = 8").replace(
    '"<HOLDER>" = "holder"\n',
    '"<HOLDER>" = "holder"\n'
    '"https://github.com/" = { key = "github_host", format = "https://{}/" }\n'
    '"Octocat/demo_template" = { key = "repo", format = "{github_user}/{}" }\n'
    '"cd demo_template" = { key = "repo", format = "cd {}" }\n',
)
FILES_REPO = {
    **FILES_V3,
    "README.md": "# demo-template\n\n"
    '<!-- <template-only github_host="!none"> -->\n'
    "git clone https://github.com/Octocat/demo_template\n"
    "<!-- </template-only> -->\n"
    "cd demo_template\n",
}


@pytest.fixture
def fxr(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_REPO, FILES_REPO)


@pytest.mark.unit
def test_token_render_and_unformat_with_refs() -> None:
    token = ts.Token("repo", format="{github_user}/{}", refs=("github_user",))
    assert token.render("my-widget", {"github_user": "jane"}) == "jane/my-widget"
    assert token.unformat("Octocat/demo", {"github_user": "Octocat"}) == "demo"
    assert token.unformat("Octocat/demo", {"github_user": "jane"}) is None
    assert token.unformat("Octocat/demo") is None


@pytest.mark.unit
def test_repo_tokens_replace_whole_links() -> None:
    manifest = ts.parse_manifest(MANIFEST_REPO, Path("."), where="t")
    assert manifest.placeholder_values()["repo"] == "demo_template"
    values = {
        "project": "My Widget", "github_user": "jane", "holder": "J", "repo": "Widget",
        "github_host": "github.com",
    }  # fmt: skip
    replacements = manifest.replacements(values)
    text = "github.com/Octocat/demo_template\ncd demo_template\nimport demo_template\n"
    assert ts.substitute(text, replacements) == (
        "github.com/jane/Widget\ncd Widget\nimport my_widget\n"
    )


@pytest.mark.unit
def test_keys_in_counts_the_keys_a_format_names() -> None:
    text = (
        'manifest_format = 4\n[tokens]\n"<USER>" = "github_user"\n'
        '"<USER>/<REPO>" = { key = "repo", format = "{github_user}/{}" }\n'
        '"<REPO>" = "repo"\n'
    )
    manifest = ts.parse_manifest(text, Path("."), where="t")
    assert manifest.keys_in(["see <USER>/<REPO>"]) == {"repo", "github_user"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("tokens", "fmt", "message"),
    [
        ('"a/x" = { key = "r", format = "{u}/{}" }\n"a" = "u"', 3, "needs manifest_format = 4"),
        ('"a/x" = { key = "r", format = "{nope}/{}" }', 4, "format names {nope}"),
        ('"x/x" = { key = "r", format = "{r}/{}" }', 4, "format names {r}"),
        (
            '"a" = "u"\n"a/x" = { key = "r", format = "{u}/{}" }\n'
            '"x-a/x" = { key = "s", format = "{r}-{}" }',
            4,
            "format names {r}",
        ),
    ],
)
def test_parse_manifest_rejects_bad_format_refs(tokens: str, fmt: int, message: str) -> None:
    with pytest.raises(ts.ConfigError, match=re.escape(message)):
        ts.parse_manifest(f"manifest_format = {fmt}\n[tokens]\n{tokens}\n", Path("."), where="t")


@pytest.mark.integration
def test_new_fills_repo_links(fxr: Fixture) -> None:
    code, _out, err = run(
        "--template", fxr.template, "new", fxr.child, "-y", "--set", "project=My Widget",
        "--set", "github_user=jane", "--remote-url", "https://github.com/acme/widget-repo.git",
    )  # fmt: skip
    assert code == 0, err
    assert fxr.read("README.md") == (
        "# my-widget\n\ngit clone https://github.com/jane/widget-repo\ncd widget-repo\n"
    )
    assert fxr.exists("pkg/my_widget/__init__.py")


@pytest.mark.integration
def test_update_names_a_value_the_project_lacks(fx3: Fixture) -> None:
    code, _out, err = run(
        "--template", fx3.template, "new", fx3.child, "-y", "--set", "github_user=jane"
    )
    assert code == 0, err
    fx3.child_commit()
    fx3.set_manifest(MANIFEST_REPO)
    fx3.edit_template("README.md", FILES_REPO["README.md"])
    code, _out, err = fx3.update()
    assert code == 2
    assert "[values] missing repo (every template token needs a value)" in err
    assert 'add to [values]:\n  repo = "..."' in err


# ---------------------------------------------------------------------------
# Repo owner: links name the account that owns the repo, which may be an
# organization; a bare handle stays the github_user
# ---------------------------------------------------------------------------

# The format-3 template plus a repo owner and name, which links use.
MANIFEST_OWNER = MANIFEST_V3.replace("manifest_format = 3", "manifest_format = 8").replace(
    '"<HOLDER>" = "holder"\n',
    '"<HOLDER>" = "holder"\n'
    '"https://github.com/" = { key = "github_host", format = "https://{}/" }\n'
    '"Octocat/demo_template" = { key = "repo_owner", format = "{}/{repo}" }\n'
    '"cd demo_template" = { key = "repo", format = "cd {}" }\n',
)
FILES_OWNER = {
    **FILES_V3,
    "README.md": "# demo-template\n\n"
    '<!-- <template-only github_host="!none"> -->\nby Octocat\n'
    "git clone https://github.com/Octocat/demo_template\n"
    "<!-- </template-only> -->\n"
    "cd demo_template\n",
}


@pytest.fixture
def fxw(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_OWNER, FILES_OWNER)


@pytest.mark.unit
def test_repo_owner_tokens_replace_whole_links() -> None:
    manifest = ts.parse_manifest(MANIFEST_OWNER, Path("."), where="t")
    assert manifest.placeholder_values()["repo_owner"] == "Octocat"
    values = {
        "project": "My Widget", "github_user": "jane", "holder": "J",
        "repo": "Widget", "repo_owner": "acme", "github_host": "octo.ghe.com",
    }  # fmt: skip
    replacements = manifest.replacements(values)
    text = "by Octocat\nhttps://github.com/Octocat/demo_template\ncd demo_template\n"
    assert ts.substitute(text, replacements) == (
        "by jane\nhttps://octo.ghe.com/acme/Widget\ncd Widget\n"
    )


# ---------------------------------------------------------------------------
# The remote URL a new project is given: its host, owner and repo name
# ---------------------------------------------------------------------------

GHE_URL = "octo@octo.ghe.com:acme/widget-repo.git"
URL_PROMPT = "Remote URL (blank for none): "


def new_widget(fx: Fixture, *extra: object) -> tuple[int, str, str]:
    """Run ``new`` without prompts, giving no value but those in ``extra``."""
    return run("--template", fx.template, "new", fx.child, "-y", *extra)


def child_values(fx: Fixture) -> dict[str, str]:
    values: dict[str, str] = tomllib.loads(fx.read(".template.toml"))["values"]
    return values


def clone_empty(fx: Fixture, origin: str) -> None:
    """Make the project folder an empty clone of ``origin``."""
    fx.child.mkdir()
    sh(fx.child, "init", "-q")
    sh(fx.child, "remote", "add", "origin", origin)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/acme/Widget.Repo.git", ("github.com", "acme", "Widget.Repo")),
        ("https://GitHub.com/acme/w/", ("github.com", "acme", "w")),
        ("https://octo.ghe.com/acme/w", ("octo.ghe.com", "acme", "w")),
        ("git@github.com:acme/w.git", ("github.com", "acme", "w")),
        ("octo@octo.ghe.com:acme/w.git", ("octo.ghe.com", "acme", "w")),
        ("ssh://git@github.com:22/acme/w.git", ("github.com", "acme", "w")),
        # A managed user's name, as on every ghe.com host, ends in _shortcode.
        ("https://octo.ghe.com/mona_octo/w", ("octo.ghe.com", "mona_octo", "w")),
        ("octo@octo.ghe.com:mona_octo/w.git", ("octo.ghe.com", "mona_octo", "w")),
        ("work:acme/w.git", ("octo.ghe.com", "acme", "w")),
        ("ssh://git@work/acme/w", ("octo.ghe.com", "acme", "w")),
        ("https://work/acme/w", None),
        ("https://gitlab.com/a/b", None),
        ("git@gitlab.com:a/b", None),
        ("https://api.octo.ghe.com/a/b", None),
        ("https://octo.ghe.com.example.net/a/b", None),
        ("https://github.com/a", None),
        ("https://github.com/a/b/c", None),
        ("not a url", None),
        ("", None),
    ],
)
def test_parse_remote(
    monkeypatch: pytest.MonkeyPatch, url: str, expected: tuple[str, str, str] | None
) -> None:
    hosts = {"work": "octo.ghe.com"}
    monkeypatch.setattr(ts, "_ssh_hostname", lambda host: hosts.get(host, host))
    assert ts.parse_remote(url) == (ts.Remote(*expected) if expected else None)


@pytest.mark.unit
def test_parse_remote_never_gives_ssh_an_option(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_ssh(host: str) -> str:
        raise AssertionError("ssh was run")

    monkeypatch.setattr(ts, "_ssh_hostname", no_ssh)
    assert ts.parse_remote("-oProxyCommand=x:acme/w.git") is None
    assert ts.parse_remote("ssh://-oProxyCommand=x/acme/w.git") is None


@pytest.mark.unit
def test_ssh_hostname_reads_the_hostname_ssh_would_use(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert argv == ["/usr/bin/ssh", "-G", "work"]
        return subprocess.CompletedProcess(argv, 0, "user git\nhostname Octo.ghe.com\n", "")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ssh")
    monkeypatch.setattr(subprocess, "run", answer)
    assert ts._ssh_hostname("work") == "octo.ghe.com"


@pytest.mark.unit
def test_ssh_hostname_is_none_when_ssh_is_missing_or_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 255, "", "bad config")

    def hang(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 10)

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ssh")
    for reply in (fail, hang):
        monkeypatch.setattr(subprocess, "run", reply)
        assert ts._ssh_hostname("work") is None
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert ts._ssh_hostname("work") is None


@pytest.mark.integration
@pytest.mark.parametrize(
    ("url", "host", "owner", "repo"),
    [
        (GHE_URL, "octo.ghe.com", "acme", "widget-repo"),
        ("https://github.com/jane/Widget.Repo.git", "github.com", "jane", "Widget.Repo"),
    ],
)
def test_new_with_a_remote_url(fxw: Fixture, url: str, host: str, owner: str, repo: str) -> None:
    code, _out, err = new_widget(fxw, "--set", "github_user=jane", "--remote-url", url)
    assert code == 0, err
    values = child_values(fxw)
    assert (values["github_host"], values["repo_owner"], values["repo"]) == (host, owner, repo)
    assert sh(fxw.child, "remote", "get-url", "origin").strip() == url
    readme = fxw.read("README.md")
    assert f"by jane\ngit clone https://{host}/{owner}/{repo}\ncd {repo}\n" in readme
    assert "[remote" not in fxw.read(".template.toml")
    assert url not in fxw.read(".template.toml")


@pytest.mark.integration
def test_new_without_a_remote(fxw: Fixture) -> None:
    code, _out, err = new_widget(fxw)
    assert code == 0, err
    values = child_values(fxw)
    assert values["github_host"] == "none"
    assert values["github_user"] == values["repo_owner"] == ""
    assert values["repo"] == "widget"
    assert sh(fxw.child, "remote") == ""
    assert fxw.read("README.md") == "# widget\n\ncd widget\n"
    # The project it made can be checked and updated.
    fxw.child_commit()
    code, _out, err = fxw.check("--strict")
    assert code == 0, err


@pytest.mark.integration
def test_new_asks_for_the_remote_url_once(fxw: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    ask = tty(monkeypatch, ["", "", "", "", "", "", ""])
    code, _out, err = run("--template", fxw.template, "new", fxw.child, *all_features_off())
    assert code == 0, err
    assert [c.args[0] for c in ask.call_args_list] == [URL_PROMPT, "project [widget]: "]
    assert child_values(fxw)["github_host"] == "none"


def all_features_off() -> list[str]:
    """The choices that turn off every feature of the format-3 template."""
    names = ("license_mit", "license_apache", "alpha", "beta")
    return [arg for name in names for arg in ("--feature", f"{name}=false")]


@pytest.mark.integration
def test_new_asks_for_the_github_user_after_a_remote_url(
    fxw: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = tty(monkeypatch, [f"  {GHE_URL} ", "jane", ""])
    code, _out, err = run("--template", fxw.template, "new", fxw.child, *all_features_off())
    assert code == 0, err
    assert [c.args[0] for c in ask.call_args_list] == [
        URL_PROMPT,
        "github_user (required): ",
        "project [widget]: ",
    ]
    assert child_values(fxw)["repo_owner"] == "acme"
    assert sh(fxw.child, "remote", "get-url", "origin").strip() == GHE_URL


@pytest.mark.integration
def test_new_asks_again_after_a_url_it_cannot_use(
    fxw: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = ["https://gitlab.com/a/b", "https://s3cret@github.com/a/b", "https://github.com/a/b"]
    ask = tty(monkeypatch, [*answers, "jane", ""])
    code, out, err = run("--template", fxw.template, "new", fxw.child, *all_features_off())
    assert code == 0, err
    assert [c.args[0] for c in ask.call_args_list][:3] == [URL_PROMPT] * 3
    assert "not on github.com or <org>.ghe.com" in err
    assert "holds a user name, password or token" in err
    assert "gitlab.com" not in out + err
    assert "s3cret" not in out + err
    assert child_values(fxw)["repo_owner"] == "a"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://s3cret@github.com/a/b", "holds a user name, password or token"),
        ("https://jane:s3cret@github.com/a/b", "holds a user name, password or token"),
        ("ssh://git:s3cret@github.com/a/b", "holds a user name, password or token"),
        ("https://s3cret.example.com/a/b", "not on github.com or <org>.ghe.com"),
    ],
)
def test_new_refuses_a_url_it_cannot_use(fxw: Fixture, url: str, message: str) -> None:
    code, out, err = new_widget(fxw, "--set", "github_user=jane", "--remote-url", url)
    assert code == 2
    assert message in err
    assert "s3cret" not in out + err
    assert not fxw.child.exists()


@pytest.mark.integration
def test_new_uses_an_empty_clones_origin(fxw: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    clone_empty(fxw, GHE_URL)
    ask = tty(monkeypatch, ["jane", ""])
    code, _out, err = run("--template", fxw.template, "new", fxw.child, *all_features_off())
    assert code == 0, err
    assert URL_PROMPT not in [c.args[0] for c in ask.call_args_list]
    values = child_values(fxw)
    assert values["github_host"] == "octo.ghe.com"
    assert (values["repo_owner"], values["repo"]) == ("acme", "widget-repo")
    assert sh(fxw.child, "remote", "get-url", "origin").strip() == GHE_URL


@pytest.mark.integration
def test_new_refuses_a_remote_url_for_an_empty_clone(fxw: Fixture) -> None:
    clone_empty(fxw, "https://github.com/jane/widget.git")
    code, _out, err = new_widget(fxw, "--set", "github_user=jane", "--remote-url", GHE_URL)
    assert code == 2
    assert "already has an 'origin' remote" in err
    assert not fxw.exists("README.md")


@pytest.mark.integration
def test_new_into_a_clone_from_another_host_has_no_github_host(fxw: Fixture) -> None:
    clone_empty(fxw, "https://gitlab.com/jane/other.git")
    code, _out, err = new_widget(fxw)
    assert code == 0, err
    assert "note: the folder's 'origin' remote is not on github.com or <org>.ghe.com" in err
    assert "gitlab.com" not in err
    assert child_values(fxw)["github_host"] == "none"
    assert child_values(fxw)["repo"] == "widget"


@pytest.mark.integration
def test_new_ignores_a_repository_the_target_sits_in(fxw: Fixture) -> None:
    sh(fxw.dir, "init", "-q")
    sh(fxw.dir, "remote", "add", "origin", "https://github.com/jane/outer.git")
    fxw.child.mkdir()
    code, _out, err = new_widget(fxw)
    assert code == 0, err
    assert child_values(fxw)["github_host"] == "none"


@pytest.mark.integration
def test_set_wins_over_the_url(fxw: Fixture) -> None:
    code, _out, err = new_widget(
        fxw, "--remote-url", GHE_URL, "--set", "github_user=jane", "--set", "repo=other"
    )
    assert code == 0, err
    values = child_values(fxw)
    assert (values["repo_owner"], values["repo"]) == ("acme", "other")


@pytest.mark.integration
def test_set_host_without_a_url_takes_the_github_user_as_the_owner(fxw: Fixture) -> None:
    code, _out, err = new_widget(
        fxw, "--set", "github_host=Octo.ghe.com", "--set", "github_user=jane"
    )
    assert code == 0, err
    values = child_values(fxw)
    assert values["github_host"] == "octo.ghe.com"
    assert (values["repo_owner"], values["repo"]) == ("jane", "widget")
    assert sh(fxw.child, "remote") == ""


@pytest.mark.integration
@pytest.mark.parametrize("key", ["repo", "repo_owner"])
def test_set_repo_without_a_host_is_an_error(fxw: Fixture, key: str) -> None:
    code, _out, err = new_widget(fxw, "--set", f"{key}=x")
    assert code == 2
    assert f"--set {key}" in err
    assert "--remote-url" in err
    assert not fxw.child.exists()


@pytest.mark.integration
@pytest.mark.parametrize("key", ["repo", "repo_owner"])
@pytest.mark.parametrize("value", ["", "  "])
def test_set_repo_needs_a_value(fxw: Fixture, key: str, value: str) -> None:
    code, _out, err = new_widget(
        fxw, "--set", "github_user=jane", "--remote-url", GHE_URL, "--set", f"{key}={value}"
    )
    assert code == 2
    assert f"--set {key}=: {key} needs a non-empty value" in err
    assert not fxw.child.exists()


@pytest.mark.integration
@pytest.mark.parametrize("host", ["gitlab.com", "", "https://github.com"])
def test_set_host_must_be_accepted(fxw: Fixture, host: str) -> None:
    code, _out, err = new_widget(fxw, "--set", f"github_host={host}", "--set", "github_user=jane")
    assert code == 2
    assert "github_host must be github.com, <org>.ghe.com or none" in err


@pytest.mark.integration
def test_a_project_config_without_a_host_means_github_com(fxw: Fixture) -> None:
    code, _out, err = new_widget(
        fxw, "--set", "github_user=jane", "--remote-url", "https://github.com/acme/widget"
    )
    assert code == 0, err
    config = fxw.read(".template.toml")
    assert 'github_host = "github.com"\n' in config
    fxw.edit_child(".template.toml", config.replace('github_host = "github.com"\n', ""))
    code, out, err = fxw.check("--strict")
    assert code == 0, out + err


@pytest.mark.integration
def test_a_project_pinned_before_the_host_token_keeps_its_links(tmp_path: Path) -> None:
    # The pinned template commit has a format 7 manifest, with no github_host at all.
    kept = [line for line in MANIFEST_OWNER.splitlines() if "github_host" not in line]
    before = "\n".join(kept).replace("manifest_format = 8", "manifest_format = 7")
    links = "by Octocat\ngit clone https://github.com/Octocat/demo_template\n"
    fx = Fixture(tmp_path, before, {**FILES_OWNER, "README.md": f"# demo-template\n\n{links}"})
    code, _out, err = new_widget(
        fx, "--set", "github_user=jane", "--set", "repo_owner=acme", "--set", "repo=w"
    )
    assert code == 0, err
    assert "github_host" not in child_values(fx)
    fx.child_commit()

    write(fx.template, "README.md", FILES_OWNER["README.md"])
    fx.set_manifest(MANIFEST_OWNER)
    code, out, err = fx.update()
    assert code == 0, out + err
    assert fx.pin() == fx.head
    assert fx.read("README.md") == (
        "# widget\n\nby jane\ngit clone https://github.com/acme/w\ncd w\n"
    )
    fx.child_commit()
    code, out, err = fx.check("--strict")
    assert code == 0, out + err


@pytest.mark.integration
def test_a_host_needs_the_other_github_values(fxw: Fixture) -> None:
    code, _out, err = new_widget(fxw)
    assert code == 0, err
    config = fxw.read(".template.toml")
    fxw.edit_child(".template.toml", config.replace('"none"', '"github.com"'))
    code, _out, err = fxw.check()
    assert code == 2
    assert "github_user, repo_owner" in err
    fxw.edit_child(".template.toml", config.replace('"none"', '"gitlab.com"'))
    code, _out, err = fxw.check()
    assert code == 2
    assert "github_host must be github.com, <org>.ghe.com or none" in err


# ---------------------------------------------------------------------------
# Features with options: one choice among several, or none
# ---------------------------------------------------------------------------

MANIFEST_OPTIONS = """\
manifest_format = 3
exclude = ["template.toml"]

[base]
managed = ["README.md"]

[features.license]
description = "the license"
options = ["license_mit", "license_gnu"]
seed = ["LICENSE"]

[features.license_mit]
description = "MIT"

[features.license_gnu]
description = "GPL"
"""
FILES_OPTIONS = {
    "README.md": (
        '# demo\n<!-- <template-only feature="license"> -->\nlicensed\n<!-- </template-only> -->\n'
    ),
    "LICENSE": (
        '<template-only feature="license_mit">\nMIT\n</template-only>\n'
        '<template-only feature="license_gnu">\nGPL\n</template-only>\n'
    ),
}


@pytest.fixture
def fxo(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path, MANIFEST_OPTIONS, FILES_OPTIONS)


def options_manifest(text: str = MANIFEST_OPTIONS) -> ts.Manifest:
    return ts.parse_manifest(text, Path("."), where="t")


@pytest.mark.unit
def test_options_imply_requires_conflicts_and_defaults() -> None:
    features = options_manifest().features
    assert features["license_mit"].requires == ("license",)
    assert features["license_mit"].conflicts == ("license_gnu",)
    assert features["license_gnu"].conflicts == ("license_mit",)
    # The first option takes its feature's default; the rest are off.
    assert (features["license_mit"].default, features["license_gnu"].default) == (True, False)
    off = options_manifest(
        MANIFEST_OPTIONS.replace("[features.license]\n", "[features.license]\ndefault = false\n")
    )
    assert off.features["license_mit"].default is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('["license_mit", "license_gnu"]', '["license_mit"]', "list two or more other declared"),
        ('["license_mit", "license_gnu"]', '["license_mit", "nope"]', "list two or more other"),
        ('["license_mit", "license_gnu"]', '["license", "license_mit"]', "list two or more other"),
        ('["license_mit", "license_gnu"]', '["license_mit", "license_mit"]', "list two or more"),
        ('description = "GPL"\n', 'description = "GPL"\ndefault = false\n', "remove its default"),
        (
            'description = "GPL"\n',
            'description = "GPL"\noptions = ["license_mit", "license"]\n',
            "so it can't have options",
        ),
        ("manifest_format = 3", "manifest_format = 2", "options needs manifest_format = 3"),
    ],
)
def test_parse_manifest_rejects_bad_options(old: str, new: str, message: str) -> None:
    with pytest.raises(ts.ConfigError, match=message):
        options_manifest(MANIFEST_OPTIONS.replace(old, new))


@pytest.mark.unit
def test_parse_manifest_rejects_an_option_of_two_features() -> None:
    text = MANIFEST_OPTIONS + '\n[features.other]\noptions = ["license_gnu", "license_x"]\n'
    text += "\n[features.license_x]\n"
    with pytest.raises(ts.ConfigError, match="is an option of both license and other"):
        options_manifest(text)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("chosen", "on"),
    [
        ({}, {"license", "license_mit"}),
        # Choosing an option turns its feature on, and the first option's default off.
        ({"license_gnu": True}, {"license", "license_gnu"}),
        ({"license": False}, set()),
    ],
)
def test_effective_features_with_options(chosen: dict[str, bool], on: set[str]) -> None:
    enabled, _notes = ts.effective_features(options_manifest(), chosen)
    assert enabled == on


@pytest.mark.unit
def test_effective_features_refuses_a_feature_on_with_no_option() -> None:
    with pytest.raises(ts.ConfigError, match="license is on, but none of its options is"):
        ts.effective_features(options_manifest(), {"license": True, "license_mit": False})


@pytest.mark.integration
@pytest.mark.parametrize(
    ("answers", "license_text"),
    [
        ([""], "MIT\n"),
        (["2"], "GPL\n"),
        (["gnu"], "GPL\n"),
        (["License_GNU"], "GPL\n"),
        (["bogus", "gnu"], "GPL\n"),  # asked again
        (["none"], None),
        (["3"], None),
    ],
)
def test_new_asks_for_one_option_or_none(
    fxo: Fixture, monkeypatch: pytest.MonkeyPatch, answers: list[str], license_text: str | None
) -> None:
    ask = tty(monkeypatch, answers)
    code, out, err = run("--template", fxo.template, "new", fxo.child)
    assert code == 0, err
    assert "license (the license):\n  1. mit   MIT\n  2. gnu   GPL\n  3. none\n" in out
    assert [c.args[0] for c in ask.call_args_list] == ["license [mit]: "] * len(answers)
    if license_text is None:
        assert not fxo.exists("LICENSE")
        assert fxo.read("README.md") == "# demo\n"
    else:
        assert fxo.read("LICENSE") == license_text
        assert fxo.read("README.md") == "# demo\nlicensed\n"
    features = tomllib.loads(fxo.read(".template.toml"))["features"]
    assert features == {
        "license": license_text is not None,
        "license_mit": license_text == "MIT\n",
        "license_gnu": license_text == "GPL\n",
    }


@pytest.mark.integration
def test_new_defaults_to_none_when_the_feature_is_off_by_default(
    fxo: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    fxo.set_manifest(
        MANIFEST_OPTIONS.replace("[features.license]\n", "[features.license]\ndefault = false\n")
    )
    ask = tty(monkeypatch, [""])
    code, _out, err = run("--template", fxo.template, "new", fxo.child)
    assert code == 0, err
    assert ask.call_args.args[0] == "license [none]: "
    assert not fxo.exists("LICENSE")


@pytest.mark.integration
def test_new_given_the_feature_on_asks_for_an_option_without_none(
    fxo: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = tty(monkeypatch, ["2"])
    code, out, err = run("--template", fxo.template, "new", fxo.child, "--feature", "license=true")
    assert code == 0, err
    assert ask.call_count == 1
    assert "none" not in out.split("created")[0]
    assert fxo.read("LICENSE") == "GPL\n"


@pytest.mark.integration
def test_new_given_an_option_asks_nothing_about_its_feature(
    fxo: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = tty(monkeypatch, [])
    code, _out, err = run(
        "--template", fxo.template, "new", fxo.child, "--feature", "license_gnu=true"
    )
    assert code == 0, err
    assert ask.call_count == 0
    assert fxo.read("LICENSE") == "GPL\n"


@pytest.mark.integration
def test_update_records_a_new_option_off(fxo: Fixture) -> None:
    code, _out, err = run(
        "--template", fxo.template, "new", fxo.child, "-y", "--feature", "license_gnu=true"
    )
    assert code == 0, err
    fxo.child_commit()
    fxo.set_manifest(
        MANIFEST_OPTIONS.replace('"license_gnu"]', '"license_gnu", "license_apache"]')
        + "\n[features.license_apache]\n"
    )
    code, out, err = fxo.update()  # not a terminal: takes the default
    assert code == 0, err
    assert "recorded in .template.toml: license_apache = false" in out


# ---------------------------------------------------------------------------
# [new] bootstrap: commands `new` runs in the project it creates
# ---------------------------------------------------------------------------


def py(code: str, stdout: str | None = None) -> str:
    """A [new].bootstrap entry that runs ``code`` with this interpreter."""
    entry = f"run = [{json.dumps(sys.executable)}, '-c', {json.dumps(code)}]"
    if stdout:
        entry += f", stdout = {json.dumps(stdout)}"
    return f"{{ {entry} }}"


def bootstrap_fixture(tmp_path: Path, steps: list[str], next_steps: str = "[]") -> Fixture:
    """The format-3 fixture with a [new] table of ``steps``."""
    entries = "".join(f"  {step},\n" for step in steps)
    new = f"[new]\nbootstrap = [\n{entries}]\nnext_steps = {next_steps}\n"
    exclude = 'exclude = ["template.toml"]\n'
    return Fixture(tmp_path, MANIFEST_V3.replace(exclude, f"{exclude}\n{new}"), FILES_V3)


def new3(fx: Fixture, *extra: object) -> tuple[int, str, str]:
    return run(
        "--template", fx.template, "new", fx.child, "-y", "--set", "github_user=jane", *extra
    )  # fmt: skip


@pytest.mark.unit
def test_parse_new_table() -> None:
    text = MANIFEST_V3 + (
        '\n[new]\nbootstrap = [{ run = ["uv", "sync"] }, '
        '{ run = ["uv", "run", "scan"], stdout = "out/base line.json" }]\n'
        'next_steps = ["git commit"]\n'
    )
    manifest = ts.parse_manifest(text, Path("."), where="t")
    assert manifest.bootstrap == (
        ts.BootstrapStep(("uv", "sync")),
        ts.BootstrapStep(("uv", "run", "scan"), "out/base line.json"),
    )
    assert [str(s) for s in manifest.bootstrap] == ["uv sync", "uv run scan > out/base line.json"]
    assert manifest.next_steps == ("git commit",)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("new", "message"),
    [
        ('bootstrap = { run = ["x"] }', "bootstrap: expected a list of tables"),
        ("bootstrap = [{ run = [] }]", "run: expected a command"),
        ("bootstrap = [{ stdout = 'x' }]", "run: expected a list"),
        ('bootstrap = [{ run = ["x"], shell = true }]', "unknown key(s) shell"),
        ('bootstrap = [{ run = ["x"], stdout = "/etc/x" }]', "relative to the project"),
        ('bootstrap = [{ run = ["x"], stdout = "../x" }]', "relative to the project"),
        ('bootstrap = [{ run = ["x"], stdout = "a/../b" }]', "relative to the project"),
        ('bootstrap = [{ run = ["x"], stdout = "C:x" }]', "relative to the project"),
        ('bootstrap = [{ run = ["x"], stdout = "" }]', "relative to the project"),
        ("next_steps = [1]", "next_steps: expected a list"),
        ("finally = []", "unknown key(s) finally"),
    ],
)
def test_parse_new_rejects_mistakes(new: str, message: str) -> None:
    with pytest.raises(ts.ConfigError) as excinfo:
        ts.parse_manifest(f"manifest_format = 3\n[new]\n{new}\n", Path("."), where="t")
    assert message in str(excinfo.value)


@pytest.mark.unit
def test_new_table_needs_format_3() -> None:
    with pytest.raises(ts.ConfigError, match=r"\[new\] needs manifest_format = 3"):
        ts.parse_manifest("manifest_format = 2\n[new]\n", Path("."), where="t")


@pytest.mark.integration
def test_new_runs_the_bootstrap_in_order_and_stages_its_results(tmp_path: Path) -> None:
    fx = bootstrap_fixture(
        tmp_path,
        [
            py("open('a.txt', 'w').write('from step 1')"),
            py("print(open('a.txt').read().upper())", stdout="out/b.txt"),
        ],
        next_steps='["git commit"]',
    )
    code, out, err = new3(fx)
    assert code == 0, err
    assert fx.read("out/b.txt").strip() == "FROM STEP 1"
    staged = sh(fx.child, "diff", "--cached", "--name-only").split()
    assert {"a.txt", "out/b.txt", ".template.toml"} <= set(staged)
    assert sh(fx.child, "rev-list", "--all").strip() == ""
    assert out.index("bootstrap:") < out.index("Next, in the project:") < out.index("git commit")


@pytest.mark.integration
def test_bootstrap_commands_do_not_see_the_templates_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "template-venv"))
    fx = bootstrap_fixture(
        tmp_path, [py("import os; print(os.environ.get('VIRTUAL_ENV'))", stdout="venv.txt")]
    )
    code, _out, err = new3(fx)
    assert code == 0, err
    assert fx.read("venv.txt").strip() == "None"


@pytest.mark.integration
def test_a_failed_bootstrap_step_stops_and_lists_what_is_left(tmp_path: Path) -> None:
    fx = bootstrap_fixture(
        tmp_path,
        [
            py("open('a.txt', 'w').write('1')"),
            py("print('half'); raise SystemExit(3)", stdout="half.txt"),
            py("open('c.txt', 'w').write('3')"),
        ],
        next_steps='["git commit"]',
    )
    code, out, err = new3(fx)
    assert code == ts.EXIT_DRIFT
    assert "failed (exit 3)" in err
    assert fx.exists("a.txt")
    assert not fx.exists("half.txt")  # no half-written file
    assert not fx.exists("c.txt")  # stopped at the failure
    assert fx.exists(".template.toml")  # the project itself is written
    left = out[out.index("Next, in the project:") :]
    assert "SystemExit(3)" in left
    assert "c.txt" in left
    assert left.rstrip().endswith("git commit")
    assert "a.txt" in sh(fx.child, "diff", "--cached", "--name-only").split()


@pytest.mark.integration
def test_a_missing_bootstrap_command_is_reported(tmp_path: Path) -> None:
    fx = bootstrap_fixture(tmp_path, ['{ run = ["no-such-command-for-template-sync"] }'])
    code, out, err = new3(fx)
    assert code == ts.EXIT_DRIFT
    assert "no-such-command-for-template-sync: not found on PATH" in err
    assert "no-such-command-for-template-sync" in out[out.index("Next, in the project:") :]


@pytest.mark.integration
def test_no_bootstrap_prints_the_commands_instead(tmp_path: Path) -> None:
    fx = bootstrap_fixture(tmp_path, [py("open('a.txt', 'w').write('1')")])
    code, out, err = new3(fx, "--no-bootstrap")
    assert code == 0, err
    assert not fx.exists("a.txt")
    assert "bootstrap:" not in out
    assert "open('a.txt', 'w')" in out[out.index("Next, in the project:") :]


FORMAT_6 = "manifest_format = 6\n"


def after_sync_feature(name: str, steps: list[str], *, default: bool = True) -> str:
    """A [features.<name>] table whose after_sync is ``steps``."""
    entries = ", ".join(steps)
    return f"\n[features.{name}]\ndefault = {str(default).lower()}\nafter_sync = [{entries}]\n"


def after_sync_fixture(tmp_path: Path, *features: str) -> Fixture:
    """A format-6 template with ``features`` (tables) and a merge file."""
    manifest = (
        f'{FORMAT_6}exclude = ["template.toml"]\n\n[tokens]\n'
        '"Octocat" = { key = "github_user", required = true }\n\n'
        '[base]\nmerge = ["NOTES.md"]\n'
    )
    return Fixture(tmp_path, manifest + "".join(features), {"NOTES.md": "one\n"})


def append_to_template_manifest(fx: Fixture, text: str) -> None:
    """Append ``text`` (the end of the last feature table) to the manifest and commit."""
    fx.set_manifest((fx.template / "template.toml").read_text("utf-8") + text)


@pytest.mark.unit
def test_parse_after_sync() -> None:
    text = FORMAT_6 + '[features.f]\nafter_sync = [{ run = ["uv", "run", "x.py"] }]\n'
    m = ts.parse_manifest(text, Path("."), where="t")
    assert m.features["f"].after_sync == (ts.BootstrapStep(("uv", "run", "x.py")),)


@pytest.mark.unit
def test_after_sync_needs_format_6() -> None:
    text = 'manifest_format = 5\n[features.f]\nafter_sync = [{ run = ["x"] }]\n'
    with pytest.raises(ts.ConfigError, match="after_sync needs manifest_format = 6"):
        ts.parse_manifest(text, Path("."), where="t")


@pytest.mark.unit
def test_after_sync_rejects_stdout() -> None:
    text = FORMAT_6 + '[features.f]\nafter_sync = [{ run = ["x"], stdout = "o" }]\n'
    with pytest.raises(ts.ConfigError, match=r"unknown key\(s\) stdout"):
        ts.parse_manifest(text, Path("."), where="t")


BASE_AFTER_SYNC = '[base]\nafter_sync = [{ run = ["uv", "run", "b.py"] }]\n'


@pytest.mark.unit
def test_base_after_sync_runs_before_the_features() -> None:
    feature = '[features.f]\nafter_sync = [{ run = ["f"] }]\n'
    m = ts.parse_manifest("manifest_format = 9\n" + BASE_AFTER_SYNC + feature, Path("."), where="t")
    assert m.after_sync == (ts.BootstrapStep(("uv", "run", "b.py")),)
    assert ts.after_sync_lines(Path("."), m, frozenset({"f"})) == ["uv run b.py", "f"]
    assert ts.after_sync_lines(Path("."), m, frozenset()) == ["uv run b.py"]


@pytest.mark.unit
def test_base_after_sync_needs_format_9() -> None:
    with pytest.raises(ts.ConfigError, match=r"\[base\]: after_sync needs manifest_format = 9"):
        ts.parse_manifest("manifest_format = 8\n" + BASE_AFTER_SYNC, Path("."), where="t")


@pytest.mark.integration
def test_new_and_update_run_the_base_after_sync(tmp_path: Path) -> None:
    step = py("open('ran.txt', 'a').write('x')")
    manifest = (
        'manifest_format = 9\nexclude = ["template.toml"]\n\n[tokens]\n'
        '"Octocat" = { key = "github_user", required = true }\n\n'
        f'[base]\nmerge = ["NOTES.md"]\nafter_sync = [{step}]\n'
    )
    fx = Fixture(tmp_path, manifest, {"NOTES.md": "one\n"})
    code, _out, err = new3(fx)
    assert code == 0, err
    assert (fx.child / "ran.txt").read_text("utf-8") == "x"
    fx.child_commit("initial")
    code, _out, err = fx.update()
    assert code == ts.EXIT_OK, err
    assert (fx.child / "ran.txt").read_text("utf-8") == "xx"


@pytest.mark.integration
@pytest.mark.parametrize("conflict", [False, True])
def test_update_skips_an_after_sync_script_the_project_removed(
    tmp_path: Path, conflict: bool
) -> None:
    # Without the override, the sync would restore the file.
    command = json.dumps([sys.executable, "scripts/tool.py"])
    manifest = (
        'manifest_format = 9\nexclude = ["template.toml"]\n\n[tokens]\n'
        '"Octocat" = { key = "github_user", required = true }\n\n'
        '[base]\nmanaged = ["scripts/tool.py"]\nmerge = ["NOTES.md"]\n'
        f"after_sync = [{{ run = {command} }}]\n"
    )
    tool = "open('ran.txt', 'a').write('x')\n"
    fx = Fixture(tmp_path, manifest, {"scripts/tool.py": tool, "NOTES.md": "one\n"})
    code, _out, err = new3(fx)
    assert code == 0, err
    assert (fx.child / "ran.txt").read_text("utf-8") == "x"
    (fx.child / "scripts" / "tool.py").unlink()
    config = fx.read(".template.toml")
    if "[overrides]" not in config:
        config += "\n[overrides]\n"
    override = '[overrides]\n"scripts/tool.py" = "ignore"\n'
    fx.edit_child(".template.toml", config.replace("[overrides]\n", override))
    if conflict:
        fx.edit_child("NOTES.md", "mine\n")
        fx.edit_template("NOTES.md", "theirs\n")
    code, out, err = fx.update()
    assert code == (ts.EXIT_DRIFT if conflict else ts.EXIT_OK), err
    assert "ERROR" not in err
    assert "then run:" not in out
    assert ("the project has no scripts/tool.py" in out) is not conflict


@pytest.mark.integration
def test_new_runs_after_sync_for_enabled_features_only(tmp_path: Path) -> None:
    fx = after_sync_fixture(
        tmp_path,
        after_sync_feature("on_f", [py("open('on.txt', 'w').write('1')")]),
        after_sync_feature("off_f", [py("open('off.txt', 'w').write('1')")], default=False),
    )
    code, out, err = new3(fx)
    assert code == 0, err
    assert fx.exists("on.txt")
    assert not fx.exists("off.txt")
    assert "after sync:" in out
    assert "on.txt" in sh(fx.child, "diff", "--cached", "--name-only").split()


@pytest.mark.integration
def test_new_runs_after_sync_after_the_bootstrap(tmp_path: Path) -> None:
    fx = after_sync_fixture(tmp_path, after_sync_feature("f", [py("pass")]))
    manifest = (fx.template / "template.toml").read_text("utf-8")
    fx.set_manifest(manifest + f"\n[new]\nbootstrap = [{py('pass')}]\n")
    code, out, err = new3(fx)
    assert code == 0, err
    assert out.index("bootstrap:") < out.index("after sync:")


@pytest.mark.integration
def test_no_bootstrap_lists_after_sync_in_next_steps(tmp_path: Path) -> None:
    fx = after_sync_fixture(tmp_path, after_sync_feature("f", [py("open('x.py', 'w')")]))
    code, out, err = new3(fx, "--no-bootstrap")
    assert code == 0, err
    assert "after sync:" not in out
    assert "x.py" in out.split("Next, in the project:")[1]
    assert not fx.exists("x.py")


@pytest.mark.integration
def test_update_runs_after_sync_and_a_failure_does_not_fail_the_update(tmp_path: Path) -> None:
    fx = after_sync_fixture(tmp_path, "\n[features.f]\n")
    assert new3(fx)[0] == 0
    fx.child_commit("initial")
    steps = [
        '{ run = ["no-such-command-for-template-sync"] }',
        py("raise SystemExit(3)"),
        py("open('ran.txt', 'w')"),
    ]
    append_to_template_manifest(fx, f"after_sync = [{', '.join(steps)}]\n")
    code, _out, err = fx.update()
    assert code == ts.EXIT_OK, err
    assert "ERROR:" in err
    assert "exit 3" in err
    assert "not found on PATH" in err
    assert fx.exists("ran.txt")  # later steps still run


@pytest.mark.integration
def test_update_with_conflicts_lists_after_sync_instead_of_running(tmp_path: Path) -> None:
    fx = after_sync_fixture(tmp_path, "\n[features.f]\n")
    assert new3(fx)[0] == 0
    fx.child_commit("initial")
    fx.edit_child("NOTES.md", "mine\n")
    step = py("open('ran.txt', 'w')")
    append_to_template_manifest(fx, f"after_sync = [{step}]\n")
    fx.edit_template("NOTES.md", "theirs\n")
    code, out, err = fx.update()
    assert code == ts.EXIT_DRIFT, err
    assert not fx.exists("ran.txt")
    assert "then run:" in out
    assert "ran.txt" in out.split("then run:")[1]


# ---------------------------------------------------------------------------
# Files the template moves without changing where projects get them
# ---------------------------------------------------------------------------


def move_into_child(fx: Fixture, notes: str) -> None:
    """Move NOTES.md (merge) and docs/index.md (seed) under child/, and set NOTES.md."""
    (fx.template / "child" / "docs").mkdir(parents=True, exist_ok=True)
    sh(fx.template, "mv", "NOTES.md", "child/NOTES.md")
    sh(fx.template, "mv", "docs/index.md", "child/docs/index.md")
    write(fx.template, "child/NOTES.md", notes)
    fx.set_manifest(
        MANIFEST.replace('"NOTES.md"]', '"child/NOTES.md"]').replace(
            'seed = ["docs/index.md"]', 'seed = ["child/docs/index.md"]'
        )
    )


@pytest.mark.integration
@pytest.mark.regression
def test_a_moved_file_is_one_file_not_a_removal_and_an_addition(synced: Fixture) -> None:
    move_into_child(synced, FILES["NOTES.md"])
    code, out, err = synced.check()
    assert code == 0, err
    assert "several template files" not in err
    assert statuses(out) == {}  # nothing changed where the project gets its files


@pytest.mark.integration
@pytest.mark.regression
def test_update_merges_a_moved_file_against_its_old_path(synced: Fixture) -> None:
    synced.edit_child("NOTES.md", "# Notes\n\nline one\n\nline two\n\nline three, mine\n")
    move_into_child(synced, "# Notes\n\nline one, theirs\n\nline two\n\nline three\n")
    code, out, err = synced.check()
    assert code == 0, err
    assert statuses(out) == {"child/NOTES.md": "merged"}
    code, _out, err = synced.update()
    assert code == 0, err
    merged = "# Notes\n\nline one, theirs\n\nline two\n\nline three, mine\n"
    assert synced.read("NOTES.md") == merged
    assert synced.read("docs/index.md") == "# docs\n"
