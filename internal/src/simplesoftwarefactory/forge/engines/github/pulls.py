# Documentation
"""
Pull Requests

Opens the pull request that carries a card's work, reads the owner's feedback on it, answers there,
and merges it for cards that don't need the owner's review.

Every card's work goes on its own branch (git_sync). When the agent reports the card done, the
dispatcher opens a pull request from that branch to the default branch, with "Closes #N" so that
merging it closes the card's issue. The owner reviews it on GitHub: merging approves it, and the
owner's comments, reviews and line comments are read back as feedback for the agent.

Feedback is anything a person other than the bot wrote on the pull request: conversation
comments, review summaries, and comments on lines. Each piece has GitHub's own ID, so the state
store can keep each one exactly once. An approval with no text is not feedback: merging is how
The owner approves.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings

# Regular imports
import time
import base64
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.settings import REPO_ROOT
from simplesoftwarefactory.board.engines.github_projects.api import PULL_MERGED, PULL_OPEN, PullRef
from simplesoftwarefactory.utils.github_api import GitHubApiError, run_graphql, run_rest


# ------------------------------------
# --- Constants
# ------------------------------------

# The review-labels GitHub Action, and where it goes in a project's repo
REVIEW_WORKFLOW_SOURCE = REPO_ROOT / "internal" / "src" / "simplesoftwarefactory" / "repo_files" / (
    "review-labels.yml")
REVIEW_WORKFLOW_BOT    = "__BOT_LOGIN__"   # Replaced with the bot's login when installed
REVIEW_WORKFLOW_TARGET = ".github/workflows/review-labels.yml"

# Tries at merging, and seconds between them, while GitHub works out whether a new pull request
# can merge
MERGE_TRIES         = 3
MERGE_RETRY_SECONDS = 5.0

# Read the feedback on one pull request
QUERY_PULL_FEEDBACK = """
query ($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      comments(last: 50) { nodes { id body author { login } } }
      reviews(last: 30) {
        nodes {
          id body state author { login }
          comments(first: 50) { nodes { id body path line originalLine author { login } } }
        }
      }
    }
  }
}
"""


# ------------------------------------
# --- Data structures
# ------------------------------------

# GitHub's review states that decide something (COMMENTED and PENDING don't)
REVIEW_APPROVED = "APPROVED"
REVIEW_CHANGES  = "CHANGES_REQUESTED"
REVIEW_DISMISSED = "DISMISSED"
DECIDING_REVIEW_STATES = (REVIEW_APPROVED, REVIEW_CHANGES, REVIEW_DISMISSED)


# One piece of feedback on a pull request
@dataclass(frozen=True)
class Feedback:
    """
    One comment, review or line comment on a pull request.

    Attributes
    ----------
    ref : str
        GitHub's ID for it, so it is handed to the agent once.
    author : str
        Login of whoever wrote it.
    text : str
        What it says, with the file and line for line comments.
    """

    ref    : str
    author : str
    text   : str


# ------------------------------------
# What a pull request says about its review
@dataclass(frozen=True)
class PullStatus:
    """
    A pull request's feedback and review decision, as fetch_pull_status reads them.

    Attributes
    ----------
    feedback : List[Feedback]
        Comments, reviews and line comments from people other than the bot.
    decision : str | None
        "changes" if a reviewer's latest word is a change request, "approved" if one approved
        and none asked for changes, or None (nothing decides it: no review, or dismissed).
    changes_ref : str | None
        The ID of the change request that decides it, when decision is "changes".
    """

    feedback    : List[Feedback]
    decision    : str | None
    changes_ref : str | None = None


# --- Functions (pure)
# ------------------------------------

# Read feedback out of a raw pull request node
def parse_pull_feedback(pull_node: Dict[str, Any], ignore_login: str) -> List[Feedback]:
    """
    Turn a pull request's comments and reviews into feedback, leaving out the bot's own.

    Parameters
    ----------
    pull_node : Dict[str, Any]
        The raw "pullRequest" object from QUERY_PULL_FEEDBACK. Untyped because it is raw API
        output.
    ignore_login : str
        The bot's login; what it wrote is not feedback.

    Returns
    -------
    List[Feedback]
        Conversation comments first, then each review followed by its line comments.
    """

    # Return the author's login, or "" for deleted accounts
    def get_login(node: Dict[str, Any]) -> str:
        return node["author"]["login"] if node.get("author") else ""

    # Conversation comments
    feedback = []
    for comment in pull_node["comments"]["nodes"]:
        login = get_login(node=comment)
        if login != ignore_login and comment["body"].strip() != "":
            feedback.append(Feedback(ref=comment["id"], author=login, text=comment["body"].strip()))

    # Reviews and their line comments
    for review in pull_node["reviews"]["nodes"]:
        login = get_login(node=review)
        if login == ignore_login:
            continue
        if review["body"].strip() != "":
            state = review["state"].replace("_", " ").lower()
            text = f"Review ({state}): {review['body'].strip()}"
            feedback.append(Feedback(ref=review["id"], author=login, text=text))
        for comment in review["comments"]["nodes"]:
            if comment["body"].strip() == "":
                continue
            line = comment["line"] if comment["line"] is not None else comment["originalLine"]
            text = f"On `{comment['path']}` line {line}: {comment['body'].strip()}"
            feedback.append(Feedback(ref=comment["id"], author=login, text=text))

    # Return output
    return feedback


# Read a pull request's review decision out of its raw node
def parse_pull_status(pull_node: Dict[str, Any], ignore_login: str) -> PullStatus:
    """
    Return the pull request's feedback and its review decision.

    The decision is each reviewer's latest approval, change request or dismissal (their comments
    don't decide anything, and the bot's own reviews are ignored). A reviewer whose latest word is
    a change request makes the decision "changes"; otherwise any approval makes it "approved". A
    dismissed approval no longer counts, so a pull request whose approval a new push dismissed has
    no decision.

    Parameters
    ----------
    pull_node : Dict[str, Any]
        The raw "pullRequest" object from QUERY_PULL_FEEDBACK. Untyped because it is raw API
        output.
    ignore_login : str
        The bot's login; its reviews don't count.

    Returns
    -------
    PullStatus
        The feedback, the decision ("changes", "approved" or None), and the ID of the change
        request that decides it, if any.
    """

    # Each reviewer's latest deciding review, with its position in GitHub's list
    latest: Dict[str, tuple[int, str, str]] = {}
    for index, review in enumerate(pull_node["reviews"]["nodes"]):
        login = review["author"]["login"] if review.get("author") else ""
        if login == ignore_login or review["state"] not in DECIDING_REVIEW_STATES:
            continue
        latest[login] = (index, review["state"], review["id"])

    # The decision: the newest change request decides "changes"
    changes = sorted(item for item in latest.values() if item[1] == REVIEW_CHANGES)
    approvals = [item for item in latest.values() if item[1] == REVIEW_APPROVED]
    decision, changes_ref = None, None
    if len(changes) > 0:
        decision, changes_ref = "changes", changes[-1][2]
    elif len(approvals) > 0:
        decision = "approved"
    return PullStatus(feedback=parse_pull_feedback(pull_node=pull_node, ignore_login=ignore_login),
                      decision=decision, changes_ref=changes_ref)


# ------------------------------------
# --- GitHub I/O
# ------------------------------------

# Open a pull request for a card's branch
def open_pull_request(
    settings: Settings,
    repo: str,
    head: str,
    base: str,
    title: str,
    body: str,
) -> PullRef:
    """
    Open a pull request from a branch into the default branch. This writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Bot token.
    repo : str
        The repo, as "owner/name".
    head : str
        The card's branch.
    base : str
        The default branch.
    title : str
        Pull request title.
    body : str
        Pull request description, including "Closes #N" for the card's issue.

    Returns
    -------
    PullRef
        The new pull request.
    """

    # Create
    data = run_rest(
        method="POST",
        path=f"/repos/{repo}/pulls",
        token=settings.github_token, host=settings.github_host,
        body={"title": title, "head": head, "base": base, "body": body},
    )

    # Return output
    pull = PullRef(number=data["number"], state=PULL_OPEN, url=data["html_url"], repo=repo)
    return pull


# Turn GitHub's REST view of a pull request into a PullRef
def parse_pull_state(payload: Dict[str, Any], repo: str) -> PullRef:
    """Return the pull request's number, state (OPEN, CLOSED, or MERGED when merged_at is set),
    address and repo."""
    merged = payload.get("merged_at") is not None
    state = PULL_MERGED if merged else str(payload["state"]).upper()
    return PullRef(number=int(payload["number"]), state=state, url=payload["html_url"],
                   repo=repo)


# Read one pull request's state, such as one the platform opened in another repo
def fetch_pull_state(settings: Settings, repo: str, number: int) -> PullRef:
    """Return a pull request as GitHub has it now (GET /repos/{repo}/pulls/{number})."""
    payload = run_rest(method="GET", path=f"/repos/{repo}/pulls/{number}",
                       token=settings.github_token, host=settings.github_host)
    return parse_pull_state(payload=payload, repo=repo)


# Merge a pull request
def merge_pull(settings: Settings, repo: str, number: int, head_ref: str | None = None) -> str | None:
    """
    Merge a pull request, as the bot, the way the owner would with the merge button. Retries briefly
    while GitHub is still checking a new pull request. This writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Bot token.
    repo : str
        The repo, as "owner/name".
    number : int
        Pull request number.
    head_ref : str | None
        The commit the pull request must still end at, or None to merge whatever is there.

    Returns
    -------
    str | None
        Why it could not be merged (conflicts, required checks not passing, ...), or None.
    """

    # GitHub refuses the merge when the head is no longer the commit named
    body = {"merge_method": "merge"}
    if head_ref is not None:
        body["sha"] = head_ref

    # Try a few times
    error = None
    for attempt in range(MERGE_TRIES):
        try:
            run_rest(
                method="PUT",
                path=f"/repos/{repo}/pulls/{number}/merge",
                token=settings.github_token, host=settings.github_host,
                body=body,
            )
            return None
        except GitHubApiError as caught:
            error = str(caught)
        if attempt < MERGE_TRIES - 1:
            time.sleep(MERGE_RETRY_SECONDS)

    # Return output
    return error


# Comment on a pull request
def comment_on_pull(settings: Settings, repo: str, number: int, body: str) -> None:
    """
    Add a comment to a pull request, as the bot. This writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Bot token.
    repo : str
        The repo, as "owner/name".
    number : int
        Pull request number.
    body : str
        The comment (markdown).
    """

    # Post
    run_rest(
        method="POST",
        path=f"/repos/{repo}/issues/{number}/comments",
        token=settings.github_token, host=settings.github_host,
        body={"body": body},
    )

    # Done
    return


# Read a pull request's feedback and review decision (see parse_pull_status)
def fetch_pull_status(
    settings: Settings,
    repo: str,
    number: int,
    ignore_login: str,
) -> PullStatus:
    """Download a pull request's comments, reviews and review decision."""
    owner, name = repo.split("/", 1)
    data = run_graphql(
        query=QUERY_PULL_FEEDBACK,
        variables={"owner": owner, "name": name, "number": number},
        token=settings.github_token, host=settings.github_host,
    )
    return parse_pull_status(pull_node=data["repository"]["pullRequest"],
                             ignore_login=ignore_login)


# Read the feedback on a pull request
def fetch_pull_feedback(
    settings: Settings,
    repo: str,
    number: int,
    ignore_login: str,
) -> List[Feedback]:
    """
    Download a pull request's comments and reviews as feedback.

    Parameters
    ----------
    settings : Settings
        Bot token.
    repo : str
        The repo, as "owner/name".
    number : int
        Pull request number.
    ignore_login : str
        The bot's login; what it wrote is not feedback.

    Returns
    -------
    List[Feedback]
        Everything people other than the bot wrote on it.
    """

    # Query
    owner, name = repo.split("/", 1)
    data = run_graphql(
        query=QUERY_PULL_FEEDBACK,
        variables={"owner": owner, "name": name, "number": number},
        token=settings.github_token, host=settings.github_host,
    )

    # Return output
    feedback = parse_pull_feedback(
        pull_node=data["repository"]["pullRequest"],
        ignore_login=ignore_login,
    )
    return feedback



# Install the review-labels workflow in a repo
def install_review_workflow(settings: Settings, repo: str, bot_login: str) -> str:
    """
    Put the review-labels GitHub Action (repo_files/review-labels.yml) on the repo's default
    branch as the bot, or update it, so a card's issue is tagged "approved" or "changes
    requested" when the owner reviews its pull request. The workflow ignores the bot's own
    reviews, so it is given bot_login. Return a line saying what was done.
    """

    # Write the file, updating it if it is already there
    content = REVIEW_WORKFLOW_SOURCE.read_text().replace(REVIEW_WORKFLOW_BOT, bot_login)
    path = f"/repos/{repo}/contents/{REVIEW_WORKFLOW_TARGET}"
    body = {
        "message": "Add the review-labels workflow (installed by the platform)",
        "content": base64.b64encode(content.encode()).decode(),
    }
    try:
        current = run_rest(method="GET", path=path, token=settings.github_token, host=settings.github_host)
        if base64.b64decode(current["content"]).decode() == content:
            return f"{repo}: review workflow already up to date"
        body["sha"] = current["sha"]
        body["message"] = "Update the review-labels workflow (installed by the platform)"
    except GitHubApiError:
        pass
    run_rest(method="PUT", path=path, token=settings.github_token, host=settings.github_host, body=body)

    # Return output
    return f"{repo}: installed {REVIEW_WORKFLOW_TARGET}"


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs offline on a sample pull request."""

    # A pull request's state, as the REST API gives it: merged wins over closed
    def rest_pull(state: str, merged_at: str | None) -> Dict[str, Any]:
        return {"number": 8, "state": state, "merged_at": merged_at, "html_url": "https://x/8"}
    assert parse_pull_state(payload=rest_pull("open", None), repo="a/b") == PullRef(
        number=8, state="OPEN", url="https://x/8", repo="a/b")
    assert parse_pull_state(payload=rest_pull("closed", "2026-11-30T00:00:00Z"),
                            repo="a/b").state == PULL_MERGED
    assert parse_pull_state(payload=rest_pull("closed", None), repo="a/b").state == "CLOSED"

    # A pull request with the bot's comment, the owner's comment, an approval and a review with
    # lines
    pull_node = {
        "comments": {"nodes": [
            {"id": "C1", "body": "PR opened.", "author": {"login": "bot"}},
            {"id": "C2", "body": "Shorter hook please.", "author": {"login": "ada"}},
        ]},
        "reviews": {"nodes": [
            {"id": "R1", "body": "", "state": "APPROVED", "author": {"login": "ada"},
             "comments": {"nodes": []}},
            {"id": "R2", "body": "Close, two fixes.", "state": "CHANGES_REQUESTED",
             "author": {"login": "ada"}, "comments": {"nodes": [
                 {"id": "L1", "body": "Cite NOAA.", "path": "calendar.md", "line": None,
                  "originalLine": 4, "author": {"login": "ada"}},
             ]}},
        ]},
    }
    feedback = parse_pull_feedback(pull_node=pull_node, ignore_login="bot")

    # The bot's comment and the empty approval are left out; the rest keep their IDs
    assert [item.ref for item in feedback] == ["C2", "R2", "L1"]
    assert feedback[1].text == "Review (changes requested): Close, two fixes."
    assert feedback[2].text == "On `calendar.md` line 4: Cite NOAA."

    # The review decision is each reviewer's latest approval or change request. Comments don't
    # decide, the bot's own reviews don't count, and a dismissed approval counts for nothing
    def node(*reviews: tuple[str, str, str]) -> dict:
        return {"comments": {"nodes": []}, "reviews": {"nodes": [
            {"id": review_id, "body": "", "state": state_now, "author": {"login": login},
             "comments": {"nodes": []}} for review_id, state_now, login in reviews]}}
    assert parse_pull_status(pull_node=node(("R1", "APPROVED", "ada")),
                             ignore_login="bot").decision == "approved"
    changed = parse_pull_status(pull_node=node(("R1", "APPROVED", "ada"),
                                               ("R2", "CHANGES_REQUESTED", "ada")),
                                ignore_login="bot")
    assert changed.decision == "changes" and changed.changes_ref == "R2"
    assert parse_pull_status(pull_node=node(("R1", "CHANGES_REQUESTED", "ada"),
                                            ("R2", "APPROVED", "ada")),
                             ignore_login="bot").decision == "approved"
    assert parse_pull_status(pull_node=node(("R1", "APPROVED", "ada"),
                                            ("R2", "COMMENTED", "ada")),
                             ignore_login="bot").decision == "approved"
    assert parse_pull_status(pull_node=node(("R1", "APPROVED", "ada"),
                                            ("R2", "DISMISSED", "ada")),
                             ignore_login="bot").decision is None
    assert parse_pull_status(pull_node=node(("R1", "CHANGES_REQUESTED", "bot")),
                             ignore_login="bot").decision is None
    two = parse_pull_status(pull_node=node(("R1", "APPROVED", "ada"),
                                           ("R2", "CHANGES_REQUESTED", "alex")),
                            ignore_login="bot")
    assert two.decision == "changes" and two.changes_ref == "R2"
    assert parse_pull_status(pull_node=node(), ignore_login="bot").decision is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
