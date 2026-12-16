"""The shared settings test object for the config unit tests.

The resolver engine is generic over any dataclass following the schema
conventions (see src/python_repo_template/config/schema.py). Tests run it
against :class:`ConfigTestObject` instead of the real ``Settings`` so they
stay green when a downstream repo replaces the FIXME example fields.
# <template-only feature="secret_storage">

:class:`ConfigTestObject` declares no secret field. The test objects that
declare secrets are in tests/_secret_test_objects.py, which ships only with
the secret_storage feature.
# </template-only>
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ConfigTestObject:
    """Schema exercising every supported field type."""

    name: str = field(metadata={"help": "Required plain string"})
    count: int = field(default=3, metadata={"help": "Defaulted int"})
    ratio: float = field(default=0.5, metadata={"help": "Defaulted float"})
    flag: bool = field(default=False, metadata={"help": "Defaulted bool"})
    tags: list[str] = field(default_factory=list, metadata={"help": "Defaulted list"})
