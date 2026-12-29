# Documentation
"""
State Store

The platform's memory: one local SQLite database. This file opens it, creates its tables and brings an older
database up to the current schema; the other files in this folder each read and write one group of tables.

The database lives outside the repo, in the state folder (folders.py): on Linux
~/.local/state/simplesoftwarefactory/state.db. All times are UTC ISO 8601 strings.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import sqlite3
from pathlib import Path
from datetime import UTC, datetime
from typing import Callable, List

# Local imports
from simplesoftwarefactory.folders import STATE_DIR


# Default database location
DEFAULT_DB_PATH = STATE_DIR / "state.db"


# Table definitions. open_state applies SCHEMA, ADDED_COLUMNS and INDEXES on every open, so a table, column or index
# added to them needs no migration step: a database already at the latest version gets it on its next open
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
CREATE TABLE IF NOT EXISTS start_failures (
    project  TEXT NOT NULL,
    worker   TEXT NOT NULL,
    error    TEXT NOT NULL,
    failures INTEGER NOT NULL,
    since    TEXT NOT NULL,
    PRIMARY KEY (project, worker)
);
CREATE TABLE IF NOT EXISTS owner_sessions (
    project     TEXT NOT NULL,
    worker      TEXT NOT NULL,
    since       TEXT NOT NULL,
    head        TEXT NOT NULL,      -- the checkout's HEAD when the owner took the session
    session_ref TEXT,               -- the live session when it was taken, if any
    PRIMARY KEY (project, worker)
);
CREATE TABLE IF NOT EXISTS owner_notes (
    id          INTEGER PRIMARY KEY,
    project     TEXT NOT NULL,
    worker      TEXT NOT NULL,
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS manager_runs (
    card_item_id TEXT PRIMARY KEY,
    project      TEXT NOT NULL,
    run_id       INTEGER NOT NULL,
    status       TEXT NOT NULL,
    moved        INTEGER NOT NULL DEFAULT 0,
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


# Current time as a UTC ISO string
def get_now_text() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).isoformat(timespec="seconds")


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
        "WHERE cost_usd IS NOT NULL ORDER BY id",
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


# Create any missing table, column and index, so the database has every one the current code uses
def apply_schema(connection: sqlite3.Connection) -> None:
    """
    Create every table in SCHEMA, add every column in ADDED_COLUMNS that is missing, and create every index in INDEXES
    that is missing. Safe to run on any database, at any version: each CREATE is IF NOT EXISTS, and a column is added
    only where the table lacks it. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    """

    # Create the tables, then the columns added since each was first made, then the indexes on them
    connection.executescript(SCHEMA)
    for table, column, column_type in ADDED_COLUMNS:
        columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({table})")]
        if column not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")
    connection.executescript(INDEXES)


# Bring a database made by older code up to the first numbered schema
def migrate_to_baseline(connection: sqlite3.Connection) -> None:
    """
    Create any missing table, column and index, and fill in the costs older runs lack.

    --- Arguments ---
    connection
        Open state database.
    """

    # Create the tables, columns and indexes, then fill in what older rows lack
    apply_schema(connection)
    backfill_own_costs(connection)


# Create the tables added to SCHEMA after the baseline had shipped
def migrate_add_late_tables(connection: sqlite3.Connection) -> None:
    """
    Create manager_runs and start_failures on a database already at version 1. They were added to SCHEMA after
    migrate_to_baseline had run on live databases, so it never made them there. Every CREATE is IF NOT EXISTS,
    so running all of SCHEMA again only adds what is missing.
    """

    connection.executescript(SCHEMA)


# The steps that bring a database up to date, in order. Step N takes the schema from version N - 1 to N. Additions
# (tables, columns, indexes) need no step: apply_schema makes them on every open. A step is only for a change that
# is not an addition, such as moving data, and a step that has shipped is never edited
MIGRATIONS: List[Callable[[sqlite3.Connection], None]] = [
    migrate_to_baseline,
    migrate_add_late_tables,
]


# Open the database, creating it and bringing it up to date if needed
def open_state(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """
    Open the state database, creating the file on first use and running any migration it lacks.

    --- Arguments ---
    db_path
        Database location.
    --- Returns ---
        An open connection. Callers close it when done.
    """

    # Connect
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row

    # Refuse a database written by newer code than this
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        connection.close()
        raise RuntimeError(
            f"The state database at {db_path} has schema version {version}, but this code knows only up to "
            f"{len(MIGRATIONS)}. Update the code before running it on this database.",
        )

    # Run each migration the database lacks, recording its version as it lands
    for number, migrate in enumerate(MIGRATIONS, start=1):
        if number > version:
            migrate(connection)
            connection.execute(f"PRAGMA user_version = {number}")
            connection.commit()

    # Every open brings the tables, columns and indexes up to date, whatever the version (a table added later must
    # reach a database already at the latest version, which the loop above skips)
    apply_schema(connection)
    connection.commit()

    # Return output
    return connection


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile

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
        columns = [row["name"] for row in connection.execute("PRAGMA table_info(sessions)")]
        assert "card_item_id" in columns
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
        columns = [row["name"] for row in connection.execute("PRAGMA table_info(messages)")]
        assert "kind" in columns and "reply_to" in columns
        connection.close()

    # A run's own cost is its session's total less the session's previous run's total
    assert own_cost(None, 5.0) == 5.0
    assert own_cost(5.0, 8.0) == 3.0
    assert own_cost(8.0, 2.0) == 2.0
    assert own_cost(None, None) is None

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
        costs = [row[0] for row in connection.execute("SELECT own_cost_usd FROM runs ORDER BY id")]
        assert costs == [1.0, 3.0, 2.0, 0.5]
        connection.close()

    # A database at version 1 made before manager_runs and start_failures gets them
    with tempfile.TemporaryDirectory() as folder:
        old_path = Path(folder) / "v1.db"
        old = sqlite3.connect(old_path)
        old.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY)")
        old.execute("PRAGMA user_version = 1")
        old.commit()
        old.close()
        connection = open_state(db_path=old_path)
        tables = {row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"manager_runs", "start_failures"} <= tables
        connection.close()

    # Every open applies the schema, so a database already at the latest version that lacks a table, a column or an
    # index gets it. The loops take every one the code declares, so one added later is checked too
    import re
    from simplesoftwarefactory.state.starts import clear_start_failures, record_start_failure
    tables = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA)
    indexes = re.findall(r"CREATE UNIQUE INDEX IF NOT EXISTS (\w+)", INDEXES)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "latest.db"
        open_state(db_path=path).close()

        # Run SQL on the database directly, as an older database would be
        def run_sql(*statements: str) -> None:
            raw = sqlite3.connect(path)
            for statement in statements:
                raw.execute(statement)
            raw.commit()
            raw.close()

        # Open the database and return the names of its objects of one kind
        def names_of(kind: str) -> set[str]:
            connection = open_state(db_path=path)
            rows = connection.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))
            found = {row["name"] for row in rows}
            connection.close()
            return found

        # A missing table comes back on open
        for table in tables:
            run_sql(f"DROP TABLE {table}")
            assert table in names_of("table"), table

        # A missing column comes back on open (its index is dropped first, since SQLite will not drop an indexed column)
        for table, column, _ in ADDED_COLUMNS:
            run_sql(*[f"DROP INDEX IF EXISTS {name}" for name in indexes], f"ALTER TABLE {table} DROP COLUMN {column}")
            connection = open_state(db_path=path)
            columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
            connection.close()
            assert column in columns, f"{table}.{column}"

        # A missing index comes back on open
        for name in indexes:
            run_sql(f"DROP INDEX {name}")
            assert name in names_of("index"), name

        # The case that crashed workers: start_failures missing from a database at the latest version. Opening it
        # restores the table, the version stays put, and counting and clearing failed starts work on it
        run_sql("DROP TABLE start_failures")
        connection = open_state(db_path=path)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert record_start_failure(connection, "Bird Notes", "Ada", "no lock", datetime.now(UTC))[0] == 1
        clear_start_failures(connection, "Bird Notes", "Ada")
        connection.close()

    # A new database is at the latest schema version, and one from newer code is refused
    import pytest
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        assert connection.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        connection.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
        connection.commit()
        connection.close()
        with pytest.raises(RuntimeError):
            open_state(db_path=Path(folder) / "state.db")

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
