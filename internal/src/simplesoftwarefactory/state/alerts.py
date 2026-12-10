# Documentation
"""
Alerts

Posts for the chat: pings (failed runs, blocked cards, questions for the owner, stalls), card moves, morning
summaries and replies, kept until the chat bridge sends them.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import sqlite3
from datetime import UTC, datetime, timedelta

# Local imports
from simplesoftwarefactory.state.store import get_now_text


# Record something the owner should hear about
def add_alert(
    connection: sqlite3.Connection,
    project: str,
    kind: str,
    text: str,
    *,
    card_item_id: str | None = None,
    speaker: str | None = None,
) -> None:
    """
    Store an alert for the Discord bridge to send. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    kind
        Alert kind, such as "failed", "blocked", "needs_owner", "done" or "stalled".
    text
        The message for the owner.
    card_item_id
        The card it is about, if any.
    speaker
        The team member's name to post it under; None uses the kind's usual speaker.
    """

    # Insert row
    connection.execute(
        "INSERT INTO alerts (project, kind, card_item_id, text, created_at, speaker) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (project, kind, card_item_id, text, get_now_text(), speaker),
    )
    connection.commit()

    # Done
    return


# Check whether an alert was already raised recently
def has_alert_since(
    connection: sqlite3.Connection,
    project: str,
    kind: str,
    card_item_id: str | None,
    since: datetime,
) -> bool:
    """
    Return True if an alert of this kind for this card was raised at or after a time.
    Used so repeated checks (like stalls) alert once, not every cycle.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    kind
        Alert kind.
    card_item_id
        The card, or None for project-wide alerts.
    since
        Time zone aware start of the window.
    --- Returns ---
        Whether such an alert exists.
    """

    # Count matching rows
    row = connection.execute(
        "SELECT COUNT(*) FROM alerts WHERE project = ? AND kind = ? AND card_item_id IS ? "
        "AND created_at >= ?",
        (project, kind, card_item_id, since.astimezone(UTC).isoformat(timespec="seconds")),
    ).fetchone()

    # Return output
    exists = int(row[0]) > 0
    return exists


# Check whether an alert mentioning some text was raised recently
def has_alert_mentioning_since(connection: sqlite3.Connection, project: str, kind: str,
                               text: str, since: datetime) -> bool:
    """Return True if an alert of this kind whose text contains `text` (such as a repo's name)
    was raised for the project at or after a time, for any card."""
    row = connection.execute(
        "SELECT COUNT(*) FROM alerts WHERE project = ? AND kind = ? AND instr(text, ?) > 0 "
        "AND created_at >= ?",
        (project, kind, text, since.astimezone(UTC).isoformat(timespec="seconds")),
    ).fetchone()
    return int(row[0]) > 0


# List recent alerts
def list_alerts(connection: sqlite3.Connection, *, limit: int = 20) -> List[sqlite3.Row]:
    """
    Return the most recent alerts across all projects, newest first.

    --- Arguments ---
    connection
        Open state database.
    limit
        Maximum number of alerts.
    --- Returns ---
        Alert rows with project, kind, card_item_id, text, created_at and sent_at.
    """

    # Query rows
    rows = connection.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    # Return output
    return rows


# List alerts the Discord bridge has not sent yet
def list_unsent_alerts(connection: sqlite3.Connection) -> List[sqlite3.Row]:
    """
    Return alerts not yet sent to Discord, oldest first.

    --- Arguments ---
    connection
        Open state database.
    --- Returns ---
        Alert rows with id, project, kind, card_item_id, text and created_at.
    """

    # Query rows
    rows = connection.execute("SELECT * FROM alerts WHERE sent_at IS NULL ORDER BY id").fetchall()

    # Return output
    return rows


# Mark an alert as sent
def mark_alert_sent(
    connection: sqlite3.Connection,
    alert_id: int,
    discord_message_id: str | None = None,
) -> None:
    """
    Record that an alert was sent to Discord. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    alert_id
        Row ID of the alert.
    discord_message_id
        The Discord message it became, so replies to it can be traced back to its card.
    """

    # Update row
    connection.execute(
        "UPDATE alerts SET sent_at = ?, discord_message_id = ? WHERE id = ?",
        (get_now_text(), discord_message_id, alert_id),
    )
    connection.commit()


# Find the card a Discord message was about
def find_card_for_discord_message(
    connection: sqlite3.Connection,
    discord_message_id: str,
    kinds: tuple[str, ...],
) -> tuple[str, str] | None:
    """
    Return (project, card item ID) for a sent post of one of these kinds, or None.

    --- Arguments ---
    connection
        Open state database.
    discord_message_id
        The Discord message.
    kinds
        Post kinds to match, such as the worker's.
    --- Returns ---
        The post's project and card, or None if it is not such a post or has no card.
    """

    # Query row
    marks = ", ".join("?" for _ in kinds)
    row = connection.execute(
        f"SELECT project, card_item_id FROM alerts WHERE discord_message_id = ? "
        f"AND kind IN ({marks}) AND card_item_id IS NOT NULL",
        (discord_message_id, *kinds),
    ).fetchone()

    # Return output
    found = (row["project"], row["card_item_id"]) if row is not None else None
    return found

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

        project = "Animal Facts"
        midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        # Alerts are stored, and repeat checks can see one was already raised
        add_alert(
            connection=connection,
            project=project,
            kind="stalled",
            text="Stuck.",
            card_item_id="I_1",
        )
        assert has_alert_since(
            connection=connection,
            project=project,
            kind="stalled",
            card_item_id="I_1",
            since=midnight,
        )
        assert len(list_alerts(connection=connection)) == 1

        # Alerts wait until the bridge marks them sent
        unsent = list_unsent_alerts(connection=connection)
        assert len(unsent) == 1
        mark_alert_sent(connection=connection, alert_id=unsent[0]["id"], discord_message_id="D1")
        assert list_unsent_alerts(connection=connection) == []

        # A sent post can be traced back to its card, for the kinds asked for
        found = find_card_for_discord_message(connection=connection, discord_message_id="D1",
                                              kinds=("stalled",))
        assert found == (project, "I_1")
        assert find_card_for_discord_message(connection=connection, discord_message_id="D1",
                                             kinds=("moved",)) is None

        site = "ada-lovelace/ada-lovelace.github.io"
        # An alert is found by the text it mentions, whatever its card
        start = datetime.now(UTC) - timedelta(minutes=1)
        add_alert(connection=connection, project="Chess", kind="access",
                  text=f"Chess card #16 needs Write on {site}.", card_item_id="I_16")
        assert has_alert_mentioning_since(connection=connection, project="Chess", kind="access",
                                          text=site, since=start)
        assert not has_alert_mentioning_since(connection=connection, project="Chess",
                                              kind="access", text="other/repo", since=start)
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
