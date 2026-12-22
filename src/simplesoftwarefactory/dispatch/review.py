# Documentation
"""
Dispatch Review

The review pass: what the platform does about the pull requests of a project's cards between runs. It keeps each
card's top line, then looks at every card's pull requests as a whole. All merged: the card is Done. Closed without
merging: the card is Blocked and the owner and manager are told. Open: new comments are queued for the card's worker,
a change request sends the card back to In Progress, and an approval sends it to Merge. The owner approves by
reviewing the pull request or, where the forge has no review of theirs to give, by moving the card to Merge. Last,
the worker of the first pull request that conflicts with its base is queued to resolve it, one at a time.

The pass runs inside each dispatch cycle and on its own (`sync_reviews`), never both at once.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import ProjectEntry, Registry
    from simplesoftwarefactory.datatypes.cards import Board, Card, PullRef
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

# Regular imports
from dataclasses import dataclass, replace

# Local imports
from simplesoftwarefactory.datatypes.cards import Mergeable, PullState, Status
from simplesoftwarefactory.datatypes.pulls import ReviewDecision
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.board.core import close_card, load_board, load_boards
from simplesoftwarefactory.board.rules import get_open_pull, is_owner_review
from simplesoftwarefactory.forge.core import get_identity, get_pull_review
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.messages import add_message, list_message_refs
from simplesoftwarefactory.dispatch.decide import get_card_member, is_manager_card
from simplesoftwarefactory.dispatch.notices import move_card_and_post, wake_manager_for_card
from simplesoftwarefactory.dispatch.pulls import combine_reviews, decide_review, link_board_cards, list_card_pull_refs
from simplesoftwarefactory.dispatch.slots import LOCK_DIR, try_lock_reviews
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.posts import KIND_CLOSED, KIND_CONFLICT, get_channel_name
from simplesoftwarefactory.settings import get_board_source


# ------------------------------------
# --- Constants
# ------------------------------------

# How the source_ref of a "resolve your conflict" message starts, followed by the pull request and its head commit
CONFLICT_REF_PREFIX = "conflict:"

# The statuses of a card that waits on its pull request
STATUSES_WAITING = (Status.REVIEW, Status.MERGE)


# ------------------------------------
# --- Classes
# ------------------------------------

# One project's review pass
@dataclass(frozen=True, kw_only=True)
class ReviewPass:
    """
    What a review pass over one project works with.

    --- Attributes ---
    connection
        Open state database.
    forge
        Where the project's pull requests are.
    entry
        The project.
    board
        The project's board, as loaded before the pass.
    repo
        The project's own repo, as "owner/name".
    author_ignored
        The account the platform acts as, whose own comments are not feedback.
    start_manager
        Starts the manager of a project, by project name.
    """

    connection     : sqlite3.Connection
    forge          : ForgeSource
    entry          : ProjectEntry
    board          : Board
    repo           : str
    author_ignored : str
    start_manager  : Callable[[str], None]


# ------------------------------------
# --- Naming pull requests
# ------------------------------------

# Name a pull request in a sentence
def get_pull_name(pull: PullRef, *, own_repo: str) -> str:
    """Return "#12" for a pull request in the project's own repo, or "owner/name#12" for one in another."""
    is_other = pull.repo != "" and pull.repo.lower() != own_repo.lower()
    name = f"{pull.repo}#{pull.number}" if is_other else f"#{pull.number}"
    return name


# Name the conflict of a pull request at one commit
def get_conflict_ref(pull: PullRef) -> str:
    """Return the source_ref of the message that asks a worker to resolve this pull request at its head commit."""
    ref = f"{CONFLICT_REF_PREFIX}{pull.number}:{pull.head_ref}"
    return ref


# ------------------------------------
# --- One card
# ------------------------------------

# Finish a card whose pull requests have all merged
def finish_merged_card(review: ReviewPass, card: Card, pulls: List[PullRef]) -> List[str]:
    """
    Move a card whose pull requests have all merged to Done, and close it if nothing else did: a pull request the
    board does not link cannot close its card. Writes to the board and the state store.

    --- Arguments ---
    review
        The pass.
    card
        The card.
    pulls
        All its pull requests.
    --- Returns ---
        One line per change, for logs.
    """

    # A card already Done needs nothing
    lines: List[str] = []
    if card.status == Status.DONE:
        return lines

    # Move it, linking a merged pull request
    project_name = review.entry.project.name
    merged = [pull for pull in pulls if pull.state == PullState.MERGED]
    move_card_and_post(
        review.connection,
        project_name,
        review.board,
        card,
        status=Status.DONE,
        pull=merged[0],
        speaker=get_card_member(entry=review.entry, card=card).name,
    )

    # Close it when it has pull requests its board did not link
    if len(pulls) > len(card.pulls):
        names = ", ".join(f"{get_pull_name(pull, own_repo=review.repo)} ({pull.url})" for pull in merged)
        close_card(review.board, card, comment=f"All of this card's pull requests have merged: {names}", is_done=True)
    lines.append(f"{project_name}: {card.title!r} merged -> Done")

    # Return output
    return lines


# Block a card whose pull request was closed without merging
def block_closed_card(review: ReviewPass, card: Card, pulls: List[PullRef]) -> List[str]:
    """
    Move a card whose pull request was closed unmerged, with none open, to Blocked, ask the owner what should change,
    and wake the project's manager. Writes to the board and the state store.

    --- Arguments ---
    review
        The pass.
    card
        The card, in Review or Merge.
    pulls
        All its pull requests.
    --- Returns ---
        One line per change, for logs.
    """

    # Move the card
    entry = review.entry
    project_name = entry.project.name
    move_card_and_post(
        review.connection,
        project_name,
        review.board,
        card,
        status=Status.BLOCKED,
        speaker=get_card_member(entry=entry, card=card).name,
    )

    # Ask the owner, naming the pull request when the card has several
    closed = [pull for pull in pulls if pull.state not in (PullState.MERGED, PullState.OPEN)]
    last_name = get_pull_name(closed[-1], own_repo=review.repo) if len(closed) > 0 else ""
    which = f" ({last_name})" if len(pulls) > 1 and last_name != "" else ""
    channel = get_channel_name(project_name=project_name)
    add_alert(
        connection=review.connection,
        project=project_name,
        kind=KIND_CLOSED,
        text=(
            f"The pull request for {card.title!r}{which} was closed without merging, so the card is Blocked. "
            f"Say in #{channel} what should change, or move the card."
        ),
        card_item_id=card.card_id,
    )
    lines = [f"{project_name}: {card.title!r} pull request closed -> Blocked"]

    # Wake the manager, once per closed pull request
    event_ref = f"pull-{last_name.replace('#', '-').lstrip('-')}-closed" if last_name != "" else "pull-closed"
    note = wake_manager_for_card(
        review.connection,
        entry,
        replace(card, status=Status.BLOCKED),
        event_ref=event_ref,
        what="had its pull request closed without merging",
        details=f"{entry.project.owner} closed it unmerged; the reason may be in the pull request's comments.",
        start_manager=review.start_manager,
    )
    if note != "":
        lines.append(f"{project_name}: {note}")

    # Return output
    return lines


# Queue the new feedback on a card's open pull requests
def queue_feedback(
        review: ReviewPass,
        card: Card,
        pulls_open: List[PullRef],
    ) -> Tuple[ReviewDecision | None, int, bool]:
    """
    Read the review of each of a card's open pull requests and queue every new comment for the card's worker, with a
    marker for each change request it has not been handed yet. Writes to the state store.

    --- Arguments ---
    review
        The pass.
    card
        The card.
    pulls_open
        Its open pull requests.
    --- Returns ---
        The review of the pull requests as a whole, how many comments were new, and whether a change request was.
    """

    # Read each open pull request
    project_name = review.entry.project.name
    decisions: List[ReviewDecision | None] = []
    n_new = 0
    has_new_changes = False
    for pull in pulls_open:
        pull_review = get_pull_review(
            review.forge,
            repo=pull.repo or review.repo,
            number=pull.number,
            author_ignored=review.author_ignored,
        )
        decisions.append(pull_review.decision)

        # Queue each comment once
        name = get_pull_name(pull, own_repo=review.repo)
        heading = f"pull request {name}" if "/" not in name else name
        for feedback in pull_review.feedback:
            message_id = add_message(
                connection=review.connection,
                project=project_name,
                text=f"{feedback.author} on {heading}: {feedback.text}",
                card_item_id=card.card_id,
                source_ref=feedback.ref,
            )
            n_new += 1 if message_id is not None else 0

        # A change request the worker has not been handed yet makes it the worker's turn
        if pull_review.decision == ReviewDecision.CHANGES:
            marker_id = add_message(
                connection=review.connection,
                project=project_name,
                text=f"{review.entry.project.owner} requested changes on {heading}. Its review is above.",
                card_item_id=card.card_id,
                source_ref=f"changes-{pull_review.changes_ref}",
            )
            has_new_changes = has_new_changes or marker_id is not None

    # Combine the reviews
    decision = combine_reviews(decisions=decisions)

    # Return output
    return decision, n_new, has_new_changes


# Move a card with the review of its open pull requests
def follow_open_review(review: ReviewPass, card: Card, pulls: List[PullRef]) -> List[str]:
    """
    Queue new feedback on a card's open pull requests and move the card with its review: changes requested sends it
    to In Progress and an approval to Merge. An owner-reviewed card the owner moved to Merge themselves is approved
    by that move, and its manager is told the same way. Writes to the board and the state store.

    --- Arguments ---
    review
        The pass.
    card
        The card.
    pulls
        All its pull requests, at least one open.
    --- Returns ---
        One line per change, for logs.
    """

    # Queue the feedback
    entry = review.entry
    project_name = entry.project.name
    pulls_open = [pull for pull in pulls if pull.state == PullState.OPEN]
    decision, n_new, has_new_changes = queue_feedback(review, card, pulls_open)
    lines = []
    if n_new > 0:
        lines.append(f"{project_name}: {n_new} new comment(s) on {card.title!r}")

    # Decide where the card belongs, and how the manager is told it is ready to merge
    status, reason = None, ""
    how = ""
    is_moved_by_owner = False
    if decision == ReviewDecision.CHANGES and has_new_changes and card.status in STATUSES_WAITING:
        status, reason = Status.IN_PROGRESS, "changes requested -> In Progress"
    elif decision == ReviewDecision.APPROVED and card.status == Status.REVIEW:
        status, reason = Status.MERGE, "approved -> Merge"
        how = "approved"
    elif decision == ReviewDecision.APPROVED and card.status == Status.MERGE:
        # Approved again while in Merge, say after a fix dismissed the last approval: a new approval, so it is said
        how = "approved"
    elif decision is None and card.status == Status.MERGE and is_owner_review(card=card) and not list_message_refs(
            connection=review.connection, project=project_name, ref_prefix=f"merge-ready-{card.card_id}-"):
        # Only the owner moves an owner-reviewed card to Merge without a review (the manager's move is refused), so
        # the move is the approval: on a forge where the owner can't approve their own pull request, it is the only one.
        # A card that was approved before is one a fix left in Merge after dismissing that approval, which is no move
        how = "moved the card to Merge, approving"
        is_moved_by_owner = True
    if status is None and not how:
        return lines

    # Move it
    head = pulls_open[-1]
    if status is not None:
        move_card_and_post(
            review.connection,
            project_name,
            review.board,
            card,
            status=status,
            pull=head if status == Status.MERGE else None,
            speaker=get_card_member(entry=entry, card=card).name,
        )
        lines.append(f"{project_name}: {card.title!r} {reason}")

    # Tell the manager a card is ready to merge, once for each state of its pull request
    if how:
        message_id = add_message(
            connection=review.connection,
            project=project_name,
            text=(
                f"{entry.project.owner} {how} {get_pull_name(head, own_repo=review.repo)} for {card.title!r}. "
                f"It is in Merge: merge it when it is clean and its tests pass."
            ),
            source_ref=f"merge-ready-{card.card_id}-{head.number}-{head.head_ref}",
        )
        if is_moved_by_owner and message_id is not None:
            lines.append(f"{project_name}: {card.title!r} moved to Merge by {entry.project.owner} -> approved")

    # Return output
    return lines


# Review one card's pull requests
def review_card(review: ReviewPass, card: Card) -> List[str]:
    """
    Decide where one card stands from all its pull requests, the board's and the recorded ones, and act on it. Writes
    to the board and the state store.

    --- Arguments ---
    review
        The pass.
    card
        The card.
    --- Returns ---
        One line per change, for logs.
    """

    # Gather its pull requests; a Done card's recorded ones are not read again
    project_name = review.entry.project.name
    pulls = list(card.pulls)
    if card.status != Status.DONE:
        try:
            pulls = list_card_pull_refs(review.connection, review.forge, project_name, card, own_repo=review.repo)
        except ToolError as error:
            return [f"{project_name}: could not read {card.title!r}'s pull requests: {error}"]

    # Act on where they stand as a whole
    state = decide_review(pulls, own_repo=review.repo)
    if state == PullState.MERGED:
        lines = finish_merged_card(review, card, pulls)
    elif state == PullState.CLOSED and card.status in STATUSES_WAITING:
        lines = block_closed_card(review, card, pulls)
    elif state == PullState.OPEN:
        lines = follow_open_review(review, card, pulls)
    else:
        lines = []

    # Return output
    return lines


# ------------------------------------
# --- Conflicts
# ------------------------------------

# Queue the worker of the top conflicting pull request to resolve it, one at a time
def queue_conflict_fix(connection: sqlite3.Connection, entry: ProjectEntry, board: Board) -> List[str]:
    """
    Find the project's cards in Review or Merge whose open pull request conflicts with its base, and queue a message
    for the worker of the top one, in board order. That resumes the card: its next run merges the base in and
    resolves it.

    One at a time, so each lands on the latest base: nothing new is queued while a conflict message waits to be
    handed over, while a queued pull request still conflicts at the same commit, or while the forge is still working
    out whether any of them conflicts. A message's source_ref is the pull request and its head commit, so one
    conflict is queued once and a branch that conflicts again after a fix is queued again. Says in the project's
    channel, for the manager, which was queued and which wait. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    entry
        The project.
    board
        The project's board.
    --- Returns ---
        One line if a worker was queued, for logs.
    """

    # Gather the open pull requests of workers' cards in Review or Merge, in board order
    project_name = entry.project.name
    waiting: List[Tuple[Card, PullRef]] = []
    for card in board.cards:
        pull = get_open_pull(card=card) if card.number is not None else None
        if pull is not None and card.status in STATUSES_WAITING and not is_manager_card(entry=entry, card=card):
            waiting.append((card, pull))

    # Wait while the forge is still working any of them out
    lines: List[str] = []
    if any(pull.mergeable == Mergeable.UNKNOWN for _, pull in waiting):
        return lines
    conflicting = [(card, pull) for card, pull in waiting if pull.mergeable == Mergeable.CONFLICTING]
    if len(conflicting) == 0:
        return lines

    # One at a time: wait while a conflict message is unread, or a queued one still conflicts
    refs_pending = list_message_refs(connection, project_name, CONFLICT_REF_PREFIX, pending_only=True)
    refs_queued = set(list_message_refs(connection, project_name, CONFLICT_REF_PREFIX))
    if len(refs_pending) > 0 or any(get_conflict_ref(pull) in refs_queued for _, pull in conflicting):
        return lines

    # Queue the top one's worker
    card, pull = conflicting[0]
    worker = get_card_member(entry=entry, card=card).name
    base = card.base_branch or "the base branch"
    message_id = add_message(
        connection=connection,
        project=project_name,
        card_item_id=card.card_id,
        source_ref=get_conflict_ref(pull),
        text=(
            f"Your PR #{pull.number} conflicts with {base}: merge it in, resolve, run the tests, commit (the "
            f"platform pushes it), and say whether resolving changed behavior."
        ),
    )
    if message_id is None:
        return lines

    # Tell the manager which was queued and which wait
    others = ", ".join(f"#{other.number}" for _, other in conflicting[1:])
    text = f"For {entry.manager.name}: PR #{pull.number} ({card.title!r}) conflicts, so {worker} is queued to fix it."
    if others != "":
        text += f" Also conflicting, waiting their turn: {others}."
    add_alert(connection=connection, project=project_name, kind=KIND_CONFLICT, text=text, card_item_id=card.card_id)
    line = f"{project_name}: PR #{pull.number} conflicts, {worker} queued"
    lines.append(line + (f" ({others} waiting)" if others != "" else ""))

    # Return output
    return lines


# ------------------------------------
# --- The pass
# ------------------------------------

# Watch a project's pull requests: merges, closes and new feedback
def check_reviews(review: ReviewPass) -> List[str]:
    """
    Run the review pass over one project: keep every card's top line, act on each card's pull requests, then queue
    the worker of the top conflicting pull request. Writes to the board, the forge and the state store.

    --- Arguments ---
    review
        The pass: the project, its board and where its pull requests are.
    --- Returns ---
        One line per change, for logs.
    """

    # Each card's top line first, from the board as loaded, before this pass moves any card
    entry = review.entry
    lines = link_board_cards(review.connection, entry.project.name, review.board, owner=entry.project.owner)

    # Each card with a number: a note has no pull requests
    for card in review.board.cards:
        if card.number is not None:
            lines += review_card(review, card)

    # Pull requests that conflict with their base: one worker at a time resolves its own
    lines += queue_conflict_fix(review.connection, entry, review.board)

    # Return output
    return lines


# Review every active project's pull requests now, without starting any worker
def sync_reviews(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        *,
        start_manager: Callable[[str], None],
        lock_dir: Path = LOCK_DIR,
    ) -> List[str]:
    """
    Run the review pass for each active project, under the reviews lock, on one read of the board the projects
    share. Starts no worker. Writes to the boards, the forge and the state store.

    --- Arguments ---
    settings
        Where the boards and the forge are.
    connection
        Open state database.
    registry
        The projects.
    start_manager
        Starts the manager of a project, by project name.
    lock_dir
        The folder the reviews lock is in.
    --- Returns ---
        One line per change, for logs; one line if another pass holds the lock.
    """

    # One pass at a time
    lock_file = try_lock_reviews(lock_dir=lock_dir)
    if lock_file is None:
        return ["reviews skipped: another review pass is running"]

    # Review each active project that has a repo
    lines: List[str] = []
    try:
        author_ignored = get_identity(settings.forge).name
        repos = {entry.project.name: get_project_repo(entry.project) for entry in registry.entries if entry.active}
        boards = load_boards(
            get_board_source(settings, repo=None),
            repos=[repo for repo in repos.values() if repo is not None],
        )
        for entry in registry.entries:
            repo = repos.get(entry.project.name)
            if repo is None:
                continue
            review = ReviewPass(
                connection=connection,
                forge=settings.forge,
                entry=entry,
                board=boards[repo],
                repo=repo,
                author_ignored=author_ignored,
                start_manager=start_manager,
            )
            lines += check_reviews(review)
    finally:
        lock_file.close()

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.cards import add_card_pull
    from simplesoftwarefactory.state.messages import list_pending_messages, mark_messages_consumed
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.core import open_pull
    from simplesoftwarefactory.forge.engines.memory import MemoryForge, find_stored_pull
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, Label, PullRef
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import Feedback, ForgeSource, PullReview

    # Build a project and its team
    repo = "grace/facts"
    entry = ProjectEntry(
        project=Project(name="Animal Facts", folder=Path("/tmp/facts"), board_number=9, owner="Ada"),
        active=True,
        daily_cap=10,
        manager=Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="CodeMonkey", agent=AGENT_QWEN_CODE)],
    )

    # Pull requests are named by number, with their repo when it is another one
    pull_own = PullRef(number=12, state=PullState.OPEN, url="u", repo=repo, head_ref="abc")
    pull_other = PullRef(number=4, state=PullState.OPEN, url="u", repo="ada/site")
    assert get_pull_name(pull_own, own_repo="Grace/Facts") == "#12"
    assert get_pull_name(pull_other, own_repo=repo) == "ada/site#4"
    assert get_conflict_ref(pull_own) == "conflict:12:abc"

    # Build a card in Review whose one pull request conflicts or not, at a given head commit
    def make_card(index: int, mergeable: Mergeable, head: str = "a") -> Card:
        pull = PullRef(
            number=30 + index,
            state=PullState.OPEN,
            url=f"https://x/pull/{30 + index}",
            mergeable=mergeable,
            head_ref=f"{head}{index}",
        )
        card = Card(card_id=f"I_{index}", title=f"Card {index}", status=Status.REVIEW, number=index, pulls=(pull,))
        return card

    # Conflicting pull requests: only the top one's worker is queued, one at a time
    source_empty = BoardSource(engine="memory", options={OPTION_STORE: MemoryBoard()})
    board_empty = load_board(source_empty)
    clean, unknown, conflicting = Mergeable.CLEAN, Mergeable.UNKNOWN, Mergeable.CONFLICTING
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def queue(*cards: Card) -> List[str]:
            return queue_conflict_fix(connection, entry, replace(board_empty, cards=list(cards)))
        def list_pending() -> List[Any]:
            return list_pending_messages(connection=connection, project="Animal Facts")
        def consume() -> None:
            mark_messages_consumed(connection=connection, message_ids=[each.message_id for each in list_pending()])

        # Nothing conflicts, or the forge has not worked it out yet: nothing is queued
        assert queue(make_card(1, clean)) == []
        assert queue(make_card(1, unknown), make_card(2, conflicting)) == []
        assert list_pending() == []

        # Three conflict: only the top one is queued, and the manager hears which wait
        cards = [make_card(1, conflicting), make_card(2, conflicting), make_card(3, conflicting)]
        assert queue(*cards) == ["Animal Facts: PR #31 conflicts, CodeMonkey queued (#32, #33 waiting)"]
        messages = list_pending()
        assert [message.card_item_id for message in messages] == ["I_1"]
        assert messages[0].text.startswith("Your PR #31 conflicts with the base branch: merge it in")
        alerts = [row for row in list_unsent_alerts(connection=connection) if row["kind"] == KIND_CONFLICT]
        assert len(alerts) == 1 and "Zookeeper" in alerts[0]["text"]
        assert "waiting their turn: #32, #33" in alerts[0]["text"]

        # Already queued: nothing more, while unread and after its worker has taken it
        assert queue(*cards) == [] and len(list_pending()) == 1
        consume()
        assert queue(*cards) == [] and list_pending() == []

        # The board reordered mid-fix: still nobody else, since #31 still conflicts
        assert queue(cards[1], cards[0], cards[2]) == []

        # Its fix is pushed, a new head, and the forge is still checking: wait
        assert queue(make_card(1, unknown, head="b"), cards[1], cards[2]) == []

        # #31 is fixed: the next one is queued
        lines = queue(make_card(1, clean, head="b"), cards[1], cards[2])
        assert lines == ["Animal Facts: PR #32 conflicts, CodeMonkey queued (#33 waiting)"]
        assert [message.card_item_id for message in list_pending()] == ["I_2"]
        consume()
        assert queue(cards[1], cards[2]) == []

        # A fixed branch that conflicts again, its base having moved on, is queued again
        lines = queue(make_card(2, conflicting, head="b"), cards[2])
        assert lines[0].startswith("Animal Facts: PR #32 conflicts")

        # Cards outside Review, and the manager's own cards, are left alone
        consume()
        stray = replace(make_card(4, conflicting), status=Status.IN_PROGRESS)
        planning = replace(make_card(5, conflicting), worker="Zookeeper")
        assert queue(stray, planning) == []
        connection.close()

    # The pass moves a card with its review. The board links no pull request: the platform recorded the one it
    # opened, which is all a board without pull requests has
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        forge_store = MemoryForge()
        forge = ForgeSource(engine="memory", options={OPTION_FORGE_STORE: forge_store})
        pull = open_pull(forge, repo=repo, head="card/5-review-me", base="main", title="Review me", body="")
        add_card_pull(connection, "Animal Facts", card_item_id="I_5", repo=repo, number=pull.number, url=pull.url)
        stored = find_stored_pull(forge_store, repo=repo, number=pull.number)
        woken: List[str] = []

        # Run the pass on a one-card board in a given status, with a given review, and return where the card went
        def run(status: Status, review: PullReview, *, labels: Tuple[str, ...] = ()) -> Status | None:
            stored.review = review
            card = Card(card_id="I_5", title="Review me", status=status, number=5, url="https://b/5", labels=labels)
            board_store = MemoryBoard(cards=[card])
            review_pass = ReviewPass(
                connection=connection,
                forge=forge,
                entry=entry,
                board=load_board(BoardSource(engine="memory", options={OPTION_STORE: board_store})),
                repo=repo,
                author_ignored="bot",
                start_manager=woken.append,
            )
            check_reviews(review_pass)
            status_new = board_store.cards[0].status
            return status_new if status_new != status else None

        # Approved: the card goes to Merge and its manager is told
        approved = PullReview(decision=ReviewDecision.APPROVED)
        waiting = PullReview()
        assert run(Status.REVIEW, approved) == Status.MERGE
        texts = [message.text for message in list_pending_messages(connection=connection, project="Animal Facts")]
        assert any("is in Merge" in text for text in texts)

        # A change request the worker has not seen sends it to In Progress, once, with the comments queued
        feedback = (Feedback(ref="c1", author="Ada", text="Use metric."), Feedback(ref="c2", author="bot", text="x"))
        changes = PullReview(feedback=feedback, decision=ReviewDecision.CHANGES, changes_ref="R9")
        assert run(Status.REVIEW, changes) == Status.IN_PROGRESS
        texts = [message.text for message in list_pending_messages(connection=connection, project="Animal Facts")]
        assert "Ada on pull request #1: Use metric." in texts and not any(": x" in text for text in texts)
        assert run(Status.REVIEW, changes) is None

        # The approval above was dismissed by a fix: the card is in Merge with no review on a new commit, and it stays
        # with nothing new said to the manager, even though it is owner-reviewed
        def count_ready() -> int:
            messages = list_pending_messages(connection=connection, project="Animal Facts")
            return sum("It is in Merge" in message.text for message in messages)
        stored.pull = replace(stored.pull, head_ref="newer-commit")
        ready = count_ready()
        assert run(Status.MERGE, waiting) is None and count_ready() == ready
        assert run(Status.MERGE, waiting, labels=(Label.OWNER_REVIEW,)) is None and count_ready() == ready
        assert run(Status.MERGE, approved) is None
        assert run(Status.REVIEW, waiting) is None
        changes_again = PullReview(decision=ReviewDecision.CHANGES, changes_ref="R10")
        assert run(Status.MERGE, changes_again) == Status.IN_PROGRESS
        assert run(Status.IN_PROGRESS, approved) is None

        # Closed without merging: the card is Blocked, the owner is asked and the manager is woken
        stored.pull = replace(stored.pull, state=PullState.CLOSED)
        assert run(Status.REVIEW, waiting) == Status.BLOCKED
        kinds = [row["kind"] for row in list_unsent_alerts(connection=connection)]
        assert KIND_CLOSED in kinds and woken == ["Animal Facts"]
        assert run(Status.IN_PROGRESS, waiting) is None

        # Merged: the card is Done, from any status
        stored.pull = replace(stored.pull, state=PullState.MERGED)
        assert run(Status.MERGE, waiting) == Status.DONE
        assert run(Status.DONE, waiting) is None
        connection.close()

    # An owner-reviewed card the owner moves to Merge without a review is approved by the move, and the manager is told
    # once. A fix that dismisses that approval later leaves the card in Merge with nothing said
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        forge_store = MemoryForge()
        forge = ForgeSource(engine="memory", options={OPTION_FORGE_STORE: forge_store})
        pull = open_pull(forge, repo=repo, head="card/5-review-me", base="main", title="Review me", body="")
        add_card_pull(connection, "Animal Facts", card_item_id="I_5", repo=repo, number=pull.number, url=pull.url)
        stored = find_stored_pull(forge_store, repo=repo, number=pull.number)
        board_store = MemoryBoard(cards=[Card(card_id="I_5", title="Review me", status=Status.MERGE, number=5,
                                              url="https://b/5", labels=(Label.OWNER_REVIEW,))])

        # Run the pass on a review, and return how many notices say the card was moved to Merge, and how many say it
        # was approved
        def run_on_review(review: PullReview) -> Tuple[int, int]:
            stored.review = review
            review_pass = ReviewPass(
                connection=connection,
                forge=forge,
                entry=entry,
                board=load_board(BoardSource(engine="memory", options={OPTION_STORE: board_store})),
                repo=repo,
                author_ignored="bot",
                start_manager=lambda project: None,
            )
            check_reviews(review_pass)
            assert board_store.cards[0].status == Status.MERGE
            texts = [message.text for message in list_pending_messages(connection=connection, project="Animal Facts")]
            return (sum("moved the card to Merge, approving" in text for text in texts),
                    sum(" approved " in text for text in texts))

        # Moved to Merge with no review, the manager is told once, however often the pass runs
        assert run_on_review(PullReview()) == (1, 0)
        assert run_on_review(PullReview()) == (1, 0)

        # A fix dismisses that approval on a new commit: nothing new is said
        stored.pull = replace(stored.pull, head_ref="newer-commit")
        assert run_on_review(PullReview()) == (1, 0)

        # The owner approves the new commit: the manager is told it was approved, once
        assert run_on_review(PullReview(decision=ReviewDecision.APPROVED)) == (1, 1)
        assert run_on_review(PullReview(decision=ReviewDecision.APPROVED)) == (1, 1)
        connection.close()

    # A sync reads the shared board once for all its active projects, and not at all without one
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def make_entry(index: int, *, is_active: bool = True) -> ProjectEntry:
            name = f"Project {index}"
            project = Project(name=name, folder=Path("/tmp") / name, board_number=9, owner="Ada", repo=f"ada/p{index}")
            return replace(entry, project=project, active=is_active)
        dispatcher = DispatcherSettings(
            timezone="UTC",
            start_hour=7,
            end_hour=21,
            run_time_limit_minutes=180,
            stall_hours=6,
            max_concurrent_runs=1,
        )
        board_store = MemoryBoard(cards=[Card(card_id="I_1", title="Otter fact", status=Status.TODO, number=1)])
        settings = Settings(
            board=BoardSource(engine="memory", options={OPTION_STORE: board_store}),
            forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: MemoryForge()}),
            chat=ChatSource(engine="memory"),
            checks="local",
        )
        def sync(entries: List[ProjectEntry]) -> List[str]:
            registry = Registry(dispatcher=dispatcher, entries=entries)
            return sync_reviews(settings, connection, registry, start_manager=woken.append, lock_dir=Path(folder))
        assert sync([make_entry(index) for index in range(10)]) == [] and board_store.n_reads == 1
        assert sync([make_entry(1, is_active=False)]) == [] and board_store.n_reads == 1
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
