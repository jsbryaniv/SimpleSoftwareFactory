# Documentation
"""
Holds

What stops work from starting: an account on a usage limit, card work paused by the owner, and a model server that is
down.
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


# The pause that covers every project (pauses.scope); any other scope is one project's name
PAUSE_ALL = "*"


# One backend's usage limit
@dataclass(frozen=True)
class UsageLimit:
    """
    An agent backend that hit its usage limit, as stored in the usage_limits table.

    --- Attributes ---
    agent
        The backend, such as claude_code.
    until
        When it resets: no run starts on it before then.
    since
        When the limit was first hit.
    error
        The error that reported it.
    waiting
        True if any run was held back by it.
    """

    agent   : str
    until   : datetime
    since   : datetime
    error   : str | None
    waiting : bool


# Read a backend's usage limit
def get_usage_limit(connection: sqlite3.Connection, agent: str) -> UsageLimit | None:
    """Return the backend's stored usage limit (current or ended), or None."""
    row = connection.execute("SELECT * FROM usage_limits WHERE agent = ?", (agent,)).fetchone()
    if row is None:
        return None
    return UsageLimit(agent=row["agent"], until=datetime.fromisoformat(row["until"]),
                      since=datetime.fromisoformat(row["since"]), error=row["error"],
                      waiting=bool(row["waiting"]))


# Record that a backend hit its usage limit
def save_usage_limit(connection: sqlite3.Connection, agent: str, until: datetime,
                     error: str | None) -> bool:
    """
    Store until when a backend is limited. A backend already limited keeps its start time and
    waiting flag, with the new reset time. Writes to the database.

    --- Returns ---
        True if this is a new limit (none was stored), False if it updated one.
    """
    until_text = until.astimezone(UTC).isoformat(timespec="seconds")
    cursor = connection.execute(
        "UPDATE usage_limits SET until = ?, error = ? WHERE agent = ?",
        (until_text, error, agent),
    )
    new = cursor.rowcount == 0
    if new:
        connection.execute(
            "INSERT INTO usage_limits (agent, until, since, error) VALUES (?, ?, ?, ?)",
            (agent, until_text, get_now_text(), error),
        )
    connection.commit()
    return new


# Note that a run waited for a backend's limit
def mark_usage_limit_waiting(connection: sqlite3.Connection, agent: str) -> None:
    """Record that a run was held back by the backend's limit. Writes to the database."""
    connection.execute("UPDATE usage_limits SET waiting = 1 WHERE agent = ?", (agent,))
    connection.commit()


# Forget a backend's usage limit
def clear_usage_limit(connection: sqlite3.Connection, agent: str) -> UsageLimit | None:
    """Remove the backend's limit (a run on it got through). Return what was stored, or None.
    Writes to the database."""
    limit = get_usage_limit(connection=connection, agent=agent)
    if limit is not None:
        connection.execute("DELETE FROM usage_limits WHERE agent = ?", (agent,))
        connection.commit()
    return limit


# Pause card work, for every project or one
def set_pause(connection: sqlite3.Connection, scope: str, reason: str | None = None) -> bool:
    """Pause card work for one project (its name) or every project (PAUSE_ALL). Return True if
    it wasn't paused already. Writes to the database."""
    cursor = connection.execute(
        "INSERT OR IGNORE INTO pauses (scope, since, reason) VALUES (?, ?, ?)",
        (scope, get_now_text(), reason))
    connection.commit()
    return cursor.rowcount == 1


# Resume card work
def clear_pause(connection: sqlite3.Connection, scope: str) -> bool:
    """Lift a pause (a project's name, or PAUSE_ALL). Return True if it was paused. Writes to
    the database."""
    cursor = connection.execute("DELETE FROM pauses WHERE scope = ?", (scope,))
    connection.commit()
    return cursor.rowcount == 1


# List the pauses
def list_pauses(connection: sqlite3.Connection) -> List[sqlite3.Row]:
    """Return every pause (scope, since, reason), oldest first."""
    return connection.execute("SELECT * FROM pauses ORDER BY since, scope").fetchall()


# Check whether a project's card work is paused
def is_paused(connection: sqlite3.Connection, project: str) -> bool:
    """Return True if card work is paused for this project, by itself or with every project."""
    row = connection.execute("SELECT 1 FROM pauses WHERE scope IN (?, ?)",
                             (project, PAUSE_ALL)).fetchone()
    return row is not None


# Read a model server's outage
def get_outage(connection: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """Return the stored outage of a model server (name, since, error, alerted), or None."""
    return connection.execute("SELECT * FROM outages WHERE name = ?", (name,)).fetchone()


# Record that a model server is down
def save_outage(connection: sqlite3.Connection, name: str, error: str | None,
                now: datetime | None = None) -> None:
    """Store that a model server is down (since now, by default the current time), keeping when
    it first went down. Writes to the database."""
    since = now.astimezone(UTC).isoformat(timespec="seconds") if now is not None else get_now_text()
    connection.execute(
        "INSERT INTO outages (name, since, error) VALUES (?, ?, ?) "
        "ON CONFLICT (name) DO UPDATE SET error = excluded.error", (name, since, error))
    connection.commit()


# Note that the owner was told about an outage
def mark_outage_alerted(connection: sqlite3.Connection, name: str) -> None:
    """Record that the outage was reported. Writes to the database."""
    connection.execute("UPDATE outages SET alerted = 1 WHERE name = ?", (name,))
    connection.commit()


# Forget an outage
def clear_outage(connection: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """Remove a model server's outage (it answers again). Return what was stored, or None.
    Writes to the database."""
    row = get_outage(connection=connection, name=name)
    if row is not None:
        connection.execute("DELETE FROM outages WHERE name = ?", (name,))
        connection.commit()
    return row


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

    # Pauses: every project, or one; lifted one at a time
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        assert not is_paused(connection=connection, project="Animal Facts")
        assert set_pause(connection=connection, scope="Animal Facts", reason="pruning")
        assert not set_pause(connection=connection, scope="Animal Facts")
        assert is_paused(connection=connection, project="Animal Facts")
        assert not is_paused(connection=connection, project="Recipe Box")
        assert set_pause(connection=connection, scope=PAUSE_ALL)
        assert is_paused(connection=connection, project="Recipe Box")
        assert {row["scope"] for row in list_pauses(connection=connection)} == {
            "Animal Facts", PAUSE_ALL}
        assert clear_pause(connection=connection, scope=PAUSE_ALL)
        assert not clear_pause(connection=connection, scope=PAUSE_ALL)
        assert not is_paused(connection=connection, project="Recipe Box")

        # Outages: the first time down is kept; cleared when the server answers again
        save_outage(connection=connection, name="gpu-box", error="refused")
        first = get_outage(connection=connection, name="gpu-box")
        save_outage(connection=connection, name="gpu-box", error="still refused")
        row = get_outage(connection=connection, name="gpu-box")
        assert row is not None and first is not None and row["since"] == first["since"]
        assert row["error"] == "still refused" and not row["alerted"]
        mark_outage_alerted(connection=connection, name="gpu-box")
        cleared = clear_outage(connection=connection, name="gpu-box")
        assert cleared is not None and cleared["alerted"]
        assert get_outage(connection=connection, name="gpu-box") is None
        connection.close()

    # Usage limits: one per backend, updated in place, cleared when a run gets through
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        reset = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)
        assert get_usage_limit(connection=connection, agent="claude_code") is None
        assert save_usage_limit(connection=connection, agent="claude_code", until=reset,
                                error="limit")
        mark_usage_limit_waiting(connection=connection, agent="claude_code")
        later = reset + timedelta(hours=1)
        assert not save_usage_limit(connection=connection, agent="claude_code", until=later,
                                    error="again")
        limit = get_usage_limit(connection=connection, agent="claude_code")
        assert limit is not None and limit.until == later and limit.waiting
        assert limit.error == "again"
        assert get_usage_limit(connection=connection, agent="qwen_code") is None
        cleared = clear_usage_limit(connection=connection, agent="claude_code")
        assert cleared is not None and cleared.waiting
        assert clear_usage_limit(connection=connection, agent="claude_code") is None
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
