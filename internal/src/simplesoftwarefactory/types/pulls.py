# Documentation
"""
Pull Requests

The shared vocabulary of the forge, the place a project's code is hosted and reviewed: who the platform acts as, what
it may do in a repo, and what the owner said about a pull request. The pull request itself, `PullRef`, lives with the
card types, since a card carries its pull requests.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from enum import StrEnum
from typing import Any, Dict, Tuple
from dataclasses import dataclass, field


# What a reviewer decided about a pull request
class ReviewDecision(StrEnum):
    """The outcome of a pull request's review, once there is one."""

    APPROVED = "approved"
    CHANGES  = "changes"


# What the platform's account may do in a repo
class Permission(StrEnum):
    """How much access the platform has to a repo."""

    WRITE = "write"   # Push branches and open pull requests
    READ  = "read"    # See the repo, but not change it
    NONE  = "none"    # The repo is hidden from the account, or does not exist


# Which forge a project's code is on, and how to reach it
@dataclass(frozen=True, kw_only=True)
class ForgeSource:
    """
    One forge: the engine that speaks to it, and what that engine needs to reach it.

    --- Attributes ---
    engine
        The forge engine's name, as the config gives it.
    options
        What the engine needs: the forge's host and credentials.
    """

    engine  : str
    options : Dict[str, Any] = field(default_factory=dict, repr=False)


# Who the platform acts as on a forge
@dataclass(frozen=True, kw_only=True)
class Identity:
    """
    The account the platform's commits, pull requests and comments are made as.

    --- Attributes ---
    name
        The account's login.
    email
        The address its commits carry, so the forge links them to the account.
    """

    name  : str
    email : str


# One thing the owner said on a pull request
@dataclass(frozen=True, kw_only=True)
class Feedback:
    """
    One comment or review on a pull request.

    --- Attributes ---
    ref
        A name for it that never changes, so it is handed to the worker once.
    author
        Who wrote it.
    text
        What it says.
    """

    ref    : str
    author : str
    text   : str


# Where a pull request's review stands
@dataclass(frozen=True, kw_only=True)
class PullReview:
    """
    What reviewers have said about a pull request so far.

    --- Attributes ---
    feedback
        Every comment and review, oldest first, leaving out the platform's own.
    decision
        The review's outcome, or None while nobody has decided.
    changes_ref
        A name for the latest request for changes, so the worker is handed it once.
    """

    feedback    : Tuple[Feedback, ...] = ()
    decision    : ReviewDecision | None = None
    changes_ref : str | None = None


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A review with nothing said and nothing decided is the default
    review = PullReview()
    assert review.feedback == () and review.decision is None

    # Decisions and permissions read as plain words
    assert ReviewDecision("approved") is ReviewDecision.APPROVED
    assert Permission.WRITE == "write"

    # A source never prints its options, which may hold a token
    source = ForgeSource(engine="github", options={"token": "secret"})
    assert "secret" not in repr(source)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
