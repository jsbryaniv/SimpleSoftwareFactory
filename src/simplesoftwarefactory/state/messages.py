# Documentation
"""
Messages

Messages for a project's agent, kept until a run consumes them: the owner's chat messages, and feedback on a card's
pull request (tied to that card, and stored once per comment). A message's kind is None for the owner's own; the
overseer's are "relayed" (an instruction from the owner) or "question" (asked of a manager); a manager's answer,
stored for the overseer, is "answer", tied to its question; a reminder that came due is "reminder".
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


# Message kinds besides the owner's own (None): the overseer's instruction relayed for the owner,
# her question for a manager, and a manager's answer to it, stored for her
MESSAGE_RELAYED  = "relayed"


MESSAGE_QUESTION = "question"


MESSAGE_ANSWER   = "answer"


MESSAGE_REMINDER = "reminder"


# How a broadcast from the owner in #general starts, as queued for each active project's manager
BROADCAST_START = "Broadcast to every project:"


# One message waiting for a project's agent
@dataclass(frozen=True)
class PendingMessage:
    """
    A message from the owner not yet handed to the agent.

    --- Attributes ---
    message_id
        Row ID in the messages table.
    text
        The message.
    card_item_id
        The card it is about (feedback on its pull request), or None for a Discord message.
    kind
        None for the owner's own message, else one of the MESSAGE_* kinds.
    reply_to
        For an answer, the message ID of the question it answers.
    source_ref
        The source's own ID of the message, or None when it has none.
    """

    message_id   : int
    text         : str
    card_item_id : str | None
    kind         : str | None = None
    reply_to     : int | None = None
    source_ref   : str | None = None


# One question from the overseer that its manager hasn't taken yet
@dataclass(frozen=True)
class OpenQuestion:
    """
    A question the overseer asked a project's manager, not yet handed to it.

    --- Attributes ---
    message_id
        Row ID in the messages table: the question's number.
    project
        The project whose manager was asked.
    text
        The question.
    received_at
        When it was asked.
    asker
        The top agent that asked it, who gets the answer. None for questions asked before there
        was a secretary; those go to the overseer.
    """

    message_id  : int
    project     : str
    text        : str
    received_at : str
    asker       : str | None = None


# Queue a message from the owner for a project's agent
def add_message(
    connection: sqlite3.Connection,
    project: str,
    text: str,
    *,
    card_item_id: str | None = None,
    source_ref: str | None = None,
    kind: str | None = None,
    reply_to: int | None = None,
    asker: str | None = None,
) -> int | None:
    """
    Store a message from the owner until a run hands it to the project's agent. Writes to the
    database.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    text
        The message.
    card_item_id
        The card it is about, for feedback on a card's pull request.
    source_ref
        The source's own ID (such as a GitHub comment ID). A message with a source_ref already
        stored is ignored, so the same comment is never handed over twice.
    kind
        None for the owner's own message, else one of the MESSAGE_* kinds.
    reply_to
        For an answer, the message ID of the question it answers.
    --- Returns ---
        Row ID of the message, or None if it was already stored.
    """

    # Insert row unless this source was stored before
    cursor = connection.execute(
        "INSERT OR IGNORE INTO messages (project, text, received_at, card_item_id, source_ref, "
        "kind, reply_to, asker) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (project, text, get_now_text(), card_item_id, source_ref, kind, reply_to, asker),
    )
    connection.commit()

    # Return output
    message_id = int(cursor.lastrowid) if cursor.rowcount == 1 and cursor.lastrowid else None
    return message_id


# List a project's messages not yet handed to its agent
def list_pending_messages(connection: sqlite3.Connection, project: str) -> List[PendingMessage]:
    """
    Return a project's unconsumed messages, oldest first.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    --- Returns ---
        The messages.
    """

    # Query rows
    rows = connection.execute(
        "SELECT * FROM messages WHERE project = ? AND consumed_at IS NULL ORDER BY id",
        (project,),
    ).fetchall()

    # Return output
    messages = [
        PendingMessage(message_id=row["id"], text=row["text"], card_item_id=row["card_item_id"],
                       kind=row["kind"], reply_to=row["reply_to"], source_ref=row["source_ref"])
        for row in rows
    ]
    return messages


# List the overseer's questions no manager has taken yet
def list_open_questions(
    connection: sqlite3.Connection,
    *,
    project: str | None = None,
) -> List[OpenQuestion]:
    """
    Return the overseer's unconsumed questions, oldest first, for one project or all of them.

    --- Arguments ---
    connection
        Open state database.
    project
        The project whose manager was asked, or None for every project.
    --- Returns ---
        The questions.
    """

    # Query rows
    query = "SELECT * FROM messages WHERE kind = ? AND consumed_at IS NULL"
    parameters: list[Any] = [MESSAGE_QUESTION]
    if project is not None:
        query += " AND project = ?"
        parameters.append(project)
    rows = connection.execute(query + " ORDER BY id", parameters).fetchall()

    # Return output
    questions = [OpenQuestion(message_id=row["id"], project=row["project"], text=row["text"],
                              received_at=row["received_at"], asker=row["asker"])
                 for row in rows]
    return questions


# Who asked a question: the top agent that gets its answer
def get_question_asker(connection: sqlite3.Connection, message_id: int) -> str | None:
    """Return the top agent that asked the question with this number, or None (asked before
    there was a secretary, or not a question)."""
    row = connection.execute("SELECT asker FROM messages WHERE id = ? AND kind = ?",
                             (message_id, MESSAGE_QUESTION)).fetchone()
    return row["asker"] if row is not None else None


# Count the questions asked of a project's manager since a time
def count_questions_since(connection: sqlite3.Connection, project: str,
                          since: datetime) -> int:
    """Return how many questions were asked of a project's manager at or after a time,
    answered or not."""
    row = connection.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE kind = ? AND project = ? AND received_at >= ?",
        (MESSAGE_QUESTION, project, since.astimezone(UTC).isoformat(timespec="seconds")),
    ).fetchone()
    return int(row["n"])


# List projects with messages waiting since before a time
def list_projects_with_waiting_messages(
    connection: sqlite3.Connection,
    received_before: datetime,
    *,
    for_cards: bool,
) -> List[str]:
    """
    Return the projects that have unconsumed messages received before a time.

    --- Arguments ---
    connection
        Open state database.
    received_before
        Time zone aware cutoff, so messages that just arrived are left to their own wake-up.
    for_cards
        True for feedback on cards' pull requests (the worker's), False for Discord messages
        (the manager's).
    --- Returns ---
        Project names.
    """

    # Query rows
    card_filter = "card_item_id IS NOT NULL" if for_cards else "card_item_id IS NULL"
    rows = connection.execute(
        "SELECT DISTINCT project FROM messages WHERE consumed_at IS NULL AND received_at < ? "
        f"AND {card_filter}",
        (received_before.astimezone(UTC).isoformat(timespec="seconds"),),
    ).fetchall()

    # Return output
    projects = [row["project"] for row in rows]
    return projects


# Count the messages from one source stored since a time
def count_messages_since(connection: sqlite3.Connection, project: str, ref_prefix: str,
                         since: datetime) -> int:
    """Return how many of a project's messages whose source_ref starts with ref_prefix were
    stored at or after a time, handed over or not."""
    row = connection.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE project = ? AND source_ref LIKE ? ESCAPE '\\' "
        "AND received_at >= ?",
        (project, ref_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
         + "%", since.astimezone(UTC).isoformat(timespec="seconds")),
    ).fetchone()
    return int(row["n"])


# List the sources of a project's messages
def list_message_refs(connection: sqlite3.Connection, project: str, ref_prefix: str, *,
                      pending_only: bool = False) -> List[str]:
    """Return the source_refs of a project's messages that start with ref_prefix, oldest first:
    every one stored, or only those not yet handed over (pending_only)."""
    pending = " AND consumed_at IS NULL" if pending_only else ""
    rows = connection.execute(
        "SELECT source_ref FROM messages WHERE project = ? AND source_ref LIKE ? ESCAPE '\\'"
        + pending + " ORDER BY id",
        (project, ref_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
         + "%"),
    ).fetchall()
    return [str(row["source_ref"]) for row in rows]


# Mark messages as handed to the agent
def mark_messages_consumed(connection: sqlite3.Connection, message_ids: List[int]) -> None:
    """
    Record that messages were handed to the agent. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    message_ids
        Row IDs of the messages.
    """

    # Update rows
    now = get_now_text()
    for message_id in message_ids:
        connection.execute("UPDATE messages SET consumed_at = ? WHERE id = ?", (now, message_id))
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

        project = "Animal Facts"

        # Messages wait until a run consumes them
        message_id = add_message(connection=connection, project=project, text="Use NOAA too.")
        assert message_id is not None
        pending_messages = list_pending_messages(connection=connection, project=project)
        assert [message.text for message in pending_messages] == ["Use NOAA too."]
        later = datetime.now(UTC) + timedelta(minutes=1)
        waiting = list_projects_with_waiting_messages(connection=connection,
                                                      received_before=later, for_cards=False)
        assert waiting == [project]
        assert list_projects_with_waiting_messages(connection=connection, received_before=later,
                                                   for_cards=True) == []
        mark_messages_consumed(connection=connection, message_ids=[message_id])
        assert list_pending_messages(connection=connection, project=project) == []

        # Feedback from GitHub is tied to its card and stored once per comment
        for _ in range(2):
            add_message(connection=connection, project=project, text="Cite it.",
                        card_item_id="I_1", source_ref="C_1")
        pending_messages = list_pending_messages(connection=connection, project=project)
        assert [(m.text, m.card_item_id) for m in pending_messages] == [("Cite it.", "I_1")]
        assert pending_messages[0].kind is None and pending_messages[0].reply_to is None
        mark_messages_consumed(connection=connection,
                               message_ids=[m.message_id for m in pending_messages])

        # The overseer's questions are open until their manager takes them
        add_message(connection=connection, project=project, text="Relayed.",
                    kind=MESSAGE_RELAYED)
        question_id = add_message(connection=connection, project=project, text="Ready?",
                                  kind=MESSAGE_QUESTION)
        assert question_id is not None
        open_questions = list_open_questions(connection=connection)
        assert [(q.message_id, q.project, q.text) for q in open_questions] == [
            (question_id, project, "Ready?")]
        assert list_open_questions(connection=connection, project="Other") == []
        hour_ago = datetime.now(UTC) - timedelta(hours=1)
        assert count_questions_since(connection=connection, project=project, since=hour_ago) == 1
        pending_kinds = [m.kind for m in list_pending_messages(connection=connection,
                                                                project=project)]
        assert pending_kinds == [MESSAGE_RELAYED, MESSAGE_QUESTION]
        mark_messages_consumed(connection=connection, message_ids=[question_id])
        assert list_open_questions(connection=connection) == []
        assert count_questions_since(connection=connection, project=project, since=hour_ago) == 1
        assert count_questions_since(connection=connection, project=project,
                                     since=datetime.now(UTC) + timedelta(minutes=1)) == 0

        # An answer is tied to its question, and stored once
        for _ in range(2):
            add_message(connection=connection, project="Overseer", text="Yes.",
                        kind=MESSAGE_ANSWER, reply_to=question_id,
                        source_ref=f"answer:{question_id}")
        answers = list_pending_messages(connection=connection, project="Overseer")
        assert [(m.text, m.kind, m.reply_to) for m in answers] == [
            ("Yes.", MESSAGE_ANSWER, question_id)]

        # Messages from one source can be counted, by the start of their source_ref
        hour_ago = datetime.now(UTC) - timedelta(hours=1)
        for ref in ("blocked:I_1:run-7", "blocked:I_1:run-8", "blocked:I_2:run-9",
                    "blocked:I_1:run-7"):
            add_message(connection=connection, project=project, text="Card failed", source_ref=ref)
        assert count_messages_since(connection=connection, project=project,
                                    ref_prefix="blocked:I_1:", since=hour_ago) == 2
        assert count_messages_since(connection=connection, project=project,
                                    ref_prefix="blocked:I_1:",
                                    since=datetime.now(UTC) + timedelta(minutes=1)) == 0
        assert count_messages_since(connection=connection, project=project,
                                    ref_prefix="blocked_I", since=hour_ago) == 0
        connection.close()

    # A database made before messages had kinds gets the new columns
    with tempfile.TemporaryDirectory() as folder:
        old_path = Path(folder) / "old.db"
        old = sqlite3.connect(old_path)
        old.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, project TEXT NOT NULL, "
                    "text TEXT NOT NULL, received_at TEXT NOT NULL, consumed_at TEXT)")
        old.execute("INSERT INTO messages (project, text, received_at) VALUES ('P', 'Hi', 'x')")
        old.commit()
        old.close()
        connection = open_state(db_path=old_path)
        kept = list_pending_messages(connection=connection, project="P")
        assert [(m.text, m.kind, m.reply_to) for m in kept] == [("Hi", None, None)]
        connection.close()

    # A question remembers which top agent asked it
    with tempfile.TemporaryDirectory() as folder_asker:
        connection = open_state(db_path=Path(folder_asker) / "state.db")
        add_message(connection=connection, project="P", text="Is it done?",
                    kind=MESSAGE_QUESTION, asker="Secretary")
        assert [question.asker for question in list_open_questions(connection=connection,
                                                                   project="P")] == ["Secretary"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
