# Documentation
"""
Questions

The questions a top-level agent asks a project's manager. The agent asks with the board command; the question is
stored for the manager and said in the project's channel; the manager's answer comes back to the asker as a
message, which starts another run, and the asker passes it on to the owner.

Loops are stopped here: a manager can't ask, a run with only answers to pass on can't ask, each project has one
open question at a time and a few a day, and a question unanswered for an hour gets one "not answered yet" notice.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import ProjectEntry, Registry

# Regular imports
from datetime import datetime, timedelta

# Local imports
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.messages import MESSAGE_ANSWER, MESSAGE_QUESTION, add_message, count_questions_since
from simplesoftwarefactory.state.messages import list_open_questions
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_LIMITED, list_runs
from simplesoftwarefactory.roles.board_actions import ROLE_MANAGER
from simplesoftwarefactory.posts import KIND_ASKED, get_channel_name


# ------------------------------------
# --- Constants
# ------------------------------------

# Limits on the questions to each project's manager
MAX_OPEN_QUESTIONS  = 1
QUESTIONS_PER_DAY   = 5
QUESTION_LATE_AFTER = timedelta(hours=1)

# How much of a question is quoted back
QUESTION_QUOTE_CHARS = 300

# How many minutes an age is told in before it is told in hours
AGE_MINUTES_UNTIL = 90


# ------------------------------------
# --- Functions
# ------------------------------------

# Say how long ago something happened
def format_age(then: str, *, now: datetime) -> str:
    """
    Return a stored time's age in words, such as "40 min" or "3 hours".

    --- Arguments ---
    then
        The stored time, as ISO 8601.
    now
        Time zone aware current time.
    --- Returns ---
        The age.
    """

    # Minutes while short, hours after
    n_minutes = max(0, int((now - datetime.fromisoformat(then)).total_seconds() // 60))
    age = f"{n_minutes} min" if n_minutes < AGE_MINUTES_UNTIL else f"{n_minutes // 60} hours"

    # Return output
    return age


# Ask a project's manager a question for a top-level agent
def ask_manager(
        connection: sqlite3.Connection,
        registry: Registry,
        entry: ProjectEntry,
        text: str,
        *,
        now: datetime,
        role: str | None,
        is_answers_only: bool,
        asker_name: str | None = None,
    ) -> int:
    """
    Store a top-level agent's question for a project's manager, and say so in the project's channel. The caller
    wakes the manager. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for the overseer's and the owner's names.
    entry
        The project whose manager is asked.
    text
        The question.
    now
        The time, for the daily limit.
    role
        The role that runs the command: a manager may not ask.
    is_answers_only
        True in a run that only passes on answers, which may not ask.
    asker_name
        The top-level agent asking, who gets the answer. None means the overseer.
    --- Returns ---
        The question's number.
    """

    # Check who asks, and when
    project_name = entry.project.name
    manager_name = entry.manager.name
    if registry.overseer is None:
        raise ValueError("The platform has no overseer to send the answer to.")
    if role == ROLE_MANAGER:
        raise ValueError("Managers can't ask questions with ask-manager; escalate instead.")
    if is_answers_only:
        raise ValueError(
            f"You can't ask a manager in a run that only passes on answers: tell {registry.owner}, and ask if they "
            f"want you to.",
        )
    if text.strip() == "":
        raise ValueError("The question is empty.")

    # Check the limits
    waiting = list_open_questions(connection=connection, project=project_name)
    if len(waiting) >= MAX_OPEN_QUESTIONS:
        raise ValueError(
            f"{manager_name} hasn't answered your question #{waiting[0].message_id} yet; wait for its answer "
            f"before asking another.",
        )
    n_asked = count_questions_since(connection=connection, project=project_name, since=now - timedelta(days=1))
    if n_asked >= QUESTIONS_PER_DAY:
        raise ValueError(
            f"You have asked {manager_name} {n_asked} questions in the last 24 hours, the most allowed; ask "
            f"{registry.owner} to talk to {manager_name} in #{get_channel_name(project_name=project_name)}.",
        )

    # Store the question and say so in the project's channel
    asker = asker_name if asker_name is not None else registry.overseer.name
    question_id = add_message(connection, project_name, text.strip(), kind=MESSAGE_QUESTION, asker=asker)
    if question_id is None:
        raise ValueError("The question could not be stored.")
    add_alert(
        connection,
        project_name,
        KIND_ASKED,
        f"Question for {manager_name} (#{question_id}): {text.strip()}",
        speaker=asker,
    )

    # Return output
    return question_id


# Tell a top-level agent about questions a manager is slow to answer
def queue_late_notices(connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> List[str]:
    """
    Queue the notice agent (the secretary when there is one, else the overseer) one message per question still
    unanswered after QUESTION_LATE_AFTER, once per question, saying who asked and whether the manager's last run
    hit its usage limit. Writes to the state store; the caller wakes the agent.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its projects and top-level agents.
    now
        Time zone aware current time.
    --- Returns ---
        One line per notice queued, for logs.
    """

    # Without an overseer, nobody asked; the notice goes to the secretary when there is one
    lines: List[str] = []
    reader = registry.daily_agent()
    if reader is None or registry.overseer is None:
        return lines

    # One notice per late question
    entries = {entry.project.name: entry for entry in registry.entries}
    for question in list_open_questions(connection=connection):
        if now - datetime.fromisoformat(question.received_at) < QUESTION_LATE_AFTER:
            continue
        entry = entries.get(question.project)
        manager_name = entry.manager.name if entry is not None else "The manager"

        # Say so when the manager is waiting for its usage limit
        runs = list_runs(connection=connection, project=question.project, limit=20)
        runs_manager = [run for run in runs if run.card_item_id == MANAGER_RUN_CARD]
        reason = ""
        if len(runs_manager) > 0 and runs_manager[0].outcome == OUTCOME_LIMITED:
            reason = " (its last run hit the usage limit)"

        # Queue the notice, once
        asker = question.asker or registry.overseer.name
        quote = question.text.strip()[:QUESTION_QUOTE_CHARS]
        age = format_age(question.received_at, now=now)
        message_id = add_message(
            connection,
            reader.name,
            (
                f"{manager_name} ({question.project}) hasn't answered {asker}'s question #{question.message_id} "
                f"(\"{quote}\") yet, asked {age} ago{reason}. Its answer will still come to {asker}."
            ),
            kind=MESSAGE_ANSWER,
            reply_to=question.message_id,
            source_ref=f"late:{question.message_id}",
        )
        if message_id is not None:
            lines.append(f"{reader.name}: told question #{question.message_id} is late")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Asks, limits and chases questions in a temporary state store."""

    # Import test tools
    import tempfile
    from datetime import UTC
    from pathlib import Path
    import pytest
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.roles.board_actions import ROLE_OVERSEER
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.messages import get_question_asker, list_pending_messages, mark_messages_consumed
    from simplesoftwarefactory.state.runs import RunFinish, finish_run, start_run
    from simplesoftwarefactory.state.store import open_state

    # An age is told in minutes, then hours
    noon = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)
    assert format_age("2026-11-25T13:20:00+00:00", now=noon) == "40 min"
    assert format_age("2026-11-25T11:00:00+00:00", now=noon) == "3 hours"

    # Two projects under an overseer
    def make_entry(name: str, manager_name: str) -> ProjectEntry:
        entry = ProjectEntry(
            project=Project(name=name, folder=Path("/tmp/x"), board_number=7, owner="Ada"),
            active=True,
            daily_cap=1,
            manager=Member(name=manager_name, agent=AGENT_CLAUDE_CODE),
            workers=[Member(name="CodeMonkey", agent=AGENT_QWEN_CODE)],
        )
        return entry
    entry = make_entry("Animal Facts", "Zookeeper")
    other = make_entry("Kids Books", "Librarian")
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    overseer = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    registry = Registry(dispatcher=dispatcher, entries=[entry, other], overseer=overseer)

    # Asking a manager: stored as a question, said in its channel as the asker, within the limits
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime.now(UTC)
        def ask(
                asked: ProjectEntry,
                text: str,
                *,
                role: str | None = None,
                is_answers_only: bool = False,
                platform: Registry = registry,
            ) -> int:
            return ask_manager(connection, platform, asked, text, now=now, role=role, is_answers_only=is_answers_only)
        question_id = ask(entry, " Is the tip ready? ", role=ROLE_OVERSEER)
        pending = list_pending_messages(connection=connection, project="Animal Facts")
        assert [(each.message_id, each.text, each.kind) for each in pending] == [
            (question_id, "Is the tip ready?", MESSAGE_QUESTION),
        ]
        alerts = list_unsent_alerts(connection=connection)
        assert [(row["kind"], row["speaker"], row["text"]) for row in alerts] == [
            (KIND_ASKED, "Overseer", f"Question for Zookeeper (#{question_id}): Is the tip ready?"),
        ]

        # Loop guards: a manager can't ask, nor can a run that only passes on answers
        with pytest.raises(ValueError):
            ask(other, "x", role=ROLE_MANAGER)
        with pytest.raises(ValueError):
            ask(other, "x", role=ROLE_OVERSEER, is_answers_only=True)
        with pytest.raises(ValueError):
            ask(other, "  ")
        with pytest.raises(ValueError):
            ask(other, "x", platform=Registry(dispatcher=dispatcher, entries=[entry]))

        # One open question per project at a time, but another project can be asked meanwhile
        with pytest.raises(ValueError):
            ask(entry, "Another?")
        ask(other, "Done?")

        # Once answered, the next question may be asked, up to five a day
        def answer_all() -> None:
            waiting = list_open_questions(connection=connection, project="Animal Facts")
            mark_messages_consumed(connection=connection, message_ids=[each.message_id for each in waiting])
            return
        for _ in range(QUESTIONS_PER_DAY - 1):
            answer_all()
            ask(entry, "More?")
        answer_all()
        with pytest.raises(ValueError, match="5 questions"):
            ask(entry, "Sixth?")

        # A manager that doesn't answer: one late notice per question, after an hour, saying when it is limited
        assert queue_late_notices(connection, registry, now=now) == []
        run_id = start_run(connection, "Kids Books", "claude_code:manager", MANAGER_RUN_CARD, "Manager")
        finish = RunFinish(
            session_ref=None,
            outcome=OUTCOME_LIMITED,
            summary=None,
            question=None,
            error=None,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
        )
        finish_run(connection=connection, run_id=run_id, finish=finish)
        later = now + timedelta(hours=2)
        assert len(queue_late_notices(connection, registry, now=later)) == 1
        assert queue_late_notices(connection, registry, now=later) == []
        notices = list_pending_messages(connection=connection, project="Overseer")
        assert len(notices) == 1 and notices[0].kind == MESSAGE_ANSWER
        assert notices[0].text.startswith("Librarian (Kids Books) hasn't answered Overseer's question")
        assert "(its last run hit the usage limit)" in notices[0].text
        connection.close()

    # A question the secretary asks is answered to the secretary, and its late notice goes to the secretary
    secretary = Member(name="Secretary", agent=AGENT_CLAUDE_CODE, model="haiku")
    registry_pair = Registry(dispatcher=dispatcher, entries=[entry, other], overseer=overseer, secretary=secretary)
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime.now(UTC)
        question_id = ask_manager(
            connection,
            registry_pair,
            entry,
            "Is the seed order in?",
            now=now,
            role=None,
            is_answers_only=False,
            asker_name="Secretary",
        )
        assert list_open_questions(connection=connection)[0].asker == "Secretary"
        assert get_question_asker(connection=connection, message_id=question_id) == "Secretary"
        assert queue_late_notices(connection, registry_pair, now=now + timedelta(hours=2)) == [
            f"Secretary: told question #{question_id} is late",
        ]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
