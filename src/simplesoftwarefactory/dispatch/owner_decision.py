# Documentation
"""
Dispatch Owner Decision

What the platform does when the owner decides a review on its page (see review_pages). Approve moves the card to
Merge and tells the project's manager to merge it, the same as the owner moving the card there. Revise queues the
owner's note for whoever does the card's work and moves the card back to In Progress, the same as a change request on
its pull request.

The review decides and the card follows, wherever the card is by then: the decision is carried out from any column.
A card that is already Done stays there, and its manager is told what the owner decided. A manager's own card has its
note sent to the manager. Only a card that is gone from the board is refused.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.review_decks import Review

# Local imports
from simplesoftwarefactory.datatypes.cards import PullState, Status
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.board.core import load_board
from simplesoftwarefactory.dispatch.decide import is_manager_card
from simplesoftwarefactory.dispatch.notices import move_card_and_post
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.registry import find_entry
from simplesoftwarefactory.review_decks import DECISION_APPROVE
from simplesoftwarefactory.settings import get_board_source
from simplesoftwarefactory.state.messages import add_message


# ------------------------------------
# --- Functions
# ------------------------------------

# Carry out the owner's decision on a review
def apply_decision(
        review: Review,
        decision: str,
        note: str,
        *,
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
    ) -> str:
    """
    Carry out the owner's decision on a review. Writes to the board and the state store.

    --- Arguments ---
    review
        The review.
    decision
        DECISION_APPROVE, or DECISION_REVISE.
    note
        What the owner wrote with it. Handed to whoever does the card's work when the decision is to revise, and to
        the manager when it is to approve.
    settings
        Where the board is.
    connection
        Open state database.
    registry
        The projects.
    --- Returns ---
        One line for the logs.
    --- Raises ---
    ValueError
        If the card is gone from the board, or the board cannot be changed. The message is written to the owner.
    """

    # Find the card as it is now
    entry = find_entry(registry=registry, name=review.project)
    project_name, owner = entry.project.name, entry.project.owner
    try:
        board = load_board(get_board_source(settings, repo=get_project_repo(entry.project)))
    except ToolError as error:
        raise ValueError(f"The board could not be read: {error}") from error
    cards = [card for card in board.cards if card.card_id == review.card_id]
    if len(cards) == 0:
        raise ValueError("This card is no longer on the board.")
    card = cards[0]
    is_finished = card.status == Status.DONE or not card.is_open

    # Approve: the card goes to its manager's queue, and the manager is told once
    is_approved = decision == DECISION_APPROVE
    pulls_open = [pull for pull in card.pulls if pull.state == PullState.OPEN]
    try:
        if is_approved:
            if not is_finished and card.status != Status.MERGE:
                move_card_and_post(connection, project_name, board, card, status=Status.MERGE, speaker=owner)
            head = pulls_open[-1] if len(pulls_open) > 0 else None
            where = "It is in Merge: merge it when it is clean and its tests pass."
            if is_finished:
                where = "It is already Done, so nothing waits to be merged."
            said = f" {owner} wrote: {note}" if note != "" else ""
            add_message(
                connection=connection,
                project=project_name,
                text=f"{owner} approved {card.title!r} on its review page. {where}{said}",
                source_ref=(
                    f"merge-ready-{card.card_id}-{head.number}-{head.head_ref}" if head is not None
                    else f"merge-ready-review-{review.key}"
                ),
            )

        # Revise: the note waits for whoever does the card's work, and the card is theirs again. A card that is
        # Done stays there, and its manager decides how to follow up
        else:
            is_managers = is_finished or is_manager_card(entry=entry, card=card)
            follow = " The card is already Done: decide how to follow up." if is_finished else ""
            add_message(
                connection=connection,
                project=project_name,
                text=f"{owner} reviewed {card.title!r} and asked for changes: {note}{follow}",
                card_item_id=None if is_managers else card.card_id,
                source_ref=f"review-{review.key}",
            )
            if not is_finished and card.status != Status.IN_PROGRESS:
                move_card_and_post(connection, project_name, board, card, status=Status.IN_PROGRESS, speaker=owner)
    except ToolError as error:
        raise ValueError(f"The card could not be moved: {error}") from error
    line = f"{project_name}: {owner} {'approved' if is_approved else 'asked for changes on'} {card.title!r}"

    # Return output
    return line


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Uses a board in memory and a state store in a temporary folder."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.review_decks import DECISION_REVISE, Review
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.board.core import add_card
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import BoardSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.datatypes.messages import ChatSource

    # A project with two cards waiting in Review
    store = MemoryBoard(title="Garden")
    settings = Settings(
        board=BoardSource(engine="memory", options={OPTION_STORE: store}),
        forge=ForgeSource(engine="memory"),
        chat=ChatSource(engine="memory"),
        checks="local",
    )
    entry = ProjectEntry(
        project=Project(name="Garden", folder=Path("/nonexistent/garden"), board_number=1, owner="Ada"),
        active=True,
        daily_cap=1,
        manager=Member(name="Gardener", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Sprout", agent=AGENT_CLAUDE_CODE)],
    )
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    registry = Registry(dispatcher=dispatcher, entries=[entry], owner="Ada")
    board = load_board(settings.board)
    tulips = add_card(board, title="Plant tulips", body="", status=Status.REVIEW, done_when="Planted.")
    roses = add_card(board, title="Prune roses", body="", status=Status.REVIEW, done_when="Pruned.")
    def make_review(card_id: str, key: str) -> Review:
        return Review(key=key, token="t", project="Garden", card_id=card_id, card_title="A card")
    def get_status(card_id: str) -> Status | None:
        return [card.status for card in load_board(settings.board).cards if card.card_id == card_id][0]

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def decide(review: Review, decision: str, note: str = "") -> str:
            return apply_decision(review, decision, note, settings=settings, connection=connection, registry=registry)

        # Approve: the card is in Merge and the manager is told
        line = decide(make_review(tulips.card_id, "review-key-1"), DECISION_APPROVE, "Lovely.")
        assert line == "Garden: Ada approved 'Plant tulips'"
        assert get_status(tulips.card_id) == Status.MERGE
        messages = list_pending_messages(connection=connection, project="Garden")
        assert len(messages) == 1 and messages[0].card_item_id is None
        assert "approved 'Plant tulips'" in messages[0].text and messages[0].text.endswith("Ada wrote: Lovely.")

        # Revise: the note waits for the card's worker and the card is In Progress
        line = decide(make_review(roses.card_id, "review-key-2"), DECISION_REVISE, "Cut lower.")
        assert line == "Garden: Ada asked for changes on 'Prune roses'"
        assert get_status(roses.card_id) == Status.IN_PROGRESS
        messages = list_pending_messages(connection=connection, project="Garden")
        assert len(messages) == 2 and messages[1].card_item_id == roses.card_id
        assert messages[1].text == "Ada reviewed 'Prune roses' and asked for changes: Cut lower."

        # The card follows the review from any column: sent back from Merge, the tulips are the worker's again
        line = decide(make_review(tulips.card_id, "review-key-3"), DECISION_REVISE, "Again.")
        assert get_status(tulips.card_id) == Status.IN_PROGRESS
        messages = list_pending_messages(connection=connection, project="Garden")
        assert len(messages) == 3 and messages[2].card_item_id == tulips.card_id

        # A manager's own card has its note sent to the manager
        plan = add_card(board, title="Plan beds", status=Status.REVIEW, done_when="Planned.", worker="Gardener")
        decide(make_review(plan.card_id, "review-key-4"), DECISION_REVISE, "Add herbs.")
        assert get_status(plan.card_id) == Status.IN_PROGRESS
        messages = list_pending_messages(connection=connection, project="Garden")
        assert messages[3].card_item_id is None and messages[3].text.endswith("asked for changes: Add herbs.")

        # A card that is already Done stays there, and its manager hears the decision either way
        done = add_card(board, title="Rake leaves", body="", status=Status.DONE, done_when="Raked.")
        decide(make_review(done.card_id, "review-key-5"), DECISION_APPROVE)
        decide(make_review(done.card_id, "review-key-6"), DECISION_REVISE, "Rake the back too.")
        assert get_status(done.card_id) == Status.DONE
        messages = list_pending_messages(connection=connection, project="Garden")
        assert "It is already Done, so nothing waits to be merged." in messages[4].text
        assert messages[5].card_item_id is None and messages[5].text.endswith("decide how to follow up.")

        # A card that is gone from the board is refused
        try:
            decide(make_review("no-such-card", "review-key-7"), DECISION_REVISE, "Again.")
            raise AssertionError("a decision on a card that is gone should be refused")
        except ValueError as error:
            assert "no longer" in str(error)
        assert len(list_pending_messages(connection=connection, project="Garden")) == 6
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
