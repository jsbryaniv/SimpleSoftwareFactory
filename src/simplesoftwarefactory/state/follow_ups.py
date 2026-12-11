# Documentation
"""
Follow-ups

Out-of-scope work suggested by worker runs. A suggestion is pending until the project's manager has seen it; only
the manager (or the owner) files cards.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.outcome import FollowUp

# Regular imports
import sqlite3
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.state.store import get_now_text


# Record follow-ups reported by a run
def add_follow_ups(
    connection: sqlite3.Connection,
    run_id: int,
    project: str,
    follow_ups: List[FollowUp],
) -> None:
    """
    Store a run's follow-ups until the dispatcher files them. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    run_id
        The run that reported them.
    project
        Project name.
    follow_ups
        The follow-ups.
    """

    # Insert rows
    for follow_up in follow_ups:
        connection.execute(
            "INSERT INTO follow_ups (run_id, project, title, why) VALUES (?, ?, ?, ?)",
            (run_id, project, follow_up.title, follow_up.why),
        )
    connection.commit()

    # Done
    return


# List follow-ups already reported for a card
def list_follow_up_titles_for_card(
    connection: sqlite3.Connection,
    project: str,
    card_item_id: str,
) -> List[str]:
    """
    Return the titles of follow-ups already reported on a card, oldest first.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    card_item_id
        Board item ID of the card.
    --- Returns ---
        Follow-up titles.
    """

    # Query follow-ups joined to their runs
    rows = connection.execute(
        "SELECT f.title FROM follow_ups f JOIN runs r ON f.run_id = r.id "
        "WHERE f.project = ? AND r.card_item_id = ? ORDER BY f.id",
        (project, card_item_id),
    ).fetchall()

    # Return output
    titles = [str(row["title"]) for row in rows]
    return titles


# A follow-up waiting to be filed on the board
@dataclass(frozen=True)
class PendingFollowUp:
    """
    A worker's follow-up suggestion the manager has not seen yet.

    --- Attributes ---
    follow_up_id
        Row ID in the follow_ups table.
    title
        Short title.
    why
        Why it is worth doing later.
    card_title
        Title of the card whose run reported it.
    """

    follow_up_id : int
    title        : str
    why          : str
    card_title   : str


# List the follow-ups one run suggested
def list_follow_up_titles_for_run(connection: sqlite3.Connection, run_id: int) -> List[str]:
    """Return the titles of the follow-ups a run suggested, in order."""
    rows = connection.execute(
        "SELECT title FROM follow_ups WHERE run_id = ? ORDER BY id", (run_id,),
    ).fetchall()
    return [row["title"] for row in rows]


# List a project's follow-ups not yet filed
def list_pending_follow_ups(connection: sqlite3.Connection, project: str) -> List[PendingFollowUp]:
    """
    Return a project's follow-ups that have not been filed as Backlog cards, oldest first.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    --- Returns ---
        The pending follow-ups.
    """

    # Query rows
    rows = connection.execute(
        "SELECT f.id, f.title, f.why, r.card_title "
        "FROM follow_ups f JOIN runs r ON f.run_id = r.id "
        "WHERE f.project = ? AND f.filed_at IS NULL ORDER BY f.id",
        (project,),
    ).fetchall()

    # Convert rows
    pending = [
        PendingFollowUp(
            follow_up_id=row["id"],
            title=row["title"],
            why=row["why"],
            card_title=row["card_title"],
        )
        for row in rows
    ]

    # Return output
    return pending


# Mark a follow-up as filed (or deliberately skipped as a duplicate)
def mark_follow_up_filed(connection: sqlite3.Connection, follow_up_id: int) -> None:
    """
    Record that a follow-up has been handled. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    follow_up_id
        Row ID of the follow-up.
    """

    # Update row
    connection.execute("UPDATE follow_ups SET filed_at = ? WHERE id = ?", (get_now_text(), follow_up_id))
    connection.commit()

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.outcome import FollowUp
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.runs import RunFinish, finish_run, start_run

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")

        project = "Animal Facts"

        # A run is logged from start to finish, with its follow-ups
        run_id = start_run(
            connection=connection,
            project="Animal Facts",
            agent="claude_code",
            card_item_id="I_1",
            card_title="December 1, 2026",
        )
        finish = RunFinish(
            session_ref="s-3",
            outcome="progress",
            summary="Chose the animal.",
            question=None,
            error=None,
            input_tokens=1200,
            output_tokens=300,
            cost_usd=0.02,
            model="claude-haiku-5-5",
        )
        finish_run(connection=connection, run_id=run_id, finish=finish)
        add_follow_ups(
            connection=connection,
            run_id=run_id,
            project="Animal Facts",
            follow_ups=[FollowUp(title="Add images", why="Out of scope for text entries.")],
        )
        assert connection.execute("SELECT COUNT(*) FROM follow_ups").fetchone()[0] == 1

        # The card's follow-ups are known, and pending until filed
        titles = list_follow_up_titles_for_card(
            connection=connection,
            project=project,
            card_item_id="I_1",
        )
        assert titles == ["Add images"]
        pending = list_pending_follow_ups(connection=connection, project=project)
        assert len(pending) == 1 and pending[0].card_title == "December 1, 2026"
        mark_follow_up_filed(connection=connection, follow_up_id=pending[0].follow_up_id)
        assert list_pending_follow_ups(connection=connection, project=project) == []
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
