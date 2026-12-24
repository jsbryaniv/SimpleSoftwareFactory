# Documentation
"""
Memory Forge Engine

A forge kept in memory: pull requests, reviews and permissions in a `MemoryForge`, passed to the engine in the forge
source's options. It is the forge the tests run on: a test opens and merges pull requests through the public
functions, and plays the owner by writing a review straight into the store.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from typing import Dict, List, Set
from dataclasses import dataclass, field, replace

# Local imports
from simplesoftwarefactory.datatypes.cards import PullRef, PullState
from simplesoftwarefactory.datatypes.pulls import ForgeSource, Identity, Permission, PullReview
from simplesoftwarefactory.repos import is_owned_by


# The option of a forge source that holds its memory forge
OPTION_STORE = "store"


# One pull request on a memory forge
@dataclass(kw_only=True)
class MemoryPull:
    """
    A pull request and everything said on it.

    --- Attributes ---
    pull
        The pull request as the platform follows it.
    head
        The branch it comes from.
    base
        The branch it merges into.
    title
        Its title.
    body
        Its description.
    comments
        The comments the platform left on it, oldest first.
    review
        What reviewers have said about it. A test sets this to play the owner.
    """

    pull     : PullRef
    head     : str
    base     : str
    title    : str
    body     : str
    comments : List[str] = field(default_factory=list)
    review   : PullReview = field(default_factory=PullReview)


# A forge held in memory
@dataclass(kw_only=True)
class MemoryForge:
    """
    The pull requests of one forge, and what the platform may do on it.

    --- Attributes ---
    identity
        The account the platform acts as.
    pulls
        Every pull request, in the order they were opened.
    permission_by_repo
        What the platform may do in each repo. A repo not listed can be written to.
    owner
        The account whose repos the platform can give itself write access to, or None for none.
    repos
        The repos created or adopted through the forge, with the description each was given.
    prepared
        The repos that were prepared, in order, once per time.
    merge_error
        What every merge fails with, or None for merges that succeed.
    public_repos
        The repos anyone can read. A repo not listed is private.
    """

    identity           : Identity = field(default_factory=lambda: Identity(name="bot", email="bot@example.test"))
    pulls              : List[MemoryPull] = field(default_factory=list)
    permission_by_repo : Dict[str, Permission] = field(default_factory=dict)
    owner              : str | None = None
    repos              : Dict[str, str] = field(default_factory=dict)
    prepared           : List[str] = field(default_factory=list)
    merge_error        : str | None = None
    public_repos       : Set[str] = field(default_factory=set)


# Find the memory forge a source points at
def _get_store(source: ForgeSource) -> MemoryForge:
    """Return the source's memory forge, or raise if it has none."""

    # Read the store from the options
    store = source.options.get(OPTION_STORE)
    if not isinstance(store, MemoryForge):
        raise ValueError(f"A memory forge source needs a MemoryForge in its {OPTION_STORE!r} option, got {store!r}.")

    # Return output
    return store


# Find one stored pull request
def find_stored_pull(store: MemoryForge, *, repo: str, number: int) -> MemoryPull:
    """
    Find a pull request on a memory forge by its repo and number.

    --- Arguments ---
    store
        The memory forge.
    repo
        The pull request's repo, as "owner/name".
    number
        Its number in that repo.
    --- Returns ---
        The stored pull request, to read or to change.
    """

    # Search the stored pull requests
    found = [stored for stored in store.pulls if stored.pull.repo == repo and stored.pull.number == number]
    if len(found) == 0:
        raise ValueError(f"No pull request #{number} in {repo}.")
    stored_pull = found[0]

    # Return output
    return stored_pull


# Look up who the platform acts as
def get_identity_memory(source: ForgeSource) -> Identity:
    """
    Return the account the memory forge says the platform acts as.

    --- Arguments ---
    source
        The forge source, with its `MemoryForge` in its options.
    --- Returns ---
        The account's login and commit address.
    """

    # Read the identity
    identity = _get_store(source=source).identity

    # Return output
    return identity


# Look up what the platform may do in a repo
def get_permission_memory(source: ForgeSource, *, repo: str) -> Permission:
    """
    Return what the platform may do in a repo on the memory forge.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    --- Returns ---
        The permission set for the repo, or write access for a repo with none set.
    """

    # Read the permission, defaulting to write
    permission = _get_store(source=source).permission_by_repo.get(repo, Permission.WRITE)

    # Return output
    return permission


# Tell whether a repo is public on the memory forge
def get_visibility_memory(source: ForgeSource, *, repo: str) -> bool:
    """
    Return True if the repo is public on the memory forge: listed in its public_repos. A repo not listed is private.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    --- Returns ---
        True for a public repo.
    """

    # Return output
    return repo in _get_store(source=source).public_repos


# Ask whether the platform can give itself write access to a repo
def can_grant_write_memory(source: ForgeSource, *, repo: str) -> bool:
    """
    Tell whether a repo belongs to the memory forge's owner, whose repos the platform can open to itself.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    --- Returns ---
        True if the repo is the owner's.
    """

    # Compare the repo's owner with the forge's
    can_grant = is_owned_by(repo, _get_store(source=source).owner or "")

    # Return output
    return can_grant


# Give the platform write access to a repo
def grant_write_memory(source: ForgeSource, *, repo: str) -> str | None:
    """
    Set the platform's access to one of the owner's repos to write.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    --- Returns ---
        None once the platform can write, or why it could not be granted.
    """

    # Only the owner's repos can be opened
    store = _get_store(source=source)
    error = None
    if is_owned_by(repo, store.owner or ""):
        store.permission_by_repo[repo] = Permission.WRITE
    else:
        error = f"Write access to {repo} can't be granted here: it is not the owner's repo."

    # Return output
    return error


# Make sure a repo exists and the platform can write to it
def create_repo_memory(source: ForgeSource, *, repo: str, description: str = "") -> List[str]:
    """
    Record a repo on the memory forge, or adopt it if it is recorded already.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    description
        One line describing a repo that is created.
    --- Returns ---
        One line saying whether the repo was created or adopted.
    """

    # Create it unless it is there
    store = _get_store(source=source)
    lines = [f"Adopted {repo}"]
    if repo not in store.repos:
        store.repos[repo] = description
        lines = [f"Created {repo} (private)"]

    # Return output
    return lines


# Give a repo what the platform relies on
def prepare_repo_memory(source: ForgeSource, *, repo: str) -> List[str]:
    """
    Record that a repo was prepared on the memory forge.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    --- Returns ---
        One line saying so.
    """

    # Remember the repo
    _get_store(source=source).prepared.append(repo)
    lines = [f"{repo}: prepared"]

    # Return output
    return lines


# Find the open pull request of a branch
def find_pull_memory(source: ForgeSource, *, repo: str, branch: str) -> PullRef | None:
    """
    Find the open pull request whose head is a branch.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    branch
        The branch the pull request comes from.
    --- Returns ---
        The open pull request, or None if the branch has none.
    """

    # Search the open pull requests of the repo
    found = [
        stored.pull for stored in _get_store(source=source).pulls
        if stored.pull.repo == repo and stored.head == branch and stored.pull.state == PullState.OPEN
    ]
    pull = found[0] if len(found) > 0 else None

    # Return output
    return pull


# Read a pull request as it stands now
def get_pull_memory(source: ForgeSource, *, repo: str, number: int) -> PullRef:
    """
    Return a pull request by its number.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    --- Returns ---
        The pull request as it stands now.
    """

    # Read the stored pull request
    pull = find_stored_pull(_get_store(source=source), repo=repo, number=number).pull

    # Return output
    return pull


# Read what reviewers said about a pull request
def get_pull_review_memory(source: ForgeSource, *, repo: str, number: int, author_ignored: str) -> PullReview:
    """
    Return a pull request's review, leaving out one author's feedback.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    author_ignored
        The account whose own comments are left out: the platform's.
    --- Returns ---
        The feedback and the decision so far.
    """

    # Drop the ignored author's feedback
    review_stored = find_stored_pull(_get_store(source=source), repo=repo, number=number).review
    feedback      = tuple(item for item in review_stored.feedback if item.author != author_ignored)
    review        = replace(review_stored, feedback=feedback)

    # Return output
    return review


# Open a pull request
def open_pull_memory(source: ForgeSource, *, repo: str, head: str, base: str, title: str, body: str) -> PullRef:
    """
    Open a pull request on the memory forge.

    --- Arguments ---
    source
        The forge source.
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
        The new pull request, numbered one past the repo's highest.
    """

    # Number the pull request and store it
    store  = _get_store(source=source)
    number = max([stored.pull.number for stored in store.pulls if stored.pull.repo == repo], default=0) + 1
    pull   = PullRef(number=number, state=PullState.OPEN, url=f"https://forge.test/{repo}/pull/{number}", repo=repo)
    store.pulls.append(MemoryPull(pull=pull, head=head, base=base, title=title, body=body))

    # Return output
    return pull


# Merge a pull request
def merge_pull_memory(source: ForgeSource, *, repo: str, number: int, head_ref: str | None = None) -> str | None:
    """
    Merge a pull request, unless the memory forge is set to refuse merges or the pull request has moved on.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    head_ref
        The commit the pull request must still end at. None merges whatever is there.
    --- Returns ---
        None once merged, or why the forge refused.
    """

    # Refuse when merges are refused, or when the head is not the one named
    store = _get_store(source=source)
    stored_pull = find_stored_pull(store, repo=repo, number=number)
    error = store.merge_error
    if error is None and head_ref is not None and stored_pull.pull.head_ref != head_ref:
        error = f"Head commit is {stored_pull.pull.head_ref}, not {head_ref}."

    # Mark the pull request merged
    if error is None:
        stored_pull.pull = replace(stored_pull.pull, state=PullState.MERGED)

    # Return output
    return error


# Comment on a pull request
def comment_on_pull_memory(source: ForgeSource, *, repo: str, number: int, body: str) -> None:
    """
    Add a comment to a pull request.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    body
        The comment.
    """

    # Keep the comment on the stored pull request
    find_stored_pull(_get_store(source=source), repo=repo, number=number).comments.append(body)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import pytest
    from simplesoftwarefactory.datatypes.pulls import Feedback, ReviewDecision

    # A pull request is opened, found by its branch and read by its number
    store  = MemoryForge(permission_by_repo={"grace/site": Permission.READ})
    source = ForgeSource(engine="memory", options={OPTION_STORE: store})
    pull   = open_pull_memory(source, repo="grace/chess", head="card/5-add-castling", base="main", title="Add castling",
                              body="Closes #5")
    assert (pull.number, pull.state, pull.repo) == (1, PullState.OPEN, "grace/chess")
    assert find_pull_memory(source, repo="grace/chess", branch="card/5-add-castling") == pull
    assert find_pull_memory(source, repo="grace/chess", branch="card/6-other") is None
    assert get_pull_memory(source, repo="grace/chess", number=1) == pull
    with pytest.raises(ValueError):
        get_pull_memory(source, repo="grace/chess", number=2)

    # The owner's review is read without the platform's own comments
    stored_pull        = find_stored_pull(store, repo="grace/chess", number=1)
    stored_pull.review = PullReview(
        feedback=(Feedback(ref="c-1", author="grace", text="Rename it."), Feedback(ref="c-2", author="bot", text="Ok")),
        decision=ReviewDecision.CHANGES,
        changes_ref="r-1",
    )
    review = get_pull_review_memory(source, repo="grace/chess", number=1, author_ignored="bot")
    assert [item.ref for item in review.feedback] == ["c-1"] and review.decision == ReviewDecision.CHANGES

    # Comments are kept, a refused merge says why, and a merge closes the branch's pull request
    comment_on_pull_memory(source, repo="grace/chess", number=1, body="Renamed.")
    assert stored_pull.comments == ["Renamed."]
    store.merge_error = "not mergeable"
    assert merge_pull_memory(source, repo="grace/chess", number=1) == "not mergeable"
    store.merge_error = None
    assert merge_pull_memory(source, repo="grace/chess", number=1) is None
    assert get_pull_memory(source, repo="grace/chess", number=1).state == PullState.MERGED
    assert find_pull_memory(source, repo="grace/chess", branch="card/5-add-castling") is None

    # Permissions default to write, and identity is the store's
    assert get_permission_memory(source, repo="grace/chess") == Permission.WRITE
    assert get_permission_memory(source, repo="grace/site") == Permission.READ
    assert get_identity_memory(source).name == "bot"

    # Repos are private unless listed as public
    assert get_visibility_memory(source, repo="grace/chess") is False
    store.public_repos.add("grace/chess")
    assert get_visibility_memory(source, repo="grace/chess") is True

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
