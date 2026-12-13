"""Make the GitHub repo match what automatic security merges need.

Run it with your own ``gh`` login, from the project's git checkout:

    uv run scripts/github_settings.py

What it does, and prints one line for each change it makes:
    1. Turns on Dependabot alerts and Dependabot security updates.
    2. Allows squash merges and merge commits.
    3. Creates the rulesets it owns, found by name, if they are missing. Other rulesets are
       left alone. Private repos on GitHub Free have no rulesets, so it skips them and says so.

It exits 0 when done. It exits 1 with an ERROR line on stderr when it cannot finish: ``gh``
missing or logged out, the repo not on GitHub yet, or a login without admin rights.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CLIENT_ID_VAR = "RELEASE_APP_CLIENT_ID"
KEY_SECRET = "RELEASE_APP_PRIVATE_KEY"  # noqa: S105  (the name of a secret, not a secret)
CHECK_NAME = "CI summary"
# GitHub's built-in "Admin" repository role. The id is community-documented, not official.
ADMIN_ROLE_ID = 5
RULESET_PREFIX = "security-automerge"

_HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")
_GITHUB_REMOTE = re.compile(
    r"^(?:git@github\.com:|(?:https?|ssh|git)://(?:[^@/]+@)?github\.com(?::\d+)?/)"
    r"(?P<owner>[^/\s]+)/(?P<name>[^/\s]+?)(?:\.git)?/?$"
)


class SettingsError(Exception):
    """The settings could not be applied; the message says why."""


class GhError(SettingsError):
    """A ``gh`` command failed.

    Attributes:
        status: The HTTP status in ``gh``'s error text, or None when it shows none.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        """Keep the message and the HTTP status.

        Args:
            message: What ``gh`` said.
            status: The HTTP status, when known.
        """
        super().__init__(message)
        self.status = status


class Gh:
    """The ``gh`` command line tool."""

    def __init__(self, exe: str) -> None:
        """Remember where ``gh`` is.

        Args:
            exe: Path to the ``gh`` program.
        """
        self.exe = exe

    def run(self, *args: str, stdin: str | None = None) -> str:
        """Run ``gh`` and return what it printed.

        Args:
            *args: Arguments after ``gh``.
            stdin: Text to send on standard input.

        Returns:
            Standard output.

        Raises:
            GhError: When ``gh`` exits non-zero.
        """
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [self.exe, *args], input=stdin, capture_output=True, text=True, check=False
        )
        if proc.returncode != 0:
            text = (proc.stderr or proc.stdout).strip()
            found = _HTTP_STATUS.search(text)
            raise GhError(text, int(found.group(1)) if found else None)
        return proc.stdout

    def api(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        """Call the GitHub API.

        Args:
            method: HTTP method.
            path: API path, such as ``/repos/o/r``.
            body: JSON body to send, if any.

        Returns:
            The decoded JSON reply, or None when the reply is empty.

        Raises:
            GhError: When the call fails; ``status`` holds the HTTP status.
        """
        args = ["api", "-X", method, path]
        if body is not None:
            args += ["--input", "-"]
        out = self.run(*args, stdin=None if body is None else json.dumps(body))
        return json.loads(out) if out.strip() else None


def find_gh() -> Gh:
    """Find ``gh`` and check that it is logged in.

    Returns:
        A ready ``Gh``.

    Raises:
        SettingsError: When ``gh`` is missing or not logged in.
    """
    exe = shutil.which("gh")
    if exe is None:
        raise SettingsError(
            "gh is not installed. Install the GitHub CLI from https://cli.github.com"
        )
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [exe, "auth", "status"], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise SettingsError("gh is not logged in: run 'gh auth login' first")
    return Gh(exe)


def resolve_repo(cwd: Path) -> str:
    """Read ``owner/name`` from the ``origin`` remote of the repo at ``cwd``.

    Args:
        cwd: A directory inside the git checkout.

    Returns:
        The repo as ``owner/name``.

    Raises:
        SettingsError: When there is no origin, or it is not on github.com. The URL is never
            printed, as it may name private hosts or people.
    """
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [git, "-C", str(cwd), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SettingsError("this git repo has no 'origin' remote")
    found = _GITHUB_REMOTE.match(proc.stdout.strip())
    if found is None:
        raise SettingsError("the 'origin' remote is not a github.com repo")
    return f"{found.group('owner')}/{found.group('name')}"


@dataclass(frozen=True)
class Repo:
    """The facts about the repo that the settings depend on.

    Attributes:
        full_name: ``owner/name``.
        owner: The owner's login.
        owner_type: ``User`` or ``Organization``.
        private: Whether the repo is private.
        plan_has_rulesets: Whether rulesets work for this repo.
    """

    full_name: str
    owner: str
    owner_type: str
    private: bool
    plan_has_rulesets: bool


def read_repo(gh: Gh, full_name: str) -> Repo:
    """Read the repo from GitHub and check the login may change it.

    Args:
        gh: The GitHub client.
        full_name: ``owner/name``.

    Returns:
        The repo facts.

    Raises:
        SettingsError: When the repo is not on GitHub or the login lacks admin rights.
    """
    try:
        data = gh.api("GET", f"/repos/{full_name}")
    except GhError as err:
        if err.status == 404:
            raise SettingsError(
                f"{full_name} not found on GitHub. Push the repo first, then run this again."
            ) from err
        raise
    if not (data.get("permissions") or {}).get("admin"):
        raise SettingsError(f"your gh login needs admin rights on {full_name}")
    owner = data["owner"]["login"]
    owner_type = data["owner"]["type"]
    private = bool(data["private"])
    has_rulesets = (not private) or _plan_name(gh, owner, owner_type) != "free"
    return Repo(full_name, owner, owner_type, private, has_rulesets)


def _plan_name(gh: Gh, owner: str, owner_type: str) -> str:
    """The owner's GitHub plan name, lower case; ``free`` when it cannot be read.

    Args:
        gh: The GitHub client.
        owner: The owner's login.
        owner_type: ``User`` or ``Organization``.

    Returns:
        The plan name.
    """
    path = f"/orgs/{owner}" if owner_type == "Organization" else f"/users/{owner}"
    try:
        data = gh.api("GET", path)
    except GhError:
        return "free"
    name = ((data or {}).get("plan") or {}).get("name")
    return str(name).lower() if name else "free"


def _is_on(gh: Gh, path: str) -> bool:
    """Whether a GitHub switch is on: 404 means off, so does ``{"enabled": false}``.

    Args:
        gh: The GitHub client.
        path: The API path of the switch.

    Returns:
        True when on.

    Raises:
        GhError: For any failure other than 404.
    """
    try:
        data = gh.api("GET", path)
    except GhError as err:
        if err.status == 404:
            return False
        raise
    return not (isinstance(data, dict) and data.get("enabled") is False)


def ensure_security_updates(gh: Gh, repo: Repo) -> list[str]:
    """Turn on Dependabot alerts, then Dependabot security updates.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        One line for each change made.
    """
    lines = []
    for path, what in (
        ("vulnerability-alerts", "Dependabot alerts"),
        ("automated-security-fixes", "Dependabot security updates"),
    ):
        url = f"/repos/{repo.full_name}/{path}"
        if not _is_on(gh, url):
            gh.api("PUT", url)
            lines.append(f"turned on {what}")
    return lines


def ensure_merge_methods(gh: Gh, repo: Repo) -> list[str]:
    """Allow squash merges and merge commits.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        One line for each change made.
    """
    data = gh.api("GET", f"/repos/{repo.full_name}") or {}
    if data.get("allow_squash_merge") and data.get("allow_merge_commit"):
        return []
    gh.api(
        "PATCH",
        f"/repos/{repo.full_name}",
        {"allow_squash_merge": True, "allow_merge_commit": True},
    )
    return ["allowed squash merges and merge commits"]


def _admin_bypass() -> dict[str, Any]:
    """The bypass entry that lets repo admins skip a ruleset.

    Returns:
        The bypass actor.
    """
    return {"actor_type": "RepositoryRole", "actor_id": ADMIN_ROLE_ID, "bypass_mode": "always"}


def _branch_ruleset(branch: str) -> dict[str, Any]:
    """A ruleset that needs a pull request and a passing CI summary for one branch.

    Args:
        branch: The branch name.

    Returns:
        The ruleset body.
    """
    return {
        "name": f"{RULESET_PREFIX}: {branch}",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
        "bypass_actors": [_admin_bypass()],
        "rules": [
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "dismiss_stale_reviews_on_push": False,
                    "require_code_owner_review": False,
                    "require_last_push_approval": False,
                    "required_review_thread_resolution": False,
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [{"context": CHECK_NAME}],
                },
            },
        ],
    }


def _tag_ruleset(name: str, rules: list[str], bypass: list[dict[str, Any]]) -> dict[str, Any]:
    """A ruleset for the ``v*`` tags.

    Args:
        name: The part of the name after the prefix.
        rules: The rule types to apply.
        bypass: Who may skip the ruleset.

    Returns:
        The ruleset body.
    """
    return {
        "name": f"{RULESET_PREFIX}: {name}",
        "target": "tag",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
        "bypass_actors": bypass,
        "rules": [{"type": rule} for rule in rules],
    }


def desired_rulesets(app_id: int | None) -> list[dict[str, Any]]:
    """The rulesets this script owns.

    Tag creation is limited to admins and the App, so it is left out until the App exists.
    Tag update and delete are a separate ruleset with no bypass, because an account exempt
    from a ruleset is exempt from every rule in it.

    Args:
        app_id: The release App's id, or None when there is no App yet.

    Returns:
        The ruleset bodies, in creation order.
    """
    rulesets = [_branch_ruleset("main"), _branch_ruleset("develop")]
    if app_id is not None:
        app = {"actor_type": "Integration", "actor_id": app_id, "bypass_mode": "always"}
        rulesets.append(_tag_ruleset("tag create", ["creation"], [_admin_bypass(), app]))
    rulesets.append(_tag_ruleset("tag protect", ["update", "deletion"], []))
    return rulesets


def ensure_rulesets(gh: Gh, repo: Repo, app_id: int | None) -> list[str]:
    """Create the rulesets that are missing; leave every other ruleset alone.

    Args:
        gh: The GitHub client.
        repo: The repo.
        app_id: The release App's id, or None when there is no App yet.

    Returns:
        One line for each change made.
    """
    if not repo.plan_has_rulesets:
        return ["rulesets skipped: private repos on GitHub Free have none"]
    path = f"/repos/{repo.full_name}/rulesets"
    existing = {item["name"] for item in gh.api("GET", path) or []}
    lines = []
    for ruleset in desired_rulesets(app_id):
        if ruleset["name"] not in existing:
            gh.api("POST", path, ruleset)
            lines.append(f"created ruleset '{ruleset['name']}'")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """Run the script.

    Args:
        argv: Command line arguments; none are used.

    Returns:
        0 when done, 1 after printing an error.
    """
    argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None).parse_args(
        argv
    )
    try:
        gh = find_gh()
        repo = read_repo(gh, resolve_repo(Path.cwd()))
        lines = ensure_security_updates(gh, repo)
        lines += ensure_merge_methods(gh, repo)
        lines += ensure_rulesets(gh, repo, None)
    except SettingsError as err:
        print(f"ERROR: GitHub settings not applied: {err}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    if not lines:
        print("GitHub settings already match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
