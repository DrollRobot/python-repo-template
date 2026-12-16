"""Settings test objects with secret fields, and the policy pin their tests use.

Ships only with the secret_storage feature, like every test that imports it.

- :class:`SecretTestObject` -- the fields of
  :class:`~tests._config_test_object.ConfigTestObject` plus a required secret.
- :class:`OptionalSecretTestObject` -- :class:`SecretTestObject` plus an
  optional secret, for the tests of ``secret(required=False)``.
- :func:`pin_prompt_policy` keeps the tests independent of the project's own
  ``CREDENTIAL_BACKEND``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

_SCHEMA_MODULE = "python_repo_template.config.schema"


@dataclass(frozen=True)
class SecretTestObject:
    """``ConfigTestObject``'s fields plus a required secret.

    Field order matches ConfigTestObject's so both objects prompt for the
    same non-secret values, in the same order, during ``init``.
    """

    name: str = field(metadata={"help": "Required plain string"})
    token: str = field(repr=False, metadata={"secret": True, "help": "Required secret"})
    count: int = field(default=3, metadata={"help": "Defaulted int"})
    ratio: float = field(default=0.5, metadata={"help": "Defaulted float"})
    flag: bool = field(default=False, metadata={"help": "Defaulted bool"})
    tags: list[str] = field(default_factory=list, metadata={"help": "Defaulted list"})


@dataclass(frozen=True)
class OptionalSecretTestObject:
    """:class:`SecretTestObject`'s fields plus an optional secret, ``extra``.

    ``extra`` comes right after ``token``, so ``init`` asks about the
    secrets in that order, after the same non-secret values.
    """

    name: str = field(metadata={"help": "Required plain string"})
    token: str = field(repr=False, metadata={"secret": True, "help": "Required secret"})
    extra: str | None = field(
        default=None,
        repr=False,
        metadata={"secret": True, "optional": True, "help": "Optional secret"},
    )
    count: int = field(default=3, metadata={"help": "Defaulted int"})
    ratio: float = field(default=0.5, metadata={"help": "Defaulted float"})
    flag: bool = field(default=False, metadata={"help": "Defaulted bool"})
    tags: list[str] = field(default_factory=list, metadata={"help": "Defaulted list"})


def pin_prompt_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the schema's ``CREDENTIAL_BACKEND`` policy to ``"prompt"``.

    ``CREDENTIAL_BACKEND`` is the project's own constant, and every legal value
    changes what the config system does: a backend name sends secret lookups
    to that real store, and ``"none"`` drops the reserved backend keys and the
    secret commands. The secret tests call this from an autouse fixture so
    they test the code, not the project's choice. ``"prompt"`` (no default
    backend) is the shipped value. Tests of another policy set it themselves,
    inside the test body, and still win.

    Args:
        monkeypatch: The test's monkeypatch fixture.
    """
    monkeypatch.setattr(f"{_SCHEMA_MODULE}.CREDENTIAL_BACKEND", "prompt")
