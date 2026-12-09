# Documentation
"""
State Store

The platform's memory: one local SQLite database, kept behind this module so it can move to
the cloud later (see the Backlog card "Move state store to the cloud").

Tables:
- sessions:   each project's agent sessions. At most one live (not retired) session per
              project and agent. Session references are plain text so any agent fits. A
              worker's session belongs to the card it was started on (card_item_id), and is
              resumed only for that card; managers' and the overseer's belong to no card.
- runs:       one row per run: card, timing, outcome, summary, question, error, usage.
- follow_ups: out-of-scope work suggested by worker runs. filed_at is set once the project's
              manager has seen the suggestion; only the manager (or the owner) files cards.
- alerts:     posts for Discord: pings (failed runs, blocked, needs the owner, card done, stalls),
              card moves, morning summaries and replies, until the bridge sends them.
- messages:   the owner's messages for a project's agent, until a run consumes them: Discord
              messages, and feedback on a card's pull request (tied to that card, and kept
              once per GitHub comment through source_ref). A message's kind is None for
              the owner's own; the overseer's are "relayed" (an instruction for the owner) or
              "question" (asked of a manager), and a manager's answer to a question, stored for the
              overseer, is "answer", tied to its question by reply_to. A reminder the
              overseer set for herself arrives as "reminder".
- reminders:  the overseer's reminders: text, when it is next due, and optionally how often it
              repeats and until when. Done once it fires for the last time, or is cancelled.
- usage_limits: one row per agent backend (claude_code, qwen_code) that hit its usage limit
              (or, for the local model, could not be reached): until when no run starts on
              it, and whether any work waited for it. Kept until a run on it gets through.
- cross_pulls: pull requests the platform opened in another repo for a card (cross-repo work):
              only the link; their state is always read from GitHub.

The database lives outside the repo, at $XDG_STATE_HOME/simplesoftwarefactory/state.db
(default ~/.local/state/simplesoftwarefactory/state.db). All times are UTC ISO 8601 strings.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, List
    from simplesoftwarefactory.outcome import FollowUp

# Regular imports
import os
import sqlite3
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC


# ------------------------------------
# --- Constants
# ------------------------------------

# Default database location (XDG state directory)
STATE_HOME = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
DEFAULT_DB_PATH = STATE_HOME / "simplesoftwarefactory" / "state.db"

# Outcome recorded for runs that failed before producing a valid outcome
OUTCOME_FAILED = "failed"

# Outcome recorded for runs the agent refused because its usage limit was reached. Nothing was
# worked, so these never count toward the daily cap
OUTCOME_LIMITED = "limited"

# Outcome recorded for runs stopped by the time limit; their work is kept and resumed
OUTCOME_TIMED_OUT = "timed_out"

# Outcome recorded for runs whose session outgrew the model's context; the card is retried once
# in a fresh session, and blocked if that fills up too
OUTCOME_CONTEXT_FULL = "context_full"

# Card ID recorded for manager runs, which work no card and never count toward the daily cap
MANAGER_RUN_CARD = "manager"

# Message kinds besides the owner's own (None): the overseer's instruction relayed for the owner,
# her question for a manager, and a manager's answer to it, stored for her
MESSAGE_RELAYED  = "relayed"
MESSAGE_QUESTION = "question"
MESSAGE_ANSWER   = "answer"
MESSAGE_REMINDER = "reminder"

# How a broadcast from the owner in #general starts, as queued for each active project's manager
BROADCAST_START = "Broadcast to every project:"

# Table definitions
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id            INTEGER PRIMARY KEY,
    project       TEXT NOT NULL,
    agent         TEXT NOT NULL,
    session_ref   TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    retired_at    TEXT,
    retire_reason TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    project       TEXT NOT NULL,
    agent         TEXT NOT NULL,
    card_item_id  TEXT NOT NULL,
    card_title    TEXT NOT NULL,
    session_ref   TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    outcome       TEXT,
    summary       TEXT,
    question      TEXT,
    error         TEXT,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    cost_usd      REAL
);
CREATE TABLE IF NOT EXISTS follow_ups (
    id        INTEGER PRIMARY KEY,
    run_id    INTEGER NOT NULL REFERENCES runs(id),
    project   TEXT NOT NULL,
    title     TEXT NOT NULL,
    why       TEXT NOT NULL,
    filed_at  TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    id           INTEGER PRIMARY KEY,
    project      TEXT NOT NULL,
    kind         TEXT NOT NULL,
    card_item_id TEXT,
    text         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    sent_at      TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id           INTEGER PRIMARY KEY,
    project      TEXT NOT NULL,
    text         TEXT NOT NULL,
    received_at  TEXT NOT NULL,
    consumed_at  TEXT,
    card_item_id TEXT,
    source_ref   TEXT
);
CREATE TABLE IF NOT EXISTS repeats (
    card_item_id TEXT PRIMARY KEY,
    next_item_id TEXT,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id           INTEGER PRIMARY KEY,
    text         TEXT NOT NULL,
    next_at      TEXT,
    every        TEXT,
    until        TEXT,
    created_at   TEXT NOT NULL,
    last_fired   TEXT,
    done_at      TEXT,
    cancelled_at TEXT
);
CREATE TABLE IF NOT EXISTS waiting (
    project      TEXT PRIMARY KEY,
    since        TEXT NOT NULL,
    seen         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cross_pulls (
    id           INTEGER PRIMARY KEY,
    project      TEXT NOT NULL,
    card_item_id TEXT NOT NULL,
    repo         TEXT NOT NULL,
    number       INTEGER NOT NULL,
    url          TEXT NOT NULL,
    opened_at    TEXT NOT NULL,
    UNIQUE (repo, number)
);
CREATE TABLE IF NOT EXISTS usage_limits (
    agent        TEXT PRIMARY KEY,
    until        TEXT NOT NULL,
    since        TEXT NOT NULL,
    error        TEXT,
    waiting      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pauses (
    scope        TEXT PRIMARY KEY,
    since        TEXT NOT NULL,
    reason       TEXT
);
CREATE TABLE IF NOT EXISTS outages (
    name         TEXT PRIMARY KEY,
    since        TEXT NOT NULL,
    error        TEXT,
    alerted      INTEGER NOT NULL DEFAULT 0
);
"""

# The pause that covers every project (pauses.scope); any other scope is one project's name
PAUSE_ALL = "*"

# What started a run, recorded in runs.trigger_kind
TRIGGER_CARD     = "card"      # A worker working a card
TRIGGER_MESSAGE  = "message"   # An agent answering the owner's or a manager's message
TRIGGER_REMINDER = "reminder"  # An overseer reminder that came due
TRIGGER_DAILY    = "daily"     # The overseer's daily update
TRIGGER_MONTHLY  = "monthly"   # The overseer's monthly review, on the first workday of the month
TRIGGER_OWN_CARD = "own card"  # A manager working its own card

# Columns added after a table was first created: (table, column, type)
ADDED_COLUMNS = [
    ("messages", "card_item_id", "TEXT"),
    ("messages", "source_ref", "TEXT"),
    ("alerts", "discord_message_id", "TEXT"),
    ("runs", "worker", "TEXT"),       # The team member who ran it
    ("runs", "model", "TEXT"),        # The model the run used, as its agent reported it
    ("alerts", "speaker", "TEXT"),    # The name to post it under, when it is a team member's
    ("waiting", "due", "TEXT"),       # The waiting card's deadline, when it is due soon
    ("sessions", "card_item_id", "TEXT"),  # The card a worker's session belongs to (else none)
    ("messages", "kind", "TEXT"),     # None for the owner's own, else one of the MESSAGE_* kinds
    ("messages", "reply_to", "INTEGER"),  # For an answer: the question's message ID
    ("messages", "asker", "TEXT"),        # For a question: the top agent that asked it (else none)
    ("reminders", "agent", "TEXT"),       # The top agent that set the reminder (else the overseer)
    ("runs", "trigger_kind", "TEXT"),     # What started it: one of the TRIGGER_* kinds
    ("runs", "own_cost_usd", "REAL"),     # cost_usd less the session's previous run's cost_usd
    ("runs", "fresh_input_tokens", "INTEGER"),   # Input tokens that were not cache reads or writes
    ("runs", "cache_write_tokens", "INTEGER"),   # Input tokens written to the prompt cache
    ("runs", "cache_read_tokens", "INTEGER"),    # Input tokens read from the prompt cache
]

# Indexes, created after any added columns exist
INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS messages_source_ref ON messages (source_ref);
"""


# ------------------------------------
# --- Data structures
# ------------------------------------

# One agent session
@dataclass(frozen=True)
class SessionRecord:
    """
    One agent session of one project.

    Attributes
    ----------
    session_id : int
        Row ID in the sessions table.
    project : str
        Project name.
    agent : str
        Agent the session belongs to.
    session_ref : str
        The agent's own reference for the session, used to resume it.
    created_at : str
        When the session was first recorded.
    """

    session_id  : int
    project     : str
    agent       : str
    session_ref : str
    created_at  : str
    card_item_id : str | None = None


# How a run finished, as recorded in the run log
@dataclass(frozen=True)
class RunFinish:
    """
    Everything recorded when a run ends.

    Attributes
    ----------
    session_ref : str | None
        Session the run used, if the agent reported one.
    outcome : str
        One of outcome.OUTCOMES, or OUTCOME_FAILED.
    summary : str | None
        The agent's one-line summary.
    question : str | None
        The agent's question for the owner.
    error : str | None
        Why the run failed, for failed runs.
    input_tokens : int | None
        Input tokens used, if known.
    output_tokens : int | None
        Output tokens used, if known.
    cost_usd : float | None
        Cost the agent reported, if known (notional on a subscription).
    model : str | None
        The model the run used, as its agent reported it, if known.
    """

    session_ref   : str | None
    outcome       : str
    summary       : str | None
    question      : str | None
    error         : str | None
    input_tokens  : int | None
    output_tokens : int | None
    cost_usd      : float | None
    model         : str | None = None
    fresh_input_tokens  : int | None = None
    cache_write_tokens  : int | None = None
    cache_read_tokens   : int | None = None


# One message waiting for a project's agent
@dataclass(frozen=True)
class PendingMessage:
    """
    A message from the owner not yet handed to the agent.

    Attributes
    ----------
    message_id : int
        Row ID in the messages table.
    text : str
        The message.
    card_item_id : str | None
        The card it is about (feedback on its pull request), or None for a Discord message.
    kind : str | None
        None for the owner's own message, else one of the MESSAGE_* kinds.
    reply_to : int | None
        For an answer, the message ID of the question it answers.
    """

    message_id   : int
    text         : str
    card_item_id : str | None
    kind         : str | None = None
    reply_to     : int | None = None


# One question from the overseer that its manager hasn't taken yet
@dataclass(frozen=True)
class OpenQuestion:
    """
    A question the overseer asked a project's manager, not yet handed to it.

    Attributes
    ----------
    message_id : int
        Row ID in the messages table: the question's number.
    project : str
        The project whose manager was asked.
    text : str
        The question.
    received_at : str
        When it was asked.
    asker : str | None
        The top agent that asked it, who gets the answer. None for questions asked before there
        was a secretary; those go to the overseer.
    """

    message_id  : int
    project     : str
    text        : str
    received_at : str
    asker       : str | None = None


# One reminder for the overseer
@dataclass(frozen=True)
class Reminder:
    """
    A reminder the overseer set for herself, as stored in the reminders table.

    Attributes
    ----------
    reminder_id : int
        Row ID: the reminder's number.
    text : str
        What she is reminded of.
    next_at : datetime | None
        When it is next due, or None once it is done.
    every : str | None
        How often it repeats (`6h`, `1d`, ...), or None for a one-off.
    until : datetime | None
        The last time it may fire, or None for no end.
    created_at : str
        When it was set.
    last_fired : str | None
        When it last fired.
    done_at : str | None
        When it fired for the last time, or None.
    cancelled_at : str | None
        When it was cancelled, or None.
    agent : str | None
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


# One backend's usage limit
@dataclass(frozen=True)
class UsageLimit:
    """
    An agent backend that hit its usage limit, as stored in the usage_limits table.

    Attributes
    ----------
    agent : str
        The backend, such as claude_code.
    until : datetime
        When it resets: no run starts on it before then.
    since : datetime
        When the limit was first hit.
    error : str | None
        The error that reported it.
    waiting : bool
        True if any run was held back by it.
    """

    agent   : str
    until   : datetime
    since   : datetime
    error   : str | None
    waiting : bool


# One row of the run log
@dataclass(frozen=True)
class RunRecord:
    """
    One run, as stored in the run log. Fields match the runs table; worker is the team member
    who ran it (None for runs logged before teams), and model the model it used (None before
    models were recorded).
    """

    run_id        : int
    project       : str
    agent         : str
    card_item_id  : str
    card_title    : str
    session_ref   : str | None
    started_at    : str
    finished_at   : str | None
    outcome       : str | None
    summary       : str | None
    question      : str | None
    error         : str | None
    input_tokens  : int | None
    output_tokens : int | None
    cost_usd      : float | None
    worker        : str | None = None
    model         : str | None = None
    trigger_kind  : str | None = None
    own_cost_usd  : float | None = None
    fresh_input_tokens  : int | None = None
    cache_write_tokens  : int | None = None
    cache_read_tokens   : int | None = None


# ------------------------------------
# --- Helpers
# ------------------------------------

# Current time as a UTC ISO string
def _now() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).isoformat(timespec="seconds")


# ------------------------------------
# --- Functions
# ------------------------------------

# Open the database, creating it and its tables if needed
def open_state(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """
    Open the state database, creating the file and tables on first use.

    Parameters
    ----------
    db_path : Path
        Database location. Defaults to the XDG state directory.

    Returns
    -------
    sqlite3.Connection
        An open connection. Callers close it when done.
    """

    # Create folder
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # Connect and create tables
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    for table, column, column_type in ADDED_COLUMNS:
        columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({table})")]
        if column not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")
    connection.executescript(INDEXES)
    backfill_own_costs(connection)

    # Return output
    return connection


# The cost a run added to its session, given the session's cumulative cost before it
def own_cost(previous_total: float | None, total: float | None) -> float | None:
    """
    Return a run's own cost: its session's cumulative cost less the one before it.

    cost_usd is the CLI's running total for the whole session, so summing it over runs counts
    the session again each time. A session's first logged run (previous_total None) owns its whole
    total, as does any run whose total went down (a new session under the same reference).
    """

    if total is None:
        return None
    if previous_total is None or total < previous_total:
        return total
    return total - previous_total


# Fill in own_cost_usd for runs logged before it existed, oldest first
def backfill_own_costs(connection: sqlite3.Connection) -> None:
    """
    Set own_cost_usd on every run that has a cost but no own cost yet. Reads the whole run log
    in order, because a session's first run in the window carries spend from before it. Writes
    to the database only when a row needs it.
    """

    rows = connection.execute(
        "SELECT id, session_ref, cost_usd, own_cost_usd FROM runs "
        "WHERE cost_usd IS NOT NULL ORDER BY id"
    ).fetchall()
    previous: dict[str, float] = {}
    updates: List[tuple] = []
    for row in rows:
        session_ref = row[1]
        total = row[2]
        if session_ref is None:
            cost = total
        else:
            cost = own_cost(previous.get(session_ref), total)
            previous[session_ref] = total
        if row[3] is None:
            updates.append((cost, row[0]))
    if updates:
        connection.executemany("UPDATE runs SET own_cost_usd = ? WHERE id = ?", updates)
        connection.commit()
    return


# Find the live session for a project and agent
def get_live_session(
    connection: sqlite3.Connection,
    project: str,
    agent: str,
) -> SessionRecord | None:
    """
    Return the project's live session for this agent, or None if there is none.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    agent : str
        Agent name.

    Returns
    -------
    SessionRecord | None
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    agent : str
        Agent name.
    session_ref : str
        The agent's reference for the new session.
    card_item_id : str | None
        The card the session belongs to (a worker's), or None (a manager's or the overseer's).

    Returns
    -------
    SessionRecord
        The new live session.
    """

    # Retire previous live session
    session_old = get_live_session(connection=connection, project=project, agent=agent)
    if session_old is not None:
        retire_session(connection=connection, session_id=session_old.session_id, reason="replaced")

    # Insert new session
    created_at = _now()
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    session_id : int
        Row ID of the session.
    reason : str
        Why it was retired, for the record.
    """

    # Update row
    connection.execute(
        "UPDATE sessions SET retired_at = ?, retire_reason = ? WHERE id = ?",
        (_now(), reason, session_id),
    )
    connection.commit()

    # Done
    return


# Record the start of a run
def start_run(
    connection: sqlite3.Connection,
    project: str,
    agent: str,
    card_item_id: str,
    card_title: str,
    *,
    worker: str | None = None,
    trigger_kind: str | None = None,
) -> int:
    """
    Add a run to the run log as started. Writes to the database.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    agent : str
        Agent name.
    card_item_id : str
        Board item ID of the card.
    card_title : str
        Card title, for readable logs.
    worker : str | None
        The team member running it.
    trigger_kind : str | None
        What started it, one of the TRIGGER_* kinds.

    Returns
    -------
    int
        The run's ID.
    """

    # Insert row
    cursor = connection.execute(
        "INSERT INTO runs (project, agent, card_item_id, card_title, started_at, worker, "
        "trigger_kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (project, agent, card_item_id, card_title, _now(), worker, trigger_kind),
    )
    connection.commit()

    # Return output
    run_id = int(cursor.lastrowid or 0)
    return run_id


# Record how a run finished
def finish_run(connection: sqlite3.Connection, run_id: int, finish: RunFinish) -> None:
    """
    Record a run's end in the run log. Writes to the database.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    run_id : int
        The run's ID from start_run.
    finish : RunFinish
        How it finished.
    """

    # Work out this run's own cost from the session's previous logged run
    previous_total = None
    if finish.session_ref is not None and finish.cost_usd is not None:
        row = connection.execute(
            "SELECT cost_usd FROM runs WHERE session_ref = ? AND id < ? AND cost_usd IS NOT NULL "
            "ORDER BY id DESC LIMIT 1",
            (finish.session_ref, run_id),
        ).fetchone()
        previous_total = row[0] if row is not None else None
    cost_own = own_cost(previous_total, finish.cost_usd)

    # Update row
    connection.execute(
        "UPDATE runs SET finished_at = ?, session_ref = ?, outcome = ?, summary = ?, question = ?, "
        "error = ?, input_tokens = ?, output_tokens = ?, cost_usd = ?, model = ?, "
        "own_cost_usd = ?, fresh_input_tokens = ?, cache_write_tokens = ?, "
        "cache_read_tokens = ? WHERE id = ?",
        (
            _now(),
            finish.session_ref,
            finish.outcome,
            finish.summary,
            finish.question,
            finish.error,
            finish.input_tokens,
            finish.output_tokens,
            finish.cost_usd,
            finish.model,
            cost_own,
            finish.fresh_input_tokens,
            finish.cache_write_tokens,
            finish.cache_read_tokens,
            run_id,
        ),
    )
    connection.commit()

    # Done
    return


# Record follow-ups reported by a run
def add_follow_ups(
    connection: sqlite3.Connection,
    run_id: int,
    project: str,
    follow_ups: List[FollowUp],
) -> None:
    """
    Store a run's follow-ups until the dispatcher files them. Writes to the database.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    run_id : int
        The run that reported them.
    project : str
        Project name.
    follow_ups : List[FollowUp]
        The follow-ups.
    """

    # Insert rows
    for follow_up in follow_ups:
        connection.execute(
            "INSERT INTO follow_ups (run_id, project, title, why) VALUES (?, ?, ?, ?)",
            (run_id, project, follow_up.title, follow_up.why),
        )
    connection.commit()

    # Done
    return


# List a project's most recent runs
def list_runs(connection: sqlite3.Connection, project: str, *, limit: int = 20) -> List[RunRecord]:
    """
    Return a project's most recent runs, newest first.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    limit : int
        Maximum number of runs.

    Returns
    -------
    List[RunRecord]
        The runs.
    """

    # Query rows
    rows = connection.execute(
        "SELECT * FROM runs WHERE project = ? ORDER BY id DESC LIMIT ?",
        (project, limit),
    ).fetchall()

    # Convert rows
    runs = [
        RunRecord(
            run_id=row["id"],
            project=row["project"],
            agent=row["agent"],
            card_item_id=row["card_item_id"],
            card_title=row["card_title"],
            session_ref=row["session_ref"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            outcome=row["outcome"],
            summary=row["summary"],
            question=row["question"],
            error=row["error"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            cost_usd=row["cost_usd"],
            worker=row["worker"],
            model=row["model"],
            trigger_kind=row["trigger_kind"],
            own_cost_usd=row["own_cost_usd"],
            fresh_input_tokens=row["fresh_input_tokens"],
            cache_write_tokens=row["cache_write_tokens"],
            cache_read_tokens=row["cache_read_tokens"],
        )
        for row in rows
    ]

    # Return output
    return runs


# Count a project's runs started at or after a time
def count_runs_since(
    connection: sqlite3.Connection,
    project: str,
    since: datetime,
    *,
    worker: str | None = None,
) -> int:
    """
    Count worker runs a project started at or after a time. Used for daily caps, so manager runs
    and runs refused by a usage limit are left out. With worker, only that member's runs.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    since : datetime
        Time zone aware start of the window.
    worker : str | None
        Count only this team member's runs.

    Returns
    -------
    int
        Number of runs.
    """

    # Count rows (ISO strings in UTC compare correctly as text)
    since_text = since.astimezone(UTC).isoformat(timespec="seconds")
    query = ("SELECT COUNT(*) FROM runs WHERE project = ? AND started_at >= ? "
             "AND card_item_id != ? AND outcome IS NOT ?")
    parameters: List[Any] = [project, since_text, MANAGER_RUN_CARD, OUTCOME_LIMITED]
    if worker is not None:
        query += " AND worker = ?"
        parameters.append(worker)
    row = connection.execute(query, parameters).fetchone()

    # Return output
    count = int(row[0])
    return count


# Find the newest run on a card
def get_last_run_for_card(
    connection: sqlite3.Connection,
    project: str,
    card_item_id: str,
) -> RunRecord | None:
    """
    Return the most recent run on a card, or None if it was never run.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    card_item_id : str
        Board item ID of the card.

    Returns
    -------
    RunRecord | None
        The newest run, or None.
    """

    # Query newest run on this card
    runs = list_runs(connection=connection, project=project, limit=200)
    runs_card = [run for run in runs if run.card_item_id == card_item_id]

    # Return output
    run_last = runs_card[0] if len(runs_card) > 0 else None
    return run_last


# List follow-ups already reported for a card
def list_follow_up_titles_for_card(
    connection: sqlite3.Connection,
    project: str,
    card_item_id: str,
) -> List[str]:
    """
    Return the titles of follow-ups already reported on a card, oldest first.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    card_item_id : str
        Board item ID of the card.

    Returns
    -------
    List[str]
        Follow-up titles.
    """

    # Query follow-ups joined to their runs
    rows = connection.execute(
        "SELECT f.title FROM follow_ups f JOIN runs r ON f.run_id = r.id "
        "WHERE f.project = ? AND r.card_item_id = ? ORDER BY f.id",
        (project, card_item_id),
    ).fetchall()

    # Return output
    titles = [str(row["title"]) for row in rows]
    return titles


# A follow-up waiting to be filed on the board
@dataclass(frozen=True)
class PendingFollowUp:
    """
    A worker's follow-up suggestion the manager has not seen yet.

    Attributes
    ----------
    follow_up_id : int
        Row ID in the follow_ups table.
    title : str
        Short title.
    why : str
        Why it is worth doing later.
    card_title : str
        Title of the card whose run reported it.
    """

    follow_up_id : int
    title        : str
    why          : str
    card_title   : str


# List the follow-ups one run suggested
def list_follow_up_titles_for_run(connection: sqlite3.Connection, run_id: int) -> List[str]:
    """Return the titles of the follow-ups a run suggested, in order."""
    rows = connection.execute(
        "SELECT title FROM follow_ups WHERE run_id = ? ORDER BY id", (run_id,)
    ).fetchall()
    return [row["title"] for row in rows]


# List a project's follow-ups not yet filed
def list_pending_follow_ups(connection: sqlite3.Connection, project: str) -> List[PendingFollowUp]:
    """
    Return a project's follow-ups that have not been filed as Backlog cards, oldest first.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.

    Returns
    -------
    List[PendingFollowUp]
        The pending follow-ups.
    """

    # Query rows
    rows = connection.execute(
        "SELECT f.id, f.title, f.why, r.card_title "
        "FROM follow_ups f JOIN runs r ON f.run_id = r.id "
        "WHERE f.project = ? AND f.filed_at IS NULL ORDER BY f.id",
        (project,),
    ).fetchall()

    # Convert rows
    pending = [
        PendingFollowUp(
            follow_up_id=row["id"],
            title=row["title"],
            why=row["why"],
            card_title=row["card_title"],
        )
        for row in rows
    ]

    # Return output
    return pending


# Mark a follow-up as filed (or deliberately skipped as a duplicate)
def mark_follow_up_filed(connection: sqlite3.Connection, follow_up_id: int) -> None:
    """
    Record that a follow-up has been handled. Writes to the database.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    follow_up_id : int
        Row ID of the follow-up.
    """

    # Update row
    connection.execute("UPDATE follow_ups SET filed_at = ? WHERE id = ?", (_now(), follow_up_id))
    connection.commit()

    # Done
    return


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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    kind : str
        Alert kind, such as "failed", "blocked", "needs_owner", "done" or "stalled".
    text : str
        The message for the owner.
    card_item_id : str | None
        The card it is about, if any.
    speaker : str | None
        The team member's name to post it under; None uses the kind's usual speaker.
    """

    # Insert row
    connection.execute(
        "INSERT INTO alerts (project, kind, card_item_id, text, created_at, speaker) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (project, kind, card_item_id, text, _now(), speaker),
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    kind : str
        Alert kind.
    card_item_id : str | None
        The card, or None for project-wide alerts.
    since : datetime
        Time zone aware start of the window.

    Returns
    -------
    bool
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    limit : int
        Maximum number of alerts.

    Returns
    -------
    List[sqlite3.Row]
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.

    Returns
    -------
    List[sqlite3.Row]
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    alert_id : int
        Row ID of the alert.
    discord_message_id : str | None
        The Discord message it became, so replies to it can be traced back to its card.
    """

    # Update row
    connection.execute(
        "UPDATE alerts SET sent_at = ?, discord_message_id = ? WHERE id = ?",
        (_now(), discord_message_id, alert_id),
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    discord_message_id : str
        The Discord message.
    kinds : tuple[str, ...]
        Post kinds to match, such as the worker's.

    Returns
    -------
    tuple[str, str] | None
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    text : str
        The message.
    card_item_id : str | None
        The card it is about, for feedback on a card's pull request.
    source_ref : str | None
        The source's own ID (such as a GitHub comment ID). A message with a source_ref already
        stored is ignored, so the same comment is never handed over twice.
    kind : str | None
        None for the owner's own message, else one of the MESSAGE_* kinds.
    reply_to : int | None
        For an answer, the message ID of the question it answers.

    Returns
    -------
    int | None
        Row ID of the message, or None if it was already stored.
    """

    # Insert row unless this source was stored before
    cursor = connection.execute(
        "INSERT OR IGNORE INTO messages (project, text, received_at, card_item_id, source_ref, "
        "kind, reply_to, asker) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (project, text, _now(), card_item_id, source_ref, kind, reply_to, asker),
    )
    connection.commit()

    # Return output
    message_id = int(cursor.lastrowid) if cursor.rowcount == 1 and cursor.lastrowid else None
    return message_id


# List a project's messages not yet handed to its agent
def list_pending_messages(connection: sqlite3.Connection, project: str) -> List[PendingMessage]:
    """
    Return a project's unconsumed messages, oldest first.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.

    Returns
    -------
    List[PendingMessage]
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
                       kind=row["kind"], reply_to=row["reply_to"])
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str | None
        The project whose manager was asked, or None for every project.

    Returns
    -------
    List[OpenQuestion]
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    received_before : datetime
        Time zone aware cutoff, so messages that just arrived are left to their own wake-up.
    for_cards : bool
        True for feedback on cards' pull requests (the worker's), False for Discord messages
        (the manager's).

    Returns
    -------
    List[str]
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    message_ids : List[int]
        Row IDs of the messages.
    """

    # Update rows
    now = _now()
    for message_id in message_ids:
        connection.execute("UPDATE messages SET consumed_at = ? WHERE id = ?", (now, message_id))
    connection.commit()

    # Done
    return


# List a project's runs started in a time window
def list_runs_between(
    connection: sqlite3.Connection,
    project: str,
    start: datetime,
    end: datetime,
) -> List[RunRecord]:
    """
    Return a project's runs started at or after start and before end, oldest first.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    start : datetime
        Time zone aware start of the window.
    end : datetime
        Time zone aware end of the window.

    Returns
    -------
    List[RunRecord]
        The runs.
    """

    # Filter recent runs by start time (ISO strings in UTC compare correctly as text)
    start_text = start.astimezone(UTC).isoformat(timespec="seconds")
    end_text = end.astimezone(UTC).isoformat(timespec="seconds")
    runs = list_runs(connection=connection, project=project, limit=500)
    runs_window = [run for run in runs if start_text <= run.started_at < end_text]

    # Return output
    runs_window.reverse()
    return runs_window


# Count a card's latest runs that all ended the same way
def count_trailing_outcomes(
    connection: sqlite3.Connection,
    project: str,
    card_item_id: str,
    outcome: str,
) -> int:
    """
    Return how many of a card's most recent runs in a row ended with an outcome, such as how
    many times in a row it was stopped by the time limit.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        Project name.
    card_item_id : str
        Board item ID of the card.
    outcome : str
        The outcome to count.

    Returns
    -------
    int
        The number of newest runs in a row with that outcome.
    """

    # Walk the card's runs from the newest
    count = 0
    for run in list_runs(connection=connection, project=project, limit=200):
        if run.card_item_id != card_item_id:
            continue
        if run.outcome != outcome:
            break
        count += 1

    # Return output
    return count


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
        (card_item_id, next_item_id, _now()),
    )
    connection.commit()
    return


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

    Parameters
    ----------
    entries : List[tuple[str, datetime, datetime | None]]
        Each project in line: its name, when it joined, and its card's deadline if due soon.
    now : datetime | None
        The time, for routine_max_wait; None leaves routine work in the second tier.
    routine_max_wait : timedelta | None
        How long routine work waits before it joins the first tier.

    Returns
    -------
    List[str]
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
        (text, write(at), every, write(until), _now(), agent),
    )
    connection.commit()
    return int(cursor.lastrowid or 0)


# Read one reminder
def get_reminder(connection: sqlite3.Connection, reminder_id: int) -> Reminder | None:
    """Return the reminder with this number, or None."""
    row = connection.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
    return _reminder_from_row(row) if row is not None else None


# List reminders
def list_reminders(connection: sqlite3.Connection, *, include_done: bool = False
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
    now = _now()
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
        "AND cancelled_at IS NULL", (_now(), reminder_id))
    connection.commit()
    return cursor.rowcount == 1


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

    Returns
    -------
    bool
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
            (agent, until_text, _now(), error),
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
        (scope, _now(), reason))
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
    since = now.astimezone(UTC).isoformat(timespec="seconds") if now is not None else _now()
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

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    project : str
        The project asking; it must already be in line (mark_waiting).
    seen_since : datetime
        Projects not seen in line since this time are ignored.
    now : datetime | None
        The time, for routine_max_wait.
    routine_max_wait : timedelta | None
        How long routine work waits before it goes ahead like a due card.

    Returns
    -------
    List[str]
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
        (project, card_item_id, repo, number, url, _now()),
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


# Define test
def test_file() -> None:
    """Module-level smoke test. Uses a temporary database."""

    # Local imports used only by the test
    import tempfile
    from simplesoftwarefactory.outcome import FollowUp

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

        # A run is logged from start to finish, with its follow-ups
        run_id = start_run(
            connection=connection,
            project="Animal Facts",
            agent="claude_code",
            card_item_id="I_1",
            card_title="December 1, 2026",
        )
        finish = RunFinish(
            session_ref="s-3",
            outcome="progress",
            summary="Chose the animal.",
            question=None,
            error=None,
            input_tokens=1200,
            output_tokens=300,
            cost_usd=0.02,
            model="claude-haiku-5-5",
        )
        finish_run(connection=connection, run_id=run_id, finish=finish)
        add_follow_ups(
            connection=connection,
            run_id=run_id,
            project="Animal Facts",
            follow_ups=[FollowUp(title="Add images", why="Out of scope for text entries.")],
        )
        runs = list_runs(connection=connection, project="Animal Facts")
        assert len(runs) == 1 and runs[0].outcome == "progress" and runs[0].finished_at is not None
        assert runs[0].model == "claude-haiku-5-5"
        assert connection.execute("SELECT COUNT(*) FROM follow_ups").fetchone()[0] == 1

        # Runs are counted for daily caps
        midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        assert count_runs_since(connection=connection, project=project, since=midnight) == 1

        # A run refused by a usage limit doesn't count
        run_limited = start_run(connection=connection, project=project, agent="claude_code",
                                card_item_id="I_1", card_title="Pick an animal")
        finish_run(connection=connection, run_id=run_limited, finish=RunFinish(
            session_ref=None, outcome=OUTCOME_LIMITED, summary=None, question=None,
            error="limit", input_tokens=None, output_tokens=None, cost_usd=None))
        assert count_runs_since(connection=connection, project=project, since=midnight) == 1
        connection.execute("DELETE FROM runs WHERE id = ?", (run_limited,))

        # Timeouts in a row are counted per card, newest first
        for _ in range(2):
            run_slow = start_run(connection=connection, project=project, agent="claude_code",
                                 card_item_id="I_1", card_title="Pick an animal")
            finish_run(connection=connection, run_id=run_slow, finish=RunFinish(
                session_ref="s-3", outcome=OUTCOME_TIMED_OUT, summary=None, question=None,
                error="time limit", input_tokens=None, output_tokens=None, cost_usd=None))
        assert count_trailing_outcomes(connection=connection, project=project,
                                       card_item_id="I_1", outcome=OUTCOME_TIMED_OUT) == 2
        assert count_trailing_outcomes(connection=connection, project=project,
                                       card_item_id="I_2", outcome=OUTCOME_TIMED_OUT) == 0
        connection.execute("DELETE FROM runs WHERE outcome = ?", (OUTCOME_TIMED_OUT,))

        # A repeating card's next copy is remembered, so it is made once
        assert not has_repeated(connection=connection, card_item_id="I_1")
        mark_repeated(connection=connection, card_item_id="I_1", next_item_id="I_2")
        mark_repeated(connection=connection, card_item_id="I_1", next_item_id="I_3")
        assert has_repeated(connection=connection, card_item_id="I_1")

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

        # The card's follow-ups are known, and pending until filed
        titles = list_follow_up_titles_for_card(
            connection=connection,
            project=project,
            card_item_id="I_1",
        )
        assert titles == ["Add images"]
        pending = list_pending_follow_ups(connection=connection, project=project)
        assert len(pending) == 1 and pending[0].card_title == "December 1, 2026"
        mark_follow_up_filed(connection=connection, follow_up_id=pending[0].follow_up_id)
        assert list_pending_follow_ups(connection=connection, project=project) == []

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

        # Runs can be listed by time window
        runs_today = list_runs_between(
            connection=connection,
            project=project,
            start=midnight,
            end=later,
        )
        assert len(runs_today) == 1

        connection.close()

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

        # An alert is found by the text it mentions, whatever its card
        start = datetime.now(UTC) - timedelta(minutes=1)
        add_alert(connection=connection, project="Chess", kind="access",
                  text=f"Chess card #16 needs Write on {site}.", card_item_id="I_16")
        assert has_alert_mentioning_since(connection=connection, project="Chess", kind="access",
                                          text=site, since=start)
        assert not has_alert_mentioning_since(connection=connection, project="Chess",
                                              kind="access", text="other/repo", since=start)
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

    # A run's own cost is its session's total less the session's previous run's total
    assert own_cost(None, 5.0) == 5.0
    assert own_cost(5.0, 8.0) == 3.0
    assert own_cost(8.0, 2.0) == 2.0
    assert own_cost(None, None) is None
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        finishes = [("cs-1", 2.0), ("cs-1", 5.0), ("cs-2", 1.0)]
        for session_ref, total in finishes:
            run_id = start_run(connection=connection, project="P", agent="claude_code:W",
                               card_item_id="I_1", card_title="T", worker="W",
                               trigger_kind=TRIGGER_CARD)
            finish_run(connection=connection, run_id=run_id, finish=RunFinish(
                session_ref=session_ref, outcome="done", summary=None, question=None, error=None,
                input_tokens=100, output_tokens=10, cost_usd=total, model="m",
                fresh_input_tokens=7, cache_write_tokens=30, cache_read_tokens=63))
        runs = list_runs(connection=connection, project="P")
        assert [run.own_cost_usd for run in reversed(runs)] == [2.0, 3.0, 1.0]
        assert [run.cost_usd for run in reversed(runs)] == [2.0, 5.0, 1.0]
        assert runs[0].trigger_kind == TRIGGER_CARD
        assert (runs[0].fresh_input_tokens, runs[0].cache_write_tokens,
                runs[0].cache_read_tokens) == (7, 30, 63)
        connection.close()

    # Runs logged before own costs existed get them when the database opens
    with tempfile.TemporaryDirectory() as folder:
        old_path = Path(folder) / "old.db"
        old = sqlite3.connect(old_path)
        old.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, project TEXT NOT NULL, "
                    "agent TEXT NOT NULL, card_item_id TEXT NOT NULL, card_title TEXT NOT NULL, "
                    "session_ref TEXT, started_at TEXT NOT NULL, finished_at TEXT, outcome TEXT, "
                    "summary TEXT, question TEXT, error TEXT, input_tokens INTEGER, "
                    "output_tokens INTEGER, cost_usd REAL)")
        old.executemany(
            "INSERT INTO runs (project, agent, card_item_id, card_title, session_ref, started_at, "
            "cost_usd) VALUES ('P', 'a', 'I', 'T', ?, 'x', ?)",
            [("s-a", 1.0), ("s-a", 4.0), ("s-b", 2.0), (None, 0.5)])
        old.commit()
        old.close()
        connection = open_state(db_path=old_path)
        runs = list_runs(connection=connection, project="P")
        assert [run.own_cost_usd for run in reversed(runs)] == [1.0, 3.0, 2.0, 0.5]
        assert runs[0].trigger_kind is None
        connection.close()

    # A question remembers which top agent asked it; a reminder which one set it
    with tempfile.TemporaryDirectory() as folder_asker:
        connection = open_state(db_path=Path(folder_asker) / "state.db")
        add_message(connection=connection, project="P", text="Is it done?",
                    kind=MESSAGE_QUESTION, asker="Secretary")
        assert [question.asker for question in list_open_questions(connection=connection,
                                                                   project="P")] == ["Secretary"]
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
