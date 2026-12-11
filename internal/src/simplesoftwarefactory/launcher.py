# Documentation
"""
Launcher

Hands one card to one of a project's workers and records what happened. Agent-neutral: it calls
the worker's agent module through AGENT_RUNNERS and never mentions a specific agent.

One run:
1. Find the worker's live session (or start fresh). Each worker keeps its own session, and works
   in its own copy of the repo (the folder it is given). By default (session "long") a worker
   keeps one session across cards, so it works with its history; its agent compacts it early
   (the worker's compact_at), which keeps a long session healthy. A worker set to "per_card"
   resumes a session only while the card it was started on continues (progress, a timeout, a
   manager's answer, feedback on its pull request): a new card, or a card it comes back to after
   another, starts fresh from the charter, the card and its progress note. A broken session can
   be retired by hand (reset_session, behind board_cli.py's reset-session).
2. Remove any old outcome file, log the run as started, and build the task message. If the
   project declares checks (project/checks.toml on its default branch, checks.py), get the
   folder ready for them: .cache/ kept out of git locally, the worker's `check` command and the
   list of checks in .cache/checks/, and a Checks section in the task message.
3. Run the agent; with checks, a CheckWatcher runs the ones the worker asks for meanwhile.
4. Check for real success: the agent finished cleanly AND wrote a valid outcome file.
   Anything else (crash, refusal, missing or bad outcome) is a failure. Two cases are not:
   a usage limit (nothing was worked; the card waits) and the time limit (the work is kept and
   the session resumed next run). Both are reported, and recorded with their own outcome. So is
   a full context (the session outgrew the model's context): the dispatcher retries it once.
5. Update sessions: save a new session, or retire one that could not be resumed or whose
   context is full. A run after a full context starts fresh, told to read less.
6. Record the run and its follow-ups in the state store.

The launcher never moves cards: the dispatcher (step 3) does that from the result.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Dict, List
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.datatypes.pulls import Identity
    from pathlib import Path
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.agents.base import AgentRunner, AgentRunResult
    from simplesoftwarefactory.git_sync import OtherRepo
    from simplesoftwarefactory.checks.specs import CheckResult

# Regular imports
import os
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.state.follow_ups import add_follow_ups, list_follow_up_titles_for_card
from simplesoftwarefactory.state.runs import OUTCOME_CONTEXT_FULL, OUTCOME_FAILED, OUTCOME_LIMITED, OUTCOME_TIMED_OUT
from simplesoftwarefactory.state.runs import RunFinish, TRIGGER_CARD, finish_run, list_runs, start_run
from simplesoftwarefactory.state.sessions import SessionRecord, get_live_session, retire_session, save_session
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.agents.engines import claude_code
from simplesoftwarefactory.agents.engines.qwen_code import core as qwen_code
from simplesoftwarefactory.task_prompt import build_task_prompt
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, SESSION_PER_CARD
from simplesoftwarefactory.projects import get_outcome_path
from simplesoftwarefactory.outcome import Outcome, OutcomeError, read_outcome_file
from simplesoftwarefactory.git_sync import ensure_local_exclude
from simplesoftwarefactory.checks.core import run_check
from simplesoftwarefactory.checks.specs import DEFAULT_MAX_CHECKS, load_checks
from simplesoftwarefactory.checks.exchange import CheckWatcher, prepare_exchange


# ------------------------------------
# --- Constants
# ------------------------------------

# Agent name to the function that runs it
AGENT_RUNNERS: Dict[str, AgentRunner] = {
    AGENT_CLAUDE_CODE: claude_code.run_agent,
    AGENT_QWEN_CODE:   qwen_code.run_agent,
}

# Runs one check for the CheckWatcher (checks.run_check; replaced in tests)
CHECK_RUNNER = run_check

# Default time limit for one run, in seconds
DEFAULT_TIMEOUT_SECONDS = 10800.0


# ------------------------------------
# --- Data structures
# ------------------------------------

# What the caller learns from one run
@dataclass(frozen=True)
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
    resumed
        True if the run resumed an existing session.
    limited
        True if the agent's usage limit was reached, so nothing was worked.
    timed_out
        True if the run was stopped by the time limit; its work is kept for the next run.
    context_full
        True if the run's session outgrew the model's context; the session is retired.
    """

    run_id      : int
    outcome     : Outcome | None
    error       : str | None
    session_ref : str | None
    resumed     : bool
    limited      : bool = False
    timed_out    : bool = False
    context_full : bool = False


# ------------------------------------
# --- Helpers
# ------------------------------------

# Combine the agent's result and the outcome file into the run log entry
def _build_finish(
        agent_result: AgentRunResult,
        outcome: Outcome | None,
        error: str | None,
    ) -> RunFinish:
    """Return the run log entry for a finished run."""

    # Assemble finish
    outcome_name = outcome.outcome if outcome is not None else OUTCOME_FAILED
    if agent_result.limited:
        outcome_name = OUTCOME_LIMITED
    if agent_result.timed_out:
        outcome_name = OUTCOME_TIMED_OUT
    if agent_result.context_full:
        outcome_name = OUTCOME_CONTEXT_FULL
    finish = RunFinish(
        session_ref=agent_result.session_ref,
        outcome=outcome_name,
        summary=outcome.summary if outcome is not None else None,
        question=outcome.question if outcome is not None else None,
        error=error,
        input_tokens=agent_result.input_tokens,
        output_tokens=agent_result.output_tokens,
        cost_usd=agent_result.cost_usd,
        model=agent_result.model,
        fresh_input_tokens=agent_result.fresh_input_tokens,
        cache_write_tokens=agent_result.cache_write_tokens,
        cache_read_tokens=agent_result.cache_read_tokens,
    )

    # Return output
    return finish


# ------------------------------------
# --- Functions
# ------------------------------------

# Name a worker's session in the session store
def get_session_key(member: Member) -> str:
    """Return the key a team member's session is stored under: its agent and its name."""
    return f"{member.agent}:{member.name}"


# Hand one card to a worker and record the result
def run_card(
        connection: sqlite3.Connection,
        project: Project,
        card: Card,
        *,
        member: Member,
        folder: Path,
        fresh: bool = False,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        stopped_after_minutes: int | None = None,
        message: str | None = None,
        branch: str | None = None,
        base: str | None = None,
        conflict: bool = False,
        auto_merge: bool = False,
        max_checks: int = DEFAULT_MAX_CHECKS,
        other_repos: List[OtherRepo] | None = None,
        context_full: bool = False,
        author: Identity | None = None,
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
    fresh
        Retire the worker's live session first, so the agent starts from the charter and
        progress note alone. For a "per_card" worker, a session is also retired, and the run
        starts fresh, whenever it belongs to another card. A "long" worker (the default)
        resumes its session on any card.
    timeout_seconds
        Safety-net time limit for the run.
    stopped_after_minutes
        If the previous run on this card was stopped by the time limit, that limit in minutes.
    message
        The owner's message from Discord, or the owner's feedback on the card's pull request.
    branch
        The card's git branch, if the project is a repo.
    base
        The default branch.
    conflict
        True if the agent must first merge the default branch in.
    auto_merge
        True if the card's pull request is merged without the owner's review.
    max_checks
        Checks allowed at once across the platform (the dispatcher's max_concurrent_checks).
    other_repos
        The card's other repos, checked out in the folder (cross-repo work), for the prompt.
    context_full
        True if the previous run on this card ran out of context. The run starts fresh, and is
        told to start from the progress note and keep what it reads small.
    author
        Who the agent's own commits are made as. None leaves git's identity alone.
    --- Returns ---
        What happened. Failures are reported here, not raised.
    """

    # Commits the agent makes itself are the platform's too (this worker is its own process)
    if author is not None:
        os.environ.update({
            "GIT_AUTHOR_NAME"     : author.name,
            "GIT_AUTHOR_EMAIL"    : author.email,
            "GIT_COMMITTER_NAME"  : author.name,
            "GIT_COMMITTER_EMAIL" : author.email,
        })

    # Choose session
    session_key = get_session_key(member=member)
    session = get_live_session(
        connection=connection,
        project=project.name,
        agent=session_key,
    )
    fresh = fresh or context_full
    other_card = session is not None and session.card_item_id != card.card_id
    if session is not None and (fresh or (member.session == SESSION_PER_CARD and other_card)):
        retire_session(
            connection=connection,
            session_id=session.session_id,
            reason="fresh start requested" if fresh else "new card",
        )
        session = None
    session_ref_requested = session.session_ref if session is not None else None

    # Prepare run
    outcome_path = get_outcome_path(folder=folder)
    outcome_path.unlink(missing_ok=True)
    known_follow_ups = list_follow_up_titles_for_card(
        connection=connection,
        project=project.name,
        card_item_id=card.card_id,
    )
    specs, problems = {}, []
    if base is not None:
        ensure_local_exclude(folder=folder, path="/.cache/")
        specs, problems = load_checks(folder=folder, base=base)
        if len(specs) > 0:
            prepare_exchange(folder=folder, specs=specs, problems=problems)
    prompt = build_task_prompt(
        project=project,
        card=card,
        member=member,
        known_follow_ups=known_follow_ups,
        stopped_after_minutes=stopped_after_minutes,
        message=message,
        branch=branch,
        base=base,
        conflict=conflict,
        auto_merge=auto_merge,
        checks=list(specs.values()),
        check_problems=problems,
        other_repos=other_repos,
        folder=folder,
        context_full=context_full,
    )
    run_id = start_run(
        connection=connection,
        project=project.name,
        agent=member.agent,
        card_item_id=card.card_id,
        card_title=card.title,
        worker=member.name,
        trigger_kind=TRIGGER_CARD,
    )

    # Run agent
    runner = AGENT_RUNNERS[member.agent]
    if len(specs) > 0:
        def check_runner(**options: Any) -> CheckResult:
            return CHECK_RUNNER(**options, slots=max_checks)
        with CheckWatcher(folder=folder, specs=specs, runner=check_runner):
            agent_result = runner(
                folder,
                prompt,
                session_ref_requested,
                timeout_seconds,
                compact_at=member.get_compact_at(),
                model=member.model,
                account=member.get_account(),
            )
    else:
        agent_result = runner(
            folder,
            prompt,
            session_ref_requested,
            timeout_seconds,
            compact_at=member.get_compact_at(),
            model=member.model,
            account=member.get_account(),
        )

    # Check for real success
    outcome = None
    error = agent_result.error
    if error is None:
        try:
            outcome = read_outcome_file(path=outcome_path)
        except OutcomeError as outcome_error:
            error = f"Run finished without a valid outcome: {outcome_error}"

    # Update sessions (a full session is never resumed, so it is not kept)
    if agent_result.context_full:
        if session is not None:
            retire_session(
                connection=connection,
                session_id=session.session_id,
                reason="context full",
            )
    elif agent_result.session_lost and session is not None:
        retire_session(
            connection=connection,
            session_id=session.session_id,
            reason="could not resume",
        )
    elif agent_result.session_ref is not None and agent_result.session_ref != session_ref_requested:
        save_session(
            connection=connection,
            project=project.name,
            agent=session_key,
            session_ref=agent_result.session_ref,
            card_item_id=card.card_id,
        )

    # Record run and follow-ups
    finish = _build_finish(agent_result=agent_result, outcome=outcome, error=error)
    finish_run(connection=connection, run_id=run_id, finish=finish)
    if outcome is not None and len(outcome.follow_ups) > 0:
        add_follow_ups(
            connection=connection,
            run_id=run_id,
            project=project.name,
            follow_ups=outcome.follow_ups,
        )

    # Assemble report
    report = RunReport(
        run_id=run_id,
        outcome=outcome,
        error=error,
        session_ref=agent_result.session_ref,
        resumed=session_ref_requested is not None,
        limited=agent_result.limited,
        timed_out=agent_result.timed_out,
        context_full=agent_result.context_full,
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
        The project the session belongs to (a shared worker has one session per project).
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
    """Module-level smoke test. Uses a stand-in agent, so no real agent runs."""

    # Local imports used only by the test
    import json
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.agents.base import AgentRunResult

    # The compaction threshold each run was given
    compact_seen: list[float | None] = []
    model_seen: list[str | None] = []

    # A stand-in agent that writes the given outcome and reports a session
    def make_fake_agent(outcome_payload: dict | None, session_ref: str) -> AgentRunner:
        def fake_agent(
                folder: Path,
                prompt: str,
                session_requested: str | None,
                timeout: float,
                /,
                *,
                compact_at: float | None = None,
                model: str | None = None,
                account: object = None,
            ) -> AgentRunResult:
            compact_seen.append(compact_at)
            model_seen.append(model)
            if outcome_payload is not None:
                path = folder / ".cache/agent/outcome.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(outcome_payload))
            return AgentRunResult(
                session_ref=session_ref,
                error=None,
                session_lost=False,
                input_tokens=100,
                output_tokens=10,
                cost_usd=0.01,
                model=model,
            )
        return fake_agent

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        project = Project(
            name="Animal Facts",
            folder=Path(folder),
            board_number=6,
            owner="Ada",
        )
        member = Member(name="CodeMonkey", agent=AGENT_CLAUDE_CODE, session=SESSION_PER_CARD)
        other = Member(name="Researcher", agent=AGENT_CLAUDE_CODE)
        card = Card(
            card_id="I_1",
            title="December 1, 2026",
            body="",
            status="To Do",
            done_when="Entry written.",
        )

        # First run starts fresh, reports progress, and saves its session
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(
            outcome_payload={"outcome": "progress", "summary": "Chose the animal.",
                             "follow_ups": [{"title": "Add images", "why": "Later."}]},
            session_ref="s-1",
        )
        report = run_card(connection=connection, project=project, card=card, member=member, folder=Path(folder))
        assert report.outcome is not None and report.outcome.outcome == "progress"
        assert not report.resumed
        live = get_live_session(
            connection=connection,
            project="Animal Facts",
            agent=get_session_key(member=member),
        )
        assert live is not None and live.session_ref == "s-1"
        assert list_runs(connection=connection, project="Animal Facts")[0].worker == (
            "CodeMonkey")
        assert compact_seen[-1] == 0.7  # Claude Code's default for workers

        # Second run resumes that session and finishes
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(
            outcome_payload={"outcome": "done", "summary": "Entry written."},
            session_ref="s-1",
        )
        report = run_card(connection=connection, project=project, card=card, member=member, folder=Path(folder))
        assert report.resumed and report.outcome is not None and report.outcome.outcome == "done"

        # A clean exit without an outcome file is a failure, logged as such
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(outcome_payload=None, session_ref="s-1")
        report = run_card(connection=connection, project=project, card=card, member=member, folder=Path(folder))
        assert report.outcome is None and report.error is not None and "outcome" in report.error
        runs = list_runs(connection=connection, project="Animal Facts")
        assert [run.outcome for run in runs] == [OUTCOME_FAILED, "done", "progress"]

        # Fresh retires the live session before running
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(
            outcome_payload={"outcome": "progress", "summary": "Picked up from the note."},
            session_ref="s-2",
        )
        report = run_card(
            connection=connection,
            project=project,
            card=card,
            member=member,
            folder=Path(folder),
            fresh=True,
        )
        assert not report.resumed and report.session_ref == "s-2"

        # Per card: a new card starts fresh; the same card resumes across progress, timeouts
        # and feedback
        card_b = Card(card_id="I_2", title="December 2, 2026", body="", status="To Do", done_when="Entry written.")
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(
            outcome_payload={"outcome": "progress", "summary": "Started B."},
            session_ref="s-b",
        )
        report = run_card(connection=connection, project=project, card=card_b, member=member, folder=Path(folder))
        assert not report.resumed and report.session_ref == "s-b"
        retired = connection.execute("SELECT retire_reason FROM sessions WHERE session_ref = ?", ("s-2",)).fetchone()
        assert retired["retire_reason"] == "new card"
        for message in (None, "Feedback on the pull request: shorter, please."):
            report = run_card(
                connection=connection,
                project=project,
                card=card_b,
                member=member,
                folder=Path(folder),
                message=message,
            )
            assert report.resumed, message
        report = run_card(
            connection=connection,
            project=project,
            card=card_b,
            member=member,
            folder=Path(folder),
            stopped_after_minutes=180,
        )
        assert report.resumed
        live_b = get_live_session(connection=connection, project="Animal Facts", agent=get_session_key(member=member))
        assert live_b is not None and live_b.card_item_id == "I_2"

        # Back to card A after card B: fresh again, never B's session
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(
            outcome_payload={"outcome": "progress", "summary": "Back on A."},
            session_ref="s-a2",
        )
        report = run_card(connection=connection, project=project, card=card, member=member, folder=Path(folder))
        assert not report.resumed and report.session_ref == "s-a2"

        # A session from before sessions had cards belongs to none, so it is never resumed
        save_session(
            connection=connection,
            project="Animal Facts",
            agent=get_session_key(member=member),
            session_ref="f9c9a6cb",
        )
        report = run_card(connection=connection, project=project, card=card, member=member, folder=Path(folder))
        assert not report.resumed

        # Another worker has its own session: it starts fresh
        report = run_card(connection=connection, project=project, card=card, member=other, folder=Path(folder))
        assert not report.resumed

        # A full context retires the session; the retry starts fresh and is told to read less
        prompts = []
        def full_agent(
                folder: Path,
                prompt: str,
                session_requested: str | None,
                timeout: float,
                /,
                *,
                compact_at: float | None = None,
                model: str | None = None,
                account: object = None,
            ) -> AgentRunResult:
            prompts.append((prompt, session_requested))
            return AgentRunResult(
                session_ref="s-full",
                error="Context full: ...",
                session_lost=False,
                input_tokens=None,
                output_tokens=None,
                cost_usd=0.0,
                context_full=True,
            )
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = full_agent
        report = run_card(connection=connection, project=project, card=card, member=member, folder=Path(folder))
        assert report.resumed and report.context_full and report.outcome is None
        assert list_runs(connection=connection, project="Animal Facts")[0].outcome == (
            OUTCOME_CONTEXT_FULL)
        assert get_live_session(
            connection=connection,
            project="Animal Facts",
            agent=get_session_key(member=member),
        ) is None
        progress_agent = make_fake_agent(
            outcome_payload={"outcome": "progress", "summary": "Read less."},
            session_ref="s-r",
        )
        def retry_agent(
                folder: Path,
                prompt: str,
                session_requested: str | None,
                timeout: float,
                /,
                *,
                compact_at: float | None = None,
                model: str | None = None,
                account: object = None,
            ) -> AgentRunResult:
            prompts.append((prompt, session_requested))
            return progress_agent(folder, prompt, session_requested, timeout)
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = retry_agent
        save_session(
            connection=connection,
            project="Animal Facts",
            agent=get_session_key(member=member),
            session_ref="s-old",
            card_item_id=card.card_id,
        )
        report = run_card(
            connection=connection,
            project=project,
            card=card,
            member=member,
            folder=Path(folder),
            context_full=True,
        )
        assert not report.resumed and report.outcome is not None
        assert prompts[1][1] is None and "ran out of context" in prompts[1][0]
        assert "ran out of context" not in prompts[0][0]

        # Long (the default): the worker resumes its session on the next card too
        AGENT_RUNNERS[AGENT_CLAUDE_CODE] = make_fake_agent(
            outcome_payload={"outcome": "progress", "summary": "On B."},
            session_ref="s-long",
        )
        report = run_card(connection=connection, project=project, card=card_b, member=other, folder=Path(folder))
        assert report.resumed
        report = run_card(connection=connection, project=project, card=card, member=other, folder=Path(folder))
        assert report.resumed

        # Resetting retires the live session, and the next run starts fresh
        retired_session = reset_session(connection=connection, project=project, member=other, reason="looping")
        assert retired_session is not None
        assert reset_session(connection=connection, project=project, member=other, reason="again") is None
        report = run_card(connection=connection, project=project, card=card, member=other, folder=Path(folder))
        assert not report.resumed

        # A worker's own compact_at reaches its agent
        tuned = Member(name="Tuned", agent=AGENT_CLAUDE_CODE, compact_at=0.4)
        run_card(connection=connection, project=project, card=card, member=tuned, folder=Path(folder))
        assert compact_seen[-1] == 0.4

        # A worker's model reaches its agent (None: the agent's default)
        assert model_seen[-1] is None
        haiku = Member(name="Haiku", agent=AGENT_CLAUDE_CODE, model="haiku")
        run_card(connection=connection, project=project, card=card, member=haiku, folder=Path(folder))
        assert model_seen[-1] == "haiku"
        assert list_runs(connection=connection, project="Animal Facts")[0].model == "haiku"

        connection.close()

    # A project with checks: the worker's check runs during its run, and its result arrives
    import os
    import time
    import subprocess
    from simplesoftwarefactory.checks.specs import CheckResult, CheckSpec
    saved = {name: os.environ.pop(name) for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                                      "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
             if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
            def run_git(*arguments: str, cwd: Path = root) -> None:
                subprocess.run([*git, *arguments], cwd=cwd, check=True, capture_output=True)
            run_git("init", "-q", "--bare", "-b", "main", "remote.git")
            run_git("clone", "-q", str(root / "remote.git"), "work")
            work = root / "work"
            (work / "project").mkdir()
            (work / "project" / "checks.toml").write_text(
                '[checks.unit]\ndescription = "Unit tests"\nimage = "python:3.12"\n'
                'command = "pytest"\n')
            run_git("add", "-A", cwd=work)
            run_git("commit", "-q", "-m", "checks", cwd=work)
            run_git("push", "-q", "origin", "HEAD:main", cwd=work)
            run_git("fetch", "-q", "origin", cwd=work)
            connection = open_state(db_path=root / "state.db")
            ran: list[str] = []
            def fake_check(spec: CheckSpec, folder: Path, request_id: str, slots: int) -> CheckResult:
                ran.append(f"{spec.name}:{slots}")
                return CheckResult(
                    id=request_id,
                    check=spec.name,
                    exit_code=0,
                    timed_out=False,
                    seconds=1.0,
                    tail="3 passed",
                    log=None,
                )
            globals()["CHECK_RUNNER"] = fake_check
            seen: dict[str, Any] = {}
            def checking_agent(
                    folder: Path,
                    prompt: str,
                    session_requested: str | None,
                    timeout: float,
                    /,
                    *,
                    compact_at: float | None = None,
                    model: str | None = None,
                    account: object = None,
                ) -> AgentRunResult:
                seen["prompt"] = prompt
                exchange = folder / ".cache" / "checks"
                seen["client"] = (exchange / "check").exists()
                request = exchange / "requests" / "abc.json"
                request.write_text(json.dumps({"id": "abc", "check": "unit"}))
                result = exchange / "results" / "abc.json"
                for _ in range(300):
                    if result.exists():
                        seen["result"] = json.loads(result.read_text())
                        break
                    time.sleep(0.02)
                outcome = folder / ".cache/agent/outcome.json"
                outcome.parent.mkdir(parents=True, exist_ok=True)
                outcome.write_text(json.dumps({"outcome": "progress", "summary": "Tested."}))
                return AgentRunResult(
                    session_ref="s-c",
                    error=None,
                    session_lost=False,
                    input_tokens=1,
                    output_tokens=1,
                    cost_usd=0.0,
                )
            AGENT_RUNNERS[AGENT_CLAUDE_CODE] = checking_agent
            report = run_card(
                connection=connection,
                project=project,
                card=card,
                member=member,
                folder=work,
                branch="card/1-x",
                base="main",
                max_checks=1,
            )
            assert report.outcome is not None and seen["client"] is True
            assert "# Checks" in str(seen["prompt"]) and "`unit`: Unit tests" in str(seen["prompt"])
            assert isinstance(seen.get("result"), dict) and seen["result"]["tail"] == "3 passed"
            assert ran == ["unit:1"]
            assert "/.cache/" in (work / ".git" / "info" / "exclude").read_text()

            # Without checks.toml: no client, no section, no watcher
            (work / "project" / "checks.toml").unlink()
            run_git("add", "-A", cwd=work)
            run_git("commit", "-q", "-m", "no checks", cwd=work)
            run_git("push", "-q", "origin", "HEAD:main", cwd=work)
            run_git("fetch", "-q", "origin", cwd=work)
            (work / ".cache" / "checks" / "check").unlink()
            def plain_agent(
                    folder: Path,
                    prompt: str,
                    session_requested: str | None,
                    timeout: float,
                    /,
                    *,
                    compact_at: float | None = None,
                    model: str | None = None,
                    account: object = None,
                ) -> AgentRunResult:
                seen["prompt"] = prompt
                seen["client"] = (folder / ".cache" / "checks" / "check").exists()
                outcome = folder / ".cache/agent/outcome.json"
                outcome.write_text(json.dumps({"outcome": "progress", "summary": "x"}))
                return AgentRunResult(
                    session_ref="s-c",
                    error=None,
                    session_lost=False,
                    input_tokens=1,
                    output_tokens=1,
                    cost_usd=0.0,
                )
            AGENT_RUNNERS[AGENT_CLAUDE_CODE] = plain_agent
            run_card(
                connection=connection,
                project=project,
                card=card,
                member=member,
                folder=work,
                branch="card/1-x",
                base="main",
            )
            assert seen["client"] is False and "# Checks" not in str(seen["prompt"])
            assert ran == ["unit:1"]
            connection.close()
    finally:
        os.environ.update(saved)
        globals()["CHECK_RUNNER"] = run_check

    # Restore the real agent
    AGENT_RUNNERS[AGENT_CLAUDE_CODE] = claude_code.run_agent

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
