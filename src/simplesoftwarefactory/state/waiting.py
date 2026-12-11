# Documentation
"""
Waiting Line

The line for run slots: who is waiting for one, since when, and whether their card is due soon.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import sqlite3
from datetime import UTC, datetime, timedelta


# Record that a project wants a run slot
def mark_waiting(connection: sqlite3.Connection, project: str, now: datetime, *,
                 due: datetime | None = None) -> None:
    """
    Record that a project has work and wants a run slot, keeping its first time in line. due is
    the deadline of the card it waits to run, when it is due soon (else None); it is updated on
    every call.
    """
    now_text = now.astimezone(UTC).isoformat(timespec="seconds")
    due_text = due.astimezone(UTC).isoformat(timespec="seconds") if due is not None else None
    connection.execute(
        "INSERT INTO waiting (project, since, seen, due) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(project) DO UPDATE SET seen = excluded.seen, due = excluded.due",
        (project, now_text, now_text, due_text),
    )
    connection.commit()
    return


# Take a project out of line
def clear_waiting(connection: sqlite3.Connection, project: str) -> None:
    """Remove a project from the line for run slots (it got one, or has no work)."""
    connection.execute("DELETE FROM waiting WHERE project = ?", (project,))
    connection.commit()
    return


# Put the line for run slots in order
def order_waiting(
    entries: List[tuple[str, datetime, datetime | None]],
    now: datetime | None = None,
    routine_max_wait: timedelta | None = None,
) -> List[str]:
    """
    Return the projects in line, first to go first. Two tiers:
    1. Cards due soon, and routine work that has waited routine_max_wait or more (so it never
       starves), by their due time (for routine work, when it reached that wait), then time in
       line, then name.
    2. Everything else, longest waiting first, then name.
    Without deadlines or long waits, that is longest waiting first, as it always was.

    --- Arguments ---
    entries
        Each project in line: its name, when it joined, and its card's deadline if due soon.
    now
        The time, for routine_max_wait; None leaves routine work in the second tier.
    routine_max_wait
        How long routine work waits before it joins the first tier.
    --- Returns ---
        The projects' names in order.
    """
    def key(entry: tuple[str, datetime, datetime | None]) -> tuple[int, datetime, datetime, str]:
        name, since, due = entry
        if due is not None:
            return (0, due, since, name)
        if now is not None and routine_max_wait is not None and now - since >= routine_max_wait:
            return (0, since + routine_max_wait, since, name)
        return (1, since, since, name)
    return [entry[0] for entry in sorted(entries, key=key)]


# List the projects ahead of one in line
def list_waiting_ahead(
    connection: sqlite3.Connection,
    project: str,
    seen_since: datetime,
    *,
    now: datetime | None = None,
    routine_max_wait: timedelta | None = None,
) -> List[str]:
    """
    Return the projects ahead of this one for a run slot (order_waiting: due-soon cards first,
    then longest waiting), ignoring any that stopped checking in (a worker that crashed must not
    hold the line).

    --- Arguments ---
    connection
        Open state database.
    project
        The project asking; it must already be in line (mark_waiting).
    seen_since
        Projects not seen in line since this time are ignored.
    now
        The time, for routine_max_wait.
    routine_max_wait
        How long routine work waits before it goes ahead like a due card.
    --- Returns ---
        Names of the projects ahead, first to go first.
    """

    # This project and the others still checking in
    rows = connection.execute(
        "SELECT project, since, due FROM waiting WHERE project = ? OR seen >= ?",
        (project, seen_since.astimezone(UTC).isoformat(timespec="seconds")),
    ).fetchall()
    entries = [(str(row["project"]), datetime.fromisoformat(row["since"]),
                datetime.fromisoformat(row["due"]) if row["due"] else None) for row in rows]
    order = order_waiting(entries=entries, now=now, routine_max_wait=routine_max_wait)

    # Return output
    if project not in order:
        return order
    ahead = order[:order.index(project)]
    return ahead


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

        # The line for run slots: longest waiting first, stale places ignored
        start = datetime(2026, 11, 24, 15, 0, tzinfo=UTC)
        mark_waiting(connection=connection, project="A", now=start)
        mark_waiting(connection=connection, project="B", now=start + timedelta(minutes=15))
        mark_waiting(connection=connection, project="A", now=start + timedelta(minutes=15))
        assert list_waiting_ahead(connection=connection, project="B", seen_since=start) == ["A"]
        assert list_waiting_ahead(connection=connection, project="A", seen_since=start) == []
        late = start + timedelta(hours=2)
        assert list_waiting_ahead(connection=connection, project="B", seen_since=late) == []
        clear_waiting(connection=connection, project="A")
        assert list_waiting_ahead(connection=connection, project="B", seen_since=start) == []

        # A card due soon goes first, even ahead of a project that waited longer
        clear_waiting(connection=connection, project="B")
        mark_waiting(connection=connection, project="Routine", now=start)
        due = start + timedelta(days=1)
        mark_waiting(connection=connection, project="Deadline", now=start + timedelta(hours=1),
                     due=due)
        later = start + timedelta(hours=1)
        assert list_waiting_ahead(connection=connection, project="Routine", seen_since=start,
                                  now=later, routine_max_wait=timedelta(hours=12)) == ["Deadline"]
        assert list_waiting_ahead(connection=connection, project="Deadline", seen_since=start,
                                  now=later, routine_max_wait=timedelta(hours=12)) == []

        # The order itself: without deadlines, longest waiting first, as before
        t0 = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)
        wait = timedelta(hours=12)
        plain: List[tuple[str, datetime, datetime | None]] = [
            ("C", t0 + timedelta(hours=2), None), ("A", t0, None),
            ("B", t0 + timedelta(hours=1), None)]
        assert order_waiting(entries=plain) == ["A", "B", "C"]
        assert order_waiting(entries=plain, now=t0 + timedelta(hours=13),
                             routine_max_wait=wait) == ["A", "B", "C"]

        # Due soon goes first, earliest due first; the overdue one before both
        dated: List[tuple[str, datetime, datetime | None]] = plain + [
            ("Late", t0 + timedelta(hours=3), t0 + timedelta(hours=30)),
            ("Sooner", t0 + timedelta(hours=3), t0 + timedelta(hours=20)),
            ("Overdue", t0 + timedelta(hours=3), t0 - timedelta(hours=1))]
        assert order_waiting(entries=dated, now=t0 + timedelta(hours=4),
                             routine_max_wait=wait) == ["Overdue", "Sooner", "Late",
                                                        "A", "B", "C"]

        # Routine work never starves: after 12 hours it competes like a card due then
        now_late = t0 + timedelta(hours=13, minutes=30)  # A and B past 12 h, C not yet
        assert order_waiting(entries=dated, now=now_late, routine_max_wait=wait) == [
            "Overdue", "A", "B", "Sooner", "Late", "C"]

        # Once its card is no longer due soon, longest waiting first again
        mark_waiting(connection=connection, project="Deadline", now=later)
        assert list_waiting_ahead(connection=connection, project="Deadline", seen_since=start,
                                  now=later, routine_max_wait=timedelta(hours=12)) == ["Routine"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
