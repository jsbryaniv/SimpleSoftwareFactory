# Documentation
"""
Grant Access Command

Gives the platform's account write access to one of the owner's repos, so a card can change it: the platform
pushes the worker's branch there and opens the pull request. A top-level agent runs it when the platform says a
card needs that access; the owner can run it too.

How the access is granted is the forge engine's business. The command refuses:
- when run by a manager or a worker, since granting acts as the owner;
- for a repo the forge says the platform can't open to itself, which needs its own owner to grant the access.

Usage:
    python -m simplesoftwarefactory.commands.grant_access --repo ada-lovelace/ada-lovelace.github.io
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

# Regular imports
import argparse
import os

# Local imports
from simplesoftwarefactory.forge.core import can_grant_write, get_identity, get_permission, grant_write
from simplesoftwarefactory.roles.board_actions import ROLE_MANAGER, ROLE_WORKER
from simplesoftwarefactory.roles.run import ROLE_VARIABLE
from simplesoftwarefactory.repos import REPO_PATTERN
from simplesoftwarefactory.settings import load_settings


# ------------------------------------
# --- Functions
# ------------------------------------

# Decide whether a grant is allowed
def check_grant(forge: ForgeSource, repo: str, *, environment: Mapping[str, str]) -> str | None:
    """
    Decide whether write access to a repo may be granted by whoever runs the command.

    --- Arguments ---
    forge
        The forge the repo is on.
    repo
        The repo, as "owner/name".
    environment
        The variables the command was run with, which say which role runs it.
    --- Returns ---
        Why the grant is refused, or None if it may go ahead.
    """

    # Team members below the top never act as the owner; the repo must be one the platform can open
    reason = None
    if environment.get(ROLE_VARIABLE) in (ROLE_MANAGER, ROLE_WORKER):
        reason = "Managers and workers can't grant access: it acts as the owner. Ask the overseer or the owner."
    elif REPO_PATTERN.match(repo) is None:
        reason = f"{repo!r} is not a repo name (owner/name)."
    elif not can_grant_write(forge, repo=repo):
        reason = f"The platform can't give itself access to {repo}: its owner has to invite the platform's account."

    # Return output
    return reason


# Grant the platform write access to one of the owner's repos
def grant(forge: ForgeSource, repo: str, *, environment: Mapping[str, str]) -> str:
    """
    Grant the platform's account write access to a repo, if allowed. Writes to the forge. A refused or failed
    grant raises ValueError.

    --- Arguments ---
    forge
        The forge the repo is on.
    repo
        The repo, as "owner/name".
    environment
        The variables the command was run with.
    --- Returns ---
        What happened, ending with the account's access after.
    """

    # Refuse, or grant and check
    reason = check_grant(forge, repo, environment=environment)
    if reason is not None:
        raise ValueError(reason)
    error = grant_write(forge, repo=repo)
    if error is not None:
        raise ValueError(error)
    account_name = get_identity(forge).name
    line = f"Granted {account_name} write access to {repo}. Access now: {get_permission(forge, repo=repo)}."

    # Return output
    return line


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the grant-access command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(
        prog="grant_access",
        description="Give the platform's account write access to one of the owner's repos.",
    )
    parser.add_argument("--repo", required=True, help="owner/name, one of the owner's repos.")
    arguments = parser.parse_args(arguments_line)

    # Grant, or stop with the reason
    try:
        print(grant(load_settings().forge, arguments.repo, environment=dict(os.environ)))
    except ValueError as error:
        raise SystemExit(str(error)) from error

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Grants on a memory forge."""

    # Import test tools
    import pytest
    from simplesoftwarefactory.datatypes.pulls import ForgeSource, Permission
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE, MemoryForge

    # A forge where the owner is ada-lovelace and the platform can only read the owner's site
    store = MemoryForge(owner="ada-lovelace", permission_by_repo={"Ada-Lovelace/site": Permission.READ})
    forge = ForgeSource(engine="memory", options={OPTION_STORE: store})

    # Managers, workers, other owners' repos and bad names are refused, and nothing changes
    refusals = [
        ({ROLE_VARIABLE: ROLE_MANAGER}, "Ada-Lovelace/site", "can't grant access"),
        ({ROLE_VARIABLE: ROLE_WORKER}, "Ada-Lovelace/site", "can't grant access"),
        ({}, "someone/site", "its owner has to invite"),
        ({}, "not-a-repo", "not a repo name"),
    ]
    for environment, repo, expected in refusals:
        with pytest.raises(ValueError, match=expected):
            grant(forge, repo, environment=environment)
    assert store.permission_by_repo == {"Ada-Lovelace/site": Permission.READ}

    # The owner's repo is granted, whoever else runs the command
    line = grant(forge, "Ada-Lovelace/site", environment={ROLE_VARIABLE: "overseer"})
    assert line == "Granted bot write access to Ada-Lovelace/site. Access now: write."

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
