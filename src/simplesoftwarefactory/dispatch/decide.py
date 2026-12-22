# Documentation
"""
Dispatch Decisions

The choices the dispatcher makes from a board and a clock, with no side effects: which card a worker takes next, whose
card it is, whether it is inside working hours, which cards are due soon, and which have stalled. Everything here is a
plain function of its arguments, so each rule is tested without a board, a forge or an agent.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.datatypes.cards import Board, Card

# Regular imports
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.board.rules import select_next_card
from simplesoftwarefactory.registry import find_member
from simplesoftwarefactory.schedule import parse_time


# What a worker should do for one project
@dataclass(frozen=True, kw_only=True)
class Decision:
    """
    The dispatcher's choice for one worker in one cycle.

    --- Attributes ---
    card
        The card to work, or None to skip.
    should_start
        Whether the card must first be moved to In Progress.
    skip_reason
        Why the worker is skipped. None when there is a card.
    messages
        Pull request feedback, or messages the manager passed on, handed to this run.
    """

    card         : Card | None = None
    should_start : bool = False
    skip_reason  : str | None = None
    messages     : List[PendingMessage] = field(default_factory=list)


# Check whether runs may start now
def is_working_hours(now: datetime, dispatcher: DispatcherSettings) -> bool:
    """
    Say whether a run may start at this time.

    --- Arguments ---
    now
        Time zone aware current time.
    dispatcher
        Working hours and time zone.
    --- Returns ---
        Whether now falls inside working hours, in the dispatcher's time zone.
    """

    # Compare the local hour with the working hours
    hour_local = now.astimezone(ZoneInfo(dispatcher.timezone)).hour
    is_working = dispatcher.start_hour <= hour_local < dispatcher.end_hour

    # Return output
    return is_working


# Find the start of the current day in the dispatcher's time zone
def get_start_of_day(now: datetime, dispatcher: DispatcherSettings) -> datetime:
    """Return local midnight of the current day, as a time zone aware datetime."""
    now_local = now.astimezone(ZoneInfo(dispatcher.timezone))
    start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start


# Decide what one worker should work on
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
    Choose a worker's card for this cycle, or why to skip it.

    --- Arguments ---
    board
        The worker's cards.
    runs_today
        Runs the worker has started today.
    daily_cap
        Maximum runs per day.
    messages
        Waiting feedback for cards. It is always handled, even past the daily cap. Messages without a card are the
        manager's and are ignored here.
    waiting_card_ids
        Cards whose question is waiting for the manager's answer. While one waits, the worker waits too.
    now
        Time zone aware current time: To Do cards whose Start has not come are left. None ignores start times.
    timezone
        The dispatcher's time zone, for starts without an offset.
    --- Returns ---
        The card to work, or the reason to skip.
    """

    # Feedback on a card resumes that card. An approved card stays in Merge while its fixes are made; others start
    messages = messages or []
    for card in board.cards:
        messages_card = [message for message in messages if message.card_item_id == card.card_id]
        if len(messages_card) > 0:
            should_start = card.status not in (Status.IN_PROGRESS, Status.MERGE)
            return Decision(card=card, should_start=should_start, messages=messages_card)

    # Wait while a question is with the manager
    for card in board.cards:
        if card.card_id in (waiting_card_ids or []) and card.status == Status.IN_PROGRESS:
            return Decision(skip_reason=f"waiting for an answer to the question on {card.title!r}")

    # Skip when the daily cap is reached
    if runs_today >= daily_cap:
        return Decision(skip_reason=f"daily cap of {daily_cap} runs reached")

    # Continue the card already In Progress
    for card in board.cards:
        if card.status == Status.IN_PROGRESS:
            return Decision(card=card)

    # Otherwise start the top To Do card whose blockers are closed and whose start has come
    card_next = select_next_card(board=board, now=now, timezone=timezone)
    if card_next is not None:
        return Decision(card=card_next, should_start=True)

    # Nothing to do
    decision = Decision(skip_reason="nothing In Progress, and nothing in To Do that is free to start")

    # Return output
    return decision


# Find the team member a card belongs to
def get_card_member(entry: ProjectEntry, card: Card) -> Member:
    """
    Return the team member a card is assigned to (its Worker field), or the project's first worker when nobody is, or
    the name is not on this project's team.
    """
    member = find_member(entry=entry, name=card.worker)
    if member is None:
        member = entry.workers[0]
    return member


# Check whether a card is the manager's
def is_manager_card(entry: ProjectEntry, card: Card) -> bool:
    """Say whether a card is assigned to the project's manager."""
    is_managers = get_card_member(entry=entry, card=card).name == entry.manager.name
    return is_managers


# Keep only one team member's cards
def filter_member_board(board: Board, entry: ProjectEntry, member: Member) -> Board:
    """Return the board with only the cards that belong to this team member, in board order."""
    cards = [card for card in board.cards if get_card_member(entry=entry, card=card).name == member.name]
    board_member = replace(board, cards=cards)
    return board_member


# Pick the manager's next card
def select_manager_card(
        board: Board,
        entry: ProjectEntry,
        *,
        now: datetime | None = None,
        timezone: str = "UTC",
    ) -> Card | None:
    """
    Return the manager's card to work: its In Progress card, else its top To Do card whose blockers are all closed and
    whose start has come, else None.
    """

    # Its In Progress card comes first
    board_manager = filter_member_board(board=board, entry=entry, member=entry.manager)
    for card in board_manager.cards:
        if card.status == Status.IN_PROGRESS:
            return card

    # Then its next free To Do card
    card_next = select_next_card(board=board_manager, now=now, timezone=timezone)

    # Return output
    return card_next


# Read a card's deadline, if it is due soon
def get_due_soon(card: Card, now: datetime, dispatcher: DispatcherSettings) -> datetime | None:
    """
    Return the card's Due if it is within the dispatcher's due window of now, or already past, else None. A Due that
    cannot be read is ignored.
    """
    due = parse_time(text=card.due, timezone=dispatcher.timezone)
    if due is not None and due - now > timedelta(hours=dispatcher.due_window_hours):
        due = None
    return due


# Find cards due soon that nobody is working
def find_due_soon(board: Board, now: datetime, dispatcher: DispatcherSettings) -> List[Tuple[Card, datetime]]:
    """Return the cards due soon, or overdue, that are not In Progress or Done, soonest first."""

    # Collect each card with a near deadline
    found = []
    for card in board.cards:
        if card.status in (Status.IN_PROGRESS, Status.DONE):
            continue
        due = get_due_soon(card=card, now=now, dispatcher=dispatcher)
        if due is not None:
            found.append((card, due))
    found = sorted(found, key=lambda item: item[1])

    # Return output
    return found


# Find In Progress cards nobody is working
def find_stalls(
        board: Board,
        last_run_times: Dict[str, datetime | None],
        now: datetime,
        stall_hours: int,
    ) -> List[Card]:
    """
    Return the In Progress cards whose last run is older than the stall threshold.

    --- Arguments ---
    board
        The project's board.
    last_run_times
        Card ID to the start of its newest run, or None if never run.
    now
        Time zone aware current time.
    stall_hours
        How long without a run counts as stalled.
    --- Returns ---
        The stalled cards. A card never run is not stalled: the next cycle picks it up.
    """

    # Compare each In Progress card's last run with the threshold
    threshold = now - timedelta(hours=stall_hours)
    stalls = []
    for card in board.cards:
        if card.status != Status.IN_PROGRESS:
            continue
        last_run = last_run_times.get(card.card_id)
        if last_run is not None and last_run < threshold:
            stalls.append(card)

    # Return output
    return stalls


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry
    from simplesoftwarefactory.state.messages import PendingMessage
    from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card

    # Build a board from (title, status) pairs
    source = BoardSource(engine="memory")
    def make_board(cards: List[Tuple[str, Status]]) -> Board:
        built = [Card(card_id=f"I_{index}", title=title, status=status) for index, (title, status) in enumerate(cards)]
        return Board(source=source, title="Animal Facts", cards=built)

    # The In Progress card is continued before starting a new one
    board = make_board([("Dec 1", Status.DONE), ("Dec 2", Status.TODO), ("Dec 3", Status.IN_PROGRESS)])
    decision = decide_work(board, 0, 10)
    assert decision.card is not None and decision.card.title == "Dec 3" and not decision.should_start

    # Otherwise the top To Do card is started; Backlog is ignored
    board = make_board([("Idea", Status.BACKLOG), ("Dec 2", Status.TODO), ("Dec 3", Status.TODO)])
    decision = decide_work(board, 0, 10)
    assert decision.card is not None and decision.card.title == "Dec 2" and decision.should_start

    # A card in Review or Blocked does not stop the next To Do card
    board = make_board([("Dec 2", Status.REVIEW), ("Dec 3", Status.BLOCKED), ("Dec 4", Status.TODO)])
    decision = decide_work(board, 0, 10)
    assert decision.card is not None and decision.card.title == "Dec 4"

    # A To Do card blocked by an open card is skipped
    card_blocked = Card(card_id="I_9", title="Dec 5", status=Status.TODO, number=5, blockers=(4,))
    assert decide_work(replace(board, cards=[card_blocked]), 0, 10).card is None

    # The daily cap stops runs; an empty board has nothing to do
    assert decide_work(board, 10, 10).skip_reason == "daily cap of 10 runs reached"
    assert decide_work(make_board([("Idea", Status.BACKLOG)]), 0, 10).card is None

    # Feedback on a card resumes it, even past the daily cap; messages without a card are the manager's
    feedback = PendingMessage(message_id=1, text="Shorter, please.", card_item_id="I_0")
    chat = PendingMessage(message_id=2, text="Go with the wombat.", card_item_id=None)
    decision = decide_work(board, 10, 10, messages=[chat, feedback])
    assert decision.card is not None and decision.card.title == "Dec 2" and decision.should_start
    assert decision.messages == [feedback]

    # An approved card woken for a conflict or a failing test is worked where it is, in Merge
    approved = make_board([("Dec 2", Status.MERGE)])
    fix = PendingMessage(message_id=3, text="Your PR conflicts.", card_item_id="I_0")
    decision = decide_work(approved, 0, 10, messages=[fix])
    assert decision.card is not None and decision.card.title == "Dec 2" and not decision.should_start
    assert decision.messages == [fix]

    # A question waiting for the manager makes the worker wait; an answer resumes the card
    board = make_board([("Dec 3", Status.IN_PROGRESS), ("Dec 4", Status.TODO)])
    decision = decide_work(board, 0, 10, waiting_card_ids=["I_0"])
    assert decision.card is None and decision.skip_reason is not None
    answer = PendingMessage(message_id=3, text="Use JetBrains Mono.", card_item_id="I_0")
    decision = decide_work(board, 0, 10, messages=[answer], waiting_card_ids=["I_0"])
    assert decision.card is not None and decision.card.title == "Dec 3"

    # Cards belong to their named worker; nobody, or a name not on the team, means the first worker
    entry = ProjectEntry(
        project=Project(name="Animal Facts", folder=Path("/tmp/x"), board_number=7, owner="Ada"),
        active=True,
        daily_cap=1,
        manager=Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="CodeMonkey", agent=AGENT_QWEN_CODE), Member(name="Researcher", agent=AGENT_QWEN_CODE)],
    )
    board_team = make_board([(title, Status.TODO) for title in ("Fact", "Sources", "Plan week", "Stray")])
    workers = (None, "researcher", "Zookeeper", "Someone Else")
    board_team = replace(
        board_team,
        cards=[replace(card, worker=worker) for card, worker in zip(board_team.cards, workers, strict=True)],
    )
    names = {card.title: get_card_member(entry=entry, card=card).name for card in board_team.cards}
    assert names == {"Fact": "CodeMonkey", "Sources": "Researcher", "Plan week": "Zookeeper", "Stray": "CodeMonkey"}

    # The manager's cards are kept apart from the workers'
    board_monkey = filter_member_board(board=board_team, entry=entry, member=entry.workers[0])
    assert [card.title for card in board_monkey.cards] == ["Fact", "Stray"]
    card_manager = select_manager_card(board=board_team, entry=entry)
    assert card_manager is not None and card_manager.title == "Plan week"
    assert is_manager_card(entry=entry, card=card_manager)

    # A shared worker owns its cards in any project it is shared with
    soup = Member(name="SoupCoder", agent=AGENT_QWEN_CODE)
    card_shared = replace(board_team.cards[0], worker="SoupCoder")
    assert get_card_member(entry=replace(entry, shared=[soup]), card=card_shared) == soup
    assert get_card_member(entry=entry, card=card_shared).name == "CodeMonkey"

    # Working hours follow the dispatcher's time zone (Hermosillo is UTC-7, with no daylight saving)
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    utc = ZoneInfo("UTC")
    assert is_working_hours(now=datetime(2026, 12, 1, 14, 0, tzinfo=utc), dispatcher=dispatcher)
    assert not is_working_hours(now=datetime(2026, 12, 1, 13, 59, tzinfo=utc), dispatcher=dispatcher)
    assert not is_working_hours(now=datetime(2026, 12, 2, 4, 0, tzinfo=utc), dispatcher=dispatcher)
    assert get_start_of_day(now=datetime(2026, 12, 1, 14, 0, tzinfo=utc), dispatcher=dispatcher).hour == 0

    # A card stalls only after the threshold without a run; one never run is not stalled
    now = datetime(2026, 12, 1, 20, 0, tzinfo=utc)
    board = make_board([("Old", Status.IN_PROGRESS), ("Fresh", Status.IN_PROGRESS), ("New", Status.IN_PROGRESS)])
    last_runs = {"I_0": now - timedelta(hours=7), "I_1": now - timedelta(hours=1), "I_2": None}
    assert [card.title for card in find_stalls(board, last_runs, now, 6)] == ["Old"]

    # A Due within the window, or past, is due soon; later, unreadable or missing is not
    def make_due(title: str, status: Status, due: str | None) -> Card:
        return Card(card_id=f"I_{title}", title=title, status=status, due=due)
    soon = make_due("Ship", Status.TODO, "2026-12-02T12:00:00-07:00")
    later = make_due("Later", Status.TODO, "2026-12-04T12:00:00-07:00")
    past = make_due("Overdue", Status.BLOCKED, "2026-12-01T09:00:00-07:00")
    unread = make_due("Odd", Status.TODO, "Friday")
    assert get_due_soon(card=soon, now=now, dispatcher=dispatcher) == datetime(2026, 12, 2, 19, 0, tzinfo=utc)
    assert get_due_soon(card=later, now=now, dispatcher=dispatcher) is None
    assert get_due_soon(card=past, now=now, dispatcher=dispatcher) is not None
    assert get_due_soon(card=unread, now=now, dispatcher=dispatcher) is None
    assert get_due_soon(card=make_due("None", Status.TODO, None), now=now, dispatcher=dispatcher) is None

    # Due soon and not In Progress is reported, soonest first; In Progress and Done are not
    working = replace(soon, card_id="I_working", title="Working", status=Status.IN_PROGRESS)
    done = replace(soon, card_id="I_done", title="Shipped", status=Status.DONE)
    board_due = replace(board, cards=[soon, later, past, unread, working, done])
    assert [card.title for card, _ in find_due_soon(board_due, now, dispatcher)] == ["Overdue", "Ship"]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
