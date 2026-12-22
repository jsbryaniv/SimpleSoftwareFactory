# Documentation
"""
Dispatch Pull Requests

How a card's work reaches the forge and how the card shows it. A run's leftover changes are committed and pushed on
the card's branch whatever the outcome; finished work gets a pull request in the project's repo and in each other repo
the card changed. Every pull request the platform opens is recorded against its card in the state store, so a board
that knows nothing about pull requests still shows them: one line at the top of the card links them all.

A card with several pull requests is decided as a whole: it is open while any is open, merged when each repo's has
merged, and closed when one was closed unmerged and none is open.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.roles.worker import RunReport
    from simplesoftwarefactory.outcome import Outcome
    from simplesoftwarefactory.git_sync import GitLogin, SyncResult
    from simplesoftwarefactory.state.cards import CardPull
    from simplesoftwarefactory.datatypes.cards import Board, Card, PullRef
    from simplesoftwarefactory.datatypes.pulls import ForgeSource, Identity

# Regular imports
from dataclasses import replace

# Local imports
from simplesoftwarefactory.datatypes.cards import PullState, Status
from simplesoftwarefactory.datatypes.pulls import ReviewDecision
from simplesoftwarefactory.board.core import edit_card
from simplesoftwarefactory.board.rules import get_cross_branch, get_top_line, set_pull_links, set_top_line
from simplesoftwarefactory.forge.core import get_pull
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.cards import list_card_pulls
from simplesoftwarefactory.state.runs import OUTCOME_FAILED, OUTCOME_LIMITED, OUTCOME_TIMED_OUT
from simplesoftwarefactory.git_sync import OTHER_REPOS_DIR, OtherRepo, clone_repo, ensure_local_exclude
from simplesoftwarefactory.git_sync import prepare_branch, sync_branch
from simplesoftwarefactory.outcome import OUTCOME_DONE
from simplesoftwarefactory.posts import KIND_SYNC


# ------------------------------------
# --- Constants
# ------------------------------------

# The statuses whose cards carry a top line: the pull requests to look at, or what the owner is waited on for
STATUSES_LINKED = (Status.REVIEW, Status.MERGE, Status.IN_PROGRESS)

# How a top line that waits on the owner starts
WAITING_START = "**Waiting on "


# ------------------------------------
# --- Pushing a run's work
# ------------------------------------

# Write the commit message for what a run left behind
def build_run_commit_message(
        card_title: str,
        run_id: int,
        outcome_name: str,
        *,
        summary: str | None,
        error: str | None,
        limit_minutes: int | None = None,
    ) -> str:
    """
    Write the commit message for a run's leftover changes, for any outcome: the agent's summary when it reported one,
    else what stopped the run.

    --- Arguments ---
    card_title
        The card.
    run_id
        The run.
    outcome_name
        The agent's outcome, or failed, limited or timed out.
    summary
        The agent's one-line summary, if it reported one.
    error
        Why the run failed or was limited, if known.
    limit_minutes
        The run time limit, for a run it stopped.
    --- Returns ---
        The commit message.
    """

    # Say what stopped the run, or use the agent's summary
    if outcome_name == OUTCOME_TIMED_OUT:
        message = f"{card_title}: work so far (run #{run_id} stopped by the {limit_minutes}-minute time limit)"
    elif outcome_name == OUTCOME_LIMITED:
        message = f"{card_title}: work so far (run #{run_id} hit a usage limit)"
    elif outcome_name == OUTCOME_FAILED or summary is None:
        detail = f"\n\n{error.strip()[:500]}" if error else ""
        message = f"{card_title}: work so far (run #{run_id} failed){detail}"
    else:
        message = f"{card_title}: {summary}\n\nRun #{run_id}, outcome {outcome_name}."

    # Return output
    return message


# Push a run's work, whatever its outcome
def push_run_work(
        connection: sqlite3.Connection,
        project_name: str,
        card: Card,
        folder: Path,
        *,
        branch: str,
        base: str,
        message: str,
        author: Identity,
        login: GitLogin | None,
        repo_name: str | None = None,
    ) -> SyncResult:
    """
    Commit what a run left and push the card's branch, whatever the run's outcome, and report a failed push to the
    owner. Writes to the repo, the forge and the state store.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The project the card is in.
    card
        The card that was worked.
    folder
        The checkout the run worked in.
    branch
        The card's branch.
    base
        The branch it was made from.
    message
        The commit message for uncommitted changes.
    author
        Who the commit is made as.
    login
        Git's sign-in for the forge; None uses the machine's own.
    repo_name
        The repo, named in the report when it is one of the card's other repos.
    --- Returns ---
        What was committed and pushed, or the error.
    """

    # Commit and push
    sync = sync_branch(folder=folder, branch=branch, base=base, message=message, author=author, login=login)

    # Report a failed push
    if sync.error is not None:
        where = f" to {repo_name}" if repo_name else ""
        add_alert(
            connection=connection,
            project=project_name,
            kind=KIND_SYNC,
            text=f"Could not push {branch!r}{where} for {card.title!r}: {sync.error}",
            card_item_id=card.card_id,
        )

    # Return output
    return sync


# Check out a card's other repos in the worker's folder
def prepare_other_repos(
        folder: Path,
        card: Card,
        *,
        project_repo: str,
        author: Identity,
        login: GitLogin | None,
        clone_url: Callable[[str], str] | None = None,
    ) -> Tuple[List[OtherRepo], str | None]:
    """
    Clone each of the card's other repos into the folder's `.repos/owner/name/` on first use, kept out of the
    project's own repo, and make it match the card's branch there, made from that repo's default branch. Writes to
    the folder.

    --- Arguments ---
    folder
        The worker's copy of the project's repo.
    card
        The card, with its other repos.
    project_repo
        The project's own repo, as owner/name, whose name prefixes the branch.
    author
        Who merge commits and saved work are made as.
    login
        Git's sign-in for the forge; None uses the machine's own.
    clone_url
        Gives the address to clone a repo from; None clones from the forge. Replaced in tests.
    --- Returns ---
        The checkouts, and error text if one could not be made ready; the run is skipped then.
    """

    # Nothing to do for a card that stays in its own repo
    others: List[OtherRepo] = []
    if len(card.repos) == 0:
        return others, None

    # Keep the clones out of the project's own repo
    ensure_local_exclude(folder=folder, path=f"/{OTHER_REPOS_DIR}/")

    # Clone and prepare each
    branch = get_cross_branch(card=card, project_repo=project_repo)
    for repo in card.repos:
        owner, name = repo.split("/", 1)
        checkout = folder / OTHER_REPOS_DIR / owner / name
        url = clone_url(repo) if clone_url is not None else None
        problem = clone_repo(repo=repo, folder=checkout, login=login, url=url)
        if problem is not None:
            return others, f"{repo}: {problem}"
        prepared = prepare_branch(folder=checkout, branch=branch, author=author, login=login)
        if prepared.error is not None or prepared.base is None:
            return others, f"{repo}: {prepared.error or 'not a repo'}"
        other = OtherRepo(repo=repo, folder=checkout, branch=branch, base=prepared.base, conflict=prepared.conflict)
        others.append(other)

    # Return output
    return others, None


# ------------------------------------
# --- What a pull request says
# ------------------------------------

# List the follow-ups a run suggested, for a pull request
def format_follow_ups(suggestions: List[str]) -> str:
    """Return a pull request section listing a run's suggested follow-ups, or an empty string if it made none."""
    section = ""
    if len(suggestions) > 0:
        section = "\n\n**Suggested follow-ups** (for the project's manager):\n"
        section += "\n".join(f"- {title}" for title in suggestions)
    return section


# List the outcome file's fix-ups, for a pull request
def format_outcome_warnings(warnings: List[str]) -> str:
    """Return a pull request section listing what was fixed up in the run's outcome file, or an empty string."""
    section = ""
    if len(warnings) > 0:
        lines = "\n".join(f"- {warning}" for warning in warnings)
        section = f"\n\n**Outcome file fixed up** (its optional fields were malformed):\n{lines}"
    return section


# Write the description of a card's own pull request
def build_pull_body(outcome: Outcome | None) -> str:
    """
    Return the description for a pull request opened for a run: the headline, then the full summary, which the pings
    leave out. Just the summary when it adds nothing to the headline.
    """
    if outcome is None:
        body = ""
    elif outcome.summary.strip() == outcome.headline.strip():
        body = outcome.summary
    else:
        body = f"**{outcome.headline}**\n\n{outcome.summary}"
    return body


# Write the description of a card's pull request in another repo
def build_cross_pull_body(summary: str, card: Card, *, project_repo: str, suggestions: List[str]) -> str:
    """
    Return the worker's summary, a link to the card, and the follow-ups. It carries no closing keyword: the platform
    closes the card once all its pull requests have merged.
    """
    body = summary
    if card.number is not None:
        body += f"\n\nFor {project_repo}#{card.number}: {card.url}"
    body += format_follow_ups(suggestions=suggestions)
    return body


# Write the comment that carries a later run's full summary to its pull request
def format_run_comment(report: RunReport) -> str:
    """Return a pull request comment with a run's full summary, and its question if it has one."""

    # A run without an outcome has nothing to say
    outcome = report.outcome
    if outcome is None:
        raise ValueError(f"Run #{report.run_id} has no outcome to comment with")

    # Lead with the run and how it ended
    text = f"**Run #{report.run_id} ({outcome.outcome}):** {outcome.summary}"
    if outcome.question is not None:
        text += f"\n\n**Question:** {outcome.question}"

    # Return output
    return text


# ------------------------------------
# --- Where a card stands
# ------------------------------------

# Gather a card's pull requests from the board and the state store
def list_card_pull_refs(
        connection: sqlite3.Connection,
        forge: ForgeSource,
        project_name: str,
        card: Card,
        *,
        own_repo: str,
    ) -> List[PullRef]:
    """
    Return every pull request of a card: those its board links, and those the platform recorded when it opened them,
    read from the forge now. A board that links none still has the recorded ones.

    --- Arguments ---
    connection
        Open state database.
    forge
        Where the pull requests are.
    project_name
        The project the card is in.
    card
        The card.
    own_repo
        The project's own repo, which a pull request without a repo belongs to.
    --- Returns ---
        The pull requests, the board's first, each once.
    """

    # Start with what the board links
    pulls = list(card.pulls)
    known = {((pull.repo or own_repo).lower(), pull.number) for pull in pulls}

    # Add the recorded ones the board did not link, as the forge has them now
    for record in list_card_pulls(connection=connection, project=project_name, card_item_id=card.card_id):
        if (record.repo.lower(), record.number) in known:
            continue
        pull = get_pull(forge, repo=record.repo, number=record.number)
        pulls.append(replace(pull, repo=record.repo))
        known.add((record.repo.lower(), record.number))

    # Return output
    return pulls


# Decide where a card stands from all its pull requests
def decide_review(pulls: List[PullRef], *, own_repo: str) -> PullState | None:
    """
    Combine a card's pull requests into one state: open if any repo's is open, merged if every repo's has merged,
    closed if one was closed unmerged and none is open, or None for no pull requests. Within one repo an open pull
    request wins, then a merged one, so an older closed pull request superseded by a newer one does not count.
    """

    # Reduce each repo to one state
    states_by_repo: Dict[str, List[PullState]] = {}
    for pull in pulls:
        states_by_repo.setdefault((pull.repo or own_repo).lower(), []).append(pull.state)
    states = []
    for states_repo in states_by_repo.values():
        if PullState.OPEN in states_repo:
            states.append(PullState.OPEN)
        elif PullState.MERGED in states_repo:
            states.append(PullState.MERGED)
        else:
            states.append(PullState.CLOSED)

    # Combine the repos
    if len(states) == 0:
        state = None
    elif PullState.OPEN in states:
        state = PullState.OPEN
    elif all(state_repo == PullState.MERGED for state_repo in states):
        state = PullState.MERGED
    else:
        state = PullState.CLOSED

    # Return output
    return state


# Combine the reviews of a card's open pull requests
def combine_reviews(decisions: List[ReviewDecision | None]) -> ReviewDecision | None:
    """
    Return the review of a card's open pull requests as a whole: changes if any has changes requested, approved if
    every one is approved, or None while any is still waiting.
    """
    decision = None
    if ReviewDecision.CHANGES in decisions:
        decision = ReviewDecision.CHANGES
    elif len(decisions) > 0 and all(each == ReviewDecision.APPROVED for each in decisions):
        decision = ReviewDecision.APPROVED
    return decision


# Decide where a finished card goes: Done, or Review while a pull request waits
def get_done_status(*, has_own_pull: bool, is_own_merged: bool, n_cross_pulls: int) -> Status:
    """
    Return Review while any pull request waits: the card's own, unless the platform merged it, or any in another
    repo, which the platform never merges. Otherwise Done: there is nothing to review.
    """
    is_waiting = n_cross_pulls > 0 or (has_own_pull and not is_own_merged)
    status = Status.REVIEW if is_waiting else Status.DONE
    return status


# Decide whether a finished card waits for its manager or for the owner
def get_finished_status(
        status: Status,
        outcome_name: str,
        *,
        is_owner_review: bool,
        merge_error: str | None,
        is_approved: bool = False,
    ) -> Status:
    """
    Return Merge, the manager's queue, for a done card that would wait in Review, unless the owner reviews it or its
    merge failed; otherwise the status given. A card the owner already approved, which was in Merge when its worker
    ran, goes back to Merge even when it is owner-reviewed: its approval stands.
    """
    is_managers = outcome_name == OUTCOME_DONE and status == Status.REVIEW and (is_approved or not is_owner_review)
    status_finished = Status.MERGE if is_managers and merge_error is None else status
    return status_finished


# ------------------------------------
# --- The card's top line
# ------------------------------------

# Choose the links a card's top line shows
def get_card_pull_urls(card: Card, recorded: List[CardPull]) -> List[str]:
    """
    Return the addresses to link at the top of a card, each once: its pull requests as the board links them, open
    first, then merged, and closed ones only when there is neither; then those the platform recorded.
    """
    pulls_open = [pull for pull in card.pulls if pull.state == PullState.OPEN]
    pulls_merged = [pull for pull in card.pulls if pull.state == PullState.MERGED]
    pulls_closed = [pull for pull in card.pulls if pull.state not in (PullState.OPEN, PullState.MERGED)]
    ordered = pulls_open + pulls_merged + (pulls_closed if len(pulls_open) + len(pulls_merged) == 0 else [])
    urls = list(dict.fromkeys([pull.url for pull in ordered] + [record.url for record in recorded]))
    return urls


# Link a card's pull requests at the top of its description
def link_card_pulls(
        connection: sqlite3.Connection,
        project_name: str,
        board: Board,
        card: Card,
        *,
        own: PullRef | None,
    ) -> None:
    """
    Put one line linking the card's pull requests at the top of its description: its own, and those recorded for it.
    Writes to the board. A card that is only a note, with no number, is left alone.

    --- Arguments ---
    connection
        Open state database, where pull requests are recorded.
    project_name
        The project the card is in.
    board
        The board the card is on.
    card
        The card whose description is edited.
    own
        The card's own pull request, or None if it has none.
    """

    # A note has no description to link from
    if card.number is None:
        return

    # Link its own first, then the recorded ones
    urls = [] if own is None else [own.url]
    urls += [record.url for record in list_card_pulls(connection, project_name, card_item_id=card.card_id)]
    body = set_pull_links(body=card.body, urls=list(dict.fromkeys(urls)))
    if body != card.body:
        edit_card(board, card, body=body)


# Keep the top line of every card that needs one
def link_board_cards(connection: sqlite3.Connection, project_name: str, board: Board, *, owner: str) -> List[str]:
    """
    Write each Review, Merge and In Progress card's top line: its pull requests, whoever opened them and whenever, or
    for a Review card with none, what the owner is waited on for. A line already right is left alone, so repeated
    passes edit nothing. Writes to the board.

    --- Arguments ---
    connection
        Open state database, where pull requests are recorded.
    project_name
        The project.
    board
        The project's board.
    owner
        The person the platform waits on.
    --- Returns ---
        One line per card edited, for logs.
    """

    # Group the recorded pull requests by card
    recorded_by_card: Dict[str, List[CardPull]] = {}
    for record in list_card_pulls(connection=connection, project=project_name):
        recorded_by_card.setdefault(record.card_item_id, []).append(record)

    # Set each card's line
    lines = []
    for card in board.cards:
        if card.number is None or card.status not in STATUSES_LINKED:
            continue

        # Its pull requests, or for a Review card with none, a line saying the owner is waited on
        urls = get_card_pull_urls(card=card, recorded=recorded_by_card.get(card.card_id, []))
        if len(urls) > 0:
            body = set_pull_links(body=card.body, urls=urls)
        elif card.status == Status.REVIEW and not get_top_line(body=card.body).startswith(WAITING_START):
            line = f"{WAITING_START}{owner}: no pull request yet, check the card** {card.url}"
            body = set_top_line(body=card.body, line=line)
        else:
            continue

        # Edit only what differs
        if body.replace("\r\n", "\n").rstrip() == card.body.replace("\r\n", "\n").rstrip():
            continue
        edit_card(board, card, body=body)
        lines.append(f"{project_name}: {card.title!r} top line set")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import os
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.roles.worker import RunReport
    from simplesoftwarefactory.outcome import OUTCOME_BLOCKED, Outcome
    from simplesoftwarefactory.git_sync import IDENTITY_VARIABLES, _git
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.cards import CardPull, add_card_pull
    from simplesoftwarefactory.board.core import load_board
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.core import open_pull
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, PullRef
    from simplesoftwarefactory.datatypes.pulls import ForgeSource, Identity

    # Every outcome gets a commit message: the summary, or what stopped the run
    message = build_run_commit_message("Day 2", 7, "done", summary="Wrote it.", error=None)
    assert message == "Day 2: Wrote it.\n\nRun #7, outcome done."
    message = build_run_commit_message("Day 2", 7, OUTCOME_FAILED, summary=None, error="Crashed")
    assert message == "Day 2: work so far (run #7 failed)\n\nCrashed"
    message = build_run_commit_message("Day 2", 7, OUTCOME_LIMITED, summary=None, error="x")
    assert message == "Day 2: work so far (run #7 hit a usage limit)"
    message = build_run_commit_message("Day 2", 7, OUTCOME_TIMED_OUT, summary=None, error=None, limit_minutes=180)
    assert "180-minute time limit" in message

    # Where a card stands from all its pull requests, its own and in other repos
    own = "grace/chess"
    site = "ada-lovelace/site"
    def make_pull(number: int, state: PullState, repo: str = "") -> PullRef:
        return PullRef(number=number, state=state, url=f"https://x/{number}", repo=repo)
    closed, merged, opened = PullState.CLOSED, PullState.MERGED, PullState.OPEN
    assert decide_review([], own_repo=own) is None
    assert decide_review([make_pull(20, closed), make_pull(21, merged)], own_repo=own) == merged
    assert decide_review([make_pull(20, closed)], own_repo=own) == closed
    assert decide_review([make_pull(21, merged), make_pull(8, opened, site)], own_repo=own) == opened
    assert decide_review([make_pull(21, merged, own), make_pull(8, merged, site)], own_repo=own) == merged
    assert decide_review([make_pull(21, merged), make_pull(8, closed, site)], own_repo=own) == closed
    assert decide_review([make_pull(7, closed, site), make_pull(8, opened, site)], own_repo=own) == opened

    # One change request makes the review "changes"; every one approved makes it "approved"
    changes, approved = ReviewDecision.CHANGES, ReviewDecision.APPROVED
    assert combine_reviews([approved, changes]) == changes
    assert combine_reviews([approved, approved]) == approved
    assert combine_reviews([approved, None]) is None and combine_reviews([]) is None

    # A finished card waits in Review for any pull request; one in another repo is never merged by the platform
    assert get_done_status(has_own_pull=True, is_own_merged=True, n_cross_pulls=1) == Status.REVIEW
    assert get_done_status(has_own_pull=True, is_own_merged=True, n_cross_pulls=0) == Status.DONE
    assert get_done_status(has_own_pull=False, is_own_merged=False, n_cross_pulls=1) == Status.REVIEW
    assert get_done_status(has_own_pull=False, is_own_merged=False, n_cross_pulls=0) == Status.DONE
    assert get_done_status(has_own_pull=True, is_own_merged=False, n_cross_pulls=0) == Status.REVIEW

    # It goes to its manager's Merge queue unless the owner reviews it or its merge failed
    review, done = Status.REVIEW, OUTCOME_DONE
    assert get_finished_status(review, done, is_owner_review=False, merge_error=None) == Status.MERGE
    assert get_finished_status(review, done, is_owner_review=True, merge_error=None) == Status.REVIEW
    assert get_finished_status(review, done, is_owner_review=False, merge_error="conflicts") == Status.REVIEW
    assert get_finished_status(review, done, is_owner_review=True, merge_error=None, is_approved=True) == Status.MERGE
    assert get_finished_status(review, done, is_owner_review=True, merge_error="conflicts", is_approved=True) == (
        Status.REVIEW)
    assert get_finished_status(Status.DONE, done, is_owner_review=False, merge_error=None) == Status.DONE
    assert get_finished_status(Status.BLOCKED, OUTCOME_BLOCKED, is_owner_review=False, merge_error=None) == (
        Status.BLOCKED)

    # A pull request's description is the headline and the full summary; a later run's summary is a comment
    summary = "Built the page. " + "Detail line. " * 5
    outcome = Outcome(outcome=OUTCOME_DONE, summary=summary, question=None, follow_ups=[], headline="Built the page.")
    assert build_pull_body(outcome=outcome) == f"**Built the page.**\n\n{summary}"
    same = Outcome(outcome=OUTCOME_DONE, summary="Same.", question=None, follow_ups=[], headline="Same.")
    assert build_pull_body(outcome=same) == "Same." and build_pull_body(outcome=None) == ""
    report = RunReport(run_id=10, outcome=outcome, error=None)
    assert format_run_comment(report=report).startswith("**Run #10 (done):** Built the page.")
    assert format_outcome_warnings(warnings=[]) == ""
    assert format_outcome_warnings(warnings=["follow-up 1 was a plain string"]) == (
        "\n\n**Outcome file fixed up** (its optional fields were malformed):\n- follow-up 1 was a plain string")

    # A pull request in another repo links the card and never closes it
    card_16 = Card(
        card_id="I_16",
        title="Site PR",
        status=Status.IN_PROGRESS,
        number=16,
        url="https://github.com/grace/chess/issues/16",
        repos=(site,),
    )
    body = build_cross_pull_body("Game on the site.", card_16, project_repo=own, suggestions=["Add a dark theme"])
    assert "For grace/chess#16: https://github.com/grace/chess/issues/16" in body
    assert "Closes" not in body and "- Add a dark theme" in body

    # The top line shows open pull requests, then merged; closed ones only when there is nothing else
    pull_closed, pull_merged, pull_open = make_pull(7, closed), make_pull(6, merged), make_pull(5, opened)
    record = CardPull(project="Animal Facts", card_item_id="T1", repo="grace/site", number=9, url="https://x/9")
    card_review = Card(
        card_id="T1",
        title="Opened by hand",
        body="Write it.",
        status=Status.REVIEW,
        number=1,
        url="https://b/1",
        pulls=(pull_closed, pull_merged, pull_open),
    )
    assert get_card_pull_urls(card_review, [record]) == ["https://x/5", "https://x/6", "https://x/9"]
    assert get_card_pull_urls(replace(card_review, pulls=(pull_closed,)), []) == ["https://x/7"]
    assert get_card_pull_urls(replace(card_review, pulls=()), []) == []

    # Build a board with one card per top-line situation
    stale = "**Pull request: https://x/0**\n\nWrite it."
    waiting = "**Waiting on Shep: which bridge?** https://x/q\n\nWrite it."
    store = MemoryBoard(cards=[
        card_review,
        Card(card_id="T2", title="No PR", body="Write it.", status=Status.REVIEW, number=2, url="https://b/2"),
        Card(card_id="T3", title="Stale line", body=stale, status=Status.REVIEW, number=3, url="https://b/3"),
        Card(card_id="T4", title="Escalated", body=waiting, status=Status.REVIEW, number=4, url="https://b/4"),
        Card(card_id="T5", title="Working", body="Write it.", status=Status.IN_PROGRESS, number=5, url="https://b/5"),
        Card(card_id="T6", title="Done", body="Write it.", status=Status.DONE, number=6, url="https://b/6"),
        Card(card_id="T7", title="A note", body="Write it.", status=Status.REVIEW),
    ])
    source = BoardSource(engine="memory", options={OPTION_STORE: store})

    # Run the linking against a real state store
    with tempfile.TemporaryDirectory() as folder_text:
        connection = open_state(db_path=Path(folder_text) / "state.db")
        add_card_pull(connection, "Animal Facts", card_item_id="T1", repo="grace/site", number=9, url="https://x/9")

        # Every card that needs a line gets one; a card already right, or a note, is not edited
        lines = link_board_cards(connection, "Animal Facts", load_board(source), owner="Shep")
        assert len(lines) == 3
        bodies = {card.card_id: card.body for card in store.cards}
        assert bodies["T1"] == "**Pull requests: https://x/5 · https://x/6 · https://x/9**\n\nWrite it."
        assert bodies["T2"] == "**Waiting on Shep: no pull request yet, check the card** https://b/2\n\nWrite it."
        assert bodies["T3"].startswith("**Waiting on Shep:") and "https://x/0" not in bodies["T3"]
        assert bodies["T4"] == waiting and bodies["T5"] == "Write it." and bodies["T7"] == "Write it."

        # A second pass edits nothing
        assert link_board_cards(connection, "Animal Facts", load_board(source), owner="Shep") == []

        # One card's own and recorded pull requests are linked once
        board = load_board(source)
        card_working = board.cards[4]
        add_card_pull(connection, "Animal Facts", card_item_id="T5", repo=site, number=12, url="https://x/12")
        link_card_pulls(connection, "Animal Facts", board, card_working, own=make_pull(3, opened))
        assert store.cards[4].body == "**Pull requests: https://x/3 · https://x/12**\n\nWrite it."
        n_edits = len(store.cards[4].body)
        link_card_pulls(connection, "Animal Facts", load_board(source), store.cards[4], own=make_pull(3, opened))
        assert len(store.cards[4].body) == n_edits

        # A card's pull requests are the board's and the recorded ones, read from the forge, each once
        forge = ForgeSource(engine="memory", options={OPTION_FORGE_STORE: MemoryForge()})
        opened_pull = open_pull(forge, repo=site, head="chess-5-working", base="main", title="Working", body="")
        add_card_pull(
            connection,
            "Animal Facts",
            card_item_id="T8",
            repo=site,
            number=opened_pull.number,
            url=opened_pull.url,
        )
        linked = Card(card_id="T8", title="Linked", status=Status.REVIEW, number=8, pulls=(make_pull(3, opened),))
        pulls = list_card_pull_refs(connection, forge, "Animal Facts", linked, own_repo=own)
        assert [(pull.repo, pull.number) for pull in pulls] == [("", 3), (site, opened_pull.number)]
        connection.close()

    # A failed or limited run's work reaches the card's branch on the remote; a failed push is reported
    saved = {name: os.environ.pop(name) for name in IDENTITY_VARIABLES if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
            author = Identity(name="test-bot", email="bot@example.com")
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "work"])
            work = root / "work"
            (work / "README.md").write_text("Hi\n")
            _git(folder=work, arguments=["add", "-A"])
            _git(folder=work, arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=work, arguments=["push", "-q", "origin", "HEAD:main"])
            connection = open_state(db_path=root / "state.db")
            card = Card(card_id="I_1", title="Day 2", status=Status.IN_PROGRESS)
            branch = "card/1-day-2"
            for outcome_name, file_name in ((OUTCOME_FAILED, "failed.md"), (OUTCOME_LIMITED, "limited.md")):
                assert prepare_branch(folder=work, branch=branch, author=author).error is None
                (work / file_name).write_text("Half done\n")
                sync = push_run_work(
                    connection,
                    "Facts",
                    card,
                    work,
                    branch=branch,
                    base="main",
                    message=build_run_commit_message(card.title, 1, outcome_name, summary=None, error="Crashed"),
                    author=author,
                    login=None,
                )
                assert sync.pushed and sync.error is None
                shown = _git(folder=root / "remote.git", arguments=["show", f"{branch}:{file_name}"])
                assert shown.returncode == 0
            log = _git(folder=root / "remote.git", arguments=["log", "--format=%s", branch]).stdout
            assert "Day 2: work so far (run #1 failed)" in log
            assert "Day 2: work so far (run #1 hit a usage limit)" in log
            assert list_unsent_alerts(connection=connection) == []

            # A push that fails is reported to the owner
            _git(folder=work, arguments=["remote", "set-url", "--push", "origin", str(root / "missing.git")])
            (work / "more.md").write_text("More\n")
            sync = push_run_work(
                connection,
                "Facts",
                card,
                work,
                branch=branch,
                base="main",
                message="x",
                author=author,
                login=None,
            )
            assert not sync.pushed and sync.error is not None
            assert [row["kind"] for row in list_unsent_alerts(connection=connection)] == [KIND_SYNC]
            connection.close()
    finally:
        os.environ.update(saved)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
