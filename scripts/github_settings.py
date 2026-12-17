"""Make the GitHub repo match what automatic security merges need.

Run it with your own ``gh`` login, from the project's git checkout:

    uv run scripts/github_settings.py

What it does, and prints one line for each change it makes:
    1. Turns on Dependabot alerts and Dependabot security updates.
    2. Allows squash merges and merge commits, and turns on Issues, where the workflow's
       failure notices go.
    3. Offers to register the GitHub App the release workflow signs in as, when the repo has
       none. It asks first, and only in a terminal. You click "Create" on one GitHub page and
       install the App on a second one. The App's private key goes straight into a repo
       secret and never touches the disk.
    4. Creates the rulesets it owns, found by name, if they are missing, and updates them
       when they differ from what it sets. Other rulesets are left alone. Private repos on
       GitHub Free have no rulesets, so it skips them and says so.

It exits 0 when done. It exits 1 with an ERROR line on stderr when it cannot finish: ``gh``
missing or logged out, the repo not on GitHub yet, a login without admin rights, or the GitHub
App missing and not registered in this run. It warns, and still exits 0, when the App is
registered but no longer installed on the repo.

Standard library only.
"""

from __future__ import annotations

import argparse
import hmac
import html
import http.server
import json
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CLIENT_ID_VAR = "RELEASE_APP_CLIENT_ID"
APP_ID_VAR = "RELEASE_APP_ID"
KEY_SECRET = "RELEASE_APP_PRIVATE_KEY"  # noqa: S105  (the name of a secret, not a secret)
CHECK_NAME = "CI summary"
# The GitHub Actions app: only a check it reports counts.
ACTIONS_APP_ID = 15368
# GitHub's built-in "Admin" repository role. The id is community-documented, not official.
ADMIN_ROLE_ID = 5
RULESET_PREFIX = "security-automerge"
PAGE_SIZE = 100

_HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")
_MANIFEST_CODE = re.compile(r"[A-Za-z0-9]+")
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
            GhError: When the call fails or the reply is not JSON; ``status`` holds the HTTP
                status when there is one.
        """
        args = ["api", "-X", method, path]
        if body is not None:
            args += ["--input", "-"]
        out = self.run(*args, stdin=None if body is None else json.dumps(body))
        if not out.strip():
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            # The reply may hold secrets, so the message never includes it.
            raise GhError("gh returned a reply that is not JSON") from None


def find_gh() -> Gh:
    """Find ``gh`` and check that it is logged in to github.com.

    Only github.com is asked about, so a logged-out login on another host does not matter.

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
        [exe, "auth", "status", "--hostname", "github.com"],
        capture_output=True,
        text=True,
        check=False,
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
        plan: The owner's plan name in lower case, or None when it could not be read.
    """

    full_name: str
    owner: str
    owner_type: str
    private: bool
    plan_has_rulesets: bool
    plan: str | None = None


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
    plan = _plan_name(gh, owner, owner_type)
    has_rulesets = (not private) or plan not in (None, "free")
    return Repo(full_name, owner, owner_type, private, has_rulesets, plan)


def _plan_name(gh: Gh, owner: str, owner_type: str) -> str | None:
    """The owner's GitHub plan name, lower case; None when GitHub does not show it.

    Args:
        gh: The GitHub client.
        owner: The owner's login.
        owner_type: ``User`` or ``Organization``.

    Returns:
        The plan name, or None when the owner is not found or shows no plan.

    Raises:
        GhError: For any failure other than 404.
    """
    path = f"/orgs/{owner}" if owner_type == "Organization" else f"/users/{owner}"
    try:
        data = gh.api("GET", path)
    except GhError as err:
        if err.status == 404:
            return None
        raise
    name = ((data or {}).get("plan") or {}).get("name")
    return str(name).lower() if name else None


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
        # The same call turns on the dependency graph, which Dependabot alerts need.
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


def ensure_issues(gh: Gh, repo: Repo) -> list[str]:
    """Turn on Issues: the workflow reports a failed run in an issue.

    With Issues off, GitHub refuses the issue and the failure goes unnoticed, since GitHub
    mails a failed run only to the account that started it: the App or Dependabot.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        One line for each change made.
    """
    data = gh.api("GET", f"/repos/{repo.full_name}") or {}
    if data.get("has_issues"):
        return []
    gh.api("PATCH", f"/repos/{repo.full_name}", {"has_issues": True})
    return ["turned on Issues, where failure notices go"]


def _pages(gh: Gh, path: str, key: str | None = None) -> list[Any]:
    """Read every page of a list endpoint.

    Args:
        gh: The GitHub client.
        path: The API path, without a query.
        key: The field holding the list when the reply is an object; None when the reply is
            the list itself.

    Returns:
        The items of all pages, in order.
    """
    items: list[Any] = []
    page = 1
    while True:
        data = gh.api("GET", f"{path}?per_page={PAGE_SIZE}&page={page}")
        batch = ((data or {}).get(key) or []) if key else (data or [])
        items += batch
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


@dataclass(frozen=True)
class AppInfo:
    """The release GitHub App as installed on a repo.

    Attributes:
        id: The App's numeric id.
        slug: The App's URL name.
        client_id: The App's client id.
    """

    id: int
    slug: str
    client_id: str


def _variable(gh: Gh, repo: Repo, name: str) -> str | None:
    """Read a repo Actions variable.

    Args:
        gh: The GitHub client.
        repo: The repo.
        name: The variable's name.

    Returns:
        The value, or None when the variable does not exist.

    Raises:
        GhError: For any failure other than 404.
    """
    try:
        data = gh.api("GET", f"/repos/{repo.full_name}/actions/variables/{name}")
    except GhError as err:
        if err.status == 404:
            return None
        raise
    value = (data or {}).get("value")
    return str(value) if value else None


def app_missing(gh: Gh, repo: Repo) -> list[str]:
    """The names the release workflow needs that the repo lacks.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        The missing names: the client id variable and the private key secret.
    """
    missing = []
    if _variable(gh, repo, CLIENT_ID_VAR) is None:
        missing.append(CLIENT_ID_VAR)
    # A 404 means absent; any 200 means present (the reply never holds the secret's value).
    if not _is_on(gh, f"/repos/{repo.full_name}/actions/secrets/{KEY_SECRET}"):
        missing.append(KEY_SECRET)
    return missing


def find_app(gh: Gh, repo: Repo, client_id: str) -> AppInfo | None:
    """Find the App with this client id among the installations that can see the repo owner.

    GitHub may leave ``client_id`` out of an installation. For those, the App's id is compared
    with the repo's ``RELEASE_APP_ID`` variable, which ``create_app`` stores.

    Args:
        gh: The GitHub client.
        repo: The repo.
        client_id: The App's client id.

    Returns:
        The App, or None when it is not installed.
    """
    if repo.owner_type == "Organization":
        path = f"/orgs/{repo.owner}/installations"
    else:
        path = "/user/installations"
    installs = _pages(gh, path, "installations")
    stored_id = None
    if any(not item.get("client_id") for item in installs):
        stored_id = _variable(gh, repo, APP_ID_VAR)
    for item in installs:
        item_client = item.get("client_id")
        if item_client == client_id or (
            not item_client and stored_id is not None and str(item.get("app_id")) == stored_id
        ):
            return AppInfo(int(item["app_id"]), str(item["app_slug"]), client_id)
    return None


def app_name(repo_name: str, suffix: str) -> str:
    """A name for the new App: at most 34 characters, letters, digits and hyphens.

    Args:
        repo_name: The repo's name.
        suffix: Six hex digits, so the name is unique.

    Returns:
        The App name.
    """
    clean = re.sub(r"[^A-Za-z0-9]+", "-", repo_name)[:19].strip("-")
    return f"{clean}-release-{suffix}"


def app_manifest(repo: Repo, redirect_url: str, name: str) -> dict[str, Any]:
    """The settings GitHub fills in when the maintainer creates the App.

    There is no ``workflows`` permission: the App cannot change workflow files.

    The webhook is off. GitHub still refuses a manifest whose ``hook_attributes`` has no
    ``url``, so it gets the repo's address. GitHub sends nothing there while the hook is off.

    Args:
        repo: The repo the App is for.
        redirect_url: Where GitHub sends the browser after "Create".
        name: The App's name.

    Returns:
        The manifest.
    """
    home = f"https://github.com/{repo.full_name}"
    return {
        "name": name,
        "url": home,
        "hook_attributes": {"url": home, "active": False},
        "redirect_url": redirect_url,
        "public": False,
        "default_permissions": {
            "contents": "write",
            "pull_requests": "write",
            "issues": "write",
            "checks": "read",
            "statuses": "read",
        },
    }


def receive_code(
    open_page: Callable[[str], object],
    post_url: str,
    manifest: dict[str, Any],
    timeout: float,
) -> str:
    """Send the maintainer to GitHub's App page and catch the code GitHub sends back.

    Serves ``127.0.0.1`` only, on a free port. The page it serves posts the manifest to
    ``post_url``; GitHub then redirects the browser to ``/done`` on this server. The
    manifest's ``redirect_url`` is replaced with that address. A request whose ``state`` is
    wrong, or whose ``Host`` header names anything but this address, is refused.

    Args:
        open_page: Opens a URL in the browser.
        post_url: GitHub's "new App" page.
        manifest: The App manifest.
        timeout: Seconds to wait for the code.

    Returns:
        The code GitHub sent back.

    Raises:
        SettingsError: When no code arrives in time.
    """
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}
    pages: dict[str, str] = {}
    # The Host header a request for this server carries, set once the port is known.
    own: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        """Answers the two requests this exchange needs."""

        def _send(self, status: int, text: str) -> None:
            """Answer with an HTML page.

            Args:
                status: The HTTP status.
                text: The page.
            """
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            """Serve the start page, or take the code GitHub sends back to ``/done``.

            Only a request for this server's own address is answered. A web page that
            points its own domain name at 127.0.0.1 sends that name instead, and is refused.
            """
            if self.headers.get("Host") != own["host"]:
                self._send(400, "<p>Bad request.</p>")
                return
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/":
                self._send(200, pages["start"])
                return
            got_state = query.get("state", [""])[0]
            code = query.get("code", [""])[0]
            if (
                parsed.path == "/done"
                and code
                and hmac.compare_digest(got_state.encode(), state.encode())
            ):
                result["code"] = code
                self._send(200, "<p>Done, you can close this tab.</p>")
                return
            self._send(404, "<p>Not found.</p>")

        def log_message(self, format: str, *args: Any) -> None:
            """Say nothing: the request line holds the code."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    try:
        port = server.server_address[1]
        own["host"] = f"127.0.0.1:{port}"
        sent = {**manifest, "redirect_url": f"http://127.0.0.1:{port}/done"}
        action = html.escape(f"{post_url}?state={state}", quote=True)
        data = html.escape(json.dumps(sent), quote=True)
        pages["start"] = (
            "<!doctype html><html><body><p>Sending you to GitHub...</p>"
            f'<form id="f" method="post" action="{action}">'
            f'<input type="hidden" name="manifest" value="{data}">'
            "<noscript><button>Continue</button></noscript></form>"
            '<script>document.getElementById("f").submit()</script></body></html>'
        )
        server.timeout = 0.2
        start_url = f"http://127.0.0.1:{port}/"
        print(f"Opening {start_url} in your browser")
        open_page(start_url)
        deadline = time.monotonic() + timeout
        while "code" not in result:
            if time.monotonic() >= deadline:
                raise SettingsError("timed out waiting for GitHub; run this again to retry")
            server.handle_request()
    finally:
        server.server_close()
    return result["code"]


def _store(gh: Gh, args: Sequence[str], what: str, stdin: str | None = None) -> None:
    """Run a ``gh`` command that stores something, without echoing what it was given.

    Args:
        gh: The GitHub client.
        args: Arguments after ``gh``.
        what: Words for the error message, such as ``the secret X``.
        stdin: Text to send on standard input.

    Raises:
        SettingsError: When ``gh`` fails. The message never holds ``gh``'s text or the input.
    """
    try:
        gh.run(*args, stdin=stdin)
    except GhError as err:
        status = f" (HTTP {err.status})" if err.status else ""
        raise SettingsError(
            f"could not store {what}{status}. The App was created; delete it under your "
            "GitHub developer settings, then run this again"
        ) from None


def create_app(
    gh: Gh,
    repo: Repo,
    *,
    open_page: Callable[[str], object] = webbrowser.open,
    ask: Callable[[str], str] = input,
    timeout: float = 900,
) -> AppInfo:
    """Register the release App, store its key and ids, and check it is installed.

    The private key goes to ``gh secret set`` on standard input. It is never written to a
    file or printed. Nothing is kept from GitHub's reply except the App's id, slug, client id
    and key.

    Args:
        gh: The GitHub client.
        repo: The repo.
        open_page: Opens a URL in the browser.
        ask: Asks the maintainer to press Enter.
        timeout: Seconds to wait for the maintainer to click "Create".

    Returns:
        The new App.

    Raises:
        SettingsError: When GitHub does not answer in time or the key cannot be stored.
    """
    name = app_name(repo.full_name.split("/")[-1], secrets.token_hex(3))
    if repo.owner_type == "Organization":
        post_url = f"https://github.com/organizations/{repo.owner}/settings/apps/new"
    else:
        post_url = "https://github.com/settings/apps/new"
    manifest = app_manifest(repo, "http://127.0.0.1/done", name)
    code = receive_code(open_page, post_url, manifest, timeout)
    # The code goes into an API path that gh calls with the maintainer's admin login.
    if _MANIFEST_CODE.fullmatch(code) is None:
        raise SettingsError("GitHub sent back a code that is not understood; run this again")
    reply = gh.api("POST", f"/app-manifests/{code}/conversions")
    try:
        app = AppInfo(int(reply["id"]), str(reply["slug"]), str(reply["client_id"]))
        pem = str(reply["pem"])
    except (KeyError, TypeError, ValueError):  # fmt: skip
        raise SettingsError("GitHub's reply to the App request was not understood") from None
    del reply
    key_args = ("secret", "set", KEY_SECRET, "--repo", repo.full_name)
    _store(gh, key_args, f"the secret {KEY_SECRET}", pem)
    del pem
    for var, value in ((CLIENT_ID_VAR, app.client_id), (APP_ID_VAR, str(app.id))):
        _store(
            gh,
            ("variable", "set", var, "--repo", repo.full_name, "--body", value),
            f"the variable {var}",
        )
    print(f"registered the GitHub App '{app.slug}'")
    open_page(f"https://github.com/apps/{app.slug}/installations/new")
    ask(f"Install the App on {repo.full_name} in the browser, then press Enter here: ")
    install_url = f"https://github.com/apps/{app.slug}/installations/new"
    try:
        installed = find_app(gh, repo, app.client_id) is not None
        why = f"the App is not installed on {repo.full_name} yet"
    except GhError as err:
        installed = False
        why = f"could not confirm the App install: {err}"
    if not installed:
        print(f"WARNING: {why}; install it at {install_url}", file=sys.stderr)
    return app


def _admin_bypass() -> dict[str, Any]:
    """The bypass entry that lets repo admins skip a ruleset.

    Returns:
        The bypass actor.
    """
    return {"actor_type": "RepositoryRole", "actor_id": ADMIN_ROLE_ID, "bypass_mode": "always"}


def _branch_ruleset(branch: str, *, up_to_date: bool) -> dict[str, Any]:
    """A ruleset that needs a pull request and a passing CI summary for one branch.

    Only GitHub Actions may report the CI summary, so no other app can post a passing check.

    Args:
        branch: The branch name.
        up_to_date: Whether a pull request must hold the branch's latest commit before it
            merges, so the check ran on the code that lands.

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
                    "strict_required_status_checks_policy": up_to_date,
                    "required_status_checks": [
                        {"context": CHECK_NAME, "integration_id": ACTIONS_APP_ID}
                    ],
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

    A pull request to ``main`` must be up to date with it, as releases land there. Tag
    creation is limited to admins and the App, so it is left out until the App exists. Tag
    update and delete are a separate ruleset with no bypass, because an account exempt from a
    ruleset is exempt from every rule in it.

    Args:
        app_id: The release App's id, or None when there is no App yet.

    Returns:
        The ruleset bodies, in creation order.
    """
    rulesets = [
        _branch_ruleset("main", up_to_date=True),
        _branch_ruleset("develop", up_to_date=False),
    ]
    if app_id is not None:
        app = {"actor_type": "Integration", "actor_id": app_id, "bypass_mode": "always"}
        rulesets.append(_tag_ruleset("tag create", ["creation"], [_admin_bypass(), app]))
    rulesets.append(_tag_ruleset("tag protect", ["update", "deletion"], []))
    return rulesets


def _holds(actual: Any, wanted: Any) -> bool:
    """Whether a value GitHub returned holds everything a wanted value sets.

    GitHub adds fields and defaults of its own to a ruleset, so extra keys in a dict are
    allowed. A list must have the same length, and each wanted item must be held by some
    item, in any order.

    Args:
        actual: The value GitHub returned.
        wanted: The value this script sets.

    Returns:
        True when nothing the script sets is missing or different.
    """
    if isinstance(wanted, dict):
        return isinstance(actual, dict) and all(
            key in actual and _holds(actual[key], value) for key, value in wanted.items()
        )
    if isinstance(wanted, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(wanted)
            and all(any(_holds(item, value) for item in actual) for value in wanted)
        )
    return bool(actual == wanted)


def ensure_rulesets(gh: Gh, repo: Repo, app_id: int | None) -> list[str]:
    """Create the rulesets that are missing and update the ones that differ.

    Only the rulesets this script owns, found by name, are read or changed. An owned ruleset
    is updated when it lacks a setting this script makes, such as a new App in its bypass
    list. Every other ruleset is left alone.

    Args:
        gh: The GitHub client.
        repo: The repo.
        app_id: The release App's id, or None when there is no App yet.

    Returns:
        One line for each change made.
    """
    if not repo.plan_has_rulesets:
        if repo.plan == "free":
            return ["rulesets skipped: private repos on GitHub Free have none"]
        return ["rulesets skipped: plan not confirmed, so rulesets may not be available"]
    path = f"/repos/{repo.full_name}/rulesets"
    # The list holds no rules or bypass list; the details of each owned ruleset do.
    existing = {item["name"]: item["id"] for item in _pages(gh, path)}
    lines = []
    for ruleset in desired_rulesets(app_id):
        name = ruleset["name"]
        if name not in existing:
            gh.api("POST", path, ruleset)
            lines.append(f"created ruleset '{name}'")
            continue
        url = f"{path}/{existing[name]}"
        if not _holds(gh.api("GET", url), ruleset):
            gh.api("PUT", url, ruleset)
            lines.append(f"updated ruleset '{name}'")
    return lines


def _release_app_id(gh: Gh, repo: Repo) -> tuple[int | None, str | None]:
    """The release App's id for the tag ruleset, and a warning when it is unknown.

    The id comes from the ``RELEASE_APP_ID`` variable. Only when that is missing but the
    client id exists is the installations list asked, and a failure there is a warning: the
    list needs token scopes that ``gh``'s default login may lack.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        The id and None, or None and a warning, or None and None when there is no App yet.
    """
    stored = _variable(gh, repo, APP_ID_VAR)
    if stored is not None and stored.isdigit():
        return int(stored), None
    client_id = _variable(gh, repo, CLIENT_ID_VAR)
    if not client_id:
        return None, None
    try:
        app = find_app(gh, repo, client_id)
    except GhError as err:
        reason = str(err)
    else:
        if app is not None:
            return app.id, None
        reason = "the App is not installed on this repo"
    return None, f"App id unknown, 'tag create' ruleset skipped: {reason}"


def app_not_installed(gh: Gh, repo: Repo) -> str | None:
    """A warning when the App is registered but not installed on the repo.

    That happens when the App is uninstalled or deleted while its variable and secret stay.
    The check is best-effort: the installations list needs token scopes that ``gh``'s
    default login may lack, and a refused list gives no warning.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        The warning, or None when the App is installed, not registered, or the list is
        refused.
    """
    client_id = _variable(gh, repo, CLIENT_ID_VAR)
    if not client_id:
        return None
    try:
        if find_app(gh, repo, client_id) is not None:
            return None
    except GhError:
        return None
    return (
        f"the GitHub App ({CLIENT_ID_VAR}) is not installed on {repo.full_name}. Install it "
        "again from its page under your GitHub developer settings, or delete the "
        f"{CLIENT_ID_VAR} variable and run this again to register a new App"
    )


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
        lines += ensure_issues(gh, repo)
        problem = None
        missing = app_missing(gh, repo)
        if missing:
            question = f"Register a GitHub App for {repo.full_name} now? [y/N] "
            if sys.stdin.isatty() and input(question).strip().lower() == "y":
                create_app(gh, repo)
            else:
                problem = (
                    f"GitHub App missing ({', '.join(missing)}); "
                    "run 'uv run scripts/github_settings.py' in a terminal"
                )
        app_id, warning = _release_app_id(gh, repo)
        if warning is None and not missing:
            warning = app_not_installed(gh, repo)
        lines += ensure_rulesets(gh, repo, app_id)
    except SettingsError as err:
        print(f"ERROR: GitHub settings not applied: {err}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    if not lines:
        print("GitHub settings already match")
    if warning:
        print(f"WARNING: {warning}", file=sys.stderr)
    if problem:
        print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
