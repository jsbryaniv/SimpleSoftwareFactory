# Documentation
"""
Dispatch Repeats

Repeating cards. A card with a Repeat interval is a series: once a copy has been picked up, the next copy is made,
starting one interval later. The copy carries the same title, description, Done when, worker, labels and base branch.
A series stops when its Repeat is cleared or its Repeat until passes.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.datatypes.cards import Board

# Local imports
from simplesoftwarefactory.datatypes.cards import CardField, Status
from simplesoftwarefactory.board.core import add_card, set_card_field
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.cards import has_repeated, mark_repeated
from simplesoftwarefactory.posts import KIND_SCHEDULED
from simplesoftwarefactory.schedule import format_time, get_next_start


# ------------------------------------
# --- Constants
# ------------------------------------

# The statuses of a card nobody has picked up yet
STATUSES_NOT_STARTED = (Status.TODO, Status.BACKLOG, None)


# ------------------------------------
# --- Functions
# ------------------------------------

# Make the next copy of each repeating card that has been picked up
def schedule_repeats(
        connection: sqlite3.Connection,
        project_name: str,
        board: Board,
        *,
        now: datetime,
        timezone: str,
    ) -> List[str]:
    """
    For each of a project's repeating cards that has left To Do, make its next copy once, in To Do, starting one
    interval after this card's start. Writes to the board and the state store.

    --- Arguments ---
    connection
        Open state database, which remembers the cards already copied.
    project_name
        The project.
    board
        The project's board.
    now
        The current time.
    timezone
        The time zone card times are written in.
    --- Returns ---
        One line per copy made or series ended, for logs.
    """

    # Look at the repeating cards that have been picked up and not copied yet
    lines = []
    for card in board.cards:
        if card.repeat is None or card.number is None or card.status in STATUSES_NOT_STARTED:
            continue
        if has_repeated(connection=connection, card_item_id=card.card_id):
            continue

        # A series that has run out is remembered, so it is not looked at again
        next_start = get_next_start(
            start_text=card.start,
            repeat_text=card.repeat,
            until_text=card.repeat_until,
            now=now,
            timezone=timezone,
        )
        if next_start is None:
            mark_repeated(connection=connection, card_item_id=card.card_id, next_item_id=None)
            lines.append(f"{project_name}: {card.title!r} doesn't repeat again")
            continue

        # Make the copy, and remember it before setting its fields, so it is made once
        copy = add_card(
            board,
            title=card.title,
            body=card.body,
            status=Status.TODO,
            done_when=card.done_when,
            worker=card.worker,
            labels=card.labels,
        )
        mark_repeated(connection=connection, card_item_id=card.card_id, next_item_id=copy.card_id)

        # Give the copy its schedule
        start_text = format_time(moment=next_start, timezone=timezone)
        fields = {
            CardField.START        : start_text,
            CardField.REPEAT       : card.repeat,
            CardField.REPEAT_UNTIL : card.repeat_until,
            CardField.BASE_BRANCH  : card.base_branch,
        }
        for name, text in fields.items():
            if text:
                set_card_field(board, copy, name=name, text=text)

        # Say so
        number = copy.number if copy.number is not None else "?"
        add_alert(
            connection=connection,
            project=project_name,
            kind=KIND_SCHEDULED,
            text=f"Next {card.title!r} scheduled as #{number}, starting {start_text}.",
            card_item_id=copy.card_id,
        )
        lines.append(f"{project_name}: next {card.title!r} is #{number} at {start_text}")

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
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.board.core import load_board
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card

    # Build a board with a picked-up daily card, one still waiting, one whose series is over and a plain card
    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    store = MemoryBoard(cards=[
        Card(
            card_id="c1",
            title="Daily fact",
            body="Write one.",
            status=Status.IN_PROGRESS,
            number=1,
            start="2026-03-02 09:00",
            repeat="1d",
            done_when="A fact is posted.",
            worker="CodeMonkey",
            labels=("auto-merge",),
            base_branch="develop",
        ),
        Card(card_id="c2", title="Weekly tidy", status=Status.TODO, number=2, start="2026-03-02 09:00", repeat="1w"),
        Card(
            card_id="c3",
            title="Launch countdown",
            status=Status.DONE,
            number=3,
            start="2026-03-02 09:00",
            repeat="1d",
            repeat_until="2026-03-02",
        ),
        Card(card_id="c4", title="One-off", status=Status.DONE, number=4),
    ])
    source = BoardSource(engine="memory", options={OPTION_STORE: store})

    # The picked-up card gets its next copy; the ended series is noted; the others are left alone
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        lines = schedule_repeats(connection, "Animal Facts", load_board(source), now=now, timezone="UTC")
        assert len(lines) == 2 and "doesn't repeat again" in lines[1]
        assert len(store.cards) == 5
        copy = store.cards[-1]
        assert (copy.title, copy.body, copy.status) == ("Daily fact", "Write one.", Status.TODO)
        assert (copy.done_when, copy.worker, copy.labels) == ("A fact is posted.", "CodeMonkey", ("auto-merge",))
        assert (copy.start, copy.repeat, copy.base_branch) == ("2026-03-03T09:00:00+00:00", "1d", "develop")
        assert copy.repeat_until is None
        assert lines[0] == f"Animal Facts: next 'Daily fact' is #{copy.number} at 2026-03-03T09:00:00+00:00"
        assert [row["kind"] for row in list_unsent_alerts(connection=connection)] == [KIND_SCHEDULED]

        # Each card is copied once, however many passes run
        later = now + timedelta(days=3)
        assert schedule_repeats(connection, "Animal Facts", load_board(source), now=later, timezone="UTC") == []
        assert len(store.cards) == 5
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
