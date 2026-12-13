"""Unit tests for scripts/github_settings.py.

GitHub is replaced by a fake that records every call and answers from a table. Nothing runs
``gh`` and nothing reaches the network.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "github_settings.py"
GIT = shutil.which("git") or "git"


def _load_script() -> ModuleType:
    """Load scripts/github_settings.py as a module.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("github_settings", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gs = _load_script()

Key = tuple[str, str]


class FakeGh:
    """Stands in for ``Gh``: records calls, answers from a table, raises for listed keys."""

    def __init__(
        self,
        responses: dict[Key, Any] | None = None,
        errors: dict[Key, int] | None = None,
    ) -> None:
        self.responses = responses or {}
        self.errors = errors or {}
        self.calls: list[tuple[str, str, Any]] = []

    def api(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        key = (method, path)
        if key in self.errors:
            raise gs.GhError(f"gh: failed (HTTP {self.errors[key]})", status=self.errors[key])
        return self.responses.get(key)

    def body_of(self, method: str, path: str) -> Any:
        for call_method, call_path, body in self.calls:
            if (call_method, call_path) == (method, path):
                return body
        raise AssertionError(f"no {method} {path} call")

    def count(self, method: str, path: str) -> int:
        return sum(1 for call in self.calls if call[:2] == (method, path))


@pytest.fixture(autouse=True)
def _isolated_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"):
        monkeypatch.delenv(key, raising=False)
    gitconfig = tmp_path_factory.mktemp("home") / "gitconfig"
    gitconfig.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))


def make_repo(path: Path, origin: str | None) -> Path:
    """A git repo at ``path`` with the given origin URL, or none."""
    subprocess.run([GIT, "init", "-q", str(path)], check=True)  # noqa: S603
    if origin is not None:
        subprocess.run(  # noqa: S603
            [GIT, "-C", str(path), "remote", "add", "origin", origin], check=True
        )
    return path


def a_repo(**overrides: Any) -> Any:
    """A ``Repo`` for o/r, public by default."""
    values: dict[str, Any] = {
        "full_name": "o/r",
        "owner": "o",
        "owner_type": "User",
        "private": False,
        "plan_has_rulesets": True,
    }
    values.update(overrides)
    return gs.Repo(**values)


def by_name(rulesets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index rulesets by name."""
    return {ruleset["name"]: ruleset for ruleset in rulesets}


def required_contexts(ruleset: dict[str, Any]) -> list[str]:
    """The status check names a ruleset requires."""
    for rule in ruleset["rules"]:
        if rule["type"] == "required_status_checks":
            checks = rule["parameters"]["required_status_checks"]
            return [check["context"] for check in checks]
    return []


def test_find_gh_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gs.shutil, "which", lambda name: None)
    with pytest.raises(gs.SettingsError, match="not installed"):
        gs.find_gh()


def test_find_gh_not_logged_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gs.shutil, "which", lambda name: "/bin/gh")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "not logged in")

    monkeypatch.setattr(gs.subprocess, "run", fake_run)
    with pytest.raises(gs.SettingsError, match="gh auth login"):
        gs.find_gh()


def test_find_gh_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gs.shutil, "which", lambda name: "/bin/gh")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(gs.subprocess, "run", fake_run)
    assert isinstance(gs.find_gh(), gs.Gh)


def test_gh_api_sends_body_and_parses_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["args"] = args
        seen["input"] = kwargs.get("input")
        return subprocess.CompletedProcess(args, 0, '{"a": 1}', "")

    monkeypatch.setattr(gs.subprocess, "run", fake_run)
    result = gs.Gh("gh").api("PATCH", "/repos/o/r", {"x": True})
    assert result == {"a": 1}
    assert seen["args"] == ["gh", "api", "-X", "PATCH", "/repos/o/r", "--input", "-"]
    assert seen["input"] == '{"x": true}'


def test_gh_api_empty_reply_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(gs.subprocess, "run", fake_run)
    assert gs.Gh("gh").api("PUT", "/repos/o/r/vulnerability-alerts") is None


def test_gh_api_error_carries_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "gh: Not Found (HTTP 404)\n")

    monkeypatch.setattr(gs.subprocess, "run", fake_run)
    with pytest.raises(gs.GhError) as info:
        gs.Gh("gh").api("GET", "/repos/o/r")
    assert info.value.status == 404


@pytest.mark.parametrize(
    "url", ["git@github.com:o/r.git", "https://github.com/o/r", "https://github.com/o/r.git"]
)
def test_resolve_repo_reads_origin(tmp_path: Path, url: str) -> None:
    repo = make_repo(tmp_path / "repo", url)
    assert gs.resolve_repo(repo) == "o/r"


def test_resolve_repo_refuses_other_hosts_without_the_url(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo", "https://git.example.com/secret-team/secret-repo.git")
    with pytest.raises(gs.SettingsError) as info:
        gs.resolve_repo(repo)
    assert "github.com" in str(info.value)
    assert "secret" not in str(info.value)
    assert "example.com" not in str(info.value)


def test_resolve_repo_refuses_missing_origin(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo", None)
    with pytest.raises(gs.SettingsError, match="origin"):
        gs.resolve_repo(repo)


def test_read_repo_not_found_says_push_first() -> None:
    gh = FakeGh(errors={("GET", "/repos/o/r"): 404})
    with pytest.raises(gs.SettingsError, match="Push the repo first"):
        gs.read_repo(gh, "o/r")


def test_read_repo_refuses_without_admin() -> None:
    body = {"private": False, "owner": {"login": "o", "type": "User"}, "permissions": {}}
    gh = FakeGh({("GET", "/repos/o/r"): body})
    with pytest.raises(gs.SettingsError, match="admin"):
        gs.read_repo(gh, "o/r")


def test_read_repo_private_free_has_no_rulesets() -> None:
    body = {
        "private": True,
        "owner": {"login": "o", "type": "User"},
        "permissions": {"admin": True},
    }
    gh = FakeGh({("GET", "/repos/o/r"): body, ("GET", "/users/o"): {"plan": {"name": "free"}}})
    repo = gs.read_repo(gh, "o/r")
    assert repo.private is True
    assert repo.plan_has_rulesets is False


def test_read_repo_private_paid_org_has_rulesets() -> None:
    body = {
        "private": True,
        "owner": {"login": "o", "type": "Organization"},
        "permissions": {"admin": True},
    }
    gh = FakeGh({("GET", "/repos/o/r"): body, ("GET", "/orgs/o"): {"plan": {"name": "team"}}})
    assert gs.read_repo(gh, "o/r").plan_has_rulesets is True


def test_read_repo_public_has_rulesets_without_plan_lookup() -> None:
    body = {
        "private": False,
        "owner": {"login": "o", "type": "User"},
        "permissions": {"admin": True},
    }
    gh = FakeGh({("GET", "/repos/o/r"): body})
    repo = gs.read_repo(gh, "o/r")
    assert repo.plan_has_rulesets is True
    assert repo.owner_type == "User"


def test_ensure_security_updates_turns_both_on() -> None:
    gh = FakeGh(
        errors={
            ("GET", "/repos/o/r/vulnerability-alerts"): 404,
            ("GET", "/repos/o/r/automated-security-fixes"): 404,
        }
    )
    lines = gs.ensure_security_updates(gh, a_repo())
    assert len(lines) == 2
    assert ("PUT", "/repos/o/r/vulnerability-alerts", None) in gh.calls
    assert ("PUT", "/repos/o/r/automated-security-fixes", None) in gh.calls
    puts = [call[1] for call in gh.calls if call[0] == "PUT"]
    assert puts == ["/repos/o/r/vulnerability-alerts", "/repos/o/r/automated-security-fixes"]


def test_ensure_security_updates_changes_nothing_when_on() -> None:
    gh = FakeGh({("GET", "/repos/o/r/automated-security-fixes"): {"enabled": True}})
    assert gs.ensure_security_updates(gh, a_repo()) == []
    assert not [call for call in gh.calls if call[0] == "PUT"]


def test_ensure_security_updates_turns_on_fixes_reported_disabled() -> None:
    gh = FakeGh({("GET", "/repos/o/r/automated-security-fixes"): {"enabled": False}})
    lines = gs.ensure_security_updates(gh, a_repo())
    assert len(lines) == 1
    assert gh.count("PUT", "/repos/o/r/automated-security-fixes") == 1


def test_ensure_security_updates_passes_other_errors_up() -> None:
    gh = FakeGh(errors={("GET", "/repos/o/r/vulnerability-alerts"): 500})
    with pytest.raises(gs.GhError):
        gs.ensure_security_updates(gh, a_repo())


def test_ensure_merge_methods_allows_squash_and_merge_commits() -> None:
    gh = FakeGh({("GET", "/repos/o/r"): {"allow_squash_merge": False, "allow_merge_commit": True}})
    lines = gs.ensure_merge_methods(gh, a_repo())
    assert len(lines) == 1
    assert gh.body_of("PATCH", "/repos/o/r") == {
        "allow_squash_merge": True,
        "allow_merge_commit": True,
    }


def test_ensure_merge_methods_changes_nothing_when_allowed() -> None:
    gh = FakeGh({("GET", "/repos/o/r"): {"allow_squash_merge": True, "allow_merge_commit": True}})
    assert gs.ensure_merge_methods(gh, a_repo()) == []
    assert gh.count("PATCH", "/repos/o/r") == 0


def test_desired_rulesets_without_app_skips_tag_creation() -> None:
    names = [r["name"] for r in gs.desired_rulesets(None)]
    assert names == [
        "security-automerge: main",
        "security-automerge: develop",
        "security-automerge: tag protect",
    ]


def test_desired_rulesets_branch_rules() -> None:
    rulesets = by_name(gs.desired_rulesets(7))
    for branch in ("main", "develop"):
        ruleset = rulesets[f"security-automerge: {branch}"]
        assert ruleset["target"] == "branch"
        assert ruleset["enforcement"] == "active"
        assert ruleset["conditions"]["ref_name"]["include"] == [f"refs/heads/{branch}"]
        assert ruleset["bypass_actors"] == [
            {"actor_type": "RepositoryRole", "actor_id": 5, "bypass_mode": "always"}
        ]
        assert {r["type"] for r in ruleset["rules"]} == {"pull_request", "required_status_checks"}
        assert required_contexts(ruleset) == ["CI summary"]
        pull = next(r for r in ruleset["rules"] if r["type"] == "pull_request")
        assert pull["parameters"]["required_approving_review_count"] == 0
        checks = next(r for r in ruleset["rules"] if r["type"] == "required_status_checks")
        assert checks["parameters"]["strict_required_status_checks_policy"] is False


def test_desired_rulesets_tags() -> None:
    rulesets = by_name(gs.desired_rulesets(7))
    create = rulesets["security-automerge: tag create"]
    assert create["target"] == "tag"
    assert create["conditions"]["ref_name"]["include"] == ["refs/tags/v*"]
    assert {(a["actor_type"], a["actor_id"]) for a in create["bypass_actors"]} == {
        ("RepositoryRole", 5),
        ("Integration", 7),
    }
    assert {r["type"] for r in create["rules"]} == {"creation"}
    protect = rulesets["security-automerge: tag protect"]
    assert protect["conditions"]["ref_name"]["include"] == ["refs/tags/v*"]
    assert {r["type"] for r in protect["rules"]} == {"update", "deletion"}
    assert protect["bypass_actors"] == []


def test_ensure_rulesets_creates_only_missing_and_leaves_others() -> None:
    existing = [{"id": 1, "name": "security-automerge: main"}, {"id": 2, "name": "someone else's"}]
    gh = FakeGh({("GET", "/repos/o/r/rulesets"): existing})
    lines = gs.ensure_rulesets(gh, a_repo(), 7)
    posted = [body["name"] for method, _, body in gh.calls if method == "POST"]
    assert posted == [
        "security-automerge: develop",
        "security-automerge: tag create",
        "security-automerge: tag protect",
    ]
    assert len(lines) == 3
    assert not [call for call in gh.calls if call[0] in ("PUT", "DELETE", "PATCH")]


def test_ensure_rulesets_changes_nothing_when_all_exist() -> None:
    existing = [{"id": i, "name": r["name"]} for i, r in enumerate(gs.desired_rulesets(7))]
    gh = FakeGh({("GET", "/repos/o/r/rulesets"): existing})
    assert gs.ensure_rulesets(gh, a_repo(), 7) == []


def test_ensure_rulesets_skips_without_rulesets_and_says_so() -> None:
    gh = FakeGh()
    lines = gs.ensure_rulesets(gh, a_repo(private=True, plan_has_rulesets=False), None)
    assert len(lines) == 1
    assert "skipped" in lines[0]
    assert gh.calls == []


def test_main_prints_a_loud_error_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse() -> Any:
        raise gs.SettingsError("gh is not installed")

    monkeypatch.setattr(gs, "find_gh", refuse)
    assert gs.main([]) == 1
    assert capsys.readouterr().err.startswith("ERROR: GitHub settings not applied:")


def test_main_prints_each_change(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gs, "find_gh", lambda: FakeGh())
    monkeypatch.setattr(gs, "resolve_repo", lambda cwd: "o/r")
    monkeypatch.setattr(gs, "read_repo", lambda gh, name: a_repo())
    monkeypatch.setattr(gs, "ensure_security_updates", lambda gh, repo: ["turned on alerts"])
    monkeypatch.setattr(gs, "ensure_merge_methods", lambda gh, repo: [])
    monkeypatch.setattr(gs, "ensure_rulesets", lambda gh, repo, app_id: ["created ruleset x"])
    assert gs.main([]) == 0
    out = capsys.readouterr().out
    assert "turned on alerts" in out
    assert "created ruleset x" in out


def test_main_says_when_nothing_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gs, "find_gh", lambda: FakeGh())
    monkeypatch.setattr(gs, "resolve_repo", lambda cwd: "o/r")
    monkeypatch.setattr(gs, "read_repo", lambda gh, name: a_repo())
    monkeypatch.setattr(gs, "ensure_security_updates", lambda gh, repo: [])
    monkeypatch.setattr(gs, "ensure_merge_methods", lambda gh, repo: [])
    monkeypatch.setattr(gs, "ensure_rulesets", lambda gh, repo, app_id: [])
    assert gs.main([]) == 0
    assert "GitHub settings already match" in capsys.readouterr().out
