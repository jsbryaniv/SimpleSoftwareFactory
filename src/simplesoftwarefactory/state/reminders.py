# Documentation
"""
Reminders

The top agents' reminders: the text, when it is next due, and optionally how often it repeats and until when. A
reminder is done once it fires for the last time, or is cancelled.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# Local imports
from simplesoftwarefactory.state.store import get_now_text


# One reminder for the overseer
@dataclass(frozen=True)
class Reminder:
    """
    A reminder the overseer set for herself, as stored in the reminders table.

    --- Attributes ---
    reminder_id
        Row ID: the reminder's number.
    text
        What she is reminded of.
    next_at
        When it is next due, or None once it is done.
    every
        How often it repeats (`6h`, `1d`, ...), or None for a one-off.
    until
        The last time it may fire, or None for no end.
    created_at
        When it was set.
    last_fired
        When it last fired.
    done_at
        When it fired for the last time, or None.
    cancelled_at
        When it was cancelled, or None.
    agent
        The top agent that set it, which is the one it fires to. None means the overseer.
    """

    reminder_id  : int
    text         : str
    next_at      : datetime | None
    every        : str | None
    until        : datetime | None
    created_at   : str
    last_fired   : str | None
    done_at      : str | None
    cancelled_at : str | None
    agent        : str | None = None


# Turn a reminders row into a Reminder
def _reminder_from_row(row: sqlite3.Row) -> Reminder:
    """Return the Reminder a reminders row holds."""
    def read(text: str | None) -> datetime | None:
        return datetime.fromisoformat(text) if text else None
    return Reminder(reminder_id=row["id"], text=row["text"], next_at=read(row["next_at"]),
                    every=row["every"], until=read(row["until"]), created_at=row["created_at"],
                    last_fired=row["last_fired"], done_at=row["done_at"],
                    cancelled_at=row["cancelled_at"], agent=row["agent"])


# Store a reminder for the overseer
def add_reminder(connection: sqlite3.Connection, text: str, at: datetime, *,
                 every: str | None = None, until: datetime | None = None,
                 agent: str | None = None) -> int:
    """Store a reminder due at a time, repeating every interval until a time if given, for the
    top agent that set it (None for the overseer). Return its number. Writes to the database."""
    def write(moment: datetime | None) -> str | None:
        return moment.astimezone(UTC).isoformat(timespec="seconds") if moment else None
    cursor = connection.execute(
        "INSERT INTO reminders (text, next_at, every, until, created_at, agent) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (text, write(at), every, write(until), get_now_text(), agent),
    )
    connection.commit()
    return int(cursor.lastrowid or 0)


# Read one reminder
def get_reminder(connection: sqlite3.Connection, reminder_id: int) -> Reminder | None:
    """Return the reminder with this number, or None."""
    row = connection.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
    return _reminder_from_row(row) if row is not None else None


# List reminders
def list_reminders(connection: sqlite3.Connection, *, include_done: bool = False,
                   ) -> List[Reminder]:
    """Return the reminders still to fire, soonest first; with include_done, every reminder,
    newest first."""
    if include_done:
        rows = connection.execute("SELECT * FROM reminders ORDER BY id DESC").fetchall()
    else:
        rows = connection.execute(
            "SELECT * FROM reminders WHERE done_at IS NULL AND cancelled_at IS NULL "
            "ORDER BY next_at, id").fetchall()
    return [_reminder_from_row(row) for row in rows]


# List the reminders due now
def list_due_reminders(connection: sqlite3.Connection, now: datetime) -> List[Reminder]:
    """Return the reminders still to fire whose time has come, oldest due first."""
    rows = connection.execute(
        "SELECT * FROM reminders WHERE done_at IS NULL AND cancelled_at IS NULL "
        "AND next_at IS NOT NULL AND next_at <= ? ORDER BY next_at, id",
        (now.astimezone(UTC).isoformat(timespec="seconds"),),
    ).fetchall()
    return [_reminder_from_row(row) for row in rows]


# Record that a reminder fired
def mark_reminder_fired(connection: sqlite3.Connection, reminder_id: int,
                        next_at: datetime | None) -> None:
    """Record a firing, and when it is next due; None means it is done. Writes to the
    database."""
    now = get_now_text()
    if next_at is None:
        connection.execute("UPDATE reminders SET last_fired = ?, next_at = NULL, done_at = ? "
                           "WHERE id = ?", (now, now, reminder_id))
    else:
        connection.execute("UPDATE reminders SET last_fired = ?, next_at = ? WHERE id = ?",
                           (now, next_at.astimezone(UTC).isoformat(timespec="seconds"),
                            reminder_id))
    connection.commit()


# Cancel a reminder
def cancel_reminder(connection: sqlite3.Connection, reminder_id: int) -> bool:
    """Cancel a reminder still to fire. Return True if it was cancelled. Writes to the
    database."""
    cursor = connection.execute(
        "UPDATE reminders SET cancelled_at = ? WHERE id = ? AND done_at IS NULL "
        "AND cancelled_at IS NULL", (get_now_text(), reminder_id))
    connection.commit()
    return cursor.rowcount == 1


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

    # Reminders: stored, listed soonest first, due when their time comes, done or cancelled
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        at = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
        first = add_reminder(connection=connection, text="Check Recipe Box", at=at,
                             every="6h", until=at + timedelta(days=2))
        second = add_reminder(connection=connection, text="Merge the site PR",
                              at=at - timedelta(hours=1))
        assert [r.reminder_id for r in list_reminders(connection=connection)] == [second, first]
        reminder = get_reminder(connection=connection, reminder_id=first)
        assert reminder is not None and reminder.every == "6h" and reminder.next_at == at
        assert reminder.until == at + timedelta(days=2)
        assert list_due_reminders(connection=connection, now=at - timedelta(hours=2)) == []
        due = list_due_reminders(connection=connection, now=at)
        assert [r.reminder_id for r in due] == [second, first]
        mark_reminder_fired(connection=connection, reminder_id=second, next_at=None)
        mark_reminder_fired(connection=connection, reminder_id=first,
                            next_at=at + timedelta(hours=6))
        assert [r.reminder_id for r in list_due_reminders(connection=connection, now=at)] == []
        assert cancel_reminder(connection=connection, reminder_id=first)
        assert not cancel_reminder(connection=connection, reminder_id=first)
        assert not cancel_reminder(connection=connection, reminder_id=second)
        assert list_reminders(connection=connection) == []
        assert len(list_reminders(connection=connection, include_done=True)) == 2
        connection.close()

    # A reminder remembers which top agent set it
    with tempfile.TemporaryDirectory() as folder_asker:
        connection = open_state(db_path=Path(folder_asker) / "state.db")
        add_reminder(connection=connection, text="Call the bank",
                     at=datetime(2026, 12, 1, tzinfo=UTC), agent="Secretary")
        reminder_agents = [reminder.agent for reminder in list_reminders(connection=connection)]
        assert reminder_agents == ["Secretary"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
