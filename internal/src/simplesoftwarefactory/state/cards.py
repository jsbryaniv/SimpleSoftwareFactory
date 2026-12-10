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
    row = connection.execute("SELECT 1 FROM repeats WHERE card_item_id = ?",
                             (card_item_id,)).fetchone()
    return row is not None


# Record that a repeating card's next copy was made
def mark_repeated(connection: sqlite3.Connection, card_item_id: str,
                  next_item_id: str | None) -> None:
    """Remember a card's next copy (None when its series ended), so it is made only once."""
    connection.execute(
        "INSERT OR IGNORE INTO repeats (card_item_id, next_item_id, created_at) VALUES (?, ?, ?)",
        (card_item_id, next_item_id, get_now_text()),
    )
    connection.commit()
    return


# One pull request the platform opened in another repo for a card
@dataclass(frozen=True)
class CrossPull:
    """A recorded pull request in another repo: the card it is for, the repo, number and URL."""

    project      : str
    card_item_id : str
    repo         : str
    number       : int
    url          : str


# Record a pull request opened in another repo for a card
def add_cross_pull(connection: sqlite3.Connection, project: str, card_item_id: str, repo: str,
                   number: int, url: str) -> bool:
    """Store the link once per pull request. Return True if it was new. Writes to the
    database."""
    cursor = connection.execute(
        "INSERT OR IGNORE INTO cross_pulls (project, card_item_id, repo, number, url, opened_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (project, card_item_id, repo, number, url, get_now_text()),
    )
    connection.commit()
    return cursor.rowcount == 1


# List the pull requests opened in other repos
def list_cross_pulls(connection: sqlite3.Connection, project: str,
                     card_item_id: str | None = None) -> List[CrossPull]:
    """Return a project's recorded pull requests in other repos, oldest first, for one card or
    every card."""
    query = "SELECT * FROM cross_pulls WHERE project = ?"
    values: List[Any] = [project]
    if card_item_id is not None:
        query += " AND card_item_id = ?"
        values.append(card_item_id)
    rows = connection.execute(query + " ORDER BY id", values).fetchall()
    return [CrossPull(project=row["project"], card_item_id=row["card_item_id"], repo=row["repo"],
                      number=int(row["number"]), url=row["url"]) for row in rows]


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

    # Pull requests in other repos are recorded once each, and listed by card
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        site = "ada-lovelace/ada-lovelace.github.io"
        assert add_cross_pull(connection=connection, project="Chess", card_item_id="I_16",
                              repo=site, number=8, url="https://x/pull/8")
        assert not add_cross_pull(connection=connection, project="Chess", card_item_id="I_16",
                                  repo=site, number=8, url="https://x/pull/8")
        add_cross_pull(connection=connection, project="Chess", card_item_id="I_17", repo=site,
                       number=9, url="https://x/pull/9")
        assert [pull.number for pull in list_cross_pulls(connection=connection,
                                                         project="Chess")] == [8, 9]
        assert [pull.number for pull in list_cross_pulls(connection=connection, project="Chess",
                                                         card_item_id="I_16")] == [8]
        assert list_cross_pulls(connection=connection, project="Other") == []
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
