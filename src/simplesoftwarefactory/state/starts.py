# Documentation
"""
Starts

Counts a worker's failed starts in a row: a start that fails the same way again and again (a checkout that cannot be
made or updated) is counted, so the manager can be told once it has gone on for a while.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from datetime import datetime

# Regular imports
import sqlite3


# Count one more failed start of a worker
def record_start_failure(connection: sqlite3.Connection, project: str, worker: str, error: str,
                         now: datetime) -> Tuple[int, str]:
    """
    Count a failed start of the worker with this error. The same error again adds one to the count; a different error,
    or the first failure, starts it again at one. Writes to the database.

    --- Returns ---
        The failures in a row, and when the run of them began (ISO text, to the second).
    """

    # Continue the count if the error is the same as last time
    row = connection.execute(
        "SELECT error, failures, since FROM start_failures WHERE project = ? AND worker = ?", (project, worker),
    ).fetchone()
    if row is not None and row["error"] == error:
        failures, since = int(row["failures"]) + 1, str(row["since"])
    else:
        failures, since = 1, now.isoformat(timespec="seconds")

    # Store it
    connection.execute(
        "INSERT OR REPLACE INTO start_failures (project, worker, error, failures, since) VALUES (?, ?, ?, ?, ?)",
        (project, worker, error, failures, since),
    )
    connection.commit()
    return failures, since


# Forget a worker's failed starts, after a start works
def clear_start_failures(connection: sqlite3.Connection, project: str, worker: str) -> None:
    """Remove the worker's count of failed starts, because a start got through. Writes to the database."""
    connection.execute("DELETE FROM start_failures WHERE project = ? AND worker = ?", (project, worker))
    connection.commit()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Checks the count runs on the same error, and starts again on a new one or a success."""

    # Import test tools
    import tempfile
    from datetime import UTC, datetime
    from pathlib import Path
    from simplesoftwarefactory.state.store import open_state

    # Count the same error, then a different one, then a success
    now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        first = record_start_failure(connection, "Animal Facts", "Ada", "no lock", now)
        assert first == (1, "2026-12-23T09:00:00+00:00")
        assert record_start_failure(connection, "Animal Facts", "Ada", "no lock", now)[0] == 2
        assert record_start_failure(connection, "Animal Facts", "Ada", "no lock", now)[0] == 3
        assert record_start_failure(connection, "Animal Facts", "Ada", "other", now)[0] == 1
        clear_start_failures(connection, "Animal Facts", "Ada")
        assert record_start_failure(connection, "Animal Facts", "Ada", "other", now)[0] == 1
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
