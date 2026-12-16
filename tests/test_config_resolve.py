"""Unit tests for the precedence engine in config/resolve.py.

All tests pass an explicit config_path under tmp_path and run against the
fixed test objects (tests/_config_test_object.py), so nothing here touches the
real user config directory or depends on the repo's FIXME example fields.

# <template-only feature="secret_storage">
The test object declares no secret field. The resolver tests for secret
fields are in test_config_secrets.py, which ships only with the
secret_storage feature.
# </template-only>
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from python_repo_template.config import resolve
from python_repo_template.config.resolve import PROFILE_ENV, resolve_settings
from python_repo_template.config.schema import CLI_NAME, ENV_PREFIX, ConfigError
from tests._config_test_object import ConfigTestObject

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strip all of this package's env vars so each test controls every layer."""
    for key in list(os.environ):
        if key.startswith(ENV_PREFIX):
            monkeypatch.delenv(key)


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    return tmp_path / "config.toml"


def _resolve(config_path: Path, **kwargs: Any) -> ConfigTestObject:
    """Resolve the test object."""
    result: ConfigTestObject = resolve_settings(ConfigTestObject, config_path=config_path, **kwargs)
    return result


def _write(config_path: Path, text: str) -> None:
    config_path.write_text(text, encoding="utf-8")


# --- zero-file paths -----------------------------------------------------------------


def test_env_only_run_with_no_file(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    """CI/headless: env vars alone produce a working run; defaults fill the rest."""
    monkeypatch.setenv(ENV_PREFIX + "NAME", "from-env")
    settings = _resolve(config_path)
    assert settings.name == "from-env"
    assert settings.count == 3
    assert settings.ratio == 0.5
    assert settings.flag is False
    assert settings.tags == []


def test_missing_required_is_actionable(config_path: Path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        _resolve(config_path)
    message = str(excinfo.value)
    assert "name" in message
    assert ENV_PREFIX + "NAME" in message
    assert f"{CLI_NAME} init" in message
    assert str(config_path) in message


@pytest.mark.parametrize(
    ("text", "kwargs", "command"),
    [
        ("count = 7\n", {}, f"'{CLI_NAME} set name <value>'"),
        ("[profiles.a]\n", {"profile": "a"}, f"'{CLI_NAME} set name <value> --profile a'"),
    ],
    ids=["top-level", "profile"],
)
def test_missing_with_a_config_file_names_set_not_init(
    config_path: Path, text: str, kwargs: dict[str, Any], command: str
) -> None:
    """init refuses an existing config, so the error names the command that works."""
    _write(config_path, text)
    with pytest.raises(ConfigError) as excinfo:
        _resolve(config_path, **kwargs)
    message = str(excinfo.value)
    assert command in message
    assert ENV_PREFIX + "NAME" in message
    assert f"{CLI_NAME} init" not in message


# --- precedence ----------------------------------------------------------------------


def test_precedence_across_all_layers(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    """Peel layers off one by one; the next one down must win each time."""
    _write(
        config_path,
        """
        name = "top"
        default_profile = "a"

        [profiles.a]
        name = "prof"
        """,
    )

    monkeypatch.setenv(ENV_PREFIX + "NAME", "env")
    assert _resolve(config_path, overrides={"name": "ovr"}).name == "ovr"
    assert _resolve(config_path).name == "env"

    monkeypatch.delenv(ENV_PREFIX + "NAME")
    assert _resolve(config_path).name == "prof"

    _write(config_path, 'name = "top"\n')
    assert _resolve(config_path).name == "top"


def test_profile_values_override_top_level_fallbacks(config_path: Path) -> None:
    _write(
        config_path,
        """
        name = "top"
        count = 1

        [profiles.a]
        count = 2
        """,
    )
    settings = _resolve(config_path, profile="a")
    assert settings.name == "top"  # top-level fallback still applies
    assert settings.count == 2  # profile wins where both define a value


def test_override_type_is_checked(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    monkeypatch.setenv(ENV_PREFIX + "NAME", "n")
    with pytest.raises(ConfigError, match="'count' in overrides"):
        _resolve(config_path, overrides={"count": "not-an-int"})


# --- profile selection ---------------------------------------------------------------


def test_profile_selection_order(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    _write(
        config_path,
        """
        default_profile = "c"

        [profiles.a]
        name = "from-a"
        [profiles.b]
        name = "from-b"
        [profiles.c]
        name = "from-c"
        """,
    )
    monkeypatch.setenv(PROFILE_ENV, "b")
    assert _resolve(config_path, profile="a").name == "from-a"  # arg beats env
    assert _resolve(config_path).name == "from-b"  # env beats default_profile
    monkeypatch.delenv(PROFILE_ENV)
    assert _resolve(config_path).name == "from-c"  # default_profile last


def test_unknown_profile_lists_available(config_path: Path) -> None:
    _write(config_path, '[profiles.a]\nname = "x"\n')
    with pytest.raises(ConfigError, match=r"Profile 'zz' not found.*a"):
        _resolve(config_path, profile="zz")


@pytest.mark.regression
def test_profiles_defined_but_none_selected_names_the_fix(config_path: Path) -> None:
    """Profiles exist but none is selected: the error says so, not just "missing"."""
    _write(config_path, '[profiles.b]\nname = "x"\n[profiles.a]\nname = "y"\n')
    with pytest.raises(ConfigError) as excinfo:
        _resolve(config_path)
    message = str(excinfo.value)
    assert "No profile selected" in message
    assert f"Profiles defined in {config_path}: a, b" in message
    assert "--profile" in message
    assert PROFILE_ENV in message
    assert f"{CLI_NAME} use" in message


def test_profile_requested_but_no_file(config_path: Path) -> None:
    with pytest.raises(ConfigError, match="no config file exists"):
        _resolve(config_path, profile="a")


# --- env-var coercion ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("env_name", "raw", "field_name", "expected"),
    [
        ("COUNT", "7", "count", 7),
        ("RATIO", "0.25", "ratio", 0.25),
        ("FLAG", "TRUE", "flag", True),
        ("FLAG", "false", "flag", False),
        ("TAGS", "a, b ,c", "tags", ["a", "b", "c"]),
        ("TAGS", "", "tags", []),
    ],
)
def test_env_coercion(
    monkeypatch: pytest.MonkeyPatch,
    config_path: Path,
    env_name: str,
    raw: str,
    field_name: str,
    expected: object,
) -> None:
    monkeypatch.setenv(ENV_PREFIX + "NAME", "n")
    monkeypatch.setenv(ENV_PREFIX + env_name, raw)
    assert getattr(_resolve(config_path), field_name) == expected


@pytest.mark.parametrize(
    ("env_name", "raw", "match"),
    [
        ("COUNT", "seven", "must be an integer"),
        ("RATIO", "fast", "must be a number"),
        ("FLAG", "yes", "must be 'true' or 'false'"),
    ],
)
def test_env_coercion_failures(
    monkeypatch: pytest.MonkeyPatch,
    config_path: Path,
    env_name: str,
    raw: str,
    match: str,
) -> None:
    monkeypatch.setenv(ENV_PREFIX + "NAME", "n")
    monkeypatch.setenv(ENV_PREFIX + env_name, raw)
    with pytest.raises(ConfigError, match=match):
        _resolve(config_path)


# --- file value typing ---------------------------------------------------------------


def test_file_type_mismatch_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, config_path: Path
) -> None:
    monkeypatch.setenv(ENV_PREFIX + "NAME", "n")
    _write(config_path, 'count = "seven"\n')
    with pytest.raises(ConfigError, match="'count' in the top level"):
        _resolve(config_path)


def test_file_bool_does_not_satisfy_int(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    monkeypatch.setenv(ENV_PREFIX + "NAME", "n")
    _write(config_path, "count = true\n")
    with pytest.raises(ConfigError, match="'count' in the top level"):
        _resolve(config_path)


def test_file_int_fills_float_field(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    monkeypatch.setenv(ENV_PREFIX + "NAME", "n")
    _write(config_path, "ratio = 1\n")
    settings = _resolve(config_path)
    assert settings.ratio == 1.0
    assert isinstance(settings.ratio, float)


# --- inspect_settings ----------------------------------------------------------------


def test_inspect_reports_missing_value_and_resolves_the_rest(config_path: Path) -> None:
    _write(config_path, "count = 7\n")
    report = resolve.inspect_settings(ConfigTestObject, config_path=config_path)
    assert report.values == {"count": 7, "ratio": 0.5, "flag": False, "tags": []}
    assert report.sources["name"] == resolve.MISSING
    assert report.sources["count"] == "file:top-level"
    assert report.sources["ratio"] == "default"
    assert len(report.problems) == 1
    assert "Missing required configuration value(s): name" in report.problems[0]


def test_inspect_reports_every_problem_in_order(
    monkeypatch: pytest.MonkeyPatch, config_path: Path
) -> None:
    _write(config_path, 'name = "n"\ncount = "seven"\nnmae = "typo"\n')
    monkeypatch.setenv(ENV_PREFIX + "FLAG", "maybe")
    report = resolve.inspect_settings(ConfigTestObject, config_path=config_path)
    assert report.values == {"name": "n", "ratio": 0.5, "tags": []}
    assert report.sources["count"] == resolve.ERROR
    assert report.sources["flag"] == resolve.ERROR
    assert len(report.problems) == 3
    assert "Unknown key 'nmae'" in report.problems[0]
    assert "'count'" in report.problems[1]
    assert f"{ENV_PREFIX}FLAG must be 'true' or 'false'" in report.problems[2]


def test_inspect_of_valid_config_matches_load(config_path: Path) -> None:
    _write(config_path, 'name = "n"\ncount = 7\n')
    report = resolve.inspect_settings(ConfigTestObject, config_path=config_path)
    assert report.problems == []
    assert ConfigTestObject(**report.values) == _resolve(config_path)


@pytest.mark.parametrize(
    ("text", "kwargs", "match"),
    [
        ("name = ", {}, "Malformed TOML"),
        ('profiles = "oops"\n', {}, r"'profiles'.*must be a table"),
        ("[profiles.a]\n", {"profile": "b"}, "Profile 'b' not found"),
    ],
    ids=["malformed-toml", "malformed-profiles", "unknown-profile"],
)
def test_inspect_raises_when_nothing_can_resolve(
    config_path: Path, text: str, kwargs: dict[str, Any], match: str
) -> None:
    _write(config_path, text)
    with pytest.raises(ConfigError, match=match):
        resolve.inspect_settings(ConfigTestObject, config_path=config_path, **kwargs)


def test_load_still_raises_at_first_problem(config_path: Path) -> None:
    """Loading stays strict: the first problem raises, with its own message."""
    _write(config_path, 'name = "n"\ncount = "seven"\nnmae = "typo"\n')
    with pytest.raises(ConfigError, match="Unknown key 'nmae'") as excinfo:
        _resolve(config_path)
    assert "'count'" not in str(excinfo.value)


# --- public entry point --------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.smoke
def test_load_settings_env_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """load_settings() works against the real schema with env vars alone.

    Generic over the schema so it keeps passing when downstream repos replace
    the FIXME example fields.
    """
    from dataclasses import fields
    from typing import get_type_hints

    from python_repo_template.config import Settings, load_settings
    from python_repo_template.config.paths import CONFIG_DIR_ENV
    from python_repo_template.config.schema import is_required

    monkeypatch.setenv(CONFIG_DIR_ENV, str(tmp_path))
    dummies = {str: "x", int: "1", float: "1.0", bool: "true"}
    hints = get_type_hints(Settings)
    for f in fields(Settings):
        if is_required(f):
            monkeypatch.setenv(ENV_PREFIX + f.name.upper(), dummies.get(hints[f.name], "x"))
    assert isinstance(load_settings(), Settings)
