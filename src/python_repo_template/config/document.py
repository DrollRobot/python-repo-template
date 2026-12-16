"""Comment-preserving edits to config.toml: the config CLI's only write path.

Reads and writes go through ``tomlkit``, so comments and layout the user put
in config.toml survive every edit. ``file.py`` reads the file for
resolution, with the standard library's ``tomllib``. Nothing here resolves or
validates settings.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import tomlkit
import tomlkit.exceptions

from python_repo_template.config import paths
from python_repo_template.config.schema import CLI_NAME, ConfigError


def load(path: Path) -> tomlkit.TOMLDocument:
    """Parse the config file, or return an empty document when absent.

    Args:
        path: Config file location.

    Returns:
        The parsed (comment-preserving) document.

    Raises:
        ConfigError: If the file exists but is not valid TOML.
    """
    if not path.exists():
        return tomlkit.document()
    try:
        return tomlkit.parse(path.read_text(encoding="utf-8"))
    except tomlkit.exceptions.ParseError as exc:
        raise ConfigError(f"Malformed TOML in {path}: {exc}") from exc


def save(path: Path, document: tomlkit.TOMLDocument) -> None:
    """Write *document* to *path*, creating the config directory if needed.

    On POSIX the file is restricted to the owner (``0o600``). The directory
    permissions are set by ``paths.ensure_config_dir``.

    Args:
        path: Config file location.
        document: The document to serialize.
    """
    paths.ensure_config_dir()
    path.write_text(document.as_string(), encoding="utf-8", newline="\n")
    if os.name == "posix":
        os.chmod(path, 0o600)


def target_table(
    document: tomlkit.TOMLDocument, profile: str | None, *, create: bool = False
) -> Any:
    """Return the table a CLI edit targets: a profile's table or the top level.

    Args:
        document: The parsed config document.
        profile: Profile name, or None for bare top-level mode.
        create: Create the ``[profiles.<name>]`` table when missing instead
            of failing (used by ``init``).

    Returns:
        A mutable tomlkit table.

    Raises:
        ConfigError: When the profile does not exist and *create* is False.
    """
    if profile is None:
        return document
    profiles = document.get("profiles")
    if profiles is None:
        if not create:
            raise ConfigError(
                f"Profile {profile!r} not found (no profiles defined). "
                f"Run '{CLI_NAME} init --profile {profile}' to create it."
            )
        profiles = tomlkit.table(True)
        document["profiles"] = profiles
    if profile not in profiles:
        if not create:
            available = ", ".join(sorted(profiles.keys())) or "none defined"
            raise ConfigError(
                f"Profile {profile!r} not found. Available profiles: {available}. "
                f"Run '{CLI_NAME} init --profile {profile}' to create it."
            )
        profiles[profile] = tomlkit.table()
    return profiles[profile]
