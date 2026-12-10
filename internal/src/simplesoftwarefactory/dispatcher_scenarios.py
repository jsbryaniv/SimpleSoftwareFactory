# Documentation
"""
Dispatcher Scenarios

Pins down what one worker run does today, from picking a card to moving it, so the refactor can be
checked against it. Each scenario runs `work_project` or `check_reviews` on a one-card board with GitHub, git and the
agent replaced by stand-ins, then records what the run did: its log line, the card's moves, the
posts it stored, and what it asked of GitHub.

This file is scaffolding for the refactor (docs/plans/refactor.md, milestone 0). Once the dispatch
cycle runs on in-memory engines, these scenarios move onto them and this file goes away.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, Iterator, List

# Regular imports
import os
import tempfile
from pathlib import Path
from datetime import UTC, datetime
from contextlib import contextmanager
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory import dispatcher
from simplesoftwarefactory.state.follow_ups import add_follow_ups
from simplesoftwarefactory.state.holds import set_pause
from simplesoftwarefactory.state.messages import add_message, list_pending_messages
from simplesoftwarefactory.state.runs import OUTCOME_CONTEXT_FULL, OUTCOME_FAILED, OUTCOME_LIMITED, OUTCOME_TIMED_OUT
from simplesoftwarefactory.state.runs import RunFinish, finish_run, start_run
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.board.engines.github_projects.api import Board, BoardSchema, Card, IssueRef, PullRef
from simplesoftwarefactory.board.engines.github_projects.api import STATUS_BLOCKED, STATUS_IN_PROGRESS, STATUS_TODO
from simplesoftwarefactory.git_sync import PrepareResult, SyncResult
from simplesoftwarefactory.datatypes.pulls import Identity
from simplesoftwarefactory.launcher import RunReport
from simplesoftwarefactory.outcome import FollowUp, Outcome
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
from simplesoftwarefactory.forge.engines.github.pulls import Feedback, PullStatus
from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
from simplesoftwarefactory.utils.github_api import GithubSettings as Settings


# ------------------------------------
# --- Constants
# ------------------------------------

# The project every scenario runs
PROJECT_NAME = "Chess"
PROJECT_REPO = "grace/chess"

# The card every scenario works
CARD_ID     = "I_5"
CARD_TITLE  = "Add castling"
CARD_NUMBER = 5

# The moment every scenario runs at: a Tuesday, mid-morning in the dispatcher's time zone
NOW = datetime(2026, 12, 8, 17, 0, tzinfo=UTC)

# Git identity variables a run sets for its agent
IDENTITY_VARIABLES = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


# ------------------------------------
# --- Data structures
# ------------------------------------

# What a scenario sets up before the run
@dataclass
class Scenario:
    """
    One situation a worker run can meet.

    --- Attributes ---
    outcome
        The outcome the agent reports, or None for a run that ends without one.
    error
        The agent's error, for a run that fails.
    is_limited
        True if the agent hit its usage limit.
    is_timed_out
        True if the run was stopped by the time limit.
    is_context_full
        True if the run ran out of model context.
    labels
        Labels on the card's issue.
    status
        The card's status before the run.
    message
        Feedback from the owner waiting on the card, if any.
    pull_existing
        True if the card's branch already has an open pull request.
    push_error
        What the push fails with, if it fails.
    merge_error
        What the merge fails with, if it fails.
    is_changed
        True if the run left work that differs from the base branch.
    is_paused
        True if card work is paused for the project.
    n_runs_before
        Earlier runs of the card that ended the same way as this one, for the limits that count them.
    """

    outcome         : Outcome | None = None
    error           : str | None = None
    is_limited      : bool = False
    is_timed_out    : bool = False
    is_context_full : bool = False
    labels          : List[str] = field(default_factory=list)
    status          : str = STATUS_TODO
    message         : str | None = None
    pull_existing   : bool = False
    push_error      : str | None = None
    merge_error     : str | None = None
    is_changed      : bool = True
    is_paused       : bool = False
    n_runs_before   : int = 0


# What a scenario's run did
@dataclass
class Record:
    """
    What one worker run did.

    --- Attributes ---
    line
        The run's one-line summary for the logs.
    moves
        Each status the card was moved to, in order.
    posts
        The kind of each post the run stored, in order.
    manager_messages
        How many messages the run queued for the project's manager.
    worker_messages
        How many messages a review pass queued for the card's worker.
    manager_starts
        How many times the run started the manager.
    pulls_opened
        How many pull requests the run opened.
    pulls_merged
        How many pull requests the run merged.
    pull_comments
        How many comments the run left on pull requests.
    pushes
        How many times the run pushed the card's branch.
    is_agent_run
        True if the agent was started.
    """

    line             : str = ""
    moves            : List[str] = field(default_factory=list)
    posts            : List[str] = field(default_factory=list)
    manager_messages : int = 0
    worker_messages  : int = 0
    manager_starts   : int = 0
    pulls_opened     : int = 0
    pulls_merged     : int = 0
    pull_comments    : int = 0
    pushes           : int = 0
    is_agent_run     : bool = False


# ------------------------------------
# --- Helpers
# ------------------------------------

# Swap attributes of the dispatcher module for the length of a block
@contextmanager
def _replace_in_dispatcher(replacements: Dict[str, Any]) -> Iterator[None]:
    """Set each named attribute of the dispatcher module, and put the originals back after."""

    # Remember the originals and the git identity a run overwrites
    originals = {name: getattr(dispatcher, name) for name in replacements}
    identity  = {name: os.environ.get(name) for name in IDENTITY_VARIABLES}

    # Swap, run the block, and restore
    for name, value in replacements.items():
        setattr(dispatcher, name, value)
    try:
        yield
    finally:
        for name, value in originals.items():
            setattr(dispatcher, name, value)
        for name, value in identity.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# Build the one-card board a scenario runs on
def _build_board(scenario: Scenario) -> Board:
    """Return a board whose only card is the scenario's."""

    # Build the card and its issue
    issue = IssueRef(node_id="N_5", number=CARD_NUMBER, repo=PROJECT_REPO, state="OPEN", pulls=[],
                     labels=list(scenario.labels))
    card  = Card(item_id=CARD_ID, title=CARD_TITLE, body="", status=scenario.status, done_when="It castles.",
                 issue=issue)

    # Build the board around it
    schema = BoardSchema(project_id="P", title="Board", status_field_id="F", status_option_ids={})
    board  = Board(schema=schema, cards=[card])

    # Return output
    return board


# Name the run log outcome a scenario's run ends with
def _get_outcome_name(scenario: Scenario) -> str:
    """Return the outcome the run log records for the scenario's run."""

    # Stopped runs first, then the agent's own outcome, then a failure
    if scenario.is_limited:
        outcome_name = OUTCOME_LIMITED
    elif scenario.is_timed_out:
        outcome_name = OUTCOME_TIMED_OUT
    elif scenario.is_context_full:
        outcome_name = OUTCOME_CONTEXT_FULL
    elif scenario.outcome is not None:
        outcome_name = scenario.outcome.outcome
    else:
        outcome_name = OUTCOME_FAILED

    # Return output
    return outcome_name


# ------------------------------------
# --- Functions
# ------------------------------------

# Run one worker on a scenario and record what it did
def run_scenario(scenario: Scenario) -> Record:
    """
    Run `work_project` once on the scenario, with GitHub, git and the agent replaced by stand-ins.

    --- Arguments ---
    scenario
        The situation to run.
    --- Returns ---
        What the run did.
    """

    # Set up the project, its team and the dispatcher's settings
    record   = Record()
    settings = Settings(github_token="t", board_owner="grace")
    worker   = Member(name="Wk", agent=AGENT_CLAUDE_CODE)
    project  = Project(name=PROJECT_NAME, folder=Path("/tmp/chess"), board_number=1, owner="Grace")
    entry    = ProjectEntry(project=project, active=True, daily_cap=10,
                            manager=Member(name="Mgr", agent=AGENT_CLAUDE_CODE), workers=[worker])
    timing   = DispatcherSettings(timezone="America/Hermosillo", start_hour=8, end_hour=18,
                                  run_time_limit_minutes=60, stall_hours=4, max_concurrent_runs=2)
    board    = _build_board(scenario=scenario)
    pull     = PullRef(number=9, state="OPEN", url="https://example.test/pull/9", repo=PROJECT_REPO)

    with tempfile.TemporaryDirectory() as folder_text:
        folder     = Path(folder_text)
        connection = open_state(db_path=folder / "state.db")

        # Lay down what happened before the run
        outcome_name = _get_outcome_name(scenario=scenario)
        for _ in range(scenario.n_runs_before):
            run_id = start_run(connection=connection, project=PROJECT_NAME, agent=worker.agent,
                                     card_item_id=CARD_ID, card_title=CARD_TITLE, worker=worker.name)
            finish_run(connection=connection, run_id=run_id, finish=RunFinish(
                session_ref=None, outcome=outcome_name, summary=None, question=None, error=None,
                input_tokens=None, output_tokens=None, cost_usd=None))
        if scenario.message is not None:
            add_message(connection=connection, project=PROJECT_NAME, text=scenario.message,
                              card_item_id=CARD_ID)
        if scenario.is_paused:
            set_pause(connection=connection, scope=PROJECT_NAME)

        # Stand in for the agent: log the run as the launcher would and report the scenario's result
        def run_card(**options: Any) -> RunReport:
            record.is_agent_run = True
            run_id = start_run(connection=connection, project=PROJECT_NAME, agent=worker.agent,
                                     card_item_id=CARD_ID, card_title=CARD_TITLE, worker=worker.name)
            finish_run(connection=connection, run_id=run_id, finish=RunFinish(
                session_ref="s-1", outcome=outcome_name, question=None, error=scenario.error,
                summary=scenario.outcome.summary if scenario.outcome is not None else None,
                input_tokens=None, output_tokens=None, cost_usd=None))
            if scenario.outcome is not None and len(scenario.outcome.follow_ups) > 0:
                add_follow_ups(connection=connection, run_id=run_id, project=PROJECT_NAME,
                                     follow_ups=scenario.outcome.follow_ups)
            return RunReport(run_id=run_id, outcome=scenario.outcome, error=scenario.error, session_ref="s-1",
                             resumed=False, limited=scenario.is_limited, timed_out=scenario.is_timed_out,
                             context_full=scenario.is_context_full)

        # Stand in for git: every push succeeds unless the scenario says otherwise
        def sync_branch(**options: Any) -> SyncResult:
            record.pushes += 1
            if scenario.push_error is not None:
                return SyncResult(commit=None, pushed=False, ahead=1, error=scenario.push_error)
            return SyncResult(commit="abc1234", pushed=True, ahead=1 if scenario.is_changed else 0, error=None)

        # Stand in for GitHub: record each request
        def open_pull_request(**options: Any) -> PullRef:
            record.pulls_opened += 1
            return pull

        def merge_pull(**options: Any) -> str | None:
            if scenario.merge_error is None:
                record.pulls_merged += 1
            return scenario.merge_error

        def comment_on_pull(**options: Any) -> None:
            record.pull_comments += 1

        def move_card(settings: Settings, board: Board, card: Card, status: str) -> None:
            record.moves.append(status)

        def start_manager_process(project_name: str) -> None:
            record.manager_starts += 1

        # Run the worker
        replacements = {
            "LOCK_DIR"              : folder / "locks",
            "WORKERS_DIR"           : folder / "workers",
            "get_github_repo"       : lambda folder: PROJECT_REPO,
            "load_board"            : lambda settings, board_number, repo=None: board,
            "fetch_commit_author"   : lambda settings: Identity(name="bot", email="bot@example.test"),
            "ensure_clone"          : lambda folder, source, login=None: None,
            "prepare_branch"        : lambda **options: PrepareResult(base="main", error=None, conflict=False),
            "prepare_other_repos"   : lambda **options: ([], None),
            "has_diff"              : lambda folder, base: scenario.is_changed,
            "find_branch_pull"      : lambda settings, repo, branch: pull if scenario.pull_existing else None,
            "link_card_pulls"       : lambda **options: None,
            "run_card"              : run_card,
            "sync_branch"           : sync_branch,
            "open_pull_request"     : open_pull_request,
            "merge_pull"            : merge_pull,
            "comment_on_pull"       : comment_on_pull,
            "move_card"             : move_card,
            "start_manager_process" : start_manager_process,
        }
        with _replace_in_dispatcher(replacements=replacements):
            record.line = dispatcher.work_project(settings=settings, connection=connection, entry=entry,
                                                  member=worker, dispatcher=timing, now=NOW)

        # Collect what the run stored
        posts = connection.execute("SELECT kind FROM alerts ORDER BY id").fetchall()
        record.posts = [post["kind"] for post in posts]
        messages = list_pending_messages(connection=connection, project=PROJECT_NAME)
        record.manager_messages = len([message for message in messages if message.card_item_id is None])
        connection.close()

    # Return output
    return record


# Run one review pass on a card with one pull request and record what it did
def run_review(status: str, pull_state: str, *, feedback: List[str] | None = None) -> Record:
    """
    Run `check_reviews` once on a one-card board whose card has one pull request.

    --- Arguments ---
    status
        The card's status before the pass.
    pull_state
        The pull request's state: "OPEN", "MERGED" or "CLOSED".
    feedback
        Comments the owner left on the pull request.
    --- Returns ---
        What the pass did; `line` joins its log lines.
    """

    # Set up the project and a board whose card has the pull request
    record   = Record()
    settings = Settings(github_token="t", board_owner="grace")
    project  = Project(name=PROJECT_NAME, folder=Path("/tmp/chess"), board_number=1, owner="Grace")
    entry    = ProjectEntry(project=project, active=True, daily_cap=10,
                            manager=Member(name="Mgr", agent=AGENT_CLAUDE_CODE),
                            workers=[Member(name="Wk", agent=AGENT_CLAUDE_CODE)])
    board    = _build_board(scenario=Scenario(status=status))
    card     = board.cards[0]
    assert card.issue is not None
    card.issue.pulls.append(PullRef(number=9, state=pull_state, url="https://example.test/pull/9",
                                    repo=PROJECT_REPO, head_oid="h9"))
    items    = [Feedback(ref=f"comment-{index}", author="grace", text=text)
                for index, text in enumerate(feedback or [])]

    # Stand in for GitHub: record each request
    def move_card(settings: Settings, board: Board, card: Card, status: str) -> None:
        record.moves.append(status)

    def start_manager_process(project_name: str) -> None:
        record.manager_starts += 1

    with tempfile.TemporaryDirectory() as folder_text:
        connection = open_state(db_path=Path(folder_text) / "state.db")

        # Run the pass
        replacements = {
            "link_board_cards"      : lambda **options: [],
            "queue_conflict_fix"    : lambda **options: [],
            "fetch_pull_status"     : lambda **options: PullStatus(feedback=items, decision=None),
            "move_card"             : move_card,
            "start_manager_process" : start_manager_process,
        }
        with _replace_in_dispatcher(replacements=replacements):
            lines = dispatcher.check_reviews(settings=settings, connection=connection, entry=entry, board=board,
                                             bot_login="bot")
        record.line = "\n".join(lines)

        # Collect what the pass stored
        posts = connection.execute("SELECT kind FROM alerts ORDER BY id").fetchall()
        record.posts = [post["kind"] for post in posts]
        messages = list_pending_messages(connection=connection, project=PROJECT_NAME)
        record.manager_messages = len([message for message in messages if message.card_item_id is None])
        record.worker_messages  = len([message for message in messages if message.card_item_id is not None])
        connection.close()

    # Return output
    return record


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Build an outcome the agent reports
    def report(name: str, **fields: Any) -> Outcome:
        return Outcome(outcome=name, summary="What the run did.", question=fields.pop("question", None),
                       follow_ups=fields.pop("follow_ups", []), **fields)

    # Run a scenario and check the card's moves, the posts stored and the log line
    def check(scenario: Scenario, moves: List[str], posts: List[str], line: str) -> Record:
        record = run_scenario(scenario=scenario)
        assert record.moves == moves, (record.moves, moves)
        assert record.posts == posts, (record.posts, posts)
        assert line in record.line, record.line
        return record

    # Finished work opens a pull request and waits in Merge, with a note queued for the manager
    record = check(Scenario(outcome=report("done")),
                   moves=["In Progress", "Merge"], posts=["moved", "moved"], line="-> done, card Merge")
    assert (record.pulls_opened, record.pulls_merged, record.manager_messages) == (1, 0, 1)

    # An auto-merge card is merged at once and goes straight to Done
    record = check(Scenario(outcome=report("done"), labels=["auto-merge"]),
                   moves=["In Progress", "Done"], posts=["moved", "moved"], line="merged pull request #9")
    assert (record.pulls_opened, record.pulls_merged, record.manager_messages) == (1, 1, 0)

    # The owner's review: the card's label, the worker's request, or a merge that failed
    for scenario in [
        Scenario(outcome=report("done"), labels=["owner-review"]),
        Scenario(outcome=report("done", review=True), labels=["auto-merge"]),
        Scenario(outcome=report("done"), labels=["auto-merge"], merge_error="not mergeable"),
    ]:
        record = check(scenario, moves=["In Progress", "Review"], posts=["moved", "moved", "review"],
                       line="-> done, card Review")
        assert (record.pulls_opened, record.pulls_merged, record.manager_messages) == (1, 0, 0)

    # Finished with nothing to review goes straight to Done, with no pull request
    record = check(Scenario(outcome=report("done"), is_changed=False),
                   moves=["In Progress", "Done"], posts=["moved", "moved"], line="-> done, card Done")
    assert record.pulls_opened == 0

    # A push that fails blocks finished work and wakes the manager
    record = check(Scenario(outcome=report("done"), push_error="rejected"),
                   moves=["In Progress", "Blocked"], posts=["moved", "sync_failed", "moved"], line="push FAILED")
    assert (record.pulls_opened, record.manager_messages, record.manager_starts) == (0, 1, 1)

    # A later run on a card with a pull request comments on it and opens no second one
    for scenario in [
        Scenario(outcome=report("done"), status=STATUS_IN_PROGRESS, pull_existing=True),
        Scenario(outcome=report("done"), status=STATUS_IN_PROGRESS, pull_existing=True, message="Rename it."),
    ]:
        record = check(scenario, moves=["Merge"], posts=["moved"], line="-> done, card Merge")
        assert (record.pulls_opened, record.pull_comments) == (0, 1)

    # Follow-ups are noted for the manager
    follow_ups = [FollowUp(title="Add en passant", why="Not covered.")]
    check(Scenario(outcome=report("done", follow_ups=follow_ups)),
          moves=["In Progress", "Merge"], posts=["moved", "moved"], line="suggested 1 follow-up(s)")

    # Progress keeps the card In Progress; its work is still pushed
    record = check(Scenario(outcome=report("progress")),
                   moves=["In Progress"], posts=["moved"], line="-> progress, card In Progress")
    assert (record.pushes, record.pulls_opened) == (1, 0)

    # Blocked and failed runs block the card and wake the manager; their work is still pushed
    for scenario, post in [(Scenario(outcome=report("blocked")), "blocked"), (Scenario(error="crashed"), "failed")]:
        record = check(scenario, moves=["In Progress", "Blocked"], posts=["moved", "moved", post], line="woke Mgr")
        assert (record.pushes, record.manager_messages, record.manager_starts) == (1, 1, 1)

    # A question goes to the manager and the card stays In Progress
    record = check(Scenario(outcome=report("needs_owner", question="Chess960 too?")),
                   moves=["In Progress"], posts=["moved", "question"], line="asked Mgr a question")
    assert (record.manager_messages, record.manager_starts) == (1, 0)

    # A usage limit is a wait: the card stays, the work is pushed, the owner hears once
    record = check(Scenario(error="You have hit your usage limit", is_limited=True),
                   moves=["In Progress"], posts=["moved", "usage_limit"], line="usage limit reached")
    assert (record.pushes, record.manager_messages) == (1, 0)

    # A run stopped by the time limit resumes next time; the third in a row blocks the card
    check(Scenario(error="timed out", is_timed_out=True),
          moves=["In Progress"], posts=["moved", "stopped"], line="stopped by the time limit, resumes next")
    record = check(Scenario(error="timed out", is_timed_out=True, status=STATUS_IN_PROGRESS, n_runs_before=2),
                   moves=["Blocked"], posts=["moved", "blocked"], line="timed out 3 times, Blocked")
    assert (record.pushes, record.manager_starts) == (1, 1)

    # A run out of context is retried fresh once; the second in a row blocks the card
    check(Scenario(error="context", is_context_full=True),
          moves=["In Progress"], posts=["moved", "stopped"], line="ran out of context, retried fresh next")
    record = check(Scenario(error="context", is_context_full=True, status=STATUS_IN_PROGRESS, n_runs_before=1),
                   moves=["Blocked"], posts=["moved", "blocked"], line="ran out of context twice, Blocked")
    assert (record.pushes, record.manager_starts) == (1, 1)

    # Paused work and an empty queue start no agent
    for scenario, line in [
        (Scenario(outcome=report("done"), is_paused=True), "skipped, card work is paused"),
        (Scenario(outcome=report("done"), status=STATUS_BLOCKED), "skipped, nothing In Progress"),
    ]:
        record = check(scenario, moves=[], posts=[], line=line)
        assert not record.is_agent_run

    # A merged pull request finishes its card, whatever column it waited in
    for status in ["Review", "Merge", "In Progress"]:
        record = run_review(status=status, pull_state="MERGED")
        assert (record.moves, record.posts) == (["Done"], ["moved"]), record
        assert "merged -> Done" in record.line

    # A pull request closed unmerged blocks a waiting card, tells the owner and wakes the manager
    for status in ["Review", "Merge"]:
        record = run_review(status=status, pull_state="CLOSED")
        assert (record.moves, record.posts) == (["Blocked"], ["moved", "pull_closed"]), record
        assert (record.manager_messages, record.manager_starts) == (1, 1)
    record = run_review(status="In Progress", pull_state="CLOSED")
    assert (record.moves, record.posts) == ([], [])

    # The owner's comments on an open pull request are queued for the worker; the card stays
    record = run_review(status="Review", pull_state="OPEN", feedback=["Rename it.", "Add a test."])
    assert (record.moves, record.worker_messages) == ([], 2)
    assert "2 new comment(s)" in record.line

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
