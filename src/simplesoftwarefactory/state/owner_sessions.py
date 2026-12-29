# Documentation
"""
Owner sessions

A worker's session can be handed to the owner, who works in it by hand (`simplesf open`), and handed back
(`simplesf hand-back`). While the owner has it, the dispatcher starts no run of that worker. On hand-back the owner's
commits and the fact of the session are left as a note, which the worker's next run is shown once.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import List, Tuple

# Regular imports
from dataclasses import dataclass
from datetime import UTC, datetime

# Local imports
from simplesoftwarefactory.state.store import get_now_text


# ------------------------------------
# --- Holds
# ------------------------------------

# A worker's session the owner has taken
@dataclass(frozen=True)
class OwnerHold:
    """
    A worker that the owner has taken to work in by hand.

    --- Attributes ---
    project
        Project name.
    worker
        The worker's name.
    since
        When the owner took it, as UTC ISO text.
    head
        The checkout's HEAD when the owner took it, so the commits the owner made can be counted.
    session_ref
        The live session when it was taken, or "" when there was none.
    """

    project     : str
    worker      : str
    since       : str
    head        : str
    session_ref : str


# Take a worker's session for the owner
def set_owner_hold(connection: sqlite3.Connection, project: str, worker: str, head: str,
                   session_ref: str | None) -> bool:
    """
    Mark a worker as held by the owner. Returns False, and changes nothing, if it is held already. Writes to the
    database.
    """
    cursor = connection.execute(
        "INSERT OR IGNORE INTO owner_sessions (project, worker, since, head, session_ref) VALUES (?, ?, ?, ?, ?)",
        (project, worker, get_now_text(), head, session_ref or ""),
    )
    connection.commit()
    return cursor.rowcount == 1


# Read a worker's hold
def get_owner_hold(connection: sqlite3.Connection, project: str, worker: str) -> OwnerHold | None:
    """Return the worker's hold, or None if the owner has not taken it."""
    row = connection.execute(
        "SELECT project, worker, since, head, session_ref FROM owner_sessions WHERE project = ? AND worker = ?",
        (project, worker),
    ).fetchone()
    if row is None:
        return None
    return OwnerHold(project=row["project"], worker=row["worker"], since=row["since"], head=row["head"],
                     session_ref=row["session_ref"])


# Whether the owner has a worker's session
def is_owner_held(connection: sqlite3.Connection, project: str, worker: str) -> bool:
    """Return True while the owner holds the worker's session."""
    return get_owner_hold(connection=connection, project=project, worker=worker) is not None


# List every hold, oldest first
def list_owner_holds(connection: sqlite3.Connection) -> List[OwnerHold]:
    """Return every worker the owner holds, oldest first."""
    rows = connection.execute(
        "SELECT project, worker, since, head, session_ref FROM owner_sessions ORDER BY since, project, worker",
    ).fetchall()
    return [OwnerHold(project=row["project"], worker=row["worker"], since=row["since"], head=row["head"],
                      session_ref=row["session_ref"]) for row in rows]


# Release a worker's hold
def clear_owner_hold(connection: sqlite3.Connection, project: str, worker: str) -> OwnerHold | None:
    """Release the worker's hold and return what was held, or None if there was none. Writes to the database."""
    hold = get_owner_hold(connection=connection, project=project, worker=worker)
    if hold is not None:
        connection.execute("DELETE FROM owner_sessions WHERE project = ? AND worker = ?", (project, worker))
        connection.commit()
    return hold


# How long a hold has been on, for the alert that goes past a day
def is_hold_stale(hold: OwnerHold, now: datetime) -> bool:
    """Return True if the hold was taken more than 24 hours before now. A hold is never released by this."""
    since = datetime.fromisoformat(hold.since)
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return (now - since).total_seconds() > 24 * 3600


# Describe the holds for a digest or status: a hold past a day says how to give it back
def format_owner_holds(holds: List[OwnerHold], *, now: datetime) -> List[str]:
    """Return one line per hold, with a note on any hold that has been out for more than a day."""
    lines = []
    for hold in holds:
        note = " (out for more than a day: hand it back with simplesf hand-back)" if is_hold_stale(hold, now) else ""
        lines.append(f"- {hold.project} {hold.worker}, since {hold.since}{note}")
    return lines


# ------------------------------------
# --- Notes for the next run
# ------------------------------------

# Leave a note for the worker's next run
def add_owner_note(connection: sqlite3.Connection, project: str, worker: str, text: str) -> int:
    """Store a note the worker's next run is shown once. Returns its ID. Writes to the database."""
    cursor = connection.execute(
        "INSERT INTO owner_notes (project, worker, text, created_at) VALUES (?, ?, ?, ?)",
        (project, worker, text, get_now_text()),
    )
    connection.commit()
    return int(cursor.lastrowid or 0)


# The notes a worker's next run has not been shown yet
def list_pending_owner_notes(connection: sqlite3.Connection, project: str, worker: str) -> List[Tuple[int, str]]:
    """Return (ID, text) for each note not yet shown, oldest first."""
    rows = connection.execute(
        "SELECT id, text FROM owner_notes WHERE project = ? AND worker = ? AND consumed_at IS NULL ORDER BY id",
        (project, worker),
    ).fetchall()
    return [(int(row["id"]), str(row["text"])) for row in rows]


# Mark notes shown, so a later run does not repeat them
def mark_owner_notes_shown(connection: sqlite3.Connection, note_ids: List[int]) -> None:
    """Record that the notes were shown to a run. Writes to the database."""
    if len(note_ids) == 0:
        return
    marks = ", ".join("?" for _ in note_ids)
    connection.execute(f"UPDATE owner_notes SET consumed_at = ? WHERE id IN ({marks})", (get_now_text(), *note_ids))
    connection.commit()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Holds are taken once, read, released and checked for staleness; notes are shown once."""

    # Import test tools
    import tempfile
    from datetime import timedelta
    from pathlib import Path
    from simplesoftwarefactory.state.store import open_state

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")

        # A hold is taken once; a second take changes nothing
        assert set_owner_hold(connection, "Garden", "Ada", "abc123", "sess-1")
        assert not set_owner_hold(connection, "Garden", "Ada", "zzz999", "sess-2")
        hold = get_owner_hold(connection, "Garden", "Ada")
        assert hold is not None and hold.head == "abc123" and hold.session_ref == "sess-1"
        assert is_owner_held(connection, "Garden", "Ada") and not is_owner_held(connection, "Garden", "Grace")
        assert [row.worker for row in list_owner_holds(connection)] == ["Ada"]

        # A hold from more than a day ago is stale, and one from an hour ago is not
        now = datetime.now(UTC)
        assert is_hold_stale(hold, now + timedelta(hours=25)) and not is_hold_stale(hold, now + timedelta(hours=1))

        # Releasing returns what was held, once
        assert clear_owner_hold(connection, "Garden", "Ada") == hold
        assert clear_owner_hold(connection, "Garden", "Ada") is None and not is_owner_held(connection, "Garden", "Ada")

        # Notes are shown once each, to their own worker only
        first = add_owner_note(connection, "Garden", "Ada", "The owner worked here.")
        add_owner_note(connection, "Garden", "Grace", "Not Ada's.")
        assert list_pending_owner_notes(connection, "Garden", "Ada") == [(first, "The owner worked here.")]
        mark_owner_notes_shown(connection, [first])
        assert list_pending_owner_notes(connection, "Garden", "Ada") == []
        assert len(list_pending_owner_notes(connection, "Garden", "Grace")) == 1
        connection.close()

        # The digest lines name each hold, and say so once it is past a day
        connection = open_state(db_path=Path(folder) / "state.db")
        set_owner_hold(connection, "Garden", "Ada", "abc123", None)
        digest = format_owner_holds(list_owner_holds(connection), now=now + timedelta(hours=25))
        assert len(digest) == 1 and "Garden Ada" in digest[0] and "more than a day" in digest[0]
        assert "more than a day" not in format_owner_holds(list_owner_holds(connection), now=now)[0]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
