"""Declaring secret settings fields, and reading what a declaration says.

``schema.py`` declares each secret field of ``Settings`` with :func:`secret`.
The rest of the config system asks the functions below whether a field is a
secret, whether it is optional, and which backend storage name it declares.

This module imports only the standard library, because ``schema.py``
imports it.
"""

from __future__ import annotations

from dataclasses import Field, field
from typing import Any


def secret(
    *,
    help: str,
    default_secret_name: str | None = None,
    required: bool = True,
) -> Any:
    """Declare a secret settings field.

    Secret values never appear in source: the field cannot take a default
    value. Values come from the credential backend, or an environment
    variable at runtime. A required secret missing from every layer is a
    configuration error; an optional one (``required=False``) is ``None``.

    Args:
        help: Description used in prompts and generated comments.
        default_secret_name: Backend storage NAME (a name, not a value),
            used when config.toml has no ``<field>_secret_name``, and
            offered by the config CLI at init. Omit to use the field name.
        required: False declares an optional secret. Annotate the field
            ``str | None``. Its default, None, means "not set"; it is not a
            value in source.

    Returns:
        A dataclass field for the settings schema (``repr=False`` so the
        value cannot leak through ``repr()``/tracebacks).

    Raises:
        ValueError: If ``default_secret_name`` is empty.
    """
    metadata: dict[str, Any] = {"secret": True, "help": help}
    if default_secret_name is not None:
        if not isinstance(default_secret_name, str) or not default_secret_name:
            raise ValueError(
                f"default_secret_name must be a non-empty string, got {default_secret_name!r}."
            )
        metadata["default_secret_name"] = default_secret_name
    if not required:
        metadata["optional"] = True
        return field(default=None, repr=False, kw_only=True, metadata=metadata)
    return field(repr=False, kw_only=True, metadata=metadata)


def is_secret(f: Field[Any]) -> bool:
    """Return True if *f* is marked as a secret in its metadata.

    Args:
        f: A dataclass field of the settings schema.

    Returns:
        True when the field's value must come from a secret backend and never
        from config.toml.
    """
    return bool(f.metadata.get("secret", False))


def is_optional_secret(f: Field[Any]) -> bool:
    """Return True if *f* is a secret declared with ``secret(required=False)``.

    Args:
        f: A dataclass field of the settings schema.

    Returns:
        True when the field is a secret that resolves to None, rather than
        failing, when no layer provides it.
    """
    return is_secret(f) and bool(f.metadata.get("optional", False))


def default_secret_name(f: Field[Any]) -> str | None:
    """Return *f*'s schema-declared backend storage name, if any.

    Args:
        f: A dataclass field of the settings schema.

    Returns:
        The ``default_secret_name`` metadata string, or None (the field
        name is then the default).
    """
    name = f.metadata.get("default_secret_name")
    return str(name) if name is not None else None
