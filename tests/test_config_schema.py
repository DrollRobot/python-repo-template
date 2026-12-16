"""Unit tests for the Settings schema conventions in config/schema.py.

These tests are generic over the schema: they iterate dataclasses.fields()
rather than naming specific options, so they keep passing when a downstream
repo replaces the FIXME example fields with its own.
# <template-only feature="secret_storage">

The tests of secret fields are in test_secret_fields.py, and the check that
CREDENTIAL_BACKEND names a real policy or backend is in
test_config_secrets.py. Both ship only with the secret_storage feature.
# </template-only>
"""

from __future__ import annotations

from dataclasses import fields

import pytest

from python_repo_template.config import file as config_file
from python_repo_template.config import paths, resolve
from python_repo_template.config.schema import (
    Settings,
    field_default,
    field_help,
    is_required,
    option,
)

pytestmark = pytest.mark.unit


def test_field_names_avoid_reserved_keys() -> None:
    """Option names must not collide with reserved config.toml or env-var names."""
    reserved = config_file.RESERVED_TOP_LEVEL_KEYS | {
        "profile",  # PROFILE_ENV suffix
        "config_dir",  # CONFIG_DIR_ENV suffix
    }
    collisions = {f.name for f in fields(Settings)} & reserved
    assert not collisions


def test_option_rejects_both_default_forms() -> None:
    with pytest.raises(ValueError, match="not both"):
        option(help="h", default_value=1, default_factory=list)


def test_every_field_has_help_text() -> None:
    for f in fields(Settings):
        assert field_help(f), f"field {f.name!r} is missing help metadata"


def test_field_default_materializes_defaults_and_rejects_required() -> None:
    # <template-only feature="secret_storage">
    from python_repo_template.config.secret_fields import is_optional_secret

    # </template-only>
    for f in fields(Settings):
        if is_required(f):
            with pytest.raises(ValueError, match="required"):
                field_default(f)
        # <template-only feature="secret_storage">
        elif is_optional_secret(f):
            assert field_default(f) is None
        # </template-only>
        else:
            assert field_default(f) is not None


def test_env_names_are_derived_from_one_prefix() -> None:
    """The profile and config-dir env vars share the schema's prefix."""
    assert resolve.PROFILE_ENV.endswith("_PROFILE")
    assert paths.CONFIG_DIR_ENV.endswith("_CONFIG_DIR")
    prefix = resolve.PROFILE_ENV.removesuffix("PROFILE")
    assert paths.CONFIG_DIR_ENV.removesuffix("CONFIG_DIR") == prefix
