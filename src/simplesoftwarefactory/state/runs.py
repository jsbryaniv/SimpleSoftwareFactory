# Documentation
"""
Run Log

One row per run: its card, timing, outcome, summary, question, error and usage.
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
from simplesoftwarefactory.state.store import get_now_text, own_cost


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


# What started a run, recorded in runs.trigger_kind
TRIGGER_CARD     = "card"      # A worker working a card


TRIGGER_MESSAGE  = "message"   # An agent answering the owner's or a manager's message


TRIGGER_REMINDER = "reminder"  # An overseer reminder that came due


TRIGGER_DAILY    = "daily"     # The overseer's daily update


TRIGGER_MONTHLY  = "monthly"   # The overseer's monthly review, on the first workday of the month


TRIGGER_OWN_CARD = "own card"  # A manager working its own card


# How a run finished, as recorded in the run log
@dataclass(frozen=True)
class RunFinish:
    """
    Everything recorded when a run ends.

    --- Attributes ---
    session_ref
        Session the run used, if the agent reported one.
    outcome
        One of outcome.OUTCOMES, or OUTCOME_FAILED.
    summary
        The agent's one-line summary.
    question
        The agent's question for the owner.
    error
        Why the run failed, for failed runs.
    input_tokens
        Input tokens used, if known.
    output_tokens
        Output tokens used, if known.
    cost_usd
        Cost the agent reported, if known (notional on a subscription).
    model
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

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    agent
        Agent name.
    card_item_id
        Board item ID of the card.
    card_title
        Card title, for readable logs.
    worker
        The team member running it.
    trigger_kind
        What started it, one of the TRIGGER_* kinds.
    --- Returns ---
        The run's ID.
    """

    # Insert row
    cursor = connection.execute(
        "INSERT INTO runs (project, agent, card_item_id, card_title, started_at, worker, "
        "trigger_kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (project, agent, card_item_id, card_title, get_now_text(), worker, trigger_kind),
    )
    connection.commit()

    # Return output
    run_id = int(cursor.lastrowid or 0)
    return run_id


# Record how a run finished
def finish_run(connection: sqlite3.Connection, run_id: int, finish: RunFinish) -> None:
    """
    Record a run's end in the run log. Writes to the database.

    --- Arguments ---
    connection
        Open state database.
    run_id
        The run's ID from start_run.
    finish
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
            get_now_text(),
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


# Read one run out of its row
def build_run_record(row: sqlite3.Row) -> RunRecord:
    """Return a row of the runs table as a run."""
    run = RunRecord(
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
    return run


# List a project's most recent runs
def list_runs(connection: sqlite3.Connection, project: str, *, limit: int = 20) -> List[RunRecord]:
    """
    Return a project's most recent runs, newest first.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    limit
        Maximum number of runs.
    --- Returns ---
        The runs.
    """

    # Query rows
    rows = connection.execute(
        "SELECT * FROM runs WHERE project = ? ORDER BY id DESC LIMIT ?",
        (project, limit),
    ).fetchall()

    # Convert rows
    runs = [build_run_record(row) for row in rows]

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

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    since
        Time zone aware start of the window.
    worker
        Count only this team member's runs.
    --- Returns ---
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

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    card_item_id
        Board item ID of the card.
    --- Returns ---
        The newest run, or None.
    """

    # Query newest run on this card
    runs = list_runs(connection=connection, project=project, limit=200)
    runs_card = [run for run in runs if run.card_item_id == card_item_id]

    # Return output
    run_last = runs_card[0] if len(runs_card) > 0 else None
    return run_last


# List every project's runs since a time
def list_runs_since(connection: sqlite3.Connection, start: datetime) -> List[RunRecord]:
    """
    Return the runs of every project started at or after a time, newest first.

    --- Arguments ---
    connection
        Open state database.
    start
        Time zone aware start of the window.
    --- Returns ---
        The runs.
    """

    # Query rows (ISO strings in UTC compare correctly as text)
    start_text = start.astimezone(UTC).isoformat(timespec="seconds")
    rows = connection.execute("SELECT * FROM runs WHERE started_at >= ? ORDER BY id DESC", (start_text,)).fetchall()
    runs = [build_run_record(row) for row in rows]

    # Return output
    return runs


# List the runs on one card
def list_card_runs(
        connection: sqlite3.Connection,
        project: str,
        card_item_id: str,
        *,
        limit: int = 50,
    ) -> List[RunRecord]:
    """
    Return the most recent runs on one card, newest first.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    card_item_id
        Board item ID of the card.
    limit
        Maximum number of runs.
    --- Returns ---
        The runs.
    """

    # Query rows
    rows = connection.execute(
        "SELECT * FROM runs WHERE project = ? AND card_item_id = ? ORDER BY id DESC LIMIT ?",
        (project, card_item_id, limit),
    ).fetchall()
    runs = [build_run_record(row) for row in rows]

    # Return output
    return runs


# List a project's runs started in a time window
def list_runs_between(
    connection: sqlite3.Connection,
    project: str,
    start: datetime,
    end: datetime,
) -> List[RunRecord]:
    """
    Return a project's runs started at or after start and before end, oldest first.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    start
        Time zone aware start of the window.
    end
        Time zone aware end of the window.
    --- Returns ---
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


# Read when a project last finished a card's work: its latest done run, the manager's own runs excluded
def get_last_done_at(connection: sqlite3.Connection, project: str) -> datetime | None:
    """
    Return when the project last finished a card (its latest run that ended done), as a time zone aware datetime, or
    None if no card has finished.
    """

    # Find the latest finished card run
    row = connection.execute(
        "SELECT finished_at FROM runs WHERE project = ? AND outcome = 'done' AND card_item_id != ? "
        "AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1",
        (project, MANAGER_RUN_CARD),
    ).fetchone()

    # Return output
    if row is None:
        return None
    return datetime.fromisoformat(row["finished_at"]).astimezone(UTC)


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

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    card_item_id
        Board item ID of the card.
    outcome
        The outcome to count.
    --- Returns ---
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
        runs = list_runs(connection=connection, project="Animal Facts")
        assert len(runs) == 1 and runs[0].outcome == "progress" and runs[0].finished_at is not None
        assert runs[0].model == "claude-haiku-5-5"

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

        # When a project last finished a card: its latest done run, never the manager's own runs (its own database)
        with tempfile.TemporaryDirectory() as folder_done:
            done_db = open_state(db_path=Path(folder_done) / "state.db")
            assert get_last_done_at(connection=done_db, project=project) is None
            done_run = start_run(connection=done_db, project=project, agent="claude_code",
                                 card_item_id="I_2", card_title="Pick a fish")
            finish_run(connection=done_db, run_id=done_run, finish=RunFinish(
                session_ref=None, outcome="done", summary=None, question=None, error=None,
                input_tokens=None, output_tokens=None, cost_usd=None))
            manager_run = start_run(connection=done_db, project=project, agent="claude_code",
                                    card_item_id=MANAGER_RUN_CARD, card_title="Manager")
            finish_run(connection=done_db, run_id=manager_run, finish=RunFinish(
                session_ref=None, outcome="done", summary=None, question=None, error=None,
                input_tokens=None, output_tokens=None, cost_usd=None))
            done_db.execute("UPDATE runs SET finished_at = ? WHERE id = ?", ("2099-01-01T00:00:00+00:00", manager_run))
            done_db.commit()
            done_at = done_db.execute("SELECT finished_at FROM runs WHERE id = ?", (done_run,)).fetchone()[0]
            last_done = datetime.fromisoformat(done_at).astimezone(UTC)
            assert get_last_done_at(connection=done_db, project=project) == last_done
            done_db.close()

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

        # Runs can be listed by time window
        later = datetime.now(UTC) + timedelta(minutes=1)
        runs_today = list_runs_between(
            connection=connection,
            project=project,
            start=midnight,
            end=later,
        )
        assert len(runs_today) == 1

        # And across projects since a time, or for one card
        assert [run.run_id for run in list_runs_since(connection, midnight)] == [runs_today[0].run_id]
        assert list_runs_since(connection, later) == []
        card_id = runs_today[0].card_item_id
        assert list_card_runs(connection, project, card_id) == runs_today
        assert list_card_runs(connection, project, "no-such-card") == []
        connection.close()

    # A run's own cost is its session's total less the session's previous run's total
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

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
