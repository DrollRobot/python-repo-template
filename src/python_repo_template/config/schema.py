"""Single source of truth for this package's configuration options.

The :class:`Settings` dataclass below is THE one place where configuration
option names, types, defaults, and help text are defined. Everything else
derives from it by iterating ``dataclasses.fields(Settings)``:

- ``resolve.py`` resolves each field through the precedence layers.
- ``file.py`` validates config.toml keys against the field names.
- The config CLI prompts and validates per field.
- Tests build fake configurations from the same field list.

To add, rename, or remove an option: edit :class:`Settings`; nothing else
needs changing.

Field conventions:

# <template-only feature="!secret_storage">
- Declare every field with :func:`option`, never with a bare
  ``field(default=...)``. ``default_value`` is the value used when no layer
  provides one; omit it to make the option required.
# </template-only>
# <template-only feature="secret_storage">
- Declare every field with :func:`option` or ``secret`` (from
  ``secret_fields.py``), never with a bare ``field(default=...)``.
- ``option(...)``: a non-secret. ``default_value`` is the value used when
  no layer provides one; omit it to make the option required.
- ``secret(...)``: a secret. Secret values never appear in source, so
  secret fields cannot have default values, and are required unless
  declared ``required=False``. An optional secret is annotated
  ``str | None`` and is ``None`` when no layer provides it, for example
  ``webhook_token: str | None = secret(help="...", required=False)``.
  ``default_secret_name`` is the backend storage NAME used when
  config.toml names none (``<field>_secret_name``), and the name the
  config CLI offers at init; without it, the field name is the default.
  In a Key Vault shared with other apps, pick a distinctive one.
# </template-only>
- Every field takes ``help``: the description used in prompts and comments.
- All fields are keyword-only, so declaration order is free.
"""

from __future__ import annotations

from dataclasses import MISSING, Field, dataclass, field
from typing import Any

# <template-only feature="secret_storage">
from python_repo_template.config.secret_fields import secret

# </template-only>
# The application name, used for the config directory, env-var prefix, and CLI
# name. Kept as a literal (not derived from __package__) so a project-wide
# find-replace of the package name updates it.
# <template-only feature="keyring">
# It is also the keyring service name.
# </template-only>
APP_NAME = "python_repo_template"

# Prefix for every environment-variable override: the app name upper-cased,
# so the field 'tenant_id' is overridden by <ENV_PREFIX>TENANT_ID.
ENV_PREFIX = APP_NAME.upper() + "_"

# Name of the config CLI's console script, used in error messages.
CLI_NAME = APP_NAME.replace("_", "-") + "-config"

# <template-only feature="secret_storage">
# Credential-backend policy for every secret field in the schema. One of:
#
# - "none":    this package stores no secrets. Secret fields resolve from
#              environment variables only; the config CLI grows no secret
#              commands and the reserved backend keys become illegal in
#              config.toml.
# - a backend name (e.g. "keyring", "keyvault"): the default backend. Used
#              without prompting; a user may still override it per profile
#              with 'credential_backend' in config.toml (via the config CLI).
# - "prompt":  no default. The config CLI's init asks the user to choose.
#
# Validated at use time by secrets.schema_backend_policy(); an unknown value
# fails loudly there. FIXME: pick the policy that fits your project.
CREDENTIAL_BACKEND = "prompt"
# </template-only>


class ConfigError(Exception):
    """Raised for any configuration problem: missing, malformed, or mistyped values."""


def option(
    *,
    help: str,
    default_value: Any = MISSING,
    default_factory: Any = MISSING,
) -> Any:
    """Declare a settings field.

    Args:
        help: Description used in prompts and generated comments.
        default_value: Value used when no layer provides one. Omit to make
            the option required.
        default_factory: Zero-argument callable producing the default, for
            mutable defaults. Mutually exclusive with ``default_value``.

    Returns:
        A dataclass field for the settings schema.

    Raises:
        ValueError: If both defaults are given.
    """
    if default_value is not MISSING and default_factory is not MISSING:
        raise ValueError("Pass default_value or default_factory, not both.")
    kwargs: dict[str, Any] = {"kw_only": True, "metadata": {"help": help}}
    if default_value is not MISSING:
        kwargs["default"] = default_value
    if default_factory is not MISSING:
        kwargs["default_factory"] = default_factory
    return field(**kwargs)


@dataclass(frozen=True)
class Settings:
    """Resolved configuration for one profile.

    Instances are produced by :func:`python_repo_template.config.load_settings`
    after applying the full precedence chain described in ``resolve.py``.
    Application code should treat instances as immutable value objects.
    """

    # FIXME: replace these example fields with your project's options.
    tenant_id: str = option(help="Entra tenant ID")  # required
    client_id: str = option(help="App registration client ID")
    api_url: str = option(  # optional: default_value used when unset
        default_value="https://example.invalid",
        help="Base URL of the API this tool calls",
    )
    # <template-only feature="secret_storage">
    client_secret: str = secret(help="App registration client secret")
    api_key: str = secret(
        help="API key for the example service",
        default_secret_name="example-api-key",  # noqa: S106  (a name, not a secret)
    )
    # </template-only>


def field_help(f: Field[Any]) -> str:
    """Return the human-readable description of *f* (empty string if unset).

    Args:
        f: A dataclass field of the settings schema.

    Returns:
        The ``help`` metadata string, or ``""`` when none was provided.
    """
    return str(f.metadata.get("help", ""))


def is_required(f: Field[Any]) -> bool:
    """Return True if *f* has no default and must be provided by some layer.

    Args:
        f: A dataclass field of the settings schema.

    Returns:
        True when the field has neither a default value nor a default factory.
    """
    return f.default is MISSING and f.default_factory is MISSING


def field_default(f: Field[Any]) -> Any:
    """Return the field's default, materializing a default factory if needed.

    Args:
        f: A dataclass field of the settings schema (must not be required).

    Returns:
        The default value.

    Raises:
        ValueError: If the field is required and therefore has no default.
    """
    if f.default is not MISSING:
        return f.default
    if f.default_factory is not MISSING:
        return f.default_factory()
    raise ValueError(f"Field {f.name!r} is required and has no default.")
