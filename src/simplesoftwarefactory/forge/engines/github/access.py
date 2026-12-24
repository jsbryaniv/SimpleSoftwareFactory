# Documentation
"""
GitHub Access

What the platform's account may do in a GitHub repo, and how it gets write access to one of the owner's repos:
the owner's own `gh` login on this machine invites the account with write access, and the account accepts.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.utils.github_api import GithubSettings

# Regular imports
import os
import subprocess

# Local imports
from simplesoftwarefactory.utils.github_api import GitHubApiError, run_rest


# ------------------------------------
# --- Constants
# ------------------------------------

# What an account may do in a repo
PERMISSION_WRITE = "write"
PERMISSION_READ  = "read"
PERMISSION_NONE  = "none"

# Environment variables that would make gh act as the platform's account instead of the owner
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")

# How long one gh call may take
GH_TIMEOUT_SECONDS = 120


# ------------------------------------
# --- Functions
# ------------------------------------

# Read the account's access to a repo
def fetch_permission(settings: GithubSettings, repo: str, *, rest: Callable[..., Any] = run_rest) -> str:
    """
    Ask GitHub what the token's account may do in a repo. Other failures than a hidden repo raise GitHubApiError.

    --- Arguments ---
    settings
        The account's token and the host.
    repo
        The repo, as "owner/name".
    rest
        Sends the request. Replaced in tests.
    --- Returns ---
        "write" (push and open pull requests), "read", or "none" for a repo GitHub hides from the account.
    """

    # Ask GitHub; a repo it answers 404 for is hidden from the account, or does not exist
    try:
        payload = rest(method="GET", path=f"/repos/{repo}", token=settings.github_token, host=settings.github_host)
    except GitHubApiError as error:
        if "HTTP 404" in str(error):
            return PERMISSION_NONE
        raise

    # Read its permissions
    permissions = (payload or {}).get("permissions") or {}
    permission = PERMISSION_NONE
    if permissions.get("push") or permissions.get("admin") or permissions.get("maintain"):
        permission = PERMISSION_WRITE
    elif permissions.get("pull"):
        permission = PERMISSION_READ

    # Return output
    return permission


# Ask GitHub whether a repo is public
def fetch_visibility(settings: GithubSettings, repo: str, *, rest: Callable[..., Any] = run_rest) -> bool:
    """
    Ask GitHub whether anyone can read a repo. A repo GitHub says is private is not public; a repo whose answer cannot
    be read is treated as public, so the worker is still told what a public repo needs.

    --- Arguments ---
    settings
        The account's token and the host.
    repo
        The repo, as "owner/name".
    rest
        Sends the request. Replaced in tests.
    --- Returns ---
        True for a public repo (or one whose answer cannot be read).
    """

    # Ask GitHub; a failed answer counts as public
    try:
        payload = rest(method="GET", path=f"/repos/{repo}", token=settings.github_token, host=settings.github_host)
    except GitHubApiError:
        return True

    # Return output
    return (payload or {}).get("private") is not True


# Run gh as the owner, never as the platform's account
def run_owner_gh(
        arguments: List[str],
        *,
        should_check: bool = True,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> subprocess.CompletedProcess[str]:
    """
    Run gh with this machine's own login, the owner's, ignoring any token in the environment.

    --- Arguments ---
    arguments
        What to pass to gh.
    should_check
        True to stop with gh's error when it fails.
    run
        Runs the process. Replaced in tests.
    --- Returns ---
        The finished process.
    """

    # Leave the platform's token out of gh's environment
    environment = {key: value for key, value in os.environ.items() if key not in TOKEN_VARIABLES}
    done = run(["gh", *arguments], capture_output=True, text=True, env=environment, timeout=GH_TIMEOUT_SECONDS)
    if should_check and done.returncode != 0:
        raise SystemExit(f"gh {' '.join(arguments[:3])} failed: {done.stderr.strip()}")

    # Return output
    return done


# Accept the account's pending invitation to a repo
def accept_invitation(settings: GithubSettings, repo: str, *, rest: Callable[..., Any] = run_rest) -> bool:
    """
    Accept the pending invitation of the token's account to a repo. Writes to GitHub.

    --- Arguments ---
    settings
        The account's token and the host.
    repo
        The repo, as "owner/name".
    rest
        Sends the requests. Replaced in tests.
    --- Returns ---
        True if there was an invitation.
    """

    # Find the repo's invitation among the account's, and accept it
    is_accepted = False
    token, host = settings.github_token, settings.github_host
    for invitation in rest(method="GET", path="/user/repository_invitations", token=token, host=host) or []:
        if invitation["repository"]["full_name"].lower() == repo.lower():
            rest(method="PATCH", path=f"/user/repository_invitations/{invitation['id']}", token=token, host=host)
            is_accepted = True
            break

    # Return output
    return is_accepted


# Give the account write access to one of the owner's repos, as the owner
def grant_write(
        settings: GithubSettings,
        repo: str,
        account_name: str,
        *,
        gh: Callable[..., subprocess.CompletedProcess[str]] = run_owner_gh,
        rest: Callable[..., Any] = run_rest,
    ) -> str | None:
    """
    Invite the account to a repo with write access using the owner's gh login, accept the invitation as the
    account, and check the result. Writes to GitHub.

    --- Arguments ---
    settings
        The account's token and the host.
    repo
        The repo, as "owner/name".
    account_name
        The account's login.
    gh
        Runs gh as the owner. Replaced in tests.
    rest
        Sends requests as the account. Replaced in tests.
    --- Returns ---
        Why it failed, or None once the account can write.
    """

    # Invite, as the owner; adding an existing collaborator only updates their permission
    invite = ["api", "-X", "PUT", f"repos/{repo}/collaborators/{account_name}", "-f", "permission=push", "--silent"]
    invited = gh(invite, should_check=False)
    if invited.returncode != 0:
        return f"The owner's gh could not invite {account_name} to {repo}: {invited.stderr.strip()}"

    # Accept, as the account, and check
    accept_invitation(settings, repo, rest=rest)
    permission = fetch_permission(settings, repo, rest=rest)
    error = None
    if permission != PERMISSION_WRITE:
        error = f"{account_name} still has {permission} access to {repo} after the invitation."

    # Return output
    return error


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: GitHub and gh are replaced."""

    # Import test tools
    import pytest
    from simplesoftwarefactory.utils.github_api import GithubSettings

    # The account's permission, from GitHub's answer; a 404 is none, and other failures raise
    settings = GithubSettings(github_token="t", board_owner="ada-lovelace")
    def make_rest(payload: object) -> Callable[..., object]:
        def rest(method: str, path: str, token: str, body: object = None, host: str = "") -> object:
            if isinstance(payload, Exception):
                raise payload
            return payload
        return rest
    can_push = make_rest({"permissions": {"push": True, "pull": True}})
    can_pull = make_rest({"permissions": {"push": False, "pull": True}})
    hidden = make_rest(GitHubApiError("GitHub returned HTTP 404 for GET /repos/a/b"))
    assert fetch_permission(settings, "a/b", rest=can_push) == PERMISSION_WRITE
    assert fetch_permission(settings, "a/b", rest=can_pull) == PERMISSION_READ
    assert fetch_permission(settings, "a/b", rest=hidden) == PERMISSION_NONE
    with pytest.raises(GitHubApiError):
        fetch_permission(settings, "a/b", rest=make_rest(GitHubApiError("GitHub returned HTTP 502")))

    # Visibility: GitHub's private flag says a repo is private; a missing or unreadable answer counts as public
    assert fetch_visibility(settings, "a/b", rest=make_rest({"private": True})) is False
    assert fetch_visibility(settings, "a/b", rest=make_rest({"private": False})) is True
    assert fetch_visibility(settings, "a/b", rest=make_rest({})) is True
    assert fetch_visibility(settings, "a/b", rest=make_rest(GitHubApiError("GitHub returned HTTP 502"))) is True

    # Granting: the owner's gh invites, the account accepts, and the result is checked
    calls: List[str] = []
    def gh_ok(arguments: List[str], *, should_check: bool = True) -> subprocess.CompletedProcess[str]:
        calls.append(" ".join(arguments))
        return subprocess.CompletedProcess(args=arguments, returncode=0, stdout="", stderr="")
    def rest_grant(method: str, path: str, token: str, body: object = None, host: str = "") -> object:
        calls.append(f"{method} {path}")
        if path == "/user/repository_invitations":
            return [{"id": 5, "repository": {"full_name": "ada-lovelace/site"}}]
        return {"permissions": {"push": True}}
    assert grant_write(settings, "ada-lovelace/site", "bot", gh=gh_ok, rest=rest_grant) is None
    assert "api -X PUT repos/ada-lovelace/site/collaborators/bot -f permission=push --silent" in calls
    assert "PATCH /user/repository_invitations/5" in calls
    def gh_fail(arguments: List[str], *, should_check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=arguments, returncode=1, stdout="", stderr="HTTP 403")
    assert "could not invite" in (grant_write(settings, "ada-lovelace/site", "bot", gh=gh_fail, rest=rest_grant) or "")

    # gh as the owner never sees the platform's token
    seen: List[Dict[str, str]] = []
    def run(command: List[str], *, env: Dict[str, str], **options: object) -> subprocess.CompletedProcess[str]:
        seen.append(env)
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="", stderr="")
    token_saved = os.environ.get("GH_TOKEN")
    os.environ["GH_TOKEN"] = "platform-token"
    try:
        run_owner_gh(["api", "user"], run=run)
    finally:
        del os.environ["GH_TOKEN"]
        if token_saved is not None:
            os.environ["GH_TOKEN"] = token_saved
    assert "GH_TOKEN" not in seen[0]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
