#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Create projects from this template and keep them in sync with it.

Runs from a template checkout (the directory holding ``template.toml``) and
acts on a child project given as an argument. Nothing here ships to children:
a child carries only ``.template.toml`` -- which template it came from, the
template commit it was last synced to, its token values, feature choices and
per-file overrides. It is read from the child's root, or failing that from
``.local/``, which ``new`` creates and children gitignore, so a child can keep
even that out of its history. Standard library only, run through uv (the
metadata above asks it for Python >= 3.11, the oldest version this repo
supports); git on PATH.

    uv run scripts/template_sync.py validate            # template self-check
    uv run scripts/template_sync.py new    ../child     # create a project
    uv run scripts/template_sync.py check  ../child     # report drift / updates
    uv run scripts/template_sync.py update ../child     # apply updates, bump the pin

Every tracked template file is classified in template.toml as one of:

    managed  the template owns it: always brought to the template's version;
             local edits are drift (an error).
    merge    both sides edit it: 3-way merged (git merge-file) against the
             template commit the child was last synced to; conflicts are
             written with markers, like git.
    seed     copied when the project is created and never looked at again.

plus ``exclude`` for files that never ship (this script, its test, the
manifest). A child may override any file's strategy in ``[overrides]``,
including ``ignore``.

Template text is normalised before it is compared with, copied to, or merged
into a child: ``<template-only>`` blocks are stripped (always; or, when tagged
``feature="x"``, only when the child declined feature x, and when tagged
``feature="!x"``, only when it took it; ``feature="x|y"`` keeps the block when
any listed term holds; a tag that names a ``[values]`` key instead,
``python="3.15|all-supported"``, keeps the block when the child's value for
that key is one of those listed, and ``github_host="!none"`` when it is any
other; a tag with two conditions needs both), and each ``[tokens]`` literal is replaced by
the child's value, in contents and paths. A token may derive its replacement from
the value (``transform = "snake"``, ``"kebab"`` or ``"upper"``), so one value
feeds several spellings; may place it in surrounding text (``format``), which
may hold other keys' values too (``"{github_user}/{}"``); may map
named values to fixed text (``aliases``); may be ``required``, so ``new``
never falls back to the template's own literal; and may be limited to some
files (``files``), outside which its literal is left as written: ``validate``
fails on the literal there, unless the text around it is listed in ``exempt``.
A marker is a line holding nothing but the tag and the file's comment syntax,
e.g. ``# <template-only>`` or ``<!-- </template-only> -->``.

A file can land at a different path in a child than it has in the template:
``[paths]`` maps a template directory prefix to a child one, so the template
can keep, say, its own README while its children get a different one.

``[new]`` lists commands ``new`` runs in the project it creates, after staging
its files (``bootstrap``: lock dependencies, install hooks, ...), and lines it
prints at the end (``next_steps``).

Exit codes: 0 clean / applied; 1 drift, conflicts, (``check --strict``)
pending updates, or a failed ``new`` bootstrap step; 2 configuration or usage
error.
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MANIFEST_NAME = "template.toml"
CHILD_CONFIG_NAME = ".template.toml"
# A child's folder for files kept out of git: gitignored (*.local* in .gitignore),
# so a clone lacks it and `new` creates it.
LOCAL_DIR = ".local"
# Where a child's config is looked for, first match wins. LOCAL_DIR is for a
# child that commits nothing of the sync's own.
CHILD_CONFIG_PATHS = (CHILD_CONFIG_NAME, f"{LOCAL_DIR}/{CHILD_CONFIG_NAME}")
# manifest_format history. A manifest declares the format of everything it uses,
# so a tool too old for it stops at the number instead of misreading it. Every
# older format stays readable: `check` and `update` parse the manifest as it was
# at a child's pin, which may predate a bump. A new format's additions must be
# rejected in a manifest that declares an older one.
#   1  exclude, [tokens], [base], [features], <template-only> markers
#   2  [paths]; negated feature markers, <template-only feature="!name">
#   3  [tokens] tables (transform, required, format, aliases); [features.x] conflicts
#      and options; any-of markers, <template-only feature="a|b">; [new] bootstrap
#      and next_steps
#   4  token formats that name other value keys, format = "{github_user}/{}"
#   5  value markers, <template-only python="3.15|all-supported">: kept by a child's value
#   6  [features.x] after_sync
#   7  token files and exempt: a literal replaced only in listed files
#   8  negated value markers, <template-only github_host="!none">; markers with two
#      conditions, <template-only feature="x" github_host="github.com">
#   9  [base] after_sync
MANIFEST_FORMAT = 9
STRATEGIES = ("managed", "merge", "seed")
RULE_KINDS = (*STRATEGIES, "exclude")
CHILD_STRATEGIES = (*STRATEGIES, "ignore")
GITLINK_MODE = "160000"
EXECUTABLE_MODE = "100755"
EXIT_OK, EXIT_DRIFT, EXIT_CONFIG = 0, 1, 2

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
# A token format's reference to another value key: {github_user}.
_FORMAT_REF_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
GITHUB_COM = "github.com"
# The github_host value of a project with no GitHub repo.
NO_HOST = "none"
# The accepted hosts: github.com, and one name below ghe.com.
_GITHUB_HOST_RE = re.compile(r"github\.com|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.ghe\.com")
_HTTPS_REMOTE_RE = re.compile(
    r"https://(?:[^@/]+@)?(?P<host>[A-Za-z0-9.-]+)/"
    r"(?P<owner>[A-Za-z0-9_-]+)/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?/?"
)
# An SSH remote on any host, as a URL or scp-like (HOST:OWNER/NAME). The host may be an
# alias from ~/.ssh/config. It cannot start with "-", so ssh never reads it as an option.
_SSH_REMOTE_RE = re.compile(
    r"(?:ssh://(?:[^@/]+@)?(?P<url_host>[A-Za-z0-9][A-Za-z0-9._-]*)(?::\d+)?/"
    r"|(?:[^@/:]+@)?(?P<scp_host>[A-Za-z0-9][A-Za-z0-9._-]*):)"
    r"(?P<owner>[A-Za-z0-9_-]+)/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?/?"
)
# A remote URL that may hold a secret: HTTPS with any user part, SSH with a password.
_CREDENTIALS_RE = re.compile(r"https?://[^/]*@|ssh://[^/@]*:[^/]*@", re.IGNORECASE)
# Leftover conflict markers from an earlier update. Only the labelled forms:
# a bare "=======" is a legitimate setext heading in Markdown.
_CONFLICT_RE = re.compile(rb"^(?:<{7}|>{7}) ", re.MULTILINE)


class ConfigError(Exception):
    """A fatal problem with a manifest, a child config, or a repository."""


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


@functools.cache
def git_exe() -> str:
    """Return the absolute path of the git executable.

    Raises:
        ConfigError: If git is not on PATH.
    """
    exe = shutil.which("git")
    if exe is None:
        raise ConfigError("git is not on PATH")
    return exe


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run ``git -C root args...`` and capture its text output.

    Args:
        root: Directory git runs in.
        *args: Arguments after ``git -C root``.
        check: Raise when git exits non-zero.

    Returns:
        The finished process.

    Raises:
        ConfigError: If ``check`` and git fails.
    """
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [git_exe(), "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and proc.returncode != 0:
        raise ConfigError(f"git {' '.join(args)} failed in {root}:\n{proc.stderr.strip()}")
    return proc


def git_out(root: Path, *args: str) -> str:
    """Return the stripped stdout of a git command that must succeed."""
    return git(root, *args).stdout.strip()


def is_git_repo(root: Path) -> bool:
    """Whether ``root`` is inside a git working tree."""
    return git(root, "rev-parse", "--show-toplevel", check=False).returncode == 0


@dataclass(frozen=True)
class Tracked:
    """One path in a repository's index.

    Attributes:
        path: Repository-relative path, ``/``-separated.
        gitlink: Whether it is a submodule (mode 160000).
        executable: Whether git records it as executable (mode 100755).
    """

    path: str
    gitlink: bool
    executable: bool = False


def tracked_files(root: Path) -> list[Tracked]:
    """Return every path in the index of ``root``, with its git mode decoded."""
    out = git(root, "ls-files", "-s", "-z").stdout
    result = []
    for rec in out.split("\0"):
        if rec:
            meta, path = rec.split("\t", 1)
            mode = meta.split()[0]
            result.append(Tracked(path, mode == GITLINK_MODE, mode == EXECUTABLE_MODE))
    return result


def tracked_at(root: Path, commit: str) -> dict[str, bool]:
    """Return every path in ``commit``'s tree, mapped to whether it is a submodule."""
    out = git(root, "ls-tree", "-r", "-z", commit).stdout
    result = {}
    for rec in out.split("\0"):
        if rec:
            meta, path = rec.split("\t", 1)
            result[path] = meta.split()[0] == GITLINK_MODE
    return result


def show_at(root: Path, commit: str, path: str) -> bytes:
    """Return the bytes of ``path`` as it was at ``commit``.

    Raises:
        ConfigError: If git cannot show it.
    """
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [git_exe(), "-C", str(root), "show", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()
        raise ConfigError(f"git show {commit[:7]}:{path} failed:\n{detail}")
    return proc.stdout


def head_commit(root: Path) -> str:
    """Return the full hash of ``root``'s HEAD."""
    return git_out(root, "rev-parse", "HEAD")


def commit_exists(root: Path, sha: str) -> bool:
    """Whether ``sha`` names a commit in ``root``."""
    return git(root, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    """Whether ``ancestor`` is an ancestor of (or equal to) ``descendant``."""
    proc = git(root, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    return proc.returncode == 0


def dirty_tracked(root: Path) -> list[str]:
    """Return tracked paths with uncommitted changes (untracked files don't count)."""
    out = git(root, "status", "--porcelain", "--untracked-files=no", "-z").stdout
    return [rec[3:] for rec in out.split("\0") if rec]


def origin_url(root: Path) -> str:
    """Return the URL of ``root``'s ``origin`` remote, or ``""`` if it has none."""
    proc = git(root, "remote", "get-url", "origin", check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def target_origin_url(target: Path) -> str:
    """Return the ``origin`` URL of the repository whose root is ``target``, or ``""``.

    Only a repository whose root is ``target`` counts, never one it sits inside.
    """
    return origin_url(target) if (target / ".git").is_dir() else ""


@dataclass(frozen=True)
class Remote:
    """The parts of a GitHub remote URL.

    Attributes:
        host: ``github.com`` or ``<org>.ghe.com``.
        owner: The account that owns the repository.
        repo: The repository's name.
    """

    host: str
    owner: str
    repo: str


def github_host(name: str) -> str | None:
    """Return ``name`` in lower case if it is an accepted GitHub host, else ``None``."""
    name = name.lower()
    return name if _GITHUB_HOST_RE.fullmatch(name) else None


def _ssh_hostname(host: str) -> str | None:
    """Return the host name ssh connects to for ``host``, after ~/.ssh/config applies.

    ``ssh -G`` prints the settings ssh would use for the host, without connecting.

    Args:
        host: A host name or a ``Host`` alias.

    Returns:
        The ``hostname`` setting in lower case, or ``None`` if ssh is missing or fails.
    """
    ssh = shutil.which("ssh")
    if ssh is None:
        return None
    try:
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [ssh, "-G", host],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    settings = (line.partition(" ") for line in proc.stdout.splitlines())
    return next((value.strip().lower() for key, _, value in settings if key == "hostname"), None)


def parse_remote(url: str) -> Remote | None:
    """Return the parts of a git remote URL, or ``None`` if it is not on an accepted host.

    An SSH host that is not an accepted one counts when ssh resolves it, an alias, to one.

    Args:
        url: An HTTPS or SSH remote URL, or the scp-like form (``git@HOST:OWNER/NAME``).
    """
    if found := _HTTPS_REMOTE_RE.fullmatch(url):
        host = github_host(found["host"])
    elif found := _SSH_REMOTE_RE.fullmatch(url):
        written = found["url_host"] or found["scp_host"]
        host = github_host(written) or github_host(_ssh_hostname(written) or "")
    else:
        return None
    return Remote(host, found["owner"], found["repo"]) if host else None


def refuse_remote(url: str) -> str | None:
    """Say why ``new`` cannot use the remote URL ``url``, or return ``None`` if it can.

    The reason never holds the URL, which may hold a token.
    """
    if _CREDENTIALS_RE.match(url):
        return "the remote URL holds a user name, password or token; give it without one"
    if parse_remote(url) is None:
        return (
            f"the remote URL is not on {GITHUB_COM} or <org>.ghe.com; "
            "leave it out and add the remote yourself after"
        )
    return None


def resolve_remote(given: str | None, target: Path, *, yes: bool) -> tuple[Remote | None, str]:
    """Settle a new project's remote: an empty clone's origin, ``--remote-url``, or a prompt.

    Args:
        given: The URL from ``--remote-url``, or ``None``.
        target: The directory being created, or an empty clone.
        yes: Never prompt.

    Returns:
        The remote's parts, or ``None`` when there is no remote on an accepted host. Then the
        URL to add as ``origin``, or ``""`` when there is none to add.

    Raises:
        ConfigError: If the URL given cannot be used, or ``target`` already has an origin.
    """
    origin = target_origin_url(target)
    if origin:
        if given:
            raise ConfigError(f"{target} already has an 'origin' remote: leave out --remote-url")
        remote = parse_remote(origin)
        if remote is None:
            print(
                f"note: the folder's 'origin' remote is not on {GITHUB_COM} or <org>.ghe.com, "
                "so it does not set the project's github_host",
                file=sys.stderr,
            )
        return remote, ""
    if given is None and not yes and sys.stdin.isatty():
        while True:
            given = input("Remote URL (blank for none): ").strip()
            reason = refuse_remote(given) if given else None
            if reason is None:
                break
            print(f"error: {reason}", file=sys.stderr)
    url = (given or "").strip()
    if not url:
        return None, ""
    reason = refuse_remote(url)
    if reason:
        raise ConfigError(reason)
    return parse_remote(url), url


def gitlink_sha(root: Path, treeish: str, path: str) -> str | None:
    """Return the commit a submodule ``path`` points at in ``treeish``, or ``None``."""
    proc = git(root, "ls-tree", treeish, "--", path, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    meta = proc.stdout.split("\t", 1)[0].split()
    return meta[2] if meta[0] == GITLINK_MODE else None


def staged_gitlink_sha(root: Path, path: str) -> str | None:
    """Return the commit ``path`` is staged at as a submodule in ``root``'s index, or ``None``.

    The index rather than HEAD, so a project fresh from `new` -- submodules
    added, nothing committed yet -- doesn't read as missing them.
    """
    proc = git(root, "ls-files", "-s", "--", path, check=False)
    meta = proc.stdout.split("\t", 1)[0].split()
    if proc.returncode == 0 and len(meta) > 1 and meta[0] == GITLINK_MODE:
        return meta[1]
    return None


def submodule_entries(root: Path) -> list[tuple[str, str, str]]:
    """Return ``(name, path, url)`` for every entry in ``root``'s ``.gitmodules``."""
    if not (root / ".gitmodules").is_file():
        return []
    proc = git(
        root,
        "config",
        "-f",
        ".gitmodules",
        "--get-regexp",
        r"^submodule\..*\.(path|url)$",
        check=False,
    )
    entries: dict[str, dict[str, str]] = {}
    for line in proc.stdout.splitlines():
        m = re.match(r"^submodule\.(.+)\.(path|url) (.*)$", line)
        if m:
            entries.setdefault(m.group(1), {})[m.group(2)] = m.group(3)
    return [(n, e["path"], e["url"]) for n, e in entries.items() if "path" in e and "url" in e]


# ---------------------------------------------------------------------------
# Normalisation: <template-only> markers and tokens
# ---------------------------------------------------------------------------

# The tag attribute of a feature marker. Any other attribute names a [values] key.
FEATURE_ATTR = "feature"
_FEATURE_TERM = r"!?[A-Za-z_][A-Za-z0-9_]*"
# One value a value marker lists: a version, an alias name, ...
_VALUE_TERM = r"!?[A-Za-z0-9_.-]+"
_CONDITION = (
    rf'\s+(?:{FEATURE_ATTR}="{_FEATURE_TERM}(?:\|{_FEATURE_TERM})*"'
    rf'|(?!{FEATURE_ATTR}=)[A-Za-z_][A-Za-z0-9_]*="{_VALUE_TERM}(?:\|{_VALUE_TERM})*")'
)
_MARKER_OPEN_RE = re.compile(rf"^<template-only((?:{_CONDITION}){{0,2}})>$")
_CONDITION_PARTS_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="([^"]*)"')
_MARKER_CLOSE = "</template-only>"
_COMMENT_LEAD_RE = re.compile(r"^(?:#+|//+|<!--|/\*+|\*+|;+|--)\s*")
_COMMENT_TAIL_RE = re.compile(r"\s*(?:-->|\*/)$")


@dataclass(frozen=True)
class Condition:
    """One condition of a ``<template-only>`` marker, on which projects keep the block.

    Attributes:
        attr: ``feature`` for a feature marker. For a value marker (format 5),
            the ``[values]`` key whose value decides.
        expr: The quoted text. For a feature marker, feature names joined by
            ``|``, each ``!``-prefixed when negated (``a|!b``). For a value
            marker, the values of :attr:`attr` that keep the block, joined by
            ``|`` (``3.15|all-supported``). ``!none`` (format 8) stands for
            every value but ``none``.
    """

    attr: str
    expr: str

    @property
    def terms(self) -> list[str]:
        """The parts of :attr:`expr` between the ``|`` separators."""
        return self.expr.split("|")

    def __str__(self) -> str:
        """The condition as the marker spells it: ``feature="a|!b"``."""
        return f'{self.attr}="{self.expr}"'

    def holds(self, enabled: frozenset[str], values: Mapping[str, str] | None) -> bool:
        """Whether a project with ``enabled`` features and ``values`` meets the condition.

        Any one term is enough. A feature term ``x`` holds when x is enabled. A value term
        ``x`` holds when x is the project's value for :attr:`attr`. ``!x`` holds when ``x``
        does not.

        Args:
            enabled: The project's effective features.
            values: The project's ``[values]``. ``None`` means ``new`` has not asked for
                them yet: every condition on a value holds, so ``new`` sees the tokens
                inside the block and asks for their values too.

        Returns:
            True if the condition holds.
        """
        if self.attr == FEATURE_ATTR:
            held: Collection[str | None] = enabled
        elif values is None:
            return True
        else:
            held = (values.get(self.attr),)
        return any((term.removeprefix("!") in held) != term.startswith("!") for term in self.terms)


def marker_on(line: str) -> tuple[str, tuple[Condition, ...]] | None:
    """Return ``("open", tags)`` or ``("close", ())`` if the whole line is a marker.

    ``tags`` holds the marker's one or two conditions, and is empty for an untagged
    block. The line may carry the file's comment syntax and nothing else, so
    prose that merely mentions a marker (in backticks, mid-sentence) never
    counts.

    Args:
        line: One line of text, without its newline.

    Returns:
        The marker's kind and conditions, or ``None`` for any other line.
    """
    core = _COMMENT_LEAD_RE.sub("", line.strip(), count=1)
    core = _COMMENT_TAIL_RE.sub("", core, count=1).strip()
    if core == _MARKER_CLOSE:
        return ("close", ())
    m = _MARKER_OPEN_RE.match(core)
    if m is None:
        return None
    return (
        "open",
        tuple(Condition(attr, expr) for attr, expr in _CONDITION_PARTS_RE.findall(m[1])),
    )


def block_kept(
    tags: tuple[Condition, ...], enabled: frozenset[str], values: Mapping[str, str] | None
) -> bool:
    """Whether a project with ``enabled`` features and ``values`` keeps a block tagged ``tags``.

    An untagged block is never kept. A tagged block is kept when every one of its
    conditions holds.

    Args:
        tags: The block's conditions, empty if untagged.
        enabled: The project's effective features.
        values: The project's ``[values]``, or ``None`` (see :meth:`Condition.holds`).

    Returns:
        True to keep the block's lines, False to drop them.
    """
    return bool(tags) and all(tag.holds(enabled, values) for tag in tags)


def apply_markers(
    text: str,
    enabled: frozenset[str] | None,
    values: Mapping[str, str] | None,
    *,
    where: str,
) -> tuple[str, set[Condition]]:
    """Strip marker lines and the template-only blocks that don't apply to a child.

    An untagged block is always dropped. A tagged block is dropped unless
    :func:`block_kept` says otherwise. ``enabled=None`` is validation mode: the
    text is returned unchanged, but balance is still checked and the set of
    conditions used is returned.

    Args:
        text: File text with LF line endings.
        enabled: The child's effective features, or ``None`` to validate only.
        values: The child's ``[values]``, or ``None`` (see :meth:`Condition.holds`).
        where: Label for error messages, usually the file's path.

    Returns:
        The resulting text and the set of conditions seen.

    Raises:
        ConfigError: If markers are unbalanced or nested.
    """
    out: list[str] = []
    seen: set[Condition] = set()
    open_at: int | None = None
    open_tags: tuple[Condition, ...] = ()
    swallow_blank = False  # a dropped block sat between blank lines: keep only one
    for n, line in enumerate(text.split("\n"), 1):
        marker = marker_on(line)
        if marker is None:
            in_block = open_at is not None
            keep_block = enabled is None or block_kept(open_tags, enabled, values)
            if not in_block or keep_block:
                if not (swallow_blank and line == ""):
                    out.append(line)
                swallow_blank = False
            continue
        kind, tags = marker
        if kind == "open":
            if open_at is not None:
                raise ConfigError(
                    f"{where}:{n}: <template-only> opened inside the block opened at line {open_at}"
                )
            open_at, open_tags = n, tags
            seen.update(tags)
        else:
            if open_at is None:
                raise ConfigError(f"{where}:{n}: </template-only> with no open block")
            dropped = enabled is not None and not block_kept(open_tags, enabled, values)
            swallow_blank = dropped and (not out or out[-1] == "")
            open_at, open_tags = None, ()
        if enabled is None:
            out.append(line)
    if open_at is not None:
        raise ConfigError(f"{where}:{open_at}: <template-only> block is never closed")
    return "\n".join(out), seen


def shippable_lines(text: str) -> list[tuple[int, str]]:
    """Return the lines of a template file that reach at least one project.

    Marker lines reach no project, and neither do the lines of an untagged
    ``<template-only>`` block. A tagged block reaches the projects whose features
    or values match, so its lines are kept. Balance is not checked here:
    :func:`apply_markers` reports it.

    Args:
        text: File text with LF line endings.

    Returns:
        ``(line number, line)`` pairs, numbered from 1 as in ``text``.
    """
    kept: list[tuple[int, str]] = []
    in_untagged = False
    for n, line in enumerate(text.split("\n"), 1):
        marker = marker_on(line)
        if marker is None:
            if not in_untagged:
                kept.append((n, line))
            continue
        kind, tags = marker
        in_untagged = kind == "open" and not tags
    return kept


def substitute(text: str, replacements: dict[str, str]) -> str:
    """Replace every token literal in one pass, longest literal first.

    Single pass: a replacement is never itself substituted again.

    Args:
        text: Text to rewrite.
        replacements: Template literal -> what the child gets instead.

    Returns:
        The rewritten text.
    """
    if not replacements:
        return text
    pattern = "|".join(re.escape(lit) for lit in sorted(replacements, key=len, reverse=True))
    return re.sub(pattern, lambda m: replacements[m.group(0)], text)


def is_binary(data: bytes) -> bool:
    """Whether ``data`` looks binary (a NUL byte in its first 8 KiB)."""
    return b"\0" in data[:8192]


def template_text(data: bytes, *, where: str) -> str:
    """Decode a template text file as UTF-8, with LF line endings.

    Args:
        data: The file's bytes.
        where: Label for error messages.

    Returns:
        The file's text.

    Raises:
        ConfigError: If the file is not UTF-8.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{where}: not UTF-8 ({e})") from None
    return text.replace("\r\n", "\n")


def normalise(
    data: bytes,
    replacements: dict[str, str],
    enabled: frozenset[str],
    values: Mapping[str, str] | None,
    *,
    where: str,
) -> bytes:
    """Turn template bytes into what the child should hold (markers, tokens, LF).

    Args:
        data: The template file's bytes.
        replacements: Token literal -> child replacement (:meth:`Manifest.replacements`).
        enabled: The child's effective features.
        values: The child's ``[values]``, or ``None`` (see :meth:`Condition.holds`).
        where: Label for error messages.

    Returns:
        The child's version of the file; binary files pass through unchanged.

    Raises:
        ConfigError: If the text is not UTF-8 or its markers are unbalanced.
    """
    if is_binary(data):
        return data
    text, _ = apply_markers(template_text(data, where=where), enabled, values, where=where)
    if text.endswith("\n"):
        # A stripped block can leave blank lines at EOF; keep the single
        # newline that end-of-file-fixer enforces on the child's side.
        text = text.rstrip("\n") + "\n"
    return substitute(text, replacements).encode("utf-8")


def map_path(path: str, manifest: Manifest, replacements: dict[str, str]) -> str:
    """Map a template path to its child path: longest ``[paths]`` prefix, then tokens.

    A token limited to some files (``files``) rewrites their contents, never a path.
    """
    for prefix, target in manifest.paths.items():
        if path.startswith(prefix):
            path = target + path[len(prefix) :]
            break
    unlimited = {
        literal: text
        for literal, text in replacements.items()
        if literal not in manifest.tokens or not manifest.tokens[literal].files
    }
    return substitute(path, unlimited)


def path_clashes(pairs: Iterable[tuple[str, str]]) -> list[str]:
    """Return one message per child path that several (template, child) path pairs land on."""
    sources: dict[str, list[str]] = {}
    for path, child_path in pairs:
        sources.setdefault(child_path, []).append(path)
    return [
        f"{child_path}: shipped from several template files: {', '.join(paths)}"
        for child_path, paths in sources.items()
        if len(paths) > 1
    ]


# ---------------------------------------------------------------------------
# Token transforms
# ---------------------------------------------------------------------------

# Each transform's result must match its pattern: a name usable as a Python
# package (snake), a distribution or command name (kebab), or an environment
# variable prefix (upper).
_TRANSFORM_CHECKS = {
    "snake": re.compile(r"^[a-z][a-z0-9_]*$"),
    "kebab": re.compile(r"^[a-z][a-z0-9-]*$"),
    "upper": re.compile(r"^[A-Z][A-Z0-9_]*$"),
}
TRANSFORMS = tuple(_TRANSFORM_CHECKS)


def transform_value(value: str, transform: str | None) -> str:
    """Derive one spelling of a value: ``My Widget`` -> ``my_widget``, ``my-widget``, ``MY_WIDGET``.

    Spaces, hyphens and underscores all separate words, so any of the three
    spellings (or a free-form name) yields the same results.

    Args:
        value: The child's value, as typed.
        transform: ``snake``, ``kebab``, ``upper``, or ``None`` for the value as-is.

    Returns:
        The derived spelling.

    Raises:
        ValueError: If the derived spelling is not a valid name of its kind.
    """
    if transform is None:
        return value
    words = [w for w in re.split(r"[\s_-]+", value.strip()) if w]
    derived = ("-" if transform == "kebab" else "_").join(words).lower()
    if transform == "upper":
        derived = derived.upper()
    if not _TRANSFORM_CHECKS[transform].match(derived):
        raise ValueError(
            f"{value!r} gives the {transform} name {derived!r}: use letters, digits and "
            "separators, starting with a letter"
        )
    return derived


# ---------------------------------------------------------------------------
# template.toml
# ---------------------------------------------------------------------------


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a path glob: ``*``/``?`` stop at ``/``; ``**`` spans directories."""
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


@dataclass(frozen=True)
class Token:
    """One ``[tokens]`` entry.

    Attributes:
        key: The child ``[values]`` key it reads.
        transform: How the value is spelled in place of this literal, if not as-is.
        required: Whether ``new`` must be given a value (no fallback to the literal).
        format: Text around the value, ``{}`` marking where it goes (``"=={}.*"``).
        aliases: Named values -> the replacement text they stand for, used as-is.
        refs: Other value keys :attr:`format` names, ``{key}`` marking where each
            one's value goes, as given (format 4).
        files: Globs over template paths, as in ``[base]``: the only files whose
            contents get this literal replaced. Empty means every file (format 7).
        exempt: Texts outside :attr:`files` that hold the literal but are not the
            value; ``validate`` accepts the literal inside them (format 7).
    """

    key: str
    transform: str | None = None
    required: bool = False
    format: str | None = None
    aliases: dict[str, str] = field(default_factory=dict)
    refs: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    exempt: tuple[str, ...] = ()

    def applies_in(self, path: str) -> bool:
        """Whether this literal is replaced in the file at template path ``path``.

        Args:
            path: A template path, before ``[paths]`` mapping.

        Returns:
            True when :attr:`files` is empty or one of its globs matches ``path``.
        """
        return not self.files or any(glob_to_regex(p).match(path) for p in self.files)

    def _around(self, form: str, values: Mapping[str, str]) -> tuple[str, str]:
        """Return the text of ``form`` before and after its ``{}``, each ``{ref}`` filled in."""
        before, _, after = form.partition("{}")

        def fill(text: str) -> str:
            return _FORMAT_REF_RE.sub(lambda m: values[m[1]] if m[1] in self.refs else m[0], text)

        return fill(before), fill(after)

    def render(self, value: str, values: Mapping[str, str] | None = None) -> str:
        """Return what replaces this token's literal for ``value``.

        Args:
            value: The child's value for :attr:`key`.
            values: The child's values, for the keys :attr:`refs` names.

        Returns:
            The alias text if ``value`` names an alias, else the value transformed
            and placed into :attr:`format`.

        Raises:
            ValueError: If the transformed value is not a valid name of its kind.
            KeyError: If ``values`` lacks a key :attr:`refs` names.
        """
        if value in self.aliases:
            return self.aliases[value]
        derived = transform_value(value, self.transform)
        if self.format is None:
            return derived
        prefix, suffix = self._around(self.format, values or {})
        return prefix + derived + suffix

    def unformat(self, literal: str, values: Mapping[str, str] | None = None) -> str | None:
        """Return the value whose rendering is ``literal``, or ``None`` if it can't be one.

        Args:
            literal: A rendering of this token.
            values: Values for the keys :attr:`refs` names; with one missing, ``None``.

        Returns:
            The value, or ``None``.
        """
        if self.format is None:
            return literal
        known = values or {}
        if any(ref not in known for ref in self.refs):
            return None
        prefix, suffix = self._around(self.format, known)
        if len(literal) < len(prefix) + len(suffix):
            return None
        if not (literal.startswith(prefix) and literal.endswith(suffix)):
            return None
        return literal[len(prefix) : len(literal) - len(suffix)]


@dataclass(frozen=True)
class Feature:
    """One ``[features.<name>]`` table.

    Attributes:
        name: The feature's name.
        description: One line shown in prompts and in the child's config.
        default: Whether it is on when a child doesn't choose.
        requires: Features that must be on for this one to be.
        conflicts: Features that can't be on together with this one (symmetric).
        options: Features of which exactly one is on while this one is. Each
            requires this one and conflicts with the others; the first takes
            this one's default, the rest default to off. Asked about as one
            choice among them, or none (this feature off).
        after_sync: Commands run in the project after ``new`` and ``update``
            while this feature is on (manifest format 6).
    """

    name: str
    description: str
    default: bool
    requires: tuple[str, ...]
    conflicts: tuple[str, ...] = ()
    options: tuple[str, ...] = ()
    after_sync: tuple[BootstrapStep, ...] = ()


@dataclass(frozen=True)
class Rule:
    """One pattern in ``exclude`` or in a ``managed``/``merge``/``seed`` list.

    Attributes:
        pattern: The glob as written.
        kind: ``managed``, ``merge``, ``seed`` or ``exclude``.
        feature: The feature whose table lists it, or ``None`` for ``[base]`` and ``exclude``.
        regex: The compiled glob.
    """

    pattern: str
    kind: str
    feature: str | None
    regex: re.Pattern[str] = field(repr=False, compare=False)

    def matches(self, path: str) -> bool:
        """Whether this rule's glob matches ``path``."""
        return self.regex.match(path) is not None

    @property
    def where(self) -> str:
        """Where the rule is written, for messages: ``[base].managed '*.yml'``."""
        if self.kind == "exclude":
            table = "exclude"
        elif self.feature is None:
            table = f"[base].{self.kind}"
        else:
            table = f"[features.{self.feature}].{self.kind}"
        return f"{table} {self.pattern!r}"


@dataclass(frozen=True)
class BootstrapStep:
    """One command in ``[new].bootstrap``, run in a newly created project.

    Attributes:
        run: The command and its arguments; no shell.
        stdout: A project-relative file the command's output is written to, or
            ``None`` to show the output.
    """

    run: tuple[str, ...]
    stdout: str | None = None

    def __str__(self) -> str:
        """The command as it would be typed in a shell."""
        line = subprocess.list2cmdline(self.run)
        return f"{line} > {self.stdout}" if self.stdout else line


@dataclass(frozen=True)
class Manifest:
    """A parsed ``template.toml``.

    Attributes:
        root: The template checkout.
        format: Its ``manifest_format``.
        tokens: Template literal -> the token it is.
        paths: Template directory prefix -> child directory prefix, longest first.
        features: Feature name -> feature, in declaration order.
        rules: Every classification rule.
        bootstrap: Commands ``new`` runs in the project it creates, in order.
        next_steps: Lines ``new`` prints when it is done.
        after_sync: Commands run in every project after ``new`` and ``update``,
            before those of its features.
    """

    root: Path
    format: int
    tokens: dict[str, Token]
    paths: dict[str, str]
    features: dict[str, Feature]
    rules: tuple[Rule, ...]
    bootstrap: tuple[BootstrapStep, ...] = ()
    next_steps: tuple[str, ...] = ()
    after_sync: tuple[BootstrapStep, ...] = ()

    @property
    def value_keys(self) -> list[str]:
        """Every ``[values]`` key a child needs, sorted."""
        return sorted({t.key for t in self.tokens.values()})

    @property
    def required_keys(self) -> set[str]:
        """The value keys any of whose tokens is ``required``."""
        return {t.key for t in self.tokens.values() if t.required}

    def placeholder_values(self) -> dict[str, str]:
        """Map each value key to the template's own value, read from its first literal.

        A literal that is one of its token's alias texts gives that alias's
        name, so the template itself can use an alias (``all-supported``).
        Any other literal gives its value unformatted. Substituting these
        changes nothing, as long as every literal of a key is a rendering of
        that value (``validate`` checks this). Tokens whose format names other
        keys come last, so those keys have their values.
        """
        values: dict[str, str] = {}
        for literal, token in sorted(self.tokens.items(), key=lambda item: bool(item[1].refs)):
            if token.key not in values:
                alias = next((a for a, text in token.aliases.items() if text == literal), None)
                values[token.key] = alias or token.unformat(literal, values) or literal
        return values

    def option_of(self, name: str) -> str | None:
        """Return the feature whose ``options`` list ``name``, if any."""
        return next((f.name for f in self.features.values() if name in f.options), None)

    def keys_in(self, texts: list[str]) -> set[str]:
        """Return the value keys with a token literal in any of ``texts``, and those it names."""
        hits = [t for literal, t in self.tokens.items() if any(literal in s for s in texts)]
        return {t.key for t in hits} | {ref for t in hits for ref in t.refs}

    def aliases_of(self, key: str) -> list[str]:
        """Return the alias names the tokens of ``key`` declare, sorted."""
        return sorted({a for t in self.tokens.values() if t.key == key for a in t.aliases})

    def replacements(self, values: dict[str, str]) -> dict[str, str]:
        """Map each token literal to what a child with ``values`` gets instead.

        Args:
            values: The child's ``[values]``.

        Returns:
            Template literal -> replacement text (:meth:`Token.render`).

        Raises:
            ConfigError: If a value gives an invalid name under a transform.
        """
        result: dict[str, str] = {}
        for literal, token in self.tokens.items():
            try:
                result[literal] = token.render(values[token.key], values)
            except ValueError as e:
                raise ConfigError(f"[values] {token.key}: {e}") from None
        return result

    def replacements_in(self, replacements: Mapping[str, str], path: str) -> dict[str, str]:
        """Return the entries of ``replacements`` whose token applies in one file.

        Args:
            replacements: Literal -> replacement, from this manifest's
                :meth:`replacements`.
            path: The file's template path.

        Returns:
            The entries whose token :meth:`Token.applies_in` ``path``.
        """
        return {
            literal: text
            for literal, text in replacements.items()
            if self.tokens[literal].applies_in(path)
        }


def _table(raw: object, where: str) -> dict[str, Any]:
    """Return ``raw`` as a TOML table, or raise naming ``where``."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a table")
    return raw


def _str_list(raw: object, where: str) -> list[str]:
    """Return ``raw`` as a list of non-empty strings, or raise naming ``where``."""
    if not isinstance(raw, list) or not all(isinstance(x, str) and x for x in raw):
        raise ConfigError(f"{where}: expected a list of non-empty strings")
    return raw


def _reject_unknown(raw: dict[str, Any], allowed: Iterable[str], where: str) -> None:
    """Raise if ``raw`` has keys outside ``allowed``."""
    allowed = list(allowed)
    unknown = sorted(set(raw) - set(allowed))
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(allowed)}"
        )


_DIR_PREFIX_RE = re.compile(r"^(?:[^/]+/)+$")


def _is_dir_prefix(s: str) -> bool:
    """Whether ``s`` is a relative directory path ending in ``/``, without ``.``/``..``."""
    return bool(_DIR_PREFIX_RE.match(s)) and not {".", ".."} & set(s.split("/"))


def load_manifest(root: Path) -> Manifest:
    """Read and parse ``root/template.toml``.

    Raises:
        ConfigError: If it is missing or invalid.
    """
    path = root / MANIFEST_NAME
    if not path.is_file():
        raise ConfigError(f"{path}: not found -- is {root} a template checkout?")
    return parse_manifest(path.read_text("utf-8"), root, where=MANIFEST_NAME)


def _parse_token(literal: str, raw: object, fmt: int, where: str) -> Token:
    """Parse one ``[tokens]`` entry: a key name, or (format 3) a table."""
    if isinstance(raw, str):
        if not literal or not _IDENT_RE.match(raw):
            raise ConfigError(
                f"{where}: [tokens] {literal!r}: value must be an identifier naming a "
                "child [values] key"
            )
        return Token(raw)
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: [tokens] {literal!r}: expected a key name or a table")
    if fmt < 3:
        raise ConfigError(f"{where}: [tokens] {literal!r}: tables need manifest_format = 3")
    tw = f"{where}: [tokens] {literal!r}"
    _reject_unknown(
        raw, ("key", "transform", "required", "format", "aliases", "files", "exempt"), tw
    )
    key, transform, required = raw.get("key"), raw.get("transform"), raw.get("required", False)
    form, aliases = raw.get("format"), raw.get("aliases", {})
    if not literal or not isinstance(key, str) or not _IDENT_RE.match(key):
        raise ConfigError(f"{tw}: key must be an identifier naming a child [values] key")
    if transform is not None and transform not in TRANSFORMS:
        raise ConfigError(f"{tw}: transform must be one of {', '.join(TRANSFORMS)}")
    if not isinstance(required, bool):
        raise ConfigError(f"{tw}: required must be a boolean")
    if form is not None and (not isinstance(form, str) or form.count("{}") != 1):
        raise ConfigError(f'{tw}: format must be a string holding "{{}}" exactly once')
    refs = tuple(dict.fromkeys(_FORMAT_REF_RE.findall(form or "")))
    if refs and fmt < 4:
        raise ConfigError(f"{tw}: a format naming another key ({{key}}) needs manifest_format = 4")
    valid_aliases = isinstance(aliases, dict) and all(
        isinstance(k, str) and k and isinstance(v, str) for k, v in aliases.items()
    )
    if not valid_aliases:
        raise ConfigError(f"{tw}: aliases must be a table of names to strings")
    files, exempt = _parse_token_limits(literal, raw, fmt, tw)
    return Token(key, transform, required, form, dict(aliases), refs, files, exempt)


def _parse_token_limits(
    literal: str, raw: dict[str, Any], fmt: int, tw: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Parse a token table's ``files`` and ``exempt`` (format 7).

    Args:
        literal: The token's literal.
        raw: The token's table.
        fmt: The manifest's format.
        tw: Label for error messages, naming the token.

    Returns:
        The globs the token is limited to, and its exempt texts; each ``()``
        when the table lacks the key.

    Raises:
        ConfigError: If either key needs a newer format or is malformed, if
            ``exempt`` comes without ``files``, or if an exempt text does not
            hold the literal.
    """
    files: tuple[str, ...] = ()
    if "files" in raw:
        if fmt < 7:
            raise ConfigError(f"{tw}: files needs manifest_format = 7")
        value = raw["files"]
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(f, str) and f for f in value)
        ):
            raise ConfigError(f"{tw}: files must be a non-empty list of non-empty strings")
        files = tuple(value)
    if "exempt" not in raw:
        return files, ()
    if fmt < 7:
        raise ConfigError(f"{tw}: exempt needs manifest_format = 7")
    if not files:
        # Without files the literal is replaced everywhere: nothing to exempt from.
        raise ConfigError(f"{tw}: exempt needs files")
    value = raw["exempt"]
    if not isinstance(value, list) or not all(isinstance(t, str) and t for t in value):
        raise ConfigError(f"{tw}: exempt must be a list of non-empty strings")
    for text in value:
        if literal not in text:
            raise ConfigError(f"{tw}: exempt text {text!r} does not hold the literal")
    return files, tuple(value)


def _check_token_refs(tokens: dict[str, Token], where: str) -> None:
    """Check that each key a token's format names is another token's, which names none itself.

    Raises:
        ConfigError: On the first reference that breaks the rule.
    """
    naming = {t.key for t in tokens.values() if t.refs}
    keys = {t.key for t in tokens.values()}
    for literal, token in tokens.items():
        for ref in token.refs:
            if ref == token.key or ref not in keys or ref in naming:
                raise ConfigError(
                    f"{where}: [tokens] {literal!r}: format names {{{ref}}}, which must be "
                    "another token's key, and one whose own formats name no key"
                )


def parse_manifest(text: str, root: Path, *, where: str) -> Manifest:
    """Parse ``template.toml`` text.

    Args:
        text: The manifest's contents.
        root: The template checkout it belongs to.
        where: Label for error messages.

    Returns:
        The parsed manifest.

    Raises:
        ConfigError: If anything in it is invalid, or needs a newer format than declared.
    """
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{where}: {e}") from None
    w = where
    # The format before anything else: a newer manifest may have keys this tool doesn't know.
    fmt = raw.get("manifest_format")
    if type(fmt) is not int or fmt < 1:
        raise ConfigError(f"{w}: manifest_format must be a positive integer, not {fmt!r}")
    if fmt > MANIFEST_FORMAT:
        raise ConfigError(
            f"{w}: manifest_format = {fmt}, but this tool reads formats up to {MANIFEST_FORMAT}; "
            "use the sync tool from the same template checkout"
        )
    _reject_unknown(
        raw, ("manifest_format", "tokens", "paths", "exclude", "base", "features", "new"), w
    )
    if "paths" in raw and fmt < 2:
        raise ConfigError(f"{w}: [paths] needs manifest_format = 2")
    if "new" in raw and fmt < 3:
        raise ConfigError(f"{w}: [new] needs manifest_format = 3")
    bootstrap, next_steps = _parse_new(_table(raw.get("new", {}), f"{w}: [new]"), w)

    tokens = {
        literal: _parse_token(literal, value, fmt, w)
        for literal, value in _table(raw.get("tokens", {}), f"{w}: [tokens]").items()
    }
    _check_token_refs(tokens, w)

    paths: dict[str, str] = {}
    for prefix, target in _table(raw.get("paths", {}), f"{w}: [paths]").items():
        target_ok = isinstance(target, str) and (target == "" or _is_dir_prefix(target))
        if not _is_dir_prefix(prefix) or not target_ok:
            raise ConfigError(
                f'{w}: [paths] {prefix!r}: keys must be relative directories ending in "/", '
                f'and values the same or "" for the child\'s root'
            )
        paths[prefix] = target
    paths = dict(sorted(paths.items(), key=lambda kv: len(kv[0]), reverse=True))

    rules: list[Rule] = [
        Rule(pat, "exclude", None, glob_to_regex(pat))
        for pat in _str_list(raw.get("exclude", []), f"{w}: exclude")
    ]
    base = _table(raw.get("base", {}), f"{w}: [base]")
    _reject_unknown(base, (*STRATEGIES, "after_sync"), f"{w}: [base]")
    if "after_sync" in base and fmt < 9:
        raise ConfigError(f"{w}: [base]: after_sync needs manifest_format = 9")
    base_after_sync = _parse_steps(
        base.get("after_sync", []), f"{w}: [base].after_sync", allow_stdout=False
    )
    for kind in STRATEGIES:
        for pat in _str_list(base.get(kind, []), f"{w}: [base].{kind}"):
            rules.append(Rule(pat, kind, None, glob_to_regex(pat)))

    features: dict[str, Feature] = {}
    with_default: set[str] = set()
    feature_keys = (
        "description",
        "default",
        "requires",
        "conflicts",
        "options",
        "after_sync",
        *STRATEGIES,
    )
    for name, value in _table(raw.get("features", {}), f"{w}: [features]").items():
        fw = f"{w}: [features.{name}]"
        if not _IDENT_RE.match(name):
            raise ConfigError(f"{fw}: feature names must be identifiers")
        tbl = _table(value, fw)
        _reject_unknown(tbl, feature_keys, fw)
        description = tbl.get("description", "")
        default = tbl.get("default", True)
        if not isinstance(description, str) or not isinstance(default, bool):
            raise ConfigError(f"{fw}: description must be a string and default a boolean")
        for key in ("conflicts", "options"):
            if key in tbl and fmt < 3:
                raise ConfigError(f"{fw}: {key} needs manifest_format = 3")
        if "after_sync" in tbl and fmt < 6:
            raise ConfigError(f"{fw}: after_sync needs manifest_format = 6")
        if "default" in tbl:
            with_default.add(name)
        requires = tuple(_str_list(tbl.get("requires", []), f"{fw}.requires"))
        conflicts = tuple(_str_list(tbl.get("conflicts", []), f"{fw}.conflicts"))
        options = tuple(_str_list(tbl.get("options", []), f"{fw}.options"))
        after_sync = _parse_steps(tbl.get("after_sync", []), f"{fw}.after_sync", allow_stdout=False)
        features[name] = Feature(
            name, description, default, requires, conflicts, options, after_sync
        )
        for kind in STRATEGIES:
            for pat in _str_list(tbl.get(kind, []), f"{fw}.{kind}"):
                rules.append(Rule(pat, kind, name, glob_to_regex(pat)))

    features = _expand_options(features, with_default, w)
    for f in features.values():
        for req in f.requires:
            if req not in features:
                raise ConfigError(f"{w}: [features.{f.name}] requires unknown feature {req!r}")
        for other in f.conflicts:
            if other not in features or other == f.name:
                raise ConfigError(
                    f"{w}: [features.{f.name}] conflicts with {other!r}, which is not another "
                    "declared feature"
                )
    _check_no_cycles(features, w)
    return Manifest(
        root,
        fmt,
        tokens,
        paths,
        _symmetric_conflicts(features),
        tuple(rules),
        bootstrap,
        next_steps,
        base_after_sync,
    )


def _parse_new(
    new: dict[str, Any], where: str
) -> tuple[tuple[BootstrapStep, ...], tuple[str, ...]]:
    """Parse the ``[new]`` table: ``bootstrap`` steps and ``next_steps`` lines."""
    nw = f"{where}: [new]"
    _reject_unknown(new, ("bootstrap", "next_steps"), nw)
    steps = _parse_steps(new.get("bootstrap", []), f"{nw}.bootstrap", allow_stdout=True)
    next_steps = tuple(_str_list(new.get("next_steps", []), f"{nw}.next_steps"))
    return steps, next_steps


def _parse_steps(raw_steps: object, where: str, *, allow_stdout: bool) -> tuple[BootstrapStep, ...]:
    """Parse a list of ``{ run = [...] }`` tables into steps.

    Args:
        raw_steps: The TOML value.
        where: Label for error messages, such as ``t: [new].bootstrap``.
        allow_stdout: Whether a step may name a ``stdout`` file.

    Returns:
        The steps, in order.

    Raises:
        ConfigError: If the value is not a list of valid step tables.
    """
    if not isinstance(raw_steps, list):
        raise ConfigError(f"{where}: expected a list of tables")
    steps: list[BootstrapStep] = []
    for i, raw in enumerate(raw_steps):
        sw = f"{where}[{i}]"
        step = _table(raw, sw)
        _reject_unknown(step, ("run", "stdout") if allow_stdout else ("run",), sw)
        run = _str_list(step.get("run"), f"{sw}.run")
        if not run:
            raise ConfigError(f"{sw}.run: expected a command and its arguments")
        stdout = step.get("stdout")
        stdout_ok = stdout is None or (
            isinstance(stdout, str)
            and bool(stdout)
            and not stdout.startswith("/")
            and not {"", ".", ".."} & set(stdout.replace("\\", "/").split("/"))
            and ":" not in stdout
        )
        if not stdout_ok:
            raise ConfigError(f"{sw}.stdout: expected a file path relative to the project")
        steps.append(BootstrapStep(tuple(run), stdout))
    return tuple(steps)


def _expand_options(
    features: dict[str, Feature], with_default: set[str], where: str
) -> dict[str, Feature]:
    """Check each ``options`` list and write out what it implies for its options.

    Each option requires the feature that lists it and conflicts with its
    other options. The first option takes that feature's default, so a project
    that keeps it gets the first option; the rest default to off.

    Args:
        features: The declared features.
        with_default: The features that declare ``default`` themselves.
        where: Label for error messages.

    Returns:
        ``features``, with the options' requires, conflicts and defaults filled in.

    Raises:
        ConfigError: If an options list is invalid.
    """
    owner: dict[str, str] = {}
    for f in features.values():
        if not f.options:
            continue
        fw = f"{where}: [features.{f.name}]"
        if (
            len(f.options) < 2
            or len(set(f.options)) < len(f.options)
            or not all(o in features and o != f.name for o in f.options)
        ):
            raise ConfigError(f"{fw}.options: list two or more other declared features")
        for o in f.options:
            ow = f"{where}: [features.{o}]"
            if o in owner:
                raise ConfigError(f"{ow} is an option of both {owner[o]} and {f.name}")
            if features[o].options:
                raise ConfigError(f"{ow} is an option of {f.name}, so it can't have options")
            if o in with_default:
                raise ConfigError(
                    f"{ow} is an option of {f.name}, whose default decides; remove its default"
                )
            owner[o] = f.name
    expanded = dict(features)
    for o, name in owner.items():
        options = features[name].options
        expanded[o] = dataclasses.replace(
            features[o],
            default=features[name].default if o == options[0] else False,
            requires=tuple(dict.fromkeys((*features[o].requires, name))),
            conflicts=tuple(
                dict.fromkeys((*features[o].conflicts, *(x for x in options if x != o)))
            ),
        )
    return expanded


def _symmetric_conflicts(features: dict[str, Feature]) -> dict[str, Feature]:
    """Return ``features`` with each conflict recorded on both of its sides."""
    pairs = {(f.name, other) for f in features.values() for other in f.conflicts}
    pairs |= {(b, a) for a, b in pairs}
    return {
        name: dataclasses.replace(f, conflicts=tuple(o for o in features if (name, o) in pairs))
        for name, f in features.items()
    }


def _check_no_cycles(features: dict[str, Feature], where: str) -> None:
    """Raise if ``requires`` links form a cycle."""
    state: dict[str, int] = {}  # 1 = on the current path, 2 = done

    def visit(name: str, path: list[str]) -> None:
        if state.get(name) == 2:
            return
        if state.get(name) == 1:
            cycle = [*path[path.index(name) :], name]
            raise ConfigError(f"{where}: feature requires cycle: {' -> '.join(cycle)}")
        state[name] = 1
        for req in features[name].requires:
            visit(req, [*path, name])
        state[name] = 2

    for name in features:
        visit(name, [])


@dataclass(frozen=True)
class Classified:
    """The rule a tracked path falls under.

    Attributes:
        kind: ``managed``, ``merge``, ``seed`` or ``exclude``.
        feature: The rule's feature, or ``None``.
        rule: The rule itself.
    """

    kind: str
    feature: str | None
    rule: Rule


def classify_one(manifest: Manifest, path: str) -> Classified | None:
    """Return the single rule matching ``path``, or ``None`` if none does.

    Raises:
        ConfigError: If several rules match.
    """
    hits = [r for r in manifest.rules if r.matches(path)]
    if len(hits) > 1:
        raise ConfigError(f"{path}: matched by several rules: " + "; ".join(r.where for r in hits))
    if not hits:
        return None
    return Classified(hits[0].kind, hits[0].feature, hits[0])


def classify(manifest: Manifest, paths: Iterable[str]) -> dict[str, Classified]:
    """Classify every path, reporting all unclassified or ambiguous ones at once.

    Raises:
        ConfigError: Listing every path that matches no rule or several.
    """
    result: dict[str, Classified] = {}
    problems: list[str] = []
    for path in paths:
        try:
            cl = classify_one(manifest, path)
        except ConfigError as e:
            problems.append(str(e))
            continue
        if cl is None:
            problems.append(
                f"{path}: not classified -- add it to {MANIFEST_NAME} "
                "(managed, merge, seed, or exclude)"
            )
        else:
            result[path] = cl
    if problems:
        raise ConfigError("\n".join(problems))
    return result


def effective_features(
    manifest: Manifest, chosen: dict[str, bool]
) -> tuple[frozenset[str], list[str]]:
    """Resolve a child's feature choices into the set of features that are on.

    Unchosen features take their defaults, except that a default yields to an
    explicit choice it conflicts with, and a feature with ``options`` is on
    when one of them is chosen. Then ``requires`` turns off any feature whose
    requirement is off.

    Args:
        manifest: The template's manifest.
        chosen: The child's explicit choices.

    Returns:
        The features that are on, and notes on any that were turned off.

    Raises:
        ConfigError: If two conflicting features are both on, or a feature with
            ``options`` is on with none of them.
    """
    on = {name: f.default for name, f in manifest.features.items()}
    on.update(chosen)
    for name, f in manifest.features.items():
        if name not in chosen and any(chosen.get(o) for o in f.options):
            on[name] = True
    notes: list[str] = []
    for name, f in manifest.features.items():
        winners = [c for c in f.conflicts if chosen.get(c)]
        if name not in chosen and on[name] and winners:
            on[name] = False
            notes.append(f"feature {name} turned off: it conflicts with {', '.join(winners)}")
    changed = True
    while changed:
        changed = False
        for name, f in manifest.features.items():
            missing = [r for r in f.requires if not on[r]]
            if on[name] and missing:
                on[name] = False
                changed = True
                notes.append(f"feature {name} turned off: it requires {', '.join(missing)}")
    clashes = sorted(
        {tuple(sorted((a, b))) for a, f in manifest.features.items() for b in f.conflicts}
    )
    both_on = [f"{a} and {b}" for a, b in clashes if on[a] and on[b]]
    if both_on:
        raise ConfigError(
            "conflicting features are both on: " + "; ".join(both_on) + " -- turn one off"
        )
    empty = [
        name
        for name, f in manifest.features.items()
        if f.options and on[name] and not any(on[o] for o in f.options)
    ]
    if empty:
        raise ConfigError(
            "; ".join(f"{name} is on, but none of its options is" for name in empty)
            + " -- turn one option on, or the feature off"
        )
    return frozenset(n for n, v in on.items() if v), notes


# ---------------------------------------------------------------------------
# .template.toml
# ---------------------------------------------------------------------------

FEATURES_COMMENT = (
    "# Optional template features. A declined feature's files are not tracked;",
    "# switching one after an update has applied it is largely manual.",
)
NO_FEATURES_COMMENT = "# (the template declares no optional features)"

# Features the template no longer has, with why. A child's .template.toml may
# still name one: reading the config skips it instead of failing, and `update`
# removes its line. Keep an entry for as long as old children may still name it.
RETIRED_FEATURES: dict[str, str] = {
    "contributing_guide": "CONTRIBUTING.md is now part of every project",
}


@dataclass(frozen=True)
class ChildConfig:
    """A parsed child ``.template.toml``.

    Attributes:
        root: The child project.
        config: The :data:`CHILD_CONFIG_PATHS` entry it was read from.
        url: The template URL it records.
        commit: The template commit the child is pinned to.
        values: Token values.
        features: Explicit feature choices.
        overrides: Per-file strategy overrides.
    """

    root: Path
    config: str
    url: str
    commit: str
    values: dict[str, str]
    features: dict[str, bool]
    overrides: dict[str, str]


def child_config_skeleton(manifest: Manifest) -> str:
    """Return a ``.template.toml`` to fill in by hand, for a project made without `new`."""
    return render_child_config(
        manifest,
        url="",
        commit="<template commit this project was created from>",
        values=dict.fromkeys(manifest.value_keys, ""),
        features={},
    )


def accepted_host(value: str, where: str) -> str:
    """Return a ``github_host`` value in lower case.

    Args:
        value: The value given.
        where: Label for the error message.

    Raises:
        ConfigError: If it is neither an accepted GitHub host nor :data:`NO_HOST`.
    """
    host = NO_HOST if value == NO_HOST else github_host(value)
    if host is None:
        raise ConfigError(f"{where} github_host must be {GITHUB_COM}, <org>.ghe.com or {NO_HOST}")
    return host


def load_child_config(root: Path, manifest: Manifest) -> ChildConfig:
    """Read the child's ``.template.toml`` from the first of :data:`CHILD_CONFIG_PATHS`.

    Args:
        root: The child project.
        manifest: The template's manifest, which says what keys are valid.

    Returns:
        The parsed config.

    Raises:
        ConfigError: If none is found (the message carries a skeleton) or it is invalid.
    """
    config = next((rel for rel in CHILD_CONFIG_PATHS if (root / rel).is_file()), None)
    if config is None:
        raise ConfigError(
            f"{root}: no {' or '.join(CHILD_CONFIG_PATHS)}. Was this project created with "
            f"`template_sync.py new`? If not, write one by hand:\n\n"
            f"{child_config_skeleton(manifest)}"
        )
    path = root / config
    try:
        raw = tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    w = str(path)
    _reject_unknown(raw, ("template", "values", "features", "overrides"), w)
    t = _table(raw.get("template", {}), f"{w}: [template]")
    _reject_unknown(t, ("url", "commit"), f"{w}: [template]")
    url = t.get("url", "")
    commit = t.get("commit", "")
    if not isinstance(url, str) or not isinstance(commit, str) or not _HEX_RE.match(commit):
        raise ConfigError(f"{w}: [template] needs url (string) and commit (a template commit hash)")

    values = _table(raw.get("values", {}), f"{w}: [values]")
    if "github_host" in manifest.value_keys:
        values.setdefault("github_host", GITHUB_COM)  # made before the template had the key
    missing = [k for k in manifest.value_keys if k not in values]
    if missing:
        lines = "\n".join(f'  {k} = "..."' for k in missing)
        raise ConfigError(
            f"{w}: [values] missing {', '.join(missing)} (every template token needs a value); "
            f"add to [values]:\n{lines}"
        )
    _reject_unknown(values, manifest.value_keys, f"{w}: [values]")
    if not all(isinstance(v, str) for v in values.values()):
        raise ConfigError(f"{w}: [values] must all be strings")
    if "github_host" in values:
        values["github_host"] = accepted_host(values["github_host"], f"{w}: [values]")
        empty = [k for k in ("github_user", "repo", "repo_owner") if values.get(k) == ""]
        if values["github_host"] != NO_HOST and empty:
            raise ConfigError(
                f"{w}: [values] {', '.join(empty)} needs a value when github_host is not {NO_HOST}"
            )

    features = _table(raw.get("features", {}), f"{w}: [features]")
    features = {k: v for k, v in features.items() if k not in RETIRED_FEATURES}
    _reject_unknown(features, manifest.features, f"{w}: [features]")
    if not all(isinstance(v, bool) for v in features.values()):
        raise ConfigError(f"{w}: [features] must all be booleans")

    overrides = _table(raw.get("overrides", {}), f"{w}: [overrides]")
    for p, s in overrides.items():
        if s not in CHILD_STRATEGIES:
            raise ConfigError(
                f"{w}: [overrides] {p!r} = {s!r}; expected one of {', '.join(CHILD_STRATEGIES)}"
            )
    return ChildConfig(root, config, url, commit, dict(values), dict(features), dict(overrides))


def toml_str(s: str) -> str:
    """Quote ``s`` as a TOML basic string."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_child_config(
    manifest: Manifest,
    *,
    url: str,
    commit: str,
    values: dict[str, str],
    features: dict[str, bool],
) -> str:
    """Render a child's ``.template.toml``.

    Args:
        manifest: The template's manifest.
        url: The template URL to record.
        commit: The template commit to pin.
        values: Token values, one per :attr:`Manifest.value_keys`.
        features: Feature choices; missing ones are written as their defaults.

    Returns:
        The file's text.
    """
    lines = [
        f"# {CHILD_CONFIG_NAME} -- which template this project came from and how it is",
        "# kept in sync. Written by the template's scripts/template_sync.py; `update`",
        "# moves `commit`, and adds options the template has gained to [features].",
        "# Edit [values], [features] and [overrides] by hand.",
        "#",
        "# To bring in the template's later changes, commit your work, then run its sync",
        "# tool from a checkout of the template (here, ../python-repo-template):",
        "#",
        "#   git -C ../python-repo-template pull",
        "#   uv run ../python-repo-template/scripts/template_sync.py check .     "
        "# what would change",
        "#   uv run ../python-repo-template/scripts/template_sync.py update .    "
        "# apply it, then review",
        "#",
        "# To keep this file out of the project's history, `git rm --cached` it and move",
        "# it to .local/, which .gitignore ignores; a fresh clone then needs its own copy.",
        "#",
        "# This is the only file in the project that refers to the template. To cut the",
        "# project loose from it, delete this file.",
        "",
        "[template]",
        f"url = {toml_str(url)}",
        f"commit = {toml_str(commit)}",
        "",
        "[values]",
        "# One entry per token the template substitutes, in file contents and paths.",
        *[f"{k} = {toml_str(values[k])}" for k in manifest.value_keys],
        "",
        "[features]",
    ]
    if manifest.features:
        lines.extend(FEATURES_COMMENT)
        for name, f in manifest.features.items():
            if f.description:
                lines.append(f"# {f.description}")
            lines.append(f"{name} = {'true' if features.get(name, f.default) else 'false'}")
    else:
        lines.append(NO_FEATURES_COMMENT)
    lines += [
        "",
        "[overrides]",
        "# Per-file strategy overrides, keyed by path as listed in the template's",
        "# template.toml: managed, merge, seed, or ignore. For example:",
        '#   ".gitignore" = "merge"    # I add my own ignores; merge template changes in',
        '#   "Makefile" = "ignore"     # forked for good; stop tracking it',
        "",
    ]
    return "\n".join(lines)


def bump_pin(path: Path, commit: str) -> None:
    """Rewrite the ``commit = ...`` line of the child config at ``path``.

    Raises:
        ConfigError: If the line can't be found.
    """
    text = path.read_text("utf-8")
    new, n = re.subn(
        r'(?m)^(\s*commit\s*=\s*)"[^"]*"',
        lambda m: m.group(1) + toml_str(commit),
        text,
        count=1,
    )
    if n != 1:
        raise ConfigError(f"{path}: could not find the `commit = ...` line to update")
    path.write_text(new, "utf-8", newline="\n")


def with_feature_choices(text: str, features: dict[str, Feature], choices: dict[str, bool]) -> str:
    """Return ``.template.toml`` text with ``choices`` added at the end of its [features] table.

    Args:
        text: The config's current text.
        features: The manifest's features, for their descriptions.
        choices: Feature name -> choice to add.

    Returns:
        The new text; a ``[features]`` table is appended if there is none.
    """
    entries: list[str] = []
    for name, on in choices.items():
        if features[name].description:
            entries.append(f"# {features[name].description}")
        entries.append(f"{name} = {'true' if on else 'false'}")
    lines = text.rstrip("\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip() == "[features]"), None)
    if start is None:
        return "\n".join([*lines, "", "[features]", *FEATURES_COMMENT, *entries]) + "\n"
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines)
    )
    section = lines[start + 1 : end]
    if NO_FEATURES_COMMENT in section:
        at = section.index(NO_FEATURES_COMMENT)
        section[at : at + 1] = FEATURES_COMMENT
    while section and not section[-1].strip():
        section.pop()
    rest = lines[end:]
    return (
        "\n".join([*lines[: start + 1], *section, *entries, *([""] if rest else []), *rest]) + "\n"
    )


def without_retired_features(text: str) -> tuple[str, list[str]]:
    """Return ``.template.toml`` text without the lines that set a retired feature.

    Only ``name = ...`` lines inside the ``[features]`` table are removed. A
    comment line right above one is removed with it, since `new` and `update`
    write each feature's description there.

    Args:
        text: The config's current text.

    Returns:
        The new text, and the retired feature names that were removed.
    """
    lines = text.split("\n")
    out: list[str] = []
    removed: list[str] = []
    in_features = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_features = stripped == "[features]"
        name = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
        if in_features and name in RETIRED_FEATURES:
            removed.append(name)
            if out and out[-1].lstrip().startswith("#") and out[-1] not in FEATURES_COMMENT:
                out.pop()
            continue
        out.append(line)
    return "\n".join(out), removed


def drop_retired_features(cfg: ChildConfig) -> None:
    """Remove retired features from a child's config file, and say why for each.

    Args:
        cfg: The child's config.
    """
    path = cfg.root / cfg.config
    text, removed = without_retired_features(path.read_text("utf-8"))
    if not removed:
        return
    path.write_text(text, "utf-8", newline="\n")
    for name in removed:
        print(f"removed from {cfg.config}: {name} ({RETIRED_FEATURES[name]})")


def record_new_features(manifest: Manifest, cfg: ChildConfig, *, yes: bool) -> ChildConfig:
    """Settle the template features a child's config doesn't mention, and write them into it.

    Asked about when interactive. A feature not asked about is recorded as it
    takes effect: its default, unless that conflicts with a feature that is on
    or requires one that is off. Recorded either way, so the choice `update`
    applies shows in the child's config and in its diff.

    Args:
        manifest: The template's manifest.
        cfg: The child's config.
        yes: Never prompt.

    Returns:
        The config, re-read after the write (unchanged if nothing was undecided).

    Raises:
        ConfigError: If the choices can't be written into the file, or two
            conflicting features are both on.
    """
    undecided = [name for name in manifest.features if name not in cfg.features]
    if not undecided:
        return cfg
    intro = "The template has options this project hasn't chosen yet:"
    chosen = resolve_features(manifest, cfg.features, yes=yes, intro=intro)
    enabled, _ = effective_features(manifest, chosen)
    choices = {name: chosen.get(name, name in enabled) for name in undecided}
    summary = ", ".join(f"{name} = {'true' if v else 'false'}" for name, v in choices.items())
    path = cfg.root / cfg.config
    text = with_feature_choices(path.read_text("utf-8"), manifest.features, choices)
    try:
        recorded = tomllib.loads(text).get("features", {})
    except tomllib.TOMLDecodeError:
        recorded = {}
    if any(recorded.get(name) != v for name, v in choices.items()):
        raise ConfigError(
            f"{path}: could not add to [features]; add these by hand, then rerun: {summary}"
        )
    path.write_text(text, "utf-8", newline="\n")
    print(f"recorded in {cfg.config}: {summary}")
    return load_child_config(cfg.root, manifest)


# ---------------------------------------------------------------------------
# Planning a sync
# ---------------------------------------------------------------------------


@dataclass
class FileResult:
    """What a sync found, and would do, for one file.

    Attributes:
        path: Template-relative path.
        child_path: Child-relative path (``[paths]`` and tokens applied).
        strategy: The effective strategy (after ``[overrides]``).
        status: One word: ``ok``, ``update``, ``drift``, ``conflict``, ...
        note: Why, for the report.
        content: What ``update`` writes (``None``: nothing, or a delete).
        executable: Whether the written file should be executable.
        error: Counts as an error (``check`` exits 1).
        change: ``update`` would write or delete it.
    """

    path: str
    child_path: str
    strategy: str
    status: str = "ok"
    note: str = ""
    content: bytes | None = None
    executable: bool = False
    error: bool = False
    change: bool = False


@dataclass
class SyncPlan:
    """Everything ``check`` reports and ``update`` applies.

    Attributes:
        head: The template's HEAD.
        pin: The commit the child is pinned to.
        behind: Commits from pin to HEAD; ``None`` if the pin is not an ancestor.
        notes: Informational lines for the report.
        results: One per file the child tracks.
        submodules: One line per template submodule.
    """

    head: str
    pin: str
    behind: int | None
    notes: list[str]
    results: list[FileResult]
    submodules: list[str]

    @property
    def errors(self) -> list[FileResult]:
        """The results that count as errors."""
        return [r for r in self.results if r.error]

    @property
    def changes(self) -> list[FileResult]:
        """The results ``update`` would write or delete."""
        return [r for r in self.results if r.change]


def merge_file(
    mine: bytes, base: bytes, theirs: bytes, labels: tuple[str, str, str]
) -> tuple[bytes, int]:
    """3-way merge with ``git merge-file --diff3``.

    Args:
        mine: The child's version.
        base: The template's version at the child's pin.
        theirs: The template's version now.
        labels: Conflict-marker labels for the three, in that order.

    Returns:
        The merged bytes and the number of conflicts.

    Raises:
        ConfigError: If git merge-file itself fails.
    """
    with tempfile.TemporaryDirectory(prefix="template_sync-") as d:
        paths = []
        for name, data in (("mine", mine), ("base", base), ("theirs", theirs)):
            p = Path(d) / name
            p.write_bytes(data)
            paths.append(str(p))
        label_args = [arg for label in labels for arg in ("-L", label)]
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [git_exe(), "merge-file", "-p", "--diff3", *label_args, *paths],
            capture_output=True,
            check=False,
        )
    if proc.returncode < 0 or proc.returncode > 127:
        detail = proc.stderr.decode(errors="replace").strip()
        raise ConfigError(f"git merge-file failed: {detail}")
    return proc.stdout, proc.returncode


def decide(
    r: FileResult,
    base: bytes | None,
    theirs: bytes | None,
    mine: bytes | None,
    labels: tuple[str, str, str],
) -> FileResult:
    """Fill in status and content for one file from its three normalised versions.

    Args:
        r: The file's result, with ``strategy`` set; filled in place.
        base: The template's version at the child's pin, or ``None`` if absent.
        theirs: The template's version now, or ``None`` if absent.
        mine: The child's version, or ``None`` if absent.
        labels: Conflict-marker labels for mine, base and theirs.

    Returns:
        ``r``.
    """
    if r.strategy == "seed":
        if theirs is not None and mine is None and base is None:
            r.status, r.content = "seed-available", theirs
            r.note = "added to the template since the pin; install with --seed"
        return r

    unresolved = mine is not None and not is_binary(mine) and _CONFLICT_RE.search(mine)
    if r.strategy == "merge" and unresolved:
        r.status, r.error = "markers", True
        r.note = "unresolved conflict markers from an earlier update"
        return r

    if theirs is None:
        return _decide_removed(r, base, mine)

    if mine is None:
        if base is None:
            r.status, r.change, r.content = "new", True, theirs
        elif r.strategy == "managed":
            r.status, r.error, r.content = "drift", True, theirs
            r.note = "missing; update restores it"
        else:
            # The pin does not show whether the project ever got the file: a
            # feature may have been off then. So a deletion needs an override.
            r.status, r.change, r.content = "restore", True, theirs
            r.note = 'missing; update restores it ("ignore" in [overrides] keeps it deleted)'
        return r

    if mine == theirs:
        return r

    if r.strategy == "managed":
        r.content = theirs
        if base is not None and mine == base:
            r.status, r.change = "update", True
        else:
            r.status, r.error = "drift", True
            r.note = "edited locally; update overwrites it"
            if base is not None and theirs != base:
                r.note += " (also changed in the template)"
        return r

    return _decide_merge(r, base, theirs, mine, labels)


def _decide_removed(r: FileResult, base: bytes | None, mine: bytes | None) -> FileResult:
    """Decide a file that is gone from the template since the pin."""
    if mine is None:
        return r
    if mine == base:
        r.status, r.change, r.note = "delete", True, "removed from the template"
    elif r.strategy == "managed":
        r.status, r.error = "drift", True
        r.note = "removed from the template, but edited locally; delete it or override"
    else:
        r.status = "removed-upstream"
        r.note = "removed from the template; kept because it was edited locally"
    return r


def _decide_merge(
    r: FileResult,
    base: bytes | None,
    theirs: bytes,
    mine: bytes,
    labels: tuple[str, str, str],
) -> FileResult:
    """Decide a ``merge`` file present on both sides and different."""
    if base is None:
        r.status = "local"
        r.note = (
            "added to the template since the pin, and differs from your copy (no base to merge)"
        )
        return r
    if mine == base:
        r.status, r.change, r.content = "update", True, theirs
        return r
    if theirs == base:
        r.status, r.note = "local", "edited locally"
        return r
    if is_binary(mine) or is_binary(base) or is_binary(theirs):
        r.status, r.error, r.note = "conflict", True, "binary; changed on both sides, cannot merge"
        return r
    merged, conflicts = merge_file(mine, base, theirs, labels)
    if conflicts:
        r.status, r.error, r.change, r.content = "conflict", True, True, merged
        r.note = f"{conflicts} conflict(s); update writes the file with markers"
    elif merged == mine:
        r.note = "already contains the template's changes"
    else:
        r.status, r.change, r.content = "merged", True, merged
        r.note = "changed on both sides; merges cleanly"
    return r


def child_file_set(
    manifest: Manifest,
    pin_manifest: Manifest,
    cfg: ChildConfig,
    head_paths: dict[str, Classified],
    pin_paths: Iterable[str],
    enabled: frozenset[str],
) -> list[tuple[str, str, str, str | None]]:
    """List ``(template path, child path, strategy, pin path)`` for every file the child tracks.

    The pin path is where the file was in the template at the pin, the base of a
    3-way merge, or ``None`` for a file added since. A file that was in the
    template at the pin but did not ship to the child then also has ``None``: a
    managed one is then new and not drift, a seed one is offered, and the
    child's own copy is not merged against text it never had.
    It did not ship if the manifest at the pin excluded it or gave it to a feature
    the child has off. A feature retired since has no recorded choice: the file
    shipped if the child has it. Paths that exist only at the
    pin (removed from the template since) are classified with the manifest as it
    was at the pin -- the rules the child received them under; unclassifiable
    ones are skipped.

    A file the template moved, so that a path added since lands on the child path
    a removed one did, is one file and not a removal plus an addition: its pin
    path is the old path. Moving a file into ``child/`` changes its template path
    and not its child path.

    Args:
        manifest: The template's manifest now.
        pin_manifest: The manifest at the child's pin.
        cfg: The child's config.
        head_paths: The template's tracked files now, classified.
        pin_paths: The template's tracked files at the pin.
        enabled: The child's effective features.

    Returns:
        One entry per file, sorted by template path.

    Raises:
        ConfigError: If two template files land on one child path.
    """
    replacements = manifest.replacements(cfg.values)
    at_pin = set(pin_paths)

    def entry(path: str, cl: Classified | None) -> tuple[str, str, str] | None:
        if cl is None or cl.kind == "exclude" or (cl.feature and cl.feature not in enabled):
            return None
        child_path = map_path(path, manifest, replacements)
        return path, child_path, cfg.overrides.get(path, cfg.overrides.get(child_path, cl.kind))

    def shipped_at_pin(path: str, child_path: str) -> bool:
        """Whether ``path``, in the template at the pin, shipped to the child then.

        A path the manifest at the pin cannot classify counts as shipped.
        """
        try:
            cl = classify_one(pin_manifest, path)
        except ConfigError:
            return True
        if cl is None:
            return True
        if cl.kind == "exclude":
            return False
        if cl.feature is None or cl.feature in enabled:
            return True
        if cl.feature in manifest.features:
            return False
        return (cfg.root / child_path).is_file()

    current = [e for p, cl in head_paths.items() if (e := entry(p, cl))]
    removed = [
        e
        for p in sorted(at_pin - head_paths.keys())
        if (e := entry(p, classify_one(pin_manifest, p)))
    ]
    added = {child_path for path, child_path, _s in current if path not in at_pin}
    moved_from: dict[str, str] = {}
    result: list[tuple[str, str, str, str | None]] = []
    for path, child_path, strategy in removed:
        if child_path in added and child_path not in moved_from:
            moved_from[child_path] = path
        else:
            result.append((path, child_path, strategy, path))
    for path, child_path, strategy in current:
        if path in at_pin:
            pin_path = path if shipped_at_pin(path, child_path) else None
        else:
            pin_path = moved_from.get(child_path)
        result.append((path, child_path, strategy, pin_path))
    result.sort(key=lambda e: e[0])
    clashes = path_clashes((path, child_path) for path, child_path, _s, _p in result)
    if clashes:
        raise ConfigError("\n".join(clashes))
    return result


def _read_pin_manifest(manifest: Manifest, pin: str, notes: list[str]) -> Manifest:
    """Parse the manifest as it was at ``pin``, falling back to the current one."""
    try:
        text = show_at(manifest.root, pin, MANIFEST_NAME).decode("utf-8")
        return parse_manifest(text, manifest.root, where=f"{pin[:7]}:{MANIFEST_NAME}")
    except (ConfigError, UnicodeDecodeError):
        notes.append(
            f"no readable {MANIFEST_NAME} at the pin {pin[:7]}; files removed from the template "
            "since then are classified with the current rules"
        )
        return manifest


def build_plan(manifest: Manifest, cfg: ChildConfig, *, include_seed: bool) -> SyncPlan:
    """Compare a child with the template and work out what ``update`` would do.

    Args:
        manifest: The template's manifest.
        cfg: The child's config.
        include_seed: Count seed files added since the pin as changes (``update --seed``).

    Returns:
        The plan.

    Raises:
        ConfigError: If the pin is not in the template, or a file can't be classified.
    """
    root = manifest.root
    head = head_commit(root)
    if not commit_exists(root, cfg.commit):
        raise ConfigError(
            f"{cfg.config}: pinned template commit {cfg.commit} is not in {root} "
            "(shallow clone, rewritten history, or the wrong template?)"
        )
    pin = git_out(root, "rev-parse", f"{cfg.commit}^{{commit}}")
    behind = None
    if is_ancestor(root, pin, head):
        behind = int(git_out(root, "rev-list", "--count", f"{pin}..{head}"))

    enabled, notes = effective_features(manifest, cfg.features)
    replacements = manifest.replacements(cfg.values)
    for rel in CHILD_CONFIG_PATHS:
        if rel != cfg.config and (cfg.root / rel).is_file():
            notes.append(f"{rel} is not read: {cfg.config} takes precedence")
    for name, f in manifest.features.items():
        if name not in cfg.features:
            notes.append(
                f"[features] {name} is unset, so its default ({'on' if f.default else 'off'}) "
                "applies; update records a choice"
            )
    tracked = tracked_files(root)
    executable = {t.path for t in tracked if t.executable}
    head_paths = classify(manifest, [t.path for t in tracked if not t.gitlink])
    at_pin = {p for p, gl in tracked_at(root, pin).items() if not gl}
    pin_manifest = _read_pin_manifest(manifest, pin, notes)
    # The pin's text holds the pin's literals (say, last year's Python version), so
    # it is rendered with the pin's tokens; falls back if those need other values.
    # Each file takes only the tokens that apply in it, as the manifest those
    # replacements came from limits them.
    try:
        pin_replacements = pin_manifest.replacements(cfg.values)
        pin_scope = pin_manifest
    except (ConfigError, KeyError):
        pin_replacements, pin_scope = replacements, manifest
    known = set(head_paths) | at_pin
    known_child = {map_path(k, manifest, replacements) for k in known}
    notes += [
        f"[overrides] {p!r} matches no template file"
        for p in cfg.overrides
        if p not in known and p not in known_child
    ]

    labels = ("yours", f"template@{pin[:7]}", f"template@{head[:7]}")
    results = []
    for path, child_path, strategy, pin_path in child_file_set(
        manifest, pin_manifest, cfg, head_paths, at_pin, enabled
    ):
        r = FileResult(path, child_path, strategy)
        results.append(r)
        if strategy == "ignore":
            r.status, r.note = "ignored", "by [overrides]"
            continue
        theirs = base = mine = None
        if path in head_paths:
            theirs = normalise(
                (root / path).read_bytes(),
                manifest.replacements_in(replacements, path),
                enabled,
                cfg.values,
                where=path,
            )
            r.executable = path in executable
        if pin_path is not None:
            base = normalise(
                show_at(root, pin, pin_path),
                pin_scope.replacements_in(pin_replacements, pin_path),
                enabled,
                cfg.values,
                where=f"{pin[:7]}:{pin_path}",
            )
        dst = cfg.root / child_path
        if dst.is_file():
            mine = dst.read_bytes()
            if not is_binary(mine):
                mine = mine.replace(b"\r\n", b"\n")
        decide(r, base, theirs, mine, labels)
        if r.status == "seed-available":
            r.change = include_seed

    return SyncPlan(head, pin, behind, notes, results, _submodule_report(root, cfg.root, tracked))


def _submodule_report(root: Path, child_root: Path, tracked: list[Tracked]) -> list[str]:
    """Describe each template submodule's state in the child, one line each."""
    lines = []
    child_is_repo = is_git_repo(child_root)
    urls = {spath: url for _name, spath, url in submodule_entries(root)}
    for t in tracked:
        if not t.gitlink:
            continue
        tsha = gitlink_sha(root, "HEAD", t.path) or "?"
        csha = staged_gitlink_sha(child_root, t.path) if child_is_repo else None
        if csha is None:
            url = urls.get(t.path, "<url>")
            lines.append(f"submodule {t.path}: not in the child (git submodule add {url} {t.path})")
        elif csha != tsha:
            lines.append(
                f"submodule {t.path}: template at {tsha[:7]}, child at {csha[:7]} "
                "-- bump deliberately"
            )
        else:
            lines.append(f"submodule {t.path}: in sync at {tsha[:7]}")
    return lines


_EXEC_BITS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH


def write_result(child_root: Path, r: FileResult) -> None:
    """Write ``r.content`` to the child, with the executable bit as ``r.executable`` says.

    Raises:
        ConfigError: If ``r`` has no content to write.
    """
    if r.content is None:
        raise ConfigError(f"{r.child_path}: nothing to write")
    dst = child_root / r.child_path
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(r.content)
    mode = dst.stat().st_mode
    want = mode | _EXEC_BITS if r.executable else mode & ~_EXEC_BITS
    if want != mode:
        os.chmod(dst, want)


def print_plan(plan: SyncPlan, *, show_all: bool) -> None:
    """Print a plan: where the pin stands, notes, then one line per file that isn't ``ok``."""
    if plan.pin == plan.head:
        where = f"template @ {plan.head[:7]} (child pin is current)"
    elif plan.behind is None:
        where = (
            f"template @ {plan.head[:7]}; child pinned at {plan.pin[:7]}, "
            "which is not an ancestor of HEAD"
        )
    else:
        where = (
            f"template @ {plan.head[:7]}; child pinned at {plan.pin[:7]}, "
            f"{plan.behind} commit(s) behind"
        )
    print(where)
    for n in plan.notes:
        print(f"  note: {n}")
    for r in plan.results:
        if r.status == "ok" and not show_all:
            continue
        loc = r.path if r.path == r.child_path else f"{r.path} -> {r.child_path}"
        print(f"  {r.status:<15} {loc}" + (f"  -- {r.note}" if r.note else ""))
    for s in plan.submodules:
        if show_all or "in sync" not in s:
            print(f"  {s}")
    ok = sum(1 for r in plan.results if r.status == "ok")
    hidden = " (--all lists them)" if ok and not show_all else ""
    print(
        f"{ok} up to date{hidden}; {len(plan.changes)} pending change(s); "
        f"{len(plan.errors)} error(s)"
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def default_template_root() -> Path:
    """Return the template checkout holding this script."""
    return Path(__file__).resolve().parent.parent


def resolve_child(arg: str, manifest: Manifest) -> Path:
    """Resolve the child argument to a directory that is not the template.

    Raises:
        ConfigError: If it is not a directory, or is the template itself.
    """
    root = Path(arg).resolve()
    if not root.is_dir():
        raise ConfigError(f"{root}: not a directory")
    if root == manifest.root.resolve():
        raise ConfigError(f"{root} is the template itself, not a child (use `validate` here)")
    return root


def require_clean_template(root: Path, *, force: bool, warn_only: bool = False) -> None:
    """Refuse (or warn about) uncommitted changes to the template's tracked files.

    The pin records HEAD, so what is copied must be what HEAD holds.

    Args:
        root: The template checkout.
        force: Proceed anyway.
        warn_only: Print a warning instead of raising.

    Raises:
        ConfigError: If the template is dirty and neither ``force`` nor ``warn_only``.
    """
    dirty = dirty_tracked(root)
    if not dirty:
        return
    msg = (
        f"template has uncommitted changes to tracked files ({', '.join(dirty[:5])}"
        f"{', ...' if len(dirty) > 5 else ''}); the pin records HEAD, so what is copied must be "
        "what HEAD contains"
    )
    if warn_only:
        print(f"warning: {msg}", file=sys.stderr)
    elif not force:
        raise ConfigError(msg + " -- commit them, or pass --force")


def _validate_tags(manifest: Manifest, path: str, tags: set[Condition]) -> list[str]:
    """Check one file's marker tags against the manifest."""
    errors = []
    for tag in sorted(tags, key=str):
        if tag.attr != FEATURE_ATTR:
            if tag.attr not in manifest.value_keys:
                errors.append(
                    f"{path}: <template-only {tag}> names an undeclared value key: {tag.attr}"
                )
            if manifest.format < 5:
                errors.append(f'{path}: value markers (key="value") need manifest_format = 5')
            if manifest.format < 8 and any(t.startswith("!") for t in tag.terms):
                errors.append(
                    f'{path}: negated value markers (key="!value") need manifest_format = 8'
                )
            continue
        terms = tag.terms
        errors += [
            f"{path}: <template-only {tag}> names an undeclared feature: {name}"
            for name in sorted({t.lstrip("!") for t in terms} - set(manifest.features))
        ]
        if manifest.format < 2 and any(t.startswith("!") for t in terms):
            errors.append(f'{path}: negated markers (feature="!name") need manifest_format = 2')
        if manifest.format < 3 and len(terms) > 1:
            errors.append(f'{path}: any-of markers (feature="a|b") need manifest_format = 3')
    return errors


def _validate_tokens(manifest: Manifest, shipped: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Check that every token literal is its key's transform and appears somewhere.

    A token limited to some files counts only an appearance in their text.

    Args:
        manifest: The template's manifest.
        shipped: Template path -> text, for every shipped text file.

    Returns:
        (errors, warnings).
    """
    errors: list[str] = []
    warnings: list[str] = []
    try:
        replacements = manifest.replacements(manifest.placeholder_values())
    except ConfigError as e:
        return [f"[tokens]: {e}"], warnings
    for literal, token in manifest.tokens.items():
        if replacements[literal] != literal:
            errors.append(
                f"[tokens] {literal!r}: rendering the template's own {token.key} value gives "
                f"{replacements[literal]!r}, so a template-only substitution would change it; "
                "make the key's literals renderings of one value"
            )
        missing = sorted(set(manifest.aliases_of(token.key)) - set(token.aliases))
        if missing:
            errors.append(
                f"[tokens] {literal!r}: no aliases {', '.join(missing)}, which other "
                f"{token.key} tokens declare; a value naming one would be rendered as-is here"
            )
        if token.files:
            found = any(literal in t for p, t in shipped.items() if token.applies_in(p))
        else:
            found = any(literal in t or literal in p for p, t in shipped.items())
        if not found:
            warnings.append(f"[tokens] {literal!r} appears in no shipped file or path")
    return errors, warnings


def _validate_limited_tokens(
    manifest: Manifest, shipped: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    """Check that a limited token's literal appears outside its files only in known text.

    A token with ``files`` is replaced only in those files. Elsewhere, a bare
    occurrence of its literal is text no token claims: the value written where
    the token does not reach, or other text that holds the literal, such as a
    dependency's version floor. Each occurrence must be part of another token's
    literal or of one of the token's ``exempt`` texts. Matching is longest first,
    as in :func:`substitute`. An exempt text must itself reach projects as
    written (:func:`_rewritten_exempt_texts`). Only lines that reach a project
    count (:func:`shippable_lines`).

    Args:
        manifest: The template's manifest.
        shipped: Template path -> text, for every shipped text file.

    Returns:
        (errors, warnings). An error names each bare occurrence, and each exempt
        text a token would rewrite, by file and line. A warning names each
        exempt text and each ``files`` glob that matches nothing shipped.
    """
    errors: list[str] = []
    warnings: list[str] = []
    for literal, token in manifest.tokens.items():
        if not token.files:
            continue
        used: set[str] = set()
        for path, text in shipped.items():
            lines = shippable_lines(text)
            rewritten, found = _rewritten_exempt_texts(manifest, token, path, lines)
            errors += rewritten
            used |= found
            if token.applies_in(path):
                continue
            others = {
                other
                for other, t in manifest.tokens.items()
                if other != literal and t.applies_in(path)
            }
            alternatives = sorted({literal, *token.exempt, *others}, key=len, reverse=True)
            pattern = re.compile("|".join(re.escape(a) for a in alternatives))
            for n, line in lines:
                errors += [
                    f"{path}:{n}: {literal!r} is replaced only in "
                    f"{', '.join(token.files)}; if this is the {token.key} value, "
                    "write it in a form another token covers, else add the text "
                    "around it to the token's exempt list"
                    for match in pattern.finditer(line)
                    if match[0] == literal
                ]
        warnings += [
            f"[tokens] {literal!r}: exempt text {text!r} appears in no shipped file"
            for text in token.exempt
            if text not in used
        ]
        warnings += [
            f"[tokens] {literal!r}: files pattern {glob!r} matches no shipped file"
            for glob in token.files
            if not any(glob_to_regex(glob).match(path) for path in shipped)
        ]
    return errors, warnings


def _rewritten_exempt_texts(
    manifest: Manifest, token: Token, path: str, lines: list[tuple[int, str]]
) -> tuple[list[str], set[str]]:
    """Find the exempt texts of ``token`` that substitution would still change in one file.

    An exempt text must reach projects as written. A token that applies in the
    file and matches inside or across it would rewrite it: a shorter token, such
    as ``>=3.15`` inside ``"idna>=3.15"``, or the limited token itself in one of
    its own files.

    Args:
        manifest: The template's manifest.
        token: A token with ``exempt`` texts.
        path: The file's template path.
        lines: The file's lines that reach a project (:func:`shippable_lines`).

    Returns:
        An error for each exempt text a token would rewrite, and the exempt texts
        found in the file.
    """
    errors: list[str] = []
    found: set[str] = set()
    applying = sorted(
        (lit for lit, t in manifest.tokens.items() if t.applies_in(path)), key=len, reverse=True
    )
    pattern = re.compile("|".join(re.escape(lit) for lit in applying)) if applying else None
    for n, line in lines:
        hits = list(pattern.finditer(line)) if pattern else []
        for text in token.exempt:
            start = line.find(text)
            while start != -1:
                found.add(text)
                end = start + len(text)
                hit = next((m[0] for m in hits if m.start() < end and m.end() > start), None)
                if hit is not None:
                    errors.append(
                        f"{path}:{n}: exempt text {text!r} would be rewritten by the token "
                        f"{hit!r}; an exempt text must reach projects as written"
                    )
                start = line.find(text, start + 1)
    return errors, found


def cmd_validate(_args: argparse.Namespace, root: Path) -> int:
    """Check the manifest classifies every tracked file, markers balance, and so on.

    Returns:
        :data:`EXIT_OK`.

    Raises:
        ConfigError: Listing every problem found.
    """
    manifest = load_manifest(root)
    tracked = tracked_files(root)
    classified = classify(manifest, [t.path for t in tracked if not t.gitlink])
    errors: list[str] = []
    warnings: list[str] = []

    used = {cl.rule for cl in classified.values()}
    warnings += [
        f"{rule.where} matches no tracked file" for rule in manifest.rules if rule not in used
    ]

    texts: dict[str, str] = {}
    for path, cl in sorted(classified.items()):
        if cl.kind == "exclude":
            continue
        data = (root / path).read_bytes()
        if is_binary(data):
            if cl.kind == "merge":
                errors.append(f"{path}: binary files cannot be `merge` (use managed or seed)")
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"{path}: not UTF-8")
            continue
        texts[path] = text
        try:
            _, tags = apply_markers(text, None, None, where=path)
        except ConfigError as e:
            errors.append(str(e))
            continue
        errors += _validate_tags(manifest, path, tags)
        markers = [marker for line in text.split("\n") if (marker := marker_on(line))]
        if manifest.format < 8 and any(len(conditions) > 1 for _, conditions in markers):
            errors.append(f"{path}: markers with two conditions need manifest_format = 8")

    shipped = [path for path, cl in classified.items() if cl.kind != "exclude"]
    identity = {literal: literal for literal in manifest.tokens}
    errors += path_clashes((path, map_path(path, manifest, identity)) for path in shipped)
    warnings += [
        f"[paths] {prefix!r} matches no shipped file"
        for prefix in manifest.paths
        if not any(path.startswith(prefix) for path in shipped)
    ]
    for check in (_validate_tokens, _validate_limited_tokens):
        token_errors, token_warnings = check(manifest, texts)
        errors += token_errors
        warnings += token_warnings

    if errors:
        raise ConfigError("\n".join(errors))
    counts = {k: sum(1 for cl in classified.values() if cl.kind == k) for k in RULE_KINDS}
    gitlinks = [t.path for t in tracked if t.gitlink]
    print(
        f"{MANIFEST_NAME}: ok -- {len(classified)} tracked files classified: "
        + ", ".join(f"{v} {k}" for k, v in counts.items())
    )
    if gitlinks:
        print(f"  submodules (managed via .gitmodules): {', '.join(gitlinks)}")
    if manifest.features:
        print(
            "  features: "
            + ", ".join(
                f"{n} (default {'on' if f.default else 'off'})"
                for n, f in manifest.features.items()
            )
        )
    for w in warnings:
        print(f"  warning: {w}")
    return EXIT_OK


def cmd_check(args: argparse.Namespace, root: Path) -> int:
    """Report a child's drift and pending updates; write nothing.

    Returns:
        :data:`EXIT_DRIFT` on errors (or pending updates with ``--strict``), else :data:`EXIT_OK`.
    """
    manifest = load_manifest(root)
    child_root = resolve_child(args.child, manifest)
    cfg = load_child_config(child_root, manifest)
    require_clean_template(root, force=False, warn_only=True)
    origin = origin_url(root)
    if cfg.url and origin and cfg.url != origin:
        print(
            f"warning: child was created from {cfg.url}, this template's origin is {origin}",
            file=sys.stderr,
        )
    plan = build_plan(manifest, cfg, include_seed=False)
    print_plan(plan, show_all=args.all)
    if plan.errors:
        return EXIT_DRIFT
    pending = plan.changes or any(r.status == "seed-available" for r in plan.results)
    return EXIT_DRIFT if args.strict and pending else EXIT_OK


def cmd_update(args: argparse.Namespace, root: Path) -> int:
    """Apply the template's changes to a child and move its pin to the template's HEAD.

    Returns:
        :data:`EXIT_DRIFT` if conflicts were written, else :data:`EXIT_OK`.

    Raises:
        ConfigError: If either repo is dirty (without ``--force``), the child is not
            a git repository, or it still has conflict markers from an earlier update.
    """
    manifest = load_manifest(root)
    child_root = resolve_child(args.child, manifest)
    cfg = load_child_config(child_root, manifest)
    require_clean_template(root, force=args.force)
    if not is_git_repo(child_root):
        raise ConfigError(
            f"{child_root}: not a git repository; update needs one so the result is reviewable"
        )
    dirty = dirty_tracked(child_root)
    if dirty and not args.force:
        raise ConfigError(
            f"child has uncommitted changes ({', '.join(dirty[:5])}"
            f"{', ...' if len(dirty) > 5 else ''}); commit or stash them so the update is one "
            "reviewable diff, or pass --force"
        )
    drop_retired_features(cfg)
    cfg = record_new_features(manifest, cfg, yes=args.yes)
    plan = build_plan(manifest, cfg, include_seed=args.seed)
    markers = [r.child_path for r in plan.results if r.status == "markers"]
    if markers:
        raise ConfigError(
            "resolve the conflict markers left by the previous update first: " + ", ".join(markers)
        )

    applied = 0
    for r in plan.results:
        if r.status == "delete":
            (child_root / r.child_path).unlink()
            applied += 1
        elif r.content is not None and (r.change or r.status == "drift"):
            write_result(child_root, r)
            applied += 1
    if plan.head != plan.pin:
        bump_pin(child_root / cfg.config, plan.head)
    print_plan(plan, show_all=args.all)
    conflicts = [r for r in plan.results if r.status == "conflict"]
    pin_note = f"; pin {plan.pin[:7]} -> {plan.head[:7]}" if plan.head != plan.pin else ""
    print(f"applied {applied} change(s){pin_note}")
    enabled = effective_features(manifest, cfg.features)[0]
    if conflicts:
        print(
            "resolve the conflict markers, then commit:", ", ".join(r.child_path for r in conflicts)
        )
        lines = after_sync_lines(child_root, manifest, enabled)
        if lines:
            print("resolve the conflict markers, commit, then run:")
            for line in lines:
                print(f"  {line}")
        return EXIT_DRIFT
    run_after_sync(child_root, manifest, enabled)
    return EXIT_OK


def parse_assignments(items: list[str], allowed: Iterable[str], flag: str) -> dict[str, str]:
    """Parse repeated ``KEY=VALUE`` options.

    Raises:
        ConfigError: If an item has no ``=`` or an unknown key.
    """
    allowed = list(allowed)
    result = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or key not in allowed:
            raise ConfigError(
                f"{flag} {item!r}: expected KEY=VALUE with KEY one of "
                f"{', '.join(allowed) or '(none)'}"
            )
        result[key] = value
    return result


def _remote_values(
    given: dict[str, str], target: Path, remote: Remote | None
) -> tuple[dict[str, str], bool]:
    """Settle ``github_host`` and ``repo``, and ``repo_owner`` if the remote or ``--set`` has it.

    Args:
        given: Values from ``--set``, which win over the remote's parts.
        target: The directory being created.
        remote: The project's remote, or ``None``.

    Returns:
        The values, and whether the project has a GitHub host.

    Raises:
        ConfigError: If the host is not accepted, or ``--set`` names a repo without a host or
            gives an empty name.
    """
    host = accepted_host(
        given.get("github_host", remote.host if remote else NO_HOST), "--set github_host:"
    )
    repo_keys = [key for key in ("repo", "repo_owner") if key in given]
    if host == NO_HOST and repo_keys:
        raise ConfigError(
            f"--set {repo_keys[0]} needs a GitHub host: "
            "pass --remote-url, or --set github_host=HOST"
        )
    for key in repo_keys:
        if not given[key].strip():
            raise ConfigError(f"--set {key}=: {key} needs a non-empty value")
    values = {"github_host": host, "repo": remote.repo if remote else target.name}
    if host == NO_HOST:
        values["repo_owner"] = ""
    elif remote:
        values["repo_owner"] = remote.owner
    return values | {key: given[key] for key in repo_keys}, host != NO_HOST


def resolve_values(
    manifest: Manifest,
    given: dict[str, str],
    target: Path,
    *,
    yes: bool,
    remote: Remote | None = None,
    ask: set[str] | None = None,
) -> dict[str, str]:
    """Settle token values for a new project: ``--set``, else a prompt, else the default.

    ``github_host``, ``repo`` and ``repo_owner`` are never prompted for: they come from
    ``remote``. Without one the host is :data:`NO_HOST`, and ``github_user`` is neither asked
    for nor required. A host with no known owner takes ``github_user`` as the ``repo_owner``.

    The default for ``project`` is the target directory's name; for any other key it is
    the template's own literal, so an unset placeholder stays a visible
    placeholder rather than being guessed. Only the keys in ``ask``
    are prompted for; the rest take their defaults. A ``required`` key has no
    default: it is prompted for until answered, whether in ``ask`` or not, and
    without a terminal (or with ``-y``) it must come from ``--set``.

    Args:
        manifest: The template's manifest.
        given: Values from ``--set``.
        target: The directory being created.
        yes: Never prompt.
        remote: The project's remote, or ``None``.
        ask: The keys to prompt for, or ``None`` for every key.

    Returns:
        One value per :attr:`Manifest.value_keys`.

    Raises:
        ConfigError: If a required value is missing or empty, the GitHub host is not an
            accepted one, or a value gives an invalid name under one of its transforms.
    """
    defaults = manifest.placeholder_values()
    if "project" in defaults:
        defaults["project"] = target.name
    required = manifest.required_keys
    values: dict[str, str] = {}
    if "github_host" in defaults:
        values, has_host = _remote_values(given, target, remote)
        if not has_host:
            required.discard("github_user")
            values["github_user"] = given.get("github_user", "")
    interactive = not yes and sys.stdin.isatty()
    for key in manifest.value_keys:
        if key in values or key == "repo_owner":
            continue
        if key in given:
            values[key] = given[key]
        elif key in required and interactive:
            values[key] = ""
            while not values[key]:
                values[key] = input(f"{key} (required): ").strip()
        elif key in required:
            raise ConfigError(f"{key} has no default: pass --set {key}=VALUE")
        elif interactive and (ask is None or key in ask):
            aliases = [a for a in manifest.aliases_of(key) if a != defaults[key]]
            hint = f" (or {', '.join(aliases)})" if aliases else ""
            values[key] = input(f"{key}{hint} [{defaults[key]}]: ").strip() or defaults[key]
        else:
            values[key] = defaults[key]
        if key in required and not values[key].strip():
            raise ConfigError(f"--set {key}=: {key} needs a non-empty value")
    values.setdefault("repo_owner", given.get("repo_owner") or values.get("github_user", ""))
    values = {key: values[key] for key in manifest.value_keys}
    manifest.replacements(values)  # fail before anything is written
    return values


def requirements_first(features: dict[str, Feature]) -> list[str]:
    """Return the feature names in declaration order, each moved after those it requires.

    ``requires`` has no cycles (:func:`parse_manifest` rejects them), so this ends.
    """
    order: list[str] = []

    def visit(name: str) -> None:
        if name not in order:
            for requirement in features[name].requires:
                visit(requirement)
            order.append(name)

    for name in features:
        visit(name)
    return order


def ask_option(
    manifest: Manifest, name: str, chosen: dict[str, bool], *, allow_none: bool
) -> str | None:
    """Ask which of feature ``name``'s options to take, from a numbered list.

    Lists the options not already chosen off, each by its name less a
    ``<name>_`` prefix, and then ``none`` if allowed. Takes a number, a listed
    name or an option's full name, and asks again on anything else.

    Args:
        manifest: The template's manifest.
        name: A feature with ``options``.
        chosen: Choices so far.
        allow_none: Offer ``none``, for no option and ``name`` off.

    Returns:
        The option taken, or ``None`` for none (or if nothing could be offered).
    """
    f = manifest.features[name]
    entries: list[tuple[str, str | None, str]] = [
        (o.removeprefix(f"{name}_") or o, o, manifest.features[o].description)
        for o in f.options
        if chosen.get(o) is not False
    ]
    if allow_none:
        entries.append(("none", None, ""))
    if not entries:
        return None
    lookup: dict[str, tuple[str, str | None, str]] = {}
    for n, entry in enumerate(entries, 1):
        label, option, _ = entry
        lookup |= {str(n): entry, label.lower(): entry}
        if option:
            lookup[option.lower()] = entry
    default = entries[0] if f.default or not allow_none else entries[-1]
    width = max(len(label) for label, _, _ in entries)
    print(f"{name}{f' ({f.description})' if f.description else ''}:")
    for n, (label, _, description) in enumerate(entries, 1):
        print(f"  {n}. {label:<{width}}  {description}".rstrip())
    while True:
        reply = input(f"{name} [{default[0]}]: ").strip().lower()
        answer = default if not reply else lookup.get(reply)
        if answer is not None:
            return answer[1]


def resolve_features(
    manifest: Manifest, given: dict[str, bool], *, yes: bool, intro: str | None = None
) -> dict[str, bool]:
    """Settle feature choices: those given, else asked for, else (by omission) the default.

    Features are asked about in declaration order, except that each comes after
    the features it requires. A feature that conflicts with one already chosen
    on, or requires one chosen off, is not asked about; it is recorded as off.
    A feature with ``options`` is asked about once, as a choice of one of them
    or none (:func:`ask_option`); its options are not asked about one by one.

    Args:
        manifest: The template's manifest.
        given: Choices already made.
        yes: Never prompt.
        intro: A line printed before the first prompt.

    Returns:
        ``given`` plus every answer (and the ``False`` implied by a conflict or
        a declined requirement).
    """
    chosen = dict(given)
    pending = [name for name in requirements_first(manifest.features) if name not in chosen]
    if yes or not pending or not sys.stdin.isatty():
        return chosen
    if intro:
        print(intro)
    answers = {"y": True, "yes": True, "n": False, "no": False}
    for name in pending:
        f = manifest.features[name]
        if name in chosen:  # an option, taken when its feature was asked about
            continue
        # Requirements come first, so each is given or already settled.
        if any(chosen.get(c) for c in f.conflicts) or not all(chosen[r] for r in f.requires):
            chosen[name] = False
            continue
        owner = manifest.option_of(name)
        if owner is not None:
            # Its feature was given as on, with none of its options: ask for one.
            picked = ask_option(manifest, owner, chosen, allow_none=False)
            chosen[name] = picked == name
            if picked:
                chosen[picked] = True
            continue
        if f.options:
            picked = next((o for o in f.options if chosen.get(o)), None)
            if picked is None:
                picked = ask_option(manifest, name, chosen, allow_none=True)
            chosen[name] = picked is not None
            if picked:
                chosen[picked] = True
            continue
        prompt = (
            f"{name}{f' ({f.description})' if f.description else ''} "
            f"[{'Y/n' if f.default else 'y/N'}]: "
        )
        answer = None
        while answer is None:
            reply = input(prompt).strip().lower()
            answer = f.default if not reply else answers.get(reply)
        chosen[name] = answer
    return chosen


def is_empty_repo(target: Path) -> bool:
    """Whether ``target`` holds only a ``.git`` with no commits and nothing staged.

    That is what cloning a freshly created, empty GitHub repository leaves.
    """
    if [p.name for p in target.iterdir()] != [".git"]:
        return False
    if git(target, "rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode == 0:
        return False
    return not git_out(target, "ls-files")


def _parse_feature_flags(items: list[str], manifest: Manifest) -> dict[str, bool]:
    """Parse ``--feature NAME=true|false`` options."""
    chosen = {}
    for k, v in parse_assignments(items, manifest.features, "--feature").items():
        if v.lower() not in ("true", "false"):
            raise ConfigError(f"--feature {k}={v}: expected true or false")
        chosen[k] = v.lower() == "true"
    return chosen


def _add_submodules(root: Path, target: Path) -> list[str]:
    """``git submodule add`` the template's submodules into ``target`` at their commits."""
    notes = []
    for _name, spath, url in submodule_entries(root):
        sha = gitlink_sha(root, "HEAD", spath)
        git(target, "submodule", "--quiet", "add", url, spath)
        if sha:
            git(target / spath, "fetch", "--quiet", "origin", sha, check=False)
            git(target / spath, "checkout", "--quiet", "--detach", sha)
            git(target, "add", spath)
        notes.append(f"submodule {spath} @ {(sha or '?')[:7]}")
    return notes


def unsubstituted_texts(
    root: Path, manifest: Manifest, paths: Iterable[str], enabled: frozenset[str]
) -> list[str]:
    """Return what a new child gets from ``paths``, before token substitution.

    Args:
        root: The template checkout.
        manifest: The template's manifest.
        paths: The template paths the child gets.
        enabled: The child's effective features.

    Returns:
        One entry per file: its child path, then its text with the child's
        ``<template-only>`` blocks applied. Every value block is kept, because
        the child's values are not known yet. A binary file gives only its path:
        tokens are never substituted inside one.
    """
    texts = []
    for path in paths:
        data = normalise((root / path).read_bytes(), {}, enabled, None, where=path)
        text = "" if is_binary(data) else data.decode("utf-8")
        texts.append(f"{map_path(path, manifest, {})}\n{text}")
    return texts


def marker_keys(root: Path, paths: Iterable[str]) -> set[str]:
    """Return the ``[values]`` keys that value markers in ``paths`` name.

    A child's value for such a key decides which blocks it gets, so ``new``
    asks for the key even when none of its token literals ship.

    Args:
        root: The template checkout.
        paths: The template paths the child gets.

    Returns:
        The keys.

    Raises:
        ConfigError: If a text file is not UTF-8 or its markers are unbalanced.
    """
    keys: set[str] = set()
    for path in paths:
        data = (root / path).read_bytes()
        if not is_binary(data):
            _, tags = apply_markers(template_text(data, where=path), None, None, where=path)
            keys |= {tag.attr for tag in tags if tag.attr != FEATURE_ATTR}
    return keys


def cmd_new(args: argparse.Namespace, root: Path) -> int:
    """Create a project from the template: write every shipped file, git init, stage.

    Features are settled first, so only the values the project's files use are
    asked for. The remote URL comes next. It is optional, gives the project's GitHub
    host, owner and repo name, and is added as ``origin``; nothing contacts it.
    Then the manifest's ``[new].bootstrap`` commands run in the project
    (unless ``--no-bootstrap``) and their results are staged too. Nothing is
    committed: the author identity is the user's.

    Returns:
        :data:`EXIT_OK`, or :data:`EXIT_DRIFT` when a bootstrap step failed (the
        project is written; the steps left are printed).

    Raises:
        ConfigError: If the target is not empty, the template is dirty (without
            ``--force``), or the remote URL, a value or a feature choice is invalid.
    """
    manifest = load_manifest(root)
    target = Path(args.child).resolve()
    if target.exists() and (
        not target.is_dir() or (any(target.iterdir()) and not is_empty_repo(target))
    ):
        raise ConfigError(
            f"{target}: exists and is not an empty directory (or an empty git repository)"
        )
    if target == root.resolve():
        raise ConfigError("target is the template itself")
    require_clean_template(root, force=args.force)
    head = head_commit(root)
    given = parse_assignments(args.set, manifest.value_keys, "--set")
    chosen = resolve_features(manifest, _parse_feature_flags(args.feature, manifest), yes=args.yes)
    enabled, notes = effective_features(manifest, chosen)

    tracked = tracked_files(root)
    executable = {t.path for t in tracked if t.executable}
    classified = classify(manifest, [t.path for t in tracked if not t.gitlink])
    gitlinks = [t.path for t in tracked if t.gitlink]
    add_submodules = bool(gitlinks) and not args.no_submodules
    shipping = [
        path
        for path, cl in sorted(classified.items())
        if cl.kind != "exclude" and not (cl.feature and cl.feature not in enabled)
    ]
    used = manifest.keys_in(unsubstituted_texts(root, manifest, shipping, enabled))
    used |= marker_keys(root, shipping)
    has_host_key = "github_host" in manifest.value_keys
    remote, remote_url = resolve_remote(args.remote_url, target, yes=args.yes or not has_host_key)
    values = resolve_values(manifest, given, target, yes=args.yes, remote=remote, ask=used)
    replacements = manifest.replacements(values)
    shipped = [(path, map_path(path, manifest, replacements)) for path in shipping]
    clashes = path_clashes(shipped)
    if clashes:
        raise ConfigError("\n".join(clashes))
    child_paths = dict(shipped)

    target.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    def write(path: str) -> None:
        r = FileResult(path, child_paths[path], classified[path].kind)
        r.content = normalise(
            (root / path).read_bytes(),
            manifest.replacements_in(replacements, path),
            enabled,
            values,
            where=path,
        )
        r.executable = path in executable
        write_result(target, r)
        written.append(r.child_path)

    for path, _child_path in shipped:
        if path == ".gitmodules" and add_submodules:
            continue  # written after `git submodule add`, which rewrites it
        write(path)
    (target / LOCAL_DIR).mkdir(mode=0o700, exist_ok=True)  # owner-only where modes apply

    git(target, "init", "-q")
    git(target, "symbolic-ref", "HEAD", "refs/heads/main")
    if remote_url:
        added = git(target, "remote", "add", "origin", remote_url, check=False)
        if added.returncode != 0:  # not git()'s own error, which would show the URL
            raise ConfigError(f"git could not add the 'origin' remote to {target}")
    sub_notes: list[str] = []
    if add_submodules:
        sub_notes = _add_submodules(root, target)
        if ".gitmodules" in child_paths:
            write(".gitmodules")  # `git submodule add` rewrote it; the template's wins
    elif gitlinks:
        sub_notes.append(
            "submodules not added (--no-submodules); run: "
            + "; ".join(f"git submodule add {url} {p}" for _n, p, url in submodule_entries(root))
        )

    (target / CHILD_CONFIG_NAME).write_text(
        render_child_config(
            manifest,
            url=origin_url(root),
            commit=head,
            values=values,
            features={n: n in enabled for n in manifest.features},
        ),
        "utf-8",
        newline="\n",
    )
    git(target, "add", "-A")

    print(
        f"created {target} from template @ {head[:7]}: {len(written)} files, "
        f"{CHILD_CONFIG_NAME} written"
    )
    print("  values: " + ", ".join(f"{k}={v!r}" for k, v in values.items()))
    if manifest.features:
        print("  features on: " + (", ".join(sorted(enabled)) or "(none)"))
    for n in notes + sub_notes:
        print(f"  {n}")

    code = EXIT_OK
    pending: list[str] = []
    if manifest.bootstrap and args.no_bootstrap:
        pending = [str(step) for step in manifest.bootstrap]
    elif manifest.bootstrap:
        pending = run_bootstrap(target, manifest.bootstrap)
        git(target, "add", "-A")
        if pending:
            code = EXIT_DRIFT
    after_sync = after_sync_lines(target, manifest, enabled)
    if after_sync and (args.no_bootstrap or pending):
        pending = [*pending, *after_sync]
    elif after_sync:
        pending = run_after_sync(target, manifest, enabled)  # a failure never changes the code
        git(target, "add", "-A")
    steps = [*pending, *manifest.next_steps]
    if not steps:
        print("everything is staged and nothing is committed: review `git status`, then commit")
        return code
    print("everything is staged and nothing is committed. Next, in the project:")
    for step in steps:
        print(f"  {step}")
    return code


def run_bootstrap(target: Path, steps: Iterable[BootstrapStep]) -> list[str]:
    """Run ``[new].bootstrap`` in a new project, stopping at the first step that fails.

    Each command is shown before it runs, and its output goes to the terminal
    (or to its ``stdout`` file). ``VIRTUAL_ENV`` is dropped from the commands'
    environment: a venv active where the template runs belongs to the template,
    not to the new project.

    Args:
        target: The new project's root.
        steps: The commands, in order.

    Returns:
        The steps not done, failed one first, as shell lines; empty when all ran.
    """
    todo = list(steps)
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    print("bootstrap:")
    for i, step in enumerate(todo):
        print(f"  $ {step}", flush=True)
        exe = shutil.which(step.run[0])
        if exe is None:
            print(f"error: {step.run[0]}: not found on PATH", file=sys.stderr)
            return [str(s) for s in todo[i:]]
        argv = [exe, *step.run[1:]]
        out = target / step.stdout if step.stdout else None
        if out is None:
            returncode = subprocess.run(  # noqa: S603  (manifest argv, no shell)
                argv, cwd=target, env=env, check=False
            ).returncode
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("wb") as handle:
                returncode = subprocess.run(  # noqa: S603  (manifest argv, no shell)
                    argv, cwd=target, env=env, stdout=handle, check=False
                ).returncode
        if returncode != 0:
            if out is not None:
                out.unlink(missing_ok=True)  # half a file is worse than none
            print(f"error: `{step}` failed (exit {returncode})", file=sys.stderr)
            return [str(s) for s in todo[i:]]
    return []


def after_sync_steps(manifest: Manifest, enabled: frozenset[str]) -> list[BootstrapStep]:
    """The ``after_sync`` steps of a project, in the order they run.

    Args:
        manifest: The template's manifest.
        enabled: The features that are on.

    Returns:
        The steps of ``[base]``, then the enabled features' steps in manifest order.
    """
    steps = list(manifest.after_sync)
    for name, f in manifest.features.items():
        if name in enabled:
            steps += f.after_sync
    return steps


def missing_script(target: Path, step: BootstrapStep) -> str | None:
    """The Python script a step runs, when the project does not have it.

    A project may delete a managed script it does not want, and override it as ``ignore`` so that
    no sync restores it. The step then has nothing to run.

    Args:
        target: The project's root.
        step: The step.

    Returns:
        The script's path in the project, or None when the step names no script or it is there.
    """
    for arg in step.run[1:]:
        if re.fullmatch(r"[\w./-]+/[\w.-]+\.py", arg):
            return None if (target / arg).is_file() else arg
    return None


def after_sync_lines(target: Path, manifest: Manifest, enabled: frozenset[str]) -> list[str]:
    """The project's ``after_sync`` steps as shell lines, in the order they run.

    Args:
        target: The project's root.
        manifest: The template's manifest.
        enabled: The features that are on.

    Returns:
        The steps, without those whose script the project does not have.
    """
    steps = after_sync_steps(manifest, enabled)
    return [str(step) for step in steps if missing_script(target, step) is None]


def run_after_sync(target: Path, manifest: Manifest, enabled: frozenset[str]) -> list[str]:
    """Run the ``after_sync`` steps of ``[base]`` and of the enabled features in a project.

    Steps run in the order of :func:`after_sync_steps`. A step whose script the
    project removed is skipped. A step that fails or is not found is reported on
    stderr and the rest still run: the project is already written, so a failure
    here never changes the exit code. ``VIRTUAL_ENV`` is dropped from the
    commands' environment, as in :func:`run_bootstrap`.

    Args:
        target: The project's root.
        manifest: The template's manifest.
        enabled: The features that are on.

    Returns:
        The failed steps as shell lines; empty when all ran.
    """
    steps = after_sync_steps(manifest, enabled)
    if not steps:
        return []
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    failed: list[str] = []
    print("after sync:")
    for step in steps:
        script = missing_script(target, step)
        if script is not None:
            print(f"  skipped `{step}`: the project has no {script}")
            continue
        print(f"  $ {step}", flush=True)
        exe = shutil.which(step.run[0])
        if exe is None:
            reason = "command not found on PATH"
        else:
            returncode = subprocess.run(  # noqa: S603  (manifest argv, no shell)
                [exe, *step.run[1:]], cwd=target, env=env, check=False
            ).returncode
            reason = f"exit {returncode}" if returncode != 0 else ""
        if reason:
            print(
                f"ERROR: `{step}` failed ({reason}); fix the cause, then run it again by hand",
                file=sys.stderr,
            )
            failed.append(str(step))
    return failed


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(
        prog="template_sync.py",
        description="Create projects from this template and keep them in sync with it.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Strategies: managed (template owns it), merge (3-way), seed (copied once).",
    )
    parser.add_argument(
        "--template",
        metavar="DIR",
        help="template checkout to act from (default: the one holding this script)",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser(
        "validate",
        help=f"check {MANIFEST_NAME} classifies every tracked file, markers balance, etc.",
    )
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("check", help="report a child's drift and pending updates; writes nothing")
    p.add_argument("child", help="path to the child project")
    p.add_argument("--all", action="store_true", help="also list up-to-date files")
    p.add_argument(
        "--strict", action="store_true", help="exit 1 when updates are pending, not only on drift"
    )
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("update", help="apply the template's changes to a child and bump its pin")
    p.add_argument("child", help="path to the child project")
    p.add_argument(
        "--seed",
        action="store_true",
        help="also install seed files added to the template since the pin",
    )
    p.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="never prompt; options the project hasn't chosen take their defaults",
    )
    p.add_argument(
        "--force", action="store_true", help="proceed despite uncommitted changes in either repo"
    )
    p.add_argument("--all", action="store_true", help="also list up-to-date files")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("new", help="create a project from the template")
    p.add_argument(
        "child", help="directory to create (must not exist, or be empty or an empty git repo)"
    )
    p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help=(
            "token value (repeatable); unset keys default to the directory name for `project`, "
            "else the template's literal, except required keys, which have no default"
        ),
    )
    p.add_argument(
        "--remote-url",
        metavar="URL",
        help=(
            "the project's git remote on github.com or <org>.ghe.com, added as `origin`; "
            "links in the project's files point to it; without one the project gets no such links"
        ),
    )
    p.add_argument(
        "--feature",
        action="append",
        default=[],
        metavar="NAME=true|false",
        help="feature choice (repeatable); unset features are asked about, or take the default",
    )
    p.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="never prompt; use defaults for unset values and features",
    )
    p.add_argument(
        "--no-submodules", action="store_true", help="skip `git submodule add` (no network)"
    )
    p.add_argument(
        "--no-bootstrap",
        action="store_true",
        help=f"skip the commands {MANIFEST_NAME} lists under [new].bootstrap; print them instead",
    )
    p.add_argument(
        "--force", action="store_true", help="proceed despite uncommitted changes in the template"
    )
    p.set_defaults(func=cmd_new)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command line.

    Args:
        argv: Arguments after the program name; ``None`` for ``sys.argv[1:]``.

    Returns:
        The exit code.
    """
    args = build_parser().parse_args(argv)
    try:
        root = Path(args.template).resolve() if args.template else default_template_root()
        code: int = args.func(args, root)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_CONFIG
    return code


if __name__ == "__main__":
    sys.exit(main())
