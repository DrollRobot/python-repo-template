"""Release logic for merging Dependabot security fixes on their own.

A GitHub Actions workflow runs this script on the runner's system Python, so it
must parse and run on Python 3.11 and later, and it uses only the standard
library. It never calls ``uv``, ``pip`` or anything that installs or builds
dependencies.

Most of it is pure logic: lockfile differences, version numbers and changelog
edits. The ``select`` command talks to GitHub through the ``gh`` program, which
reads its token from ``GH_TOKEN``; this script never handles tokens. It reads
the checked-out ``main`` with plain git commands, and a pull request's files
through the GitHub API. It never checks out or runs a pull request's code.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

DEPENDABOT = "dependabot[bot]"
CHECK_NAME = "CI summary"
ALLOWED_DEPENDABOT_FILES = frozenset({"pyproject.toml", "uv.lock"})
_ACTIONS_PREFIX = "dependabot/github_actions/"
_MERGE_BACK_PREFIX = "security-merge-back/"
_MAIN = "main"
_DEVELOP = "develop"
# GitHub lists at most this many files for one commit.
_COMMIT_FILE_LIMIT = 300
# GitHub lists at most this many commits for one pull request, even with paging.
_COMMIT_LIST_LIMIT = 250
_HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")
_NAME_RUNS = re.compile(r"[-_.]+")
_AUDIT_SCHEMA_VERSION = "preview"
_LINK_LINE = re.compile(r"^\[(?P<label>[^\]]+)\]: \S+")
_SECTION_HEADING = re.compile(r"^## \[(?P<label>[^\]]+)\]")
_UNRELEASED_HEADING = "## [Unreleased]"
_NO_CHANGES_LINE = "No user-facing changes."
_RELEASE_TITLE = "Security updates"
_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_RELEASE_NUMBERS = re.compile(r"^\d+(?:\.\d+)*")
_VERSION_LINE = re.compile(r'^(?P<head>version\s*=\s*)"[^"]*"(?P<tail>.*)$', re.DOTALL)
_EXTRA_PREFIX = "extra:"


@dataclass(frozen=True)
class PackageChange:
    """One package whose version differs between two lockfiles.

    Attributes:
        name: Package name as written in the lockfile.
        old: Version in the old lockfile, or None when the package is new.
        new: Version in the new lockfile, or None when the package was removed.
    """

    name: str
    old: str | None
    new: str | None


@dataclass(frozen=True)
class Advisory:
    """One known vulnerability reported by ``uv audit``.

    Attributes:
        id: The advisory id shown to people, such as a GHSA id.
        package: Name of the affected package.
        summary: One-line description of the problem.
    """

    id: str
    package: str
    summary: str


def lock_version_sets(lock_text: str) -> dict[str, frozenset[str]]:
    """Read every version of every package from a ``uv.lock`` file.

    uv lists a package more than once when different Python versions or markers
    resolve to different versions.

    Args:
        lock_text: Contents of the lockfile.

    Returns:
        Package name -> all versions listed for it.
    """
    found: dict[str, set[str]] = {}
    for package in tomllib.loads(lock_text).get("package", []):
        if "version" in package:
            found.setdefault(package["name"], set()).add(package["version"])
    return {name: frozenset(versions) for name, versions in found.items()}


def lock_versions(lock_text: str) -> dict[str, str]:
    """Read every package version from a ``uv.lock`` file.

    Args:
        lock_text: Contents of the lockfile.

    Returns:
        Package name -> version, for each ``[[package]]`` that has a version.
    """
    data = tomllib.loads(lock_text)
    return {
        package["name"]: package["version"]
        for package in data.get("package", [])
        if "version" in package
    }


def lock_changes(old_lock: str, new_lock: str, *, skip: str) -> list[PackageChange]:
    """List the packages that were changed, added or removed between two lockfiles.

    Args:
        old_lock: Contents of the old lockfile.
        new_lock: Contents of the new lockfile.
        skip: Name of the project itself, which is left out.

    Returns:
        The changes, sorted by package name.
    """
    old = lock_versions(old_lock)
    new = lock_versions(new_lock)
    changes = []
    for name in sorted(old.keys() | new.keys()):
        if name == skip or old.get(name) == new.get(name):
            continue
        changes.append(PackageChange(name=name, old=old.get(name), new=new.get(name)))
    return changes


def _release_numbers(version: str) -> list[int]:
    """Read the leading release numbers of a version.

    Args:
        version: A version such as ``1.2.3`` or ``1.0.0.post1``.

    Returns:
        The leading dotted numbers, as integers.

    Raises:
        ValueError: If the version does not start with a number.
    """
    match = _RELEASE_NUMBERS.match(version)
    if match is None:
        raise ValueError(f"Not a version number: {version!r}")
    return [int(part) for part in match.group(0).split(".")]


def is_major(old: str, new: str) -> bool:
    """Say whether an update is a major one.

    A major update changes the first release number. For ``0.x`` versions it
    changes the second number instead, because those may break at any step.

    Args:
        old: The old version.
        new: The new version.

    Returns:
        True if the update is a major one.

    Raises:
        ValueError: If either version does not start with a number.
    """
    old_parts = [*_release_numbers(old), 0]
    new_parts = [*_release_numbers(new), 0]
    if old_parts[0] != new_parts[0]:
        return True
    return old_parts[0] == 0 and old_parts[1] != new_parts[1]


def project_requirements(pyproject_text: str) -> dict[str, tuple[str, ...]]:
    """Read the requirements that reach the people who use the package.

    Args:
        pyproject_text: Contents of ``pyproject.toml``.

    Returns:
        Group -> requirement strings. The key ``""`` holds ``[project]``
        dependencies, and ``"extra:<name>"`` holds each optional group.
    """
    project = tomllib.loads(pyproject_text).get("project", {})
    groups = {"": tuple(project.get("dependencies", []))}
    for name, requirements in project.get("optional-dependencies", {}).items():
        groups[f"{_EXTRA_PREFIX}{name}"] = tuple(requirements)
    return groups


def set_project_version(pyproject_text: str, version: str) -> str:
    """Set the version in the ``[project]`` table, leaving the rest unchanged.

    Args:
        pyproject_text: Contents of ``pyproject.toml``.
        version: The new version.

    Returns:
        The updated text.

    Raises:
        ValueError: If ``[project]`` has no ``version = "..."`` line.
    """
    lines = pyproject_text.splitlines(keepends=True)
    in_project = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped.split("#")[0].strip() == "[project]"
            continue
        if not in_project:
            continue
        match = _VERSION_LINE.match(line)
        if match:
            lines[index] = f'{match.group("head")}"{version}"{match.group("tail")}'
            return "".join(lines)
    raise ValueError('No version = "..." line in the [project] table')


def set_lock_version(lock_text: str, project: str, version: str) -> str:
    """Set the project's own version in ``uv.lock``, leaving the rest unchanged.

    Args:
        lock_text: Contents of the lockfile.
        project: Name of the project.
        version: The new version.

    Returns:
        The updated text.

    Raises:
        ValueError: If the lockfile has no block for the project itself.
    """
    lines = lock_text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == "[[package]]"]
    for start, end in zip(starts, [*starts[1:], len(lines)], strict=True):
        block = lines[start + 1 : end]
        top = []
        for line in block:
            if line.startswith("["):
                break
            top.append(line)
        names = [line.strip() for line in top]
        own = f'name = "{project}"' in names and (
            'source = { editable = "." }' in names or 'source = { virtual = "." }' in names
        )
        if not own:
            continue
        for offset, line in enumerate(top):
            match = _VERSION_LINE.match(line)
            if match:
                index = start + 1 + offset
                lines[index] = f'{match.group("head")}"{version}"{match.group("tail")}'
                return "".join(lines)
    raise ValueError(f"No block for project {project!r} in the lockfile")


def next_patch(tag: str) -> str:
    """Work out the next patch version from the last release tag.

    Args:
        tag: A tag such as ``v1.2.3``.

    Returns:
        The next version, such as ``1.2.4``.

    Raises:
        ValueError: If the tag is not of the form ``vMAJOR.MINOR.PATCH``.
    """
    match = _TAG.match(tag)
    if match is None:
        raise ValueError(f"Not a release tag like v1.2.3: {tag!r}")
    major, minor, patch = (int(part) for part in match.groups())
    return f"{major}.{minor}.{patch + 1}"


def parse_audit(output: str) -> set[Advisory]:
    """Read the vulnerabilities from ``uv audit --output-format json``.

    Args:
        output: The JSON that ``uv audit`` printed.

    Returns:
        One advisory per reported vulnerability.

    Raises:
        ValueError: If the output is not JSON, or its schema version is not
            the one this script was written for.
    """
    data = json.loads(output)
    version = data.get("schema", {}).get("version")
    if version != _AUDIT_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported uv audit schema version {version!r}; expected {_AUDIT_SCHEMA_VERSION!r}"
        )
    advisories = set()
    for item in data.get("vulnerabilities", []):
        advisories.add(
            Advisory(
                id=item.get("display_id") or item["id"],
                package=item["dependency"]["name"],
                summary=item["summary"],
            )
        )
    return advisories


def _changed_line(group: str, old: str, new: str) -> str:
    """Write one Changed entry for a requirement.

    Args:
        group: ``""`` for the main dependencies, or ``"extra:<name>"``.
        old: The old requirement, or ``""`` when it was added.
        new: The new requirement, or ``""`` when it was removed.

    Returns:
        The changelog line.
    """
    suffix = ""
    if group.startswith(_EXTRA_PREFIX):
        suffix = f" with the `{group[len(_EXTRA_PREFIX) :]}` extra"
    if old and new:
        return f"- Requires {new}{suffix} (was {old})."
    if new:
        return f"- Requires {new}{suffix}."
    return f"- No longer requires {old}{suffix}."


def release_section(
    version: str,
    day: date,
    fixed: Iterable[Advisory],
    changed: Iterable[tuple[str, str, str]],
    new_versions: Mapping[str, str],
) -> str:
    """Write the changelog section for a security release.

    Args:
        version: The new version.
        day: The release date.
        fixed: The vulnerabilities the update fixes.
        changed: Changed requirements, as ``(group, old, new)``. ``old`` or
            ``new`` is ``""`` for an added or removed requirement.
        new_versions: Package -> the version it has after the update.

    Returns:
        The section, ending with a newline.
    """
    lines = [f"## [{version}] - {day.isoformat()} - {_RELEASE_TITLE}", ""]
    advisories = sorted(fixed, key=lambda advisory: (advisory.package, advisory.id))
    changes = list(changed)
    if advisories:
        lines += ["### Security", ""]
        lines += [
            f"- {a.package} {new_versions[a.package]}: fixes {a.id} ({a.summary})."
            for a in advisories
        ]
        lines.append("")
    if changes:
        lines += ["### Changed", ""]
        lines += [_changed_line(group, old, new) for group, old, new in changes]
        lines.append("")
    if not advisories and not changes:
        lines += [_NO_CHANGES_LINE, ""]
    return "\n".join(lines)


@dataclass
class _Changelog:
    """A changelog split into the parts the edits touch.

    Attributes:
        head: Every line up to and including the ``## [Unreleased]`` heading.
        body: The lines under ``[Unreleased]``, without surrounding blank lines.
        sections: ``(label, lines)`` for each release section, in order.
        links: The link reference lines at the bottom.
    """

    head: list[str]
    body: list[str]
    sections: list[tuple[str, list[str]]]
    links: list[str]

    def render(self) -> str:
        """Put the parts back together.

        Returns:
            The changelog text, ending with a newline.
        """
        lines = list(self.head)
        if self.body:
            lines += ["", *self.body]
        for _, block in self.sections:
            lines += ["", *block]
        if self.links:
            lines += ["", *self.links]
        return "\n".join(lines) + "\n"


def _trim(lines: list[str]) -> list[str]:
    """Drop blank lines from both ends.

    Args:
        lines: The lines.

    Returns:
        The lines without leading or trailing blank lines.
    """
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _parse_changelog(text: str) -> _Changelog:
    """Split a changelog into head, unreleased entries, sections and links.

    Args:
        text: Contents of ``CHANGELOG.md``.

    Returns:
        The parts.

    Raises:
        ValueError: If there is no ``## [Unreleased]`` heading.
    """
    lines = text.splitlines()
    links: list[str] = []
    while lines and (not lines[-1].strip() or _LINK_LINE.match(lines[-1])):
        line = lines.pop()
        if line.strip():
            links.insert(0, line)
    try:
        unreleased = lines.index(_UNRELEASED_HEADING)
    except ValueError:
        raise ValueError(f"No {_UNRELEASED_HEADING} heading in the changelog") from None
    head = lines[: unreleased + 1]
    rest = lines[unreleased + 1 :]
    body: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for line in rest:
        match = _SECTION_HEADING.match(line)
        if match:
            current = [line]
            sections.append((match.group("label"), current))
        elif current is None:
            body.append(line)
        else:
            current.append(line)
    return _Changelog(
        head=head,
        body=_trim(body),
        sections=[(label, _trim(block)) for label, block in sections],
        links=links,
    )


def _link_label(line: str) -> str:
    """Return the label of a link reference line.

    Args:
        line: A line such as ``[1.2.3]: https://...``.

    Returns:
        The label, such as ``1.2.3``.
    """
    return line[1 : line.index("]")]


def add_release(changelog: str, section: str, version: str, previous: str, repo: str) -> str:
    """Add a release section below an empty ``[Unreleased]`` and update the links.

    Args:
        changelog: Contents of ``CHANGELOG.md`` on ``main``.
        section: The release section, from ``release_section``.
        version: The new version, such as ``1.2.4``.
        previous: The previous version, such as ``1.2.3``.
        repo: The repo as ``owner/name``.

    Returns:
        The updated changelog.

    Raises:
        ValueError: If ``[Unreleased]`` holds entries, or has no link line.
    """
    parsed = _parse_changelog(changelog)
    if parsed.body:
        raise ValueError("[Unreleased] must be empty on main")
    base = f"https://github.com/{repo}/compare"
    links: list[str] = []
    replaced = False
    for line in parsed.links:
        if _link_label(line) == "Unreleased":
            links.append(f"[Unreleased]: {base}/v{version}...HEAD")
            links.append(f"[{version}]: {base}/v{previous}...v{version}")
            replaced = True
        else:
            links.append(line)
    if not replaced:
        raise ValueError("No [Unreleased]: link line in the changelog")
    parsed.links = links
    parsed.sections.insert(0, (version, _trim(section.splitlines())))
    return parsed.render()


def merge_changelogs(develop: str, main: str, base: str) -> str:
    """Bring the release sections that ``main`` gained into ``develop``'s changelog.

    ``develop``'s ``[Unreleased]`` entries stay where they are, and the
    sections that ``main`` has and ``base`` lacks go right below them. The link
    lines are the union of both, with ``main``'s ``[Unreleased]`` link.

    Args:
        develop: ``CHANGELOG.md`` on ``develop``.
        main: ``CHANGELOG.md`` on ``main``.
        base: ``CHANGELOG.md`` at the merge base of the two.

    Returns:
        The merged changelog.
    """
    dev = _parse_changelog(develop)
    if not dev.body:
        return main
    main_parsed = _parse_changelog(main)
    known = {label for label, _ in _parse_changelog(base).sections}
    known |= {label for label, _ in dev.sections}
    gained = [(label, block) for label, block in main_parsed.sections if label not in known]
    dev.sections = gained + dev.sections
    links = list(main_parsed.links)
    present = {_link_label(line) for line in links}
    links += [line for line in dev.links if _link_label(line) not in present]
    dev.links = links
    return dev.render()


class GhError(Exception):
    """A ``gh`` command failed.

    Attributes:
        status: The HTTP status in ``gh``'s error text, or None when it shows none.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        """Keep the message and the HTTP status.

        Args:
            message: What ``gh`` said.
            status: The HTTP status, when known.
        """
        super().__init__(message)
        self.status = status


class Gh:
    """The ``gh`` command line tool, which reads its token from ``GH_TOKEN``."""

    def __init__(self, exe: str) -> None:
        """Remember where ``gh`` is.

        Args:
            exe: Path to the ``gh`` program.
        """
        self.exe = exe

    def run(self, *args: str, stdin: str | None = None) -> str:
        """Run ``gh`` and return what it printed.

        Args:
            *args: Arguments after ``gh``.
            stdin: Text to send on standard input.

        Returns:
            Standard output.

        Raises:
            GhError: When ``gh`` exits non-zero.
        """
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [self.exe, *args], input=stdin, capture_output=True, text=True, check=False
        )
        if proc.returncode != 0:
            text = (proc.stderr or proc.stdout).strip()
            found = _HTTP_STATUS.search(text)
            raise GhError(text, int(found.group(1)) if found else None)
        return proc.stdout

    def api(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        """Call the GitHub API.

        Args:
            method: HTTP method.
            path: API path, such as ``/repos/o/r``.
            body: JSON body to send, if any.

        Returns:
            The decoded JSON reply, or None when the reply is empty.

        Raises:
            GhError: When the call fails; ``status`` holds the HTTP status.
        """
        args = ["api", "-X", method, path]
        if body is not None:
            args += ["--input", "-"]
        out = self.run(*args, stdin=None if body is None else json.dumps(body))
        return json.loads(out) if out.strip() else None

    def graphql(self, query: str, variables: Mapping[str, Any]) -> Any:
        """Call the GitHub GraphQL API.

        Args:
            query: The GraphQL query or mutation.
            variables: Its variables.

        Returns:
            The decoded JSON reply.

        Raises:
            GhError: When the call fails.
        """
        body = json.dumps({"query": query, "variables": dict(variables)})
        return json.loads(self.run("api", "graphql", "--input", "-", stdin=body))

    def api_list(self, path: str, key: str | None = None) -> list[Any]:
        """Read every page of a list endpoint.

        Args:
            path: API path of the list, with any query string.
            key: For an endpoint that wraps its list in an object, the name of the
                list in that object.

        Returns:
            The items of all pages, in order.

        Raises:
            GhError: When the call fails.
        """
        joiner = "&" if "?" in path else "?"
        out = self.run("api", "--paginate", "--slurp", f"{path}{joiner}per_page=100")
        items: list[Any] = []
        for page in json.loads(out):
            items.extend(page[key] if key is not None else page)
        return items

    def raw(self, path: str) -> str:
        """Read a file's body through the contents API.

        Args:
            path: API path such as ``/repos/o/r/contents/uv.lock?ref=<sha>``.

        Returns:
            The file's text.

        Raises:
            GhError: When the call fails; ``status`` is 404 for a missing file.
        """
        return self.run("api", "-H", "Accept: application/vnd.github.raw+json", path)


@dataclass(frozen=True)
class Selection:
    """What the select step decided.

    Attributes:
        pr: Number of the pull request to merge, or None when none qualifies.
        head_sha: Its last commit, or None.
        head_ref: Its branch name, or None.
        main_sha: The commit ``main`` is at.
        main_clean: Whether every commit on ``main`` since the last tag came from
            a Dependabot pull request.
        tag_version: A release version on ``main`` that has no tag yet, or None.
        merge_back: Whether ``main`` needs merging back into ``develop``.
        reason: A one-line explanation.
        stale_prs: Qualifying pull requests whose branch lacks the latest commit
            on ``main``. Only filled on push and manual runs.
    """

    pr: int | None
    head_sha: str | None
    head_ref: str | None
    main_sha: str
    main_clean: bool
    tag_version: str | None
    merge_back: bool
    reason: str
    stale_prs: tuple[int, ...] = ()

    def outputs(self) -> dict[str, str]:
        """Write the fields as strings for ``$GITHUB_OUTPUT``.

        Returns:
            Field name -> text. None becomes ``""``, booleans ``true`` or
            ``false``, and line breaks in the reason become spaces.
        """

        def text(value: object) -> str:
            if value is None:
                return ""
            if isinstance(value, bool):
                return "true" if value else "false"
            return " ".join(str(value).splitlines())

        return {
            "pr": text(self.pr),
            "head_sha": text(self.head_sha),
            "head_ref": text(self.head_ref),
            "main_sha": text(self.main_sha),
            "main_clean": text(self.main_clean),
            "tag_version": text(self.tag_version),
            "merge_back": text(self.merge_back),
            "reason": text(self.reason),
            "stale_prs": " ".join(str(number) for number in self.stale_prs),
        }


def _git(git_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run git in a directory.

    Args:
        git_dir: The checkout.
        *args: Arguments after ``git``.
        check: Raise when git exits non-zero.

    Returns:
        The finished process, with text output.
    """
    return subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [shutil.which("git") or "git", "-C", str(git_dir), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git_show(git_dir: Path, rev: str, path: str) -> str | None:
    """Read a file at a commit.

    Args:
        git_dir: The checkout.
        rev: The commit.
        path: The file's path in the repo.

    Returns:
        The file's text, or None when the commit or file does not exist.
    """
    proc = _git(git_dir, "show", f"{rev}:{path}", check=False)
    return proc.stdout if proc.returncode == 0 else None


def normalize_name(name: str) -> str:
    """Write a project name the way ``uv.lock`` does (PEP 503).

    Args:
        name: A name such as ``My_Project``.

    Returns:
        Lower case, with each run of ``-``, ``_`` and ``.`` replaced by ``-``.
    """
    return _NAME_RUNS.sub("-", name).lower()


def _project_table(pyproject_text: str | None) -> dict[str, Any]:
    """Read the ``[project]`` table.

    Args:
        pyproject_text: Contents of ``pyproject.toml``, or None.

    Returns:
        The table, empty when there is none.
    """
    if pyproject_text is None:
        return {}
    table = tomllib.loads(pyproject_text).get("project", {})
    return dict(table) if isinstance(table, dict) else {}


def _project_name(git_dir: Path) -> str:
    """Read the project's name from ``main``'s ``pyproject.toml``.

    Args:
        git_dir: A checkout of ``main``.

    Returns:
        The name, normalized as ``uv.lock`` writes it.

    Raises:
        ValueError: If ``[project].name`` is missing.
    """
    name = _project_table(_git_show(git_dir, "HEAD", "pyproject.toml")).get("name")
    if not isinstance(name, str):
        raise ValueError("pyproject.toml on main has no [project].name")
    return normalize_name(name)


def _project_version(git_dir: Path, rev: str) -> str | None:
    """Read ``[project].version`` at a commit.

    Args:
        git_dir: A checkout of ``main``.
        rev: The commit.

    Returns:
        The version, or None when the commit has none.
    """
    version = _project_table(_git_show(git_dir, rev, "pyproject.toml")).get("version")
    return version if isinstance(version, str) else None


def _dependabot_files(gh: Gh, repo: str, number: int, expected: int) -> set[str] | None:
    """List the files that Dependabot's own commits on a pull request change.

    Args:
        gh: GitHub.
        repo: ``owner/name``.
        number: The pull request.
        expected: The number of commits the pull request has, as GitHub counts them.

    Returns:
        The file names, or None when GitHub cut a list short: the commit list
        (it holds at most 250) or one commit's file list.
    """
    commits = gh.api_list(f"/repos/{repo}/pulls/{number}/commits")
    if len(commits) != expected or len(commits) >= _COMMIT_LIST_LIMIT:
        return None
    files: set[str] = set()
    for commit in commits:
        if (commit.get("author") or {}).get("login") != DEPENDABOT:
            continue
        detail = gh.api("GET", f"/repos/{repo}/commits/{commit['sha']}")
        listed = detail.get("files", [])
        if len(listed) >= _COMMIT_FILE_LIMIT:
            return None
        files.update(item["filename"] for item in listed)
    return files


def why_not(gh: Gh, repo: str, pr: Mapping[str, Any], git_dir: Path, project: str) -> str | None:
    """Say why a pull request must wait for the maintainer.

    Args:
        gh: GitHub.
        repo: ``owner/name``.
        pr: The pull request, as GitHub's API shows it.
        git_dir: A checkout of ``main``.
        project: The project's own name as ``uv.lock`` writes it.

    Returns:
        None when the pull request qualifies, else the reason.
    """
    if pr["user"]["login"] != DEPENDABOT:
        return "not opened by Dependabot"
    if pr["base"]["ref"] != _MAIN:
        return f"does not target {_MAIN}"
    if pr["head"]["ref"].startswith(_ACTIONS_PREFIX):
        return "GitHub Actions updates wait for the maintainer"
    if pr.get("draft"):
        return "it is a draft"
    files = _dependabot_files(gh, repo, pr["number"], int(pr["commits"]))
    if files is None:
        return "GitHub's list of its commits or files is cut short, so it cannot be checked"
    outside = sorted(files - ALLOWED_DEPENDABOT_FILES)
    if outside:
        return f"Dependabot changed files other than pyproject.toml and uv.lock: {outside}"
    main_lock = _git_show(git_dir, "HEAD", "uv.lock")
    if main_lock is None:
        raise ValueError("main has no uv.lock")
    try:
        head_lock = gh.raw(f"/repos/{repo}/contents/uv.lock?ref={pr['head']['sha']}")
    except GhError as error:
        if error.status == 404:
            return "uv.lock cannot be read on the pull request"
        raise
    main_sets = lock_version_sets(main_lock)
    head_sets = lock_version_sets(head_lock)
    repeated = sorted(
        name
        for name in main_sets.keys() | head_sets.keys()
        if name != project
        and main_sets.get(name) != head_sets.get(name)
        and max(len(main_sets.get(name, ())), len(head_sets.get(name, ()))) > 1
    )
    if repeated:
        return f"packages with several versions changed, so they wait: {', '.join(repeated)}"
    majors = []
    for change in lock_changes(main_lock, head_lock, skip=project):
        if change.old is None or change.new is None:
            continue
        try:
            major = is_major(change.old, change.new)
        except ValueError:
            major = True
        if major:
            majors.append(f"{change.name} {change.old} -> {change.new}")
    if majors:
        return f"major updates wait for the maintainer: {', '.join(majors)}"
    return None


def dependabot_pr_for(gh: Gh, repo: str, sha: str) -> int | None:
    """Find the Dependabot pull request that GitHub says a commit on ``main`` came from.

    Commit author names are never trusted; anyone who can push can fake them.

    Args:
        gh: GitHub.
        repo: ``owner/name``.
        sha: The commit.

    Returns:
        The pull request's number, or None when no merged Dependabot pull
        request into ``main`` holds the commit.
    """
    for pr in gh.api_list(f"/repos/{repo}/commits/{sha}/pulls"):
        if (
            pr["user"]["login"] == DEPENDABOT
            and pr["base"]["ref"] == _MAIN
            and pr.get("merged_at") is not None
        ):
            return int(pr["number"])
    return None


def main_clean_since(gh: Gh, repo: str, tag: str | None, main_sha: str, git_dir: Path) -> bool:
    """Say whether every commit on ``main`` since a tag came from a Dependabot pull request.

    Args:
        gh: GitHub.
        repo: ``owner/name``.
        tag: The last release tag, or None when there is none.
        main_sha: The commit ``main`` is at.
        git_dir: A checkout of ``main`` with its history and tags.

    Returns:
        True if so. False when there is no tag to measure from.
    """
    if tag is None:
        return False
    commits = _git(git_dir, "rev-list", f"{tag}..{main_sha}").stdout.split()
    return all(dependabot_pr_for(gh, repo, sha) is not None for sha in commits)


def _last_tag(git_dir: Path, sha: str) -> str | None:
    """Find the newest release tag at or before a commit.

    Args:
        git_dir: A checkout with its tags.
        sha: The commit.

    Returns:
        The tag, or None when there is none.
    """
    proc = _git(git_dir, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", sha, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _tag_version(git_dir: Path, main_sha: str) -> str | None:
    """Find a release on ``main`` whose tag is missing.

    Args:
        git_dir: A checkout of ``main`` with its tags.
        main_sha: The commit ``main`` is at.

    Returns:
        The version if it differs from the parent commit's and has no tag, else None.
    """
    version = _project_version(git_dir, main_sha)
    if version is None or version == _project_version(git_dir, f"{main_sha}^"):
        return None
    if _git(git_dir, "tag", "-l", f"v{version}").stdout.strip():
        return None
    return version


def _wants_merge_back(gh: Gh, repo: str, git_dir: Path, main_sha: str) -> bool:
    """Say whether ``main`` must be merged back into ``develop``.

    Args:
        gh: GitHub.
        repo: ``owner/name``.
        git_dir: A checkout of ``main`` with the remote branches.
        main_sha: The commit ``main`` is at.

    Returns:
        True if ``develop`` lacks ``main`` (or does not exist) and no merge-back
        pull request is open.
    """
    ref = f"refs/remotes/origin/{_DEVELOP}"
    if _git(git_dir, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0:
        ancestor = _git(git_dir, "merge-base", "--is-ancestor", main_sha, ref, check=False)
        if ancestor.returncode == 0:
            return False
        if ancestor.returncode != 1:
            raise subprocess.CalledProcessError(
                ancestor.returncode, ancestor.args, ancestor.stdout, ancestor.stderr
            )
    open_prs = gh.api_list(f"/repos/{repo}/pulls?base={_DEVELOP}&state=open")
    return not any(
        pr["head"]["ref"].startswith(_MERGE_BACK_PREFIX)
        and (pr["head"].get("repo") or {}).get("full_name") == repo
        for pr in open_prs
    )


def select(
    gh: Gh, repo: str, event_name: str, event: Mapping[str, Any], git_dir: Path
) -> Selection:
    """Decide which pull request to work on, and what else ``main`` needs.

    Args:
        gh: GitHub.
        repo: ``owner/name``.
        event_name: ``pull_request_target``, ``push`` or ``workflow_dispatch``.
        event: The event payload.
        git_dir: A checkout of ``main`` with full history and tags.

    Returns:
        The decision.

    Raises:
        ValueError: If the event is not one of the three.
    """
    if event_name not in {"pull_request_target", "push", "workflow_dispatch"}:
        raise ValueError(f"Unsupported event {event_name!r}")
    main_sha = _git(git_dir, "rev-parse", "HEAD").stdout.strip()
    project = _project_name(git_dir)
    clean = main_clean_since(gh, repo, _last_tag(git_dir, main_sha), main_sha, git_dir)
    tag_version, merge_back = None, False
    if event_name != "pull_request_target" and dependabot_pr_for(gh, repo, main_sha) is not None:
        tag_version = _tag_version(git_dir, main_sha)
        merge_back = _wants_merge_back(gh, repo, git_dir, main_sha)
    if event_name == "pull_request_target":
        candidates = [event["pull_request"]]
    else:
        candidates = gh.api_list(
            f"/repos/{repo}/pulls?base={_MAIN}&state=open&sort=created&direction=asc"
        )
    waiting: list[str] = []
    stale: list[int] = []
    chosen: Mapping[str, Any] | None = None
    for pr in candidates:
        reason = why_not(gh, repo, pr, git_dir, project)
        if reason is not None:
            waiting.append(f"#{pr['number']} waits: {reason}")
            continue
        if event_name != "pull_request_target":
            compared = gh.api("GET", f"/repos/{repo}/compare/{main_sha}...{pr['head']['sha']}")
            if compared["behind_by"] > 0:
                stale.append(int(pr["number"]))
                waiting.append(f"#{pr['number']} needs main merged into it")
                continue
        if chosen is None:
            chosen = pr
            if event_name == "pull_request_target":
                break
    stale_prs = tuple(stale)
    if chosen is None:
        return Selection(
            pr=None,
            head_sha=None,
            head_ref=None,
            main_sha=main_sha,
            main_clean=clean,
            tag_version=tag_version,
            merge_back=merge_back,
            reason="; ".join(waiting) or "no open pull request into main",
            stale_prs=stale_prs,
        )
    return Selection(
        pr=int(chosen["number"]),
        head_sha=chosen["head"]["sha"],
        head_ref=chosen["head"]["ref"],
        main_sha=main_sha,
        main_clean=clean,
        tag_version=tag_version,
        merge_back=merge_back,
        reason=f"pull request #{chosen['number']} qualifies",
        stale_prs=stale_prs,
    )


def write_outputs(values: Mapping[str, str], path: str | None) -> None:
    """Write ``key=value`` lines for a workflow's ``$GITHUB_OUTPUT``.

    Args:
        values: Output name -> one-line text.
        path: The ``GITHUB_OUTPUT`` file to append to, or None to print instead.

    Raises:
        ValueError: If a value holds a newline, which could inject another output.
    """
    lines = []
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"Output {key!r} holds a newline")
        lines.append(f"{key}={value}\n")
    if path is None:
        sys.stdout.write("".join(lines))
        return
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write("".join(lines))


def find_gh() -> Gh:
    """Find the ``gh`` program.

    Returns:
        A ready ``Gh``.

    Raises:
        GhError: When ``gh`` is not installed.
    """
    exe = shutil.which("gh")
    if exe is None:
        raise GhError("gh is not installed")
    return Gh(exe)


def _run_select(args: argparse.Namespace) -> int:
    """Run the ``select`` command.

    Args:
        args: The parsed command line.

    Returns:
        The exit code.
    """
    event = json.loads(Path(args.event_path).read_text(encoding="utf-8"))
    chosen = select(find_gh(), args.repo, args.event_name, event, Path(args.git_dir))
    write_outputs(chosen.outputs(), os.environ.get("GITHUB_OUTPUT"))
    sys.stdout.write(f"{' '.join(chosen.reason.splitlines())}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line.

    Args:
        argv: The arguments after the program name; the real ones when None.

    Returns:
        The exit code: 0 when done, also when nothing qualifies; 1 on an error.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pick = commands.add_parser("select", help="pick the pull request to merge")
    pick.add_argument("--event-name", required=True)
    pick.add_argument("--event-path", required=True)
    pick.add_argument("--repo", required=True, help="OWNER/NAME")
    pick.add_argument("--git-dir", required=True)
    pick.set_defaults(run=_run_select)
    args = parser.parse_args(argv)
    try:
        return int(args.run(args))
    except GhError as error:
        sys.stderr.write(f"ERROR: {error}\n")
    except ValueError as error:
        sys.stderr.write(f"ERROR: {error}\n")
    except subprocess.CalledProcessError as error:
        sys.stderr.write(f"ERROR: git failed: {(error.stderr or '').strip()}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
