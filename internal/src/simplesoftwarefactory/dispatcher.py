# Documentation
"""
Dispatcher

The work cycle (design.md section 2). A timer calls run_cycle every 15 minutes; it checks each
active project and starts one worker per project. Each worker (work_project) holds that
project's lock, so a project never has two runs at once, while a long run never holds up the
other projects.

Every card is an issue whose work goes on its own branch and reaches the owner as a pull request.

A worker:
1. Decides what to work. Feedback comes first: comments on a card's pull request, or a message
   the project's manager passed on (manager.py), resume that card. Otherwise:
   nothing if the daily cap is reached; else the In Progress card, or the top To Do card whose
   blockers are all closed. Nothing pauses the whole project. Backlog is never picked. A card
   whose Repos field names other repos needs the bot to have Write on each: if it lacks any,
   access is requested (repo_access.request_access) and the card moves to Blocked, so the
   worker moves on, without taking a run slot.
2. Skips the run if its backend is on a usage limit (usage_limits.check_limit), without taking
   a place in line. Otherwise waits its turn: at most max_concurrent_runs workers run at once
   across all projects. When a run slot frees, a worker whose card is due within
   due_window_hours takes it first, earliest due first; then the one that has waited longest.
   Routine work that has waited ROUTINE_MAX_WAIT goes ahead like a card due then, so it never
   starves (a worker without a slot exits; its project keeps its place in line for the next
   cycle). Managers don't count.
3. Makes the folder match the card's branch on GitHub, and runs the card through the launcher.
   Work GitHub doesn't have is never reset: it is pushed first (git_sync.prepare_branch), to a
   rescue/ branch with a ping if it was on the default branch; if it can't be pushed, the run
   is skipped with an alert. The card's other repos are cloned into the folder's .repos/ on first
   use and prepared the same way, on the card's prefixed branch there (prepare_other_repos), and
   the prompt names each checkout. The agent is never told to stop early; the run time limit is
   only a safety net for a run that never finishes.
4. Commits leftover changes as the bot and pushes the branch (git_sync) after every run,
   whatever its outcome: done, progress, needs the owner, blocked, failed, usage-limited or timed
   out, and each of the card's other repos the same way. A failed run's commit says it failed.
   A push that fails is reported in needs-you. A run
   stopped by the time limit counts as progress: its work is pushed, the card stays In
   Progress, and the next run resumes the session, told why it was stopped. Only
   TIMEOUTS_BEFORE_BLOCKED in a row block the card.
   A run whose session outgrew the model's context (context_full) is kept and pushed the same
   way, and the next run starts a fresh session, told to start from the progress note and read
   less. If that one fills up too (CONTEXT_FULLS_BEFORE_BLOCKED in a row), the card is Blocked.
5. On done, opens a pull request that closes the card's issue (if none is open yet and the
   branch really changes something, git_sync.has_diff). Each other repo whose branch changed gets
   a pull request too, opened by the platform, linking the card and recorded against it
   (add_cross_pull). A finished card goes to Merge, where its manager merges its pull
   requests when they are clean and tested (and a message tells the manager so). Only a card
   labeled owner-review (or review), a worker's review request, or a merge the platform could not
   make waits in Review, with a ping to the owner. A card labeled auto-merge has its own pull
   request merged right away and goes to Done, unless it is for the owner's review or GitHub
   refuses the merge. A question (needs_owner) is posted in
   the project's channel under the worker's
   name and handed to the project's manager; the card stays In Progress and the project waits
   until the manager answers it or escalates it to the owner (moving the card to Review). Blocked or
   failed -> Blocked, progress -> stays In Progress. A run the agent refused because its usage
   limit was reached changes nothing (beyond pushing anything it wrote): the card stays In
   Progress, the owner's messages stay queued,
   and the run doesn't count toward the daily cap. No run starts on that backend again until
   the reset time its error gives (or a default back-off), for any project; other backends
   keep running, the owner is told once, and work resumes by itself after the reset
   (usage_limits.py). Done with nothing to review (no repo, no changes) -> Done. A card's
   optional Base branch replaces the repo's default branch throughout.
6. Stores posts for Discord (see posts.py): every card move, pings for the owner, and the agent's
   reply when it answered a message. A failed run, and every move of a worker's card to
   Blocked (here, after TIMEOUTS_BEFORE_BLOCKED stops, or a pull request closed unmerged),
   also wakes the project's manager with what happened (wake_manager_for_card), at most
   MAX_MANAGER_WAKES times per card a day; after that the owner is pinged instead. Follow-ups are
   suggestions: they are listed in the pull request and shown to the manager, which decides
   what becomes a card.

Each cycle, even outside working hours, watches pull requests (check_reviews), a card's own and
those in its other repos together (decide_review): when all have merged the card moves to Done
(its issue closed if no own pull request closed it), one closed without merging with none open
moves it to Blocked with a ping, and new comments on any open one are queued for the agent.
Projects with feedback waiting get a worker, and
projects with Discord messages waiting get their manager, at any hour. In working hours the
cycle also runs the stall check (an In Progress card with no run for stall_hours is reported
once a day), reports cards due within due_window_hours that aren't In Progress (once a day
each), stores each project's morning summary in its first cycle of the day, and starts
every active project's worker. The Discord bridge sends whatever is
stored, and starts the manager when the owner writes.

Decisions are pure functions (decide_work, find_stalls, ...) tested offline. The I/O wrappers
talk to GitHub, git, the agent and the state store.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Callable, Dict, List
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry

# Regular imports
import os
import sys
from typing import IO
from pathlib import Path
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, UTC

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, has_alert_since, list_unsent_alerts
from simplesoftwarefactory.state.cards import CrossPull, add_cross_pull, has_repeated, list_cross_pulls, mark_repeated
from simplesoftwarefactory.state.follow_ups import list_follow_up_titles_for_run
from simplesoftwarefactory.state.holds import is_paused
from simplesoftwarefactory.state.messages import add_message, count_messages_since, list_message_refs
from simplesoftwarefactory.state.messages import list_pending_messages, mark_messages_consumed
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_CONTEXT_FULL, OUTCOME_FAILED, OUTCOME_LIMITED
from simplesoftwarefactory.state.runs import OUTCOME_TIMED_OUT, RunFinish, count_runs_since, count_trailing_outcomes
from simplesoftwarefactory.state.runs import finish_run, get_last_run_for_card, list_runs_between, start_run
from simplesoftwarefactory.state.store import STATE_HOME, open_state
from simplesoftwarefactory.state.waiting import clear_waiting, list_waiting_ahead, mark_waiting
from simplesoftwarefactory.utils.locks import try_lock
from simplesoftwarefactory.utils.processes import start_background
from simplesoftwarefactory.settings import REPO_ROOT, get_git_login
from simplesoftwarefactory.launcher import RunReport, run_card
from simplesoftwarefactory.utils.github_api import GitHubApiError, run_graphql, run_rest
from simplesoftwarefactory.git_sync import SyncResult, get_github_repo, prepare_branch
from simplesoftwarefactory.datatypes.pulls import Identity
from simplesoftwarefactory.git_sync import GitLogin, sync_branch
from simplesoftwarefactory.git_sync import ensure_clone
from simplesoftwarefactory.git_sync import OTHER_REPOS_DIR, OtherRepo, clone_repo
from simplesoftwarefactory.git_sync import ensure_local_exclude, has_diff
from simplesoftwarefactory import repo_access
from simplesoftwarefactory.registry import find_entry, find_member, load_registry
from simplesoftwarefactory.forge.engines.github.pulls import comment_on_pull, fetch_pull_status
from simplesoftwarefactory.forge.engines.github.pulls import merge_pull, open_pull_request
from simplesoftwarefactory.forge.engines.github.pulls import fetch_pull_state
from simplesoftwarefactory.board.engines.github_projects.api import Board, Card, PullRef, edit_card, set_pull_links
from simplesoftwarefactory.board.engines.github_projects.api import set_top_line, get_top_line, PULL_OPEN
from simplesoftwarefactory.board.engines.github_projects.api import get_card_branch, get_open_pull
from simplesoftwarefactory.board.engines.github_projects.api import is_auto_merge, get_cross_branch, close_issue_done
from simplesoftwarefactory.board.engines.github_projects.api import is_owner_review
from simplesoftwarefactory.board.engines.github_projects.api import load_board, move_card, select_next_card
from simplesoftwarefactory.board.engines.github_projects.api import sync_worker_options, ensure_text_fields
from simplesoftwarefactory.board.engines.github_projects.api import set_text_field
from simplesoftwarefactory.board.engines.github_projects.api import sync_status_options
from simplesoftwarefactory.board.engines.github_projects.api import add_issue_card, set_card_worker, set_done_when
from simplesoftwarefactory.board.engines.github_projects.api import set_label
from simplesoftwarefactory.board.engines.github_projects.api import wait_for_card, FIELD_BASE_BRANCH, FIELD_REPEAT
from simplesoftwarefactory.board.engines.github_projects.api import FIELD_REPEAT_UNTIL, FIELD_START, SCHEDULE_FIELDS
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_BACKLOG, STATUS_TODO
from simplesoftwarefactory.board.engines.github_projects.api import build_board_readme, update_board_readme
from simplesoftwarefactory.schedule import format_time, get_next_start, parse_time
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_BLOCKED, STATUS_DONE, STATUS_IN_PROGRESS
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_REVIEW, STATUS_MERGE, PULL_MERGED
from simplesoftwarefactory.board.engines.github_projects.api import MERGEABLE_CONFLICTING, MERGEABLE_UNKNOWN
from simplesoftwarefactory.outcome import OUTCOME_BLOCKED, OUTCOME_DONE, OUTCOME_NEEDS_OWNER
from simplesoftwarefactory.outcome import OUTCOME_PROGRESS, Outcome, cut_headline
from simplesoftwarefactory.posts import KIND_BLOCKED, KIND_CLOSED, KIND_FAILED, KIND_MOVED
from simplesoftwarefactory.posts import KIND_QUESTION, KIND_REPLY, KIND_REVIEW, KIND_STALLED
from simplesoftwarefactory.posts import KIND_SUMMARY, KIND_SYNC, build_morning_summary
from simplesoftwarefactory.posts import KIND_CONFLICT, KIND_NEEDS_OWNER
from simplesoftwarefactory.posts import KIND_DUE, KIND_SCHEDULED, KIND_STOPPED
from simplesoftwarefactory.posts import get_channel_name
from simplesoftwarefactory import usage_limits


# ------------------------------------
# --- Constants
# ------------------------------------

# Where per-project lock files live, and the run slots' lock files among them
LOCK_DIR = STATE_HOME / "simplesoftwarefactory" / "locks"
SLOT_PREFIX = "run-slot-"

# A project that has not checked in line for this long lost its place (its worker crashed)
WAITING_STALE = timedelta(minutes=40)

# The manager is woken about one card's failures at most this often in WAKE_WINDOW; after that
# The owner is pinged instead, so a card that keeps failing can't loop the manager
MAX_MANAGER_WAKES = 3

# How a message asking a worker to resolve its conflicting pull request is keyed:
# conflict:<pull number>:<head commit>
CONFLICT_REF_PREFIX = "conflict:"
# Routine work that has waited this long for a run slot goes ahead like a card due then, so
# due-soon cards never starve it
ROUTINE_MAX_WAIT = timedelta(hours=12)

# What to say about a due-soon card that isn't In Progress, by its status
DUE_HINTS = {
    STATUS_TODO:    "Move it to the top of To Do so its worker takes it next.",
    STATUS_REVIEW:  "It's waiting for your review.",
    STATUS_MERGE:   "It's approved and waiting for the manager to merge it.",
    STATUS_BLOCKED: "It's Blocked; the card says why.",
    STATUS_BACKLOG: "It's in Backlog, so nothing will pick it up.",
}

WAKE_WINDOW = timedelta(hours=24)

# How much of an error or summary the manager's message carries
WAKE_DETAIL_CHARS = 800

# Runs in a row stopped by the time limit before the card is moved to Blocked
TIMEOUTS_BEFORE_BLOCKED = 3

# Runs in a row that ran out of context before the card is moved to Blocked: one fresh retry
CONTEXT_FULLS_BEFORE_BLOCKED = 2

# Where each worker's copy of its project's repo lives: workers/<project>/<worker>
WORKERS_DIR = STATE_HOME / "simplesoftwarefactory" / "workers"

# Where worker logs go, and the script a worker runs
LOG_DIR = STATE_HOME / "simplesoftwarefactory" / "logs"
DISPATCH_SCRIPT = REPO_ROOT / "scripts" / "dispatch.py"

# Card status for each outcome (done becomes Done instead when there is nothing to review)
OUTCOME_TO_STATUS = {
    OUTCOME_DONE:         STATUS_REVIEW,
    OUTCOME_PROGRESS:     STATUS_IN_PROGRESS,
    OUTCOME_BLOCKED:      STATUS_BLOCKED,
    OUTCOME_NEEDS_OWNER:   STATUS_IN_PROGRESS,
    OUTCOME_FAILED: STATUS_BLOCKED,
}



# ------------------------------------
# --- Data structures
# ------------------------------------

# What a worker should do for one project
@dataclass(frozen=True)
class Decision:
    """
    The dispatcher's choice for one project in one cycle.

    Attributes
    ----------
    card : Card | None
        The card to work, or None to skip.
    start_card : bool
        True if the card must first be moved to In Progress.
    skip_reason : str | None
        Why the project is skipped. None when there is a card.
    messages : List[PendingMessage]
        Pull request feedback, or messages the manager passed on, handed to this run.
    """

    card        : Card | None
    start_card  : bool
    skip_reason : str | None
    messages    : List[PendingMessage] = field(default_factory=list)


# ------------------------------------
# --- Decisions (pure)
# ------------------------------------

# Check whether runs may start now
def is_working_hours(now: datetime, dispatcher: DispatcherSettings) -> bool:
    """
    Return True if a run may start at this time.

    Parameters
    ----------
    now : datetime
        Time zone aware current time.
    dispatcher : DispatcherSettings
        Working hours and time zone.

    Returns
    -------
    bool
        Whether now falls inside working hours, in the dispatcher's time zone.
    """

    # Compare local hour
    hour_local = now.astimezone(ZoneInfo(dispatcher.timezone)).hour
    working = dispatcher.start_hour <= hour_local < dispatcher.end_hour

    # Return output
    return working


# Find the start of the current day in the dispatcher's time zone
def get_start_of_day(now: datetime, dispatcher: DispatcherSettings) -> datetime:
    """Return local midnight of the current day, as a time zone aware datetime."""
    now_local = now.astimezone(ZoneInfo(dispatcher.timezone))
    return now_local.replace(hour=0, minute=0, second=0, microsecond=0)


# Decide what one project should work on
def decide_work(
    board: Board,
    runs_today: int,
    daily_cap: int,
    *,
    messages: List[PendingMessage] | None = None,
    waiting_card_ids: List[str] | None = None,
    now: datetime | None = None,
    timezone: str = "UTC",
) -> Decision:
    """
    Choose a project's card for this cycle, or why to skip it.

    Parameters
    ----------
    board : Board
        The project's board.
    runs_today : int
        Runs the project has started today.
    daily_cap : int
        Maximum runs per day.
    messages : List[PendingMessage] | None
        Waiting feedback for cards. It is always handled, even past the daily cap. Messages
        without a card are the manager's and are ignored here.
    waiting_card_ids : List[str] | None
        Cards whose question is waiting for the manager's answer. While one waits, the project
        waits too.
    now : datetime | None
        Time zone aware current time: To Do cards whose Start hasn't come are left. None
        ignores start times.
    timezone : str
        The dispatcher's time zone, for starts without an offset.

    Returns
    -------
    Decision
        The card to work, or the reason to skip.
    """

    # Feedback on a card's pull request resumes that card
    messages = messages or []
    for card in board.cards:
        card_messages = [message for message in messages if message.card_item_id == card.item_id]
        if len(card_messages) > 0:
            start = card.status != STATUS_IN_PROGRESS
            return Decision(card=card, start_card=start, skip_reason=None, messages=card_messages)

    # Wait while a question is with the manager
    for card in board.cards:
        if card.item_id in (waiting_card_ids or []) and card.status == STATUS_IN_PROGRESS:
            reason = f"waiting for an answer to the question on {card.title!r}"
            return Decision(card=None, start_card=False, skip_reason=reason)

    # Skip when the daily cap is reached
    if runs_today >= daily_cap:
        reason = f"daily cap of {daily_cap} runs reached"
        return Decision(card=None, start_card=False, skip_reason=reason)

    # Continue the card already In Progress
    for card in board.cards:
        if card.status == STATUS_IN_PROGRESS:
            return Decision(card=card, start_card=False, skip_reason=None)

    # Otherwise start the top To Do card whose blockers are closed and whose start has come
    card_next = select_next_card(board=board, now=now, timezone=timezone)
    if card_next is not None:
        return Decision(card=card_next, start_card=True, skip_reason=None)

    # Nothing to do
    reason = "nothing In Progress, and nothing in To Do that is free to start"
    decision = Decision(card=None, start_card=False, skip_reason=reason)
    return decision


# Find the team member a card belongs to
def get_card_member(entry: ProjectEntry, card: Card) -> Member:
    """
    Return the team member a card is assigned to (its Worker field), or the project's first
    worker when nobody is, or the name is not on this project's team.
    """
    member = find_member(entry=entry, name=card.worker)
    return member if member is not None else entry.workers[0]


# Check whether a card is the manager's
def is_manager_card(entry: ProjectEntry, card: Card) -> bool:
    """Return True if a card is assigned to the project's manager."""
    return get_card_member(entry=entry, card=card).name == entry.manager.name


# Keep only one worker's cards
def filter_member_board(board: Board, entry: ProjectEntry, member: Member) -> Board:
    """Return the board with only the cards that belong to this team member, in board order."""
    cards = [card for card in board.cards
             if get_card_member(entry=entry, card=card).name == member.name]
    return Board(schema=board.schema, cards=cards)


# Pick the manager's next card
def select_manager_card(
    board: Board,
    entry: ProjectEntry,
    now: datetime | None = None,
    timezone: str = "UTC",
) -> Card | None:
    """
    Return the manager's card to work: its In Progress card, else its top To Do card whose
    blockers are all closed and whose start has come, else None.
    """
    cards = filter_member_board(board=board, entry=entry, member=entry.manager).cards
    for card in cards:
        if card.status == STATUS_IN_PROGRESS:
            return card
    return select_next_card(board=Board(schema=board.schema, cards=cards), now=now,
                            timezone=timezone)


# Decide whether a card whose run just ran out of context is blocked, or retried fresh
def is_context_full_blocked(connection: sqlite3.Connection, project: str,
                            card_item_id: str) -> bool:
    """Return True once CONTEXT_FULLS_BEFORE_BLOCKED runs in a row on the card ran out of
    context; before that, the next run retries the card in a fresh session."""
    fills = count_trailing_outcomes(connection=connection, project=project,
                                          card_item_id=card_item_id,
                                          outcome=OUTCOME_CONTEXT_FULL)
    return fills >= CONTEXT_FULLS_BEFORE_BLOCKED


# Locate a worker's copy of its project's repo
def get_worker_folder(project_name: str, member_name: str) -> Path:
    """Return the folder of a worker's own checkout of its project."""
    return (WORKERS_DIR / get_channel_name(project_name=project_name)
            / get_channel_name(project_name=member_name))


# Read a card's deadline, if it is due soon
def get_due_soon(card: Card, now: datetime, dispatcher: DispatcherSettings) -> datetime | None:
    """Return the card's Due if it is within due_window_hours of now (or past), else None. A
    Due that can't be read is ignored."""
    due = parse_time(text=card.due, timezone=dispatcher.timezone)
    if due is None or due - now > timedelta(hours=dispatcher.due_window_hours):
        return None
    return due


# Find cards due soon that nobody is working
def find_due_soon(board: Board, now: datetime,
                  dispatcher: DispatcherSettings) -> List[tuple[Card, datetime]]:
    """Return the cards due soon (or overdue) that aren't In Progress or Done, soonest first."""
    found = []
    for card in board.cards:
        if card.status in (STATUS_IN_PROGRESS, STATUS_DONE):
            continue
        due = get_due_soon(card=card, now=now, dispatcher=dispatcher)
        if due is not None:
            found.append((card, due))
    return sorted(found, key=lambda item: item[1])


# Find In Progress cards nobody is working
def find_stalls(
    board: Board,
    last_run_times: Dict[str, datetime | None],
    now: datetime,
    stall_hours: int,
) -> List[Card]:
    """
    Return In Progress cards whose last run is older than stall_hours.

    Parameters
    ----------
    board : Board
        The project's board.
    last_run_times : Dict[str, datetime | None]
        Card item ID to the start of its newest run, or None if never run.
    now : datetime
        Time zone aware current time.
    stall_hours : int
        How long without a run counts as stalled.

    Returns
    -------
    List[Card]
        The stalled cards. A card never run is not stalled: the next cycle picks it up.
    """

    # Compare each In Progress card's last run with the threshold
    threshold = now - timedelta(hours=stall_hours)
    stalls = []
    for card in board.cards:
        if card.status != STATUS_IN_PROGRESS or card.item_id not in last_run_times:
            continue
        last_run = last_run_times[card.item_id]
        if last_run is not None and last_run < threshold:
            stalls.append(card)

    # Return output
    return stalls


# Normalize a title for duplicate checks
def normalize_title(title: str) -> str:
    """Return a title lowercased with punctuation and extra spaces removed."""
    letters = "".join(character if character.isalnum() else " " for character in title.lower())
    return " ".join(letters.split())


# Write the commit message for what a run left behind
def build_run_commit_message(
    card_title: str,
    run_id: int,
    outcome_name: str,
    summary: str | None,
    error: str | None,
    *,
    limit_minutes: int | None = None,
) -> str:
    """
    Return the commit message for a run's leftover changes, for any outcome: the agent's
    summary when it reported one, else what stopped the run.

    Parameters
    ----------
    card_title : str
        The card.
    run_id : int
        The run.
    outcome_name : str
        The agent's outcome, or OUTCOME_FAILED, OUTCOME_LIMITED or OUTCOME_TIMED_OUT.
    summary : str | None
        The agent's one-line summary, if it reported one.
    error : str | None
        Why the run failed or was limited, if known.
    limit_minutes : int | None
        The run time limit, for a run it stopped.

    Returns
    -------
    str
        The commit message.
    """
    if outcome_name == OUTCOME_TIMED_OUT:
        return (f"{card_title}: work so far (run #{run_id} stopped by the "
                f"{limit_minutes}-minute time limit)")
    if outcome_name == OUTCOME_LIMITED:
        return f"{card_title}: work so far (run #{run_id} hit a usage limit)"
    if outcome_name == OUTCOME_FAILED or summary is None:
        detail = f"\n\n{error.strip()[:500]}" if error else ""
        return f"{card_title}: work so far (run #{run_id} failed){detail}"
    return f"{card_title}: {summary}\n\nRun #{run_id}, outcome {outcome_name}."


# ------------------------------------
# --- Locks
# ------------------------------------


# Try to take a project's lock without waiting
def try_lock_project(project_name: str) -> IO[str] | None:
    """
    Take the project's lock file if it is free. The lock lasts until the file is closed or the
    process exits.

    Parameters
    ----------
    project_name : str
        Project name.

    Returns
    -------
    IO[str] | None
        The open lock file to keep while working, or None if another run holds the lock.
    """

    # Take lock without waiting
    lock_path = LOCK_DIR / f"{normalize_title(title=project_name).replace(' ', '-')}.lock"
    lock_file = try_lock(path=lock_path)

    # Return output
    return lock_file


# Take the lock that the review passes share (the cycle's and the sync's), without waiting
def try_lock_reviews() -> IO[str] | None:
    """
    Take the reviews lock if it is free, so the cycle's review pass and a sync never run at once.
    Returns the open lock file to keep while reviewing, or None if another pass has the lock (the
    next pass will look again).
    """
    return try_lock(path=LOCK_DIR / "reviews.lock")


# Review every active project's pull requests and board links now, without starting any worker
def sync_reviews(settings: Settings, connection: sqlite3.Connection,
                 registry: Registry) -> List[str]:
    """
    Run check_reviews (merges, closes, feedback, approvals, and every card's top line) for each
    active project, under the reviews lock. Starts no worker, does no self-update. Writes to
    GitHub and the state store.

    Returns
    -------
    List[str]
        One line per change, for logs; one line if another pass holds the lock.
    """
    lock_file = try_lock_reviews()
    if lock_file is None:
        return ["reviews skipped: another review pass is running"]
    try:
        bot_login = fetch_commit_author(settings=settings).name
        lines: List[str] = []
        for entry in registry.entries:
            repo = get_github_repo(folder=entry.project.folder) if entry.active else None
            if not entry.active or repo is None:
                continue
            board = load_board(settings=settings, board_number=entry.project.board_number,
                               repo=repo)
            lines += check_reviews(settings=settings, connection=connection, entry=entry,
                                   board=board, bot_login=bot_login)
        return lines
    finally:
        lock_file.close()


# Count the run slots no worker holds right now
def count_free_slots(slots: int) -> int:
    """Return how many of the run slots are free, by trying each lock and letting it go."""
    free = 0
    for index in range(slots):
        slot_file = try_lock_project(project_name=f"{SLOT_PREFIX}{index}")
        if slot_file is not None:
            slot_file.close()
            free += 1
    return free


# Take a free run slot
def try_take_slot(slots: int) -> IO[str] | None:
    """Return the open lock file of a free run slot, held until closed, or None if all are taken."""
    for index in range(slots):
        slot_file = try_lock_project(project_name=f"{SLOT_PREFIX}{index}")
        if slot_file is not None:
            return slot_file
    return None


# ------------------------------------
# --- GitHub and agent I/O
# ------------------------------------

# Look up who agent commits are made as: the account that owns the token (the bot)
def fetch_commit_author(settings: Settings) -> Identity:
    """
    Return the commit identity of the token's account, with its GitHub noreply email.

    Parameters
    ----------
    settings : Settings
        Token used to authenticate.

    Returns
    -------
    Identity
        Login and noreply email, so commits link to the bot's GitHub profile.
    """

    # Ask GitHub who the token belongs to
    viewer = run_graphql(
        query="{ viewer { login databaseId } }",
        variables={},
        token=settings.github_token, host=settings.github_host,
    )
    login = viewer["viewer"]["login"]
    user_id = viewer["viewer"]["databaseId"]

    # Assemble author
    author = Identity(name=login, email=f"{user_id}+{login}@users.noreply.github.com")

    # Return output
    return author


# Raise stall alerts for one project
def check_stalls(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    board: Board,
    dispatcher: DispatcherSettings,
    now: datetime,
) -> List[str]:
    """
    Alert once a day for each stalled In Progress card of a project. Writes alerts.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project.
    board : Board
        The project's board.
    dispatcher : DispatcherSettings
        Stall threshold and time zone.
    now : datetime
        Time zone aware current time.

    Returns
    -------
    List[str]
        Titles of cards newly reported as stalled.
    """

    # Read last runs
    project = entry.project
    last_run_times: Dict[str, datetime | None] = {}
    for card in board.cards:
        run_last = get_last_run_for_card(
            connection=connection,
            project=project.name,
            card_item_id=card.item_id,
        )
        if run_last is None:
            last_run_times[card.item_id] = None
        else:
            last_run_times[card.item_id] = datetime.fromisoformat(run_last.started_at)

    # Alert for new stalls
    reported = []
    start_of_day = get_start_of_day(now=now, dispatcher=dispatcher)
    stalls = find_stalls(
        board=board,
        last_run_times=last_run_times,
        now=now,
        stall_hours=dispatcher.stall_hours,
    )
    for card in stalls:
        if has_alert_since(
            connection=connection,
            project=project.name,
            kind=KIND_STALLED,
            card_item_id=card.item_id,
            since=start_of_day,
        ):
            continue
        add_alert(
            connection=connection,
            project=project.name,
            kind=KIND_STALLED,
            text=(
                f"{card.title!r} is In Progress but has had no run "
                f"for over {dispatcher.stall_hours} hours."
            ),
            card_item_id=card.item_id,
        )
        reported.append(card.title)

    # Return output
    return reported


# Alert for cards due soon that aren't In Progress, once a day each
def check_due_soon(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    board: Board,
    dispatcher: DispatcherSettings,
    now: datetime,
) -> List[str]:
    """
    Ping the owner once a day for each card due within due_window_hours that isn't In Progress (or
    Done). Writes alerts.

    Returns
    -------
    List[str]
        Titles of cards newly reported.
    """
    reported = []
    start_of_day = get_start_of_day(now=now, dispatcher=dispatcher)
    for card, due in find_due_soon(board=board, now=now, dispatcher=dispatcher):
        if has_alert_since(connection=connection, project=entry.project.name,
                                 kind=KIND_DUE, card_item_id=card.item_id, since=start_of_day):
            continue
        number = f" (#{card.issue.number})" if card.issue is not None else ""
        when = "was due" if due <= now else "is due"
        hint = DUE_HINTS.get(card.status or "", "")
        due_text = format_time(moment=due, timezone=dispatcher.timezone)
        add_alert(
            connection=connection, project=entry.project.name, kind=KIND_DUE,
            text=(f"{card.title!r}{number} {when} {due_text} but is "
                  f"{card.status or 'not on the board'}. {hint}").strip(),
            card_item_id=card.item_id,
        )
        reported.append(card.title)
    return reported


# Store one project's morning summary, once a day
def post_morning_summary(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    board: Board,
    dispatcher: DispatcherSettings,
    now: datetime,
) -> bool:
    """
    Store today's summary for a project unless one was already stored. Writes a post.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project.
    board : Board
        The project's board.
    dispatcher : DispatcherSettings
        Time zone.
    now : datetime
        Time zone aware current time.

    Returns
    -------
    bool
        True if a summary was stored.
    """

    # Once a day
    project_name = entry.project.name
    start_of_day = get_start_of_day(now=now, dispatcher=dispatcher)
    if has_alert_since(
        connection=connection,
        project=project_name,
        kind=KIND_SUMMARY,
        card_item_id=None,
        since=start_of_day,
    ):
        return False

    # Build from the board and yesterday's runs
    runs_yesterday = list_runs_between(
        connection=connection,
        project=project_name,
        start=start_of_day - timedelta(days=1),
        end=start_of_day,
    )
    runs_yesterday = [run for run in runs_yesterday if run.card_item_id != MANAGER_RUN_CARD]
    day_label = start_of_day.strftime("%A, %B %-d")
    summary = build_morning_summary(
        project_name=project_name,
        board=board,
        runs_yesterday=runs_yesterday,
        day_label=day_label,
    )
    add_alert(connection=connection, project=project_name, kind=KIND_SUMMARY, text=summary)

    # Done
    return True


# Move a card on the board and post the move
def move_card_and_post(
    settings: Settings,
    connection: sqlite3.Connection,
    project_name: str,
    board: Board,
    card: Card,
    status: str,
    *,
    pull: PullRef | None = None,
    speaker: str | None = None,
) -> None:
    """
    Move a card to a status and store a post saying so, with a link to its pull request if one
    is given, under the team member's name if one is given. Writes to GitHub and the state store.
    """
    move_card(settings=settings, board=board, card=card, status=status)
    text = f"{card.title}: {card.status} → {status}"
    if pull is not None:
        text += f" · [PR #{pull.number}]({pull.url})"
    add_alert(
        connection=connection,
        project=project_name,
        kind=KIND_MOVED,
        text=text,
        card_item_id=card.item_id,
        speaker=speaker,
    )


# Build the reply posted back to the owner after a run that answered a message
def format_reply(report: RunReport, pull: PullRef | None) -> str:
    """Return the agent's reply to the owner: its summary, question and pull request, or the
    error."""
    if report.outcome is None:
        return f"Sorry, that run failed: {report.error}"
    reply = report.outcome.summary
    if report.outcome.question is not None:
        reply += f"\n\n**Question:** {report.outcome.question}"
    if pull is not None:
        reply += f"\n\nPull request: {pull.url}"
    return reply


# Say what went wrong in a run, for the manager
def build_wake_details(report: RunReport, notes: List[str]) -> str:
    """Return the run's outcome, error or summary, and what the platform noted (a failed
    push, for one), for the manager's message."""
    parts = [f"Run #{report.run_id}."]
    if report.outcome is None:
        parts.append(f"Error: {report.error or 'unknown'}")
    else:
        parts.append(f"Outcome: {report.outcome.outcome}. Summary: {report.outcome.summary}")
    problems = [note for note in notes if "FAILED" in note or "could not" in note.lower()]
    if problems:
        parts.append("Platform: " + "; ".join(problems))
    return " ".join(parts)


# The web address of a card's issue, for linking it in a ping
def card_url(card: Card) -> str | None:
    """Return the card's issue URL, or None if the card has no issue."""
    if card.issue is None:
        return None
    return f"https://github.com/{card.issue.repo}/issues/{card.issue.number}"


# The pull request's description: the headline on top, the full summary below
def build_pull_body(outcome: Outcome | None) -> str:
    """
    Return the description for a pull request opened for a run: the headline, then the full
    summary (which the pings leave out). Just the summary when it adds nothing to the headline.
    """
    if outcome is None:
        return ""
    if outcome.summary.strip() == outcome.headline.strip():
        return outcome.summary
    return f"**{outcome.headline}**\n\n{outcome.summary}"


# The comment that carries a later run's full summary to its pull request
def format_run_comment(report: RunReport) -> str:
    """Return a pull request comment with a run's full summary, and its question if it has one."""
    outcome = report.outcome
    if outcome is None:
        raise ValueError(f"Run #{report.run_id} has no outcome to comment with")
    text = f"**Run #{report.run_id} ({outcome.outcome}):** {outcome.summary}"
    if outcome.question is not None:
        text += f"\n\n**Question:** {outcome.question}"
    return text


# Build the ping a run's outcome calls for
def build_outcome_ping(
    card: Card,
    report: RunReport,
    pull: PullRef | None,
    *,
    merged: bool = False,
    merge_error: str | None = None,
    cross_pulls: List[PullRef] | None = None,
    to_review: bool = True,
) -> tuple[str, str] | None:
    """
    Return the (kind, text) of the ping for a run on a board card, or None for no ping.

    A ping is a headline, one line on what the owner does, and a link (the pull request, or the
    card). The full summary is on the pull request, or in the run log; it is never in a ping.
    Only a finished card that waits in Review for the owner is pinged (to_review); one that goes
    to its manager's Merge queue, or is merged, needs no ping, and neither do the card's pull
    requests in other repos, which are listed on a ping only when the card waits for the owner.
    A merge the platform could not make is always pinged: the card waits for the owner then.
    """
    outcome = report.outcome
    if outcome is None:
        url = card_url(card=card)
        where = f"[{card.title}]({url})" if url is not None else card.title
        error = cut_headline(text=str(report.error or "unknown error"))
        action = "Fix the cause, then unblock it." + (f" {url}" if url is not None else "")
        return KIND_FAILED, f"**{where}** failed and is Blocked: {error}\n{action}"
    if outcome.outcome == OUTCOME_BLOCKED:
        if pull is not None:
            where = f"[{card.title} · PR #{pull.number}]({pull.url})"
            action = f"Its full summary is on PR #{pull.number}."
        else:
            url = card_url(card=card)
            where = f"[{card.title}]({url})" if url is not None else card.title
            action = f"Its full summary is in run #{report.run_id} in the run log."
        return KIND_BLOCKED, f"**{where}** is Blocked: {outcome.headline}\n{action}"
    if outcome.outcome == OUTCOME_NEEDS_OWNER:
        return None
    if outcome.outcome == OUTCOME_DONE and not to_review and merge_error is None:
        return None
    links = [f"**[{card.title} · {other.repo}#{other.number}]({other.url})**"
             for other in cross_pulls or []]
    if outcome.outcome == OUTCOME_DONE and (pull is None or merged) and len(links) > 0:
        return KIND_REVIEW, "\n".join([f"{links[0]} {outcome.headline}", *links[1:]])
    if outcome.outcome == OUTCOME_DONE and pull is not None and not merged:
        link = f"**[{card.title} · PR #{pull.number}]({pull.url})**"
        if merge_error is not None:
            action = (f"It could not merge automatically ({cut_headline(text=merge_error)}); "
                      f"review PR #{pull.number}.")
        elif is_auto_merge(card=card) and outcome.review:
            action = f"The agent asked for your review: PR #{pull.number}."
        else:
            action = f"Review PR #{pull.number}; the full summary is in its description."
        text = f"{link} {outcome.headline}\n{action}"
        if len(links) > 0:
            text += "\n" + "\n".join(links)
        return KIND_REVIEW, text
    return None


# List the outcome file's fix-ups for a pull request
def format_outcome_warnings(warnings: List[str]) -> str:
    """Return a pull request section listing what was fixed up in the run's outcome file, or
    an empty string if nothing was."""
    if len(warnings) == 0:
        return ""
    lines = "\n".join(f"- {warning}" for warning in warnings)
    return f"\n\n**Outcome file fixed up** (its optional fields were malformed):\n{lines}"


# Find the open pull request for a branch
def find_branch_pull(settings: Settings, repo: str, branch: str) -> PullRef | None:
    """Return the open pull request whose head is this branch, or None."""
    owner = repo.split("/", 1)[0]
    pulls = run_rest(
        method="GET",
        path=f"/repos/{repo}/pulls?state=open&head={owner}:{branch}",
        token=settings.github_token, host=settings.github_host,
    )
    if not pulls:
        return None
    return PullRef(number=pulls[0]["number"], state="OPEN", url=pulls[0]["html_url"])


# Watch a project's pull requests: merges, closes and new feedback
def check_reviews(
    settings: Settings,
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    board: Board,
    bot_login: str,
) -> List[str]:
    """
    Move cards whose pull requests have all merged to Done, and those whose pull request was
    closed unmerged (none open) to Blocked; queue new comments on open pull requests for the
    agent. A card's pull requests are its issue's own and those the platform opened in its
    other repos (list_cross_pulls), decided together by decide_review. Writes to GitHub
    and the state store.
    Also queue the worker of the top conflicting pull request (queue_conflict_fix).

    Parameters
    ----------
    settings : Settings
        Bot token.
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project.
    board : Board
        The project's board.
    bot_login : str
        The bot's login, whose own comments are not feedback.

    Returns
    -------
    List[str]
        One line per change, for logs.
    """

    # Each card's top line first, from the board as loaded (before this pass moves any card): its
    # pull requests, or what the owner is waited on for
    project_name = entry.project.name
    lines = link_board_cards(settings=settings, connection=connection, project_name=project_name,
                             board=board, owner=entry.project.owner)

    # Check each issue card with a pull request, its own or one in another repo
    for card in board.cards:
        if card.issue is None:
            continue

        # Its pull requests: the issue's own, and those recorded in other repos (read now)
        cross: List[PullRef] = []
        recorded = []
        if card.status != STATUS_DONE:
            recorded = list_cross_pulls(connection=connection, project=project_name,
                                              card_item_id=card.item_id)
        try:
            for record in recorded:
                cross.append(fetch_pull_state(settings=settings, repo=record.repo,
                                              number=record.number))
        except GitHubApiError as error:
            lines.append(f"{project_name}: could not read {card.title!r}'s pull requests in "
                         f"other repos: {error}")
            continue
        pulls = [*card.issue.pulls, *cross]
        decision = decide_review(pulls=pulls, own_repo=card.issue.repo)
        if decision is None:
            continue
        def name(pull: PullRef, own: str = card.issue.repo) -> str:
            other = pull.repo and pull.repo.lower() != own.lower()
            return f"{pull.repo}#{pull.number}" if other else f"#{pull.number}"

        # All merged: the card is done (its issue closed, if no own pull request closed it)
        if decision == "merged":
            if card.status != STATUS_DONE:
                merged = [pull for pull in pulls if pull.state == PULL_MERGED]
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project_name, board=board, card=card,
                                   status=STATUS_DONE, pull=merged[0],
                                   speaker=get_card_member(entry=entry, card=card).name)
                if len(cross) > 0:
                    close_issue_done(settings=settings, card=card, comment=(
                        "All of this card's pull requests have merged: "
                        + ", ".join(f"{name(pull)} ({pull.url})" for pull in merged)))
                lines.append(f"{project_name}: {card.title!r} merged -> Done")
            continue

        # Closed without merging while in Review, none open: ask the owner what happened
        if decision == "closed" and card.status in (STATUS_REVIEW, STATUS_MERGE):
            move_card_and_post(settings=settings, connection=connection,
                               project_name=project_name, board=board, card=card,
                               status=STATUS_BLOCKED,
                               speaker=get_card_member(entry=entry, card=card).name)
            channel = get_channel_name(project_name=project_name)
            closed = [pull for pull in pulls if pull.state not in (PULL_MERGED, "OPEN")]
            which = f" ({name(closed[-1])})" if len(cross) > 0 and closed else ""
            add_alert(
                connection=connection,
                project=project_name,
                kind=KIND_CLOSED,
                text=(
                    f"The pull request for {card.title!r}{which} was closed without merging, so "
                    f"the card is Blocked. Say in #{channel} what should change, or move the card."
                ),
                card_item_id=card.item_id,
            )
            lines.append(f"{project_name}: {card.title!r} pull request closed -> Blocked")
            closed_ref = "pull-closed"
            if closed:
                last = closed[-1]
                is_other = last.repo and last.repo.lower() != card.issue.repo.lower()
                closed_ref = (f"pull-{last.repo}-{last.number}-closed" if is_other
                              else f"pull-{last.number}-closed")
            woke = wake_manager_for_card(
                connection=connection, entry=entry, card=replace(card, status=STATUS_BLOCKED),
                event_ref=closed_ref, what="had its pull request closed without merging",
                details=(f"{entry.project.owner} closed it unmerged; the reason may be in the "
                         f"pull request's comments."))
            if woke:
                lines.append(f"{project_name}: {woke}")
            continue

        # Open: queue new feedback on each open pull request for the agent, and move the card
        # with its review: changes requested -> In Progress, approved -> Merge
        if decision == "open":
            new = 0
            new_changes = False
            decisions: List[str | None] = []
            open_pulls = [pull for pull in pulls if pull.state == "OPEN"]
            for pull_open in open_pulls:
                status_open = fetch_pull_status(
                    settings=settings,
                    repo=pull_open.repo or card.issue.repo,
                    number=pull_open.number,
                    ignore_login=bot_login,
                )
                decisions.append(status_open.decision)
                where = name(pull_open)
                heading = f"pull request {where}" if "/" not in where else where
                for item in status_open.feedback:
                    message_id = add_message(
                        connection=connection,
                        project=project_name,
                        text=f"{item.author} on {heading}: {item.text}",
                        card_item_id=card.item_id,
                        source_ref=item.ref,
                    )
                    new += 1 if message_id is not None else 0

                # A change request the worker hasn't been handed yet: it is the worker's turn
                if status_open.decision == "changes":
                    marker = add_message(
                        connection=connection,
                        project=project_name,
                        text=(f"{entry.project.owner} requested changes on {heading}. Its "
                              f"review is above."),
                        card_item_id=card.item_id,
                        source_ref=f"changes-{status_open.changes_ref}",
                    )
                    new_changes = new_changes or marker is not None
            if new > 0:
                lines.append(f"{project_name}: {new} new comment(s) on {card.title!r}")

            # The card's review as a whole, and where it belongs
            review_now = combine_reviews(decisions=decisions)
            if review_now == "changes" and new_changes \
                    and card.status in (STATUS_REVIEW, STATUS_MERGE):
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project_name, board=board, card=card,
                                   status=STATUS_IN_PROGRESS,
                                   speaker=get_card_member(entry=entry, card=card).name)
                lines.append(f"{project_name}: {card.title!r} changes requested -> In Progress")
            elif review_now == "approved" and card.status == STATUS_REVIEW:
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project_name, board=board, card=card,
                                   status=STATUS_MERGE, pull=open_pulls[-1],
                                   speaker=get_card_member(entry=entry, card=card).name)
                head = open_pulls[-1]
                add_message(
                    connection=connection,
                    project=project_name,
                    text=(f"{entry.project.owner} approved {name(head)} for {card.title!r}. It "
                          f"is in Merge: merge it when it is clean and its tests pass."),
                    source_ref=f"merge-ready-{card.item_id}-{head.number}-{head.head_oid}",
                )
                lines.append(f"{project_name}: {card.title!r} approved -> Merge")
            elif review_now is None and card.status == STATUS_MERGE and is_owner_review(card=card):
                # The owner's approval went (dismissed by a new push): it is the owner's turn again.
                # A card the manager merges was never the owner's to approve, so it stays put.
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project_name, board=board, card=card,
                                   status=STATUS_REVIEW,
                                   speaker=get_card_member(entry=entry, card=card).name)
                lines.append(f"{project_name}: {card.title!r} approval gone -> Review")

    # Pull requests that conflict with main: one worker at a time resolves its own
    lines += queue_conflict_fix(connection=connection, entry=entry, board=board)

    # Return output
    return lines


# Queue the worker of the top conflicting pull request to resolve it, one at a time
def queue_conflict_fix(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    board: Board,
) -> List[str]:
    """
    Find the project's cards in Review or Merge whose open pull request conflicts with main, and
    queue a message for the worker of the top one (board order), which resumes that card: its next
    run
    merges main in (prepare_branch) and resolves it. One at a time, so each lands on the latest
    main: nothing new is queued while a conflict message waits to be handed over, while a queued
    pull request still conflicts at the same commit (its worker is on it), or while any pull
    request's state is UNKNOWN (GitHub is still working it out, so look again next cycle). Each
    message's source_ref is the pull request and its head commit, so one conflict is queued
    once, and a branch that conflicts again after a fix is queued again. Says in the project's
    channel, for the manager, which was queued and which wait. Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project.
    board : Board
        The project's board.

    Returns
    -------
    List[str]
        One line if a worker was queued, for logs.
    """

    # The open pull requests of workers' cards in Review or Merge, in board order
    project_name = entry.project.name
    reviews = []
    for card in board.cards:
        pull = get_open_pull(card=card) if card.issue is not None else None
        if pull is not None and card.status in (STATUS_REVIEW, STATUS_MERGE) \
                and not is_manager_card(entry=entry, card=card):
            reviews.append((card, pull))
    if any(pull.mergeable == MERGEABLE_UNKNOWN for _, pull in reviews):
        return []
    conflicting = [(card, pull) for card, pull in reviews
                   if pull.mergeable == MERGEABLE_CONFLICTING]
    if len(conflicting) == 0:
        return []

    # One at a time: wait while a conflict message is unread, or a queued one still conflicts
    def get_ref(pull: PullRef) -> str:
        return f"{CONFLICT_REF_PREFIX}{pull.number}:{pull.head_oid}"
    if len(list_message_refs(connection=connection, project=project_name,
                                   ref_prefix=CONFLICT_REF_PREFIX, pending_only=True)) > 0:
        return []
    queued = set(list_message_refs(connection=connection, project=project_name,
                                         ref_prefix=CONFLICT_REF_PREFIX))
    if any(get_ref(pull=pull) in queued for _, pull in conflicting):
        return []

    # Queue the top one's worker
    card, pull = conflicting[0]
    worker = get_card_member(entry=entry, card=card).name
    message_id = add_message(
        connection=connection, project=project_name, card_item_id=card.item_id,
        source_ref=get_ref(pull=pull),
        text=(f"Your PR #{pull.number} conflicts with main: merge main in, resolve, run the "
              f"tests, commit (the platform pushes it), and say whether resolving changed "
              f"behavior."))
    if message_id is None:
        return []

    # Tell the manager which was queued and which wait
    waiting = ", ".join(f"#{other.number}" for _, other in conflicting[1:])
    text = (f"For {entry.manager.name}: PR #{pull.number} ({card.title!r}) conflicts with main, "
            f"so {worker} is queued to resolve it.")
    if waiting:
        text += f" Also conflicting, waiting their turn: {waiting}."
    add_alert(connection=connection, project=project_name, kind=KIND_CONFLICT,
                    text=text, card_item_id=card.item_id)

    # Return output
    return [f"{project_name}: PR #{pull.number} conflicts with main, {worker} queued"
            + (f" ({waiting} waiting)" if waiting else "")]


# Make the next copy of each repeating card that has been picked up
def schedule_repeats(
    settings: Settings,
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    board: Board,
    repo: str,
    now: datetime,
    timezone: str,
) -> List[str]:
    """
    For each of a project's repeating cards that has left To Do (picked up, in review, blocked,
    done or closed), make its next copy once: same title, body, Done when, worker, labels and
    base branch, in To Do, starting one interval after this card's start. A series stops when
    Repeat is cleared or Repeat until passes. Writes to GitHub and the state store.

    Returns
    -------
    List[str]
        One line per copy made, for logs.
    """

    # Repeating cards that have been picked up and not copied yet
    lines = []
    for card in board.cards:
        waiting_to_start = card.status in (STATUS_TODO, STATUS_BACKLOG, None)
        if card.repeat is None or card.issue is None or waiting_to_start:
            continue
        if has_repeated(connection=connection, card_item_id=card.item_id):
            continue
        next_start = get_next_start(start_text=card.start, repeat_text=card.repeat,
                                    until_text=card.repeat_until, now=now, timezone=timezone)
        if next_start is None:
            mark_repeated(connection=connection, card_item_id=card.item_id,
                                next_item_id=None)
            lines.append(f"{entry.project.name}: {card.title!r} doesn't repeat again")
            continue

        # Make the copy, then remember it before setting its fields (so it is made once)
        item_id = add_issue_card(settings=settings, board=board, repo=repo, title=card.title,
                                 body=card.body, status=STATUS_TODO)
        mark_repeated(connection=connection, card_item_id=card.item_id,
                            next_item_id=item_id)
        board_new, new = wait_for_card(settings=settings, board_number=entry.project.board_number,
                                       item_id=item_id, repo=repo)
        start_text = format_time(moment=next_start, timezone=timezone)
        for name, text in ((FIELD_START, start_text), (FIELD_REPEAT, card.repeat),
                           (FIELD_REPEAT_UNTIL, card.repeat_until or ""),
                           (FIELD_BASE_BRANCH, card.base_branch or "")):
            if text != "":
                set_text_field(settings=settings, board=board_new, card=new, name=name, text=text)
        if card.done_when is not None:
            set_done_when(settings=settings, board=board_new, card=new, text=card.done_when)
        if card.worker is not None:
            set_card_worker(settings=settings, board=board_new, card=new, name=card.worker)
        for label in card.issue.labels:
            set_label(settings=settings, card=new, label=label, on=True)
        number = new.issue.number if new.issue is not None else "?"
        add_alert(connection=connection, project=entry.project.name, kind=KIND_SCHEDULED,
                        text=f"Next {card.title!r} scheduled as #{number}, starting {start_text}.",
                        card_item_id=new.item_id)
        lines.append(f"{entry.project.name}: next {card.title!r} is #{number} at {start_text}")

    # Return output
    return lines


# Push a run's work, whatever its outcome
def push_run_work(
    connection: sqlite3.Connection,
    project_name: str,
    card: Card,
    folder: Path,
    branch: str,
    base: str,
    message: str,
    author: Identity,
    login: GitLogin | None,
    *,
    repo_name: str | None = None,
) -> SyncResult:
    """
    Commit what a run left and push the card's branch, whatever the run's outcome, and report a
    failed push in needs-you (naming repo_name, for one of the card's other repos). Writes to
    the repo, GitHub and the state store.

    Returns
    -------
    SyncResult
        What was committed and pushed, or the error.
    """
    sync = sync_branch(folder=folder, branch=branch, base=base, message=message, author=author,
                       login=login)
    if sync.error is not None:
        add_alert(connection=connection, project=project_name, kind=KIND_SYNC,
                        text=(f"Could not push {branch!r}"
                              + (f" to {repo_name}" if repo_name else "")
                              + f" for {card.title!r}: {sync.error}"),
                        card_item_id=card.item_id)
    return sync


# Check out a card's other repos in the worker's folder
def prepare_other_repos(
    settings: Settings,
    folder: Path,
    card: Card,
    project_repo: str,
    author: Identity,
    *,
    clone_url: Callable[[str], str] | None = None,
) -> tuple[List[OtherRepo], str | None]:
    """
    Clone each of the card's other repos into the folder's .repos/owner/name/ on first use (kept
    out of the project's own repo), and make it match the card's branch there
    (board.get_cross_branch), made from that repo's default branch. Writes to the folder.

    Parameters
    ----------
    settings : Settings
        Bot token.
    folder : Path
        The worker's copy of the project's repo.
    card : Card
        The card, with its other repos.
    project_repo : str
        The project's own repo (owner/name), whose name prefixes the branch.
    author : Identity
        Identity for merge commits and saved work.
    clone_url : Callable[[str], str] | None
        Gives the URL to clone a repo from; None clones from GitHub. Replaced in tests.

    Returns
    -------
    tuple[List[OtherRepo], str | None]
        The checkouts, and error text if one could not be made ready (then the run is skipped).
    """

    # Keep the clones out of the project's own repo
    others: List[OtherRepo] = []
    if len(card.repos) == 0:
        return others, None
    ensure_local_exclude(folder=folder, path=f"/{OTHER_REPOS_DIR}/")

    # Clone and prepare each
    for repo in card.repos:
        owner, name = repo.split("/", 1)
        checkout = folder / OTHER_REPOS_DIR / owner / name
        problem = clone_repo(repo=repo, folder=checkout, login=get_git_login(settings),
                             url=clone_url(repo) if clone_url is not None else None)
        if problem is not None:
            return others, f"{repo}: {problem}"
        branch = get_cross_branch(card=card, project_repo=project_repo)
        prepared = prepare_branch(folder=checkout, branch=branch, author=author,
                                  login=get_git_login(settings))
        if prepared.error is not None or prepared.base is None:
            return others, f"{repo}: {prepared.error or 'not a repo'}"
        others.append(OtherRepo(repo=repo, folder=checkout, branch=branch, base=prepared.base,
                                conflict=prepared.conflict))

    # Return output
    return others, None


# Write the body of a card's pull request in another repo
def build_cross_pull_body(summary: str, project_repo: str, card: Card,
                          suggestions: List[str]) -> str:
    """Return the worker's summary, a link to the card's issue, and the follow-ups. No
    "Closes" keyword: the platform closes the card once all its pull requests have merged."""
    body = summary
    if card.issue is not None:
        url = f"https://github.com/{card.issue.repo}/issues/{card.issue.number}"
        body += f"\n\nFor {project_repo}#{card.issue.number}: {url}"
    if len(suggestions) > 0:
        body += "\n\n**Suggested follow-ups** (for the project's manager):\n"
        body += "\n".join(f"- {title}" for title in suggestions)
    return body


# Link a card's pull requests at the top of its issue description
def link_card_pulls(settings: Settings, connection: sqlite3.Connection, project_name: str,
                    card: Card, own: PullRef | None) -> None:
    """
    Put one line linking the card's own pull request and those in other repos at the top of its
    issue description (set_pull_links). Writes to GitHub. A draft card has no issue to edit.

    Parameters
    ----------
    settings : Settings
        Bot token.
    connection : sqlite3.Connection
        Open state database, where the other-repo pull requests are recorded.
    project_name : str
        The project the card is in.
    card : Card
        The card whose description is edited.
    own : PullRef | None
        The card's own-repo pull request, or None if it has none.
    """
    if card.issue is None:
        return
    urls = [] if own is None else [own.url]
    for cross in list_cross_pulls(connection=connection, project=project_name,
                                        card_item_id=card.item_id):
        urls.append(cross.url)
    body = set_pull_links(body=card.body, urls=urls)
    if body != card.body:
        edit_card(settings=settings, card=card, title=None, body=body)


# Decide where a card stands from all its pull requests, its own and in other repos
def decide_review(pulls: List[PullRef], own_repo: str) -> str | None:
    """
    Return "open" if any repo's pull request is open, "merged" if every repo's has merged,
    "closed" if one was closed unmerged and none is open, or None for no pull requests. Within
    one repo, an open pull request wins, then a merged one, so an older closed pull request
    superseded by a newer one doesn't count. A card with only its own pull requests is decided
    exactly as before cross-repo work.
    """

    # Each repo's state
    by_repo: Dict[str, List[str]] = {}
    for pull in pulls:
        by_repo.setdefault((pull.repo or own_repo).lower(), []).append(pull.state)
    if len(by_repo) == 0:
        return None
    states = []
    for repo_states in by_repo.values():
        if "OPEN" in repo_states:
            states.append("open")
        elif PULL_MERGED in repo_states:
            states.append("merged")
        else:
            states.append("closed")

    # The card's
    if "open" in states:
        return "open"
    if all(state_now == "merged" for state_now in states):
        return "merged"
    return "closed"


# The links a card's top line shows: its pull requests (open first, then merged; closed ones only
# when there is neither), then those recorded in other repos. Each URL once.
def get_card_pull_urls(card: Card, cross: List[CrossPull]) -> List[str]:
    """Return the URLs to link at the top of a card, in order, without repeats."""
    pulls = card.issue.pulls if card.issue is not None else []
    open_pulls = [pull for pull in pulls if pull.state == PULL_OPEN]
    merged = [pull for pull in pulls if pull.state == PULL_MERGED]
    others = [pull for pull in pulls if pull.state not in (PULL_OPEN, PULL_MERGED)]
    ordered = open_pulls + merged + (others if len(open_pulls) + len(merged) == 0 else [])
    urls = [pull.url for pull in ordered] + [record.url for record in cross]
    return list(dict.fromkeys(urls))


# Keep every Review, Merge and In Progress card's top line right: the pull requests to look at,
# or, for a Review card with none, what the owner is waited on for
def link_board_cards(settings: Settings, connection: sqlite3.Connection, project_name: str,
                     board: Board, owner: str) -> List[str]:
    """
    Write each board card's top line (set_pull_links, or a "Waiting on" line for a Review card
    with no pull request), whoever opened its pull requests and whenever. A line already right is
    left alone, so repeated passes don't edit anything. Writes to GitHub.

    Parameters
    ----------
    settings : Settings
        Bot token.
    connection : sqlite3.Connection
        Open state database, where the other-repo pull requests are recorded.
    project_name : str
        The project.
    board : Board
        The project's board.
    owner : str
        The person the platform waits on (the project's owner).

    Returns
    -------
    List[str]
        One line per card edited, for logs.
    """
    cross_by_card: Dict[str, List[CrossPull]] = {}
    for record in list_cross_pulls(connection=connection, project=project_name):
        cross_by_card.setdefault(record.card_item_id, []).append(record)
    lines = []
    for card in board.cards:
        if card.issue is None or card.status not in (STATUS_REVIEW, STATUS_MERGE,
                                                     STATUS_IN_PROGRESS):
            continue
        urls = get_card_pull_urls(card=card, cross=cross_by_card.get(card.item_id, []))
        if len(urls) > 0:
            body = set_pull_links(body=card.body, urls=urls)
        elif card.status == STATUS_REVIEW:
            if get_top_line(body=card.body).startswith("**Waiting on "):
                continue
            url = f"https://github.com/{card.issue.repo}/issues/{card.issue.number}"
            body = set_top_line(body=card.body, line=f"**Waiting on {owner}: no pull request "
                                                     f"yet, check the card** {url}")
        else:
            continue
        if body.replace("\r\n", "\n").rstrip() == card.body.replace("\r\n", "\n").rstrip():
            continue
        edit_card(settings=settings, card=card, title=None, body=body)
        lines.append(f"{project_name}: {card.title!r} top line set")
    return lines


# The review of a card's open pull requests as a whole: "changes" if any has changes requested,
# "approved" if every one is approved, or None while any is still waiting
def combine_reviews(decisions: List[str | None]) -> str | None:
    """Return the card's review decision from each open pull request's decision (see
    pull_requests.parse_pull_status)."""
    if "changes" in decisions:
        return "changes"
    if len(decisions) > 0 and all(decision == "approved" for decision in decisions):
        return "approved"
    return None


# Where a finished card goes: Done, or Review while a pull request waits for the owner
def get_done_status(has_own_pull: bool, own_merged: bool, cross_count: int) -> str:
    """Return Review while any pull request waits: its own (unless merged automatically) or
    any in another repo (never merged automatically). Otherwise Done: nothing to review."""
    if cross_count > 0 or (has_own_pull and not own_merged):
        return STATUS_REVIEW
    return STATUS_DONE


# Where a finished card with pull requests waiting goes: Merge, the manager's queue, unless the
# owner reviews it (owner-review, the worker's review request) or the platform could not merge it
def get_finished_status(status_new: str, outcome_name: str, owner_review: bool,
                        merge_error: str | None) -> str:
    """Return Merge for a done card that would wait in Review, unless the owner reviews it or its
    merge failed; otherwise the status given."""
    if outcome_name == OUTCOME_DONE and status_new == STATUS_REVIEW and not owner_review \
            and merge_error is None:
        return STATUS_MERGE
    return status_new


# Wake the project's manager about a failed run or a Blocked card
def wake_manager_for_card(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    card: Card,
    event_ref: str,
    what: str,
    details: str,
    *,
    start_manager: Callable[[str], None] | None = None,
) -> str:
    """
    Queue a message for the project's manager about one failure or Blocked move of a card, and
    start the manager. One message per event (event_ref, such as a run ID), and at most
    MAX_MANAGER_WAKES per card in WAKE_WINDOW: after that the owner is pinged instead, once per
    window. A card assigned to the manager itself never wakes it. Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project.
    card : Card
        The card that failed or was Blocked.
    event_ref : str
        What happened, uniquely for this card, such as "run-119" or "pull-14-closed".
    what : str
        What happened, in words, such as "failed" or "was stopped by the time limit 3 times".
    details : str
        The error, the blocker or the run's summary.
    start_manager : Callable[[str], None] | None
        Starts the manager for a project name; None uses start_manager_process.

    Returns
    -------
    str
        A note for the logs, or "" if nobody was woken or pinged.
    """

    # The manager's own cards don't wake it
    if is_manager_card(entry=entry, card=card):
        return ""
    project_name = entry.project.name
    manager = entry.manager.name

    # Too many today: ping the owner instead, once
    prefix = f"blocked:{card.item_id}:"
    since = datetime.now(UTC) - WAKE_WINDOW
    wakes = count_messages_since(connection=connection, project=project_name,
                                       ref_prefix=prefix, since=since)
    number = f"#{card.issue.number} " if card.issue is not None else ""
    if wakes >= MAX_MANAGER_WAKES:
        if has_alert_since(connection=connection, project=project_name,
                                 kind=KIND_NEEDS_OWNER, card_item_id=card.item_id, since=since):
            return ""
        add_alert(connection=connection, project=project_name, kind=KIND_NEEDS_OWNER,
                        card_item_id=card.item_id,
                        text=(f"Card {number}{card.title!r} {what}, its {wakes + 1}th problem "
                              f"in a day. {manager} has been woken about it {wakes} times, so "
                              f"it is yours now. Latest: {details[:160]}"))
        return (f"pinged {entry.project.owner}: {manager} already woken {wakes} times about "
                f"{card.title!r}")

    # Tell the manager, once per event, and start it now
    worker = get_card_member(entry=entry, card=card).name
    text = (f"Platform: card {number}{card.title!r} ({worker}) {what}, and is {card.status}.\n"
            f"{details.strip()[:WAKE_DETAIL_CHARS]}\n"
            f"Look at it: fix what you can and move it back for the worker (with tell-worker), "
            f"re-plan or split it, or escalate it.")
    message_id = add_message(connection=connection, project=project_name, text=text,
                                   source_ref=prefix + event_ref)
    if message_id is None:
        return ""
    (start_manager or start_manager_process)(project_name)
    return f"woke {manager}"


# Run one worker's next card and record the result
def work_project(
    settings: Settings,
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    member: Member,
    dispatcher: DispatcherSettings,
    now: datetime,
) -> str:
    """
    One worker: decide, run, push, open the pull request, move the card, post, and file
    follow-ups, for one of a project's workers on the cards assigned to it. Writes to GitHub,
    the worker's copy of the repo (through the agent) and the state store.

    Parameters
    ----------
    settings : Settings
        Token and board owner.
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project, its team and its daily cap (per worker).
    member : Member
        The worker.
    dispatcher : DispatcherSettings
        Time limits and time zone.
    now : datetime
        Time zone aware current time.

    Returns
    -------
    str
        One line saying what happened, for logs.
    """

    # Paused card work (board_cli.py pause) starts nothing, however the worker was woken
    project = entry.project
    label = f"{project.name} · {member.name}"
    if is_paused(connection=connection, project=project.name):
        return f"{label}: skipped, card work is paused"

    # Take the worker's lock
    lock_file = try_lock_project(project_name=f"{project.name} worker {member.name}")
    if lock_file is None:
        return f"{label}: skipped, a run is already going"
    slot_file = None
    line_key = f"{project.name}/{member.name}"

    try:
        # Every project shares the board: its cards are those in its repo, and this worker's are
        # those assigned to it
        repo = get_github_repo(folder=project.folder)
        if repo is None:
            return f"{label}: skipped, the project folder has no GitHub repo"

        # Decide
        board_all = load_board(settings=settings, board_number=project.board_number, repo=repo)
        board = filter_member_board(board=board_all, entry=entry, member=member)
        runs_today = count_runs_since(
            connection=connection,
            project=project.name,
            since=get_start_of_day(now=now, dispatcher=dispatcher),
            worker=member.name,
        )
        messages = list_pending_messages(connection=connection, project=project.name)
        waiting = []
        for card_board in board.cards:
            run_last = get_last_run_for_card(connection=connection, project=project.name,
                                                   card_item_id=card_board.item_id)
            if run_last is not None and run_last.outcome == OUTCOME_NEEDS_OWNER:
                waiting.append(card_board.item_id)
        decision = decide_work(
            board=board,
            runs_today=runs_today,
            daily_cap=entry.daily_cap,
            messages=messages,
            waiting_card_ids=waiting,
            now=now,
            timezone=dispatcher.timezone,
        )
        if decision.card is None:
            clear_waiting(connection=connection, project=line_key)
            return f"{label}: skipped, {decision.skip_reason}"
        card = decision.card

        # A card that changes other repos needs Write on each; without it, the card is Blocked
        # (so the worker moves on) and access is requested, before any run slot is taken
        missing = []
        for other_repo in card.repos:
            try:
                permission = repo_access.get_bot_permission(settings=settings, repo=other_repo)
            except GitHubApiError as error:
                return f"{label}: skipped, could not check access to {other_repo}: {error}"
            if permission != repo_access.PERMISSION_WRITE:
                missing.append((other_repo, permission))
        if len(missing) > 0:
            registry = load_registry()
            bot_login = fetch_commit_author(settings=settings).name
            asked = [repo_access.request_access(
                connection=connection, registry=registry, settings=settings,
                project_name=project.name,
                card_number=card.issue.number if card.issue is not None else None,
                card_title=card.title, repo=other_repo, permission=permission, now=now,
                bot_login=bot_login, card_item_id=card.item_id)
                for other_repo, permission in missing]
            if card.status != STATUS_BLOCKED:
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project.name, board=board, card=card,
                                   status=STATUS_BLOCKED, speaker=member.name)
            clear_waiting(connection=connection, project=line_key)
            names = ", ".join(other_repo for other_repo, _ in missing)
            return f"{label}: {card.title!r} Blocked, the bot needs Write on {names}; " + (
                "; ".join(asked))

        # Its account on a usage limit: wait for the reset, out of line so other accounts run
        account = member.get_account()
        limited_until = usage_limits.check_limit(connection=connection, account=account,
                                                 now=now)
        if limited_until is not None:
            clear_waiting(connection=connection, project=line_key)
            when = usage_limits.format_reset(until=limited_until, now=now,
                                             timezone=dispatcher.timezone)
            return f"{label}: skipped, account {account.name} is on a usage limit until {when}"

        # Wait for a run slot: a card due soon goes first, earliest due first; then the
        # longest-waiting worker with work (routine work never waits past ROUTINE_MAX_WAIT)
        mark_waiting(connection=connection, project=line_key, now=now,
                           due=get_due_soon(card=card, now=now, dispatcher=dispatcher))
        ahead = list_waiting_ahead(connection=connection, project=line_key,
                                         seen_since=now - WAITING_STALE, now=now,
                                         routine_max_wait=ROUTINE_MAX_WAIT)
        slots = dispatcher.max_concurrent_runs
        if len(ahead) < count_free_slots(slots=slots):
            slot_file = try_take_slot(slots=slots)
        if slot_file is None:
            return f"{label}: waiting for a run slot ({len(ahead)} ahead in line)"
        clear_waiting(connection=connection, project=line_key)
        message_text = None
        if len(decision.messages) > 0:
            message_text = "\n\n".join(message.text for message in decision.messages)
        author = fetch_commit_author(settings=settings)

        # The worker's own copy of the repo, made on its first run
        folder = get_worker_folder(project_name=project.name, member_name=member.name)
        problem = ensure_clone(folder=folder, source=project.folder, login=get_git_login(settings))
        if problem is not None:
            return f"{label}: skipped, could not make its copy of the repo: {problem}"

        # Match the card's branch on GitHub before working (alert once an hour if it fails)
        branch = get_card_branch(card=card)
        prepared = prepare_branch(folder=folder, branch=branch, author=author,
                                  login=get_git_login(settings), base=card.base_branch)
        if prepared.error is not None:
            if not has_alert_since(
                connection=connection,
                project=project.name,
                kind=KIND_SYNC,
                card_item_id=card.item_id,
                since=now - timedelta(hours=1),
            ):
                add_alert(
                    connection=connection,
                    project=project.name,
                    kind=KIND_SYNC,
                    text=f"Could not get {branch!r} from GitHub, run skipped: {prepared.error}",
                    card_item_id=card.item_id,
                )
            return f"{label}: skipped, branch not ready: {prepared.error}"
        others: List[OtherRepo] = []
        if prepared.base is not None:
            others, problem = prepare_other_repos(settings=settings, folder=folder, card=card,
                                                  project_repo=repo, author=author)
            if problem is not None:
                if not has_alert_since(connection=connection, project=project.name,
                                             kind=KIND_SYNC, card_item_id=card.item_id,
                                             since=now - timedelta(hours=1)):
                    add_alert(connection=connection, project=project.name, kind=KIND_SYNC,
                                    text=(f"Could not get {card.title!r}'s other repo ready, run "
                                          f"skipped: {problem}"),
                                    card_item_id=card.item_id)
                return f"{label}: skipped, other repo not ready: {problem}"

        # Push the card's other repos, with the same commit message (after every run)
        def push_others(message: str) -> tuple[List[str], bool]:
            pushed_notes, failed = [], False
            for other in others:
                sync_other = push_run_work(
                    connection=connection, project_name=project.name, card=card,
                    folder=other.folder, branch=other.branch, base=other.base, message=message,
                    author=author, login=get_git_login(settings), repo_name=other.repo)
                if sync_other.error is not None:
                    failed = True
                    pushed_notes.append(f"push to {other.repo} FAILED")
                elif sync_other.pushed:
                    pushed_notes.append(f"pushed {other.repo} {other.branch}")
            return pushed_notes, failed
        saved_note = f"; {prepared.saved}" if prepared.saved is not None else ""
        if prepared.rescued and prepared.saved is not None:
            add_alert(
                connection=connection, project=project.name, kind=KIND_SYNC,
                text=(f"{member.name}'s copy of the repo had work GitHub didn't have, outside "
                      f"any card's branch, so the platform {prepared.saved}. Nothing was lost; "
                      f"look at that branch and keep what is worth keeping."),
                card_item_id=card.item_id,
            )

        # Start the card
        if decision.start_card:
            move_card_and_post(settings=settings, connection=connection,
                               project_name=project.name, board=board, card=card,
                               status=STATUS_IN_PROGRESS, speaker=member.name)

        # Commits the agent makes itself are the bot's too (this worker is its own process)
        os.environ.update({
            "GIT_AUTHOR_NAME":     author.name,
            "GIT_AUTHOR_EMAIL":    author.email,
            "GIT_COMMITTER_NAME":  author.name,
            "GIT_COMMITTER_EMAIL": author.email,
        })

        # Run it, handing over the owner's messages (and saying so if the last run was stopped)
        run_last = get_last_run_for_card(connection=connection, project=project.name,
                                               card_item_id=card.item_id)
        stopped_after = None
        if run_last is not None and run_last.outcome == OUTCOME_TIMED_OUT:
            stopped_after = dispatcher.run_time_limit_minutes
        context_full_last = run_last is not None and \
            run_last.outcome == OUTCOME_CONTEXT_FULL
        report = run_card(
            connection=connection,
            project=project,
            card=card,
            member=member,
            folder=folder,
            timeout_seconds=dispatcher.run_time_limit_minutes * 60.0,
            stopped_after_minutes=stopped_after,
            message=message_text,
            branch=branch if prepared.base is not None else None,
            base=prepared.base,
            conflict=prepared.conflict,
            auto_merge=is_auto_merge(card=card),
            max_checks=dispatcher.max_concurrent_checks,
            other_repos=others,
            context_full=context_full_last,
        )

        # A usage limit isn't a failure: push anything it did, then hold every run on this
        # backend until the reset (the owner hears once, platform-wide)
        if report.limited:
            pushed = ""
            if prepared.base is not None:
                message_limited = build_run_commit_message(
                    card_title=card.title, run_id=report.run_id,
                    outcome_name=OUTCOME_LIMITED, summary=None, error=report.error)
                sync = push_run_work(
                    connection=connection, project_name=project.name, card=card, folder=folder,
                    branch=branch, base=prepared.base, author=author, login=get_git_login(settings),
                    message=message_limited,
                )
                pushed = f"; pushed {branch}" if sync.pushed else ""
                pushed += "".join(f"; {note}" for note in push_others(message_limited)[0])
            until = usage_limits.record_limit(connection=connection, account=account,
                                              error=report.error, now=datetime.now(UTC),
                                              timezone=dispatcher.timezone)
            when = usage_limits.format_reset(until=until, now=now, timezone=dispatcher.timezone)
            return (f"{label}: usage limit reached, {card.title!r} waits until {when}"
                    f"{pushed}{saved_note}")
        usage_limits.clear_limit(connection=connection, account=account)

        # Stopped by the time limit: keep the work and resume next run, unless it keeps happening
        if report.timed_out:
            mark_messages_consumed(
                connection=connection,
                message_ids=[message.message_id for message in decision.messages],
            )
            pushed = ""
            if prepared.base is not None:
                message_stopped = build_run_commit_message(
                    card_title=card.title, run_id=report.run_id,
                    outcome_name=OUTCOME_TIMED_OUT, summary=None, error=None,
                    limit_minutes=dispatcher.run_time_limit_minutes)
                sync = push_run_work(
                    connection=connection, project_name=project.name, card=card, folder=folder,
                    branch=branch, base=prepared.base, author=author, login=get_git_login(settings),
                    message=message_stopped,
                )
                pushed = f"; pushed {branch}" if sync.pushed else ""
                pushed += "".join(f"; {note}" for note in push_others(message_stopped)[0])
            stops = count_trailing_outcomes(connection=connection, project=project.name,
                                                  card_item_id=card.item_id,
                                                  outcome=OUTCOME_TIMED_OUT)
            if stops >= TIMEOUTS_BEFORE_BLOCKED:
                card_now = Card(item_id=card.item_id, title=card.title, body=card.body,
                                status=STATUS_IN_PROGRESS, done_when=card.done_when,
                                issue=card.issue)
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project.name, board=board, card=card_now,
                                   status=STATUS_BLOCKED, speaker=member.name)
                add_alert(
                    connection=connection, project=project.name, kind=KIND_BLOCKED,
                    text=(f"{card.title!r} was stopped by the {dispatcher.run_time_limit_minutes}"
                          f"-minute time limit {stops} runs in a row, so it is Blocked. Its work "
                          f"is pushed; something in it probably never finishes."),
                    card_item_id=card.item_id,
                )
                woke = wake_manager_for_card(
                    connection=connection, entry=entry,
                    card=replace(card_now, status=STATUS_BLOCKED),
                    event_ref=f"run-{report.run_id}",
                    what=f"was stopped by the {dispatcher.run_time_limit_minutes}-minute time "
                         f"limit {stops} runs in a row",
                    details="Its work is pushed; something in it probably never finishes.")
                woke = f"; {woke}" if woke else ""
                return f"{label}: {card.title!r} timed out {stops} times, Blocked{pushed}{woke}"
            add_alert(
                connection=connection, project=project.name, kind=KIND_STOPPED,
                text=(f"{member.name}'s run on {card.title!r} was stopped by the "
                      f"{dispatcher.run_time_limit_minutes}-minute time limit. Its work is kept, "
                      f"and the next run picks up where it left off."),
                card_item_id=card.item_id,
            )
            return f"{label}: {card.title!r} stopped by the time limit, resumes next{pushed}"

        # Out of context: keep the work and retry once in a fresh session, then block
        if report.context_full:
            mark_messages_consumed(
                connection=connection,
                message_ids=[message.message_id for message in decision.messages],
            )
            pushed = ""
            if prepared.base is not None:
                context_message = (f"{card.title}: work so far (run #{report.run_id} ran out of "
                                   "context)")
                sync = push_run_work(
                    connection=connection, project_name=project.name, card=card, folder=folder,
                    branch=branch, base=prepared.base, author=author, login=get_git_login(settings),
                    message=context_message,
                )
                pushed = f"; pushed {branch}" if sync.pushed else ""
                pushed += "".join(f"; {note}" for note in push_others(context_message)[0])
            if is_context_full_blocked(connection=connection, project=project.name,
                                       card_item_id=card.item_id):
                card_now = Card(item_id=card.item_id, title=card.title, body=card.body,
                                status=STATUS_IN_PROGRESS, done_when=card.done_when,
                                issue=card.issue)
                move_card_and_post(settings=settings, connection=connection,
                                   project_name=project.name, board=board, card=card_now,
                                   status=STATUS_BLOCKED, speaker=member.name)
                add_alert(
                    connection=connection, project=project.name, kind=KIND_BLOCKED,
                    text=(f"{member.name} ran out of model context on {card.title!r} twice in a "
                          f"row, the second time in a fresh session told to read less, so it is "
                          f"Blocked. Its work is pushed. The card is probably too big for the "
                          f"model's context: split it, or give it to a bigger model. "
                          f"{report.error}"),
                    card_item_id=card.item_id,
                )
                woke = wake_manager_for_card(
                    connection=connection, entry=entry,
                    card=replace(card_now, status=STATUS_BLOCKED),
                    event_ref=f"run-{report.run_id}",
                    what="ran out of model context twice in a row",
                    details=(f"The second run was in a fresh session, told to read less. Its work "
                             f"is pushed. {report.error or ''}").strip())
                woke = f"; {woke}" if woke else ""
                return f"{label}: {card.title!r} ran out of context twice, Blocked{pushed}{woke}"
            add_alert(
                connection=connection, project=project.name, kind=KIND_STOPPED,
                text=(f"{member.name}'s run on {card.title!r} ran out of model context. Its work "
                      f"is kept, and the next run retries once in a fresh session, starting "
                      f"from the progress note."),
                card_item_id=card.item_id,
            )
            return f"{label}: {card.title!r} ran out of context, retried fresh next{pushed}"

        mark_messages_consumed(
            connection=connection,
            message_ids=[message.message_id for message in decision.messages],
        )
        outcome_name = OUTCOME_FAILED
        if report.outcome is not None:
            outcome_name = report.outcome.outcome
        status_new = OUTCOME_TO_STATUS[outcome_name]

        # Commit and push the branch, whatever the outcome (a failed run's work too), noting
        # any fix-ups of the outcome file's optional fields
        notes = [prepared.saved] if prepared.saved is not None else []
        changed = False
        warnings = report.outcome.warnings if report.outcome is not None else []
        if len(warnings) > 0:
            notes.append("outcome fixed up: " + "; ".join(warnings))
        if prepared.base is not None:
            message = build_run_commit_message(
                card_title=card.title, run_id=report.run_id, outcome_name=outcome_name,
                summary=report.outcome.summary if report.outcome is not None else None,
                error=report.error)
            sync = push_run_work(connection=connection, project_name=project.name, card=card,
                                 folder=folder, branch=branch, base=prepared.base,
                                 message=message, author=author, login=get_git_login(settings))
            changed = sync.ahead > 0 and has_diff(folder=folder, base=prepared.base)
            if sync.error is not None:
                notes.append("push FAILED")
                status_new = STATUS_BLOCKED if outcome_name == OUTCOME_DONE else status_new
            elif sync.pushed:
                notes.append(f"pushed {branch}" + (f" ({sync.commit})" if sync.commit else ""))
            others_notes, others_failed = push_others(message)
            notes += others_notes
            if others_failed and outcome_name == OUTCOME_DONE:
                status_new = STATUS_BLOCKED

        # Find the branch's pull request, or open one when finished work is ready for review
        pull = None
        pull_opened = False
        if repo is not None and prepared.base is not None:
            pull = find_branch_pull(settings=settings, repo=repo, branch=branch)
            if pull is None and outcome_name == OUTCOME_DONE and changed \
                    and status_new == STATUS_REVIEW:
                body = build_pull_body(outcome=report.outcome)
                suggestions = list_follow_up_titles_for_run(connection=connection,
                                                                  run_id=report.run_id)
                if len(suggestions) > 0:
                    body += "\n\n**Suggested follow-ups** (for the project's manager):\n"
                    body += "\n".join(f"- {title}" for title in suggestions)
                body += format_outcome_warnings(warnings=warnings)
                if card.issue is not None:
                    body += f"\n\nCloses #{card.issue.number}"
                try:
                    pull = open_pull_request(settings=settings, repo=repo, head=branch,
                                             base=prepared.base or "", title=card.title, body=body)
                    pull_opened = True
                    notes.append(f"opened pull request #{pull.number}")
                except GitHubApiError as error:
                    add_alert(
                        connection=connection,
                        project=project.name,
                        kind=KIND_SYNC,
                        text=f"Could not open a pull request for {card.title!r}: {error}",
                        card_item_id=card.item_id,
                    )
                    status_new = STATUS_BLOCKED

        # The card's other repos: a pull request in each that changed, opened by the platform and
        # recorded against the card (never merged automatically: often a publish, which is the
        # owner's)
        cross_pulls: List[PullRef] = []
        cross_opened = False
        if outcome_name == OUTCOME_DONE and status_new == STATUS_REVIEW:
            suggestions = list_follow_up_titles_for_run(connection=connection,
                                                              run_id=report.run_id)
            for other in others:
                cross = find_branch_pull(settings=settings, repo=other.repo, branch=other.branch)
                if cross is None and has_diff(folder=other.folder, base=other.base):
                    try:
                        cross = open_pull_request(
                            settings=settings, repo=other.repo, head=other.branch,
                            base=other.base, title=card.title,
                            body=build_cross_pull_body(
                                summary=report.outcome.summary if report.outcome else "",
                                project_repo=repo, card=card, suggestions=suggestions))
                        cross_opened = True
                        notes.append(f"opened {other.repo}#{cross.number}")
                    except GitHubApiError as error:
                        add_alert(connection=connection, project=project.name,
                                        kind=KIND_SYNC, card_item_id=card.item_id,
                                        text=(f"Could not open a pull request in {other.repo} "
                                              f"for {card.title!r}: {error}"))
                        status_new = STATUS_BLOCKED
                        continue
                if cross is not None:
                    cross = replace(cross, repo=other.repo)
                    add_cross_pull(connection=connection, project=project.name,
                                         card_item_id=card.item_id, repo=other.repo,
                                         number=cross.number, url=cross.url)
                    cross_pulls.append(cross)

        # Link the card's pull requests at the top of its issue, so the card shows them
        if pull_opened or cross_opened:
            try:
                link_card_pulls(settings=settings, connection=connection,
                                project_name=project.name, card=card, own=pull)
            except GitHubApiError as error:
                add_alert(connection=connection, project=project.name, kind=KIND_SYNC,
                                card_item_id=card.item_id,
                                text=f"Could not link the pull requests on {card.title!r}: {error}")

        # Merge it now if the card doesn't need the owner's review and the agent didn't ask for one
        merged = False
        merge_error = None
        if pull is not None and status_new == STATUS_REVIEW and repo is not None \
                and report.outcome is not None and outcome_name == OUTCOME_DONE \
                and is_auto_merge(card=card) and not report.outcome.review \
                and not is_owner_review(card=card):
            merge_error = merge_pull(settings=settings, repo=repo, number=pull.number)
            if merge_error is None:
                merged = True
                notes.append(f"merged pull request #{pull.number}")

        # Done with nothing left to review goes straight to Done
        if outcome_name == OUTCOME_DONE and status_new == STATUS_REVIEW:
            status_new = get_done_status(has_own_pull=pull is not None, own_merged=merged,
                                         cross_count=len(cross_pulls))

        # Finished work goes to the manager's Merge queue, unless it is the owner's to review: a
        # card labeled owner-review, one the worker asked the owner to review, or a merge the
        # platform could not make (that waits for the owner in Review)
        owner_review = is_owner_review(card=card) or (
            report.outcome is not None and report.outcome.review)
        finished = get_finished_status(status_new=status_new, outcome_name=outcome_name,
                                       owner_review=owner_review, merge_error=merge_error)
        if finished == STATUS_MERGE and status_new != STATUS_MERGE:
            add_message(
                connection=connection, project=project.name,
                text=(f"{card.title!r} is finished and in Merge: merge it when it is clean and its "
                      f"tests pass. Its pull requests are at the top of the card."),
                source_ref=f"merge-ready-run-{report.run_id}")
        status_new = finished

        # Reply where the owner wrote: on the pull request, else (an answer passed on by the
        # manager) in the project's channel
        if message_text is not None and pull is not None and repo is not None:
            comment_on_pull(settings=settings, repo=repo, number=pull.number,
                            body=format_reply(report=report, pull=None))
        elif message_text is not None:
            add_alert(
                connection=connection,
                project=project.name,
                kind=KIND_REPLY,
                text=format_reply(report=report, pull=pull),
                card_item_id=card.item_id,
                speaker=member.name,
            )

        # A later run's full summary goes on its pull request (the run that opened it put it in
        # the description), so the pings can stay short
        if message_text is None and pull is not None and repo is not None and not pull_opened \
                and report.outcome is not None \
                and outcome_name in (OUTCOME_DONE, OUTCOME_BLOCKED):
            comment_on_pull(settings=settings, repo=repo, number=pull.number,
                            body=format_run_comment(report=report))

        # Move the card and ping the owner when needed
        if status_new != STATUS_IN_PROGRESS:
            card_now = Card(item_id=card.item_id, title=card.title, body=card.body,
                            status=STATUS_IN_PROGRESS, done_when=card.done_when,
                            issue=card.issue)
            move_card_and_post(settings=settings, connection=connection,
                               project_name=project.name, board=board, card=card_now,
                               status=status_new, pull=pull, speaker=member.name)
        ping = build_outcome_ping(card=card, report=report, pull=pull, merged=merged,
                                  merge_error=merge_error, cross_pulls=cross_pulls,
                                  to_review=status_new == STATUS_REVIEW)
        if ping is not None:
            add_alert(connection=connection, project=project.name, kind=ping[0],
                            text=ping[1], card_item_id=card.item_id)

        # A failed run or a Blocked card: the manager hears about it now
        if report.outcome is None or status_new == STATUS_BLOCKED:
            woke = wake_manager_for_card(
                connection=connection, entry=entry, card=replace(card, status=status_new),
                event_ref=f"run-{report.run_id}",
                what="failed" if report.outcome is None else f"ended {outcome_name}",
                details=build_wake_details(report=report, notes=notes))
            if woke:
                notes.append(woke)
        if report.outcome is not None and report.outcome.outcome == OUTCOME_NEEDS_OWNER:
            number = f"#{card.issue.number} " if card.issue is not None else ""
            add_alert(connection=connection, project=project.name, kind=KIND_QUESTION,
                            text=f"Question on {number}{card.title}: {report.outcome.question}",
                            card_item_id=card.item_id, speaker=member.name)
            add_message(connection=connection, project=project.name,
                              text=(f"{member.name} asks, on card {number}{card.title!r}:"
                                    f" {report.outcome.question}\n(Its summary: "
                                    f"{report.outcome.summary})"))
            notes.append(f"asked {entry.manager.name} a question")
        suggested = list_follow_up_titles_for_run(connection=connection,
                                                        run_id=report.run_id)
        if len(suggested) > 0:
            notes.append(f"suggested {len(suggested)} follow-up(s) for the manager")

        # Summarize
        summary = f"{label}: ran {card.title!r} (run #{report.run_id}) -> {outcome_name}"
        summary += f", card {status_new}"
        summary += "".join(f"; {note}" for note in notes)
        return summary

    finally:
        if slot_file is not None:
            slot_file.close()
        lock_file.close()


# Start `dispatch.py <command>` for a project in its own process
def _start_dispatch_process(command: str, project_name: str, *extra: str) -> None:
    """Start a detached dispatch.py process for a project, logging to the project's log file."""

    # Start detached process
    log_path = LOG_DIR / f"{project_name.lower().replace(' ', '-')}.log"
    start_background(
        command=[sys.executable, str(DISPATCH_SCRIPT), command, "--project", project_name, *extra],
        log_path=log_path,
    )

    # Done
    return


# Start a project's workers, each as a background process
def start_worker_process(project_name: str) -> None:
    """Start `dispatch.py work` for each of a project's workers (shared ones too), each in its
    own process. A worker with no card of its own exits at once."""
    entry = find_entry(registry=load_registry(), name=project_name)
    for member in [*entry.workers, *entry.shared]:
        _start_dispatch_process("work", project_name, "--worker", member.name)


# Start the platform's overseer as a background process
def start_overseer_process(agent: str | None = None) -> None:
    """Start `dispatch.py oversee` for a top agent (the overseer, or the secretary by name; None
    means the overseer) in its own process, logging to the overseer's log file."""
    command = [sys.executable, str(DISPATCH_SCRIPT), "oversee"]
    if agent is not None:
        command += ["--agent", agent]
    start_background(command=command, log_path=LOG_DIR / "overseer.log")
    return


# Start a manager for one project as a background process
def start_manager_process(project_name: str) -> None:
    """Start `dispatch.py manage` for a project in its own process."""
    _start_dispatch_process(command="manage", project_name=project_name)


# Run one cycle across all active projects
def run_cycle(
    settings: Settings,
    connection: sqlite3.Connection,
    registry: Registry,
    now: datetime,
    start_worker: Callable[[str], None],
    start_manager: Callable[[str], None],
    *,
    ignore_hours: bool = False,
) -> List[str]:
    """
    The timer's entry point: wake managers with Discord messages waiting (any project, any
    hour); watch active projects' pull requests; then, in working hours, morning summaries,
    stall checks and a worker per active project. Outside working hours, only projects with
    feedback waiting get a worker.

    Parameters
    ----------
    settings : Settings
        Token and board owner.
    connection : sqlite3.Connection
        Open state database.
    registry : Registry
        Projects and dispatcher settings.
    now : datetime
        Time zone aware current time.
    start_worker : Callable[[str], None]
        Starts a worker for a project name, normally as a separate process.
    start_manager : Callable[[str], None]
        Starts a project's manager, normally as a separate process.
    ignore_hours : bool
        Act as if inside working hours (for manual runs).

    Returns
    -------
    List[str]
        One line per thing that happened.
    """

    # Keep the board's Worker field offering every team member
    working = ignore_hours or is_working_hours(now=now, dispatcher=registry.dispatcher)
    bot_login = fetch_commit_author(settings=settings).name
    lines = []
    roles: Dict[str, str] = {}
    for entry in registry.entries:
        roles.setdefault(entry.manager.name, "manager")
        for member in [*entry.workers, *entry.shared]:
            roles.setdefault(member.name, "worker")
    if len(registry.entries) > 0:
        board_number = registry.entries[0].project.board_number  # Every project shares it
        try:
            board_shared = load_board(settings=settings, board_number=board_number)
            if sync_worker_options(settings=settings, board=board_shared, roles=roles):
                lines.append("board: Worker field updated with the teams' names")
            if sync_status_options(settings=settings, board=board_shared):
                lines.append("board: Merge status added to the Status field")
            if ensure_text_fields(settings=settings, board=board_shared, names=SCHEDULE_FIELDS):
                lines.append("board: schedule fields added (Start, Repeat, Repeat until)")
            readme = build_board_readme(projects=[{
                "name": entry.project.name,
                "status": "active" if entry.active else "paused",
                "team": ", ".join([f"{entry.manager.name} (manager)",
                                   *[f"{member.name} ({member.get_runtime()})"
                                     for member in [*entry.workers, *entry.shared]]]),
                "repo": get_github_repo(folder=entry.project.folder) or "",
                "channel": get_channel_name(project_name=entry.project.name),
            } for entry in registry.entries],
                overseer=registry.overseer.name if registry.overseer is not None else None,
                secretary=registry.secretary.name if registry.secretary is not None else None)
            if update_board_readme(settings=settings, board=board_shared, readme=readme):
                lines.append("board: README updated")
        except GitHubApiError as error:
            lines.append(f"board: could not update the board's fields: {error}")

    # Check each active project
    for entry in registry.entries:
        name = entry.project.name

        # Discord messages waiting: wake the manager, for any project
        messages = list_pending_messages(connection=connection, project=name)
        if any(message.card_item_id is None for message in messages):
            start_manager(name)
            lines.append(f"{name}: manager started for waiting messages")
        repo = get_github_repo(folder=entry.project.folder)
        if not entry.active or repo is None:
            continue
        board = load_board(settings=settings, board_number=entry.project.board_number, repo=repo)

        # Pull requests: merges, closes, new feedback (and the cards' top lines), under the reviews
        # lock the sync shares; a pass skipped while a sync runs is done by the sync
        review_lock = try_lock_reviews()
        if review_lock is None:
            lines.append(f"{entry.project.name}: reviews skipped, a sync is running")
        else:
            try:
                lines += check_reviews(settings=settings, connection=connection, entry=entry,
                                       board=board, bot_login=bot_login)
            finally:
                review_lock.close()

        # Repeating cards: the next copy of each one picked up
        try:
            lines += schedule_repeats(settings=settings, connection=connection, entry=entry,
                                      board=board, repo=repo, now=now,
                                      timezone=registry.dispatcher.timezone)
        except (GitHubApiError, RuntimeError, ValueError) as error:
            lines.append(f"{name}: could not schedule a repeating card: {error}")

        # Paused (board_cli.py pause): no card work, and nothing reported as stalled for it
        if is_paused(connection=connection, project=name):
            lines.append(f"{name}: paused, no card work")
            continue

        # Outside working hours, only waiting feedback starts a worker
        if not working:
            if any(message.card_item_id is not None for message in messages):
                start_worker(name)
                lines.append(f"{name}: worker started for waiting feedback")
            continue

        # Morning summary, in the first cycle of the day
        if post_morning_summary(connection=connection, entry=entry, board=board,
                                dispatcher=registry.dispatcher, now=now):
            lines.append(f"{name}: morning summary stored")

        # Stall check
        stalled = check_stalls(connection=connection, entry=entry, board=board,
                               dispatcher=registry.dispatcher, now=now)
        for title in stalled:
            lines.append(f"{name}: stalled card reported: {title!r}")

        # Cards due soon that nobody is working
        for title in check_due_soon(connection=connection, entry=entry, board=board,
                                    dispatcher=registry.dispatcher, now=now):
            lines.append(f"{name}: due-soon card reported: {title!r}")

        # Start the manager on its own card, if one is ready
        if select_manager_card(board=board, entry=entry, now=now,
                               timezone=registry.dispatcher.timezone) is not None:
            start_manager(name)
            lines.append(f"{name}: manager started for its card")

        # Start the workers
        start_worker(name)
        lines.append(f"{name}: workers started")

    # Return output
    if len(lines) == 0 and not working:
        lines.append("outside working hours, nothing to do")
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Exercises the pure decisions offline."""

    # Local imports used only by the test
    from simplesoftwarefactory.board.engines.github_projects.api import BoardSchema, IssueRef, STATUS_TODO
    from simplesoftwarefactory.registry import DispatcherSettings
    from simplesoftwarefactory.state.messages import PendingMessage

    # Build a board from (title, status) pairs
    def make_board(cards: List[tuple[str, str]]) -> Board:
        schema = BoardSchema(
            project_id="P",
            title="Animal Facts",
            status_field_id="F",
            status_option_ids={},
        )
        cards_built = [
            Card(item_id=f"I_{index}", title=title, body="", status=status, done_when="x")
            for index, (title, status) in enumerate(cards)
        ]
        return Board(schema=schema, cards=cards_built)

    # The In Progress card is continued before starting a new one
    board = make_board([
        ("Dec 1", STATUS_DONE),
        ("Dec 2", STATUS_TODO),
        ("Dec 3", STATUS_IN_PROGRESS),
    ])
    decision = decide_work(board=board, runs_today=0, daily_cap=10)
    assert decision.card is not None and decision.card.title == "Dec 3" and not decision.start_card

    # Otherwise the top To Do card is started; Backlog is ignored
    board = make_board([("Idea", "Backlog"), ("Dec 2", STATUS_TODO), ("Dec 3", STATUS_TODO)])
    decision = decide_work(board=board, runs_today=0, daily_cap=10)
    assert decision.card is not None and decision.card.title == "Dec 2" and decision.start_card

    # A card in Review or Blocked doesn't stop the next To Do card
    board = make_board([
        ("Dec 2", STATUS_REVIEW),
        ("Dec 3", STATUS_BLOCKED),
        ("Dec 4", STATUS_TODO),
    ])
    decision = decide_work(board=board, runs_today=0, daily_cap=10)
    assert decision.card is not None and decision.card.title == "Dec 4"

    # A To Do card blocked by an open issue is skipped
    blocked_issue = IssueRef(node_id="N", number=5, repo="s/f", state="OPEN", open_blockers=[4])
    board_blocked = Board(schema=board.schema, cards=[
        Card(item_id="I_9", title="Dec 5", body="", status=STATUS_TODO, done_when="x",
             issue=blocked_issue),
    ])
    decision = decide_work(board=board_blocked, runs_today=0, daily_cap=10)
    assert decision.card is None

    # The daily cap stops runs; an empty board has nothing to do
    decision_capped = decide_work(board=board, runs_today=10, daily_cap=10)
    assert decision_capped.skip_reason == "daily cap of 10 runs reached"
    board_idle = make_board([("Idea", "Backlog")])
    decision_empty = decide_work(board=board_idle, runs_today=0, daily_cap=10)
    assert decision_empty.card is None

    # Feedback on a card resumes it, even past the daily cap; Discord messages are the manager's
    feedback = PendingMessage(message_id=1, text="Shorter, please.", card_item_id="I_0")
    discord = PendingMessage(message_id=2, text="Go with the wombat.", card_item_id=None)
    decision = decide_work(board=board, runs_today=10, daily_cap=10, messages=[discord, feedback])
    assert decision.card is not None and decision.card.title == "Dec 2" and decision.start_card
    assert decision.messages == [feedback]

    # A question waiting for the manager makes the project wait; an answer resumes the card
    board = make_board([("Dec 3", STATUS_IN_PROGRESS), ("Dec 4", STATUS_TODO)])
    decision = decide_work(board=board, runs_today=0, daily_cap=10, waiting_card_ids=["I_0"])
    assert decision.card is None and decision.skip_reason is not None
    answer = PendingMessage(message_id=3, text="Use JetBrains Mono.", card_item_id="I_0")
    decision = decide_work(board=board, runs_today=0, daily_cap=10, messages=[answer],
                           waiting_card_ids=["I_0"])
    assert decision.card is not None and decision.card.title == "Dec 3"

    # Cards belong to their named worker; nobody (or a name not on the team) means the first
    # worker; the manager's cards are kept apart from the workers'
    from dataclasses import replace
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import ProjectEntry
    entry_team = ProjectEntry(
        project=Project(name="Animal Facts", folder=Path("/tmp/x"), board_number=7, owner="Ada"),
        active=True, daily_cap=1,
        manager=Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="CodeMonkey", agent=AGENT_QWEN_CODE),
                 Member(name="Researcher", agent=AGENT_QWEN_CODE)],
    )
    board_team = make_board([("Fact", STATUS_TODO), ("Sources", STATUS_TODO),
                             ("Plan week", STATUS_TODO), ("Stray", STATUS_TODO)])
    board_team = Board(schema=board_team.schema, cards=[
        board_team.cards[0],
        replace(board_team.cards[1], worker="researcher"),
        replace(board_team.cards[2], worker="Zookeeper"),
        replace(board_team.cards[3], worker="Someone Else"),
    ])
    names = {card.title: get_card_member(entry=entry_team, card=card).name
             for card in board_team.cards}
    assert names == {"Fact": "CodeMonkey", "Sources": "Researcher", "Plan week": "Zookeeper",
                     "Stray": "CodeMonkey"}
    monkey = filter_member_board(board=board_team, entry=entry_team,
                                 member=entry_team.workers[0])
    assert [card.title for card in monkey.cards] == ["Fact", "Stray"]
    manager_card = select_manager_card(board=board_team, entry=entry_team)
    assert manager_card is not None and manager_card.title == "Plan week"
    assert is_manager_card(entry=entry_team, card=manager_card)
    assert get_worker_folder(project_name="Animal Facts", member_name="CodeMonkey").parts[-2:] == (
        "animal-facts", "codemonkey")

    # A shared worker owns its cards in any project, in its own copy of each project's repo
    soup = Member(name="SoupCoder", agent=AGENT_QWEN_CODE)
    entry_shared = replace(entry_team, shared=[soup])
    card_shared = replace(board_team.cards[0], worker="SoupCoder")
    assert get_card_member(entry=entry_shared, card=card_shared) == soup
    assert get_card_member(entry=entry_team, card=card_shared).name == "CodeMonkey"
    folders = {get_worker_folder(project_name=name, member_name="SoupCoder")
               for name in ("Animal Facts", "Garden Planner")}
    assert len(folders) == 2

    # Run slots: taken until closed, none left once all are held (in a scratch lock folder)
    import tempfile
    lock_dir_real = globals()["LOCK_DIR"]
    with tempfile.TemporaryDirectory() as lock_dir:
        globals()["LOCK_DIR"] = Path(lock_dir)
        assert count_free_slots(slots=2) == 2
        slot_one = try_take_slot(slots=2)
        slot_two = try_take_slot(slots=2)
        assert slot_one is not None and slot_two is not None
        assert count_free_slots(slots=2) == 0 and try_take_slot(slots=2) is None
        slot_one.close()
        assert count_free_slots(slots=2) == 1
        slot_two.close()
    globals()["LOCK_DIR"] = lock_dir_real

    # Working hours follow the dispatcher's time zone (Hermosillo is UTC-7, no daylight saving)
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    utc = ZoneInfo("UTC")
    seven_am  = datetime(2026, 12, 1, 14, 0, tzinfo=utc)
    six_59_am = datetime(2026, 12, 1, 13, 59, tzinfo=utc)
    nine_pm   = datetime(2026, 12, 2, 4, 0, tzinfo=utc)
    assert is_working_hours(now=seven_am, dispatcher=dispatcher)
    assert not is_working_hours(now=six_59_am, dispatcher=dispatcher)
    assert not is_working_hours(now=nine_pm, dispatcher=dispatcher)

    # A card stalls only after stall_hours without a run
    now = datetime(2026, 12, 1, 20, 0, tzinfo=utc)
    board = make_board([
        ("Old", STATUS_IN_PROGRESS),
        ("Fresh", STATUS_IN_PROGRESS),
        ("New", STATUS_IN_PROGRESS),
    ])
    last_runs = {"I_0": now - timedelta(hours=7), "I_1": now - timedelta(hours=1), "I_2": None}
    stalls = find_stalls(board=board, last_run_times=last_runs, now=now, stall_hours=6)
    assert [card.title for card in stalls] == ["Old"]

    # A run out of context is retried once (fresh) before the card is blocked
    import tempfile
    with tempfile.TemporaryDirectory() as folder_text:
        connection = open_state(db_path=Path(folder_text) / "state.db")
        def log_run(outcome: str) -> None:
            run_id = start_run(connection=connection, project="P", agent="qwen_code",
                                     card_item_id="I_1", card_title="Card", worker="Tinker")
            finish_run(connection=connection, run_id=run_id, finish=RunFinish(
                session_ref=None, outcome=outcome, summary=None, question=None,
                error="Context full", input_tokens=None, output_tokens=None, cost_usd=0.0))
        log_run(outcome=OUTCOME_CONTEXT_FULL)
        assert not is_context_full_blocked(connection=connection, project="P", card_item_id="I_1")
        log_run(outcome=OUTCOME_CONTEXT_FULL)
        assert is_context_full_blocked(connection=connection, project="P", card_item_id="I_1")
        log_run(outcome=OUTCOME_PROGRESS)
        log_run(outcome=OUTCOME_CONTEXT_FULL)
        assert not is_context_full_blocked(connection=connection, project="P", card_item_id="I_1")
        connection.close()

    # The outcome file's fix-ups are listed in the pull request, and nothing when there are none
    assert format_outcome_warnings(warnings=[]) == ""
    section = format_outcome_warnings(warnings=["follow-up 1 was a plain string"])
    assert section == ("\n\n**Outcome file fixed up** (its optional fields were malformed):\n"
                       "- follow-up 1 was a plain string")

    # Deadlines: a Due within the window (or past) is due soon; later, unreadable or none isn't
    from dataclasses import replace as replace_card
    import tempfile
    def due_card(title: str, status: str, due: str | None) -> Card:
        return Card(item_id=f"I_{title}", title=title, body="", status=status, done_when="x",
                    due=due)
    soon = due_card("Ship", STATUS_TODO, "2026-12-02T12:00:00-07:00")      # 23 h away
    later = due_card("Later", STATUS_TODO, "2026-12-04T12:00:00-07:00")    # 3 days away
    past = due_card("Overdue", STATUS_BLOCKED, "2026-12-01T09:00:00-07:00")
    unread = due_card("Odd", STATUS_TODO, "Friday")
    assert get_due_soon(card=soon, now=now, dispatcher=dispatcher) == datetime(
        2026, 12, 2, 19, 0, tzinfo=utc)
    assert get_due_soon(card=later, now=now, dispatcher=dispatcher) is None
    assert get_due_soon(card=past, now=now, dispatcher=dispatcher) is not None
    assert get_due_soon(card=unread, now=now, dispatcher=dispatcher) is None
    assert get_due_soon(card=due_card("None", STATUS_TODO, None), now=now,
                        dispatcher=dispatcher) is None

    # Due soon and not In Progress is reported, soonest first; In Progress and Done aren't
    working = replace_card(soon, item_id="I_working", title="Working", status=STATUS_IN_PROGRESS)
    done = replace_card(soon, item_id="I_done", title="Shipped", status=STATUS_DONE)
    board_due = Board(schema=board.schema, cards=[soon, later, past, unread, working, done])
    assert [card.title for card, _ in find_due_soon(board=board_due, now=now,
                                                    dispatcher=dispatcher)] == ["Overdue", "Ship"]

    # The criterion: with one slot, the project whose card is due tomorrow runs before a
    # routine project that waited longer; without deadlines, the longest waiting goes first
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        routine = due_card("Daily fact", STATUS_TODO, None)
        mark_waiting(connection=connection, project="Routine/Worker",
                           now=now - timedelta(hours=1),
                           due=get_due_soon(card=routine, now=now, dispatcher=dispatcher))
        mark_waiting(connection=connection, project="Deadline/Mason", now=now,
                           due=get_due_soon(card=soon, now=now, dispatcher=dispatcher))
        mark_waiting(connection=connection, project="Routine/Worker", now=now)
        def ahead_of(line_key: str) -> List[str]:
            return list_waiting_ahead(connection=connection, project=line_key,
                                            seen_since=now - WAITING_STALE, now=now,
                                            routine_max_wait=ROUTINE_MAX_WAIT)
        assert ahead_of("Deadline/Mason") == [] and ahead_of("Routine/Worker") == ["Deadline/Mason"]
        mark_waiting(connection=connection, project="Deadline/Mason", now=now,
                           due=get_due_soon(card=later, now=now, dispatcher=dispatcher))
        assert ahead_of("Routine/Worker") == [] and ahead_of("Deadline/Mason") == ["Routine/Worker"]

        # The due-soon alert, once a day per card, with what to do about it (alerts are stamped
        # with the real clock, so this part runs at the real time)
        entry_due = ProjectEntry(
            project=Project(name="Chess Club", folder=Path("/tmp/hc"), board_number=9,
                            owner="Ada"),
            active=True, daily_cap=10, manager=Member(name="Foreman", agent=AGENT_CLAUDE_CODE),
            workers=[Member(name="Mason", agent=AGENT_CLAUDE_CODE)],
        )
        real = datetime.now(utc).replace(microsecond=0)
        ship_due = format_time(moment=real + timedelta(hours=23), timezone=dispatcher.timezone)
        board_real = Board(schema=board.schema, cards=[
            replace_card(soon, due=ship_due),
            replace_card(past, due=format_time(moment=real - timedelta(hours=1),
                                               timezone=dispatcher.timezone)),
            replace_card(working, due=ship_due)])
        assert check_due_soon(connection=connection, entry=entry_due, board=board_real,
                              now=real, dispatcher=dispatcher) == ["Overdue", "Ship"]
        assert check_due_soon(connection=connection, entry=entry_due, board=board_real,
                              now=real, dispatcher=dispatcher) == []
        texts = {row["text"] for row in list_unsent_alerts(connection=connection)
                 if row["kind"] == KIND_DUE}
        assert (f"'Ship' is due {ship_due} but is To Do. Move it to the top of To Do so its "
                f"worker takes it next.") in texts
        assert any(text.startswith("'Overdue' was due ") and "Blocked" in text for text in texts)
        connection.close()

    # Every outcome gets a commit message: the summary, or what stopped the run
    message_done = build_run_commit_message(card_title="Day 2", run_id=7, outcome_name="done",
                                            summary="Wrote it.", error=None)
    assert message_done == "Day 2: Wrote it.\n\nRun #7, outcome done."
    message_failed = build_run_commit_message(card_title="Day 2", run_id=7, summary=None,
                                              outcome_name=OUTCOME_FAILED, error="Crashed")
    assert message_failed == "Day 2: work so far (run #7 failed)\n\nCrashed"
    assert build_run_commit_message(card_title="Day 2", run_id=7, summary=None, error="x",
                                    outcome_name=OUTCOME_LIMITED) == (
        "Day 2: work so far (run #7 hit a usage limit)")
    assert "180-minute time limit" in build_run_commit_message(
        card_title="Day 2", run_id=7, outcome_name=OUTCOME_TIMED_OUT, summary=None,
        error=None, limit_minutes=180)

    # A failed or limited run's work reaches the card's branch on GitHub; a failed push alerts
    from simplesoftwarefactory.git_sync import IDENTITY_VARIABLES, _git
    environment_saved = {name: os.environ.pop(name) for name in IDENTITY_VARIABLES
                         if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
            author = Identity(name="test-bot", email="bot@example.com")
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "work"])
            work = root / "work"
            (work / "README.md").write_text("Hi\n")
            _git(folder=work, arguments=["add", "-A"])
            _git(folder=work, arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=work, arguments=["push", "-q", "origin", "HEAD:main"])
            connection = open_state(db_path=root / "state.db")
            card = Card(item_id="I_1", title="Day 2", body="", status=STATUS_IN_PROGRESS,
                        done_when="x")
            for outcome_name, file_name in ((OUTCOME_FAILED, "failed.md"),
                                            (OUTCOME_LIMITED, "limited.md")):
                assert prepare_branch(folder=work, branch="card/1-day-2",
                                      author=author).error is None
                (work / file_name).write_text("Half done\n")
                sync = push_run_work(
                    connection=connection, project_name="Facts", card=card, folder=work,
                    branch="card/1-day-2", base="main", author=author, login=None,
                    message=build_run_commit_message(card_title=card.title, run_id=1,
                                                     outcome_name=outcome_name, summary=None,
                                                     error="Crashed"))
                assert sync.pushed and sync.error is None
                shown = _git(folder=root / "remote.git",
                             arguments=["show", f"card/1-day-2:{file_name}"])
                assert shown.returncode == 0
            log = _git(folder=root / "remote.git",
                       arguments=["log", "--format=%s", "card/1-day-2"]).stdout
            assert "Day 2: work so far (run #1 failed)" in log
            assert "Day 2: work so far (run #1 hit a usage limit)" in log
            assert list_unsent_alerts(connection=connection) == []
            _git(folder=work, arguments=["remote", "set-url", "--push", "origin",
                                         str(root / "missing.git")])
            (work / "more.md").write_text("More\n")
            sync = push_run_work(connection=connection, project_name="Facts", card=card,
                                 folder=work, branch="card/1-day-2", base="main",
                                 author=author, login=None, message="x")
            assert not sync.pushed and sync.error is not None
            alerts = list_unsent_alerts(connection=connection)
            assert [row["kind"] for row in alerts] == [KIND_SYNC]
            connection.close()
    finally:
        os.environ.update(environment_saved)

    # A failed run or a Blocked card wakes the manager with what happened, once per event
    import tempfile
    from simplesoftwarefactory.outcome import Outcome
    failed = RunReport(run_id=119, outcome=None, error="Run finished without a valid outcome",
                       session_ref=None, resumed=False)
    details = build_wake_details(report=failed, notes=[])
    assert details == "Run #119. Error: Run finished without a valid outcome"
    blocked = RunReport(run_id=120, session_ref=None, resumed=False, error=None,
                        outcome=Outcome(outcome=OUTCOME_BLOCKED, summary="Needs the API key.",
                                        question=None, follow_ups=[]))
    assert build_wake_details(report=blocked, notes=["push FAILED", "pushed x"]) == (
        "Run #120. Outcome: blocked. Summary: Needs the API key. Platform: push FAILED")
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        started: List[str] = []
        card_fact = replace(board_team.cards[0], status=STATUS_BLOCKED)
        def wake(event: str, card_now: Card = card_fact) -> str:
            return wake_manager_for_card(connection=connection, entry=entry_team, card=card_now,
                                         event_ref=event, what="failed", details=details,
                                         start_manager=started.append)
        assert wake("run-119") == "woke Zookeeper" and started == ["Animal Facts"]
        assert wake("run-119") == "" and len(started) == 1
        message = list_pending_messages(connection=connection, project="Animal Facts")[0]
        assert message.text.startswith("Platform: card 'Fact' (CodeMonkey) failed, and is "
                                       "Blocked.\nRun #119. Error: Run finished")
        assert "move it back for the worker" in message.text

        # At most MAX_MANAGER_WAKES a day per card; then the owner is pinged, once
        assert wake("run-121") == "woke Zookeeper" and wake("run-122") == "woke Zookeeper"
        assert wake("run-123").startswith("pinged Ada") and wake("run-124") == ""
        assert len(started) == MAX_MANAGER_WAKES
        pings = [row for row in list_unsent_alerts(connection=connection)
                 if row["kind"] == KIND_NEEDS_OWNER]
        assert len(pings) == 1 and "it is yours now" in pings[0]["text"]

        # Another card has its own count; the manager's own card never wakes it
        assert wake("run-125", replace(board_team.cards[1], status=STATUS_BLOCKED)) == (
            "woke Zookeeper")
        assert wake("run-126", replace(board_team.cards[2], status=STATUS_BLOCKED)) == ""
        assert len(started) == MAX_MANAGER_WAKES + 1
        connection.close()

    # Cross-repo work: where a card stands from all its pull requests
    own = "grace/chess"
    site = "ada-lovelace/site"
    def pr(number: int, state_now: str, repo_now: str = "") -> PullRef:
        return PullRef(number=number, state=state_now, url=f"https://x/{number}", repo=repo_now)
    assert decide_review(pulls=[], own_repo=own) is None
    assert decide_review(pulls=[pr(20, "CLOSED"), pr(21, PULL_MERGED)], own_repo=own) == "merged"
    assert decide_review(pulls=[pr(20, "CLOSED")], own_repo=own) == "closed"
    assert decide_review(pulls=[pr(21, PULL_MERGED), pr(8, "OPEN", site)],
                         own_repo=own) == "open"
    assert decide_review(pulls=[pr(21, PULL_MERGED, own), pr(8, PULL_MERGED, site)],
                         own_repo=own) == "merged"
    assert decide_review(pulls=[pr(21, PULL_MERGED), pr(8, "CLOSED", site)],
                         own_repo=own) == "closed"
    assert decide_review(pulls=[pr(7, "CLOSED", site), pr(8, "OPEN", site)],
                         own_repo=own) == "open"

    # A finished card waits in Review for any pull request; one in another repo is never merged
    # automatically, so an auto-merge card with one stays in Review
    assert get_done_status(has_own_pull=True, own_merged=True, cross_count=1) == STATUS_REVIEW
    assert get_done_status(has_own_pull=True, own_merged=True, cross_count=0) == STATUS_DONE
    assert get_done_status(has_own_pull=False, own_merged=False, cross_count=1) == STATUS_REVIEW
    assert get_done_status(has_own_pull=False, own_merged=False, cross_count=0) == STATUS_DONE
    assert get_done_status(has_own_pull=True, own_merged=False, cross_count=0) == STATUS_REVIEW

    # The Review ping lists every pull request; a cross PR's body links the card, no "Closes"
    from simplesoftwarefactory.board.engines.github_projects.api import IssueRef
    from simplesoftwarefactory.outcome import Outcome as OutcomeCross
    issue_16 = IssueRef(node_id="N", number=16, repo=own, state="OPEN", open_blockers=[],
                        pulls=[], labels=[])
    card_16 = Card(item_id="I_16", title="Site PR", body="", status=STATUS_IN_PROGRESS,
                   done_when="x", issue=issue_16, repos=(site,))
    done_16 = RunReport(run_id=9, session_ref=None, resumed=False, error=None,
                        outcome=OutcomeCross(outcome=OUTCOME_DONE, summary="Game on the site.",
                                             question=None, follow_ups=[]))
    ping = build_outcome_ping(card=card_16, report=done_16, pull=None,
                              cross_pulls=[pr(8, "OPEN", site)])
    assert ping is not None and ping[0] == KIND_REVIEW and f"{site}#8" in ping[1]
    ping = build_outcome_ping(card=card_16, report=done_16, pull=pr(30, "OPEN"),
                              cross_pulls=[pr(8, "OPEN", site)])
    assert ping is not None and "PR #30" in ping[1] and f"{site}#8" in ping[1]

    # A finished card goes to its manager's Merge queue unless the owner reviews it (owner-review,
    # the worker's review request) or its merge failed; only a card waiting for the owner is pinged
    assert get_finished_status(status_new=STATUS_REVIEW, outcome_name=OUTCOME_DONE,
                               owner_review=False, merge_error=None) == STATUS_MERGE
    assert get_finished_status(status_new=STATUS_REVIEW, outcome_name=OUTCOME_DONE,
                               owner_review=True, merge_error=None) == STATUS_REVIEW
    assert get_finished_status(status_new=STATUS_REVIEW, outcome_name=OUTCOME_DONE,
                               owner_review=False, merge_error="conflicts") == STATUS_REVIEW
    assert get_finished_status(status_new=STATUS_DONE, outcome_name=OUTCOME_DONE,
                               owner_review=False, merge_error=None) == STATUS_DONE
    assert build_outcome_ping(card=card_16, report=done_16, pull=pr(30, "OPEN"),
                              cross_pulls=[pr(8, "OPEN", site)], to_review=False) is None
    ping = build_outcome_ping(card=card_16, report=done_16, pull=pr(30, "OPEN"),
                              to_review=False, merge_error="conflicts")
    assert ping is not None and ping[0] == KIND_REVIEW

    # A ping is a headline, an action and a link; the full summary stays off it, and goes on the
    # pull request (the description, or a comment on a later run)
    long_summary = "Built the page. " + "Detail line. " * 40
    done_long = RunReport(run_id=10, session_ref=None, resumed=False, error=None,
                          outcome=OutcomeCross(outcome=OUTCOME_DONE, summary=long_summary,
                                               question=None, follow_ups=[],
                                               headline="Built the page."))
    ping = build_outcome_ping(card=card_16, report=done_long, pull=pr(31, "OPEN"))
    assert ping is not None and ping[0] == KIND_REVIEW
    assert ping[1].count("\n") == 1 and "Built the page." in ping[1] and "PR #31" in ping[1]
    assert "Detail line" not in ping[1] and "Review PR #31" in ping[1]
    assert build_pull_body(outcome=done_long.outcome) == f"**Built the page.**\n\n{long_summary}"
    assert build_pull_body(outcome=OutcomeCross(outcome=OUTCOME_DONE, summary="Same.",
                                                question=None, follow_ups=[],
                                                headline="Same.")) == "Same."
    assert format_run_comment(report=done_long).startswith("**Run #10 (done):** Built the page.")
    failed_long = RunReport(run_id=11, session_ref=None, resumed=False, error="boom " * 60,
                            outcome=None)
    ping = build_outcome_ping(card=card_16, report=failed_long, pull=None)
    assert ping is not None and ping[0] == KIND_FAILED and "failed and is Blocked" in ping[1]
    assert ping[1].count("\n") == 1 and "issues/16" in ping[1] and len(ping[1]) < 400
    blocked_report = RunReport(run_id=12, session_ref=None, resumed=False, error=None,
                               outcome=OutcomeCross(outcome=OUTCOME_BLOCKED, summary=long_summary,
                                                    question=None, follow_ups=[],
                                                    headline="Needs the API key."))
    ping = build_outcome_ping(card=card_16, report=blocked_report, pull=None)
    assert ping is not None and ping[0] == KIND_BLOCKED and "Needs the API key." in ping[1]
    assert "Detail line" not in ping[1] and "run #12" in ping[1]
    ping = build_outcome_ping(card=card_16, report=blocked_report, pull=pr(32, "OPEN"))
    assert ping is not None and "PR #32" in ping[1] and "Detail line" not in ping[1]
    body = build_cross_pull_body(summary="Game on the site.", project_repo=own, card=card_16,
                                 suggestions=["Add a dark theme"])
    assert "For grace/chess#16: https://github.com/grace/chess/issues/16" in body
    assert "Closes" not in body and "- Add a dark theme" in body

    # The card's own and other-repo pull requests are linked at the top of its issue once; a
    # second call with the issue already linked edits nothing
    with tempfile.TemporaryDirectory() as link_root:
        link_db = open_state(db_path=Path(link_root) / "state.db")
        add_cross_pull(connection=link_db, project="animal-facts", card_item_id="I_16",
                             repo=site, number=9, url="https://x/9")
        edits: list[str] = []
        saved_edit = globals()["edit_card"]
        globals()["edit_card"] = lambda settings, card, title, body: edits.append(body)
        try:
            link_card_pulls(settings=None, connection=link_db, project_name="animal-facts",
                            card=card_16, own=pr(3, "OPEN"))
            assert edits == ["**Pull requests: https://x/3 · https://x/9**"]
            linked_16 = replace(card_16, body=edits[0])
            link_card_pulls(settings=None, connection=link_db, project_name="animal-facts",
                            card=linked_16, own=pr(3, "OPEN"))
            assert len(edits) == 1
        finally:
            globals()["edit_card"] = saved_edit
        link_db.close()

    # Every board card's top line: its pull requests (from GitHub's links and other repos), or a
    # waiting line for a Review card with none; a card already right is not edited, so a second
    # pass changes nothing
    top_repo = "grace/facts"
    def top_issue(number: int, pulls: List[PullRef]) -> IssueRef:
        return IssueRef(node_id=f"N{number}", number=number, repo=top_repo, state="OPEN",
                        pulls=pulls)
    closed_pull = PullRef(number=7, state="CLOSED", url="https://x/7", repo=top_repo)
    merged_pull = PullRef(number=6, state=PULL_MERGED, url="https://x/6", repo=top_repo)
    open_pull = PullRef(number=5, state="OPEN", url="https://x/5", repo=top_repo)
    site_record = CrossPull(project="Animal Facts", card_item_id="T_review_pr",
                                  repo="grace/site", number=9, url="https://x/9")
    review_pr = Card(item_id="T_review_pr", title="Opened by hand", body="Write it.",
                     status=STATUS_REVIEW, done_when="x",
                     issue=top_issue(1, [closed_pull, merged_pull, open_pull]))
    assert get_card_pull_urls(card=review_pr, cross=[site_record]) == [
        "https://x/5", "https://x/6", "https://x/9"]
    assert get_card_pull_urls(card=replace(review_pr, issue=top_issue(1, [closed_pull])),
                              cross=[]) == ["https://x/7"]
    assert get_card_pull_urls(card=replace(review_pr, issue=top_issue(1, [])), cross=[]) == []

    top_schema = BoardSchema(project_id="P", title="Animal Facts", status_field_id="F",
                             status_option_ids={})
    top_cards = [
        review_pr,
        Card(item_id="T_review_none", title="No PR", body="Write it.", status=STATUS_REVIEW,
             done_when="x", issue=top_issue(2, [])),
        Card(item_id="T_review_stale", title="Stale PR line", body="**Pull request: https://x/0**"
             "\n\nWrite it.", status=STATUS_REVIEW, done_when="x", issue=top_issue(3, [])),
        Card(item_id="T_review_waiting", title="Escalated", body="**Waiting on Shep: which "
             "bridge?** https://x/q\n\nWrite it.", status=STATUS_REVIEW, done_when="x",
             issue=top_issue(4, [])),
        Card(item_id="T_progress", title="Working", body="Write it.", status=STATUS_IN_PROGRESS,
             done_when="x", issue=top_issue(5, [])),
        Card(item_id="T_done", title="Done", body="Write it.", status=STATUS_DONE, done_when="x",
             issue=top_issue(6, [])),
    ]
    top_board = Board(schema=top_schema, cards=top_cards)
    top_edits: list = []
    saved_top_edit = globals()["edit_card"]
    globals()["edit_card"] = lambda settings, card, title, body: top_edits.append((card.item_id,
                                                                                  body))
    try:
        with tempfile.TemporaryDirectory() as folder_top:
            db_top = open_state(db_path=Path(folder_top) / "state.db")
            add_cross_pull(connection=db_top, project="Animal Facts",
                                 card_item_id="T_review_pr", repo="grace/site", number=9,
                                 url="https://x/9")
            lines_top = link_board_cards(settings=None, connection=db_top,
                                         project_name="Animal Facts", board=top_board,
                                         owner="Shep")
            edited_top = dict(top_edits)
            assert set(edited_top) == {"T_review_pr", "T_review_none", "T_review_stale"}
            assert len(lines_top) == 3 and len(top_edits) == 3
            assert edited_top["T_review_pr"] == (
                "**Pull requests: https://x/5 · https://x/6 · https://x/9**\n\nWrite it.")
            assert edited_top["T_review_none"].startswith(
                "**Waiting on Shep: no pull request yet, check the card** "
                "https://github.com/grace/facts/issues/2\n\nWrite it.")
            assert edited_top["T_review_stale"].startswith("**Waiting on Shep:")
            assert "https://x/0" not in edited_top["T_review_stale"]

            # A second pass over the edited board edits nothing
            again = Board(schema=top_schema, cards=[
                replace(card, body=edited_top.get(card.item_id, card.body)) for card in top_cards])
            link_board_cards(settings=None, connection=db_top, project_name="Animal Facts",
                             board=again, owner="Shep")
            assert len(top_edits) == 3
            db_top.close()
    finally:
        globals()["edit_card"] = saved_top_edit

    # The reviews lock is taken by one pass at a time; a sync that finds it held says so and does
    # nothing (no GitHub call, so no settings needed)
    with tempfile.TemporaryDirectory() as folder_reviews_lock:
        lock_dir_saved_reviews = globals()["LOCK_DIR"]
        globals()["LOCK_DIR"] = Path(folder_reviews_lock)
        try:
            held_reviews = try_lock_reviews()
            assert held_reviews is not None and try_lock_reviews() is None
            held_reviews.close()
            free_reviews = try_lock_reviews()
            assert free_reviews is not None
            free_reviews.close()
            held_reviews = try_lock_reviews()
            assert sync_reviews(settings=None, connection=None, registry=None) == [
                "reviews skipped: another review pass is running"]
            held_reviews.close()
        finally:
            globals()["LOCK_DIR"] = lock_dir_saved_reviews

    # The other repo is cloned into .repos on first use, kept out of the project's repo,
    # reused after, and its work is pushed on its own prefixed branch for a done and a failed
    # run; a missing repo is an error
    from simplesoftwarefactory.utils.github_api import GithubSettings as SettingsCross
    from simplesoftwarefactory.git_sync import IDENTITY_VARIABLES as IDENTITY_CROSS
    from simplesoftwarefactory.git_sync import _git as git_cross
    saved_identity = {name: os.environ.pop(name) for name in IDENTITY_CROSS if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
            author_cross = Identity(name="test-bot", email="bot@example.com")
            for remote, default in (("chess.git", "main"), ("site.git", "master")):
                git_cross(folder=root, arguments=["init", "-q", "--bare", "-b", default, remote])
                seed = root / f"seed-{remote}"
                git_cross(folder=root, arguments=["clone", "-q", str(root / remote), seed.name])
                (seed / "README.md").write_text("Hi\n")
                git_cross(folder=seed, arguments=["add", "-A"])
                git_cross(folder=seed, arguments=[*identity, "commit", "-q", "-m", "init"])
                git_cross(folder=seed, arguments=["push", "-q", "origin", f"HEAD:{default}"])
            git_cross(folder=root, arguments=["clone", "-q", str(root / "chess.git"), "worker"])
            worker = root / "worker"
            assert prepare_branch(folder=worker, branch="card/16-site-pr",
                                  author=author_cross).error is None
            settings_cross = SettingsCross(github_token="t", board_owner="ada-lovelace")
            urls = {site: str(root / "site.git"), "grace/missing": str(root / "missing.git")}
            others, problem = prepare_other_repos(settings=settings_cross, folder=worker,
                                                  card=card_16, project_repo="grace/Chess",
                                                  author=author_cross, clone_url=urls.__getitem__)
            assert problem is None and len(others) == 1
            other = others[0]
            assert other.folder == worker / ".repos" / "ada-lovelace" / "site"
            assert (other.branch, other.base) == ("chess/card/16-site-pr", "master")
            assert git_cross(folder=worker, arguments=["status", "--porcelain"]).stdout == ""
            connection = open_state(db_path=root / "state.db")
            for outcome_name, file_name in ((OUTCOME_FAILED, "half.html"),
                                            (OUTCOME_DONE, "chess.html")):
                (other.folder / file_name).write_text("<p>Chess</p>\n")
                sync = push_run_work(
                    connection=connection, project_name="Chess", card=card_16,
                    folder=other.folder, branch=other.branch, base=other.base,
                    author=author_cross, login=None, repo_name=other.repo,
                    message=build_run_commit_message(card_title=card_16.title, run_id=9,
                                                     outcome_name=outcome_name,
                                                     summary="Game on the site.",
                                                     error="Crashed"))
                assert sync.pushed, sync
                assert git_cross(folder=root / "site.git", arguments=[
                    "show", f"{other.branch}:{file_name}"]).returncode == 0
            assert has_diff(folder=other.folder, base=other.base)
            again, problem = prepare_other_repos(settings=settings_cross, folder=worker,
                                                 card=card_16, project_repo="grace/Chess",
                                                 author=author_cross, clone_url=lambda repo: "x")
            assert problem is None and (again[0].folder / "chess.html").exists()
            card_missing = replace(card_16, repos=("grace/missing",))
            _, problem = prepare_other_repos(settings=settings_cross, folder=worker,
                                             card=card_missing, project_repo="grace/Chess",
                                             author=author_cross, clone_url=urls.__getitem__)
            assert problem is not None and problem.startswith("grace/missing:")
            connection.close()
    finally:
        os.environ.update(saved_identity)
    # Conflicting pull requests: only the top one's worker is queued, one at a time
    from simplesoftwarefactory.board.engines.github_projects.api import IssueRef, MERGEABLE_CLEAN
    def review_card(index: int, mergeable: str, head: str = "a") -> Card:
        pull = PullRef(number=30 + index, state="OPEN", url=f"https://x/pull/{30 + index}",
                       mergeable=mergeable, head_oid=f"{head}{index}")
        issue = IssueRef(node_id=f"N_{index}", number=index, repo="grace/facts", state="OPEN",
                         open_blockers=[], pulls=[pull], labels=[])
        return Card(item_id=f"I_{index}", title=f"Card {index}", body="", status=STATUS_REVIEW,
                    done_when="x", issue=issue)
    def conflict_board(*cards: Card) -> Board:
        return Board(schema=board_team.schema, cards=list(cards))
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def queue(board_now: Board) -> List[str]:
            return queue_conflict_fix(connection=connection, entry=entry_team, board=board_now)
        def pending() -> List[PendingMessage]:
            return list_pending_messages(connection=connection, project="Animal Facts")

        # Nothing conflicts, or GitHub hasn't worked it out yet: nothing is queued
        assert queue(conflict_board(review_card(1, MERGEABLE_CLEAN))) == []
        assert queue(conflict_board(review_card(1, MERGEABLE_UNKNOWN),
                                    review_card(2, MERGEABLE_CONFLICTING))) == []
        assert pending() == []

        # Three conflict: only the top one is queued, and the manager hears which wait
        cards = [review_card(1, MERGEABLE_CONFLICTING), review_card(2, MERGEABLE_CONFLICTING),
                 review_card(3, MERGEABLE_CONFLICTING)]
        lines = queue(conflict_board(*cards))
        assert lines == ["Animal Facts: PR #31 conflicts with main, CodeMonkey queued "
                         "(#32, #33 waiting)"], lines
        messages = pending()
        assert [message.card_item_id for message in messages] == ["I_1"]
        assert messages[0].text.startswith("Your PR #31 conflicts with main: merge main in")
        alerts = [row for row in list_unsent_alerts(connection=connection)
                  if row["kind"] == KIND_CONFLICT]
        assert len(alerts) == 1 and "Zookeeper" in alerts[0]["text"]
        assert "waiting their turn: #32, #33" in alerts[0]["text"]

        # Already queued: nothing more, while unread and after its worker has taken it
        assert queue(conflict_board(*cards)) == [] and len(pending()) == 1
        mark_messages_consumed(connection=connection,
                                     message_ids=[message.message_id for message in pending()])
        assert queue(conflict_board(*cards)) == [] and pending() == []

        # The board reordered mid-fix: still nobody else, since #31 still conflicts
        assert queue(conflict_board(cards[1], cards[0], cards[2])) == []

        # Its fix is pushed (a new head) and GitHub is still checking: wait
        assert queue(conflict_board(review_card(1, MERGEABLE_UNKNOWN, head="b"),
                                    cards[1], cards[2])) == []

        # #31 is fixed (or merged and gone): the next one is queued
        lines = queue(conflict_board(review_card(1, MERGEABLE_CLEAN, head="b"),
                                     cards[1], cards[2]))
        assert lines == ["Animal Facts: PR #32 conflicts with main, CodeMonkey queued "
                         "(#33 waiting)"], lines
        assert [message.card_item_id for message in pending()] == ["I_2"]
        mark_messages_consumed(connection=connection,
                                     message_ids=[message.message_id for message in pending()])
        assert queue(conflict_board(cards[1], cards[2])) == []

        # A fixed branch that conflicts again (main moved on) is queued again
        lines = queue(conflict_board(review_card(2, MERGEABLE_CONFLICTING, head="b"), cards[2]))
        assert lines[0].startswith("Animal Facts: PR #32 conflicts"), lines

        # Cards outside Review, and the manager's own cards, are left alone
        connection.execute("UPDATE messages SET consumed_at = 'x'")
        connection.commit()
        stray = replace(review_card(4, MERGEABLE_CONFLICTING), status=STATUS_IN_PROGRESS)
        planning = replace(review_card(5, MERGEABLE_CONFLICTING), worker="Zookeeper")
        assert queue(conflict_board(stray, planning)) == []
        connection.close()

    # combine_reviews: one change request makes the card's review "changes"; every open pull
    # request approved makes it "approved"; anything still waiting is None
    assert combine_reviews(decisions=["approved", "approved"]) == "approved"
    assert combine_reviews(decisions=["approved", None]) is None
    assert combine_reviews(decisions=["changes", "approved"]) == "changes"
    assert combine_reviews(decisions=[]) is None

    # check_reviews moves a card with its review: approved -> Merge; a change request the worker
    # hasn't seen -> In Progress, once; an approval that is gone -> Review; a card in Merge stays
    # there while approved. GitHub is stubbed; the database is temporary
    import tempfile
    from pathlib import Path as PathReview
    from simplesoftwarefactory.utils.github_api import GithubSettings as SettingsReview
    from simplesoftwarefactory.forge.engines.github.pulls import PullStatus
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE as AGENT_REVIEW
    from simplesoftwarefactory.projects import Member as MemberReview, Project as ProjectReview
    from simplesoftwarefactory.registry import ProjectEntry as EntryReview
    review_entry = EntryReview(
        project=ProjectReview(name="P", folder=PathReview("/tmp/x"), board_number=1,
                              owner="Ada"), active=True,
        daily_cap=10, manager=MemberReview(name="Mgr", agent=AGENT_REVIEW),
        workers=[MemberReview(name="Wk", agent=AGENT_REVIEW)])

    # A board with one card in the given status, whose one pull request is open, with the labels
    # the test sets
    owner_label: dict = {"labels": []}
    def review_board(status: str) -> Board:
        issue = IssueRef(node_id="N", number=5, repo="grace/chess", state="OPEN", pulls=[
            PullRef(number=9, state="OPEN", url="u9", repo="grace/chess", head_oid="h9")],
            labels=list(owner_label["labels"]))
        card_review = Card(item_id="I_5", title="Review me", body="", status=status,
                           done_when="x", issue=issue)
        schema = BoardSchema(project_id="P", title="T", status_field_id="F", status_option_ids={})
        return Board(schema=schema, cards=[card_review])

    moved: List[tuple[str, str]] = []
    reply = {"status": PullStatus(feedback=[], decision=None)}
    real_fetch = globals()["fetch_pull_status"]
    real_move = globals()["move_card_and_post"]
    real_conflicts = globals()["queue_conflict_fix"]
    real_links = globals()["link_board_cards"]
    globals()["fetch_pull_status"] = lambda settings, repo, number, ignore_login: reply["status"]
    globals()["move_card_and_post"] = lambda settings, connection, project_name, board, card, \
        status, **kwargs: moved.append((card.status, status))
    globals()["queue_conflict_fix"] = lambda connection, entry, board: []
    globals()["link_board_cards"] = lambda settings, connection, project_name, board, owner: []
    try:
        with tempfile.TemporaryDirectory() as folder:
            connection = open_state(db_path=PathReview(folder) / "state.db")
            settings_review = SettingsReview(github_token="t", board_owner="o")

            # Runs check_reviews on a card in the given status, with the given review
            def run(status_now: str, review: PullStatus) -> List[tuple[str, str]]:
                reply["status"] = review
                moved.clear()
                check_reviews(settings=settings_review, connection=connection, entry=review_entry,
                              board=review_board(status_now), bot_login="bot")
                return list(moved)

            approved = PullStatus(feedback=[], decision="approved")
            waiting = PullStatus(feedback=[], decision=None)
            assert run(STATUS_REVIEW, approved) == [(STATUS_REVIEW, STATUS_MERGE)]
            queued = [message.text for message in
                      list_pending_messages(connection=connection, project="P")]
            assert any("is in Merge" in text for text in queued)
            changes = PullStatus(feedback=[], decision="changes", changes_ref="R9")
            assert run(STATUS_REVIEW, changes) == [(STATUS_REVIEW, STATUS_IN_PROGRESS)]
            assert run(STATUS_REVIEW, changes) == []  # handed over once: no second move
            # A card the manager merges (no owner-review label) was never approved by the owner, so
            # no approval going does not send it to Review; an owner-review card does go back
            assert run(STATUS_MERGE, waiting) == []
            owner_label["labels"] = ["owner-review"]
            assert run(STATUS_MERGE, waiting) == [(STATUS_MERGE, STATUS_REVIEW)]
            owner_label["labels"] = []
            assert run(STATUS_MERGE, approved) == []  # still approved: stays in Merge
            assert run(STATUS_REVIEW, waiting) == []  # nothing decided: the owner's turn, stays
            assert run(STATUS_MERGE, PullStatus(feedback=[], decision="changes",
                                                changes_ref="R10")) == [
                (STATUS_MERGE, STATUS_IN_PROGRESS)]
            assert run(STATUS_IN_PROGRESS, approved) == []  # the worker is still on it
            connection.close()
    finally:
        globals()["fetch_pull_status"] = real_fetch
        globals()["move_card_and_post"] = real_move
        globals()["queue_conflict_fix"] = real_conflicts
        globals()["link_board_cards"] = real_links

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
