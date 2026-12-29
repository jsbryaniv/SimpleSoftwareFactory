# Documentation
"""
Worker

Hands one card to one of a project's workers and reports what happened. It never moves cards: the dispatcher does
that from the report.

One run:
1. Choose the session. A worker keeps one session across cards by default, so it works with its history. A worker
   set to "per_card" resumes a session only while the card it was started on continues; a new card starts fresh
   from the charter, the card and its progress note. A fresh start can also be asked for.
2. Remove any old outcome file and build the task message. If the project declares checks, get the folder ready for
   them and say so in the message.
3. Run the agent; with checks, a watcher runs the ones the worker asks for meanwhile.
4. Check for real success: the agent finished cleanly and wrote a valid outcome file. Anything else is a failure,
   except three endings that keep the work and are reported as themselves: a usage limit, the time limit, and a
   full model context.
5. Record the run and its follow-ups in the state store.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.git_sync import OtherRepo
    from simplesoftwarefactory.outcome import Outcome
    from simplesoftwarefactory.checks.specs import CheckResult, CheckSpec
    from simplesoftwarefactory.roles.run import MemberRun
    from simplesoftwarefactory.state.sessions import SessionRecord
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.datatypes.runs import AgentRun

# Regular imports
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.agents.core import run_agent
from simplesoftwarefactory.checks.core import run_check
from simplesoftwarefactory.checks.exchange import CheckWatcher, prepare_exchange
from simplesoftwarefactory.checks.specs import DEFAULT_MAX_CHECKS, load_checks
from simplesoftwarefactory.state.follow_ups import add_follow_ups, list_follow_up_titles_for_card
from simplesoftwarefactory.state.runs import OUTCOME_FAILED, TRIGGER_CARD
from simplesoftwarefactory.state.sessions import get_live_session, retire_session
from simplesoftwarefactory.roles.run import finish_member_run, get_identity_environment, run_member
from simplesoftwarefactory.git_sync import ensure_local_exclude
from simplesoftwarefactory.outcome import OutcomeError, read_outcome_file
from simplesoftwarefactory.projects import SESSION_PER_CARD, get_outcome_path
from simplesoftwarefactory.roles.task_prompt import build_task_prompt


# ------------------------------------
# --- Constants
# ------------------------------------

# Default time limit for one run, in seconds
DEFAULT_TIMEOUT_SECONDS = 10800.0


# ------------------------------------
# --- Classes
# ------------------------------------

# What the caller learns from one run
@dataclass(frozen=True, kw_only=True)
class RunReport:
    """
    The result of handing a card to an agent once.

    --- Attributes ---
    run_id
        The run's ID in the run log.
    outcome
        The agent's outcome. None if the run failed.
    error
        Why the run failed. None if it succeeded.
    session_ref
        The session the run used.
    is_resumed
        True if the run resumed an existing session.
    is_limited
        True if the agent's usage limit was reached, so nothing was worked.
    is_timed_out
        True if the run was stopped by the time limit; its work is kept for the next run.
    is_context_full
        True if the run's session outgrew the model's context; the session is retired.
    """

    run_id          : int
    outcome         : Outcome | None
    error           : str | None
    session_ref     : str | None = None
    is_resumed      : bool = False
    is_limited      : bool = False
    is_timed_out    : bool = False
    is_context_full : bool = False


# ------------------------------------
# --- Functions
# ------------------------------------

# Name a worker's session in the session store
def get_session_key(member: Member) -> str:
    """Return the key a team member's session is stored under: its agent and its name."""
    key = f"{member.agent}:{member.name}"
    return key


# Choose the session a run resumes
def choose_session(
        connection: sqlite3.Connection,
        project_name: str,
        member: Member,
        card: Card,
        *,
        is_fresh: bool,
    ) -> SessionRecord | None:
    """
    Return the worker's live session if this run should resume it. A fresh start retires it; so does a new card for
    a worker that keeps one session per card. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The project the session belongs to.
    member
        The worker.
    card
        The card about to be run.
    is_fresh
        True to start from the charter and the progress note alone.
    --- Returns ---
        The session to resume, or None to start one.
    """

    # Find the live session and decide whether it carries on
    session = get_live_session(connection=connection, project=project_name, agent=get_session_key(member=member))
    is_other_card = session is not None and session.card_item_id != card.card_id
    is_retired = is_fresh or (member.session == SESSION_PER_CARD and is_other_card)
    if session is not None and is_retired:
        reason = "fresh start requested" if is_fresh else "new card"
        retire_session(connection=connection, session_id=session.session_id, reason=reason)
        session = None

    # Return output
    return session


# Run a worker once on a card
def run_card(
        connection: sqlite3.Connection,
        project: Project,
        card: Card,
        *,
        member: Member,
        folder: Path,
        is_fresh: bool = False,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        stopped_after_minutes: int | None = None,
        message: str | None = None,
        branch: str | None = None,
        base: str | None = None,
        has_conflict: bool = False,
        is_auto_merge: bool = False,
        is_public: bool = False,
        owner_notes: List[str] | None = None,
        max_checks: int = DEFAULT_MAX_CHECKS,
        other_repos: List[OtherRepo] | None = None,
        is_context_full: bool = False,
        author: Identity | None = None,
        checks_engine: str = "docker",
        timezone: str = "UTC",
        run: Callable[..., AgentRun] = run_agent,
        check: Callable[..., CheckResult] = run_check,
    ) -> RunReport:
    """
    Run a worker once on a card. Starts the agent and writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    project
        The project being worked.
    card
        The card to work.
    member
        The worker running it.
    folder
        The worker's copy of the repo, where it runs and writes its outcome file.
    is_fresh
        True to retire the worker's live session first, so the agent starts from the charter and progress note.
    timeout_seconds
        Safety-net time limit for the run.
    stopped_after_minutes
        If the previous run on this card was stopped by the time limit, that limit in minutes.
    message
        What the owner wrote, in chat or on the card's pull request.
    branch
        The card's git branch, if the project is a repo.
    base
        The branch it was made from.
    has_conflict
        True if the agent must first merge the base branch in.
    is_auto_merge
        True if the card's pull request is merged without the owner's review.
    is_public
        True if the card's repo or one of its other repos is public, so the task message says so.
    owner_notes
        What the owner did in the session by hand since the last run (owner_session.py), shown once.
    max_checks
        Checks allowed at once across the platform.
    other_repos
        The card's other repos, checked out in the folder, for the task message.
    is_context_full
        True if the previous run on this card ran out of context. The run starts fresh, and is told to start from
        the progress note and keep what it reads small.
    author
        Who the agent's own commits are made as. None leaves git's identity alone.
    checks_engine
        The engine that runs the project's checks.
    timezone
        The time zone a usage limit's reset time is read in.
    run
        Runs an agent tool. Replaced in tests.
    check
        Runs one check. Replaced in tests.
    --- Returns ---
        What happened. Failures are reported here, not raised.
    """

    # Choose the session
    session = choose_session(connection, project.name, member, card, is_fresh=is_fresh or is_context_full)

    # Get the folder ready: no old outcome, and the project's checks if it declares any
    outcome_path = get_outcome_path(folder=folder)
    outcome_path.unlink(missing_ok=True)
    specs, problems = {}, []
    if base is not None:
        ensure_local_exclude(folder=folder, path="/.cache/")
        specs, problems = load_checks(folder=folder, base=base)
        if len(specs) > 0:
            prepare_exchange(folder=folder, specs=specs, problems=problems)

    # Build the task message
    prompt = build_task_prompt(
        project,
        card,
        member=member,
        known_follow_ups=list_follow_up_titles_for_card(connection, project.name, card.card_id),
        stopped_after_minutes=stopped_after_minutes,
        message=message,
        branch=branch,
        base=base,
        has_conflict=has_conflict,
        is_auto_merge=is_auto_merge,
        is_public=is_public,
        owner_notes=owner_notes,
        checks=list(specs.values()),
        check_problems=problems,
        other_repos=other_repos,
        folder=folder,
        is_context_full=is_context_full,
    )

    # Run the agent, with a watcher running the checks it asks for meanwhile
    def run_now() -> MemberRun:
        member_run = run_member(
            connection,
            member,
            folder,
            prompt,
            project_name=project.name,
            session_key=get_session_key(member=member),
            session=session,
            card_id=card.card_id,
            card_title=card.title,
            trigger_kind=TRIGGER_CARD,
            timeout_seconds=timeout_seconds,
            timezone=timezone,
            environment=get_identity_environment(author) if author is not None else None,
            logged_as=member.agent,
            run=run,
        )
        return member_run
    if len(specs) > 0:
        def check_runner(spec: CheckSpec, folder: Path, request_id: str) -> CheckResult:
            return check(spec, folder, request_id, engine=checks_engine, slots=max_checks)
        with CheckWatcher(folder=folder, specs=specs, runner=check_runner):
            member_run = run_now()
    else:
        member_run = run_now()

    # Check for real success: a clean finish and a valid outcome file
    agent = member_run.agent
    outcome = None
    error = agent.error
    if error is None:
        try:
            outcome = read_outcome_file(path=outcome_path)
        except OutcomeError as outcome_error:
            error = f"Run finished without a valid outcome: {outcome_error}"

    # Record the run and its follow-ups
    finish_member_run(
        connection,
        member_run,
        outcome_name=outcome.outcome if outcome is not None else OUTCOME_FAILED,
        summary=outcome.summary if outcome is not None else None,
        question=outcome.question if outcome is not None else None,
        error=error,
    )
    if outcome is not None and len(outcome.follow_ups) > 0:
        add_follow_ups(connection, member_run.run_id, project.name, outcome.follow_ups)

    # Assemble the report
    report = RunReport(
        run_id=member_run.run_id,
        outcome=outcome,
        error=error,
        session_ref=agent.session_ref,
        is_resumed=member_run.is_resumed,
        is_limited=agent.is_limited,
        is_timed_out=agent.is_timed_out,
        is_context_full=agent.is_context_full,
    )

    # Return output
    return report


# Retire a worker's live session by hand, so its next run starts fresh
def reset_session(
        connection: sqlite3.Connection,
        project: Project,
        member: Member,
        reason: str,
    ) -> SessionRecord | None:
    """
    Retire a team member's live session in a project. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    project
        The project the session belongs to; a shared worker has one session per project.
    member
        The worker whose session is retired.
    reason
        Why, for the record.
    --- Returns ---
        The session retired, or None if the member had no live session.
    """

    # Find and retire the live session
    session = get_live_session(connection=connection, project=project.name, agent=get_session_key(member=member))
    if session is not None:
        retire_session(connection=connection, session_id=session.session_id, reason=reason)

    # Return output
    return session


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs a scripted agent, so no real agent runs."""

    # Import test tools
    import json
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, SESSION_PER_CARD, Member, Project
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.runs import OUTCOME_CONTEXT_FULL, list_runs
    from simplesoftwarefactory.agents.engines.memory import MemoryAgent, MemoryStep
    from simplesoftwarefactory.datatypes.cards import Card, Status
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.datatypes.runs import AgentRun

    # A scripted agent stands in for whatever tool the worker names
    script = MemoryAgent()
    def run_scripted(folder_run: Path, prompt: str, *, engine: str, **options: object) -> AgentRun:
        return run_agent(folder_run, prompt, engine="memory", store=script, **options)  # type: ignore[arg-type]
    def make_step(outcome_name: str | None, **flags: bool) -> MemoryStep:
        files = {}
        if outcome_name is not None:
            files[".cache/agent/outcome.json"] = json.dumps({"outcome": outcome_name, "summary": "Did it."})
        return MemoryStep(files=files, run=AgentRun(input_tokens=100, output_tokens=10, **flags))  # type: ignore[arg-type]

    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        connection = open_state(db_path=folder / "state.db")
        project = Project(name="Bird Notes", folder=folder, board_number=1, owner="Ada")
        long_worker = Member(name="Scribbler", agent=AGENT_CLAUDE_CODE)
        card_worker = Member(name="Owl", agent=AGENT_CLAUDE_CODE, session=SESSION_PER_CARD, model="haiku")
        card_a = Card(card_id="I_1", title="Otter fact", status=Status.TODO, done_when="A fact is written.")
        card_b = Card(card_id="I_2", title="Owl fact", status=Status.TODO, done_when="A fact is written.")
        author = Identity(name="bot", email="bot@example.com")

        # Run a card with the next scripted step
        def run(
                card: Card,
                member: Member,
                step: MemoryStep,
                *,
                is_fresh: bool = False,
                is_context_full: bool = False,
            ) -> RunReport:
            script.steps.append(step)
            report = run_card(
                connection,
                project,
                card,
                member=member,
                folder=folder,
                author=author,
                run=run_scripted,
                is_fresh=is_fresh,
                is_context_full=is_context_full,
            )
            return report

        # A first run starts fresh, reports progress and saves its session; the agent commits as the platform
        report = run(card_a, long_worker, make_step("progress"))
        assert report.outcome is not None and report.outcome.outcome == "progress" and not report.is_resumed
        assert script.calls[-1].environment["GIT_AUTHOR_NAME"] == "bot" and script.calls[-1].is_sandboxed
        logged = list_runs(connection=connection, project="Bird Notes")[0]
        assert (logged.worker, logged.agent, logged.outcome) == ("Scribbler", AGENT_CLAUDE_CODE, "progress")

        # The next run resumes it, on another card too: a long session carries across cards
        assert run(card_a, long_worker, make_step("done")).is_resumed
        assert run(card_b, long_worker, make_step("done")).is_resumed

        # A clean exit without an outcome file is a failure, logged as such
        report = run(card_a, long_worker, make_step(None))
        assert report.outcome is None and report.error is not None and "outcome" in report.error
        assert list_runs(connection=connection, project="Bird Notes")[0].outcome == OUTCOME_FAILED

        # A fresh start retires the live session
        assert not run(card_a, long_worker, make_step("progress"), is_fresh=True).is_resumed

        # Per card: the same card resumes, a new card starts fresh, and so does coming back to the first
        assert not run(card_a, card_worker, make_step("progress")).is_resumed
        assert run(card_a, card_worker, make_step("progress")).is_resumed
        assert script.calls[-1].model == "haiku"
        assert not run(card_b, card_worker, make_step("progress")).is_resumed
        assert not run(card_a, card_worker, make_step("done")).is_resumed

        # A full context retires the session; the retry starts fresh and is told to read less
        report = run(card_a, long_worker, make_step(None, is_context_full=True))
        assert report.is_resumed and report.is_context_full and report.outcome is None
        assert list_runs(connection=connection, project="Bird Notes")[0].outcome == OUTCOME_CONTEXT_FULL
        report = run(card_a, long_worker, make_step("progress"), is_context_full=True)
        assert not report.is_resumed and "ran out of context" in script.calls[-1].prompt
        assert "ran out of context" not in script.calls[0].prompt

        # A limit and the time limit are reported as themselves
        assert run(card_a, long_worker, make_step(None, is_limited=True)).is_limited
        assert run(card_a, long_worker, make_step(None, is_timed_out=True)).is_timed_out

        # Resetting retires the live session, and the next run starts fresh
        assert reset_session(connection, project, long_worker, "by hand") is not None
        assert reset_session(connection, project, long_worker, "again") is None
        assert not run(card_a, long_worker, make_step("done")).is_resumed
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
