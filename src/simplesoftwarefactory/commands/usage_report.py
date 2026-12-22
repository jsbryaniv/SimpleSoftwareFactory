# Documentation
"""
Usage Report

Breaks the run log's usage down by role (worker, manager, overseer) and by what started each run,
over an optional date window. Offline: it reads the state database and, with --transcripts, the
Claude Code transcripts on this machine, and writes nothing.

Own cost is each run's share of its session's cost (runs.own_cost_usd). The logged cost is what
the runs table holds as cost_usd, which is the session's running total, so summing it over runs
counts a session again for every run in it; the report shows both so the gap is visible.

Token breakdowns (fresh, cache write, cache read) exist only for runs logged since they were
added; the report says how many runs in the window have them.

With --transcripts, the report also totals the transcripts' input and output tokens for the same
window (each message counted once, by message ID) and says how far the run log's input differs.

Usage:
    python -m simplesoftwarefactory.commands.usage_report
    python -m simplesoftwarefactory.commands.usage_report --since 2026-11-26 --until 2026-12-01
    python -m simplesoftwarefactory.commands.usage_report --transcripts
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Dict, Sequence, Tuple

# Regular imports
import re
import json
import sqlite3
import argparse
from pathlib import Path
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_LIMITED, RunFinish, TRIGGER_CARD, TRIGGER_DAILY
from simplesoftwarefactory.state.runs import TRIGGER_MESSAGE, finish_run, start_run
from simplesoftwarefactory.state.store import DEFAULT_DB_PATH, open_state
from simplesoftwarefactory.projects import ROLE_MANAGER, ROLE_OVERSEER, ROLE_WORKER


# ------------------------------------
# --- Constants
# ------------------------------------

# The title the overseer's runs carry (see overseer.run_overseer)
OVERSEER_TITLE = "Overseer"

# Where Claude Code keeps transcripts, and the folder-name prefix for this platform's state
TRANSCRIPTS_ROOT = Path.home() / ".claude" / "projects"
PLATFORM_STATE = Path.home() / ".local" / "state" / "simplesoftwarefactory"
PLATFORM_FOLDER = re.sub(r"[/.]", "-", str(PLATFORM_STATE))


# ------------------------------------
# --- Data structures
# ------------------------------------

# Usage totals for a group of runs
@dataclass
class Totals:
    """
    Usage totals for one group of runs.

    --- Attributes ---
    runs
        Runs in the group.
    limited
        Runs refused by a usage limit.
    input_tokens
        All input tokens (fresh, cache writes and cache reads), from every agent.
    claude_input_tokens
        The input tokens of Claude Code runs only: what the transcripts can be compared with.
    fresh_tokens, write_tokens, read_tokens : int
        The input tokens by kind, over the runs that recorded the breakdown.
    breakdown_runs
        Runs in the group that recorded the breakdown.
    output_tokens
        Output tokens.
    own_cost_usd
        The group's own cost: each run's share of its session's cost.
    logged_cost_usd
        The sum of cost_usd as logged. Overcounts, since cost_usd is each session's running total.
    """

    runs             : int = 0
    limited          : int = 0
    input_tokens     : int = 0
    claude_input_tokens : int = 0
    fresh_tokens     : int = 0
    write_tokens     : int = 0
    read_tokens      : int = 0
    breakdown_runs   : int = 0
    output_tokens    : int = 0
    own_cost_usd     : float = 0.0
    logged_cost_usd  : float = 0.0

    # Add one run row to the totals
    def add(self, row: sqlite3.Row) -> None:
        """Add one row of the runs table."""
        self.runs += 1
        self.limited += 1 if row["outcome"] == OUTCOME_LIMITED else 0
        self.input_tokens += row["input_tokens"] or 0
        if str(row["agent"]).startswith("claude_code"):
            self.claude_input_tokens += row["input_tokens"] or 0
        self.output_tokens += row["output_tokens"] or 0
        self.own_cost_usd += row["own_cost_usd"] or 0.0
        self.logged_cost_usd += row["cost_usd"] or 0.0
        if row["fresh_input_tokens"] is not None:
            self.breakdown_runs += 1
            self.fresh_tokens += row["fresh_input_tokens"]
            self.write_tokens += row["cache_write_tokens"] or 0
            self.read_tokens += row["cache_read_tokens"] or 0


# Transcript totals for one window
@dataclass
class TranscriptTotals:
    """
    Token totals from the transcripts in a window.

    --- Attributes ---
    messages
        Assistant messages with usage, each counted once.
    input_tokens
        Fresh, cache write and cache read input tokens together.
    output_tokens
        Output tokens.
    """

    messages      : int = 0
    input_tokens  : int = 0
    output_tokens : int = 0


# ------------------------------------
# --- Functions
# ------------------------------------

# Say which role a run belongs to
def role_of(row: sqlite3.Row) -> str:
    """Return the role of a run: a worker's card run, or a manager's or the overseer's run."""
    if row["card_item_id"] != MANAGER_RUN_CARD:
        return ROLE_WORKER
    if row["card_title"] == OVERSEER_TITLE:
        return ROLE_OVERSEER
    return ROLE_MANAGER


# Total the run log in a window, by role and by trigger
def summarize_runs(
        connection: sqlite3.Connection,
        *,
        since: str | None = None,
        until: str | None = None,
    ) -> Tuple[Dict[str, Totals], Dict[str, Totals]]:
    """
    Total the runs started in the window, by role and by trigger. since is inclusive and until
    exclusive, as dates (YYYY-MM-DD) or ISO times.

    --- Returns ---
        Totals by role, and totals by trigger kind (runs from before triggers say "unknown").
    """

    # Query the window
    clauses, values = [], []
    if since is not None:
        clauses.append("started_at >= ?")
        values.append(since)
    if until is not None:
        clauses.append("started_at < ?")
        values.append(until)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = connection.execute(f"SELECT * FROM runs {where} ORDER BY id", values).fetchall()

    # Group the rows
    by_role: Dict[str, Totals] = {}
    by_trigger: Dict[str, Totals] = {}
    for row in rows:
        by_role.setdefault(role_of(row), Totals()).add(row)
        by_trigger.setdefault(row["trigger_kind"] or "unknown", Totals()).add(row)
    return by_role, by_trigger


# Total the transcripts' tokens in a window
def summarize_transcripts(
        root: Path = TRANSCRIPTS_ROOT,
        *,
        since: str | None = None,
        until: str | None = None,
    ) -> TranscriptTotals:
    """
    Total the input and output tokens of every platform transcript in the window. Each message is
    counted once, by its message ID, since a message can be written more than once.
    """

    totals = TranscriptTotals()
    seen: set[str] = set()
    for folder in sorted(root.glob(f"{PLATFORM_FOLDER}-*")):
        for path in folder.glob("**/*.jsonl"):
            for line in path.read_text(errors="replace").splitlines():
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                message = entry.get("message") or {}
                usage = message.get("usage")
                message_id = message.get("id")
                if entry.get("type") != "assistant" or not usage or not message_id:
                    continue
                if message_id in seen:
                    continue
                day = str(entry.get("timestamp") or "")[:10]
                if (since is not None and day < since) or (until is not None and day >= until):
                    continue
                seen.add(message_id)
                totals.messages += 1
                totals.input_tokens += sum(int(usage.get(kind) or 0) for kind in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                totals.output_tokens += int(usage.get("output_tokens") or 0)
    return totals


# Lay out one group of totals as a line
def format_totals(label: str, totals: Totals) -> str:
    """Return one table line for a group of runs."""
    return (f"{label:<12} {totals.runs:>5} {totals.limited:>7} "
            f"{totals.input_tokens / 1e6:>9.2f}M {totals.output_tokens / 1e6:>8.2f}M "
            f"{totals.own_cost_usd:>10.2f} {totals.logged_cost_usd:>11.2f}")


# Lay out the whole report
def format_report(
        by_role: Dict[str, Totals],
        by_trigger: Dict[str, Totals],
        *,
        transcripts: TranscriptTotals | None = None,
    ) -> str:
    """Return the report as text: a table by role, one by trigger, and the transcript check."""

    header = (f"{'':<12} {'runs':>5} {'limited':>7} {'input':>10} {'output':>9} "
              f"{'own $':>10} {'logged $':>11}")
    lines = ["By role", header]
    lines += [format_totals(role, by_role[role]) for role in sorted(by_role)]
    lines += ["", "By trigger", header]
    lines += [format_totals(kind, by_trigger[kind]) for kind in sorted(by_trigger)]

    # Breakdown coverage, over every role
    total = Totals()
    for group in by_role.values():
        total.runs += group.runs
        total.fresh_tokens += group.fresh_tokens
        total.write_tokens += group.write_tokens
        total.read_tokens += group.read_tokens
        total.breakdown_runs += group.breakdown_runs
    lines += ["", f"Input breakdown ({total.breakdown_runs} of {total.runs} runs): "
              f"fresh {total.fresh_tokens / 1e6:.2f}M, "
              f"cache write {total.write_tokens / 1e6:.2f}M, "
              f"cache read {total.read_tokens / 1e6:.2f}M"]

    # The transcript check, if asked for
    if transcripts is not None:
        runs_input = sum(group.claude_input_tokens for group in by_role.values())
        gap = (runs_input - transcripts.input_tokens) / transcripts.input_tokens * 100 \
            if transcripts.input_tokens > 0 else 0.0
        lines += [f"Transcripts: {transcripts.messages} messages, input "
                  f"{transcripts.input_tokens / 1e6:.2f}M, "
                  f"output {transcripts.output_tokens / 1e6:.2f}M",
                  f"Claude run log input vs transcripts: {gap:+.1f}%"]
    return "\n".join(lines)


# Open the state database read-only, for the report
def open_read_only(db_path: Path) -> sqlite3.Connection:
    """
    Open the state database without writing to it. The platform adds the columns this report
    needs the first time it opens the database; if it has not yet, say so instead of failing.
    """

    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    columns = [row["name"] for row in connection.execute("PRAGMA table_info(runs)")]
    if "own_cost_usd" not in columns:
        connection.close()
        raise SystemExit(f"{db_path} has no own-cost columns yet. The platform adds them the "
                         f"first time it runs; run it once, then try again.")
    return connection


# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """Entrypoint for this script."""
    parser = argparse.ArgumentParser(description="Break usage down by role and trigger.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="State database to read.")
    parser.add_argument("--since", help="First date to include, YYYY-MM-DD.")
    parser.add_argument("--until", help="Date to stop before, YYYY-MM-DD (not included).")
    parser.add_argument(
        "--transcripts",
        action="store_true",
        help="Also total the Claude Code transcripts for the same window.",
    )
    arguments = parser.parse_args(arguments_line)
    connection = open_read_only(db_path=arguments.db)
    by_role, by_trigger = summarize_runs(connection=connection, since=arguments.since, until=arguments.until)
    transcripts = (summarize_transcripts(since=arguments.since, until=arguments.until)
                   if arguments.transcripts else None)
    connection.close()
    print(format_report(by_role, by_trigger, transcripts=transcripts))
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Uses a temporary database and transcript folder."""

    # Local imports used only by the test
    import tempfile

    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        connection = open_state(db_path=folder / "state.db")

        # A worker run, a manager run, and an overseer run; the worker's session has two runs
        def finish(
                agent: str,
                card: str,
                title: str,
                worker: str,
                session: str,
                total: float,
                trigger: str,
                tokens: Tuple[int, int, int, int],
            ) -> None:
            run_id = start_run(
                connection=connection,
                project="P",
                agent=agent,
                card_item_id=card,
                card_title=title,
                worker=worker,
                trigger_kind=trigger,
            )
            finish_run(connection=connection, run_id=run_id, finish=RunFinish(
                session_ref=session,
                outcome="done",
                summary=None,
                question=None,
                error=None,
                input_tokens=tokens[0],
                output_tokens=tokens[1],
                cost_usd=total,
                model=None,
                fresh_input_tokens=tokens[2],
                cache_write_tokens=tokens[3],
                cache_read_tokens=tokens[0] - tokens[2] - tokens[3],
            ))
        finish("claude_code:W", "I_1", "Card", "W", "w-1", 1.0, TRIGGER_CARD, (100, 10, 10, 20))
        finish("claude_code:W", "I_1", "Card", "W", "w-1", 3.0, TRIGGER_CARD, (200, 20, 20, 30))
        finish("claude_code:M", MANAGER_RUN_CARD, "Manager", "M", "m-1", 2.0, TRIGGER_MESSAGE, (50, 5, 5, 0))
        finish("claude_code:O", MANAGER_RUN_CARD, OVERSEER_TITLE, "O", "o-1", 0.5, TRIGGER_DAILY, (40, 4, 4, 0))
        finish("qwen_code", "I_2", "Card", "Q", "q-1", 0.0, TRIGGER_CARD, (1000, 0, 1000, 0))
        by_role, by_trigger = summarize_runs(connection=connection)
        read_only = open_read_only(db_path=folder / "state.db")
        assert summarize_runs(connection=read_only) == (by_role, by_trigger)
        read_only.close()

        # Roles and triggers group the runs; own cost is the session's share, not the logged total
        assert by_role[ROLE_WORKER].runs == 3 and by_role[ROLE_MANAGER].runs == 1
        assert by_role[ROLE_OVERSEER].runs == 1
        assert by_role[ROLE_WORKER].own_cost_usd == 3.0
        assert by_role[ROLE_WORKER].logged_cost_usd == 4.0
        assert by_role[ROLE_WORKER].input_tokens == 1300
        assert by_role[ROLE_WORKER].claude_input_tokens == 300  # The Qwen run is not Claude's
        assert by_role[ROLE_WORKER].breakdown_runs == 3
        assert (by_trigger[TRIGGER_CARD].runs, by_trigger[TRIGGER_DAILY].runs) == (3, 1)

        # A date window keeps the runs started in it (and nothing before it)
        later, _ = summarize_runs(connection=connection, since="2999-01-01")
        assert later == {}

        # Transcripts: a message written twice counts once, and messages without usage don't count
        transcripts_root = folder / "transcripts"
        transcript_folder = transcripts_root / f"{PLATFORM_FOLDER}-workers-x"
        transcript_folder.mkdir(parents=True)
        message = {"id": "msg_1", "usage": {"input_tokens": 3, "cache_read_input_tokens": 7,
                                             "output_tokens": 2}}
        lines = [{"type": "assistant", "timestamp": "2026-11-30T10:00:00Z", "message": message},
                 {"type": "assistant", "timestamp": "2026-11-30T10:00:01Z", "message": message},
                 {"type": "user", "timestamp": "2026-11-30T10:00:02Z", "message": {}}]
        (transcript_folder / "a.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n")
        totals = summarize_transcripts(transcripts_root, since="2026-11-30", until="2026-12-01")
        assert (totals.messages, totals.input_tokens, totals.output_tokens) == (1, 10, 2)
        outside = summarize_transcripts(transcripts_root, since="2026-12-01")
        assert outside.messages == 0

        # The report names each role, the trigger, the breakdown and the transcript check
        text = format_report(by_role, by_trigger, transcripts=totals)
        assert "By role" in text and "By trigger" in text
        assert "Input breakdown (5 of 5 runs)" in text
        assert "Claude run log input vs transcripts:" in text
        assert f"{totals.input_tokens / 1e6:.2f}M" in text
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return


# Run main when executed directly
if __name__ == "__main__":
    main()
