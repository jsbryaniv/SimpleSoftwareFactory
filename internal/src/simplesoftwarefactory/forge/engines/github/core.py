# Documentation
"""
GitHub Forge Engine

A forge on GitHub: github.com or a GitHub Enterprise server. This file fits GitHub's pull requests and permissions to
the shared types; `pulls.py` beside it speaks GitHub's API.

A source for this engine carries two options: `token`, and optionally `host` for a GitHub Enterprise server.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.board.engines.github_projects.api import PullRef as PullRefGithub

# Local imports
from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
from simplesoftwarefactory.repo_access import get_bot_permission
from simplesoftwarefactory.utils.github_api import HOST_GITHUB, run_graphql, run_rest
from simplesoftwarefactory.datatypes.cards import Mergeable, PullRef, PullState
from simplesoftwarefactory.datatypes.pulls import Feedback, ForgeSource, Identity, Permission, PullReview
from simplesoftwarefactory.datatypes.pulls import ReviewDecision
from simplesoftwarefactory.forge.engines.github.pulls import fetch_pull_state, fetch_pull_status, open_pull_request
from simplesoftwarefactory.forge.engines.github.pulls import comment_on_pull as comment_on_pull_api
from simplesoftwarefactory.forge.engines.github.pulls import merge_pull as merge_pull_api


# The options a GitHub source carries
OPTION_TOKEN = "token"
OPTION_HOST  = "host"

# The address GitHub gives every account for commits, so they link to its profile
EMAIL_NOREPLY = "{user_id}+{login}@users.noreply.{host}"


# Build the credentials the GitHub calls take
def _get_settings(source: ForgeSource) -> Settings:
    """Return the token and host from a source's options."""
    return Settings(
        github_token=source.options[OPTION_TOKEN],
        board_owner="",
        github_host=source.options.get(OPTION_HOST, HOST_GITHUB),
    )


# Fit one GitHub pull request to the shared type
def convert_pull(pull_github: PullRefGithub, *, repo: str) -> PullRef:
    """
    Turn a pull request as GitHub describes it into a shared pull request.

    --- Arguments ---
    pull_github
        The pull request as read from GitHub.
    repo
        The repo it was read from, used when GitHub's answer does not name it.
    --- Returns ---
        The same pull request in the shared type.
    """

    # Assemble the shared pull request
    pull = PullRef(
        number=pull_github.number,
        state=PullState(pull_github.state),
        url=pull_github.url,
        repo=pull_github.repo or repo,
        mergeable=Mergeable(pull_github.mergeable),
        head_ref=pull_github.head_oid,
    )

    # Return output
    return pull


# Look up who the platform acts as
def get_identity_github(source: ForgeSource) -> Identity:
    """
    Ask GitHub which account the token belongs to.

    --- Arguments ---
    source
        The forge source, with a token and optionally a host.
    --- Returns ---
        The account's login and its no-reply commit address.
    """

    # Ask GitHub who the token belongs to
    settings = _get_settings(source=source)
    viewer   = run_graphql(
        query="{ viewer { login databaseId } }",
        variables={},
        token=settings.github_token,
        host=settings.github_host,
    )["viewer"]

    # Build the address GitHub links to the account
    email    = EMAIL_NOREPLY.format(user_id=viewer["databaseId"], login=viewer["login"], host=settings.github_host)
    identity = Identity(name=viewer["login"], email=email)

    # Return output
    return identity


# Look up what the platform may do in a repo
def get_permission_github(source: ForgeSource, *, repo: str) -> Permission:
    """
    Ask GitHub how much access the token's account has to a repo.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    --- Returns ---
        Write, read, or none for a repo GitHub hides from the account.
    """

    # Ask GitHub
    permission = Permission(get_bot_permission(settings=_get_settings(source=source), repo=repo))

    # Return output
    return permission


# Find the open pull request of a branch
def find_pull_github(source: ForgeSource, *, repo: str, branch: str) -> PullRef | None:
    """
    Find the open pull request whose head is a branch of the repo.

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

    # List the open pull requests from this branch
    settings = _get_settings(source=source)
    owner    = repo.split("/", 1)[0]
    found    = run_rest(
        method="GET",
        path=f"/repos/{repo}/pulls?state=open&head={owner}:{branch}",
        token=settings.github_token,
        host=settings.github_host,
    )

    # Take the first, if there is one
    pull = None
    if found:
        pull = PullRef(number=found[0]["number"], state=PullState.OPEN, url=found[0]["html_url"], repo=repo)

    # Return output
    return pull


# Read a pull request as it stands now
def get_pull_github(source: ForgeSource, *, repo: str, number: int) -> PullRef:
    """
    Read a pull request from GitHub by its number.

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

    # Read it and fit it to the shared type
    pull_github = fetch_pull_state(settings=_get_settings(source=source), repo=repo, number=number)
    pull        = convert_pull(pull_github=pull_github, repo=repo)

    # Return output
    return pull


# Read what reviewers said about a pull request
def get_pull_review_github(source: ForgeSource, *, repo: str, number: int, author_ignored: str) -> PullReview:
    """
    Read a pull request's comments, reviews and review decision from GitHub.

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

    # Read the review and fit it to the shared type
    status = fetch_pull_status(
        settings=_get_settings(source=source),
        repo=repo,
        number=number,
        ignore_login=author_ignored,
    )
    review = PullReview(
        feedback=tuple(Feedback(ref=item.ref, author=item.author, text=item.text) for item in status.feedback),
        decision=ReviewDecision(status.decision) if status.decision is not None else None,
        changes_ref=status.changes_ref,
    )

    # Return output
    return review


# Open a pull request
def open_pull_github(source: ForgeSource, *, repo: str, head: str, base: str, title: str, body: str) -> PullRef:
    """
    Open a pull request on GitHub.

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
        The new pull request.
    """

    # Open it and fit it to the shared type
    pull_github = open_pull_request(
        settings=_get_settings(source=source),
        repo=repo,
        head=head,
        base=base,
        title=title,
        body=body,
    )
    pull = convert_pull(pull_github=pull_github, repo=repo)

    # Return output
    return pull


# Merge a pull request
def merge_pull_github(source: ForgeSource, *, repo: str, number: int) -> str | None:
    """
    Merge a pull request on GitHub, retrying briefly while GitHub is still checking it.

    --- Arguments ---
    source
        The forge source.
    repo
        The repo, as "owner/name".
    number
        The pull request's number.
    --- Returns ---
        None once merged, or why GitHub refused.
    """

    # Merge it
    error = merge_pull_api(settings=_get_settings(source=source), repo=repo, number=number)

    # Return output
    return error


# Comment on a pull request
def comment_on_pull_github(source: ForgeSource, *, repo: str, number: int, body: str) -> None:
    """
    Add a comment to a pull request on GitHub.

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

    # Post the comment
    comment_on_pull_api(settings=_get_settings(source=source), repo=repo, number=number, body=body)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    from simplesoftwarefactory.board.engines.github_projects.api import PullRef as PullRefGithub

    # A GitHub pull request carries its state, link and head across, and takes the repo it was read from
    pull_github = PullRefGithub(number=9, state="MERGED", url="u9", mergeable="MERGEABLE", head_oid="h9")
    pull        = convert_pull(pull_github=pull_github, repo="grace/chess")
    assert pull == PullRef(number=9, state=PullState.MERGED, url="u9", repo="grace/chess",
                           mergeable=Mergeable.CLEAN, head_ref="h9")

    # A source without a host means github.com; one with a host is a GitHub Enterprise server
    assert _get_settings(source=ForgeSource(engine="github", options={OPTION_TOKEN: "t"})).github_host == HOST_GITHUB
    enterprise = ForgeSource(engine="github", options={OPTION_TOKEN: "t", OPTION_HOST: "git.example.test"})
    assert _get_settings(source=enterprise).github_host == "git.example.test"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
