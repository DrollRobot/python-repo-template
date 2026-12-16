"""The config CLI's secret commands, and the secret step of ``init``.

``cli.py`` holds every command that works without secret storage. It calls
the public functions here for the parts that handle secrets:

- ``init``: after the non-secret values, :func:`init_secret_names` selects a
  credential backend (the schema's ``CREDENTIAL_BACKEND`` default, or a
  prompt under the ``"prompt"`` policy) and asks for each secret's backend
  storage NAME, which is visible input. Each optional secret is asked about
  first and skipped entirely on "no". Once ``cli.py`` has saved the file,
  :func:`init_secret_values` asks for each secret VALUE with a hidden prompt
  and stores it, on writable backends only. A read-only backend gets a
  pointer at where its values live instead. ``init --force`` leaves secret
  values already in the backend there.
- ``set`` and ``unset``: :func:`reserved_keys` lists the reserved backend keys
  (``credential_backend`` and whatever each backend declares), which pick and
  configure where secrets are stored. :func:`reserved_value` validates a value
  for one of them.
- :func:`add_commands` registers the two secret commands:

  =====================  ====================================================
  Command                Behavior
  =====================  ====================================================
  ``set-secret KEY``     Prompt for the storage NAME (visible; persisted to
                         config.toml) and the VALUE (hidden), then store in
                         the profile's backend. On a read-only backend: name
                         only, never a value prompt.
  ``delete-secret KEY``  Remove a secret from the profile's backend.
  =====================  ====================================================

Secret storage is in use only when the schema marks at least one field
secret and its ``CREDENTIAL_BACKEND`` policy is not ``"none"``. Otherwise the
secret commands are not registered and ``init`` stores no secrets. Each
function takes the schema to work on, because the config tests swap
``cli.Settings`` for test objects.

Secret values never touch config.toml and are never accepted as command-line
arguments, which would put them in the shell history.
"""

from __future__ import annotations

import argparse
import functools
import getpass
from collections.abc import Callable
from dataclasses import Field, fields
from typing import Any

import tomlkit

from python_repo_template.config import document as config_document
from python_repo_template.config import paths, secrets
from python_repo_template.config import schema as schema_module
from python_repo_template.config.resolve import select_profile_name
from python_repo_template.config.schema import CLI_NAME, ConfigError, field_help
from python_repo_template.config.secret_fields import (
    default_secret_name,
    is_optional_secret,
    is_secret,
)

# What ``show`` prints in place of a secret value.
SECRET_MASK = "********"  # noqa: S105  (display placeholder, not a credential)

# Answers accepted by _confirm, mapped to the choice they make.
_YES_NO = {"y": True, "yes": True, "n": False, "no": False}


def _has_secret_fields(schema: type[Any]) -> bool:
    """Return True when *schema* declares at least one secret field.

    Args:
        schema: The settings dataclass the CLI works on.

    Returns:
        True when any field of *schema* is marked secret.
    """
    return any(is_secret(f) for f in fields(schema))


def storage_active(schema: type[Any]) -> bool:
    """Return True when the CLI should offer and use secret storage.

    That is when *schema* has secret fields and the schema module's
    ``CREDENTIAL_BACKEND`` policy is not ``"none"``. The constant is read
    raw here, at call time. A missing constant means ``"prompt"``.
    ``secrets.schema_backend_policy()`` validates it on the paths that use
    it.

    Args:
        schema: The settings dataclass the CLI works on.

    Returns:
        True when secret storage is in use.
    """
    return _has_secret_fields(schema) and (
        str(getattr(schema_module, "CREDENTIAL_BACKEND", "prompt")) != "none"
    )


def reserved_keys(schema: type[Any]) -> dict[str, str]:
    """Return the reserved backend keys mapped to help text.

    These are ``credential_backend``, the keys each available backend
    declares, and one ``<field>_secret_name`` per secret field of *schema*.
    ``set`` and ``unset`` accept them besides the schema's own options.

    Args:
        schema: The settings dataclass the CLI works on.

    Returns:
        ``{key: help text}`` for every reserved profile key.
    """
    help_map = dict(secrets.reserved_key_help())
    help_map.update(
        secrets.secret_name_help(
            {f.name: default_secret_name(f) for f in fields(schema) if is_secret(f)}
        )
    )
    return help_map


def reserved_value(key: str, value: str) -> str:
    """Validate *value* for the reserved backend key *key*.

    ``credential_backend`` must name an available backend. A
    ``<field>_secret_name`` key must be non-empty. Every other reserved key
    is a free-form string the backend interprets itself.

    Args:
        key: A reserved backend key.
        value: The raw command-line value.

    Returns:
        The validated value.

    Raises:
        ConfigError: When ``credential_backend`` names no available backend,
            or a storage-name key is empty.
    """
    if key == secrets.BACKEND_KEY and value not in secrets.available_backends():
        available = ", ".join(secrets.available_backends()) or "none"
        raise ConfigError(f"Unknown credential backend {value!r}. Available backends: {available}.")
    if key.endswith(secrets.SECRET_NAME_SUFFIX) and not value:
        raise ConfigError(f"{key!r} must be a non-empty backend storage name.")
    return value


def add_commands(add: Callable[..., argparse.ArgumentParser], schema: type[Any]) -> None:
    """Register ``set-secret`` and ``delete-secret`` when secret storage is in use.

    Args:
        add: The CLI's function that adds one subcommand parser.
        schema: The settings dataclass the commands work on.
    """
    if not storage_active(schema):
        return
    p = add("set-secret", "Prompt for a secret's name (visible) and value (hidden); store it.")
    p.add_argument("key")
    p.add_argument("--profile", default=None, help="Target this profile's backend.")
    p.set_defaults(func=functools.partial(_cmd_set_secret, schema))

    p = add("delete-secret", "Delete a secret from the backend.")
    p.add_argument("key")
    p.add_argument("--profile", default=None, help="Target this profile's backend.")
    p.set_defaults(func=functools.partial(_cmd_delete_secret, schema))


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


def init_secret_names(
    schema: type[Any], document: tomlkit.TOMLDocument, profile: str | None, table: Any
) -> set[str]:
    """Run the part of ``init`` that comes before the file is saved.

    Selects a credential backend, then asks for each secret's backend
    storage name. Writes the answers into *table*. Under the ``"none"``
    policy it only says that secrets come from environment variables.

    Args:
        schema: The settings dataclass the CLI works on.
        document: The config document ``init`` is building.
        profile: The profile ``init`` targets, or None for the top level.
        table: The mutable tomlkit table ``init`` is populating.

    Returns:
        The names of the optional secrets the user declined, for
        :func:`init_secret_values`.
    """
    if not storage_active(schema):
        if _has_secret_fields(schema):
            print(
                "schema.CREDENTIAL_BACKEND is 'none'; secrets are not stored. "
                "Provide them via environment variables."
            )
        return set()
    backend_config = _backend_config(document, profile)
    selected = secrets.backend_name(backend_config)
    if selected is None:
        _prompt_backend_choice(table)
    elif secrets.BACKEND_KEY not in backend_config:
        print(f"Using credential backend {selected!r} (schema default).")
        _prompt_backend_keys(table, selected, backend_config)
    backend_config = _backend_config(document, profile)
    if secrets.backend_name(backend_config) is None:
        return set()
    return _prompt_secret_names(schema, table, backend_config)


def init_secret_values(
    schema: type[Any], document: tomlkit.TOMLDocument, profile: str | None, declined: set[str]
) -> None:
    """Run the part of ``init`` that comes after the file is saved.

    Asks for each secret's value with a hidden prompt and stores it in the
    selected backend. Empty input skips the secret, with a reminder. A
    read-only backend gets a pointer at where the values live instead.

    Args:
        schema: The settings dataclass the CLI works on.
        document: The config document ``init`` saved.
        profile: The profile ``init`` targets, or None for the top level.
        declined: The optional secrets the user declined to set up.
    """
    if not storage_active(schema):
        return
    backend_config = _backend_config(document, profile)
    if secrets.backend_name(backend_config) is None:
        print(
            "No credential_backend chosen; secrets were not stored. Provide them via "
            f"environment variables, or pick a backend later with "
            f"'{CLI_NAME} set {secrets.BACKEND_KEY} <name>' and store them with "
            f"'{CLI_NAME} set-secret <key>'."
        )
        return
    if secrets.is_read_only(backend_config):
        print(secrets.read_only_notice(backend_config))
        return
    for f in fields(schema):
        if not is_secret(f) or f.name in declined:
            continue
        value = getpass.getpass(f"{f.name} - secret VALUE (hidden, empty to skip): ")
        if not value:
            print(f"Skipped {f.name}; store it later with '{CLI_NAME} set-secret {f.name}'.")
            continue
        secrets.set_secret(
            f.name, value, profile, backend_config, default_name=default_secret_name(f)
        )
        print(f"Stored {f.name} in the {secrets.backend_name(backend_config)!r} backend.")


def _backend_config(document: tomlkit.TOMLDocument, profile: str | None) -> dict[str, Any]:
    """Return the merged reserved-key backend config for *profile*.

    Args:
        document: The parsed config document.
        profile: Active profile name, or None.

    Returns:
        The merged reserved-key mapping (``credential_backend`` plus whatever
        each backend declares).
    """
    config: dict[str, Any] = dict(document)
    profiles = config.get("profiles")
    profile_values: dict[str, Any] = {}
    if profile is not None and isinstance(profiles, dict) and profile in profiles:
        profile_values = dict(profiles[profile])
    return dict(secrets.reserved_config(config, profile_values))


def _prompt_backend_choice(table: Any) -> None:
    """Interactively pick a credential backend and its config keys.

    Writes the choice (and any backend-declared keys the user fills in) into
    *table*; empty input skips, leaving no backend configured.

    Args:
        table: The mutable tomlkit table ``init`` is populating.
    """
    available = secrets.available_backends()
    if not available:
        print("No credential backends are present in this package; skipping secret storage.")
        return
    names = ", ".join(available)
    while True:
        raw = input(
            f"{secrets.BACKEND_KEY} - where to store secrets ({names}; empty to skip): "
        ).strip()
        if not raw:
            return
        if raw in available:
            break
        print(f"Unknown backend {raw!r}. Available backends: {names}.")
    table[secrets.BACKEND_KEY] = raw
    _prompt_backend_keys(table, raw, {})


def _prompt_backend_keys(table: Any, backend: str, already: dict[str, Any]) -> None:
    """Prompt for backend *backend*'s own config keys (e.g. a vault URL).

    Args:
        table: The mutable tomlkit table ``init`` is populating.
        backend: The selected backend's name.
        already: Reserved-key values already configured (skipped).
    """
    for key, help_text in secrets.backend_reserved_keys(backend).items():
        if key in already:
            continue
        value = input(f"{key} - {help_text} (empty to skip): ").strip()
        if value:
            table[key] = value
        else:
            print(f"Skipped {key}; set it later with '{CLI_NAME} set {key} <value>'.")


def _confirm(prompt: str) -> bool:
    """Ask a yes/no question; empty input means no.

    Args:
        prompt: The question, shown as is.

    Returns:
        True for yes, False for no or empty input. Anything else asks again.
    """
    while True:
        raw = input(prompt).strip().lower()
        if not raw:
            return False
        if raw in _YES_NO:
            return _YES_NO[raw]
        print("Answer y or n.")


def _prompt_secret_names(schema: type[Any], table: Any, backend_config: dict[str, Any]) -> set[str]:
    """Prompt for each secret field's backend storage NAME (visible input).

    The name is not the secret, so it is echoed. Empty input keeps the
    offered default (an existing ``<field>_secret_name``, else the schema's
    ``default_secret_name``, else the field name). The result is always
    written to *table*, so the secret stays findable even if the schema's
    default name changes later.

    Each optional secret is asked about first. Declining skips it entirely:
    nothing is written or stored, so it resolves as not set.

    Args:
        schema: The settings dataclass the CLI works on.
        table: The mutable tomlkit table ``init`` is populating.
        backend_config: Merged reserved-key table for the target profile.

    Returns:
        The names of the optional secrets the user declined.
    """
    declined: set[str] = set()
    for f in fields(schema):
        if not is_secret(f):
            continue
        if not is_optional_secret(f):
            print(f"{f.name} - {field_help(f)}")
        elif not _confirm(f"{f.name} - {field_help(f)} (optional). Set it up now? [y/N]: "):
            print(f"Skipped {f.name}; set it up later with '{CLI_NAME} set-secret {f.name}'.")
            declined.add(f.name)
            continue
        name_key = secrets.secret_name_key(f.name)
        offered = backend_config.get(name_key) or default_secret_name(f) or f.name
        raw = input(
            f"  secret NAME in backend (visible, not the secret) [default: {offered}]: "
        ).strip()
        table[name_key] = raw or offered
    return declined


# ---------------------------------------------------------------------------
# set-secret / delete-secret
# ---------------------------------------------------------------------------


def _secret_field(schema: type[Any], key: str, fix: str) -> Field[Any]:
    """Look up secret field *key* of *schema*, failing loudly otherwise.

    Args:
        schema: The settings dataclass the CLI works on.
        key: A field name from the command line.
        fix: The command to suggest when *key* is an option but not a secret.

    Returns:
        The matching dataclass field.

    Raises:
        ConfigError: When no such option exists, listing the valid names, or
            the option is not a secret.
    """
    for f in fields(schema):
        if f.name != key:
            continue
        if not is_secret(f):
            raise ConfigError(f"{key!r} is not a secret. Use '{CLI_NAME} {fix}' instead.")
        return f
    valid = ", ".join(f.name for f in fields(schema))
    raise ConfigError(f"Unknown option {key!r}. Valid options: {valid}.")


def _select_secret_profile(document: tomlkit.TOMLDocument, explicit: str | None) -> str | None:
    """Resolve which profile a secret command targets.

    Same order as settings resolution: explicit flag, then the profile env
    var, then ``default_profile``.

    Args:
        document: The parsed config document.
        explicit: The ``--profile`` value, if any.

    Returns:
        The profile name, or None for bare top-level mode.
    """
    return select_profile_name(explicit, dict(document), paths.config_path())


def _cmd_set_secret(schema: type[Any], args: argparse.Namespace) -> int:
    """Prompt for a secret's storage name (visible) and value (hidden).

    The NAME prompt echoes -- it is not the secret -- and the chosen name is
    persisted to config.toml as ``<key>_secret_name``. The VALUE prompt is
    hidden and only shown for writable backends; on a read-only backend the
    command stores nothing and instead points at where the value lives.

    Args:
        schema: The settings dataclass the CLI works on.
        args: Parsed CLI arguments (``key``, ``profile``).

    Returns:
        Process exit code.

    Raises:
        ConfigError: For unknown or non-secret keys, no configured backend,
            or an empty value.
    """
    f = _secret_field(schema, args.key, f"set {args.key} <value>")
    path = paths.config_path()
    document = config_document.load(path)
    profile = _select_secret_profile(document, args.profile)
    backend_config = _backend_config(document, profile)
    secrets.require_backend(backend_config, f"store secret {args.key!r}")

    name_key = secrets.secret_name_key(args.key)
    offered = backend_config.get(name_key) or default_secret_name(f) or args.key
    raw = input(
        f"{args.key} - secret NAME in backend (visible, not the secret) [default: {offered}]: "
    ).strip()
    chosen = raw or offered
    if backend_config.get(name_key) != chosen:
        table = config_document.target_table(document, profile)
        table[name_key] = chosen
        config_document.save(path, document)
        backend_config = _backend_config(document, profile)
        print(f"Set {name_key} = {chosen!r} in {path}")

    if secrets.is_read_only(backend_config):
        print(secrets.read_only_notice(backend_config))
        return 0

    value = getpass.getpass(f"{args.key} - secret VALUE (hidden): ")
    if not value:
        raise ConfigError("Empty value; nothing stored.")
    secrets.set_secret(
        args.key, value, profile, backend_config, default_name=default_secret_name(f)
    )
    service = secrets.service_name(profile)
    backend = secrets.backend_name(backend_config)
    print(f"Stored {args.key} in the {backend!r} backend (service {service!r}).")
    return 0


def _cmd_delete_secret(schema: type[Any], args: argparse.Namespace) -> int:
    """Delete a secret from the backend.

    Args:
        schema: The settings dataclass the CLI works on.
        args: Parsed CLI arguments (``key``, ``profile``).

    Returns:
        Process exit code.

    Raises:
        ConfigError: For unknown or non-secret keys, or a read-only backend.
    """
    f = _secret_field(schema, args.key, f"unset {args.key}")
    document = config_document.load(paths.config_path())
    profile = _select_secret_profile(document, args.profile)
    backend_config = _backend_config(document, profile)
    secrets.delete_secret(args.key, profile, backend_config, default_name=default_secret_name(f))
    print(f"Deleted {args.key} from the {secrets.backend_name(backend_config)!r} backend.")
    return 0
