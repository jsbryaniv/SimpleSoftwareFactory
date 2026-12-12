# Documentation
"""
Dispatch Notices

What the dispatcher tells people. Every notice is stored as a post in the state store; the chat bridge sends it. Here
are the notices tied to cards: a card's move on the board, a stalled card, a card due soon, each project's morning
summary, the ping a run's outcome calls for, and the message that wakes a project's manager when a card fails or is
Blocked.

A ping is a headline, one line on what the owner does, and a link. The full summary of a run lives on its pull
request, or in the run log; it is never in a ping.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.roles.worker import RunReport
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.datatypes.cards import Board, Card, PullRef

# Regular imports
from datetime import datetime, timedelta, UTC

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.board.core import move_card
from simplesoftwarefactory.board.rules import is_auto_merge
from simplesoftwarefactory.state.alerts import add_alert, has_alert_since
from simplesoftwarefactory.state.messages import add_message, count_messages_since
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, get_last_run_for_card, list_runs_between
from simplesoftwarefactory.outcome import OUTCOME_BLOCKED, OUTCOME_DONE, OUTCOME_NEEDS_OWNER, cut_headline
from simplesoftwarefactory.posts import KIND_BLOCKED, KIND_DUE, KIND_FAILED, KIND_MOVED, KIND_NEEDS_OWNER
from simplesoftwarefactory.posts import KIND_REVIEW, KIND_STALLED, KIND_SUMMARY, build_morning_summary
from simplesoftwarefactory.schedule import format_time
from simplesoftwarefactory.dispatch.decide import find_due_soon, find_stalls, get_card_member, get_start_of_day
from simplesoftwarefactory.dispatch.decide import is_manager_card


# ------------------------------------
# --- Constants
# ------------------------------------

# The manager is woken about one card's problems at most this often in WAKE_WINDOW; after that the owner is pinged
# instead, so a card that keeps failing cannot loop the manager
MAX_MANAGER_WAKES = 3
WAKE_WINDOW       = timedelta(hours=24)

# How much of an error or summary the manager's message carries
WAKE_DETAIL_CHARS = 800

# What to say about a due-soon card that is not In Progress, by its status
DUE_HINTS = {
    Status.TODO    : "Move it to the top of To Do so its worker takes it next.",
    Status.REVIEW  : "It's waiting for your review.",
    Status.MERGE   : "It's approved and waiting for the manager to merge it.",
    Status.BLOCKED : "It's Blocked; the card says why.",
    Status.BACKLOG : "It's in Backlog, so nothing will pick it up.",
}


# ------------------------------------
# --- Card moves
# ------------------------------------

# Move a card on the board and post the move
def move_card_and_post(
        connection: sqlite3.Connection,
        project_name: str,
        board: Board,
        card: Card,
        *,
        status: Status,
        pull: PullRef | None = None,
        speaker: str | None = None,
    ) -> None:
    """
    Move a card to a status and store a post saying so. Writes to the board and the state store.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The project the card is in.
    board
        The board the card is on.
    card
        The card, with the status it is leaving.
    status
        The status it moves to.
    pull
        A pull request to link in the post.
    speaker
        The team member the post is made as. None posts as the role its kind implies.
    """

    # Move the card
    move_card(board, card, status=status)

    # Post the move, with its pull request if there is one
    text = f"{card.title}: {card.status} → {status}"
    if pull is not None:
        text += f" · [PR #{pull.number}]({pull.url})"
    add_alert(
        connection=connection,
        project=project_name,
        kind=KIND_MOVED,
        text=text,
        card_item_id=card.card_id,
        speaker=speaker,
    )


# ------------------------------------
# --- Daily checks
# ------------------------------------

# Raise stall alerts for one project
def check_stalls(
        connection: sqlite3.Connection,
        entry: ProjectEntry,
        board: Board,
        dispatcher: DispatcherSettings,
        now: datetime,
    ) -> List[str]:
    """
    Alert once a day for each of a project's In Progress cards that has had no run for the stall threshold. Writes to
    the state store.

    --- Arguments ---
    connection
        Open state database.
    entry
        The project.
    board
        The project's board.
    dispatcher
        Stall threshold and time zone.
    now
        Time zone aware current time.
    --- Returns ---
        Titles of the cards newly reported.
    """

    # Read when each card last ran
    project_name = entry.project.name
    last_run_times: Dict[str, datetime | None] = {}
    for card in board.cards:
        run_last = get_last_run_for_card(connection=connection, project=project_name, card_item_id=card.card_id)
        if run_last is not None:
            last_run_times[card.card_id] = datetime.fromisoformat(run_last.started_at)

    # Alert for each stall not yet reported today
    reported = []
    start_of_day = get_start_of_day(now=now, dispatcher=dispatcher)
    for card in find_stalls(board, last_run_times, now, dispatcher.stall_hours):
        is_reported = has_alert_since(
            connection=connection,
            project=project_name,
            kind=KIND_STALLED,
            card_item_id=card.card_id,
            since=start_of_day,
        )
        if is_reported:
            continue
        add_alert(
            connection=connection,
            project=project_name,
            kind=KIND_STALLED,
            text=f"{card.title!r} is In Progress but has had no run for over {dispatcher.stall_hours} hours.",
            card_item_id=card.card_id,
        )
        reported.append(card.title)

    # Return output
    return reported


# Alert for cards due soon that nobody is working
def check_due_soon(
        connection: sqlite3.Connection,
        entry: ProjectEntry,
        board: Board,
        dispatcher: DispatcherSettings,
        now: datetime,
    ) -> List[str]:
    """
    Alert once a day for each of a project's cards that is due soon, or overdue, and is not In Progress, with what to
    do about it. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    entry
        The project.
    board
        The project's board.
    dispatcher
        Due window and time zone.
    now
        Time zone aware current time.
    --- Returns ---
        Titles of the cards newly reported, soonest first.
    """

    # Alert for each due-soon card not yet reported today
    project_name = entry.project.name
    reported = []
    start_of_day = get_start_of_day(now=now, dispatcher=dispatcher)
    for card, due in find_due_soon(board, now, dispatcher):
        is_reported = has_alert_since(
            connection=connection,
            project=project_name,
            kind=KIND_DUE,
            card_item_id=card.card_id,
            since=start_of_day,
        )
        if is_reported:
            continue

        # Say when it is due, where it stands, and what would move it
        number = f" (#{card.number})" if card.number is not None else ""
        when = "was due" if due <= now else "is due"
        due_text = format_time(moment=due, timezone=dispatcher.timezone)
        hint = DUE_HINTS.get(card.status, "") if card.status is not None else ""
        standing = card.status or "not on the board"
        add_alert(
            connection=connection,
            project=project_name,
            kind=KIND_DUE,
            text=f"{card.title!r}{number} {when} {due_text} but is {standing}. {hint}".strip(),
            card_item_id=card.card_id,
        )
        reported.append(card.title)

    # Return output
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
    Store today's summary for a project unless one was already stored. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    entry
        The project.
    board
        The project's board.
    dispatcher
        Time zone.
    now
        Time zone aware current time.
    --- Returns ---
        Whether a summary was stored.
    """

    # Only once a day
    project_name = entry.project.name
    start_of_day = get_start_of_day(now=now, dispatcher=dispatcher)
    is_posted = has_alert_since(
        connection=connection,
        project=project_name,
        kind=KIND_SUMMARY,
        card_item_id=None,
        since=start_of_day,
    )
    if is_posted:
        return False

    # Build it from the board and yesterday's card runs
    runs_yesterday = list_runs_between(
        connection=connection,
        project=project_name,
        start=start_of_day - timedelta(days=1),
        end=start_of_day,
    )
    runs_yesterday = [run for run in runs_yesterday if run.card_item_id != MANAGER_RUN_CARD]
    summary = build_morning_summary(
        project_name=project_name,
        board=board,
        runs_yesterday=runs_yesterday,
        day_label=f"{start_of_day:%A, %B} {start_of_day.day}",
    )
    add_alert(connection=connection, project=project_name, kind=KIND_SUMMARY, text=summary)

    # Return output
    return True


# ------------------------------------
# --- Run outcomes
# ------------------------------------

# Name a card as a link to its page, when it has one
def get_card_link(card: Card) -> str:
    """Return the card's title, linked to its page when the board gives it one."""
    link = f"[{card.title}]({card.url})" if card.url is not None else card.title
    return link


# Build the reply posted back to the owner after a run that answered a message
def format_reply(report: RunReport, pull: PullRef | None) -> str:
    """Return the agent's reply to the owner: its summary, question and pull request, or the error."""

    # A failed run has only its error to give
    if report.outcome is None:
        return f"Sorry, that run failed: {report.error}"

    # Otherwise the summary, with the question and the pull request when there are any
    reply = report.outcome.summary
    if report.outcome.question is not None:
        reply += f"\n\n**Question:** {report.outcome.question}"
    if pull is not None:
        reply += f"\n\nPull request: {pull.url}"

    # Return output
    return reply


# Say what went wrong in a run, for the manager
def build_wake_details(report: RunReport, notes: List[str]) -> str:
    """Return the run's outcome, its error or summary, and what the platform noted went wrong, such as a failed push."""

    # Start with the run and how it ended
    parts = [f"Run #{report.run_id}."]
    if report.outcome is None:
        parts.append(f"Error: {report.error or 'unknown'}")
    else:
        parts.append(f"Outcome: {report.outcome.outcome}. Summary: {report.outcome.summary}")

    # Add the platform's own problems
    problems = [note for note in notes if "FAILED" in note or "could not" in note.lower()]
    if problems:
        parts.append("Platform: " + "; ".join(problems))
    details = " ".join(parts)

    # Return output
    return details


# Build the ping a run's outcome calls for
def build_outcome_ping(
        card: Card,
        report: RunReport,
        pull: PullRef | None,
        *,
        is_merged: bool = False,
        merge_error: str | None = None,
        cross_pulls: List[PullRef] | None = None,
        is_for_review: bool = True,
        review_url: str | None = None,
    ) -> Tuple[str, str] | None:
    """
    Decide the ping for a run on a card.

    Only a finished card that waits in Review for the owner is pinged; one that goes to its manager's Merge queue, or
    is merged, needs none. A merge the platform could not make is always pinged, since the card waits for the owner
    then. A failed run and a Blocked card are pinged with where to read more. A card with a review page is pinged
    with that page first, where the owner decides, and its pull requests after.

    --- Arguments ---
    card
        The card that was worked.
    report
        How the run went.
    pull
        The card's own pull request, or None.
    is_merged
        Whether the platform merged that pull request.
    merge_error
        Why the platform could not merge it, or None.
    cross_pulls
        The card's pull requests in other repos.
    is_for_review
        Whether the card now waits in Review for the owner.
    review_url
        The address of the card's review page, or None when it has none.
    --- Returns ---
        The post's kind and text, or None for no ping.
    """

    # A failed run: say so, and where the card is
    outcome = report.outcome
    if outcome is None:
        error = cut_headline(text=str(report.error or "unknown error"))
        action = "Fix the cause, then unblock it." + (f" {card.url}" if card.url is not None else "")
        return KIND_FAILED, f"**{get_card_link(card=card)}** failed and is Blocked: {error}\n{action}"

    # A blocked card: the headline, and where its full summary is
    if outcome.outcome == OUTCOME_BLOCKED:
        if pull is not None:
            where = f"[{card.title} · PR #{pull.number}]({pull.url})"
            action = f"Its full summary is on PR #{pull.number}."
        else:
            where = get_card_link(card=card)
            action = f"Its full summary is in run #{report.run_id} in the run log."
        return KIND_BLOCKED, f"**{where}** is Blocked: {outcome.headline}\n{action}"

    # Only finished work that waits for the owner is pinged from here on
    if outcome.outcome != OUTCOME_DONE:
        return None
    if not is_for_review and merge_error is None:
        return None

    # A review page: it leads, and says where the code is
    links = [f"**[{card.title} · {other.repo}#{other.number}]({other.url})**" for other in cross_pulls or []]
    has_own_pull = pull is not None and not is_merged
    if review_url is not None and (has_own_pull or len(links) > 0):
        action = "Approve or ask for changes on that page."
        if merge_error is not None:
            action = f"It could not merge automatically ({cut_headline(text=merge_error)}). {action}"
        if pull is not None and has_own_pull:
            action += f" The code is [PR #{pull.number}]({pull.url})."
        return KIND_REVIEW, "\n".join([f"**[{card.title} · Review]({review_url})** {outcome.headline}", action, *links])

    # Pull requests in other repos only: they are the links
    if not has_own_pull and len(links) > 0:
        return KIND_REVIEW, "\n".join([f"{links[0]} {outcome.headline}", *links[1:]])

    # The card's own pull request, with what the owner does about it
    ping = None
    if pull is not None and not is_merged:
        if merge_error is not None:
            action = f"It could not merge automatically ({cut_headline(text=merge_error)}); review PR #{pull.number}."
        elif is_auto_merge(card=card) and outcome.review:
            action = f"The agent asked for your review: PR #{pull.number}."
        else:
            action = f"Review PR #{pull.number}; the full summary is in its description."
        lines = [f"**[{card.title} · PR #{pull.number}]({pull.url})** {outcome.headline}", action, *links]
        ping = (KIND_REVIEW, "\n".join(lines))

    # Return output
    return ping


# ------------------------------------
# --- Waking the manager
# ------------------------------------

# Wake the project's manager about a failed run or a Blocked card
def wake_manager_for_card(
        connection: sqlite3.Connection,
        entry: ProjectEntry,
        card: Card,
        *,
        event_ref: str,
        what: str,
        details: str,
        start_manager: Callable[[str], None],
    ) -> str:
    """
    Queue a message for the project's manager about one failure or Blocked move of a card, and start the manager.

    One message is queued per event, and at most MAX_MANAGER_WAKES per card in WAKE_WINDOW: after that the owner is
    pinged instead, once per window. A card assigned to the manager itself never wakes it. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    entry
        The project.
    card
        The card that failed or was Blocked.
    event_ref
        What happened, uniquely for this card, such as "run-119" or "pull-14-closed".
    what
        What happened, in words, such as "failed" or "was stopped by the time limit 3 times".
    details
        The error, the blocker or the run's summary.
    start_manager
        Starts the manager of a project, by project name.
    --- Returns ---
        A note for the logs, or "" if nobody was woken or pinged.
    """

    # The manager's own cards do not wake it
    if is_manager_card(entry=entry, card=card):
        return ""
    project_name = entry.project.name
    manager = entry.manager.name

    # Count how often the manager was woken about this card in the window
    prefix = f"blocked:{card.card_id}:"
    since = datetime.now(UTC) - WAKE_WINDOW
    n_wakes = count_messages_since(connection=connection, project=project_name, ref_prefix=prefix, since=since)
    number = f"#{card.number} " if card.number is not None else ""

    # Too many: ping the owner instead, once
    if n_wakes >= MAX_MANAGER_WAKES:
        is_pinged = has_alert_since(
            connection=connection,
            project=project_name,
            kind=KIND_NEEDS_OWNER,
            card_item_id=card.card_id,
            since=since,
        )
        if is_pinged:
            return ""
        text = (
            f"Card {number}{card.title!r} {what}, its {n_wakes + 1}th problem in a day. {manager} has been woken "
            f"about it {n_wakes} times, so it is yours now. Latest: {details[:160]}"
        )
        add_alert(
            connection=connection,
            project=project_name,
            kind=KIND_NEEDS_OWNER,
            text=text,
            card_item_id=card.card_id,
        )
        return f"pinged {entry.project.owner}: {manager} already woken {n_wakes} times about {card.title!r}"

    # Tell the manager, once per event
    worker = get_card_member(entry=entry, card=card).name
    text = (
        f"Platform: card {number}{card.title!r} ({worker}) {what}, and is {card.status}.\n"
        f"{details.strip()[:WAKE_DETAIL_CHARS]}\n"
        f"Look at it: fix what you can and move it back for the worker (with tell-worker), re-plan or split it, or "
        f"escalate it."
    )
    message_id = add_message(connection=connection, project=project_name, text=text, source_ref=prefix + event_ref)
    if message_id is None:
        return ""

    # Start the manager now
    start_manager(project_name)
    note = f"woke {manager}"

    # Return output
    return note


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from dataclasses import replace
    from simplesoftwarefactory.roles.worker import RunReport
    from simplesoftwarefactory.outcome import Outcome
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.state.runs import start_run
    from simplesoftwarefactory.board.core import load_board
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, PullRef, PullState

    # Build a project, its team and a clock
    entry = ProjectEntry(
        project=Project(name="Chess Club", folder=Path("/tmp/hc"), board_number=9, owner="Ada"),
        active=True,
        daily_cap=10,
        manager=Member(name="Foreman", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Mason", agent=AGENT_QWEN_CODE), Member(name="Scout", agent=AGENT_QWEN_CODE)],
    )
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    now = datetime.now(UTC).replace(microsecond=0)

    # Build a memory board with one card per situation
    due_soon = format_time(moment=now + timedelta(hours=23), timezone=dispatcher.timezone)
    due_past = format_time(moment=now - timedelta(hours=1), timezone=dispatcher.timezone)
    store = MemoryBoard(cards=[
        Card(card_id="c1", title="Ship", status=Status.TODO, number=1, url="https://b/1", due=due_soon),
        Card(card_id="c2", title="Overdue", status=Status.BLOCKED, number=2, due=due_past),
        Card(card_id="c3", title="Working", status=Status.IN_PROGRESS, number=3, due=due_soon),
        Card(card_id="c4", title="Plan", status=Status.BLOCKED, number=4, worker="Foreman"),
    ])
    board = load_board(BoardSource(engine="memory", options={OPTION_STORE: store}))
    ship, overdue, working, plan = board.cards

    # Run the notices against a real state store
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def list_posts(kind: str) -> List[str]:
            return [row["text"] for row in list_unsent_alerts(connection=connection) if row["kind"] == kind]

        # A move changes the board and is posted under the worker's name, with its pull request
        pull = PullRef(number=30, state=PullState.OPEN, url="https://x/30")
        move_card_and_post(connection, "Chess Club", board, ship, status=Status.REVIEW, pull=pull, speaker="Mason")
        assert store.cards[0].status == Status.REVIEW
        assert list_posts(KIND_MOVED) == ["Ship: To Do → Review · [PR #30](https://x/30)"]
        move_card_and_post(connection, "Chess Club", board, store.cards[0], status=Status.TODO)

        # A due-soon card that is not In Progress is reported once a day, with what to do about it
        assert check_due_soon(connection, entry, board, dispatcher, now) == ["Overdue", "Ship"]
        assert check_due_soon(connection, entry, board, dispatcher, now) == []
        texts = list_posts(KIND_DUE)
        hint = "Move it to the top of To Do so its worker takes it next."
        assert f"'Ship' (#1) is due {due_soon} but is To Do. {hint}" in texts
        assert any(text.startswith("'Overdue' (#2) was due ") and "Blocked" in text for text in texts)

        # An In Progress card with a recent run is not stalled; with none for too long it is reported once a day
        start_run(connection=connection, project="Chess Club", agent="qwen_code", card_item_id="c3",
                  card_title="Working", worker="Mason")
        assert check_stalls(connection, entry, board, dispatcher, now) == []
        old = (now - timedelta(hours=7)).isoformat()
        connection.execute("UPDATE runs SET started_at = ? WHERE card_item_id = 'c3'", (old,))
        assert check_stalls(connection, entry, board, dispatcher, now) == ["Working"]
        assert check_stalls(connection, entry, board, dispatcher, now) == []
        assert "no run for over 6 hours" in list_posts(KIND_STALLED)[0]

        # The morning summary is stored once a day
        assert post_morning_summary(connection, entry, board, dispatcher, now)
        assert not post_morning_summary(connection, entry, board, dispatcher, now)
        assert list_posts(KIND_SUMMARY)[0].startswith("**Chess Club**")

        # A failed run or a Blocked card wakes the manager with what happened, once per event
        failed = RunReport(run_id=119, outcome=None, error="No valid outcome")
        details = build_wake_details(report=failed, notes=[])
        assert details == "Run #119. Error: No valid outcome"
        started: List[str] = []
        def wake(event_ref: str, card: Card = overdue) -> str:
            return wake_manager_for_card(
                connection,
                entry,
                card,
                event_ref=event_ref,
                what="failed",
                details=details,
                start_manager=started.append,
            )
        assert wake("run-119") == "woke Foreman" and started == ["Chess Club"]
        assert wake("run-119") == "" and len(started) == 1
        message = list_pending_messages(connection=connection, project="Chess Club")[0]
        assert message.text.startswith("Platform: card #2 'Overdue' (Mason) failed, and is Blocked.\nRun #119. Error:")
        assert "move it back for the worker" in message.text

        # At most MAX_MANAGER_WAKES a day per card; then the owner is pinged, once
        assert wake("run-121") == "woke Foreman" and wake("run-122") == "woke Foreman"
        assert wake("run-123").startswith("pinged Ada") and wake("run-124") == ""
        assert len(started) == MAX_MANAGER_WAKES
        pings = list_posts(KIND_NEEDS_OWNER)
        assert len(pings) == 1 and "it is yours now" in pings[0]

        # Another card has its own count; the manager's own card never wakes it
        assert wake("run-125", replace(working, status=Status.BLOCKED)) == "woke Foreman"
        assert wake("run-126", plan) == ""
        assert len(started) == MAX_MANAGER_WAKES + 1
        connection.close()

    # The platform's own problems are added to what the manager is told
    def make_report(run_id: int, outcome_name: str, summary: str, headline: str = "") -> RunReport:
        outcome = Outcome(outcome=outcome_name, summary=summary, question=None, follow_ups=[], headline=headline)
        return RunReport(run_id=run_id, outcome=outcome, error=None)
    blocked = make_report(120, OUTCOME_BLOCKED, "Needs the API key.")
    assert build_wake_details(report=blocked, notes=["push FAILED", "pushed x"]) == (
        "Run #120. Outcome: blocked. Summary: Needs the API key. Platform: push FAILED")

    # A reply carries the summary, the question and the pull request, or the error
    asking = make_report(5, OUTCOME_NEEDS_OWNER, "Two fonts fit.")
    assert asking.outcome is not None
    asking = replace(asking, outcome=replace(asking.outcome, question="Which font?"))
    assert format_reply(report=asking, pull=pull) == (
        "Two fonts fit.\n\n**Question:** Which font?\n\nPull request: https://x/30")
    assert format_reply(report=failed, pull=None) == "Sorry, that run failed: No valid outcome"

    # The Review ping is a headline, an action and a link; the full summary stays off it
    site = "ada-lovelace/site"
    cross = PullRef(number=8, state=PullState.OPEN, url="https://x/8", repo=site)
    long_summary = "Built the page. " + "Detail line. " * 40
    done = make_report(10, OUTCOME_DONE, long_summary, "Built the page.")
    ping = build_outcome_ping(ship, done, pull)
    assert ping is not None and ping[0] == KIND_REVIEW
    assert ping[1].count("\n") == 1 and "Built the page." in ping[1] and "Review PR #30" in ping[1]
    assert "Detail line" not in ping[1]

    # Pull requests in other repos are listed; alone, they are the ping's links
    ping = build_outcome_ping(ship, done, pull, cross_pulls=[cross])
    assert ping is not None and "PR #30" in ping[1] and f"{site}#8" in ping[1]
    ping = build_outcome_ping(ship, done, None, cross_pulls=[cross])
    assert ping is not None and ping[0] == KIND_REVIEW and f"{site}#8" in ping[1]

    # A card with a review page is pinged with the page first, then where the code is
    page = "https://pages.example/review/abc"
    ping = build_outcome_ping(ship, done, pull, cross_pulls=[cross], review_url=page)
    assert ping is not None and ping[0] == KIND_REVIEW and ping[1].startswith(f"**[{ship.title} · Review]({page})**")
    assert "Approve or ask for changes on that page. The code is [PR #30](" in ping[1] and f"{site}#8" in ping[1]
    ping = build_outcome_ping(ship, done, None, cross_pulls=[cross], review_url=page)
    assert ping is not None and page in ping[1] and "The code is" not in ping[1] and f"{site}#8" in ping[1]
    assert build_outcome_ping(ship, done, pull, is_for_review=False, review_url=page) is None

    # A card that goes to the manager's Merge queue is not pinged, unless its merge failed
    assert build_outcome_ping(ship, done, pull, cross_pulls=[cross], is_for_review=False) is None
    ping = build_outcome_ping(ship, done, pull, is_for_review=False, merge_error="conflicts")
    assert ping is not None and ping[0] == KIND_REVIEW and "could not merge automatically (conflicts)" in ping[1]

    # A failed run and a Blocked card say where to read more; a question is not a ping
    failed_long = RunReport(run_id=11, outcome=None, error="boom " * 60)
    ping = build_outcome_ping(ship, failed_long, None)
    assert ping is not None and ping[0] == KIND_FAILED and "failed and is Blocked" in ping[1]
    assert ping[1].count("\n") == 1 and "https://b/1" in ping[1] and len(ping[1]) < 400
    blocked_long = make_report(12, OUTCOME_BLOCKED, long_summary, "Needs the API key.")
    ping = build_outcome_ping(ship, blocked_long, None)
    assert ping is not None and ping[0] == KIND_BLOCKED and "Needs the API key." in ping[1] and "run #12" in ping[1]
    ping = build_outcome_ping(ship, blocked_long, pull)
    assert ping is not None and "PR #30" in ping[1] and "Detail line" not in ping[1]
    assert build_outcome_ping(ship, asking, None) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
