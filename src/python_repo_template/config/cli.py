"""The config CLI: create, inspect, and edit config.toml.

One command group covers everything, so no hand-editing of config.toml is
ever required:

===================  ========================================================
Command              Behavior
===================  ========================================================
``init``             Interactive first-time setup: prompts for each option
                     the schema declares and writes config.toml. ``--force``
                     starts over: the new file replaces the whole existing
                     one (every profile, every comment).
``path``             Print the resolved config file path.
``open``             Open config.toml in the program the OS associates
                     with the file type.
``show``             Effective config after full resolution, with each
                     value's provenance. Shows every setting even when
                     some are missing or invalid, then lists the problems
                     and exits 1.
``set KEY VALUE``    Write an option to config.toml (comment-preserving).
``unset KEY``        Remove a key so the schema default applies again.
``list-profiles``    Profile names, marking the default.
``use PROFILE``      Set ``default_profile``.
===================  ========================================================

# <template-only feature="secret_storage">
Secret fields are handled by ``secret_cli.py``, which documents them:

- ``init`` also selects a credential backend and stores each secret.
- ``show`` masks secret values. An unset optional secret shows as None.
- ``set`` refuses a secret field. ``set`` and ``unset`` also accept the
  reserved backend keys, which pick and configure where secrets are stored.
- ``set-secret KEY`` and ``delete-secret KEY`` store and delete a secret.

# </template-only>
Exposed as the ``python-repo-template-config`` console script and as
``python -m python_repo_template.config``. Writes go through ``document.py``,
which keeps the comments the user wrote in config.toml.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import Field, fields
from typing import Any, get_type_hints

import tomlkit

from python_repo_template.config import document as config_document
from python_repo_template.config import paths
from python_repo_template.config.resolve import coerce_string, inspect_settings
from python_repo_template.config.schema import (
    CLI_NAME,
    ConfigError,
    Settings,
    field_default,
    field_help,
    is_required,
)

# <template-only feature="secret_storage">
from . import secret_cli
from .secret_fields import is_secret

# </template-only>
# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _schema_field(key: str) -> Field[Any]:
    """Look up schema field *key*, failing loudly on unknown names.

    Args:
        key: A key name from the command line.

    Returns:
        The matching dataclass field.

    Raises:
        ConfigError: When no such option exists, listing the keys ``set``
            and ``unset`` accept.
    """
    for f in fields(Settings):
        if f.name == key:
            return f
    valid = [f.name for f in fields(Settings)]
    # <template-only feature="secret_storage">
    valid += secret_cli.reserved_keys(Settings)
    # </template-only>
    raise ConfigError(f"Unknown option {key!r}. Valid options: {', '.join(valid)}.")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_init(args: argparse.Namespace) -> int:
    """Interactively create the config file (and optionally a profile).

    Prompts for every option the schema declares and writes it to
    config.toml. Empty input keeps the default, or prompts again when the
    option is required. Refuses to touch an already-configured target so a
    typo cannot silently overwrite a tenant's settings.
    # <template-only feature="secret_storage">

    When the schema has secret fields, ``secret_cli`` then selects a
    credential backend and asks for each secret's storage name and value.
    # </template-only>

    ``--force`` skips that refusal and starts from an empty document, so the
    saved file replaces the existing one whole: every profile and comment is
    dropped, and a malformed file is never parsed. The old file stays intact
    until that save, so an aborted run loses nothing.

    Args:
        args: Parsed CLI arguments (``profile``, ``force``).

    Returns:
        Process exit code.

    Raises:
        ConfigError: When the target is already configured and ``--force``
            was not given.
    """
    path = paths.config_path()
    document = tomlkit.document() if args.force else config_document.load(path)
    table = config_document.target_table(document, args.profile, create=True)

    already = [f.name for f in fields(Settings) if f.name in table]
    if already:
        target = f"profile {args.profile!r}" if args.profile else f"the top level of {path}"
        change = f"'{CLI_NAME} set'"
        # <template-only feature="secret_storage">
        change += f" / '{CLI_NAME} set-secret'"
        # </template-only>
        raise ConfigError(
            f"{target} is already configured ({', '.join(already)}). "
            f"Use {change} to change values, or "
            f"'{CLI_NAME} init --force' to start over with a new config file."
        )

    hints = get_type_hints(Settings)
    if args.force and path.exists():
        print(f"--force: starting over; the existing {path} will be replaced.")
    print(f"Writing {path}" + (f" (profile {args.profile!r})" if args.profile else ""))
    for f in fields(Settings):
        # <template-only feature="secret_storage">
        if is_secret(f):
            continue
        # </template-only>
        label = f"{f.name} - {field_help(f)}"
        if not is_required(f):
            label += f" [default: {field_default(f)!r}]"
        while True:
            raw = input(f"{label}: ").strip()
            if raw:
                table[f.name] = coerce_string(f.name, raw, hints[f.name])
                break
            if not is_required(f):
                break  # keep the schema default; write nothing
            print(f"{f.name} is required.")

    # <template-only feature="secret_storage">
    declined = secret_cli.init_secret_names(Settings, document, args.profile, table)
    # </template-only>
    config_document.save(path, document)
    # <template-only feature="secret_storage">
    secret_cli.init_secret_values(Settings, document, args.profile, declined)
    # </template-only>

    print(f"Done. Inspect with '{CLI_NAME} show'.")
    return 0


def _cmd_path(args: argparse.Namespace) -> int:
    """Print the resolved config file path.

    Args:
        args: Parsed CLI arguments (unused).

    Returns:
        Process exit code.
    """
    print(paths.config_path())
    return 0


def _cmd_open(args: argparse.Namespace) -> int:
    """Open the config file in the program the OS associates with it.

    The OS picks the program: ``os.startfile`` on Windows, ``open`` on macOS,
    ``xdg-open`` elsewhere.

    Args:
        args: Parsed CLI arguments (unused).

    Returns:
        Process exit code.

    Raises:
        ConfigError: When the file does not exist yet, or, off Windows, the
            opener command is missing or fails.
    """
    path = paths.config_path()
    if not path.exists():
        raise ConfigError(f"No config file at {path}. Run '{CLI_NAME} init' to create it.")
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606  (opens a known file path, no shell)
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        executable = shutil.which(opener)
        if executable is None:
            raise ConfigError(
                f"Could not open {path}: {opener!r} not found. Open the file directly."
            )
        result = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [executable, str(path)], check=False
        )
        if result.returncode != 0:
            raise ConfigError(
                f"Could not open {path}: {opener!r} exited with status {result.returncode}."
            )
    print(f"Opened {path}")
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    """Print the effective configuration with provenance.

    Every setting is printed, even when others are missing or invalid: a
    setting that did not resolve prints as ``<missing>`` or ``<error>``, and
    the problems follow on stderr, each naming its fix.
    # <template-only feature="secret_storage">

    Secret values print masked. An optional secret that no layer provides
    prints as None: there is no value to mask.
    # </template-only>

    Args:
        args: Parsed CLI arguments (``profile``).

    Returns:
        Process exit code: 0 when the settings would load, 1 when a problem
        was found.
    """
    report = inspect_settings(Settings, profile=args.profile)
    print(f"config file: {paths.config_path()}")
    print(f"profile:     {report.profile_name or 'none (top-level keys)'}")
    width = max(len(f.name) for f in fields(Settings))
    for f in fields(Settings):
        source = report.sources[f.name]
        if f.name not in report.values:
            print(f"  {f.name:<{width}} = <{source}>")
            continue
        value = report.values[f.name]
        # <template-only feature="secret_storage">
        if is_secret(f) and value is not None:
            value = secret_cli.SECRET_MASK
        # </template-only>
        print(f"  {f.name:<{width}} = {value!r}  <- {source}")
    sys.stdout.flush()  # the settings first, even when stdout is piped and buffered
    for problem in report.problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    return 1 if report.problems else 0


def _setting_value(key: str, raw: str) -> Any:
    """Return the value ``set`` writes for *key*, converted from *raw*.

    Args:
        key: The key from the command line.
        raw: The value from the command line.

    Returns:
        The value converted to the option's type.

    Raises:
        ConfigError: For an unknown key or a value of the wrong type.
    """
    # <template-only feature="secret_storage">
    if key in secret_cli.reserved_keys(Settings):
        return secret_cli.reserved_value(key, raw)
    # </template-only>
    f = _schema_field(key)
    # <template-only feature="secret_storage">
    if is_secret(f):
        raise ConfigError(
            f"{key!r} is a secret and must never be written to config.toml. "
            f"Use '{CLI_NAME} set-secret {key}' instead."
        )
    # </template-only>
    return coerce_string(key, raw, get_type_hints(Settings)[f.name])


def _cmd_set(args: argparse.Namespace) -> int:
    """Write an option to config.toml, keeping the file's comments.

    Args:
        args: Parsed CLI arguments (``key``, ``value``, ``profile``).

    Returns:
        Process exit code.

    Raises:
        ConfigError: For an unknown key or a value of the wrong type.
    """
    value = _setting_value(args.key, args.value)
    path = paths.config_path()
    document = config_document.load(path)
    table = config_document.target_table(document, args.profile)
    table[args.key] = value
    config_document.save(path, document)
    where = f"profile {args.profile!r}" if args.profile else "top level"
    print(f"Set {args.key} = {value!r} ({where}) in {path}")
    return 0


def _required_option(key: str) -> bool:
    """Return True when *key* names a required option.

    Args:
        key: The key from the command line.

    Returns:
        True for a schema option with no default.

    Raises:
        ConfigError: For an unknown key.
    """
    # <template-only feature="secret_storage">
    if key in secret_cli.reserved_keys(Settings):
        return False
    # </template-only>
    return is_required(_schema_field(key))


def _cmd_unset(args: argparse.Namespace) -> int:
    """Remove an option from config.toml so the schema default applies.

    Args:
        args: Parsed CLI arguments (``key``, ``profile``).

    Returns:
        Process exit code.

    Raises:
        ConfigError: For an unknown key, or one not set in the targeted
            table.
    """
    required = _required_option(args.key)
    path = paths.config_path()
    document = config_document.load(path)
    table = config_document.target_table(document, args.profile)
    if args.key not in table:
        where = f"profile {args.profile!r}" if args.profile else f"the top level of {path}"
        raise ConfigError(f"{args.key!r} is not set in {where}; nothing to unset.")
    del table[args.key]
    config_document.save(path, document)
    print(f"Unset {args.key} in {path}")
    if required:
        print(f"Note: {args.key} is required; resolution will fail until it is provided again.")
    return 0


def _cmd_list_profiles(args: argparse.Namespace) -> int:
    """List profile names, marking the default.

    Args:
        args: Parsed CLI arguments (unused).

    Returns:
        Process exit code.
    """
    document = config_document.load(paths.config_path())
    profiles = document.get("profiles")
    default = document.get("default_profile")
    if not profiles:
        print("No profiles defined (bare top-level mode).")
        return 0
    for name in sorted(profiles.keys()):
        marker = "  (default)" if name == default else ""
        print(f"{name}{marker}")
    return 0


def _cmd_use(args: argparse.Namespace) -> int:
    """Set ``default_profile``.

    Args:
        args: Parsed CLI arguments (``profile``).

    Returns:
        Process exit code.

    Raises:
        ConfigError: When the named profile does not exist.
    """
    path = paths.config_path()
    document = config_document.load(path)
    config_document.target_table(document, args.profile)  # existence check
    document["default_profile"] = args.profile
    config_document.save(path, document)
    print(f"default_profile = {args.profile!r} in {path}")
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    """Build the argparse command tree.

    Returns:
        The configured parser.
    """
    parser = argparse.ArgumentParser(
        prog=CLI_NAME,
        description="Create, inspect, and edit config.toml.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_text, description=help_text, **kwargs)

    p = add("init", "Interactive first-time setup.")
    p.add_argument("--profile", default=None, help="Create/populate this profile.")
    p.add_argument(
        "--force",
        action="store_true",
        help="Start over: replace the whole existing config file, every profile included.",
    )
    p.set_defaults(func=_cmd_init)

    p = add("path", "Print the config file path.")
    p.set_defaults(func=_cmd_path)

    p = add("open", "Open the config file in the OS's default program for it.")
    p.set_defaults(func=_cmd_open)

    p = add("show", "Show the effective config with provenance.")
    p.add_argument("--profile", default=None, help="Resolve this profile.")
    p.set_defaults(func=_cmd_show)

    p = add("set", "Set an option in config.toml.")
    p.add_argument("key")
    p.add_argument("value")
    p.add_argument("--profile", default=None, help="Target this profile's table.")
    p.set_defaults(func=_cmd_set)

    p = add("unset", "Remove an option so the schema default applies.")
    p.add_argument("key")
    p.add_argument("--profile", default=None, help="Target this profile's table.")
    p.set_defaults(func=_cmd_unset)

    p = add("list-profiles", "List profiles, marking the default.")
    p.set_defaults(func=_cmd_list_profiles)

    p = add("use", "Set default_profile.")
    p.add_argument("profile")
    p.set_defaults(func=_cmd_use)

    # <template-only feature="secret_storage">
    secret_cli.add_commands(add, Settings)
    # </template-only>
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the config CLI.

    Args:
        argv: Argument list, or None to use ``sys.argv``.

    Returns:
        Process exit code (0 on success, 1 on any configuration error).
    """
    args = _build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
