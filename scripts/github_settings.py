"""Interactively give the project's GitHub repo the settings that its features need.

Run it with your own ``gh`` login, from the project's git checkout. The repo can be on
github.com or on <org>.ghe.com: the ``origin`` remote tells which.

    uv run scripts/github_settings.py
    uv run scripts/github_settings.py -y

It reads the project's features from ``.template.toml``. It works through the settings one step
at a time. Before each change it shows what is about to happen and asks for confirmation (y/n).
Answering 'n' stops the script, and it lists the changes already made, which are not undone. It
shows each ``gh`` command that changes the repo before running it. A setting that already
matches is reported and not asked about. Pass -y/--yes to answer every y/n prompt with 'y'.

Every project gets these settings:
    - Dependabot alerts and Dependabot security updates.
    - Rulesets: ``main`` and ``develop`` take only pull requests that pass CI, only admins
      create ``v*`` tags, and nobody moves or deletes them. Admins may skip the rules for the
      branches. Private repos on GitHub Free have no rulesets, so the script skips them and
      says so.

These come with a feature:
    - ``security_automerge``: allows squash merges and merge commits, and turns on Issues,
      where the workflow's failure notices go. Registers the GitHub App the release workflow
      signs in as, when the repo has none, and lets it create ``v*`` tags.
    - ``github_pages``: publishes the docs site from GitHub Actions.
    - ``security_policy``: turns on private vulnerability reporting in a public repo.

Registering the App needs a terminal. You click "Create" on one GitHub page and install the App
on a second one. For each page the script prints its address, and offers to open it in the
browser or to go on once you are done there. -y does not answer these prompts. The App's private
key goes straight into a repo secret and never touches the disk.

The script changes only the rulesets it owns, found by name. Other rulesets are left alone. When
this checkout has no ``.template.toml``, the script applies only the settings every project gets.

It exits 0 when done, and when the repo has no ``origin`` remote. It exits 1 with an ERROR line
on stderr when it cannot finish: ``gh`` missing or logged out, the repo not on GitHub yet, a login
without admin rights, a prompt answered 'n', or the GitHub App missing with no terminal to
register it in. It warns, and still exits 0, when the App is registered but no longer installed
on the repo.

Standard library only.
"""

from __future__ import annotations

import argparse
import hmac
import html
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import tomllib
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
GITHUB_COM = "github.com"
# The GitHub Actions app on github.com: only a check it reports counts.
ACTIONS_APP_ID = 15368
# GitHub's built-in "Admin" repository role. The id is community-documented, not official.
ADMIN_ROLE_ID = 5
RULESET_PREFIX = "template"
# The prefix before every project got the script. A ruleset that still has it is renamed.
OLD_RULESET_PREFIX = "security-automerge"
PAGE_SIZE = 100
# Where a project keeps its config, in the order the template's sync looks.
PROJECT_CONFIG_PATHS = (".template.toml", ".local/.template.toml")

_HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)")
_MANIFEST_CODE = re.compile(r"[A-Za-z0-9]+")
# The hosts the script works with: github.com, and one name below ghe.com.
_GITHUB_HOST = re.compile(r"github\.com|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.ghe\.com")
# A remote as a URL, or scp-like (HOST:OWNER/NAME). An SSH host may be an alias from
# ~/.ssh/config. It cannot start with "-", so ssh never reads it as an option.
_REMOTE = re.compile(
    r"(?:(?P<scheme>https?|ssh|git)://(?:[^@/\s]+@)?(?P<url_host>[A-Za-z0-9][A-Za-z0-9._-]*)"
    r"(?::\d+)?/|(?:[^@/:\s]+@)?(?P<scp_host>[A-Za-z0-9][A-Za-z0-9._-]*):)"
    r"(?P<owner>[^/\s]+)/(?P<name>[^/\s]+?)(?:\.git)?/?"
)


# Terminal helpers. Each script carries its own copy, so it runs on its own and no other
# script depends on it.


def _enable_windows_ansi() -> None:
    """Turn on ANSI escape processing in the legacy Windows console.

    Windows Terminal and VS Code handle ANSI already; this is a no-op there.
    """
    if sys.platform != "win32":  # also narrows ctypes.windll for type checkers
        return
    import ctypes

    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except (OSError, AttributeError):  # fmt: skip
        pass


def _supports_color() -> bool:
    """Decide whether to emit ANSI colors, enabling VT processing on Windows.

    Returns:
        True when stdout is a terminal and ``NO_COLOR`` is not set.
    """
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        _enable_windows_ansi()
    return True


_COLOR = _supports_color()


def _code(escape: str) -> str:
    """Return an ANSI escape, or nothing when colors are off.

    Args:
        escape: The ANSI escape sequence.

    Returns:
        ``escape``, or an empty string.
    """
    return escape if _COLOR else ""


CYAN = _code("\x1b[36m")
GREEN = _code("\x1b[32m")
YELLOW = _code("\x1b[33m")
RED = _code("\x1b[31m")
GRAY = _code("\x1b[90m")
RESET = _code("\x1b[0m")

_assume_yes = False

# Each change this run made, in order, so a stop can list what is not undone.
_applied: list[str] = []


def set_assume_yes(value: bool) -> None:
    """Answer every y/n prompt with 'y' (for the -y/--yes flag).

    Prompts that need the maintainer on a web page are still asked.

    Args:
        value: ``True`` to auto-answer y/n prompts, ``False`` to ask normally.
    """
    global _assume_yes
    _assume_yes = value


def section(title: str) -> None:
    """Print a labelled section header to separate steps in the output.

    Args:
        title: Section title.
    """
    print()
    print(f"{CYAN}== {title} =={RESET}", flush=True)


def info(label: str, value: str) -> None:
    """Print an aligned ``label: value`` line.

    Args:
        label: Short field name.
        value: Field value.
    """
    print(f"  {GRAY}{label + ':':<20}{RESET}{value}")


def echo(command_text: str) -> None:
    """Show a command line just before it runs.

    Args:
        command_text: The command as it would be typed in a shell.
    """
    print(f"  {GRAY}> {command_text}{RESET}", flush=True)


def success(message: str) -> None:
    """Print a green line.

    Args:
        message: The text.
    """
    print(f"{GREEN}{message}{RESET}")


def warn(message: str) -> None:
    """Print a yellow ``WARNING:`` line on stderr.

    stdout is flushed first, so the warning lands after the lines printed before it when
    both streams go to one pipe.

    Args:
        message: Warning text.
    """
    sys.stdout.flush()
    print(f"{YELLOW}WARNING: {message}{RESET}", file=sys.stderr, flush=True)


def error(message: str) -> None:
    """Print a red ``ERROR:`` line on stderr, after flushing stdout.

    Args:
        message: Error text.
    """
    sys.stdout.flush()
    print(f"{RED}ERROR: {message}{RESET}", file=sys.stderr, flush=True)


def applied(change: str) -> str:
    """Record a change this run made, and print it.

    Args:
        change: What changed, such as ``turned on Issues``.

    Returns:
        ``change``, for the caller's own list.
    """
    _applied.append(change)
    success(f"  Done: {change}.")
    return change


class SettingsError(Exception):
    """The settings could not be applied; the message says why."""


class NoOrigin(SettingsError):
    """The git repo has no ``origin`` remote, so there is no GitHub repo to set up."""


class Aborted(Exception):
    """The maintainer answered 'n' at a step."""


def _read(prompt: str) -> str:
    """Read one answer from the terminal.

    Args:
        prompt: The prompt to show.

    Returns:
        The answer, stripped and in lower case.

    Raises:
        SettingsError: When standard input is closed, so no answer can come.
    """
    try:
        return input(prompt).strip().lower()
    except EOFError:
        print()
        raise SettingsError(
            "no answer: standard input is closed. Run this in a terminal, or pass -y"
        ) from None


def confirm(prompt: str) -> bool:
    """Ask a yes/no question on the terminal.

    Args:
        prompt: Question to display (without the ``[y/n]`` suffix).

    Returns:
        ``True`` for yes, ``False`` for no. Always ``True`` in assume-yes mode, with the
        auto-answer printed so the transcript still shows the step.
    """
    if _assume_yes:
        print(f"{prompt} [y/n] y {GRAY}(auto: --yes){RESET}")
        return True
    while True:
        answer = _read(f"{prompt} [y/n] ")
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("  Please answer 'y' or 'n'.")


def step(prompt: str) -> None:
    """Confirm a change before it is made; answering 'n' stops the script.

    Args:
        prompt: Description of the change about to be made.

    Raises:
        Aborted: When the answer is no.
    """
    if not confirm(prompt):
        raise Aborted


def visit(url: str, task: str) -> None:
    """Show a web page's address and wait until the maintainer is done on that page.

    'o' opens the page in the browser and asks again, and 'd' goes on. -y does not answer
    this prompt, because the step needs the maintainer on the page.

    Args:
        url: The page's address.
        task: What to do on the page.
    """
    print(f"  {task}")
    print(f"  {url}")
    while True:
        answer = _read("[o]pen in browser / [d]one: ")
        if answer in ("o", "open"):
            webbrowser.open(url)
        elif answer in ("d", "done"):
            return
        else:
            print("  Please answer 'o' or 'd'.")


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

    def __init__(self, exe: str, host: str) -> None:
        """Remember where ``gh`` is.

        Args:
            exe: Path to the ``gh`` program.
            host: The repo's host, ``github.com`` or ``<org>.ghe.com``.
        """
        self.exe = exe
        self.host = host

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

    def api(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        *,
        quiet: bool = False,
    ) -> Any:
        """Call the GitHub API, showing the command first when it changes something.

        Args:
            method: HTTP method. Every method but GET is shown before it runs.
            path: API path, such as ``/repos/o/r``.
            body: JSON body to send, if any.
            quiet: Do not show the command, for a path that holds a secret. The caller
                shows its own version of the command.

        Returns:
            The decoded JSON reply, or None when the reply is empty.

        Raises:
            GhError: When the call fails or the reply is not JSON; ``status`` holds the HTTP
                status when there is one.
        """
        args = ["api", "--hostname", self.host, "-X", method, path]
        if body is not None:
            args += ["--input", "-"]
        if method != "GET" and not quiet:
            echo(subprocess.list2cmdline(["gh", *args]))
        out = self.run(*args, stdin=None if body is None else json.dumps(body))
        if not out.strip():
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            # The reply may hold secrets, so the message never includes it.
            raise GhError("gh returned a reply that is not JSON") from None


def find_gh(host: str) -> Gh:
    """Find ``gh`` and check that it is logged in to the repo's host.

    Only that host is asked about, so a logged-out login on another host does not matter.

    Args:
        host: ``github.com`` or ``<org>.ghe.com``.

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
        [exe, "auth", "status", "--hostname", host],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        login = "gh auth login" if host == GITHUB_COM else f"gh auth login --hostname {host}"
        raise SettingsError(f"gh is not logged in to {host}: run '{login}' first")
    return Gh(exe, host)


def github_host(name: str) -> str | None:
    """Return ``name`` in lower case if it is a host this script can work with.

    Args:
        name: A host name.

    Returns:
        ``github.com`` or ``<org>.ghe.com``, or None for any other host.
    """
    name = name.lower()
    return name if _GITHUB_HOST.fullmatch(name) else None


def _ssh_hostname(host: str) -> str | None:
    """Return the host name ssh connects to for ``host``, after ~/.ssh/config applies.

    ``ssh -G`` prints the settings ssh would use for the host, without connecting.

    Args:
        host: A host name or a ``Host`` alias.

    Returns:
        The ``hostname`` setting, or None if ssh is missing or fails.
    """
    ssh = shutil.which("ssh")
    if ssh is None:
        return None
    try:
        proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
            [ssh, "-G", host], capture_output=True, text=True, check=False, timeout=10
        )
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    settings = (line.partition(" ") for line in proc.stdout.splitlines())
    return next((value.strip() for key, _, value in settings if key == "hostname"), None)


def resolve_repo(cwd: Path) -> tuple[str, str]:
    """Read the repo's host and name from the ``origin`` remote of the repo at ``cwd``.

    An SSH remote whose host is not a GitHub host counts when ssh resolves the host, an
    alias, to one.

    Args:
        cwd: A directory inside the git checkout.

    Returns:
        The host, ``github.com`` or ``<org>.ghe.com``, and the repo as ``owner/name``.

    Raises:
        NoOrigin: When there is no origin.
        SettingsError: When the origin is on another host. The URL is never printed, as it may
            name private hosts or people.
    """
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [git, "-C", str(cwd), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise NoOrigin("this git repo has no 'origin' remote")
    found = _REMOTE.fullmatch(proc.stdout.strip())
    if found is not None:
        written = found.group("url_host") or found.group("scp_host")
        host = github_host(written)
        if host is None and found.group("scheme") in (None, "ssh"):
            host = github_host(_ssh_hostname(written) or "")
        if host is not None:
            return host, f"{found.group('owner')}/{found.group('name')}"
    raise SettingsError("the 'origin' remote is not a github.com or ghe.com repo")


def checkout_root(cwd: Path) -> Path:
    """Return the top folder of the git checkout that holds ``cwd``.

    Args:
        cwd: A directory inside the git checkout.

    Returns:
        The checkout's top folder.

    Raises:
        SettingsError: When ``cwd`` is not in a git checkout.
    """
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603  (fixed argv list, no shell)
        [git, "-C", str(cwd), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SettingsError("not in a git checkout: run this from the project's folder")
    return Path(proc.stdout.strip())


def read_features(root: Path) -> frozenset[str] | None:
    """Read which template features the project has on.

    ``github_pages`` counts only when ``mkdocs`` is on too: without it the project has no docs
    workflow. A feature the config does not list counts as off.

    Args:
        root: The checkout's top folder.

    Returns:
        The features that are on, or None when this checkout has no project config. It can be
        missing from a clone, because a project may keep it out of git.

    Raises:
        SettingsError: When the config cannot be read or is not valid.
    """
    for name in PROJECT_CONFIG_PATHS:
        path = root / name
        if not path.is_file():
            continue
        try:
            features = tomllib.loads(path.read_text("utf-8")).get("features", {})
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
            raise SettingsError(f"cannot read {name}: {err}") from err
        if not isinstance(features, dict):
            raise SettingsError(f"cannot read {name}: [features] is not a table")
        on = {feature for feature, value in features.items() if value is True}
        if "mkdocs" not in on:
            on.discard("github_pages")
        return frozenset(on)
    # <template-only>
    # The template's own repo has every feature, and no project config.
    if (root / "template.toml").is_file():
        return frozenset({"security_automerge", "github_pages", "security_policy"})
    # </template-only>
    return None


@dataclass(frozen=True)
class Repo:
    """The facts about the repo that the settings depend on.

    Attributes:
        host: ``github.com`` or ``<org>.ghe.com``.
        full_name: ``owner/name``.
        owner: The owner's login.
        owner_type: ``User`` or ``Organization``.
        private: Whether the repo is private.
        plan_has_rulesets: Whether rulesets work for this repo.
        plan: The owner's plan name in lower case, or None when it could not be read.
    """

    host: str
    full_name: str
    owner: str
    owner_type: str
    private: bool
    plan_has_rulesets: bool
    plan: str | None = None

    @property
    def gh_name(self) -> str:
        """The repo as ``gh --repo`` takes it, with its host: ``host/owner/name``."""
        return f"{self.host}/{self.full_name}"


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
    return Repo(gh.host, full_name, owner, owner_type, private, has_rulesets, plan)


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
        section(what)
        url = f"/repos/{repo.full_name}/{path}"
        if _is_on(gh, url):
            success(f"  {what} are already on.")
            continue
        step(f"Turn on {what}?")
        gh.api("PUT", url)
        lines.append(applied(f"turned on {what}"))
    return lines


def ensure_merge_methods(gh: Gh, repo: Repo) -> list[str]:
    """Allow squash merges and merge commits.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        One line for each change made.
    """
    section("Merge methods")
    data = gh.api("GET", f"/repos/{repo.full_name}") or {}
    if data.get("allow_squash_merge") and data.get("allow_merge_commit"):
        success("  Squash merges and merge commits are already allowed.")
        return []
    step("Allow squash merges and merge commits?")
    gh.api(
        "PATCH",
        f"/repos/{repo.full_name}",
        {"allow_squash_merge": True, "allow_merge_commit": True},
    )
    return [applied("allowed squash merges and merge commits")]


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
    section("Issues")
    data = gh.api("GET", f"/repos/{repo.full_name}") or {}
    if data.get("has_issues"):
        success("  Issues are already on.")
        return []
    step("Turn on Issues, where the workflow's failure notices go?")
    gh.api("PATCH", f"/repos/{repo.full_name}", {"has_issues": True})
    return [applied("turned on Issues, where failure notices go")]


def ensure_pages(gh: Gh, repo: Repo) -> list[str]:
    """Publish the docs site from GitHub Actions, where the docs workflow builds it.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        One line for each change made.
    """
    section("GitHub Pages")
    # Pages and rulesets need the same plan: any for a public repo, a paid one for a private repo.
    if not repo.plan_has_rulesets:
        plan = repo.plan or "not shown"
        info("Skipped", f"Pages for a private repo needs a paid plan, and this plan is {plan}")
        return []
    url = f"/repos/{repo.full_name}/pages"
    try:
        current = gh.api("GET", url) or {}
        method = "PUT"
    except GhError as err:
        if err.status != 404:
            raise
        current = {}
        method = "POST"
    if current.get("build_type") == "workflow":
        success("  GitHub Actions already publishes the docs site.")
        return []
    step(
        "Publish the docs site from GitHub Actions? The site is public on the internet, even if "
        "the repo is private."
    )
    gh.api(method, url, {"build_type": "workflow"})
    return [applied("set GitHub Actions to publish the docs site")]


def ensure_private_reporting(gh: Gh, repo: Repo) -> list[str]:
    """Turn on private vulnerability reporting, which ``SECURITY.md`` tells people to use.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        One line for each change made.
    """
    what = "private vulnerability reporting"
    section("Private vulnerability reporting")
    if repo.private:
        info("Skipped", "GitHub offers it only for public repos")
        return []
    url = f"/repos/{repo.full_name}/private-vulnerability-reporting"
    if _is_on(gh, url):
        success("  It is already on.")
        return []
    step(f"Turn on {what}?")
    gh.api("PUT", url)
    return [applied(f"turned on {what}")]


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
    home = f"https://{repo.host}/{repo.full_name}"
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


CREATE_TASK = (
    'Open this page in a browser on this computer, then click "Create" on GitHub. '
    "Answer d once GitHub shows the App."
)


def receive_code(
    visit_page: Callable[[str, str], None],
    post_url: str,
    manifest: dict[str, Any],
    wait: float = 5.0,
) -> str:
    """Send the maintainer to GitHub's App page and catch the code GitHub sends back.

    Serves ``127.0.0.1`` only, on a free port, from a background thread while the
    maintainer answers. The page it serves posts the manifest to ``post_url``; GitHub then
    redirects the browser to ``/done`` on this server. The manifest's ``redirect_url`` is
    replaced with that address. A request whose ``state`` is wrong, or whose ``Host`` header
    names anything but this address, is refused. When the maintainer answers done before the
    code has come, it says so and asks again.

    Args:
        visit_page: Shows a page's address and returns when the maintainer is done there.
        post_url: GitHub's "new App" page.
        manifest: The App manifest.
        wait: Seconds to wait for the code after each answer of done.

    Returns:
        The code GitHub sent back.
    """
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}
    got_code = threading.Event()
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
                got_code.set()
                self._send(200, "<p>Done. Go back to the terminal and answer d.</p>")
                return
            self._send(404, "<p>Not found.</p>")

        def log_message(self, format: str, *args: Any) -> None:
            """Say nothing: the request line holds the code."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2})
    thread.daemon = True
    thread.start()
    try:
        start_url = f"http://127.0.0.1:{port}/"
        while True:
            visit_page(start_url, CREATE_TASK)
            if got_code.wait(wait):
                return result["code"]
            warn(
                'GitHub has not sent the new App back yet. Click "Create" on the GitHub '
                "page, wait for GitHub to show the App, then answer d again."
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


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
    shown = subprocess.list2cmdline(["gh", *args])
    echo(f"{shown} (value on stdin)" if stdin is not None else shown)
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
    visit_page: Callable[[str, str], None] = visit,
    wait: float = 5.0,
) -> AppInfo:
    """Register the release App, store its key and ids, and check it is installed.

    The private key goes to ``gh secret set`` on standard input. It is never written to a
    file or printed. Nothing is kept from GitHub's reply except the App's id, slug, client id
    and key. Storing the key and ids asks nothing: GitHub hands the key over once, so a stop
    there would leave an App whose key is lost.

    Args:
        gh: The GitHub client.
        repo: The repo.
        visit_page: Shows a page's address and returns when the maintainer is done there.
        wait: Seconds to wait for GitHub's code after the maintainer answers done.

    Returns:
        The new App.

    Raises:
        SettingsError: When GitHub's reply is not understood or the key cannot be stored.
    """
    name = app_name(repo.full_name.split("/")[-1], secrets.token_hex(3))
    if repo.owner_type == "Organization":
        post_url = f"https://{repo.host}/organizations/{repo.owner}/settings/apps/new"
    else:
        post_url = f"https://{repo.host}/settings/apps/new"
    manifest = app_manifest(repo, "http://127.0.0.1/done", name)
    code = receive_code(visit_page, post_url, manifest, wait)
    # The code goes into an API path that gh calls with the maintainer's admin login.
    if _MANIFEST_CODE.fullmatch(code) is None:
        raise SettingsError("GitHub sent back a code that is not understood; run this again")
    # The code fetches the App's key, so the command is shown without it.
    echo(f"gh api --hostname {gh.host} -X POST /app-manifests/<code>/conversions")
    reply = gh.api("POST", f"/app-manifests/{code}/conversions", quiet=True)
    try:
        app = AppInfo(int(reply["id"]), str(reply["slug"]), str(reply["client_id"]))
        pem = str(reply["pem"])
    except (KeyError, TypeError, ValueError):  # fmt: skip
        raise SettingsError("GitHub's reply to the App request was not understood") from None
    del reply
    key_args = ("secret", "set", KEY_SECRET, "--repo", repo.gh_name)
    _store(gh, key_args, f"the secret {KEY_SECRET}", pem)
    del pem
    for var, value in ((CLIENT_ID_VAR, app.client_id), (APP_ID_VAR, str(app.id))):
        _store(
            gh,
            ("variable", "set", var, "--repo", repo.gh_name, "--body", value),
            f"the variable {var}",
        )
    applied(f"registered the GitHub App '{app.slug}'")
    install_url = f"https://{repo.host}/apps/{app.slug}/installations/new"
    task = f'Open this page, choose {repo.full_name}, and click "Install". Then answer d.'
    while True:
        visit_page(install_url, task)
        try:
            installed = find_app(gh, repo, app.client_id) is not None
        except GhError as err:
            # The list needs token scopes that gh's login may lack, so this is no stop.
            warn(
                f"could not confirm the App install: {err}. If the App is not installed, "
                f"install it at {install_url}"
            )
            return app
        if installed:
            success(f"  The App is installed on {repo.full_name}.")
            return app
        warn(f"the App is not installed on {repo.full_name} yet. Install it, then answer d.")


def _admin_bypass() -> dict[str, Any]:
    """The bypass entry that lets repo admins skip a ruleset.

    Returns:
        The bypass actor.
    """
    return {"actor_type": "RepositoryRole", "actor_id": ADMIN_ROLE_ID, "bypass_mode": "always"}


def _branch_ruleset(branch: str, actions_app_id: int, *, up_to_date: bool) -> dict[str, Any]:
    """A ruleset that needs a pull request and a passing CI summary for one branch.

    Only GitHub Actions may report the CI summary, so no other app can post a passing check.

    Args:
        branch: The branch name.
        actions_app_id: The id of the GitHub Actions app on the repo's host.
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
                        {"context": CHECK_NAME, "integration_id": actions_app_id}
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


def shared_rulesets(actions_app_id: int = ACTIONS_APP_ID) -> list[dict[str, Any]]:
    """The rulesets every project gets that do not depend on the release App.

    A pull request to ``main`` must be up to date with it, as releases land there. Tag
    update and delete have no bypass. They are apart from tag creation, because an account
    exempt from a ruleset is exempt from every rule in it.

    Args:
        actions_app_id: The id of the GitHub Actions app on the repo's host.

    Returns:
        The ruleset bodies, in creation order.
    """
    return [
        _branch_ruleset("main", actions_app_id, up_to_date=True),
        _branch_ruleset("develop", actions_app_id, up_to_date=False),
        _tag_ruleset("tag protect", ["update", "deletion"], []),
    ]


def tag_create_ruleset(app_id: int | None) -> dict[str, Any]:
    """The ruleset that limits who creates release tags.

    Args:
        app_id: The release App's id, or None to exempt only admins.

    Returns:
        The ruleset body.
    """
    bypass = [_admin_bypass()]
    if app_id is not None:
        bypass.append({"actor_type": "Integration", "actor_id": app_id, "bypass_mode": "always"})
    return _tag_ruleset("tag create", ["creation"], bypass)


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


def actions_app_id(gh: Gh) -> int:
    """The id of the GitHub Actions app, which differs from host to host.

    Args:
        gh: The GitHub client.

    Returns:
        The known id on github.com, and the id the host reports on ghe.com.

    Raises:
        SettingsError: When the host's reply holds no id.
    """
    if gh.host == GITHUB_COM:
        return ACTIONS_APP_ID
    try:
        return int(gh.api("GET", "/apps/github-actions")["id"])
    except (KeyError, TypeError, ValueError):  # fmt: skip
        raise SettingsError(
            f"{gh.host} did not give the id of its GitHub Actions app, which the rulesets need"
        ) from None


def ensure_rulesets(gh: Gh, repo: Repo, title: str, wanted: Sequence[dict[str, Any]]) -> list[str]:
    """Create the wanted rulesets that are missing and update the ones that differ.

    Only the wanted rulesets, found by name, are read or changed. One that still has the old
    name prefix is renamed in place, so the repo never holds both. Every other ruleset is left
    alone.

    Args:
        gh: The GitHub client.
        repo: The repo.
        title: The section's title.
        wanted: The ruleset bodies.

    Returns:
        One line for each change made.
    """
    section(title)
    if not repo.plan_has_rulesets:
        if repo.plan == "free":
            info("Skipped", "private repos on GitHub Free have no rulesets")
        else:
            info("Skipped", "plan not confirmed, so rulesets may not be available")
        return []
    path = f"/repos/{repo.full_name}/rulesets"
    # The list holds no rules or bypass list; the details of each owned ruleset do.
    existing = {item["name"]: item["id"] for item in _pages(gh, path)}
    lines = []
    for ruleset in wanted:
        name = ruleset["name"]
        old_name = OLD_RULESET_PREFIX + name.removeprefix(RULESET_PREFIX)
        if name in existing and old_name in existing:
            warn(
                f"ruleset '{old_name}' is left over from an older version of this script. "
                f"'{name}' replaces it: delete the old one in the repo's settings"
            )
        if name in existing:
            url = f"{path}/{existing[name]}"
            if _holds(gh.api("GET", url), ruleset):
                success(f"  Ruleset '{name}' already matches.")
                continue
            step(f"Update ruleset '{name}' to the settings this script sets?")
            gh.api("PUT", url, ruleset)
            lines.append(applied(f"updated ruleset '{name}'"))
        elif old_name in existing:
            step(f"Rename ruleset '{old_name}' to '{name}' and update it?")
            gh.api("PUT", f"{path}/{existing[old_name]}", ruleset)
            lines.append(applied(f"renamed ruleset '{old_name}' to '{name}'"))
        else:
            step(f"Create ruleset '{name}'?")
            gh.api("POST", path, ruleset)
            lines.append(applied(f"created ruleset '{name}'"))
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
    return None, f"App id unknown, 'tag create' ruleset left alone: {reason}"


@dataclass(frozen=True)
class TagCreate:
    """What to do with the ruleset that limits who creates release tags.

    Attributes:
        app_id: The release App to exempt, or None to exempt only admins.
        manage: Whether to create or update the ruleset. False leaves it as it is.
        warning: Why it is left alone, when the maintainer should know.
    """

    app_id: int | None
    manage: bool
    warning: str | None = None


def tag_create_plan(gh: Gh, repo: Repo, features: frozenset[str] | None) -> TagCreate:
    """Decide who the ``tag create`` ruleset exempts, or leave the ruleset alone.

    A wrong answer takes the App's exemption away and stops automatic releases. So the
    ruleset is left alone when it is not known whether the App needs one.

    Args:
        gh: The GitHub client.
        repo: The repo.
        features: The features that are on, or None when this checkout has no project config.

    Returns:
        What to do.
    """
    if features is None:
        stored = any(_variable(gh, repo, name) for name in (APP_ID_VAR, CLIENT_ID_VAR))
        return TagCreate(None, manage=not stored)
    if "security_automerge" not in features:
        return TagCreate(None, manage=True)
    app_id, warning = _release_app_id(gh, repo)
    if app_id is None:
        reason = "no release App is registered, so the 'tag create' ruleset was left alone"
        return TagCreate(None, manage=False, warning=warning or reason)
    return TagCreate(app_id, manage=True)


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


def ensure_app(gh: Gh, repo: Repo) -> tuple[list[str], str | None]:
    """Register the release App when the repo lacks its variable or secret.

    Args:
        gh: The GitHub client.
        repo: The repo.

    Returns:
        The names that were missing, and an error to report at the end when the App is
        missing and there is no terminal to register it in.
    """
    section("Release GitHub App")
    missing = app_missing(gh, repo)
    if not missing:
        success(f"  {CLIENT_ID_VAR} and {KEY_SECRET} are set.")
        return missing, None
    info("Missing", ", ".join(missing))
    if not sys.stdin.isatty():
        info("Skipped", "registering the App needs a terminal")
        return missing, (
            f"GitHub App missing ({', '.join(missing)}); "
            "run 'uv run scripts/github_settings.py' in a terminal"
        )
    step(f"Register a GitHub App for {repo.full_name}? It needs two pages in a browser.")
    create_app(gh, repo)
    return missing, None


def apply_settings(
    gh: Gh, repo: Repo, features: frozenset[str] | None
) -> tuple[list[str], str | None]:
    """Apply the settings every project gets, then those of the features that are on.

    The ``tag create`` ruleset comes last, because it names the release App.

    Args:
        gh: The GitHub client.
        repo: The repo.
        features: The features that are on, or None when this checkout has no project config.

    Returns:
        Warnings to print at the end, and an error to report when the release App is missing
        and there is no terminal to register it in.
    """
    on = features or frozenset()
    warnings: list[str] = []
    problem = None
    ensure_security_updates(gh, repo)
    # Without rulesets the id is not needed, and asking for it could fail.
    actions = actions_app_id(gh) if repo.plan_has_rulesets else ACTIONS_APP_ID
    ensure_rulesets(gh, repo, "Rulesets", shared_rulesets(actions))
    if "security_automerge" in on:
        ensure_merge_methods(gh, repo)
        ensure_issues(gh, repo)
        missing, problem = ensure_app(gh, repo)
        if not missing and (warning := app_not_installed(gh, repo)):
            warnings.append(warning)
    if "github_pages" in on:
        ensure_pages(gh, repo)
    if "security_policy" in on:
        ensure_private_reporting(gh, repo)
    tags = tag_create_plan(gh, repo, features)
    # A missing App is already an error, or the reason it could not be found is a warning.
    if tags.warning and not problem and not warnings:
        warnings.append(tags.warning)
    if tags.manage and repo.plan_has_rulesets:
        ensure_rulesets(gh, repo, "Release tags", [tag_create_ruleset(tags.app_id)])
    return warnings, problem


def _report_stop() -> None:
    """Say what this run changed before it stopped. Nothing is undone."""
    if not _applied:
        print("No changes were made.")
        return
    print("These changes were made before the stop, and are NOT undone:")
    for change in _applied:
        print(f"  - {change}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the script.

    Args:
        argv: Command line arguments.

    Returns:
        0 when done, 1 after printing an error or when a prompt is answered 'n', 130 on
        Ctrl+C.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="answer 'y' to every y/n prompt; prompts for steps on a web page are still asked",
    )
    args = parser.parse_args(argv)
    set_assume_yes(args.yes)
    _applied.clear()
    # Plain Git Bash (mintty) relays a native Windows program's stdin through a pipe, and
    # interactive reads are known to stall there.
    if os.environ.get("TERM_PROGRAM") == "mintty":
        warn("interactive prompts can freeze in plain Git Bash (mintty).")
        warn("Run via 'winpty python ...', or use PowerShell or VS Code's terminal.")
    try:
        section("GitHub settings setup")
        root = checkout_root(Path.cwd())
        host, name = resolve_repo(root)
        features = read_features(root)
        gh = find_gh(host)
        repo = read_repo(gh, name)
        info("Repo", repo.full_name if host == GITHUB_COM else repo.gh_name)
        info("Owner", f"{repo.owner} ({repo.owner_type})")
        info("Visibility", "private" if repo.private else "public")
        info("Plan", repo.plan or "not shown")
        info("Rulesets", "available" if repo.plan_has_rulesets else "not available")
        if features is None:
            info("Features", "no .template.toml here, so only the settings every project gets")
        warnings, problem = apply_settings(gh, repo, features)
    except NoOrigin:
        info("Skipped", "this git repo has no 'origin' remote, so it has no GitHub repo")
        return 0
    except Aborted:
        print()
        warn("Aborted by user.")
        _report_stop()
        return 1
    except KeyboardInterrupt:
        print()
        warn("Stopped by Ctrl+C.")
        _report_stop()
        return 130
    except SettingsError as err:
        error(f"GitHub settings not applied: {err}")
        _report_stop()
        return 1

    section("Done")
    if _applied:
        success(f"  Made {len(_applied)} change(s).")
    else:
        success("  GitHub settings already match.")
    for warning in warnings:
        warn(warning)
    if problem:
        error(problem)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
