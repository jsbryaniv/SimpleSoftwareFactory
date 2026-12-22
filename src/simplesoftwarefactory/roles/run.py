# Documentation
"""
Role Run

The one path every team member's run takes, whatever its role: a worker on a card, a manager on its messages, the
overseer on hers. A run resumes the member's live session or starts one, is logged as started, runs the member's
agent tool through the agents router, keeps or retires the session by what the tool reported, and is logged as
finished once its role has read what the agent wrote.

A role decides what the agent is asked and what its answer means; this module does the rest the same way for all.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.accounts import Account
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.state.sessions import SessionRecord
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.datatypes.runs import AgentRun

# Regular imports
from dataclasses import dataclass
from datetime import UTC, datetime

# Local imports
from simplesoftwarefactory.agents.core import run_agent
from simplesoftwarefactory.state.alerts import add_alert, has_alert_since
from simplesoftwarefactory.state.runs import OUTCOME_CONTEXT_FULL, OUTCOME_LIMITED, OUTCOME_TIMED_OUT
from simplesoftwarefactory.state.runs import RunFinish, finish_run, start_run
from simplesoftwarefactory.state.sessions import retire_session, save_session
from simplesoftwarefactory.posts import KIND_MANAGER_LIMITED
from simplesoftwarefactory.usage_limits import format_reset, get_limit_since, record_limit


# ------------------------------------
# --- Constants
# ------------------------------------

# The variable that tells the board command which role runs it
ROLE_VARIABLE = "SIMPLESF_ROLE"

# How many characters of a reply are kept as a run's summary in the run log
SUMMARY_CHARS = 500


# ------------------------------------
# --- Classes
# ------------------------------------

# One run of a team member's agent
@dataclass(frozen=True, kw_only=True)
class MemberRun:
    """
    A run that the agent has finished and the run log has not yet.

    --- Attributes ---
    run_id
        The run's ID in the run log.
    agent
        What the agent tool reported.
    is_resumed
        True if the run resumed an existing session.
    """

    run_id     : int
    agent      : AgentRun
    is_resumed : bool


# ------------------------------------
# --- Functions
# ------------------------------------

# Name the platform as the author of an agent's commits
def get_identity_environment(author: Identity, *, role: str | None = None) -> Dict[str, str]:
    """
    Return the variables that make an agent's own commits the platform's, and tell the board command its role.

    --- Arguments ---
    author
        Who commits are made as.
    role
        The role the agent runs in, for the board command. None leaves it unsaid.
    --- Returns ---
        The variables to add to the agent's environment.
    """

    # Name the author and the committer
    environment = {
        "GIT_AUTHOR_NAME"     : author.name,
        "GIT_AUTHOR_EMAIL"    : author.email,
        "GIT_COMMITTER_NAME"  : author.name,
        "GIT_COMMITTER_EMAIL" : author.email,
    }
    if role is not None:
        environment[ROLE_VARIABLE] = role

    # Return output
    return environment


# Run a team member's agent once
def run_member(
        connection: sqlite3.Connection,
        member: Member,
        folder: Path,
        prompt: str,
        *,
        project_name: str,
        session_key: str,
        session: SessionRecord | None,
        card_id: str,
        card_title: str,
        trigger_kind: str,
        timeout_seconds: float,
        timezone: str = "UTC",
        is_sandboxed: bool = True,
        forge_token: str | None = None,
        environment: Mapping[str, str] | None = None,
        logged_as: str | None = None,
        run: Callable[..., AgentRun] = run_agent,
    ) -> MemberRun:
    """
    Log a run as started, run the member's agent tool on the prompt, and keep or retire its session. Starts the
    agent and writes to the state store. The caller finishes the run in the log with `finish_member_run`.

    --- Arguments ---
    connection
        Open state database.
    member
        The team member, whose tool, model and account are used.
    folder
        The folder the agent works in.
    prompt
        The task.
    project_name
        The project the run is logged under: a project, or a top-level agent's own name.
    session_key
        The name the member's session is kept under in that project.
    session
        The live session to resume, or None to start one.
    card_id
        The card the run is for, or the marker for a run without one.
    card_title
        What the run log shows the run was about.
    trigger_kind
        What started the run.
    timeout_seconds
        The run's time limit.
    timezone
        The time zone a usage limit's reset time is read in.
    is_sandboxed
        True to run contained, as workers do. False runs with the machine's access.
    forge_token
        A forge token for an uncontained run, so it can act on the forge.
    environment
        Variables to add to the agent's environment.
    logged_as
        The agent name the run log shows. None shows the session's name.
    run
        Runs an agent tool. Replaced in tests.
    --- Returns ---
        The run, with what the agent tool reported.
    """

    # Log the run as started
    session_ref = session.session_ref if session is not None else None
    run_id = start_run(
        connection,
        project_name,
        logged_as if logged_as is not None else session_key,
        card_id,
        card_title,
        worker=member.name,
        trigger_kind=trigger_kind,
    )

    # Run the agent tool; a member's effort is passed only when it sets one, since only Claude Code takes it
    effort_options = {"effort": member.effort} if member.effort is not None else {}
    agent = run(
        folder,
        prompt,
        engine=member.agent,
        session_ref=session_ref,
        timeout_seconds=timeout_seconds,
        model=member.model,
        account=member.get_account(),
        compact_at=member.get_compact_at(),
        is_sandboxed=is_sandboxed,
        forge_token=forge_token,
        timezone=timezone,
        environment=environment,
        **effort_options,
    )

    # A full session is never resumed, so it is not kept; a lost one is retired; a new one is saved
    if agent.is_context_full:
        if session is not None:
            retire_session(connection=connection, session_id=session.session_id, reason="context full")
    elif agent.is_session_lost and session is not None:
        retire_session(connection=connection, session_id=session.session_id, reason="could not resume")
    elif agent.session_ref is not None and agent.session_ref != session_ref:
        save_session(
            connection,
            project_name,
            session_key,
            agent.session_ref,
            card_item_id=card_id,
        )

    # Assemble the run
    member_run = MemberRun(run_id=run_id, agent=agent, is_resumed=session_ref is not None)

    # Return output
    return member_run


# Log a run as finished
def finish_member_run(
        connection: sqlite3.Connection,
        member_run: MemberRun,
        *,
        outcome_name: str,
        summary: str | None = None,
        question: str | None = None,
        error: str | None = None,
    ) -> str:
    """
    Record how a run ended in the run log, with what it spent. A run the agent tool stopped is recorded as that,
    whatever the role made of it: a usage limit, the time limit, or a full context. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    member_run
        The run.
    outcome_name
        How the role says the run ended.
    summary
        What the run did, in a few words.
    question
        The question the run asked, if it asked one.
    error
        Why the run failed, if it did.
    --- Returns ---
        The outcome recorded.
    """

    # What the agent tool reported wins over what the role read
    agent = member_run.agent
    if agent.is_limited:
        outcome_name = OUTCOME_LIMITED
    elif agent.is_timed_out:
        outcome_name = OUTCOME_TIMED_OUT
    elif agent.is_context_full:
        outcome_name = OUTCOME_CONTEXT_FULL

    # Record it with what the run spent
    finish = RunFinish(
        session_ref=agent.session_ref,
        outcome=outcome_name,
        summary=summary[:SUMMARY_CHARS] if summary is not None else None,
        question=question,
        error=error,
        input_tokens=agent.input_tokens,
        output_tokens=agent.output_tokens,
        cost_usd=agent.cost_usd,
        model=agent.model,
        fresh_input_tokens=agent.fresh_input_tokens,
        cache_write_tokens=agent.cache_write_tokens,
        cache_read_tokens=agent.cache_read_tokens,
    )
    finish_run(connection=connection, run_id=member_run.run_id, finish=finish)

    # Return output
    return outcome_name


# Tell the owner their message waits for a usage limit
def tell_limited(
        connection: sqlite3.Connection,
        project_name: str,
        until: datetime,
        timezone: str,
        *,
        messages: List[PendingMessage],
        since: datetime | None,
        speaker: str | None = None,
    ) -> bool:
    """
    Post that the owner's messages wait until the limit resets. Only if one of the waiting messages is the owner's
    own, since an agent's wait quietly, and once per limit per channel. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The channel's project, or a top-level agent's name.
    until
        When the limit resets.
    timezone
        The time zone the reset is told in.
    messages
        The messages that wait.
    since
        When the limit started, so it is told once.
    speaker
        Who the post is made as. None posts as the project's manager.
    --- Returns ---
        True if it was posted.
    """

    # Agents' messages wait quietly, and one limit is told once
    now = datetime.now(UTC)
    if not any(message.kind is None for message in messages):
        return False
    is_told = has_alert_since(
        connection=connection,
        project=project_name,
        kind=KIND_MANAGER_LIMITED,
        card_item_id=None,
        since=since if since is not None else now,
    )
    if is_told:
        return False

    # Say when the reply will come
    when = format_reset(until=until, now=now, timezone=timezone)
    add_alert(
        connection=connection,
        project=project_name,
        kind=KIND_MANAGER_LIMITED,
        speaker=speaker,
        text=(
            f"My account can't run right now (a usage limit, or its sign-in ran out), so I can't answer yet. Your "
            f"message is saved, and I'll reply by myself once it works again; the next try is at {when}."
        ),
    )

    # Return output
    return True


# Hold an account whose run hit its usage limit, and say so
def hold_limited_run(
        connection: sqlite3.Connection,
        member_run: MemberRun,
        account: Account,
        *,
        project_name: str,
        timezone: str,
        messages: List[PendingMessage],
        speaker: str | None = None,
    ) -> datetime:
    """
    Record a run that a usage limit refused, hold the account until the limit resets, and tell the owner their
    message waits. The messages stay queued for the next run. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    member_run
        The run the limit refused.
    account
        The account that is limited.
    project_name
        The channel's project, or a top-level agent's name.
    timezone
        The time zone the reset is read and told in.
    messages
        The messages that wait.
    speaker
        Who the post is made as. None posts as the project's manager.
    --- Returns ---
        When the limit resets.
    """

    # Record the run and hold the account
    error = member_run.agent.error
    finish_member_run(connection, member_run, outcome_name=OUTCOME_LIMITED, error=error)
    until = record_limit(connection=connection, account=account, error=error, now=datetime.now(UTC), timezone=timezone)

    # Tell the owner once
    tell_limited(
        connection,
        project_name,
        until,
        timezone,
        messages=messages,
        since=get_limit_since(connection=connection, account=account),
        speaker=speaker,
    )

    # Return output
    return until


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs a scripted agent, so no real agent runs."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member
    from simplesoftwarefactory.posts import KIND_USAGE_LIMIT
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.messages import add_message, list_pending_messages
    from simplesoftwarefactory.state.runs import TRIGGER_MESSAGE, list_runs
    from simplesoftwarefactory.state.sessions import get_live_session
    from simplesoftwarefactory.agents.engines.memory import MemoryAgent, MemoryStep
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.datatypes.runs import AgentRun

    # The identity reaches the agent as variables, with its role when given
    author = Identity(name="bot", email="bot@example.com")
    environment = get_identity_environment(author, role="manager")
    assert environment["GIT_COMMITTER_EMAIL"] == "bot@example.com" and environment[ROLE_VARIABLE] == "manager"
    assert ROLE_VARIABLE not in get_identity_environment(author)

    # A scripted agent stands in for the member's tool
    script = MemoryAgent(steps=[
        MemoryStep(run=AgentRun(input_tokens=100, output_tokens=10, cost_usd=0.01)),
        MemoryStep(),
        MemoryStep(run=AgentRun(is_session_lost=True, error="No conversation found")),
        MemoryStep(run=AgentRun(is_context_full=True, error="Prompt is too long")),
        MemoryStep(run=AgentRun(is_limited=True, error="You have hit your usage limit")),
    ])
    def run_scripted(folder_run: Path, prompt: str, *, engine: str, **options: object) -> AgentRun:
        assert engine == AGENT_CLAUDE_CODE
        return run_agent(folder_run, prompt, engine="memory", store=script, **options)  # type: ignore[arg-type]
    member = Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE)
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        connection = open_state(db_path=folder / "state.db")
        def run_once() -> MemberRun:
            member_run = run_member(
                connection,
                member,
                folder,
                "Answer the owner.",
                project_name="Animal Facts",
                session_key="claude_code:manager",
                session=get_live_session(connection, "Animal Facts", "claude_code:manager"),
                card_id="manager",
                card_title="Manager",
                trigger_kind=TRIGGER_MESSAGE,
                timeout_seconds=60.0,
                is_sandboxed=False,
                environment=environment,
                run=run_scripted,
            )
            return member_run

        # A first run starts a session, which is saved; its spending reaches the run log
        first = run_once()
        assert not first.is_resumed and first.agent.session_ref is not None
        assert script.calls[0].environment == environment and not script.calls[0].is_sandboxed
        assert finish_member_run(connection, first, outcome_name="replied", summary="x" * 900) == "replied"
        logged = list_runs(connection=connection, project="Animal Facts")[0]
        assert (logged.outcome, logged.worker, logged.input_tokens) == ("replied", "Zookeeper", 100)
        assert logged.summary is not None and len(logged.summary) == SUMMARY_CHARS

        # The next run resumes it
        second = run_once()
        assert second.is_resumed and script.calls[1].session_ref == first.agent.session_ref

        # A session the tool cannot resume is retired, and so is one whose context is full
        run_once()
        assert get_live_session(connection, "Animal Facts", "claude_code:manager") is None
        run_once()
        fourth = run_once()
        assert finish_member_run(connection, fourth, outcome_name="failed") == OUTCOME_LIMITED

        # A limited run holds the account and tells the owner once that their message waits
        add_message(connection=connection, project="Animal Facts", text="How is it going?")
        messages = list_pending_messages(connection=connection, project="Animal Facts")
        for _ in range(2):
            hold_limited_run(
                connection,
                fourth,
                member.get_account(),
                project_name="Animal Facts",
                timezone="UTC",
                messages=messages,
            )
        kinds = [row["kind"] for row in list_unsent_alerts(connection=connection)]
        assert kinds.count(KIND_MANAGER_LIMITED) == 1 and KIND_USAGE_LIMIT in kinds
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
