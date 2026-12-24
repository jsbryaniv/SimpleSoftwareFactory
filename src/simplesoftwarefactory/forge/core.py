# Documentation
"""
Forge

The public entry points for the forge, the place a project's code is hosted and reviewed: who the platform acts as
there, what it may do in a repo, and opening, reading, merging and commenting on pull requests. Each forge is an engine
in `engines/`; this file lists them in routers and exposes one function per operation, which runs the engine the
source names. Git itself (cloning, branching, pushing) is the same on every forge and lives elsewhere.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from typing import List

# Local imports
from simplesoftwarefactory.utils.function_router import FunctionRouterBase
from simplesoftwarefactory.datatypes.cards import PullRef
from simplesoftwarefactory.datatypes.pulls import ForgeSource, Identity, Permission, PullReview



# Route "look up who the platform acts as" to its engine
class GetIdentityRouter(FunctionRouterBase[Identity]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., Identity]:
        from simplesoftwarefactory.forge.engines.memory import get_identity_memory
        return get_identity_memory

    # Load the github engine
    def github(self) -> Callable[..., Identity]:
        from simplesoftwarefactory.forge.engines.github.core import get_identity_github
        return get_identity_github


# Route "look up what the platform may do in a repo" to its engine
class GetPermissionRouter(FunctionRouterBase[Permission]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., Permission]:
        from simplesoftwarefactory.forge.engines.memory import get_permission_memory
        return get_permission_memory

    # Load the github engine
    def github(self) -> Callable[..., Permission]:
        from simplesoftwarefactory.forge.engines.github.core import get_permission_github
        return get_permission_github


class GetVisibilityRouter(FunctionRouterBase[bool]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., bool]:
        from simplesoftwarefactory.forge.engines.memory import get_visibility_memory
        return get_visibility_memory

    # Load the github engine
    def github(self) -> Callable[..., bool]:
        from simplesoftwarefactory.forge.engines.github.core import get_visibility_github
        return get_visibility_github


# Route "ask whether the platform can give itself write access to a repo" to its engine
class CanGrantWriteRouter(FunctionRouterBase[bool]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., bool]:
        from simplesoftwarefactory.forge.engines.memory import can_grant_write_memory
        return can_grant_write_memory

    # Load the github engine
    def github(self) -> Callable[..., bool]:
        from simplesoftwarefactory.forge.engines.github.core import can_grant_write_github
        return can_grant_write_github


# Route "give the platform write access to a repo" to its engine
class GrantWriteRouter(FunctionRouterBase[str | None]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.forge.engines.memory import grant_write_memory
        return grant_write_memory

    # Load the github engine
    def github(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.forge.engines.github.core import grant_write_github
        return grant_write_github


# Route "make sure a repo exists and the platform can write to it" to its engine
class CreateRepoRouter(FunctionRouterBase[List[str]]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.forge.engines.memory import create_repo_memory
        return create_repo_memory

    # Load the github engine
    def github(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.forge.engines.github.core import create_repo_github
        return create_repo_github


# Route "give a repo what the platform relies on" to its engine
class PrepareRepoRouter(FunctionRouterBase[List[str]]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.forge.engines.memory import prepare_repo_memory
        return prepare_repo_memory

    # Load the github engine
    def github(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.forge.engines.github.core import prepare_repo_github
        return prepare_repo_github


# Route "find the open pull request of a branch" to its engine
class FindPullRouter(FunctionRouterBase[PullRef | None]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., PullRef | None]:
        from simplesoftwarefactory.forge.engines.memory import find_pull_memory
        return find_pull_memory

    # Load the github engine
    def github(self) -> Callable[..., PullRef | None]:
        from simplesoftwarefactory.forge.engines.github.core import find_pull_github
        return find_pull_github


# Route "read a pull request as it stands now" to its engine
class GetPullRouter(FunctionRouterBase[PullRef]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., PullRef]:
        from simplesoftwarefactory.forge.engines.memory import get_pull_memory
        return get_pull_memory

    # Load the github engine
    def github(self) -> Callable[..., PullRef]:
        from simplesoftwarefactory.forge.engines.github.core import get_pull_github
        return get_pull_github


# Route "read what reviewers said about a pull request" to its engine
class GetPullReviewRouter(FunctionRouterBase[PullReview]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., PullReview]:
        from simplesoftwarefactory.forge.engines.memory import get_pull_review_memory
        return get_pull_review_memory

    # Load the github engine
    def github(self) -> Callable[..., PullReview]:
        from simplesoftwarefactory.forge.engines.github.core import get_pull_review_github
        return get_pull_review_github


# Route "open a pull request" to its engine
class OpenPullRouter(FunctionRouterBase[PullRef]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., PullRef]:
        from simplesoftwarefactory.forge.engines.memory import open_pull_memory
        return open_pull_memory

    # Load the github engine
    def github(self) -> Callable[..., PullRef]:
        from simplesoftwarefactory.forge.engines.github.core import open_pull_github
        return open_pull_github


# Route "merge a pull request" to its engine
class MergePullRouter(FunctionRouterBase[str | None]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.forge.engines.memory import merge_pull_memory
        return merge_pull_memory

    # Load the github engine
    def github(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.forge.engines.github.core import merge_pull_github
        return merge_pull_github


# Route "comment on a pull request" to its engine
class CommentOnPullRouter(FunctionRouterBase[None]):
    """The forge engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.forge.engines.memory import comment_on_pull_memory
        return comment_on_pull_memory

    # Load the github engine
    def github(self) -> Callable[..., None]:
        from simplesoftwarefactory.forge.engines.github.core import comment_on_pull_github
        return comment_on_pull_github


# The routers every forge call goes through
_ROUTER_GET_IDENTITY    = GetIdentityRouter()
_ROUTER_GET_PERMISSION  = GetPermissionRouter()
_ROUTER_GET_VISIBILITY  = GetVisibilityRouter()
_ROUTER_CAN_GRANT_WRITE = CanGrantWriteRouter()
_ROUTER_GRANT_WRITE     = GrantWriteRouter()
_ROUTER_CREATE_REPO     = CreateRepoRouter()
_ROUTER_PREPARE_REPO    = PrepareRepoRouter()
_ROUTER_FIND_PULL       = FindPullRouter()
_ROUTER_GET_PULL        = GetPullRouter()
_ROUTER_GET_PULL_REVIEW = GetPullReviewRouter()
_ROUTER_OPEN_PULL       = OpenPullRouter()
_ROUTER_MERGE_PULL      = MergePullRouter()
_ROUTER_COMMENT_ON_PULL = CommentOnPullRouter()


# Look up who the platform acts as
def get_identity(source: ForgeSource) -> Identity:
    """
    Find the account the platform's commits and comments are made as.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    --- Returns ---
        The account's login and commit address.
    """

    # Run the forge's engine
    identity = _ROUTER_GET_IDENTITY(source=source, engine=source.engine)

    # Return output
    return identity


# Look up what the platform may do in a repo
def get_permission(source: ForgeSource, *, repo: str) -> Permission:
    """
    Find how much access the platform's account has to a repo.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    --- Returns ---
        Write, read, or none.
    """

    # Run the forge's engine
    permission = _ROUTER_GET_PERMISSION(source=source, repo=repo, engine=source.engine)

    # Return output
    return permission


# Ask whether anyone can read a repo
def is_repo_public(source: ForgeSource, *, repo: str) -> bool:
    """
    Tell whether a repo is public, so what is written in it is read by anyone. A repo whose answer cannot be read
    counts as public.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    --- Returns ---
        True for a public repo.
    """

    # Run the forge's engine
    is_public = _ROUTER_GET_VISIBILITY(source=source, repo=repo, engine=source.engine)

    # Return output
    return is_public


# Ask whether the platform can give itself write access to a repo
def can_grant_write(source: ForgeSource, *, repo: str) -> bool:
    """
    Tell whether the platform can get its own account write access to a repo, without the owner doing anything:
    true for the owner's own repos on a forge where this machine also holds the owner's login.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    --- Returns ---
        True if `grant_write` can be tried for the repo.
    """

    # Run the forge's engine
    can_grant = _ROUTER_CAN_GRANT_WRITE(source=source, repo=repo, engine=source.engine)

    # Return output
    return can_grant


# Give the platform write access to a repo
def grant_write(source: ForgeSource, *, repo: str) -> str | None:
    """
    Give the platform's account write access to one of the owner's repos, acting as the owner.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    --- Returns ---
        None once the account can write, or why it could not be granted.
    """

    # Run the forge's engine
    error = _ROUTER_GRANT_WRITE(source=source, repo=repo, engine=source.engine)

    # Return output
    return error


# Make sure a repo exists and the platform can write to it
def create_repo(source: ForgeSource, *, repo: str, description: str = "") -> List[str]:
    """
    Create a private repo for a project, or adopt the one that is already there, and make sure the platform's
    account can write to it. A forge where the platform may not create repos adopts only, and raises ToolError for
    a repo that is missing or not writable.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    description
        One line describing a repo that is created.
    --- Returns ---
        One line per thing done.
    """

    # Run the forge's engine
    lines = _ROUTER_CREATE_REPO(source=source, repo=repo, description=description, engine=source.engine)

    # Return output
    return lines


# Give a repo what the platform relies on
def prepare_repo(source: ForgeSource, *, repo: str) -> List[str]:
    """
    Give a project's repo the settings, labels and automation the platform relies on. Safe to run again; a step
    the platform's account is not allowed to take is skipped and said.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name". It needs at least one commit.
    --- Returns ---
        One line per thing done or skipped.
    """

    # Run the forge's engine
    lines = _ROUTER_PREPARE_REPO(source=source, repo=repo, engine=source.engine)

    # Return output
    return lines


# Find the open pull request of a branch
def find_pull(source: ForgeSource, *, repo: str, branch: str) -> PullRef | None:
    """
    Find the open pull request whose head is a branch.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    branch
        The branch the pull request comes from.
    --- Returns ---
        The open pull request, or None if the branch has none.
    """

    # Run the forge's engine
    pull = _ROUTER_FIND_PULL(source=source, repo=repo, branch=branch, engine=source.engine)

    # Return output
    return pull


# Read a pull request as it stands now
def get_pull(source: ForgeSource, *, repo: str, number: int) -> PullRef:
    """
    Read a pull request by its number.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    --- Returns ---
        The pull request as it stands now.
    """

    # Run the forge's engine
    pull = _ROUTER_GET_PULL(source=source, repo=repo, number=number, engine=source.engine)

    # Return output
    return pull


# Read what reviewers said about a pull request
def get_pull_review(source: ForgeSource, *, repo: str, number: int, author_ignored: str) -> PullReview:
    """
    Read a pull request's comments, reviews and review decision.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    author_ignored
        The account whose own comments are left out: the platform's.
    --- Returns ---
        The feedback and the decision so far.
    """

    # Run the forge's engine
    review = _ROUTER_GET_PULL_REVIEW(
        source=source,
        repo=repo,
        number=number,
        author_ignored=author_ignored,
        engine=source.engine,
    )

    # Return output
    return review


# Open a pull request
def open_pull(source: ForgeSource, *, repo: str, head: str, base: str, title: str, body: str) -> PullRef:
    """
    Open a pull request from one branch into another.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    head
        The branch the work is on.
    base
        The branch it merges into.
    title
        The pull request's title.
    body
        Its description.
    --- Returns ---
        The new pull request.
    """

    # Run the forge's engine
    pull = _ROUTER_OPEN_PULL(
        source=source,
        repo=repo,
        head=head,
        base=base,
        title=title,
        body=body,
        engine=source.engine,
    )

    # Return output
    return pull


# Merge a pull request
def merge_pull(source: ForgeSource, *, repo: str, number: int, head_ref: str | None = None) -> str | None:
    """
    Merge a pull request, the way the owner would with the merge button.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    head_ref
        The commit the pull request must still end at, so nothing untested is merged. None merges whatever is there.
    --- Returns ---
        None once merged, or why the forge refused.
    """

    # Run the forge's engine
    error = _ROUTER_MERGE_PULL(source=source, repo=repo, number=number, head_ref=head_ref, engine=source.engine)

    # Return output
    return error


# Comment on a pull request
def comment_on_pull(source: ForgeSource, *, repo: str, number: int, body: str) -> None:
    """
    Add a comment to a pull request.

    --- Arguments ---
    source
        Which forge, and how to reach it.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    body
        The comment.
    """

    # Run the forge's engine
    _ROUTER_COMMENT_ON_PULL(source=source, repo=repo, number=number, body=body, engine=source.engine)



# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import pytest
    from simplesoftwarefactory.datatypes.cards import PullState
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE, MemoryForge

    # A pull request is opened, found, commented on and merged through the public functions
    source = ForgeSource(engine="memory", options={OPTION_STORE: MemoryForge()})
    pull   = open_pull(source, repo="grace/chess", head="card/5-add-castling", base="main", title="Castle", body="")
    assert find_pull(source, repo="grace/chess", branch="card/5-add-castling") == pull
    comment_on_pull(source, repo="grace/chess", number=pull.number, body="Ready.")
    assert get_pull_review(source, repo="grace/chess", number=pull.number, author_ignored="bot").decision is None
    assert merge_pull(source, repo="grace/chess", number=pull.number) is None
    assert get_pull(source, repo="grace/chess", number=pull.number).state == PullState.MERGED

    # The platform's account and its access come from the forge
    assert get_identity(source).name == "bot"
    assert get_permission(source, repo="grace/chess") == Permission.WRITE
    assert not can_grant_write(source, repo="grace/chess")
    assert "can't be granted" in (grant_write(source, repo="grace/chess") or "")

    # A project's repo is created and prepared through the forge
    assert create_repo(source, repo="grace/chess", description="Chess club") == ["Created grace/chess (private)"]
    assert create_repo(source, repo="grace/chess") == ["Adopted grace/chess"]
    assert prepare_repo(source, repo="grace/chess") == ["grace/chess: prepared"]

    # An unknown engine fails at once, naming the engines there are
    with pytest.raises(ValueError):
        get_identity(ForgeSource(engine="sourcehut"))

    # Every engine accepts each public function's arguments
    _ROUTER_GET_IDENTITY.check_engines(reference=get_identity)
    _ROUTER_GET_PERMISSION.check_engines(reference=get_permission)
    _ROUTER_CAN_GRANT_WRITE.check_engines(reference=can_grant_write)
    _ROUTER_GRANT_WRITE.check_engines(reference=grant_write)
    _ROUTER_CREATE_REPO.check_engines(reference=create_repo)
    _ROUTER_PREPARE_REPO.check_engines(reference=prepare_repo)
    _ROUTER_FIND_PULL.check_engines(reference=find_pull)
    _ROUTER_GET_PULL.check_engines(reference=get_pull)
    _ROUTER_GET_PULL_REVIEW.check_engines(reference=get_pull_review)
    _ROUTER_OPEN_PULL.check_engines(reference=open_pull)
    _ROUTER_MERGE_PULL.check_engines(reference=merge_pull)
    _ROUTER_COMMENT_ON_PULL.check_engines(reference=comment_on_pull)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
