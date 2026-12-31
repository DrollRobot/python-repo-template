"""Tests for the real template: its template.toml and the projects it makes.

Each test works on a committed copy of the template's working tree, so it checks
uncommitted changes too, and neither the real index nor a git hook's environment
matters. Git identity and config are pinned through environment variables.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import template_sync as ts

pytestmark = pytest.mark.slow  # pre-commit runs skip this file; CI runs it

GIT = shutil.which("git") or "git"

_TEST_GIT_ENV = {
    "GIT_AUTHOR_NAME": "template-sync-test",
    "GIT_AUTHOR_EMAIL": "template-sync-test@example.invalid",
    "GIT_COMMITTER_NAME": "template-sync-test",
    "GIT_COMMITTER_EMAIL": "template-sync-test@example.invalid",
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
    """Run git in ``cwd`` and return its stdout."""
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return proc.stdout


def commit_all(root: Path, msg: str = "c") -> str:
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", msg)
    return sh(root, "rev-parse", "HEAD").strip()


def run(*argv: object) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ts.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
# What a project may not contain anywhere but .template.toml: the template's
# names, its handle, its tooling, and placeholders that `new` was given values for.
TEMPLATE_TRACES = (
    "DrollRobot",
    "python_repo_template",
    "python-repo-template",
    "template_sync",
    "template.toml",
    "TEMPLATE SETUP",
    "TEMPLATE NOTES",
    "template-only",
    "<COPYRIGHT HOLDER>",
    "<COPYRIGHT YEAR>",
    "<COMPANY>",
)
PROJECT_VALUES = (
    "--set", "project=my-widget", "--set", "github_user=octo-dev",
    "--set", "copyright_holder=Jane Doe", "--set", "copyright_year=2026",
    "--set", "company=Widget Co", "--remote-url", "https://github.com/octo-dev/my-widget",
)  # fmt: skip
# Integration tests skip the bootstrap ([new] in template.toml): it needs uv and
# the network. The live e2e test runs it.
NO_BOOTSTRAP = "--no-bootstrap"
# A Python version literal (3.10 .. 3.19) that isn't part of a longer version.
PYTHON_VERSION = re.compile(r"(?<![\d.])3\.1\d(?!\d)")
# Shipped texts holding a version that looks like a Python version but is not
# one, and that no token's exempt list names because they lack its literal.
# They reach every project as written.
NOT_THE_PYTHON_VERSION = (
    '"idna>=3.15"',  # a security floor
    'idna = { safe-floor = "3.15"',  # the same floor
    "oldest uv that can install Python 3.15",  # true in every project
)


def _features(choice: str) -> list[str]:
    """``--feature`` flags for a named feature set of the real manifest.

    ``no-secrets`` is the defaults with secret storage off: the config system
    without the code its own test files must not depend on.
    """
    if choice == "defaults":
        return []
    if choice == "no-secrets":
        return [
            flag
            for name in ("secret_storage", "keyring", "keyvault")
            for flag in ("--feature", f"{name}=false")
        ]
    manifest = ts.load_manifest(ROOT)
    flags = []
    for name in manifest.features:
        on = choice == "all-on" and (name == "license_mit" or not name.startswith("license_"))
        flags += ["--feature", f"{name}={'true' if on else 'false'}"]
    return flags


def _sample_tests(choice: str) -> list[str] | None:
    """Return the test files the gate test runs in one of its sample projects.

    A sample runs only the tests its feature set is there to check, since each
    run costs about as much as this repo's own suite.

    Args:
        choice: The sample's feature set.

    Returns:
        ``None`` to run no tests, an empty list to run every test the sample
        has, or the files to run.
    """
    if choice in ("all-on", "all-off"):
        return []
    if choice == "no-secrets-pinned":
        files = [
            rule.pattern
            for rule in ts.load_manifest(ROOT).rules
            if rule.feature == "config_system" and rule.pattern.startswith("tests/test_")
        ]
        assert files, "an empty list would run every test"
        return files
    return None


def _supported_pythons(manifest: ts.Manifest) -> list[str]:
    """Return the Python versions the template supports, oldest first.

    They are read from the all-supported alias of the CI matrix token.
    """
    ci_token = next(t for t in manifest.tokens.values() if t.format == 'python: ["{}"]')
    return PYTHON_VERSION.findall(ci_token.aliases["all-supported"])


@pytest.fixture(scope="module")
def real_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A committed copy of the real template's working tree, as a throwaway repo.

    The working tree rather than HEAD, so the tests check uncommitted changes
    too; a copy, so neither the real index nor a git hook's environment matters.
    """
    snapshot = tmp_path_factory.mktemp("real") / "python_repo_template"
    listed = sh(ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    with pytest.MonkeyPatch.context() as mp:
        for key, value in _TEST_GIT_ENV.items():
            mp.setenv(key, value)
        for key in _GIT_HOOK_VARS:
            mp.delenv(key, raising=False)
        mp.setenv("GIT_CONFIG_GLOBAL", str(tmp_path_factory.mktemp("home") / "gitconfig"))
        for rel in listed.split("\0"):
            src = ROOT / rel
            if rel and src.is_file():
                dst = snapshot / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        sh(snapshot, "init", "-q")
        commit_all(snapshot, "snapshot")
    return snapshot


@pytest.mark.integration
def test_real_template_validates_without_warnings(real_template: Path) -> None:
    code, out, err = run("--template", real_template, "validate")
    assert code == 0, err
    assert "warning:" not in out


@pytest.mark.integration
@pytest.mark.parametrize("choice", ["defaults", "all-off", "all-on", "no-secrets"])
def test_real_template_new_project_is_clean(real_template: Path, choice: str) -> None:
    project = real_template.parent / f"my-widget-{choice}"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        *_features(choice),
    )  # fmt: skip
    assert code == 0, err
    cfg = tomllib.loads((project / ts.CHILD_CONFIG_NAME).read_text())
    on = {name for name, value in cfg["features"].items() if value}

    shipped = [p for p in sh(project, "ls-files").split() if p != ts.CHILD_CONFIG_NAME]
    hits = [f"{p}: path" for p in shipped for t in TEMPLATE_TRACES if t in p]
    for rel in shipped:
        data = (project / rel).read_bytes()
        if ts.is_binary(data):
            continue
        for n, line in enumerate(data.decode("utf-8").split("\n"), 1):
            # A project has a config of its own, so its files may name it.
            text = line.replace(ts.CHILD_CONFIG_NAME, "")
            hits += [f"{rel}:{n}: {t}" for t in TEMPLATE_TRACES if t in text]
            if ts.marker_on(line):
                hits.append(f"{rel}:{n}: leftover marker")
    assert hits == []
    assert not [p for p in shipped if p.startswith("child/")]

    pyproject = tomllib.loads((project / "pyproject.toml").read_text())
    assert pyproject["project"]["name"] == "my-widget"
    assert "scripts" in pyproject["tool"]["vulture"]["paths"]  # wait_for_ci.py ships to all
    assert (project / "scripts").is_dir()
    if "container_job" in on:
        entrypoint = next(
            line for line in (project / "Dockerfile").read_text().splitlines()
            if line.startswith("ENTRYPOINT")
        )  # fmt: skip
        assert any(f'"{name}"' in entrypoint for name in pyproject["project"]["scripts"])


# log.py and style.py have to pass with either feature alone, which no CI sample project has,
# and with both, which only the live sample test checks.
@pytest.mark.integration
@pytest.mark.parametrize(("logs", "rich"), [("true", "false"), ("false", "true"), ("true", "true")])
def test_real_template_with_logging_or_rich_is_clean(
    real_template: Path, logs: str, rich: str
) -> None:
    project = real_template.parent / f"my-widget-logging-{logs}-rich-{rich}"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        "--feature", f"logging={logs}", "--feature", f"rich={rich}",
    )  # fmt: skip
    assert code == 0, err
    for gate in (["ruff", "check", "."], ["ruff", "format", "--check", "."], ["vulture"]):
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [sys.executable, "-m", *gate], cwd=project, capture_output=True, text=True, check=False
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.integration
def test_real_template_links_use_the_repo_owner_and_name(real_template: Path) -> None:
    # A repo owned by an organization and spelled unlike the package: every link
    # takes the repo's owner and spelling; the GitHub user stays the person's.
    project = real_template.parent / "repo-links"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        "--set", "project=my_widget", "--remote-url", "git@github.com:acme-org/my-widget.git",
        *_features("all-on"),
    )  # fmt: skip
    assert code == 0, err
    linked: dict[str, set[str]] = {}
    for rel in sh(project, "ls-files").split():
        text = (project / rel).read_text("utf-8", "replace")
        assert not re.search(r"github\.com/octo-dev/|octo-dev\.github\.io", text), rel
        for name in re.findall(r"(?:github\.com/acme-org/|acme-org\.github\.io/)([\w.-]+)", text):
            linked.setdefault(rel, set()).add(name.removesuffix(".git"))
    expected = {
        "README.md", "CHANGELOG.md", "CONTRIBUTING.md", "mkdocs.yml", "docs/development.md",
        ".github/ISSUE_TEMPLATE/config.yml",
    }  # fmt: skip
    assert {rel for rel, names in linked.items() if names == {"my-widget"}} >= expected
    assert {rel: names for rel, names in linked.items() if "my_widget" in names} == {}
    for rel in ("CONTRIBUTING.md", "docs/development.md"):
        assert "github.com/acme-org/my-widget.git\ncd my-widget\n" in (project / rel).read_text()
    assert 'assignees: ["octo-dev"]' in (project / ".github/dependabot.yml").read_text()
    assert "[octo-dev](https://github.com/octo-dev)" in (project / "SECURITY.md").read_text()


def shipped_texts(project: Path) -> dict[str, str]:
    """Return the text of every file ``new`` wrote, less the project config."""
    names = sh(project, "ls-files").split()
    return {
        name: (project / name).read_text("utf-8", "replace")
        for name in names
        if name != ts.CHILD_CONFIG_NAME
    }


@pytest.mark.integration
def test_real_template_links_use_the_projects_ghe_com_host(real_template: Path) -> None:
    project = real_template.parent / "ghe-links"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        "--remote-url", "octo@octo.ghe.com:acme-org/my-widget.git", *_features("all-on"),
    )  # fmt: skip
    assert code == 0, err
    texts = shipped_texts(project)
    for rel in (
        "README.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "mkdocs.yml",
        "docs/development.md",
    ):
        assert "https://octo.ghe.com/acme-org/my-widget" in texts[rel], rel
    assert "[octo-dev](https://octo.ghe.com/octo-dev)" in texts["SECURITY.md"]
    assert texts[".github/dependabot.yml"].count('assignees: ["octo-dev"]') == 3
    wrong = re.compile(r"github\.com[/:](?:acme-org|octo-dev)|github\.io")
    assert [rel for rel, text in texts.items() if wrong.search(text)] == []


@pytest.mark.integration
@pytest.mark.parametrize("choice", ["defaults", "all-on", "all-off"])
def test_real_template_without_a_remote_has_no_repo_links(real_template: Path, choice: str) -> None:
    project = real_template.parent / f"offline-{choice}"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *_features(choice),
        "--set", "copyright_holder=Jane Doe", "--set", "copyright_year=2026",
        "--set", "company=Widget Co",
    )  # fmt: skip
    assert code == 0, err
    assert sh(project, "remote") == ""
    texts = shipped_texts(project)
    left_out = (
        *TEMPLATE_TRACES, "https://none", "github.io", "assignees:", "ci.yml/badge.svg",
        "git clone", "repo_url", "[Unreleased]: ",
    )  # fmt: skip
    # The scripts and their tests handle such links; they do not hold the project's own.
    prose = {rel: text for rel, text in texts.items() if not rel.endswith(".py")}
    hits = [f"{rel}: {text}" for rel, body in prose.items() for text in left_out if text in body]
    assert hits == []
    assert [rel for rel, text in prose.items() if "[](" in text or "\n\n\n\n" in text] == []
    assert ".github/workflows/ci.yml" in texts
    for rel, text in texts.items():
        if rel.startswith(".github/") and rel.endswith(".yml"):
            assert yaml.safe_load(text), rel
    if choice != "all-off":
        assert "`CONTRIBUTING.md`" in texts["docs/development.md"]
        assert "**Email:** FIXME" in texts["SECURITY.md"]


@pytest.mark.unit
def test_a_link_to_someone_elses_repo_keeps_its_host() -> None:
    manifest = ts.load_manifest(ROOT)
    values = manifest.placeholder_values() | {
        "github_host": "octo.ghe.com", "github_user": "jane", "repo_owner": "acme", "repo": "w",
    }  # fmt: skip
    in_readme = manifest.replacements_in(manifest.replacements(values), "child/README.md")
    other = "[uv](https://github.com/astral-sh/uv)"
    own = "[CI](https://github.com/DrollRobot/python-repo-template/actions)"
    assert ts.substitute(other, in_readme) == other
    assert ts.substitute(own, in_readme) == "[CI](https://octo.ghe.com/acme/w/actions)"
    # validate reports such a link, so its author decides what it means.
    errors, _warnings = ts._validate_limited_tokens(
        manifest, {"child/README.md": f"{own}\n{other}\n"}
    )
    assert [e.split(": ")[0] for e in errors] == ["child/README.md:2"]


@pytest.mark.unit
def test_the_host_tokens_own_file_links_only_to_the_github_user() -> None:
    # validate does not check a limited token inside its own files.
    manifest = ts.load_manifest(ROOT)
    literal = "](https://github.com/"
    globs = manifest.tokens[literal].files
    assert globs
    for path in globs:
        text = (ROOT / path).read_text("utf-8")
        assert text.count(literal) == text.count(f"{literal}DrollRobot"), path


@pytest.mark.integration
@pytest.mark.parametrize("choice", ["all-on", "all-off"])
def test_real_template_agent_docs_match_the_features(real_template: Path, choice: str) -> None:
    # The agent rules name a feature's files only in a project that has the feature.
    project = real_template.parent / f"agent-docs-{choice}"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        *_features(choice),
    )  # fmt: skip
    assert code == 0, err
    agents = (project / "AGENTS.md").read_text()
    testing = (project / "AGENTS.TESTING.md").read_text()
    on = choice == "all-on"
    assert ("src/my_widget/config/schema.py" in agents) is on
    assert ("src/my_widget/config/secrets.py" in agents) is on
    assert "never in plain text on disk" in agents
    assert ("mark_remote_disposable.py" in testing) is on
    assert ("no remote check" in testing) is not on
    assert ("pytest-timing compare" in testing) is on


@pytest.mark.integration
@pytest.mark.parametrize(("flag", "on"), [("true", True), ("false", False), (None, False)])
def test_real_template_publishes_docs_only_with_github_pages(
    real_template: Path, flag: str | None, on: bool
) -> None:
    # Every mkdocs project builds a docs site. Only github_pages publishes it, so
    # only then does the project get the workflow and link to the Pages URL. A
    # project that never chooses (flag None) does not publish.
    project = real_template.parent / f"pages-{flag or 'default'}"
    choice = [] if flag is None else ["--feature", f"github_pages={flag}"]
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        "--feature", "mkdocs=true", *choice,
    )  # fmt: skip
    assert code == 0, err
    assert (project / "mkdocs.yml").is_file()
    assert (project / ".github/workflows/docs.yml").is_file() is on
    assert (project / "tests/test_docs_workflow.py").is_file() is on
    for rel in ("README.md", ".github/ISSUE_TEMPLATE/config.yml"):
        assert ("github.io" in (project / rel).read_text()) is on, rel


@pytest.mark.integration
@pytest.mark.parametrize(("flag", "on"), [("true", True), ("false", False), (None, False)])
def test_real_template_records_timings_only_with_pytest_timing(
    real_template: Path, flag: str | None, on: bool
) -> None:
    # pytest-timing is alpha software, so a project gets it only by asking.
    project = real_template.parent / f"timing-{flag or 'default'}"
    choice = [] if flag is None else ["--feature", f"pytest_timing={flag}"]
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES, *choice
    )
    assert code == 0, err
    assert (project / "tests/timing_recorder.py").is_file() is on
    assert (project / "tests/test_timing_recorder.py").is_file() is on
    assert ("tests.timing_recorder" in (project / "tests/conftest.py").read_text()) is on
    groups = tomllib.loads((project / "pyproject.toml").read_text())["dependency-groups"]
    assert ("pytest-timing==0.4.0" in groups["test"]) is on
    assert ('"pytest-timing"' in (project / ".github/dependabot.yml").read_text()) is on


@pytest.mark.integration
@pytest.mark.parametrize(
    ("license_answer", "license_keys"),
    [
        ("mit", {"copyright_holder", "copyright_year"}),
        ("apache", {"copyright_holder", "copyright_year"}),
        ("gnu", set()),
        ("proprietary", {"copyright_holder", "copyright_year", "company"}),
        ("none", set()),
    ],
)
def test_real_template_asks_only_for_the_values_its_license_uses(
    real_template: Path,
    monkeypatch: pytest.MonkeyPatch,
    license_answer: str,
    license_keys: set[str],
) -> None:
    flags = []
    for name in ts.load_manifest(real_template).features:
        if not name.startswith("license"):
            flags += ["--feature", f"{name}=false"]
    ask = mock.Mock(
        side_effect=lambda prompt: license_answer if prompt.startswith("license ") else ""
    )
    monkeypatch.setattr("sys.stdin", mock.Mock(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", ask)
    project = real_template.parent / f"asks-{license_answer}"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP,
        "--set", "project=my-widget", "--set", "github_user=octo-dev", *flags,
    )  # fmt: skip
    assert code == 0, err
    asked = {c.args[0].split(" ", 1)[0] for c in ask.call_args_list}
    assert asked == {"license", "python", "Remote", *license_keys}
    # No license: no LICENSE file, and no License section in the README.
    licensed = license_answer != "none"
    assert (project / "LICENSE").exists() is licensed
    assert ("## License" in (project / "README.md").read_text()) is licensed


@pytest.mark.integration
def test_real_template_skips_features_whose_requirement_is_declined(
    real_template: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Decline config_system; take the default for everything else.
    ask = mock.Mock(side_effect=lambda prompt: "n" if prompt.startswith("config_system ") else "")
    monkeypatch.setattr("sys.stdin", mock.Mock(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", ask)
    project = real_template.parent / "no-config"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "--set", "github_user=octo-dev"
    )
    assert code == 0, err
    asked = {c.args[0].split(" ", 1)[0] for c in ask.call_args_list}
    # secret_storage requires config_system; keyring and keyvault require secret_storage.
    dependents = {"secret_storage", "keyring", "keyvault"}
    assert "config_system" in asked
    assert not asked & dependents
    features = tomllib.loads((project / ts.CHILD_CONFIG_NAME).read_text())["features"]
    assert not any(features[name] for name in dependents)


@pytest.mark.integration
@pytest.mark.parametrize("python", [None, "3.12", "all-supported"])
def test_real_template_python_versions(real_template: Path, python: str | None) -> None:
    project = real_template.parent / f"python-{python}"
    extra = ("--set", f"python={python}") if python else ()
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES, *extra
    )
    assert code == 0, err
    manifest = ts.load_manifest(real_template)
    # The template is all-supported, so `new` without a value gives that.
    assert manifest.placeholder_values()["python"] == "all-supported"
    supported = _supported_pythons(manifest)
    oldest, newest = supported[0], supported[-1]
    assert supported == [f"3.{m}" for m in range(int(oldest[2:]), int(newest[2:]) + 1)]
    kept = (*manifest.tokens[oldest].exempt, *NOT_THE_PYTHON_VERSION)
    if python in (None, "all-supported"):
        dev, requires, badge = oldest, f">={oldest}", f"python-{oldest}%2B-blue"
        matrix = supported
    else:
        dev = python
        requires, badge, matrix = f"=={dev}.*", f"python-{dev}-blue", [dev]
    pyproject = tomllib.loads((project / "pyproject.toml").read_text())
    assert pyproject["project"]["requires-python"] == requires
    assert pyproject["tool"]["mypy"]["python_version"] == dev
    # PyYAML's build setting reaches only the projects whose CI runs the newest Python.
    assert ("extra-build-variables" in pyproject["tool"]["uv"]) is (newest in matrix)
    assert (project / ".python-version").read_text() == f"{dev}\n"
    assert (
        f"python: {matrix}".replace("'", '"') in (project / ".github/workflows/ci.yml").read_text()
    )
    assert badge in (project / "README.md").read_text()
    # Security floors that hold the version string reach every project as the
    # template wrote them.
    template_pyproject = tomllib.loads((real_template / "pyproject.toml").read_text())
    audit, extras = "audit-dependencies", "optional-dependencies"
    assert pyproject["tool"][audit] == template_pyproject["tool"][audit]
    assert (
        pyproject["project"][extras]["keyvault"]
        == (template_pyproject["project"][extras]["keyvault"])
    )
    # Any other version the project names is a spelling the manifest doesn't
    # tokenise, left at the template's own version. Texts whose version is not
    # the Python version reach projects as written, so they are left out.
    stray: dict[str, set[str]] = {}
    found: set[str] = set()
    for path in project.rglob("*"):
        relative = path.relative_to(project)
        if path.is_file() and ".git" not in relative.parts:
            text = path.read_text("utf-8", "replace")
            for kept_text in kept:
                if kept_text in text:
                    found.add(kept_text)
                    text = text.replace(kept_text, "")
            for version in PYTHON_VERSION.findall(text):
                if version not in matrix:
                    stray.setdefault(version, set()).add(relative.as_posix())
    assert stray == {}
    # Some exempt texts sit in files of features that are off by default.
    assert set(NOT_THE_PYTHON_VERSION) <= found


@pytest.fixture
def _sample_projects_requested(request: pytest.FixtureRequest) -> None:
    """Skip a test that runs a whole project's gates unless the run asks for it.

    Each project installs its dependencies and runs its gates, which takes
    several minutes of CPU time. CI asks for it.
    """
    if not request.config.getoption("--run-sample-projects"):
        pytest.skip("needs --run-sample-projects (CI passes it)")


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.live  # the bootstrap's uv sync fetches the project's dependencies
@pytest.mark.usefixtures("_sample_projects_requested")
@pytest.mark.parametrize("choice", ["defaults", "all-off", "all-on", "no-secrets-pinned"])
def test_real_template_new_project_passes_its_gates(
    real_template: Path, choice: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = real_template.parent / f"gates-{choice}"
    if choice == "no-secrets-pinned":
        # Two independent choices in one project, because each project is slow:
        # no secret storage, and one Python version, the newest supported.
        newest = _supported_pythons(ts.load_manifest(real_template))[-1]
        extra = [*_features("no-secrets"), "--set", f"python={newest}"]
    else:
        extra = _features(choice)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    # No origin: with one, the settings script that runs after `new` would ask GitHub
    # about a repo that is not ours.
    code, out, err = run(
        "--template", real_template, "new", project, "-y", *PROJECT_VALUES,
        "--remote-url", "", "--set", "github_host=github.com", *extra,
    )  # fmt: skip
    assert code == 0, err
    # The bootstrap ran: version reset, dependencies locked, baseline scanned, hooks
    # installed, and all of it staged.
    assert tomllib.loads((project / "pyproject.toml").read_text())["project"]["version"] == "0.1.0"
    assert "results" in json.loads((project / ".secrets.baseline").read_text())
    assert {"uv.lock", ".secrets.baseline"} <= set(sh(project, "ls-files").split())
    assert sh(project, "diff", "--name-only") == ""
    assert sh(project, "ls-files", "--others", "--exclude-standard") == ""
    assert (project / ".git" / "hooks" / "pre-commit").is_file()
    assert (project / ".git" / "hooks" / "pre-push").is_file()
    assert "detect-secrets audit .secrets.baseline" in out
    uv = shutil.which("uv") or "uv"
    gates = [
        ["sync", "--all-groups", "--all-extras"],
        ["run", "ruff", "check", "."],
        ["run", "ruff", "format", "--check", "."],
        ["run", "mypy"],
        ["run", "vulture"],
    ]
    tests = _sample_tests(choice)
    if tests is not None:
        gates.append(
            ["run", "pytest", "-m", "not live", "-q", "-rs", "-p", "no:cacheprovider", *tests]
        )
    for args in gates:
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [uv, *args], cwd=project, capture_output=True, text=True, check=False
        )
        assert proc.returncode == 0, f"uv {' '.join(args)}:\n{proc.stdout}\n{proc.stderr}"
    if tests is not None:
        # A feature's tests ship with the feature, so none skips because secret
        # storage is missing. proc is the pytest run; -rs lists each skip's reason.
        skips = [line for line in proc.stdout.splitlines() if line.startswith("SKIPPED")]
        assert [line for line in skips if "secret" in line.split(": ", 1)[-1].lower()] == []


# --- image.yml: a security merge with no release never moves a version tag ---

IMAGE_WORKFLOW = ROOT / ".github" / "workflows" / "image.yml"
BASH = shutil.which("bash")
_DIGEST = "sha256:" + "1" * 64
_FAKE_AZ = f"""#!/bin/sh
echo "az $*" >> "$LOG"
case "$*" in
  *"manifest show-metadata"*)
    [ "$EXISTS" = 1 ] && echo "{_DIGEST}" && exit 0
    echo "ERROR: manifest not found" >&2
    exit 1;;
esac
"""
_FAKE_DOCKER = f"""#!/bin/sh
echo "docker $*" >> "$LOG"
case "$*" in
  "image inspect"*) echo "$REGISTRY.azurecr.io/$NAME@{_DIGEST}";;
esac
"""


def push_step(features: frozenset[str]) -> tuple[str, dict[str, str]]:
    """Read the "Push the image" step as a project with these features gets it.

    Returns:
        The step's script, and the environment values it sets that are not
        GitHub expressions.
    """
    text, _ = ts.apply_markers(
        IMAGE_WORKFLOW.read_text(encoding="utf-8"), features, {}, where="image.yml"
    )
    lines = text.splitlines()
    start = lines.index("        id: push")
    run = next(i for i in range(start, len(lines)) if lines[i] == "        run: |")
    env = {}
    for line in lines[start:run]:
        key, _, value = line.strip().partition(": ")
        if value and not value.startswith("${{") and key.isupper():
            env[key] = value.strip('"')
    script = []
    for line in lines[run + 1 :]:
        if line.strip() and not line.startswith(" " * 10):
            break
        script.append(line[10:])
    return "\n".join(script) + "\n", env


def run_push_step(tmp_path: Path, features: frozenset[str], *, exists: bool) -> tuple[str, str]:
    """Run the push step with fake ``az`` and ``docker`` on a push to main.

    Returns:
        What the fakes were asked to do, and what the step wrote to ``$GITHUB_OUTPUT``.
    """
    script, env = push_step(features)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("az", _FAKE_AZ), ("docker", _FAKE_DOCKER)):
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    (tmp_path / "step.sh").write_text(script, encoding="utf-8", newline="\n")
    output, log = tmp_path / "output", tmp_path / "log"
    output.touch()
    log.touch()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(log),
            "EXISTS": "1" if exists else "0",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_SHA": "a" * 40,
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
            "REGISTRY": "reg",
            "VERSION": "1.2.4",
            "NAME": "proj",
            "IMAGE": "proj:ci",
        }
    )
    assert BASH is not None
    subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [BASH, "--noprofile", "--norc", "-eo", "pipefail", "step.sh"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
    )
    return log.read_text(encoding="utf-8"), output.read_text(encoding="utf-8")


def pushed_tags(log: str) -> list[str]:
    return [line.rsplit(":", 1)[1] for line in log.splitlines() if line.startswith("docker push")]


@pytest.mark.integration
@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize(
    ("features", "exists", "tags", "points_jobs"),
    [
        # Released already, and releases are automatic: push nothing, leave the jobs.
        ({"container_job", "security_automerge", "security_autorelease"}, True, [], False),
        # Released already, no automatic releases: the fix reaches the jobs under
        # its commit tag, and the version tag stays on the released image.
        ({"container_job", "security_automerge"}, True, ["a" * 40], True),
        # A new version is published under both tags.
        ({"container_job", "security_automerge"}, False, ["1.2.4", "a" * 40], True),
        ({"container_job", "security_automerge", "security_autorelease"}, False,
         ["1.2.4", "a" * 40], True),
        # Without security auto-merge the registry is not asked.
        ({"container_job"}, True, ["1.2.4", "a" * 40], True),
    ],
)  # fmt: skip
def test_image_push_never_moves_a_released_version_tag(
    tmp_path: Path, features: set[str], exists: bool, tags: list[str], points_jobs: bool
) -> None:
    log, output = run_push_step(tmp_path, frozenset(features), exists=exists)
    assert pushed_tags(log) == tags
    assert ("image=" in output) is points_jobs
    assert ("show-metadata" in log) is ("security_automerge" in features)


# --- steps that let CI and Dependabot read private libraries ---

WORKFLOWS = ROOT / ".github" / "workflows"
GIT = shutil.which("git") or "git"
LIBRARY_WORKFLOWS = ("ci.yml", "audit.yml", "docs.yml", "image.yml")


def workflow_steps(name: str) -> list[dict[str, Any]]:
    """Every step of a workflow, in order."""
    jobs = yaml.safe_load((WORKFLOWS / name).read_text("utf-8"))["jobs"].values()
    return [step for job in jobs for step in job.get("steps", [])]


def run_step(step: dict[str, Any], cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a step's script the way GitHub's ``shell: bash`` does."""
    assert BASH is not None
    return subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=cwd,
        env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(cwd), **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", LIBRARY_WORKFLOWS)
def test_library_steps_match_in_every_workflow(name: str) -> None:
    steps = workflow_steps(name)
    at = next(i for i, step in enumerate(steps) if step.get("id") == "library-1")
    token, git = steps[at], steps[at + 1]
    assert token["if"] == "${{ vars.LIB_OWNER_LIBRARY_CLIENT_ID != '' }}"
    assert token["with"] == {
        "github-api-url": "https://api.github.com",
        "client-id": "${{ vars.LIB_OWNER_LIBRARY_CLIENT_ID }}",
        "private-key": "${{ secrets.LIB_OWNER_LIBRARY_APP_KEY }}",
        "owner": "library-owner",
        "repositories": "library",
    }
    assert git["if"] == "${{ steps.library-1.outputs.token != '' }}"
    assert git["env"] == {
        "TOKEN": "${{ steps.library-1.outputs.token }}",
        "LIBRARY": "github.com/library-owner/library",
    }
    text = (WORKFLOWS / name).read_text("utf-8")
    assert "GH_APP_" not in text
    # git compares addresses with capitals, so LIBRARY must be spelled as the dependency is.
    assert "capitals included" in text


@pytest.mark.integration
@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("name", ["ci.yml", "image.yml"])
def test_git_uses_each_librarys_own_token(tmp_path: Path, name: str) -> None:
    (step,) = [s for s in workflow_steps(name) if s.get("name") == "Let git read private library 1"]
    config = tmp_path / "gitconfig"
    config.touch()
    env = {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}
    # One name starts with the other, so git must pick the longer match.
    for token, library in (("T1", "github.com/o/my-lib"), ("T2", "github.com/o/my-lib-extra")):
        done = run_step(step, tmp_path, TOKEN=token, LIBRARY=library, **env)
        assert done.returncode == 0, done.stderr

    def url(address: str) -> str:
        return subprocess.run(  # noqa: S603
            [GIT, "ls-remote", "--get-url", address],
            cwd=tmp_path,
            env={"PATH": os.environ["PATH"], **env},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    signed_in = "https://x-access-token:{}@github.com/o/{}"
    assert url("https://github.com/o/my-lib.git") == signed_in.format("T1", "my-lib.git")
    assert url("https://github.com/o/my-lib-extra") == signed_in.format("T2", "my-lib-extra")
    assert url("https://github.com/other/repo") == "https://github.com/other/repo"


@pytest.mark.integration
@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize(
    ("tokens", "history", "in_files", "passes"),
    [
        (("T-one", "T-two"), "RUN uv sync", "", True),
        (("T-one", "T-two"), "RUN echo T-two", "", False),
        (("T-one", "T-two"), "RUN uv sync", "T-two", False),
        # No library is set up, so there is no token to look for.
        ((), "RUN uv sync", "", True),
    ],
)
def test_the_image_token_check_reads_every_token(
    tmp_path: Path, tokens: tuple[str, ...], history: str, in_files: str, passes: bool
) -> None:
    (step,) = [
        s for s in workflow_steps("image.yml") if s.get("name") == "Check the image holds no token"
    ]
    (tmp_path / "docker").write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  history*) echo "$HISTORY";;\n'
        '  run*T="$IN_FILES"*) [ -n "$IN_FILES" ] && echo /found;;\n'
        "  *) exit 1;;\n"
        "esac\n",
        newline="\n",
    )
    (tmp_path / "docker").chmod(0o755)
    (tmp_path / "gitconfig").write_text(
        "".join(
            f'[url "https://x-access-token:{token}@github.com/o/{token}"]\n'
            f"\tinsteadOf = https://github.com/o/{token}\n"
            for token in tokens
        )
    )
    done = run_step(
        step,
        tmp_path,
        PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        IMAGE="proj:ci",
        HISTORY=history,
        IN_FILES=in_files,
    )
    assert (done.returncode == 0) is passes, done.stdout + done.stderr


@pytest.mark.unit
def test_the_image_build_gets_the_git_settings_file() -> None:
    (build,) = [s for s in workflow_steps("image.yml") if s.get("name") == "Build the image"]
    assert build["with"]["secret-files"] == "gitconfig=${{ runner.temp }}/gitconfig"
    dockerfile = (ROOT / "Dockerfile").read_text("utf-8")
    assert dockerfile.count("--mount=type=secret,id=gitconfig") == 2
    assert "gh_token" not in dockerfile


@pytest.mark.unit
def test_dependabot_registry_can_be_uncommented() -> None:
    text, _ = ts.apply_markers(
        (ROOT / ".github" / "dependabot.yml").read_text("utf-8"),
        frozenset({"private_repo_deps"}),
        {"github_host": "github.com"},
        where="dependabot.yml",
    )
    text = re.sub(r"(?m)^( *)# (registries:| {2,}\S)", r"\1\2", text)
    config = yaml.safe_load(text)
    assert config["registries"] == {
        "library-owner": {
            "type": "git",
            "url": "https://github.com",
            "username": "x-access-token",
            "password": "${{ secrets.DEPENDABOT_PAT_LIBRARY_OWNER }}",
        }
    }
    uv = [entry for entry in config["updates"] if entry["package-ecosystem"] == "uv"]
    assert [entry.get("registries") for entry in uv] == ["*", "*"]


@pytest.mark.unit
def test_the_settings_script_runs_after_every_sync_without_syncing_the_project() -> None:
    # It is standard library only; a sync could rewrite uv.lock in the middle of an update.
    manifest = ts.load_manifest(ROOT)
    assert [step.run for step in manifest.after_sync] == [
        ("uv", "run", "--no-project", "scripts/github_settings.py")
    ]
    assert manifest.features["security_automerge"].after_sync == ()


@pytest.mark.integration
def test_real_template_ships_the_settings_script_to_every_project(real_template: Path) -> None:
    project = real_template.parent / "settings-all-off"
    code, _out, err = run(
        "--template", real_template, "new", project, NO_BOOTSTRAP, "-y", *PROJECT_VALUES,
        *_features("all-off"),
    )  # fmt: skip
    assert code == 0, err
    for rel in ("scripts/github_settings.py", "tests/test_github_settings.py"):
        assert "template-only" not in (project / rel).read_text(), rel
    vulture = tomllib.loads((project / "pyproject.toml").read_text())["tool"]["vulture"]
    assert "do_GET" in vulture["ignore_names"]

    # GitHub opens security pull requests against main, and ignores an entry with target-branch.
    config = yaml.safe_load((project / ".github/dependabot.yml").read_text())
    uv = [entry for entry in config["updates"] if entry["package-ecosystem"] == "uv"]
    assert len(uv) == 2
    (security,) = [entry for entry in uv if "target-branch" not in entry]
    assert security["open-pull-requests-limit"] == 0
    assert security["assignees"] == ["octo-dev"]
