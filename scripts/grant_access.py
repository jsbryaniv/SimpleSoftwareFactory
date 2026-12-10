# Documentation
"""
Grant Access

Gives the bot Write on one of the owner's repos, so a card can change it (cross-repo work: the
platform pushes the worker's branch there and opens the pull request). The overseer runs it when the
platform tells her a card needs Write on one of the owner's repos; the owner can run it too.

It uses the owner's own `gh` login on this machine to invite the bot, then accepts the invitation as
the bot and prints the bot's access after. It refuses:
- when run by a manager (SSF_ROLE=manager): managers act as the bot and must never
  use the owner's login;
- for a repo the owner doesn't own (its owner isn't the board's owner): someone else's repo
  needs its owner to invite the bot.

Usage:
    python scripts/grant_access.py --repo ada-lovelace/ada-lovelace.github.io
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Mapping
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings

# Regular imports
import os
import argparse

# Local imports
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.manager import ROLE_MANAGER, ROLE_VARIABLE
from simplesoftwarefactory.dispatcher import fetch_commit_author
from simplesoftwarefactory.repo_access import REPO_PATTERN, get_bot_permission, grant_bot_write
from simplesoftwarefactory.repo_access import is_owners_repo


# ------------------------------------
# --- Functions
# ------------------------------------

# Decide whether this grant is allowed
def check_grant(settings: Settings, repo: str, environment: Mapping[str, str]) -> str | None:
    """Return why the grant is refused, or None if it may go ahead."""
    if environment.get(ROLE_VARIABLE) == ROLE_MANAGER:
        return ("Managers can't grant access: it uses the owner's login. Ask the overseer or the "
                "owner.")
    if REPO_PATTERN.match(repo) is None:
        return f"{repo!r} is not a repo name (owner/name)."
    if not is_owners_repo(settings=settings, repo=repo):
        return (f"{repo} isn't the board owner's ({settings.board_owner}'s) repo, so its owner "
                f"has to invite the bot.")
    return None


# Grant the bot Write on one of the owner's repos
def grant(settings: Settings, repo: str, environment: Mapping[str, str], *,
          bot_login: str, granter: Callable[..., str | None] = grant_bot_write,
          permission_of: Callable[..., str] = get_bot_permission) -> str:
    """
    Grant the bot Write on the repo, if allowed. Writes to GitHub.

    Returns
    -------
    str
        What happened, ending with the bot's access after.

    Raises
    ------
    SystemExit
        If the grant is refused or fails.
    """
    refused = check_grant(settings=settings, repo=repo, environment=environment)
    if refused is not None:
        raise SystemExit(refused)
    problem = granter(settings=settings, repo=repo, bot_login=bot_login)
    if problem is not None:
        raise SystemExit(problem)
    permission = permission_of(settings=settings, repo=repo)
    return f"Granted {bot_login} Write on {repo}. Access now: {permission}."


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""
    parser = argparse.ArgumentParser(description="Give the bot Write on one of the owner's repos.")
    parser.add_argument("--repo", required=True, help="owner/name, one of the owner's repos.")
    arguments = parser.parse_args()
    settings = load_settings()
    environment = dict(os.environ)
    refused = check_grant(settings=settings, repo=arguments.repo, environment=environment)
    if refused is not None:
        raise SystemExit(refused)
    bot_login = fetch_commit_author(settings=settings).name
    print(grant(settings=settings, repo=arguments.repo, environment=environment,
                bot_login=bot_login))
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: the grant itself is stubbed."""

    # Local imports used only by the test
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings

    # Managers and other owners' repos are refused; the owner's repo is granted
    settings = Settings(github_token="t", board_owner="ada-lovelace")
    granted: list[str] = []
    def granter(settings: Any, repo: str, bot_login: str) -> str | None:
        granted.append(repo)
        return None
    for environment, repo, expected in (
        ({ROLE_VARIABLE: ROLE_MANAGER}, "ada-lovelace/site", "Managers can't"),
        ({}, "someone/site", "isn't the board owner's"),
        ({}, "not-a-repo", "not a repo name"),
    ):
        try:
            grant(settings=settings, repo=repo, environment=environment, bot_login="bot",
                  granter=granter, permission_of=lambda settings, repo: "write")
            raise AssertionError(f"Expected {repo} to be refused")
        except SystemExit as error:
            assert expected in str(error), error
    assert granted == []
    line = grant(settings=settings, repo="Ada-Lovelace/site", environment={"x": "overseer"},
                 bot_login="bot", granter=granter, permission_of=lambda settings, repo: "write")
    assert line == "Granted bot Write on Ada-Lovelace/site. Access now: write."
    assert granted == ["Ada-Lovelace/site"]

    # A failed grant stops with its error
    try:
        grant(settings=settings, repo="ada-lovelace/site", environment={}, bot_login="bot",
              granter=lambda **_: "HTTP 403", permission_of=lambda settings, repo: "read")
        raise AssertionError("Expected a failed grant to stop")
    except SystemExit as error:
        assert "HTTP 403" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
