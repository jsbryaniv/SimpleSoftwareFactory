# Documentation
"""
Card Rules

What the platform reads from a card, whatever board it is on: whether it is free to start, how its finished work is
reviewed, which branch its work goes on, and which card comes next. Also the one line the platform keeps at the top of
a card's description.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from datetime import datetime
    from simplesoftwarefactory.datatypes.cards import Board, Card, PullRef

# Regular imports
import re

# Local imports
from simplesoftwarefactory.schedule import has_started
from simplesoftwarefactory.datatypes.cards import Label, PullState, Status


# What a card's branch name starts with
BRANCH_PREFIX = "card/"

# The most characters of a card's title that go into its slug
SLUG_LENGTH_MAX = 40

# The managed line at the top of a card's description: its pull requests, or what the owner is waited on for
PATTERN_TOP_LINE = re.compile(r"^\*\*(?:Pull requests?: |Waiting on ).*$")


# Check whether a card's blockers are all closed
def is_unblocked(card: Card) -> bool:
    """Return True if no open card blocks this one."""
    return len(card.blockers) == 0


# Check whether a card is merged without anyone's review
def is_auto_merge(card: Card) -> bool:
    """Return True if the card has the auto-merge label."""
    return Label.AUTO_MERGE in card.labels


# Check whether the owner reviews a card before it merges
def is_owner_review(card: Card) -> bool:
    """Return True if the card has the owner-review label, or the older review label."""
    return Label.OWNER_REVIEW in card.labels or Label.REVIEW in card.labels


# Find a card's open pull request
def get_open_pull(card: Card) -> PullRef | None:
    """Return the card's first open pull request, or None."""
    pulls_open = [pull for pull in card.pulls if pull.state == PullState.OPEN]
    return pulls_open[0] if len(pulls_open) > 0 else None


# Build a short name for a card, used in its branch and progress note
def get_card_slug(card: Card) -> str:
    """
    Name a card by its number and title, as lowercase words joined by dashes.

    --- Arguments ---
    card
        The card to name.
    --- Returns ---
        A name such as "12-add-castling", without the number for a card that has none.
    """

    # Join the title's words, cut to length
    words = "-".join(re.findall(r"[a-z0-9]+", card.title.lower()))[:SLUG_LENGTH_MAX].strip("-")

    # Lead with the number when the card has one
    slug = f"{card.number}-{words}" if card.number is not None else words

    # Return output
    return slug


# Name the branch a card's work goes on
def get_card_branch(card: Card) -> str:
    """Return the card's branch name, such as "card/12-add-castling"."""
    return BRANCH_PREFIX + get_card_slug(card=card)


# Name the branch a card's work goes on in another repo
def get_cross_branch(card: Card, *, project_repo: str) -> str:
    """
    Name a card's branch in a repo other than its project's.

    --- Arguments ---
    card
        The card being worked.
    project_repo
        The card's own repo, as "owner/name".
    --- Returns ---
        The branch, led by the project's repo name so two projects never collide in a shared repo.
    """

    # Lead the card's branch with its project's repo name
    branch = f"{project_repo.split('/')[-1].lower()}/{get_card_branch(card=card)}"

    # Return output
    return branch


# Pick the top To Do card that is free to start
def select_next_card(board: Board, *, now: datetime | None = None, timezone: str = "UTC") -> Card | None:
    """
    Find the next card to work: the top To Do card whose blockers are closed and whose start has come.

    --- Arguments ---
    board
        The project's cards, top first.
    now
        The current time, time zone aware. None ignores start times.
    timezone
        The time zone a start written without an offset is read in.
    --- Returns ---
        The next card, or None if no To Do card is free to start.
    """

    # Keep the To Do cards that are free to start, in board order
    cards_free = [
        card for card in board.cards
        if card.status == Status.TODO
        and is_unblocked(card=card)
        and (now is None or has_started(start_text=card.start, now=now, timezone=timezone))
    ]

    # Take the top one
    card_next = cards_free[0] if len(cards_free) > 0 else None

    # Return output
    return card_next


# Find a card by its number
def find_card_by_number(board: Board, *, number: int) -> Card:
    """
    Find the card people call by this number.

    --- Arguments ---
    board
        The project's cards.
    number
        The card's number, as in "#12".
    --- Returns ---
        The matching card.
    """

    # Search the cards
    cards_found = [card for card in board.cards if card.number == number]
    if len(cards_found) == 0:
        raise ValueError(f"No card #{number} on board {board.title!r}.")
    card = cards_found[0]

    # Return output
    return card


# Find a card by the board's own ID for it
def find_card(board: Board, *, card_id: str) -> Card:
    """
    Find the card with this ID.

    --- Arguments ---
    board
        The project's cards.
    card_id
        The board's own ID for the card.
    --- Returns ---
        The matching card.
    """

    # Search the cards
    cards_found = [card for card in board.cards if card.card_id == card_id]
    if len(cards_found) == 0:
        raise ValueError(f"No card with ID {card_id!r} on board {board.title!r}.")
    card = cards_found[0]

    # Return output
    return card


# Read the first line of a card's description
def get_top_line(body: str) -> str:
    """Return the description's first line, stripped, or "" for an empty description."""
    return body.replace("\r\n", "\n").split("\n")[0].strip()


# Put one managed line at the top of a card's description
def set_top_line(body: str, *, line: str) -> str:
    """
    Lead a description with the platform's managed line, replacing one already there.

    --- Arguments ---
    body
        The card's description.
    line
        The line to put first.
    --- Returns ---
        The description with the line first and the rest after a blank line.
    """

    # Drop a managed line already there, and the blank lines after it
    lines = body.replace("\r\n", "\n").split("\n")
    if PATTERN_TOP_LINE.match(lines[0].strip()):
        lines = lines[1:]
    while len(lines) > 0 and lines[0].strip() == "":
        lines = lines[1:]

    # Lead with the new line
    rest      = "\n".join(lines).rstrip()
    body_new  = line if rest == "" else f"{line}\n\n{rest}"

    # Return output
    return body_new


# Put links to a card's pull requests at the top of its description
def set_pull_links(body: str, *, urls: List[str]) -> str:
    """
    Lead a description with one line linking the card's pull requests.

    --- Arguments ---
    body
        The card's description.
    urls
        The pull requests' web addresses.
    --- Returns ---
        The description with the links first, or unchanged when there are none.
    """

    # Nothing to link
    if len(urls) == 0:
        return body

    # Lead with the links
    label    = "Pull request" if len(urls) == 1 else "Pull requests"
    body_new = set_top_line(body=body, line=f"**{label}: {' · '.join(urls)}**")

    # Return output
    return body_new


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import pytest
    from datetime import UTC, datetime
    from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card, PullRef

    # Build a board of four cards, the second blocked and the third not yet started
    cards = [
        Card(card_id="c-1", title="Set up the board", status=Status.DONE, number=1),
        Card(card_id="c-2", title="Add castling", status=Status.TODO, number=2, blockers=(1,)),
        Card(card_id="c-3", title="Add en passant", status=Status.TODO, number=3, start="2027-01-01T09:00"),
        Card(card_id="c-4", title="Add promotion!", status=Status.TODO, number=4, labels=("auto-merge",)),
    ]
    board = Board(source=BoardSource(engine="memory"), title="Chess", cards=cards)

    # The next card is the top To Do card that is unblocked and has started
    now = datetime(2026, 12, 8, 17, 0, tzinfo=UTC)
    assert select_next_card(board=board, now=now) == cards[3]
    assert select_next_card(board=board) == cards[2]
    assert select_next_card(board=Board(source=board.source, title="Chess", cards=cards[:2])) is None

    # Labels decide how finished work is reviewed
    assert is_auto_merge(card=cards[3]) and not is_owner_review(card=cards[3])
    assert is_owner_review(card=Card(card_id="c-5", title="Rewrite the charter", labels=("review",)))

    # A card's branch is named for its number and title
    assert get_card_branch(card=cards[3]) == "card/4-add-promotion"
    assert get_card_slug(card=Card(card_id="c-6", title="A draft")) == "a-draft"
    assert get_cross_branch(card=cards[3], project_repo="grace/Chess") == "chess/card/4-add-promotion"

    # Cards are found by number or by ID, and a miss names the board
    assert find_card_by_number(board=board, number=2) == cards[1]
    assert find_card(board=board, card_id="c-3") == cards[2]
    with pytest.raises(ValueError):
        find_card_by_number(board=board, number=99)
    with pytest.raises(ValueError):
        find_card(board=board, card_id="c-99")

    # The open pull request is found among a card's pull requests
    pulls = (PullRef(number=7, state=PullState.CLOSED, url="u7"), PullRef(number=8, state=PullState.OPEN, url="u8"))
    assert get_open_pull(card=Card(card_id="c-7", title="Fix", pulls=pulls)) == pulls[1]
    assert get_open_pull(card=cards[0]) is None

    # The managed top line is set once, and replaced rather than stacked
    body = set_pull_links(body="Castle on both sides.", urls=["u8"])
    assert body == "**Pull request: u8**\n\nCastle on both sides."
    assert set_pull_links(body=body, urls=["u8", "u9"]) == "**Pull requests: u8 · u9**\n\nCastle on both sides."
    assert set_pull_links(body=body, urls=[]) == body
    assert get_top_line(body=body) == "**Pull request: u8**"
    assert set_top_line(body="", line="**Waiting on Grace: a decision**") == "**Waiting on Grace: a decision**"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
