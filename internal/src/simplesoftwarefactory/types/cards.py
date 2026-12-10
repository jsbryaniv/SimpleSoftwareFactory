# Documentation
"""
Cards

The shared vocabulary of the board: a card, its status and fields, the pull requests that deliver it, and the board
it sits on. Every board engine reads and writes these types, and nothing above the engines knows which board tool is
behind them.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from enum import StrEnum
from typing import Any, Dict, List, Tuple
from dataclasses import dataclass, field


# Where a card stands
class Status(StrEnum):
    """The columns every board has, in the order work moves through them."""

    BACKLOG     = "Backlog"       # Deferred on purpose: never picked up automatically
    TODO        = "To Do"         # Ready: the top one is the next worked
    IN_PROGRESS = "In Progress"   # A worker is on it
    REVIEW      = "Review"        # The owner's turn: a review, a question, or a merge that failed
    MERGE       = "Merge"         # The manager's queue: finished work waiting to be merged
    BLOCKED     = "Blocked"       # Can't move until something else happens
    DONE        = "Done"          # Finished and merged


# A marker on a card that changes how its finished work is handled
class Label(StrEnum):
    """The labels the platform acts on."""

    AUTO_MERGE   = "auto-merge"     # The platform merges it as soon as it is done
    OWNER_REVIEW = "owner-review"   # The owner reviews it before it merges
    REVIEW       = "review"         # The older name for owner-review, still honored


# A named value on a card, beyond its title, description and status
class CardField(StrEnum):
    """The fields a card can carry, by the name the owner sees on the board."""

    DONE_WHEN    = "Done when"      # How the worker knows the card is finished
    WORKER       = "Worker"         # The team member who works it
    BASE_BRANCH  = "Base branch"    # The branch to start from and merge into, if not the project's
    START        = "Start"          # When it may first be worked
    REPEAT       = "Repeat"         # How often a new copy is made, such as "1d"
    REPEAT_UNTIL = "Repeat until"   # When the copies stop
    DUE          = "Due"            # A real deadline
    REPOS        = "Repos"          # Other repos the card works in


# Where a pull request stands
class PullState(StrEnum):
    """The lifecycle of a pull request."""

    OPEN   = "OPEN"
    MERGED = "MERGED"
    CLOSED = "CLOSED"


# Whether a pull request can merge into its base as it is
class Mergeable(StrEnum):
    """What the forge says about merging a pull request."""

    CLEAN       = "MERGEABLE"
    CONFLICTING = "CONFLICTING"
    UNKNOWN     = "UNKNOWN"       # The forge has not worked it out yet


# The fields that schedule a card
FIELDS_SCHEDULE = (CardField.START, CardField.REPEAT, CardField.REPEAT_UNTIL, CardField.DUE)

# The card attribute that holds each field's value
ATTRIBUTE_BY_FIELD = {
    CardField.DONE_WHEN    : "done_when",
    CardField.WORKER       : "worker",
    CardField.BASE_BRANCH  : "base_branch",
    CardField.START        : "start",
    CardField.REPEAT       : "repeat",
    CardField.REPEAT_UNTIL : "repeat_until",
    CardField.DUE          : "due",
    CardField.REPOS        : "repos",
}


# A pull request that delivers a card's work
@dataclass(frozen=True, kw_only=True)
class PullRef:
    """
    One pull request, as much as the platform needs to follow it.

    --- Attributes ---
    number
        Its number in its repo.
    state
        Whether it is open, merged or closed.
    url
        Its web address.
    repo
        The repo it is in, as "owner/name". Empty means the card's own repo.
    mergeable
        Whether it can merge into its base as it is.
    head_ref
        The commit at its head, so a new push can be told from the last one.
    """

    number    : int
    state     : PullState
    url       : str
    repo      : str = ""
    mergeable : Mergeable = Mergeable.UNKNOWN
    head_ref  : str = ""


# One card on a board
@dataclass(frozen=True, kw_only=True)
class Card:
    """
    One card: a milestone of work, with what the platform needs to pick it, work it and deliver it.

    --- Attributes ---
    card_id
        The board's own ID for the card. Opaque: only its engine reads meaning into it.
    title
        Card title.
    body
        Card description. Empty if none.
    status
        The column it is in, or None if it has none yet.
    number
        The number people call it by, as in "#12". None for a card that has none, such as a draft.
    url
        Its web address, if the board gives it one.
    is_open
        False once the board has closed the card.
    labels
        The labels on it.
    blockers
        Numbers of the cards that block it and are still open.
    pulls
        The pull requests the board itself links to it. Others are tracked in the state store.
    done_when
        How the worker knows the card is finished.
    worker
        The team member assigned to it, or None for nobody.
    base_branch
        The branch to start from and merge into, or None for the project's.
    start
        When it may first be worked, as the owner wrote it, or None for now.
    repeat
        How often a new copy is made, such as "1d", or None.
    repeat_until
        When the copies stop, or None.
    due
        Its deadline, as the owner wrote it, or None.
    repos
        Other repos it works in, each as "owner/name".
    ref
        Whatever its engine needs to find the card again. Never read outside the engine.
    """

    card_id      : str
    title        : str
    body         : str = ""
    status       : Status | None = None
    number       : int | None = None
    url          : str | None = None
    is_open      : bool = True
    labels       : Tuple[str, ...] = ()
    blockers     : Tuple[int, ...] = ()
    pulls        : Tuple[PullRef, ...] = ()
    done_when    : str | None = None
    worker       : str | None = None
    base_branch  : str | None = None
    start        : str | None = None
    repeat       : str | None = None
    repeat_until : str | None = None
    due          : str | None = None
    repos        : Tuple[str, ...] = ()
    ref          : Any = field(default=None, compare=False, repr=False)


# Which board a project's cards are on, and how to reach it
@dataclass(frozen=True, kw_only=True)
class BoardSource:
    """
    One project's place on a board: the engine that speaks to the board, and what that engine needs to find it.

    --- Attributes ---
    engine
        The board engine's name, as the config gives it.
    options
        What the engine needs: where the board is, the project's slice of it, and credentials.
    """

    engine  : str
    options : Dict[str, Any] = field(default_factory=dict, repr=False)


# One project's cards, as they stood when the board was read
@dataclass(frozen=True, kw_only=True)
class Board:
    """
    A snapshot of one project's cards.

    --- Attributes ---
    source
        Where the snapshot came from, so changes go back to the same board.
    title
        The board's name, for messages.
    cards
        Every card that is not archived, in the board's own order: the top one first.
    ref
        Whatever the engine needs to change the board. Never read outside the engine.
    """

    source : BoardSource
    title  : str
    cards  : List[Card]
    ref    : Any = field(default=None, compare=False, repr=False)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    from dataclasses import replace

    # A status and a field read as the words the owner sees
    assert Status.TODO == "To Do" and Status("In Progress") is Status.IN_PROGRESS
    assert CardField.DONE_WHEN == "Done when"

    # Every field has a card attribute to hold it
    card = Card(card_id="c-1", title="Add castling", status=Status.TODO, number=5, done_when="It castles.")
    for card_field in CardField:
        assert hasattr(card, ATTRIBUTE_BY_FIELD[card_field])

    # Two snapshots of one card are equal whatever their engine keeps on them
    assert replace(card, ref={"node": "N_5"}) == card

    # A board keeps its cards in order and remembers where it came from
    board = Board(source=BoardSource(engine="memory"), title="Chess", cards=[card])
    assert board.cards[0].number == 5 and board.source.engine == "memory"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
