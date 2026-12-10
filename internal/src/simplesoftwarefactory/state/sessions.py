# Documentation
"""
Sessions

Each project's agent sessions. There is at most one live (not retired) session per project and agent. Session
references are plain text, so any agent fits. A worker's session belongs to the card it was started on;
managers' and the overseer's belong to no card.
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


# One agent session
@dataclass(frozen=True)
class SessionRecord:
    """
    One agent session of one project.

    --- Attributes ---
    session_id
        Row ID in the sessions table.
    project
        Project name.
    agent
        Agent the session belongs to.
    session_ref
        The agent's own reference for the session, used to resume it.
    created_at
        When the session was first recorded.
    """

    session_id  : int
    project     : str
    agent       : str
    session_ref : str
    created_at  : str
    card_item_id : str | None = None


# Find the live session for a project and agent
def get_live_session(
    connection: sqlite3.Connection,
    project: str,
    agent: str,
) -> SessionRecord | None:
    """
    Return the project's live session for this agent, or None if there is none.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    agent
        Agent name.
    --- Returns ---
        The live session, or None.
    """

    # Query newest live session
    row = connection.execute(
        "SELECT * FROM sessions WHERE project = ? AND agent = ? AND retired_at IS NULL "
        "ORDER BY id DESC LIMIT 1",
        (project, agent),
    ).fetchone()

    # Convert row
    if row is None:
        return None
    session = SessionRecord(
        session_id=row["id"],
        project=row["project"],
        agent=row["agent"],
        session_ref=row["session_ref"],
        created_at=row["created_at"],
        card_item_id=row["card_item_id"],
    )

    # Return output
    return session


# Record a new live session, retiring any older one
def save_session(
    connection: sqlite3.Connection,
    project: str,
    agent: str,
    session_ref: str,
    *,
    card_item_id: str | None = None,
) -> SessionRecord:
    """
    Record a new live session for a project, retiring the previous live one. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    agent
        Agent name.
    session_ref
        The agent's reference for the new session.
    card_item_id
        The card the session belongs to (a worker's), or None (a manager's or the overseer's).
    --- Returns ---
        The new live session.
    """

    # Retire previous live session
    session_old = get_live_session(connection=connection, project=project, agent=agent)
    if session_old is not None:
        retire_session(connection=connection, session_id=session_old.session_id, reason="replaced")

    # Insert new session
    created_at = get_now_text()
    cursor = connection.execute(
        "INSERT INTO sessions (project, agent, session_ref, created_at, card_item_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (project, agent, session_ref, created_at, card_item_id),
    )
    connection.commit()

    # Assemble record
    session = SessionRecord(
        session_id=int(cursor.lastrowid or 0),
        project=project,
        agent=agent,
        session_ref=session_ref,
        created_at=created_at,
        card_item_id=card_item_id,
    )

    # Return output
    return session


# Retire a session so it is never resumed again
def retire_session(connection: sqlite3.Connection, session_id: int, reason: str) -> None:
    """
    Mark a session as retired. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    session_id
        Row ID of the session.
    reason
        Why it was retired, for the record.
    """

    # Update row
    connection.execute(
        "UPDATE sessions SET retired_at = ?, retire_reason = ? WHERE id = ?",
        (get_now_text(), reason, session_id),
    )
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
    from simplesoftwarefactory.state.store import open_state

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")

        # A new project has no live session
        project = "Animal Facts"
        agent   = "claude_code"
        assert get_live_session(connection=connection, project=project, agent=agent) is None

        # Saving a session makes it live; saving another retires the first
        save_session(connection=connection, project=project, agent=agent, session_ref="s-1")
        save_session(connection=connection, project=project, agent=agent, session_ref="s-2")
        session = get_live_session(connection=connection, project=project, agent=agent)
        assert session is not None and session.session_ref == "s-2"
        assert session.card_item_id is None

        # A worker's session remembers its card
        save_session(connection=connection, project=project, agent="claude_code:Mason",
                     session_ref="s-9", card_item_id="I_7")
        session_card = get_live_session(connection=connection, project=project,
                                        agent="claude_code:Mason")
        assert session_card is not None and session_card.card_item_id == "I_7"

        # Retiring the live session leaves none
        retire_session(connection=connection, session_id=session.session_id, reason="cannot resume")
        assert get_live_session(connection=connection, project=project, agent=agent) is None
        connection.close()

    # A sessions table made before sessions had cards: its sessions belong to no card
    with tempfile.TemporaryDirectory() as folder:
        old_sessions = Path(folder) / "sessions.db"
        old = sqlite3.connect(old_sessions)
        old.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, project TEXT NOT NULL, "
                    "agent TEXT NOT NULL, session_ref TEXT NOT NULL, created_at TEXT NOT NULL, "
                    "retired_at TEXT, retire_reason TEXT)")
        old.execute("INSERT INTO sessions (project, agent, session_ref, created_at) "
                    "VALUES ('P', 'qwen_code:Tinker', 'f9c9a6cb', 'x')")
        old.commit()
        old.close()
        connection = open_state(db_path=old_sessions)
        kept = get_live_session(connection=connection, project="P", agent="qwen_code:Tinker")
        assert kept is not None and kept.session_ref == "f9c9a6cb" and kept.card_item_id is None
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
