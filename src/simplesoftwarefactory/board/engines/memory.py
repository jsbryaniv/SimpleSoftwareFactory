# Documentation
"""
Memory Board Engine

A board kept in memory: a list of cards in a `MemoryBoard`, passed to the engine in the board source's options. It is
the board the tests run on, and the smallest complete example of what a board engine has to do.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from typing import Dict, List
from dataclasses import dataclass, field, replace

# Local imports
from simplesoftwarefactory.datatypes.cards import ATTRIBUTE_BY_FIELD, Board, BoardSource, Card, CardField, Status
from simplesoftwarefactory.datatypes.errors import ToolError


# The option of a board source that holds its memory board
OPTION_STORE = "store"

# The option that gives a memory board a web address, for code that links to boards
OPTION_URL = "url"


# A board held in memory
@dataclass(kw_only=True)
class MemoryBoard:
    """
    The cards of one board, and what was prepared on it.

    --- Attributes ---
    title
        The board's name.
    cards
        Its cards, top first, closed ones included.
    workers
        The team members cards can be assigned to, each with its role.
    readme
        The board's own description.
    comments
        What was said when each card was closed, by card ID.
    n_reads
        How many times the board was read, for tests that count the reads of a pass.
    refuse
        A test hook, asked before each read ("read") and each move ("move"): True makes that call fail the way a
        forge's refusal would, with a ToolError. None refuses nothing.
    """

    title    : str = "Board"
    cards    : List[Card] = field(default_factory=list)
    workers  : Dict[str, str] = field(default_factory=dict)
    readme   : str = ""
    comments : Dict[str, str] = field(default_factory=dict)
    n_reads  : int = 0
    refuse   : Callable[[str], bool] | None = None


# Fail a call the test hook refuses, as a forge's error would
def _check_refusal(store: MemoryBoard, operation: str) -> None:
    """Raise a ToolError if the store's test hook refuses this operation."""
    if store.refuse is not None and store.refuse(operation):
        raise ToolError(f"The board refused the {operation} (a test)")
    return


# Find the memory board a source points at
def _get_store(source: BoardSource) -> MemoryBoard:
    """Return the source's memory board, or raise if it has none."""

    # Read the store from the options
    store = source.options.get(OPTION_STORE)
    if not isinstance(store, MemoryBoard):
        raise ValueError(f"A memory board source needs a MemoryBoard in its {OPTION_STORE!r} option, got {store!r}.")

    # Return output
    return store


# Swap a card on a memory board for a changed copy
def _replace_card(board: Board, card: Card, **changes: object) -> None:
    """Replace the stored card that has this card's ID with a copy carrying the changes."""

    # Find the stored card and swap it in place
    store = _get_store(source=board.source)
    index = [stored.card_id for stored in store.cards].index(card.card_id)
    store.cards[index] = replace(store.cards[index], **changes)


# Read the board
def load_board_memory(source: BoardSource) -> Board:
    """
    Snapshot the memory board's open cards.

    --- Arguments ---
    source
        The board source, with its `MemoryBoard` in its options.
    --- Returns ---
        The open cards, top first.
    """

    # Copy the open cards, so later changes don't reach this snapshot
    store = _get_store(source=source)
    store.n_reads += 1
    _check_refusal(store=store, operation="read")
    board = Board(source=source, title=store.title, cards=[card for card in store.cards if card.is_open])

    # Return output
    return board


# Keep one project's cards of the whole board
def narrow_board_memory(board: Board, *, repo: str) -> Board:  # noqa: ARG001 (a memory board has one project)
    """Return the snapshot again as one project's: a memory board holds a single project, so every card is its."""
    board_project = Board(source=board.source, title=board.title, cards=list(board.cards))
    return board_project


# Add a card at the bottom of the board
def add_card_memory(
        board: Board,
        *,
        title: str,
        body: str,
        status: Status,
        done_when: str | None,
        worker: str | None,
        labels: Tuple[str, ...],
    ) -> Card:
    """
    Add a card to the memory board.

    --- Arguments ---
    board
        The board to add to.
    title
        Card title.
    body
        Card description.
    status
        The column it starts in.
    done_when
        How the worker knows the card is finished.
    worker
        The team member assigned to it.
    labels
        Labels to put on it.
    --- Returns ---
        The new card, numbered one past the board's highest.
    """

    # Number the card and add it
    store  = _get_store(source=board.source)
    number = max([card.number or 0 for card in store.cards], default=0) + 1
    card   = Card(
        card_id=f"memory-{number}",
        title=title,
        body=body,
        status=status,
        number=number,
        labels=labels,
        done_when=done_when,
        worker=worker,
    )
    store.cards.append(card)

    # Return output
    return card


# Change a card's title or description
def edit_card_memory(board: Board, card: Card, *, title: str | None, body: str | None) -> None:
    """
    Change a card's title, description or both.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    title
        The new title, or None to keep it.
    body
        The new description, or None to keep it.
    """

    # Change what was given
    changes = {name: text for name, text in (("title", title), ("body", body)) if text is not None}
    _replace_card(board, card, **changes)


# Move a card to another column
def move_card_memory(board: Board, card: Card, *, status: Status) -> None:
    """
    Set a card's status.

    --- Arguments ---
    board
        The card's board.
    card
        The card to move.
    status
        The column it moves to.
    """

    # Set the status, unless the test hook refuses it
    _check_refusal(store=_get_store(source=board.source), operation="move")
    _replace_card(board, card, status=status)


# Set one of a card's fields
def set_card_field_memory(board: Board, card: Card, *, name: CardField, text: str | None) -> None:
    """
    Set or clear one of a card's fields.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    name
        The field to set.
    text
        Its new value, or None to clear it.
    """

    # Store the value under the field's attribute; the repos field holds a tuple
    value: object = text
    if name == CardField.REPOS:
        value = tuple(part.strip() for part in (text or "").split(",") if part.strip() != "")
    _replace_card(board, card, **{ATTRIBUTE_BY_FIELD[name]: value})


# Move a card up or down its board
def set_card_position_memory(board: Board, card: Card, *, after: Card | None) -> None:
    """
    Place a card right after another, or at the top.

    --- Arguments ---
    board
        The card's board.
    card
        The card to place.
    after
        The card it goes right after, or None for the top.
    """

    # Take the card out, then put it back in its new place
    store  = _get_store(source=board.source)
    stored = [candidate for candidate in store.cards if candidate.card_id == card.card_id][0]
    store.cards.remove(stored)
    ids    = [candidate.card_id for candidate in store.cards]
    index  = 0 if after is None else ids.index(after.card_id) + 1
    store.cards.insert(index, stored)


# Put a label on a card or take it off
def set_card_label_memory(board: Board, card: Card, *, label: str, is_on: bool) -> None:
    """
    Add or remove one of a card's labels.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    label
        The label.
    is_on
        True to add it, False to remove it.
    """

    # Rebuild the labels with or without this one
    store  = _get_store(source=board.source)
    stored = [candidate for candidate in store.cards if candidate.card_id == card.card_id][0]
    labels = tuple(kept for kept in stored.labels if kept != label) + ((label,) if is_on else ())
    _replace_card(board, card, labels=labels)


# Mark a card as blocked by another, or free it
def set_card_blocker_memory(board: Board, card: Card, *, blocker: Card, is_blocking: bool) -> None:
    """
    Link or unlink a card that blocks another.

    --- Arguments ---
    board
        The cards' board.
    card
        The card that waits.
    blocker
        The card it waits for.
    is_blocking
        True to link them, False to unlink them.
    """

    # Blockers are kept by number, so the blocker needs one
    if blocker.number is None:
        raise ValueError(f"Card {blocker.title!r} has no number, so it can't block another card.")

    # Rebuild the blockers with or without this one
    store    = _get_store(source=board.source)
    stored   = [candidate for candidate in store.cards if candidate.card_id == card.card_id][0]
    blockers = tuple(kept for kept in stored.blockers if kept != blocker.number)
    blockers = blockers + ((blocker.number,) if is_blocking else ())
    _replace_card(board, card, blockers=blockers)


# Close a card
def close_card_memory(board: Board, card: Card, *, comment: str, is_done: bool) -> None:
    """
    Close a card with a comment, and free the cards it blocked.

    --- Arguments ---
    board
        The card's board.
    card
        The card to close.
    comment
        What to say on the card as it closes.
    is_done
        True if its work was finished, False if it was dropped.
    """

    # Close the card and keep the comment
    store = _get_store(source=board.source)
    _replace_card(board, card, is_open=False, status=Status.DONE if is_done else card.status)
    store.comments[card.card_id] = comment

    # A closed card no longer blocks any other
    for index, stored in enumerate(store.cards):
        blockers = tuple(number for number in stored.blockers if number != card.number)
        store.cards[index] = replace(stored, blockers=blockers)


# Say where the board's page is
def get_board_url_memory(source: BoardSource) -> str | None:
    """
    Return the memory board's web address: whatever its source's `url` option says, since it has no page.

    --- Arguments ---
    source
        The board source.
    --- Returns ---
        The address given in the options, or None.
    """

    # Read the address from the options
    url = source.options.get(OPTION_URL)

    # Return output
    return url


# Say what closes a card from a pull request
def get_closing_text_memory(board: Board, card: Card) -> str | None:
    """
    Return None: a memory board does not follow pull requests, so the platform tracks them itself.

    --- Arguments ---
    board
        The card's board.
    card
        The card the pull request is for.
    --- Returns ---
        None, always.
    """

    # A memory board has no closing keyword
    text = None

    # Return output
    return text


# Make the board ready for the teams that use it
def prepare_board_memory(source: BoardSource, *, workers: Dict[str, str], readme: str) -> List[str]:
    """
    Record the team members cards can be assigned to, and the board's description.

    --- Arguments ---
    source
        The board source.
    workers
        Every team member's name, with its role.
    readme
        The board's description.
    --- Returns ---
        One line per thing that changed.
    """

    # Record what differs
    store = _get_store(source=source)
    lines = []
    if store.workers != workers:
        store.workers = dict(workers)
        lines.append("board: workers updated with the teams' names")
    if store.readme != readme:
        store.readme = readme
        lines.append("board: README updated")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Add two cards to an empty board
    store  = MemoryBoard(title="Chess")
    source = BoardSource(engine="memory", options={OPTION_STORE: store})
    board  = load_board_memory(source=source)
    first  = add_card_memory(board, title="Add castling", body="", status=Status.TODO, done_when="It castles.",
                             worker=None, labels=())
    second = add_card_memory(board, title="Add en passant", body="", status=Status.BACKLOG, done_when=None,
                             worker="Wk", labels=("auto-merge",))
    assert [(card.number, card.title) for card in load_board_memory(source=source).cards] == [
        (1, "Add castling"), (2, "Add en passant")]

    # A snapshot does not change when the board does
    move_card_memory(board, first, status=Status.IN_PROGRESS)
    assert board.cards == []
    assert load_board_memory(source=source).cards[0].status == Status.IN_PROGRESS

    # Edits, fields, labels and blockers land on the stored card
    edit_card_memory(board, second, title="Add en passant capture", body=None)
    set_card_field_memory(board, second, name=CardField.DUE, text="2026-12-24")
    set_card_field_memory(board, second, name=CardField.REPOS, text="grace/site, grace/docs")
    set_card_label_memory(board, second, label="auto-merge", is_on=False)
    set_card_label_memory(board, second, label="owner-review", is_on=True)
    set_card_blocker_memory(board, second, blocker=first, is_blocking=True)
    changed = load_board_memory(source=source).cards[1]
    assert (changed.title, changed.body, changed.due) == ("Add en passant capture", "", "2026-12-24")
    assert (changed.repos, changed.labels, changed.blockers) == (("grace/site", "grace/docs"), ("owner-review",), (1,))

    # A card moves to the top, or right after another
    set_card_position_memory(board, second, after=None)
    assert [card.number for card in load_board_memory(source=source).cards] == [2, 1]
    set_card_position_memory(board, second, after=first)
    assert [card.number for card in load_board_memory(source=source).cards] == [1, 2]

    # Closing a card takes it off the board and frees what it blocked
    close_card_memory(board, first, comment="Merged.", is_done=True)
    cards = load_board_memory(source=source).cards
    assert [card.number for card in cards] == [2] and cards[0].blockers == ()
    assert store.comments == {"memory-1": "Merged."}

    # Preparing the board reports only what changed
    assert len(prepare_board_memory(source=source, workers={"Wk": "worker"}, readme="How it works.")) == 2
    assert prepare_board_memory(source=source, workers={"Wk": "worker"}, readme="How it works.") == []

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
