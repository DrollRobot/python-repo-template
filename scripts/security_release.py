"""Release logic for merging Dependabot security fixes on their own.

A GitHub Actions workflow runs this script on the runner's system Python, so it
must parse and run on Python 3.11 and later, and it uses only the standard
library. It never calls ``uv``, ``pip`` or anything that installs or builds
dependencies.

This part holds the pure logic: lockfile differences, version numbers and
changelog edits. Nothing here talks to GitHub or the network.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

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
