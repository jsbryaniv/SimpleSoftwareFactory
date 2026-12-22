# Documentation
"""
Card Records

What the platform remembers about cards beyond the board: a repeating card's next copy, and the pull requests it
opened for a card in other repos.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import sqlite3
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.state.store import get_now_text


# Check whether a repeating card's next copy was already made
def has_repeated(connection: sqlite3.Connection, card_item_id: str) -> bool:
    """Return True if the card's next copy was made (or the card was found not to repeat)."""
    row = connection.execute("SELECT 1 FROM repeats WHERE card_item_id = ?", (card_item_id,)).fetchone()
    return row is not None


# Record that a repeating card's next copy was made
def mark_repeated(connection: sqlite3.Connection, card_item_id: str, next_item_id: str | None) -> None:
    """Remember a card's next copy (None when its series ended), so it is made only once."""
    connection.execute(
        "INSERT OR IGNORE INTO repeats (card_item_id, next_item_id, created_at) VALUES (?, ?, ?)",
        (card_item_id, next_item_id, get_now_text()),
    )
    connection.commit()
    return


# A manager's own card whose run ended, and where that run leaves it
@dataclass(frozen=True)
class ManagerRun:
    """
    The end of a manager run on one of its own cards: the card, the run, and the status the card must be moved to.
    Until the move lands the card is not run again, so a move the board refuses is retried, never the run.

    --- Attributes ---
    card_item_id
        The card (one copy of a repeating card, which is a card of its own).
    project
        The project.
    run_id
        The run that ended.
    status
        The status the card goes to: Done, Review or Blocked.
    """

    card_item_id : str
    project      : str
    run_id       : int
    status       : str


# Record that a manager's run on its own card ended, before the card is moved
def record_manager_run(
        connection: sqlite3.Connection,
        project: str,
        card_item_id: str,
        run_id: int,
        status: str,
    ) -> None:
    """Remember where a manager's run on a card left it. Writes to the database."""
    connection.execute(
        "INSERT OR REPLACE INTO manager_runs (card_item_id, project, run_id, status, moved, created_at) "
        "VALUES (?, ?, ?, ?, 0, ?)",
        (card_item_id, project, run_id, status, get_now_text()),
    )
    connection.commit()
    return


# Read a manager's run on a card whose move has not landed yet
def get_unmoved_manager_run(connection: sqlite3.Connection, card_item_id: str) -> ManagerRun | None:
    """Return the run that ended on this card without its move landing yet, or None."""
    row = connection.execute(
        "SELECT card_item_id, project, run_id, status FROM manager_runs WHERE card_item_id = ? AND moved = 0",
        (card_item_id,),
    ).fetchone()
    if row is None:
        return None
    return ManagerRun(card_item_id=row[0], project=row[1], run_id=row[2], status=row[3])


# Record that a manager's card reached the status its run left it in
def mark_manager_run_moved(connection: sqlite3.Connection, card_item_id: str) -> None:
    """Note that a manager's card was moved to where its run left it. Writes to the database."""
    connection.execute("UPDATE manager_runs SET moved = 1 WHERE card_item_id = ?", (card_item_id,))
    connection.commit()
    return


# One pull request recorded against a card
@dataclass(frozen=True)
class CardPull:
    """
    A pull request the platform opened for a card, in the project's own repo or another: the card it is for, the
    repo, number and URL. The table is still named `cross_pulls`, from when only other repos' were recorded.
    """

    project      : str
    card_item_id : str
    repo         : str
    number       : int
    url          : str


# Record a pull request opened for a card
def add_card_pull(
        connection: sqlite3.Connection,
        project: str,
        card_item_id: str,
        repo: str,
        number: int,
        url: str,
    ) -> bool:
    """Store the link once per pull request. Return True if it was new. Writes to the
    database."""
    cursor = connection.execute(
        "INSERT OR IGNORE INTO cross_pulls (project, card_item_id, repo, number, url, opened_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (project, card_item_id, repo, number, url, get_now_text()),
    )
    connection.commit()
    return cursor.rowcount == 1


# List the pull requests recorded against cards
def list_card_pulls(connection: sqlite3.Connection, project: str, card_item_id: str | None = None) -> List[CardPull]:
    """Return a project's recorded pull requests, oldest first, for one card or every card."""
    query = "SELECT * FROM cross_pulls WHERE project = ?"
    values: List[Any] = [project]
    if card_item_id is not None:
        query += " AND card_item_id = ?"
        values.append(card_item_id)
    rows = connection.execute(query + " ORDER BY id", values).fetchall()
    return [CardPull(
        project=row["project"],
        card_item_id=row["card_item_id"],
        repo=row["repo"],
        number=int(row["number"]),
        url=row["url"],
    ) for row in rows]


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.state.store import open_state

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")

        # A repeating card's next copy is remembered, so it is made once
        assert not has_repeated(connection=connection, card_item_id="I_1")
        mark_repeated(connection=connection, card_item_id="I_1", next_item_id="I_2")
        mark_repeated(connection=connection, card_item_id="I_1", next_item_id="I_3")
        assert has_repeated(connection=connection, card_item_id="I_1")
        connection.close()

    # Pull requests are recorded once each, and listed by card
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        site = "ada-lovelace/ada-lovelace.github.io"
        assert add_card_pull(
            connection=connection,
            project="Chess",
            card_item_id="I_16",
            repo=site,
            number=8,
            url="https://x/pull/8",
        )
        assert not add_card_pull(
            connection=connection,
            project="Chess",
            card_item_id="I_16",
            repo=site,
            number=8,
            url="https://x/pull/8",
        )
        add_card_pull(
            connection=connection,
            project="Chess",
            card_item_id="I_17",
            repo=site,
            number=9,
            url="https://x/pull/9",
        )
        assert [pull.number for pull in list_card_pulls(connection=connection, project="Chess")] == [8, 9]
        assert [pull.number for pull in list_card_pulls(
            connection=connection,
            project="Chess",
            card_item_id="I_16",
        )] == [8]
        assert list_card_pulls(connection=connection, project="Other") == []
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
