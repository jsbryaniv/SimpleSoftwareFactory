# Documentation
"""
Dispatch Work

One worker's pass: pick the worker's next card, run the worker on it, and record what came of it. The pass decides
what to work, waits its turn for a run slot, makes the card's branch ready in the worker's own copy of the repo, runs
the agent, then pushes whatever the run left, opens pull requests for finished work, moves the card, and tells the
people who need to know.

A run can end without an outcome of its own: on a usage limit, the time limit, or a full model context. Each keeps
the work and decides whether the card waits, is retried, or is Blocked.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import IO, Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.roles.worker import RunReport
    from simplesoftwarefactory.git_sync import GitLogin, OtherRepo, PrepareResult
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.datatypes.cards import Board, Card, PullRef
    from simplesoftwarefactory.datatypes.pulls import Identity
    from simplesoftwarefactory.dispatch.decide import Decision

# Regular imports
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.datatypes.pulls import Permission
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.board.core import get_closing_text, load_board
from simplesoftwarefactory.board.rules import get_card_branch, is_auto_merge, is_owner_review
from simplesoftwarefactory.forge.core import comment_on_pull, find_pull, get_identity, get_permission, is_repo_public
from simplesoftwarefactory.forge.core import merge_pull
from simplesoftwarefactory.forge.core import open_pull
from simplesoftwarefactory.state.alerts import add_alert, has_alert_since
from simplesoftwarefactory.state.cards import add_card_pull
from simplesoftwarefactory.state.follow_ups import list_follow_up_titles_for_run
from simplesoftwarefactory.state.holds import is_paused
from simplesoftwarefactory.state.owner_sessions import list_pending_owner_notes, mark_owner_notes_shown
from simplesoftwarefactory.dispatch.owner_session import is_held
from simplesoftwarefactory.state.messages import add_message, list_pending_messages, mark_messages_consumed
from simplesoftwarefactory.state.runs import OUTCOME_CONTEXT_FULL, OUTCOME_FAILED, OUTCOME_LIMITED, OUTCOME_TIMED_OUT
from simplesoftwarefactory.state.runs import count_runs_since, count_trailing_outcomes, get_last_run_for_card
from simplesoftwarefactory.state.starts import clear_start_failures, record_start_failure
from simplesoftwarefactory.state.waiting import clear_waiting, list_waiting_ahead, mark_waiting
from simplesoftwarefactory.dispatch.access import AccessNeed, request_access
from simplesoftwarefactory.dispatch.decide import decide_work, filter_member_board, get_due_soon, get_start_of_day
from simplesoftwarefactory.dispatch.notices import build_outcome_ping, build_wake_details, format_reply
from simplesoftwarefactory.dispatch.notices import move_card_and_post, wake_manager_for_card
from simplesoftwarefactory.dispatch.pulls import build_cross_pull_body, build_pull_body, build_run_commit_message
from simplesoftwarefactory.dispatch.pulls import format_follow_ups, format_outcome_warnings, format_run_comment
from simplesoftwarefactory.dispatch.pulls import get_done_status, get_finished_status, link_card_pulls
from simplesoftwarefactory.dispatch.pulls import prepare_other_repos, push_run_work
from simplesoftwarefactory.dispatch.review import CONFLICT_REF_PREFIX
from simplesoftwarefactory.dispatch.slots import LOCK_DIR, ROUTINE_MAX_WAIT, WAITING_STALE, WORKERS_DIR
from simplesoftwarefactory.dispatch.slots import count_free_run_slots, get_worker_folder, try_lock_worker
from simplesoftwarefactory.dispatch.slots import try_take_run_slot
from simplesoftwarefactory.git_sync import clear_stale_locks, ensure_clone, has_diff, prepare_branch
from simplesoftwarefactory.outcome import OUTCOME_BLOCKED, OUTCOME_DONE, OUTCOME_NEEDS_OWNER, OUTCOME_PROGRESS
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.posts import KIND_BLOCKED, KIND_QUESTION, KIND_REPLY, KIND_STOPPED, KIND_SYNC
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.review_decks import REVIEWS_DIR, list_card_reviews
from simplesoftwarefactory.settings import get_board_source, get_git_login
from simplesoftwarefactory.usage_limits import check_limit, clear_limit, format_reset, record_limit


# ------------------------------------
# --- Constants
# ------------------------------------

# How many runs in a row the time limit may stop on one card before the card is Blocked
TIMEOUTS_BEFORE_BLOCKED = 3

# How many runs in a row may run out of model context on one card before the card is Blocked
CONTEXT_FULLS_BEFORE_BLOCKED = 2

# How long before the same card's "could not get ready" alert is raised again
SYNC_ALERT_EVERY = timedelta(hours=1)

# A worker whose start fails this many times in a row, with the same error, gets one message to its manager
STARTS_FAILED_TELL_AFTER = 3

# Where a card goes for each way a run can end
OUTCOME_TO_STATUS = {
    OUTCOME_DONE        : Status.REVIEW,
    OUTCOME_PROGRESS    : Status.IN_PROGRESS,
    OUTCOME_BLOCKED     : Status.BLOCKED,
    OUTCOME_NEEDS_OWNER : Status.IN_PROGRESS,
    OUTCOME_FAILED      : Status.BLOCKED,
}


# ------------------------------------
# --- Classes
# ------------------------------------

# One worker's pass over its project
@dataclass(frozen=True, kw_only=True)
class WorkPass:
    """
    What one worker's pass works with: who, on what, and the things it calls out to.

    --- Attributes ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    entry
        The project, its team and its daily cap per worker.
    member
        The worker.
    dispatcher
        Time limits, run slots and the time zone.
    now
        The current time.
    run_card
        Runs the worker's agent once on a card and reports what happened.
    start_manager
        Starts the manager of a project, by project name.
    start_overseer
        Starts a top-level agent, by its name.
    load_registry
        Reads the registry, for who is asked to grant access.
    lock_dir
        The folder the worker locks and run slots are in.
    workers_dir
        The folder the workers' copies of the repos are in.
    reviews_dir
        The folder the owner's reviews are kept in.
    clone_url
        Gives the address to clone another repo from; None clones from the forge. Replaced in tests.
    """

    settings       : Settings
    connection     : sqlite3.Connection
    entry          : ProjectEntry
    member         : Member
    dispatcher     : DispatcherSettings
    now            : datetime
    run_card       : Callable[..., RunReport]
    start_manager  : Callable[[str], None]
    start_overseer : Callable[[str], None]
    load_registry  : Callable[[], Registry] = load_registry
    lock_dir       : Path = LOCK_DIR
    workers_dir    : Path = WORKERS_DIR
    reviews_dir    : Path = REVIEWS_DIR
    clone_url      : Callable[[str], str] | None = None

    @property
    def project_name(self) -> str:
        """The project's name."""
        return self.entry.project.name

    @property
    def label(self) -> str:
        """How the pass names itself in log lines."""
        return f"{self.entry.project.name} · {self.member.name}"

    @property
    def line_key(self) -> str:
        """The pass's place in the line for a run slot."""
        return f"{self.entry.project.name}/{self.member.name}"


# One card made ready to run
@dataclass(frozen=True, kw_only=True)
class CardJob:
    """
    A card with everything a run on it needs.

    --- Attributes ---
    board
        The worker's slice of the board.
    card
        The card, as it was before this pass moved it.
    repo
        The project's own repo, as "owner/name".
    folder
        The worker's copy of the repo.
    branch
        The card's branch.
    prepared
        How the branch was made ready. Its base is None for a folder that is not a repo.
    others
        The card's other repos, checked out in the folder.
    author
        Who commits are made as.
    login
        Git's sign-in for the forge; None uses the machine's own.
    messages
        The waiting messages handed to this run.
    """

    board    : Board
    card     : Card
    repo     : str
    folder   : Path
    branch   : str
    prepared : PrepareResult
    others   : List[OtherRepo]
    author   : Identity
    login    : GitLogin | None
    messages : List[PendingMessage] = field(default_factory=list)

    @property
    def base(self) -> str | None:
        """The branch the card's branch was made from, or None for a folder that is not a repo."""
        return self.prepared.base

    @property
    def message_text(self) -> str | None:
        """The waiting messages as one text, or None if there are none."""
        return "\n\n".join(message.text for message in self.messages) if len(self.messages) > 0 else None


# What pushing a run's work came to
@dataclass(frozen=True, kw_only=True)
class PushReport:
    """
    The result of pushing a card's branch in its own repo and in each of its other repos.

    --- Attributes ---
    notes
        What was pushed and what failed, for logs.
    has_failed
        True if any push failed.
    is_changed
        True if the card's branch now differs from its base in the project's own repo.
    """

    notes      : List[str] = field(default_factory=list)
    has_failed : bool = False
    is_changed : bool = False


# ------------------------------------
# --- Choosing the card
# ------------------------------------

# Decide what the worker does next
def choose_card(work: WorkPass, board: Board) -> Decision:
    """
    Decide which of the worker's cards to run, from its slice of the board, its runs today, the messages waiting and
    the cards that wait on the owner.

    --- Arguments ---
    work
        The pass.
    board
        The worker's slice of the board.
    --- Returns ---
        The card to run and whether to start it, or why nothing runs.
    """

    # Count today's runs and gather what is waiting
    connection, project_name = work.connection, work.project_name
    runs_today = count_runs_since(
        connection=connection,
        project=project_name,
        since=get_start_of_day(now=work.now, dispatcher=work.dispatcher),
        worker=work.member.name,
    )
    messages = list_pending_messages(connection=connection, project=project_name)

    # A card whose last run asked the owner a question waits for the answer
    waiting_card_ids = []
    for card in board.cards:
        run_last = get_last_run_for_card(connection=connection, project=project_name, card_item_id=card.card_id)
        if run_last is not None and run_last.outcome == OUTCOME_NEEDS_OWNER:
            waiting_card_ids.append(card.card_id)

    # Decide
    decision = decide_work(
        board,
        runs_today,
        work.entry.daily_cap,
        messages=messages,
        waiting_card_ids=waiting_card_ids,
        now=work.now,
        timezone=work.dispatcher.timezone,
    )

    # Return output
    return decision


# Block a card that changes repos the platform cannot write to
def block_for_access(work: WorkPass, board: Board, card: Card) -> str | None:
    """
    Check that the platform can write to each of the card's other repos. If it cannot, move the card to Blocked, so
    the worker moves on, and ask for access. Writes to the board and the state store.

    --- Arguments ---
    work
        The pass.
    board
        The worker's slice of the board.
    card
        The card about to be run.
    --- Returns ---
        A line for the logs if the card cannot run, or None if access is fine.
    """

    # Find the repos the platform cannot write to
    forge = work.settings.forge
    missing: List[Tuple[str, Permission]] = []
    for repo in card.repos:
        try:
            permission = get_permission(forge, repo=repo)
        except ToolError as error:
            return f"{work.label}: skipped, could not check access to {repo}: {error}"
        if permission != Permission.WRITE:
            missing.append((repo, permission))
    if len(missing) == 0:
        return None

    # Ask for each, once a day
    registry = work.load_registry()
    asked = []
    for repo, permission in missing:
        need = AccessNeed(
            project_name=work.project_name,
            card_title=card.title,
            repo=repo,
            permission=permission,
            card_number=card.number,
            card_id=card.card_id,
        )
        note = request_access(
            work.connection,
            registry,
            forge,
            need,
            now=work.now,
            start_top_agent=work.start_overseer,
        )
        asked.append(note)

    # Block the card and leave the line for a run slot
    if card.status != Status.BLOCKED:
        move_card_and_post(
            work.connection,
            work.project_name,
            board,
            card,
            status=Status.BLOCKED,
            speaker=work.member.name,
        )
    clear_waiting(connection=work.connection, project=work.line_key)
    names = ", ".join(repo for repo, _ in missing)
    line = f"{work.label}: {card.title!r} Blocked, the platform needs write access to {names}; " + "; ".join(asked)

    # Return output
    return line


# Take a run slot when it is this worker's turn
def take_turn(work: WorkPass, card: Card) -> Tuple[IO[str] | None, int]:
    """
    Join the line for a run slot and take one if it is this worker's turn. A card due soon goes first, earliest due
    first; then the longest-waiting worker with work. Writes to the state store.

    --- Arguments ---
    work
        The pass.
    card
        The card to run.
    --- Returns ---
        The open slot file to keep while running, or None, and how many are ahead in line.
    """

    # Join the line
    connection, now = work.connection, work.now
    due = get_due_soon(card=card, now=now, dispatcher=work.dispatcher)
    mark_waiting(connection=connection, project=work.line_key, now=now, due=due)
    ahead = list_waiting_ahead(
        connection=connection,
        project=work.line_key,
        seen_since=now - WAITING_STALE,
        now=now,
        routine_max_wait=ROUTINE_MAX_WAIT,
    )

    # Take a slot if those ahead leave one free
    n_slots = work.dispatcher.max_concurrent_runs
    slot_file = None
    if len(ahead) < count_free_run_slots(n_slots, lock_dir=work.lock_dir):
        slot_file = try_take_run_slot(n_slots, lock_dir=work.lock_dir)
    if slot_file is not None:
        clear_waiting(connection=connection, project=work.line_key)

    # Return output
    return slot_file, len(ahead)


# ------------------------------------
# --- Getting the card ready
# ------------------------------------

# Raise a "could not get ready" alert for a card, at most once an hour
def alert_not_ready(work: WorkPass, card: Card, text: str) -> None:
    """Store a sync alert for the card unless one was stored in the last hour. Writes to the state store."""
    is_recent = has_alert_since(
        connection=work.connection,
        project=work.project_name,
        kind=KIND_SYNC,
        card_item_id=card.card_id,
        since=work.now - SYNC_ALERT_EVERY,
    )
    if not is_recent:
        add_alert(
            connection=work.connection,
            project=work.project_name,
            kind=KIND_SYNC,
            text=text,
            card_item_id=card.card_id,
        )


# Count a failed start of a worker, and tell its manager once it has gone on for a while
def skip_start(work: WorkPass, error: str, line: str, notes: List[str]) -> str:
    """
    Count one failed start of the worker with this error. When the same error has come STARTS_FAILED_TELL_AFTER times
    in a row, the manager is sent one message, and nothing more until the error changes or a start works. Writes to
    the state store.

    --- Arguments ---
    work
        The pass.
    error
        The error the start failed with.
    line
        The line for logs saying the start was skipped.
    notes
        Lines for logs said before the skip, such as locks removed.
    --- Returns ---
        The lines for logs, joined.
    """

    # Count it, and tell the manager at the mark
    failures, since = record_start_failure(
        connection=work.connection,
        project=work.project_name,
        worker=work.member.name,
        error=error,
        now=work.now,
    )
    if failures == STARTS_FAILED_TELL_AFTER:
        add_message(
            connection=work.connection,
            project=work.project_name,
            text=(
                f"{work.member.name} has failed to start {failures} runs in a row, since {since}, so its cards are not "
                f"running. The error: {error}. Its cards wait until a start works; the platform retries each run."
            ),
            source_ref=f"start-failed-{work.member.name}-{since}",
        )

    # Return output
    return "\n".join([*notes, line])


# Make the worker's copy of the repo ready for the card
def prepare_job(work: WorkPass, board: Board, decision: Decision, repo: str) -> Tuple[CardJob | None, str]:
    """
    Make the worker's own copy of the repo on its first run, match the card's branch with the forge, and check out
    the card's other repos. Writes to the worker's folder and the state store.

    --- Arguments ---
    work
        The pass.
    board
        The worker's slice of the board.
    decision
        The card to run and the messages to hand over.
    repo
        The project's own repo, as "owner/name".
    --- Returns ---
        The card ready to run, or None and a line for the logs saying why not.
    """

    # The worker's own copy of the repo, made on its first run
    card = decision.card
    assert card is not None
    project = work.entry.project
    author = get_identity(work.settings.forge)
    login = get_git_login(work.settings)
    folder = get_worker_folder(project.name, work.member.name, workers_dir=work.workers_dir)

    # Clear the empty locks an earlier run left in the checkout, which would stop git from working in it
    notes = [f"{work.label}: {line}" for line in clear_stale_locks(folder=folder)]
    problem = ensure_clone(folder=folder, source=project.folder, login=login)
    if problem is not None:
        line = f"{work.label}: skipped, could not make its copy of the repo: {problem}"
        return None, skip_start(work, error=problem, line=line, notes=notes)

    # Match the card's branch with the forge before working
    branch = get_card_branch(card=card)
    base = card.base_branch or project.branch
    prepared = prepare_branch(folder=folder, branch=branch, author=author, login=login, base=base)
    if prepared.error is not None:
        alert_not_ready(work, card, f"Could not get {branch!r} from the forge, run skipped: {prepared.error}")
        line = f"{work.label}: skipped, branch not ready: {prepared.error}"
        return None, skip_start(work, error=prepared.error, line=line, notes=notes)

    # Check out the card's other repos
    others: List[OtherRepo] = []
    if prepared.base is not None:
        others, problem = prepare_other_repos(
            folder,
            card,
            project_repo=repo,
            author=author,
            login=login,
            clone_url=work.clone_url,
        )
        if problem is not None:
            alert_not_ready(work, card, f"Could not get {card.title!r}'s other repo ready, run skipped: {problem}")
            line = f"{work.label}: skipped, other repo not ready: {problem}"
            return None, skip_start(work, error=problem, line=line, notes=notes)

    # Say so when work outside any card's branch was found and saved
    if prepared.rescued and prepared.saved is not None:
        add_alert(
            connection=work.connection,
            project=project.name,
            kind=KIND_SYNC,
            text=(
                f"{work.member.name}'s copy of the repo had work the forge didn't have, outside any card's branch, "
                f"so the platform {prepared.saved}. Nothing was lost; look at that branch and keep what is worth "
                f"keeping."
            ),
            card_item_id=card.card_id,
        )

    # The start worked: the count of failed starts begins again
    clear_start_failures(connection=work.connection, project=work.project_name, worker=work.member.name)

    # Assemble the job
    job = CardJob(
        board=board,
        card=card,
        repo=repo,
        folder=folder,
        branch=branch,
        prepared=prepared,
        others=others,
        author=author,
        login=login,
        messages=list(decision.messages),
    )

    # Return output
    return job, "\n".join(notes)


# Run the worker's agent on the card
def run_job(work: WorkPass, job: CardJob) -> RunReport:
    """
    Run the worker once on the card, handing over the waiting messages and saying how the last run on it ended.
    Starts the agent and writes to the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card, ready to run.
    --- Returns ---
        What happened.
    """

    # Say how the last run on this card ended
    card, dispatcher = job.card, work.dispatcher
    run_last = get_last_run_for_card(work.connection, work.project_name, card_item_id=card.card_id)
    outcome_last = run_last.outcome if run_last is not None else None
    stopped_after = dispatcher.run_time_limit_minutes if outcome_last == OUTCOME_TIMED_OUT else None

    # Tell the worker if a repo it changes is public, so it keeps the install's names out of what it writes there
    is_public = any(is_repo_public(source=work.settings.forge, repo=repo)
                    for repo in [job.repo, *(other.repo for other in job.others)])

    # The owner's notes from a hand-off are shown to this run once, and marked shown after it
    owner_notes = list_pending_owner_notes(work.connection, work.project_name, work.member.name)

    # Run it
    report = work.run_card(
        work.connection,
        work.entry.project,
        card,
        member=work.member,
        folder=job.folder,
        timeout_seconds=dispatcher.run_time_limit_minutes * 60.0,
        stopped_after_minutes=stopped_after,
        message=job.message_text,
        branch=job.branch if job.base is not None else None,
        base=job.base,
        has_conflict=job.prepared.conflict,
        is_auto_merge=is_auto_merge(card=card),
        is_public=is_public,
        owner_notes=[text for _, text in owner_notes],
        max_checks=dispatcher.max_concurrent_checks,
        other_repos=job.others,
        is_context_full=outcome_last == OUTCOME_CONTEXT_FULL,
        author=job.author,
        checks_engine=work.settings.checks,
        timezone=dispatcher.timezone,
    )

    # The run has been given the notes, so they are not shown again
    mark_owner_notes_shown(work.connection, [note_id for note_id, _ in owner_notes])

    # Return output
    return report


# ------------------------------------
# --- Keeping a run's work
# ------------------------------------

# Push what a run left, in the card's own repo and its other repos
def push_job(work: WorkPass, job: CardJob, message: str) -> PushReport:
    """
    Commit and push the card's branch in the project's repo and in each of the card's other repos, with one commit
    message, whatever the run's outcome. Writes to the repos, the forge and the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    message
        The commit message for uncommitted changes.
    --- Returns ---
        What was pushed, whether any push failed, and whether the branch differs from its base.
    """

    # A folder that is not a repo has nothing to push
    base = job.base
    if base is None:
        return PushReport()

    # Push the project's own repo
    notes = []
    sync = push_run_work(
        work.connection,
        work.project_name,
        job.card,
        job.folder,
        branch=job.branch,
        base=base,
        message=message,
        author=job.author,
        login=job.login,
    )
    has_failed = sync.error is not None
    if has_failed:
        notes.append("push FAILED")
    elif sync.pushed:
        notes.append(f"pushed {job.branch}" + (f" ({sync.commit})" if sync.commit else ""))
    is_changed = sync.ahead > 0 and has_diff(folder=job.folder, base=base)

    # Push each other repo
    for other in job.others:
        sync_other = push_run_work(
            work.connection,
            work.project_name,
            job.card,
            other.folder,
            branch=other.branch,
            base=other.base,
            message=message,
            author=job.author,
            login=job.login,
            repo_name=other.repo,
        )
        if sync_other.error is not None:
            has_failed = True
            notes.append(f"push to {other.repo} FAILED")
        elif sync_other.pushed:
            notes.append(f"pushed {other.repo} {other.branch}")

    # Assemble the report
    report = PushReport(notes=notes, has_failed=has_failed, is_changed=is_changed)

    # Return output
    return report


# Join notes into the tail of a log line
def join_notes(notes: Sequence[str | None]) -> str:
    """Return the notes that are set as "; note; note", or an empty string."""
    text = "".join(f"; {note}" for note in notes if note)
    return text


# Block a card that keeps ending the same way, and tell its manager
def block_stuck_card(work: WorkPass, job: CardJob, run_id: int, *, alert: str, what: str, details: str) -> str:
    """
    Move a card that is being worked to Blocked, tell the owner why, and wake the project's manager. Writes to the
    board and the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    run_id
        The run that tipped it over.
    alert
        What to tell the owner.
    what
        What happened, in words, for the manager.
    details
        More for the manager.
    --- Returns ---
        A note for the logs saying who was woken, starting "; ", or an empty string.
    """

    # Move the card from where the run had it
    card_working = replace(job.card, status=Status.IN_PROGRESS)
    move_card_and_post(
        work.connection,
        work.project_name,
        job.board,
        card_working,
        status=Status.BLOCKED,
        speaker=work.member.name,
    )
    add_alert(
        connection=work.connection,
        project=work.project_name,
        kind=KIND_BLOCKED,
        text=alert,
        card_item_id=job.card.card_id,
    )

    # Wake the manager
    note = wake_manager_for_card(
        work.connection,
        work.entry,
        replace(job.card, status=Status.BLOCKED),
        event_ref=f"run-{run_id}",
        what=what,
        details=details,
        start_manager=work.start_manager,
    )

    # Return output
    return join_notes([note])


# ------------------------------------
# --- Runs that end without an outcome
# ------------------------------------

# Hold a card whose run hit its account's usage limit
def hold_for_limit(work: WorkPass, job: CardJob, report: RunReport) -> str:
    """
    Keep what a run did before its account's usage limit was reached, and hold every run on that account until the
    limit resets. The messages stay waiting for the next run. Writes to the repos and the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    report
        The run.
    --- Returns ---
        One line for the logs.
    """

    # Keep the work
    message = build_run_commit_message(
        job.card.title,
        report.run_id,
        OUTCOME_LIMITED,
        summary=None,
        error=report.error,
    )
    pushed = push_job(work, job, message)

    # Hold the account until the reset
    until = record_limit(
        connection=work.connection,
        account=work.member.get_account(),
        error=report.error,
        now=datetime.now(UTC),
        timezone=work.dispatcher.timezone,
    )
    when = format_reset(until=until, now=work.now, timezone=work.dispatcher.timezone)
    line = f"{work.label}: usage limit reached, {job.card.title!r} waits until {when}"
    line += join_notes([*pushed.notes, job.prepared.saved])

    # Return output
    return line


# Keep the work of a run the time limit stopped
def resume_after_time_limit(work: WorkPass, job: CardJob, report: RunReport) -> str:
    """
    Keep the work of a run the time limit stopped. The next run resumes it, unless the limit has stopped
    TIMEOUTS_BEFORE_BLOCKED runs in a row: then the card is Blocked. Writes to the repos, the board and the state
    store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    report
        The run.
    --- Returns ---
        One line for the logs.
    """

    # Keep the work
    card, member = job.card, work.member
    limit_minutes = work.dispatcher.run_time_limit_minutes
    message = build_run_commit_message(
        card.title,
        report.run_id,
        OUTCOME_TIMED_OUT,
        summary=None,
        error=None,
        limit_minutes=limit_minutes,
    )
    notes = join_notes(push_job(work, job, message).notes)

    # Too many in a row: something in the card probably never finishes
    n_stops = count_trailing_outcomes(
        connection=work.connection,
        project=work.project_name,
        card_item_id=card.card_id,
        outcome=OUTCOME_TIMED_OUT,
    )
    if n_stops >= TIMEOUTS_BEFORE_BLOCKED:
        what = f"was stopped by the {limit_minutes}-minute time limit {n_stops} runs in a row"
        details = "Its work is pushed; something in it probably never finishes."
        woke = block_stuck_card(
            work,
            job,
            report.run_id,
            alert=f"{card.title!r} {what}, so it is Blocked. {details}",
            what=what,
            details=details,
        )
        return f"{work.label}: {card.title!r} timed out {n_stops} times, Blocked{notes}{woke}"

    # Otherwise the next run picks it up
    add_alert(
        connection=work.connection,
        project=work.project_name,
        kind=KIND_STOPPED,
        text=(
            f"{member.name}'s run on {card.title!r} was stopped by the {limit_minutes}-minute time limit. Its work "
            f"is kept, and the next run picks up where it left off."
        ),
        card_item_id=card.card_id,
    )
    line = f"{work.label}: {card.title!r} stopped by the time limit, resumes next{notes}"

    # Return output
    return line


# Decide whether a card whose run just ran out of context is blocked, or retried fresh
def is_context_full_blocked(connection: sqlite3.Connection, project_name: str, card_id: str) -> bool:
    """
    Return True once CONTEXT_FULLS_BEFORE_BLOCKED runs in a row on the card ran out of context; before that, the
    next run retries the card in a fresh session.
    """
    n_fills = count_trailing_outcomes(
        connection=connection,
        project=project_name,
        card_item_id=card_id,
        outcome=OUTCOME_CONTEXT_FULL,
    )
    is_blocked = n_fills >= CONTEXT_FULLS_BEFORE_BLOCKED
    return is_blocked


# Keep the work of a run that ran out of model context
def retry_after_context_full(work: WorkPass, job: CardJob, report: RunReport) -> str:
    """
    Keep the work of a run whose session outgrew the model's context. The next run retries once in a fresh session;
    a second in a row means the card is too big, and it is Blocked. Writes to the repos, the board and the state
    store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    report
        The run.
    --- Returns ---
        One line for the logs.
    """

    # Keep the work
    card, member = job.card, work.member
    message = f"{card.title}: work so far (run #{report.run_id} ran out of context)"
    notes = join_notes(push_job(work, job, message).notes)

    # Twice in a row: the card is probably too big for the model
    if is_context_full_blocked(work.connection, work.project_name, card.card_id):
        woke = block_stuck_card(
            work,
            job,
            report.run_id,
            alert=(
                f"{member.name} ran out of model context on {card.title!r} twice in a row, the second time in a "
                f"fresh session told to read less, so it is Blocked. Its work is pushed. The card is probably too "
                f"big for the model's context: split it, or give it to a bigger model. {report.error}"
            ),
            what="ran out of model context twice in a row",
            details=(
                f"The second run was in a fresh session, told to read less. Its work is pushed. {report.error or ''}"
            ).strip(),
        )
        return f"{work.label}: {card.title!r} ran out of context twice, Blocked{notes}{woke}"

    # Otherwise retry once, fresh
    add_alert(
        connection=work.connection,
        project=work.project_name,
        kind=KIND_STOPPED,
        text=(
            f"{member.name}'s run on {card.title!r} ran out of model context. Its work is kept, and the next run "
            f"retries once in a fresh session, starting from the progress note."
        ),
        card_item_id=card.card_id,
    )
    line = f"{work.label}: {card.title!r} ran out of context, retried fresh next{notes}"

    # Return output
    return line


# ------------------------------------
# --- Pull requests for finished work
# ------------------------------------

# Find the card's own pull request, or open it for finished work
def find_or_open_pull(
        work: WorkPass,
        job: CardJob,
        report: RunReport,
        *,
        should_open: bool,
    ) -> Tuple[PullRef | None, bool, str | None]:
    """
    Find the open pull request of the card's branch in the project's repo, or open one when finished work is ready
    for review, and record it against the card. Writes to the forge and the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    report
        The run.
    should_open
        True if the run finished with changes to review.
    --- Returns ---
        The pull request if there is one, whether this call opened it, and the error if opening failed.
    """

    # A folder that is not a repo has no pull request
    base = job.base
    if base is None:
        return None, False, None

    # Find it, or open it with the run's summary as its description
    card, forge = job.card, work.settings.forge
    pull = find_pull(forge, repo=job.repo, branch=job.branch)
    is_opened = False
    if pull is None and should_open:
        outcome = report.outcome
        body = build_pull_body(outcome=outcome)
        body += format_follow_ups(list_follow_up_titles_for_run(connection=work.connection, run_id=report.run_id))
        body += format_outcome_warnings(warnings=outcome.warnings if outcome is not None else [])
        closing = get_closing_text(job.board, card)
        if closing is not None:
            body += f"\n\n{closing}"
        try:
            pull = open_pull(forge, repo=job.repo, head=job.branch, base=base, title=card.title, body=body)
        except ToolError as error:
            return None, False, str(error)
        is_opened = True

    # Remember it against the card, since not every board shows pull requests
    if pull is not None:
        add_card_pull(
            work.connection,
            work.project_name,
            card_item_id=card.card_id,
            repo=job.repo,
            number=pull.number,
            url=pull.url,
        )

    # Return output
    return pull, is_opened, None


# Open a pull request in each of the card's other repos that changed
def open_other_pulls(work: WorkPass, job: CardJob, report: RunReport) -> Tuple[List[PullRef], List[str], bool]:
    """
    Find or open a pull request in each of the card's other repos that the run changed, and record each against the
    card. The platform never merges these: one is often a publish, which is the owner's. Writes to the forge and the
    state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run, finished.
    report
        The run.
    --- Returns ---
        The pull requests, a note per one opened, and whether opening any failed.
    """

    # Go through the other repos
    card, forge = job.card, work.settings.forge
    suggestions = list_follow_up_titles_for_run(connection=work.connection, run_id=report.run_id)
    summary = report.outcome.summary if report.outcome is not None else ""
    pulls: List[PullRef] = []
    notes: List[str] = []
    has_failed = False
    for other in job.others:

        # Find its pull request, or open one if the run changed the repo
        pull = find_pull(forge, repo=other.repo, branch=other.branch)
        if pull is None and has_diff(folder=other.folder, base=other.base):
            body = build_cross_pull_body(summary, card, project_repo=job.repo, suggestions=suggestions)
            try:
                pull = open_pull(
                    forge,
                    repo=other.repo,
                    head=other.branch,
                    base=other.base,
                    title=card.title,
                    body=body,
                )
            except ToolError as error:
                add_alert(
                    connection=work.connection,
                    project=work.project_name,
                    kind=KIND_SYNC,
                    card_item_id=card.card_id,
                    text=f"Could not open a pull request in {other.repo} for {card.title!r}: {error}",
                )
                has_failed = True
                continue
            notes.append(f"opened {other.repo}#{pull.number}")
        if pull is None:
            continue

        # Remember it against the card
        add_card_pull(
            work.connection,
            work.project_name,
            card_item_id=card.card_id,
            repo=other.repo,
            number=pull.number,
            url=pull.url,
        )
        pulls.append(replace(pull, repo=other.repo))

    # Return output
    return pulls, notes, has_failed


# ------------------------------------
# --- Recording a run's outcome
# ------------------------------------

# Answer the owner's message, or leave a later run's summary on its pull request
def post_run_reply(
        work: WorkPass,
        job: CardJob,
        report: RunReport,
        pull: PullRef | None,
        *,
        is_pull_opened: bool,
    ) -> None:
    """
    Reply where the owner wrote: on the pull request, else in the project's channel. A run nobody wrote to leaves its
    full summary on its pull request, so the pings can stay short; the run that opened the pull request already put
    it in the description. Writes to the forge and the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    report
        The run.
    pull
        The card's own pull request, if it has one.
    is_pull_opened
        True if this run opened it.
    """

    # Reply to a message on the pull request, or in the channel
    forge = work.settings.forge
    outcome_name = report.outcome.outcome if report.outcome is not None else OUTCOME_FAILED
    if job.message_text is not None and pull is not None:
        comment_on_pull(forge, repo=job.repo, number=pull.number, body=format_reply(report=report, pull=None))
    elif job.message_text is not None:
        add_alert(
            connection=work.connection,
            project=work.project_name,
            kind=KIND_REPLY,
            text=format_reply(report=report, pull=pull),
            card_item_id=job.card.card_id,
            speaker=work.member.name,
        )
    elif pull is not None and not is_pull_opened and outcome_name in (OUTCOME_DONE, OUTCOME_BLOCKED):
        comment_on_pull(forge, repo=job.repo, number=pull.number, body=format_run_comment(report=report))


# Pass a worker's question on
def post_question(work: WorkPass, card: Card, report: RunReport) -> str | None:
    """
    Post a worker's question for the owner and queue it for the project's manager, who answers what it can. Writes
    to the state store.

    --- Arguments ---
    work
        The pass.
    card
        The card the question is about.
    report
        The run that asked.
    --- Returns ---
        A note for the logs, or None if the run asked nothing.
    """

    # Only a run that needs the owner asks
    outcome = report.outcome
    if outcome is None or outcome.outcome != OUTCOME_NEEDS_OWNER:
        return None

    # Post it and queue it
    number = f"#{card.number} " if card.number is not None else ""
    add_alert(
        connection=work.connection,
        project=work.project_name,
        kind=KIND_QUESTION,
        text=f"Question on {number}{card.title}: {outcome.question}",
        card_item_id=card.card_id,
        speaker=work.member.name,
    )
    add_message(
        connection=work.connection,
        project=work.project_name,
        text=(
            f"{work.member.name} asks, on card {number}{card.title!r}: {outcome.question}\n"
            f"(Its summary: {outcome.summary})"
        ),
    )
    note = f"asked {work.entry.manager.name} a question"

    # Return output
    return note


# Record a run that ended with an outcome, or failed
def finish_job(work: WorkPass, job: CardJob, report: RunReport) -> str:
    """
    Record a run that reported an outcome, or failed: push its work, open pull requests for finished work, merge
    what may be merged at once, move the card, and tell the owner and the manager what they need to know. Writes to
    the repos, the forge, the board and the state store.

    --- Arguments ---
    work
        The pass.
    job
        The card that was run.
    report
        The run.
    --- Returns ---
        One line for the logs.
    """

    # Start from where the outcome sends the card
    card, connection, project_name = job.card, work.connection, work.project_name
    outcome = report.outcome
    outcome_name = outcome.outcome if outcome is not None else OUTCOME_FAILED
    is_done = outcome_name == OUTCOME_DONE
    status = OUTCOME_TO_STATUS[outcome_name]

    # An approved card, one the owner approved and so in Merge when its worker ran, stays in Merge through its fixes:
    # a progress run keeps it there, and a done run goes back to Merge below
    is_approved = card.status == Status.MERGE
    if is_approved and outcome_name == OUTCOME_PROGRESS:
        status = Status.MERGE
    notes: List[str] = [job.prepared.saved] if job.prepared.saved is not None else []
    warnings = outcome.warnings if outcome is not None else []
    if len(warnings) > 0:
        notes.append("outcome fixed up: " + "; ".join(warnings))

    # Commit and push the branch, whatever the outcome; finished work that cannot be pushed is Blocked
    message = build_run_commit_message(
        card.title,
        report.run_id,
        outcome_name,
        summary=outcome.summary if outcome is not None else None,
        error=report.error,
    )
    pushed = push_job(work, job, message)
    notes += pushed.notes
    if pushed.has_failed and is_done:
        status = Status.BLOCKED

    # The card's own pull request: found, or opened when finished work is ready for review
    should_open = is_done and pushed.is_changed and status == Status.REVIEW
    pull, is_pull_opened, problem = find_or_open_pull(work, job, report, should_open=should_open)
    if is_pull_opened and pull is not None:
        notes.append(f"opened pull request #{pull.number}")
    if problem is not None:
        add_alert(
            connection=connection,
            project=project_name,
            kind=KIND_SYNC,
            text=f"Could not open a pull request for {card.title!r}: {problem}",
            card_item_id=card.card_id,
        )
        status = Status.BLOCKED

    # A pull request in each of its other repos that changed
    pulls_other: List[PullRef] = []
    notes_other: List[str] = []
    if is_done and status == Status.REVIEW:
        pulls_other, notes_other, has_failed = open_other_pulls(work, job, report)
        notes += notes_other
        status = Status.BLOCKED if has_failed else status

    # Link the pull requests at the top of the card, so the card shows them
    if is_pull_opened or len(notes_other) > 0:
        try:
            link_card_pulls(connection, project_name, job.board, card, own=pull)
        except ToolError as error:
            add_alert(
                connection=connection,
                project=project_name,
                kind=KIND_SYNC,
                card_item_id=card.card_id,
                text=f"Could not link the pull requests on {card.title!r}: {error}",
            )

    # Merge it now if the card needs nobody's review and the agent asked for none
    is_owners = is_owner_review(card=card) or (outcome is not None and outcome.review)
    is_merged = False
    merge_error = None
    if pull is not None and is_done and status == Status.REVIEW and is_auto_merge(card=card) and not is_owners:
        merge_error = merge_pull(work.settings.forge, repo=job.repo, number=pull.number)
        is_merged = merge_error is None
        if is_merged:
            notes.append(f"merged pull request #{pull.number}")

    # Finished work with nothing left to review is Done; the rest waits for the manager, or for the owner
    if is_done and status == Status.REVIEW:
        status = get_done_status(has_own_pull=pull is not None, is_own_merged=is_merged, n_cross_pulls=len(pulls_other))
    status_finished = get_finished_status(
        status,
        outcome_name,
        is_owner_review=is_owners,
        merge_error=merge_error,
        is_approved=is_approved,
    )
    if status_finished == Status.MERGE and outcome_name == OUTCOME_DONE:
        add_message(
            connection=connection,
            project=project_name,
            text=(
                f"{card.title!r} is finished and in Merge: merge it when it is clean and its tests pass. Its pull "
                f"requests are at the top of the card."
            ),
            source_ref=f"merge-ready-run-{report.run_id}",
        )
    elif is_approved and outcome_name == OUTCOME_PROGRESS:
        # Still in Merge with work left: no worker picks it up on its own, so the manager is told to hand it on
        add_message(
            connection=connection,
            project=project_name,
            text=(
                f"{card.title!r} is in Merge, and its worker has not finished the fix: it has more to do. Tell its "
                f"worker to continue with `tell-worker`, or merge it once it is clean."
            ),
            source_ref=f"merge-unfinished-run-{report.run_id}",
        )
    status = status_finished

    # Reply where the owner wrote, or leave the summary on the pull request
    post_run_reply(work, job, report, pull, is_pull_opened=is_pull_opened)

    # Move the card and ping the owner when needed: from In Progress, where its start left it, or from Merge if approved
    status_from = card.status if is_approved else Status.IN_PROGRESS
    if status != status_from:
        move_card_and_post(
            connection,
            project_name,
            job.board,
            replace(card, status=status_from),
            status=status,
            pull=pull,
            speaker=work.member.name,
        )
    ping = build_outcome_ping(
        card,
        report,
        pull,
        is_merged=is_merged,
        merge_error=merge_error,
        cross_pulls=pulls_other,
    )
    if ping is not None:
        add_alert(connection=connection, project=project_name, kind=ping[0], text=ping[1], card_item_id=card.card_id)

    # A run that only resolved a conflict leaves the review the owner has not decided as it stands
    versions = list_card_reviews(project_name, card.card_id, reviews_dir=work.reviews_dir)
    is_waiting = len(versions) > 0 and versions[-1].decision == ""
    is_conflict_only = len(job.messages) > 0 and all(
        (message.source_ref or "").startswith(CONFLICT_REF_PREFIX) for message in job.messages
    )
    is_presented = is_waiting and is_conflict_only

    # Finished work that waits for the owner: its manager presents it, and the owner hears of it then
    if is_done and status == Status.REVIEW and is_presented:
        notes.append("its review stands, as only a conflict was resolved")
    elif is_done and status == Status.REVIEW:
        owner = work.entry.project.owner
        number = f" (#{card.number})" if card.number is not None else ""
        add_message(
            connection=connection,
            project=project_name,
            text=(
                f"Platform: present {card.title!r}{number} to {owner}. It is finished and waits in Review for "
                f"{owner}'s decision: make its slide deck and present it. {owner} has not been told yet."
            ),
            source_ref=f"present-run-{report.run_id}",
        )
        work.start_manager(project_name)
        notes.append("handed to the manager to present")

    # A failed run or a Blocked card: the manager hears about it now
    if outcome is None or status == Status.BLOCKED:
        note = wake_manager_for_card(
            connection,
            work.entry,
            replace(card, status=status),
            event_ref=f"run-{report.run_id}",
            what="failed" if outcome is None else f"ended {outcome_name}",
            details=build_wake_details(report=report, notes=notes),
            start_manager=work.start_manager,
        )
        notes += [note] if note != "" else []

    # A question goes to the owner and the manager; follow-ups wait for the manager
    question_note = post_question(work, card, report)
    notes += [question_note] if question_note is not None else []
    n_suggested = len(list_follow_up_titles_for_run(connection=connection, run_id=report.run_id))
    if n_suggested > 0:
        notes.append(f"suggested {n_suggested} follow-up(s) for the manager")

    # Summarize
    line = f"{work.label}: ran {card.title!r} (run #{report.run_id}) -> {outcome_name}, card {status}"
    line += join_notes(notes)

    # Return output
    return line


# ------------------------------------
# --- The pass
# ------------------------------------

# Run the worker's next card, holding its lock
def work_next_card(work: WorkPass, slot_files: List[IO[str]]) -> str:
    """
    Decide, run and record one card for the worker. The caller holds the worker's lock. Writes to the board, the
    forge, the worker's copy of the repo and the state store.

    --- Arguments ---
    work
        The pass.
    slot_files
        Filled with the run slot taken, for the caller to release.
    --- Returns ---
        One line saying what happened, for logs.
    """

    # The project's cards are those in its repo, and this worker's are those assigned to it
    connection, project = work.connection, work.entry.project
    repo = get_project_repo(project)
    if repo is None:
        return f"{work.label}: skipped, the project folder has no repo on the forge"
    board_all = load_board(get_board_source(work.settings, repo=repo))
    board = filter_member_board(board=board_all, entry=work.entry, member=work.member)

    # Decide
    decision = choose_card(work, board)
    card = decision.card
    if card is None:
        clear_waiting(connection=connection, project=work.line_key)
        return f"{work.label}: skipped, {decision.skip_reason}"

    # A card that changes other repos needs Write on each, checked before any run slot is taken
    line_blocked = block_for_access(work, board, card)
    if line_blocked is not None:
        return line_blocked

    # Its account on a usage limit: wait for the reset, out of line so other accounts run
    account = work.member.get_account()
    limited_until = check_limit(connection=connection, account=account, now=work.now)
    if limited_until is not None:
        clear_waiting(connection=connection, project=work.line_key)
        when = format_reset(until=limited_until, now=work.now, timezone=work.dispatcher.timezone)
        return f"{work.label}: skipped, account {account.name} is on a usage limit until {when}"

    # Wait for a run slot
    slot_file, n_ahead = take_turn(work, card)
    if slot_file is None:
        return f"{work.label}: waiting for a run slot ({n_ahead} ahead in line)"
    slot_files.append(slot_file)

    # Get the card's branch ready, then start the card
    job, line_prepared = prepare_job(work, board, decision, repo)
    if job is None:
        return line_prepared
    if decision.should_start:
        move_card_and_post(
            connection,
            project.name,
            board,
            card,
            status=Status.IN_PROGRESS,
            speaker=work.member.name,
        )

    # Run it
    report = run_job(work, job)

    # A usage limit is not a failure: keep the work and the messages, and hold the account
    if report.is_limited:
        return "\n".join(filter(None, [line_prepared, hold_for_limit(work, job, report)]))
    clear_limit(connection=connection, account=account)

    # The messages were handed over; record how the run ended
    mark_messages_consumed(connection=connection, message_ids=[message.message_id for message in job.messages])
    if report.is_timed_out:
        line = resume_after_time_limit(work, job, report)
    elif report.is_context_full:
        line = retry_after_context_full(work, job, report)
    else:
        line = finish_job(work, job, report)

    # Return output
    return "\n".join(filter(None, [line_prepared, line]))


# Run one worker's next card and record the result
def work_project(work: WorkPass) -> str:
    """
    One worker's pass: decide, run, push, open the pull request, move the card and post, for the cards of one
    project assigned to one worker. One pass per worker at a time. Writes to the board, the forge, the worker's copy
    of the repo and the state store.

    --- Arguments ---
    work
        The pass: the worker, its project and what it calls out to.
    --- Returns ---
        One line saying what happened, for logs.
    """

    # Paused card work starts nothing, however the worker was woken
    if is_paused(connection=work.connection, project=work.project_name):
        return f"{work.label}: skipped, card work is paused"

    # A worker the owner has taken to work in by hand starts nothing until it is handed back
    if is_held(connection=work.connection, project=work.project_name, worker=work.member.name):
        return f"{work.label}: skipped, the owner has its session"

    # Take the worker's lock
    lock_file = try_lock_worker(work.project_name, work.member.name, lock_dir=work.lock_dir)
    if lock_file is None:
        return f"{work.label}: skipped, a run is already going"

    # The owner may have taken the session between the check above and the lock: check again under the lock
    if is_held(connection=work.connection, project=work.project_name, worker=work.member.name):
        lock_file.close()
        return f"{work.label}: skipped, the owner has its session"

    # Work, then let go of the lock and the run slot
    slot_files: List[IO[str]] = []
    try:
        line = work_next_card(work, slot_files)
    finally:
        for slot_file in slot_files:
            slot_file.close()
        lock_file.close()

    # Return output
    return line


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs whole passes on real git repos, a memory board and forge, and a stand-in agent."""

    # Import test tools
    import os
    import tempfile
    from simplesoftwarefactory.roles.worker import RunReport
    from simplesoftwarefactory.outcome import FollowUp, Outcome
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.review_decks import Review, save_review
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.git_sync import IDENTITY_VARIABLES, _git
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.follow_ups import add_follow_ups
    from simplesoftwarefactory.state.holds import set_pause
    from simplesoftwarefactory.state.owner_sessions import add_owner_note, set_owner_hold
    from simplesoftwarefactory.state.runs import RunFinish, finish_run, start_run
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, Label, PullState
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

    # What a scenario sets up, and what it leaves behind
    @dataclass(frozen=True, kw_only=True)
    class Scenario:
        outcome       : Outcome | None = None
        error         : str | None = None
        is_limited    : bool = False
        is_timed_out  : bool = False
        is_full       : bool = False
        status        : Status = Status.TODO
        labels        : Tuple[str, ...] = ()
        is_changed    : bool = True
        is_push_fails : bool = False
        merge_error   : str | None = None
        has_pull      : bool = False
        message       : str | None = None
        message_ref   : str | None = None
        has_review    : bool = False
        n_runs_before : int = 0
        is_paused     : bool = False
        is_public_repo: bool = False
        is_owner_held: bool = False
        owner_notes  : Tuple[str, ...] = ()

    @dataclass(kw_only=True)
    class Record:
        line          : str = ""
        status        : Status | None = None
        posts         : List[str] = field(default_factory=list)
        n_pulls       : int = 0
        n_merged      : int = 0
        n_comments    : int = 0
        n_manager     : int = 0
        n_starts      : int = 0
        is_agent_run  : bool = False
        is_public_prompt: bool = False
        owner_notes  : List[str] = field(default_factory=list)
        is_pushed     : bool = False
        is_card_open  : bool = True
        pull_body     : str = ""
        message_last  : str = ""

    # A team and its limits
    repo = "grace/chess"
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=0,
        end_hour=24,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    now = datetime.now(UTC)

    # Run one scenario from scratch and record what it left
    def run_scenario(scenario: Scenario) -> Record:
        record = Record()
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            identity = ["-c", "user.name=t", "-c", "user.email=t@t"]

            # A remote with one commit, and the owner's checkout of it
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "project"])
            project_folder = root / "project"
            (project_folder / "README.md").write_text("Chess\n")
            _git(folder=project_folder, arguments=["add", "-A"])
            _git(folder=project_folder, arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=project_folder, arguments=["push", "-q", "origin", "HEAD:main"])
            if scenario.is_push_fails:
                hook = root / "remote.git" / "hooks" / "pre-receive"
                hook.write_text("#!/bin/sh\nexit 1\n")
                hook.chmod(0o755)

            # The project, its board with one card, and its forge
            entry = ProjectEntry(
                project=Project(name="Chess", folder=project_folder, board_number=1, owner="Ada", repo=repo),
                active=True,
                daily_cap=10,
                manager=Member(name="Mgr", agent=AGENT_CLAUDE_CODE),
                workers=[Member(name="Wk", agent=AGENT_QWEN_CODE)],
            )
            card = Card(
                card_id="I_5",
                title="Castling",
                body="Add castling.",
                status=scenario.status,
                number=5,
                url="https://b/5",
                done_when="Tests pass.",
                labels=scenario.labels,
            )
            board_store = MemoryBoard(cards=[card])
            forge_store = MemoryForge(merge_error=scenario.merge_error,
                                      public_repos={repo} if scenario.is_public_repo else set())
            settings = Settings(
                board=BoardSource(engine="memory", options={OPTION_STORE: board_store}),
                forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: forge_store}),
                chat=ChatSource(engine="memory"),
                checks="local",
            )
            connection = open_state(db_path=root / "state.db")
            branch = get_card_branch(card=card)
            if scenario.has_pull:
                open_pull(settings.forge, repo=repo, head=branch, base="main", title="Castling", body="")
            if scenario.message is not None:
                add_message(
                    connection=connection,
                    project="Chess",
                    text=scenario.message,
                    card_item_id="I_5",
                    source_ref=scenario.message_ref,
                )
            if scenario.has_review:
                save_review(
                    Review(key="", token="", project="Chess", card_id="I_5", card_title="Castling"),
                    reviews_dir=root / "reviews",
                )
            if scenario.is_paused:
                set_pause(connection=connection, scope="Chess")
            if scenario.is_owner_held:
                set_owner_hold(connection=connection, project="Chess", worker=entry.workers[0].name, head="",
                               session_ref=None)
            for note in scenario.owner_notes:
                add_owner_note(connection=connection, project="Chess", worker=entry.workers[0].name, text=note)

            # Earlier runs on the card that ended the way this one will
            outcome_name = OUTCOME_FAILED
            if scenario.outcome is not None:
                outcome_name = scenario.outcome.outcome
            elif scenario.is_limited:
                outcome_name = OUTCOME_LIMITED
            elif scenario.is_timed_out:
                outcome_name = OUTCOME_TIMED_OUT
            elif scenario.is_full:
                outcome_name = OUTCOME_CONTEXT_FULL
            def log_run() -> int:
                run_id = start_run(connection, "Chess", AGENT_QWEN_CODE, "I_5", "Castling", worker="Wk")
                finish = RunFinish(
                    session_ref="s",
                    outcome=outcome_name,
                    summary=None,
                    question=None,
                    error=scenario.error,
                    input_tokens=1,
                    output_tokens=1,
                    cost_usd=0.0,
                )
                finish_run(connection=connection, run_id=run_id, finish=finish)
                return run_id
            for _ in range(scenario.n_runs_before):
                log_run()

            # The stand-in agent: changes a file, logs its run and reports the scenario's ending
            def run_card(
                    connection_run: sqlite3.Connection,
                    project: Project,
                    card_run: Card,
                    *,
                    folder: Path,
                    branch: str | None,
                    message: str | None,
                    author: Identity,
                    **options: object,
                ) -> RunReport:
                record.is_agent_run = True
                record.is_public_prompt = bool(options.get("is_public"))
                given = options.get("owner_notes")
                record.owner_notes = list(given) if isinstance(given, list) else []
                assert author.name == "bot" and branch == get_card_branch(card=card_run)
                assert message == scenario.message
                if scenario.is_changed:
                    (folder / "castling.py").write_text("def castle(): ...\n")
                run_id = log_run()
                if scenario.outcome is not None:
                    add_follow_ups(connection, run_id, "Chess", scenario.outcome.follow_ups)
                report = RunReport(
                    run_id=run_id,
                    outcome=scenario.outcome,
                    error=scenario.error,
                    is_limited=scenario.is_limited,
                    is_timed_out=scenario.is_timed_out,
                    is_context_full=scenario.is_full,
                )
                return report

            # Run the pass
            starts: List[str] = []
            work = WorkPass(
                settings=settings,
                connection=connection,
                entry=entry,
                member=entry.workers[0],
                dispatcher=dispatcher,
                now=now,
                run_card=run_card,
                start_manager=starts.append,
                start_overseer=starts.append,
                lock_dir=root / "locks",
                workers_dir=root / "workers",
                reviews_dir=root / "reviews",
            )
            record.line = work_project(work)

            # Record what it left
            record.status = board_store.cards[0].status
            record.is_card_open = board_store.cards[0].is_open
            record.posts = [row["kind"] for row in list_unsent_alerts(connection=connection)]
            record.n_pulls = len(forge_store.pulls) - (1 if scenario.has_pull else 0)
            record.n_merged = len([stored for stored in forge_store.pulls if stored.pull.state == PullState.MERGED])
            record.n_comments = sum(len(stored.comments) for stored in forge_store.pulls)
            record.pull_body = forge_store.pulls[-1].body if len(forge_store.pulls) > 0 else ""
            messages = list_pending_messages(connection=connection, project="Chess")
            record.n_manager = len([message for message in messages if message.card_item_id is None])
            record.message_last = messages[-1].text if len(messages) > 0 else ""
            record.n_starts = len(starts)
            shown = _git(folder=root / "remote.git", arguments=["show", f"{branch}:castling.py"])
            record.is_pushed = shown.returncode == 0
            connection.close()
        return record

    # Build an outcome the agent reports
    def make_outcome(
            name: str,
            *,
            question: str | None = None,
            follow_ups: List[FollowUp] | None = None,
            review: bool = False,
        ) -> Outcome:
        outcome = Outcome(
            outcome=name,
            summary="What the run did.",
            question=question,
            follow_ups=follow_ups or [],
            review=review,
        )
        return outcome

    # Run a scenario and check where the card ended, the posts stored and the log line
    def check(scenario: Scenario, status: Status, posts: List[str], line: str) -> Record:
        record = run_scenario(scenario)
        assert record.status == status, (record.status, record.line)
        assert record.posts == posts, (record.posts, record.line)
        assert line in record.line, record.line
        return record

    # Git identity from the environment would override the platform's in these repos
    saved = {name: os.environ.pop(name) for name in IDENTITY_VARIABLES if name in os.environ}
    try:
        done = make_outcome("done")
        moved = "moved"

        # Finished work opens a pull request and waits in Merge, with a note queued for the manager
        record = check(Scenario(outcome=done), Status.MERGE, [moved, moved], "-> done, card Merge")
        assert (record.n_pulls, record.n_merged, record.n_manager) == (1, 0, 1) and record.is_pushed
        assert "opened pull request #1" in record.line and "What the run did." in record.pull_body

        # The worker is told about the public-repo rule only when its repo is public
        assert not record.is_public_prompt
        record = check(Scenario(outcome=done, is_public_repo=True), Status.MERGE, [moved, moved], "-> done, card Merge")
        assert record.is_public_prompt

        # An auto-merge card is merged at once and goes straight to Done
        record = check(
            Scenario(outcome=done, labels=(Label.AUTO_MERGE,)),
            Status.DONE,
            [moved, moved],
            "merged pull request #1",
        )
        assert (record.n_pulls, record.n_merged, record.n_manager) == (1, 1, 0)

        # The owner's review: the card's label, the worker's request, or a merge that failed. The manager is handed
        # the card to present, and only the failed merge is pinged from here
        for scenario, posts in [
            (Scenario(outcome=done, labels=(Label.OWNER_REVIEW,)), [moved, moved]),
            (Scenario(outcome=make_outcome("done", review=True), labels=(Label.AUTO_MERGE,)), [moved, moved]),
            (Scenario(outcome=done, labels=(Label.AUTO_MERGE,), merge_error="not mergeable"), [moved, moved, "review"]),
        ]:
            record = check(scenario, Status.REVIEW, posts, "-> done, card Review")
            assert (record.n_pulls, record.n_merged, record.n_manager, record.n_starts) == (1, 0, 1, 1)
            assert record.message_last.startswith("Platform: present 'Castling' (#5) to Ada.")
            assert "handed to the manager to present" in record.line

        # A run that only resolved a conflict leaves a review the owner has not decided alone; with other notes,
        # or with no review waiting, the card is presented again
        fixed = Scenario(
            outcome=done,
            labels=(Label.OWNER_REVIEW,),
            message="Your PR conflicts.",
            message_ref=f"{CONFLICT_REF_PREFIX}1:abc",
            has_review=True,
        )
        record = check(fixed, Status.REVIEW, [moved, moved], "its review stands, as only a conflict was resolved")
        assert (record.n_manager, record.n_starts) == (0, 0)
        for scenario in (replace(fixed, message_ref=None), replace(fixed, has_review=False)):
            record = check(scenario, Status.REVIEW, [moved, moved], "handed to the manager to present")
            assert (record.n_manager, record.n_starts) == (1, 1)

        # Finished with nothing to review goes straight to Done, with no pull request
        record = check(Scenario(outcome=done, is_changed=False), Status.DONE, [moved, moved], "-> done, card Done")
        assert record.n_pulls == 0

        # A push that fails blocks finished work and wakes the manager
        record = check(
            Scenario(outcome=done, is_push_fails=True),
            Status.BLOCKED,
            [moved, "sync_failed", moved],
            "push FAILED",
        )
        assert (record.n_pulls, record.n_manager, record.n_starts) == (0, 1, 1)

        # A later run on a card with a pull request comments on it and opens no second one
        for message in (None, "Rename it."):
            scenario = Scenario(outcome=done, status=Status.IN_PROGRESS, has_pull=True, message=message)
            record = check(scenario, Status.MERGE, [moved], "-> done, card Merge")
            assert (record.n_pulls, record.n_comments) == (0, 1)

        # An approved card woken to fix a conflict is worked in Merge, never moved to In Progress, and goes back to
        # Merge when the fix is done, even when the owner reviews it; a failed merge still comes to the owner
        approved = Scenario(
            status=Status.MERGE,
            has_pull=True,
            message="Your PR conflicts.",
            message_ref=f"{CONFLICT_REF_PREFIX}1:abc",
        )
        record = check(replace(approved, outcome=done), Status.MERGE, [], "-> done, card Merge")
        assert (record.n_pulls, record.n_comments, record.n_starts, record.n_manager) == (0, 1, 0, 1)
        owned = replace(approved, outcome=done, labels=(Label.OWNER_REVIEW,))
        record = check(owned, Status.MERGE, [], "-> done, card Merge")
        assert (record.n_comments, record.n_starts, record.n_manager) == (1, 0, 1)
        failed = replace(approved, outcome=done, labels=(Label.AUTO_MERGE,), merge_error="not mergeable")
        record = check(failed, Status.REVIEW, [moved, "review"], "-> done, card Review")
        assert (record.n_manager, record.n_starts) == (1, 1)

        # A fix run that makes progress keeps the card in Merge and asks the manager to hand the fix on
        record = check(replace(approved, outcome=make_outcome("progress")), Status.MERGE, [], "-> progress, card Merge")
        assert (record.n_comments, record.n_starts, record.n_manager) == (1, 0, 1) and record.is_pushed

        # A fix run that ends blocked still blocks the card: a stuck fix is for the manager to look at
        blocked = replace(approved, outcome=make_outcome("blocked"))
        record = check(blocked, Status.BLOCKED, [moved, "blocked"], "woke Mgr")
        assert (record.n_starts, record.n_manager) == (1, 1)

        # Follow-ups are noted for the manager and listed in the pull request
        follow_ups = [FollowUp(title="Add en passant", why="Not covered.")]
        record = check(
            Scenario(outcome=make_outcome("done", follow_ups=follow_ups)),
            Status.MERGE,
            [moved, moved],
            "suggested 1 follow-up(s)",
        )
        assert "- Add en passant" in record.pull_body

        # Progress keeps the card In Progress; its work is still pushed
        record = check(
            Scenario(outcome=make_outcome("progress")),
            Status.IN_PROGRESS,
            [moved],
            "-> progress, card In Progress",
        )
        assert record.is_pushed and record.n_pulls == 0

        # Blocked and failed runs block the card and wake the manager; their work is still pushed
        endings = [(Scenario(outcome=make_outcome("blocked")), "blocked"), (Scenario(error="crashed"), "failed")]
        for scenario, post in endings:
            record = check(scenario, Status.BLOCKED, [moved, moved, post], "woke Mgr")
            assert record.is_pushed and (record.n_manager, record.n_starts) == (1, 1)

        # A question goes to the manager and the card stays In Progress
        record = check(
            Scenario(outcome=make_outcome("needs_owner", question="Chess960 too?")),
            Status.IN_PROGRESS,
            [moved, "question"],
            "asked Mgr a question",
        )
        assert (record.n_manager, record.n_starts) == (1, 0)

        # A usage limit is a wait: the card stays, the work is pushed, the owner hears once
        record = check(
            Scenario(error="You have hit your usage limit", is_limited=True),
            Status.IN_PROGRESS,
            [moved, "usage_limit"],
            "usage limit reached",
        )
        assert record.is_pushed and record.n_manager == 0

        # A run stopped by the time limit resumes next time; the third in a row blocks the card
        stopped = Scenario(error="timed out", is_timed_out=True)
        check(stopped, Status.IN_PROGRESS, [moved, "stopped"], "stopped by the time limit, resumes next")
        record = check(
            replace(stopped, status=Status.IN_PROGRESS, n_runs_before=2),
            Status.BLOCKED,
            [moved, "blocked"],
            "timed out 3 times, Blocked",
        )
        assert record.is_pushed and record.n_starts == 1

        # A run out of context is retried fresh once; the second in a row blocks the card
        full = Scenario(error="context", is_full=True)
        check(full, Status.IN_PROGRESS, [moved, "stopped"], "ran out of context, retried fresh next")
        record = check(
            replace(full, status=Status.IN_PROGRESS, n_runs_before=1),
            Status.BLOCKED,
            [moved, "blocked"],
            "ran out of context twice, Blocked",
        )
        assert record.is_pushed and record.n_starts == 1

        # A worker the owner holds starts no run; the card waits where it is
        record = check(Scenario(outcome=done, is_owner_held=True), Status.TODO, [],
                       "skipped, the owner has its session")
        assert not record.is_agent_run

        # A run after a hand-back is given the owner's note, and the card runs as usual
        note = "The owner worked in this session by hand, and made no commits."
        record = check(Scenario(outcome=done, owner_notes=(note,)), Status.MERGE, [moved, moved], "-> done, card Merge")
        assert record.is_agent_run and record.owner_notes == [note]

        # Paused work and an empty queue start no agent
        record = check(Scenario(outcome=done, is_paused=True), Status.TODO, [], "skipped, card work is paused")
        assert not record.is_agent_run
        record = check(Scenario(outcome=done, status=Status.BLOCKED), Status.BLOCKED, [], "skipped, ")
        assert not record.is_agent_run
    finally:
        os.environ.update(saved)

    # A start that fails the same way three times in a row tells the manager once, and a different error starts the
    # count again. Only the fields skip_start uses are stood in for
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        when = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
        stand_in: Any = SimpleNamespace(connection=connection, project_name="Bird Notes",
                                        member=SimpleNamespace(name="Ada"), now=when)
        def pending_about_starts() -> List[str]:
            messages = list_pending_messages(connection=connection, project="Bird Notes")
            return [message.text for message in messages if "failed to start" in message.text]
        for _ in range(2):
            assert skip_start(stand_in, error="could not lock", line="skipped", notes=[]) == "skipped"
        assert pending_about_starts() == []
        skip_start(stand_in, error="could not lock", line="skipped", notes=["Ada: removed empty lock"])
        assert len(pending_about_starts()) == 1 and "failed to start 3 runs in a row" in pending_about_starts()[0]
        skip_start(stand_in, error="could not lock", line="skipped", notes=[])
        assert len(pending_about_starts()) == 1
        skip_start(stand_in, error="other error", line="skipped", notes=[])
        assert len(pending_about_starts()) == 1
        clear_start_failures(connection=connection, project="Bird Notes", worker="Ada")
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
