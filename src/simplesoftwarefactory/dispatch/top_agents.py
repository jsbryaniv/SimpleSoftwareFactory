# Documentation
"""
Dispatch Top Agents

The part of a cycle that is for the platform's top-level agents, the overseer and the optional secretary: the daily
update each working morning, the overseer's monthly review on the first workday of each month, notices of
questions a manager is slow to answer, the reminders that are due, and a run for each agent with messages waiting.
Reminders, notices and waiting messages are handled at any hour.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry

# Local imports
from simplesoftwarefactory.state.messages import list_pending_messages
from simplesoftwarefactory.dispatch.decide import is_working_hours
from simplesoftwarefactory.roles.overseer import request_daily_update, request_monthly_review
from simplesoftwarefactory.roles.questions import queue_late_notices
from simplesoftwarefactory.roles.reminders import fire_reminders


# ------------------------------------
# --- Functions
# ------------------------------------

# Keep the top-level agents supplied with what a cycle owes them
def keep_top_agents_current(
        connection: sqlite3.Connection,
        registry: Registry,
        now: datetime,
        *,
        start_top_agent: Callable[[str], Any],
        is_any_time: bool = False,
    ) -> List[str]:
    """
    Queue what is due for the top-level agents, and start each one that has messages waiting. Writes to the state
    store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its top-level agents and working hours.
    now
        Time zone aware current time.
    start_top_agent
        Starts a top-level agent, by its name, normally as a separate process.
    is_any_time
        True to act as if inside working hours, for runs made by hand.
    --- Returns ---
        One line per thing that happened.
    """

    # Without an overseer there are no top-level agents
    lines: List[str] = []
    reader = registry.daily_agent()
    if registry.overseer is None or reader is None:
        return lines

    # The scheduled requests wait for working hours
    if is_any_time or is_working_hours(now=now, dispatcher=registry.dispatcher):
        if request_daily_update(connection, registry, now=now):
            lines.append(f"{reader.name}: daily update requested")
        if request_monthly_review(connection, registry, now=now):
            lines.append(f"{registry.overseer.name}: monthly review requested")

    # Late notices and due reminders come at any hour
    lines += queue_late_notices(connection, registry, now=now)
    lines += fire_reminders(connection, registry, now=now)

    # Start each agent that has something to answer
    for agent in registry.top_agents():
        if len(list_pending_messages(connection=connection, project=agent.name)) > 0:
            start_top_agent(agent.name)
            lines.append(f"{agent.name}: started for waiting messages")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs the top-level agents' part of a cycle on a temporary state store."""

    # Import test tools
    import tempfile
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member
    from simplesoftwarefactory.registry import DispatcherSettings, Registry
    from simplesoftwarefactory.state.reminders import add_reminder
    from simplesoftwarefactory.state.store import open_state

    # A platform working 07:00 to 21:00 UTC, with an overseer and a secretary
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    overseer = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    secretary = Member(name="Secretary", agent=AGENT_CLAUDE_CODE)
    registry = Registry(dispatcher=dispatcher, entries=[], overseer=overseer, secretary=secretary)
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        started: List[str] = []

        # No overseer: nothing happens
        nobody = Registry(dispatcher=dispatcher, entries=[])
        night = datetime(2027, 1, 1, 3, 0, tzinfo=UTC)
        assert keep_top_agents_current(connection, nobody, night, start_top_agent=started.append) == []

        # At night a due reminder still fires and wakes its agent, but nothing scheduled is requested
        add_reminder(connection=connection, text="Check the mail", at=night - timedelta(minutes=1))
        lines = keep_top_agents_current(connection, registry, night, start_top_agent=started.append)
        assert lines == ["Overseer: reminder #1 fired, done", "Overseer: started for waiting messages"]
        assert started == ["Overseer"]

        # In working hours on the first workday: the daily update for the secretary, the review for the overseer
        started.clear()
        morning = datetime(2027, 1, 1, 8, 0, tzinfo=UTC)
        lines = keep_top_agents_current(connection, registry, morning, start_top_agent=started.append)
        assert lines == [
            "Secretary: daily update requested",
            "Overseer: monthly review requested",
            "Overseer: started for waiting messages",
            "Secretary: started for waiting messages",
        ]
        assert started == ["Overseer", "Secretary"]

        # A run made by hand ignores the hours, and nothing is requested twice
        lines = keep_top_agents_current(connection, registry, night, start_top_agent=started.append, is_any_time=True)
        assert lines == ["Overseer: started for waiting messages", "Secretary: started for waiting messages"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
