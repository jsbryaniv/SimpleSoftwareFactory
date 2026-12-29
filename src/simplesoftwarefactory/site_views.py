# Documentation
"""
Site Views

What the app's pages show, gathered once per request, and the parts more than one page is made of.

A SiteView is the whole platform as the pages show it: every project (ProjectView) with its cards as last read, its
team (MemberView) and the reviews that wait for the owner, then the recent runs and events (Event) across all of
them. Whoever serves the pages builds it (see commands/pages); the pages only read it, so they can be tested with
views made by hand.

Reading a board can take seconds, so a view never reads one itself. It shows the copies on a BoardShelf, which
whoever serves the pages keeps fresh with `refresh_boards`.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, Dict, List, Mapping, Sequence, Tuple
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.state.runs import RunRecord

# Regular imports
import html
import threading
from datetime import datetime, timedelta
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.page_shell import ACTIVITY_PATH, PROJECT_PATH, REVIEW_PATH, TEAM_PATH
from simplesoftwarefactory.page_shell import TONE_DIM, TONE_INFO, TONE_NO, TONE_WARN, TONE_YES
from simplesoftwarefactory.page_shell import get_card_path, get_slug, render_ago, render_chip, render_cost
from simplesoftwarefactory.page_shell import render_inline
from simplesoftwarefactory.posts import KIND_ACCESS, KIND_BLOCKED, KIND_CLOSED, KIND_CONFLICT, KIND_DUE, KIND_FAILED
from simplesoftwarefactory.posts import KIND_MANAGER_LIMITED, KIND_MANAGER_REPLY, KIND_MODEL_BACK, KIND_MODEL_DOWN
from simplesoftwarefactory.posts import KIND_MOVED, KIND_NEEDS_OWNER, KIND_OVERSEER_REPLY, KIND_QUESTION, KIND_RELAYED
from simplesoftwarefactory.posts import KIND_REPLY, KIND_REVIEW, KIND_SCHEDULED, KIND_STALLED, KIND_SUMMARY, KIND_SYNC
from simplesoftwarefactory.posts import KIND_USAGE_BACK, KIND_USAGE_LIMIT
from simplesoftwarefactory.state.runs import MANAGER_RUN_CARD, OUTCOME_CONTEXT_FULL, OUTCOME_FAILED, OUTCOME_LIMITED
from simplesoftwarefactory.state.runs import OUTCOME_TIMED_OUT


# ------------------------------------
# --- Constants
# ------------------------------------

# The columns in the order the pages show them: the owner's turn first, then the order work moves in
COLUMNS = (
    Status.REVIEW,
    Status.IN_PROGRESS,
    Status.TODO,
    Status.MERGE,
    Status.BLOCKED,
    Status.BACKLOG,
    Status.DONE,
)

# The columns counted beside a project's name, each with the name its part of the bar is drawn by
COLUMNS_COUNTED = (
    (Status.REVIEW, "review"),
    (Status.IN_PROGRESS, "progress"),
    (Status.TODO, "todo"),
    (Status.MERGE, "merge"),
    (Status.BLOCKED, "blocked"),
)

# The tone each column's chip takes
STATUS_TONES = {
    Status.REVIEW      : TONE_INFO,
    Status.IN_PROGRESS : TONE_YES,
    Status.MERGE       : TONE_WARN,
    Status.BLOCKED     : TONE_NO,
}

# How far back the pages' runs and events go
WINDOW = timedelta(days=7)

# What each kind of event is called, and the tone of its chip. A kind not listed is called by its own name.
EVENT_NAMES = {
    KIND_MOVED          : ("Moved", TONE_DIM),
    KIND_REVIEW         : ("Review", TONE_INFO),
    KIND_NEEDS_OWNER    : ("Needs you", TONE_WARN),
    KIND_QUESTION       : ("Question", TONE_WARN),
    KIND_FAILED         : ("Failed", TONE_NO),
    KIND_BLOCKED        : ("Blocked", TONE_NO),
    KIND_STALLED        : ("Stalled", TONE_NO),
    KIND_CLOSED         : ("Pull request closed", TONE_NO),
    KIND_SYNC           : ("Sync failed", TONE_NO),
    KIND_ACCESS         : ("Access", TONE_WARN),
    KIND_DUE            : ("Due soon", TONE_WARN),
    KIND_CONFLICT       : ("Conflict", TONE_WARN),
    KIND_USAGE_LIMIT    : ("Usage limit", TONE_WARN),
    KIND_USAGE_BACK     : ("Running again", TONE_YES),
    KIND_MODEL_DOWN     : ("Model down", TONE_NO),
    KIND_MODEL_BACK     : ("Model back", TONE_YES),
    KIND_SCHEDULED      : ("Scheduled", TONE_DIM),
    KIND_REPLY          : ("Worker", TONE_DIM),
    KIND_MANAGER_REPLY  : ("Manager", TONE_DIM),
    KIND_OVERSEER_REPLY : ("Overseer", TONE_DIM),
}

# The events no page lists: each repeats what another event or the pages themselves already say
EVENTS_HIDDEN = (KIND_SUMMARY, KIND_RELAYED, KIND_MANAGER_LIMITED)

# The events a short list leaves out as well, since they are long messages rather than things that happened
EVENTS_LONG = (KIND_REPLY, KIND_MANAGER_REPLY, KIND_OVERSEER_REPLY, KIND_SCHEDULED)

# The most text an event shows, in characters, and in lines
EVENT_CHARS = 320
EVENT_LINES = 3

# What each ending of a run is called, and the tone of its chip. An ending not listed is called by its own name.
OUTCOME_NAMES = {
    "done"               : ("Done", TONE_YES),
    "replied"            : ("Replied", TONE_DIM),
    "progress"           : ("Progress", TONE_INFO),
    "needs_owner"        : ("Needs you", TONE_WARN),
    OUTCOME_FAILED       : ("Failed", TONE_NO),
    OUTCOME_LIMITED      : ("Usage limit", TONE_WARN),
    OUTCOME_TIMED_OUT    : ("Timed out", TONE_WARN),
    OUTCOME_CONTEXT_FULL : ("Context full", TONE_WARN),
}

# How a card's text starts when it waits on the owner for an answer
WAITING_START = "**Waiting on "


# ------------------------------------
# --- Classes
# ------------------------------------

# One project's board as it was last read
@dataclass(frozen=True, kw_only=True)
class BoardCopy:
    """
    A project's cards as they stood when its board was last read.

    --- Attributes ---
    cards
        The cards, in the board's own order. Empty until the board is read.
    taken_at
        When they were read, or None if they never were.
    problem
        Why the last reading failed, or empty when it worked. The cards are then those of the reading before.
    """

    cards    : List[Card] = field(default_factory=list)
    taken_at : datetime | None = None
    problem  : str = ""


# The copies the pages show
class BoardShelf:
    """
    The latest copy of each project's board, by project name. One thread keeps the copies fresh while others read
    them, so every access is under a lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._copies: Dict[str, BoardCopy] = {}

    def keep(self, name: str, cards: Sequence[Card], *, now: datetime) -> None:
        """Keep a fresh reading of a project's board."""
        with self._lock:
            self._copies[name] = BoardCopy(cards=list(cards), taken_at=now)
        return

    def keep_problem(self, name: str, problem: str) -> None:
        """Note that a project's board could not be read, keeping the cards of the reading before."""
        with self._lock:
            last = self._copies.get(name, BoardCopy())
            self._copies[name] = BoardCopy(cards=last.cards, taken_at=last.taken_at, problem=problem)
        return

    def get(self, name: str) -> BoardCopy:
        """Return a project's latest copy; one with no cards and no time if its board was never read."""
        with self._lock:
            copy = self._copies.get(name, BoardCopy())
        return copy

    def unread(self, names: Sequence[str]) -> List[str]:
        """Return the projects, of those named, whose board has never been read successfully."""
        with self._lock:
            return [name for name in names if self._copies.get(name, BoardCopy()).taken_at is None]


# One agent on a team
@dataclass(frozen=True, kw_only=True)
class MemberView:
    """
    One agent as the pages show it.

    --- Attributes ---
    name
        Its name.
    role
        What it is on its team, such as "Manager" or "Worker".
    project
        The project it works on, or empty for one that serves every project.
    tool
        The agent tool it runs on, named for reading.
    model
        The model it runs on, or empty for its tool's own default.
    account
        The account its runs are paid from.
    scope
        What it is for, in a sentence, or empty.
    limited_until
        Until when its account cannot run, or None when it can.
    folder
        Its checkout, for a worker of a project; empty for the others.
    session_ref
        Its live session's ID, or empty when there is none.
    resume_line
        The command that resumes the live session by hand, for copying; empty when there is none.
    hold_since
        When the owner took its session, as UTC ISO text; empty when the owner does not have it.
    hold_is_long
        True when the owner has had its session for more than a day.
    can_hand_over
        True for a worker whose session the owner can take (Claude Code or Qwen Code, of a project).
    """

    name          : str
    role          : str
    project       : str = ""
    tool          : str = ""
    model         : str = ""
    account       : str = ""
    scope         : str = ""
    limited_until : datetime | None = None
    folder        : str = ""
    session_ref   : str = ""
    resume_line   : str = ""
    hold_since    : str = ""
    hold_is_long  : bool = False
    can_hand_over : bool = False


# One thing that happened
@dataclass(frozen=True, kw_only=True)
class Event:
    """
    One event: something the platform posted about a project.

    --- Attributes ---
    project
        The project's name, or the name of whoever spoke for the platform.
    kind
        What happened, one of the KIND_* values of posts.
    text
        The post, in the chat's own Markdown.
    created_at
        When, as UTC ISO text.
    card_id
        The board's own ID of the card it is about, or empty.
    """

    project    : str
    kind       : str
    text       : str
    created_at : str
    card_id    : str = ""


# What the pages show of one project
@dataclass(frozen=True, kw_only=True)
class ProjectView:
    """
    One project as the pages show it.

    --- Attributes ---
    name
        The project's name.
    is_active
        False for a project the platform is not working.
    pause
        Why its card work is paused, empty when no reason was given, or None when it is not paused.
    daily_cap
        How many cards each of its workers may start in a day.
    cards
        Its cards, as last read.
    board_note
        A line on how fresh the cards are, such as "Board as of 12:41".
    board_problem
        Why its board could not be read last time, or empty when it was.
    is_read
        False while its board has never been read successfully: its cards are not known yet, not empty.
    board_url
        The board's own address, where cards are changed, if it has one.
    repo_url
        The address of its repo, if it has one.
    members
        Its team: the manager, then the workers.
    reviews
        The latest version of each of its cards' reviews, newest first, decided or not.
    """

    name          : str
    is_active     : bool = True
    pause         : str | None = None
    daily_cap     : int = 0
    cards         : List[Card] = field(default_factory=list)
    board_note    : str = ""
    board_problem : str = ""
    is_read       : bool = True
    board_url     : str | None = None
    repo_url      : str | None = None
    members       : List[MemberView] = field(default_factory=list)
    reviews       : List[Review] = field(default_factory=list)

    @property
    def reviews_waiting(self) -> List[Review]:
        """Its reviews the owner has not decided yet, newest first."""
        return [review for review in self.reviews if review.decision == ""]


# What the pages show of the whole platform
@dataclass(frozen=True, kw_only=True)
class SiteView:
    """
    The platform as the pages show it.

    --- Attributes ---
    now
        The current time, in the owner's time zone.
    projects
        Every project, in the config's order.
    staff
        The agents that serve every project, such as the overseer.
    runs
        Every project's runs of the last WINDOW, newest first.
    events
        The latest events across every project, newest first, without the hidden kinds.
    pause_all
        Why all card work is paused, empty when no reason was given, or None when it is not.
    """

    now       : datetime
    projects  : List[ProjectView] = field(default_factory=list)
    staff     : List[MemberView] = field(default_factory=list)
    runs      : List[RunRecord] = field(default_factory=list)
    events    : List[Event] = field(default_factory=list)
    pause_all : str | None = None


# One thing that needs the owner
@dataclass(frozen=True, kw_only=True)
class Attention:
    """
    One line of what needs the owner's attention.

    --- Attributes ---
    label
        What kind of thing it is, in a word or two.
    tone
        How it is coloured, one of the TONE_* values.
    title
        What it is.
    detail
        One line more: where, and since when.
    href
        The page to open for it.
    """

    label  : str
    tone   : str
    title  : str
    detail : str
    href   : str


# The figures the pages show
@dataclass(frozen=True, kw_only=True)
class Figures:
    """
    The figures of the platform, or of one project.

    --- Attributes ---
    n_waiting
        How many things wait for the owner's decision.
    n_progress
        How many cards are being worked.
    n_blocked
        How many cards are blocked.
    n_finished
        How many cards reached Done in the last WINDOW.
    n_runs_today
        How many runs started today, in the owner's time zone.
    cost_today
        What today's runs cost, in dollars, as the agents reported it.
    n_runs_week
        How many runs started in the last WINDOW.
    cost_week
        What they cost.
    """

    n_waiting    : int = 0
    n_progress   : int = 0
    n_blocked    : int = 0
    n_finished   : int = 0
    n_runs_today : int = 0
    cost_today   : float = 0.0
    n_runs_week  : int = 0
    cost_week    : float = 0.0


# ------------------------------------
# --- Keeping the copies fresh
# ------------------------------------

# Read every project's board once
def refresh_boards(
        shelf: BoardShelf,
        names: Sequence[str],
        load_cards: Callable[[], Mapping[str, Sequence[Card]]],
        *,
        now: Callable[[], datetime],
    ) -> List[str]:
    """
    Read every project's board in one reading and keep the copies on the shelf. When the reading fails, each board
    keeps its last copy, with the reason beside it.

    --- Arguments ---
    shelf
        Where the copies are kept.
    names
        The projects to keep a copy for, by name.
    load_cards
        Reads every project's cards at once, by project name. A project it leaves out has no cards.
    now
        Tells the time, asked once the cards are read.
    --- Returns ---
        One line if the boards could not be read.
    """

    # Read the boards once; a reading that fails leaves every copy as it was
    lines: List[str] = []
    try:
        cards = load_cards()
        moment = now()
        for name in names:
            shelf.keep(name, cards.get(name, []), now=moment)
    except Exception as error:  # noqa: BLE001 (a reading that fails must not stop the pages)
        for name in names:
            shelf.keep_problem(name, str(error))
        lines.append(f"The boards could not be read: {error}")

    # Return output
    return lines


# ------------------------------------
# --- Reading a view
# ------------------------------------

# Name a card in an address
def get_card_key(card: Card) -> str:
    """Return what names a card in its page's address: its number, or the board's own ID when it has none."""
    key = str(card.number) if card.number is not None else card.card_id
    return key


# Name a card for reading
def get_card_name(card: Card) -> str:
    """Return a card's number and title, as plain text."""
    name = f"#{card.number} {card.title}" if card.number is not None else card.title
    return name


# List a project's open cards in one column
def list_column(view: ProjectView, status: Status) -> List[Card]:
    """Return a project's open cards in one column, in the board's order."""
    cards = [card for card in view.cards if card.status == status and card.is_open]
    return cards


# List the cards in Review that have no slides
def list_bare_reviews(view: ProjectView) -> List[Card]:
    """Return a project's cards in Review that no waiting review covers, in the board's order."""
    covered = {review.card_id for review in view.reviews_waiting}
    cards = [card for card in list_column(view, Status.REVIEW) if card.card_id not in covered]
    return cards


# Say a run's cost
def get_run_cost(run: RunRecord) -> float:
    """Return what one run cost by itself, in dollars, or nothing when its agent reported none."""
    cost = run.own_cost_usd if run.own_cost_usd is not None else 0.0
    return cost


# Say where a project stands, in a word
def get_project_state(view: ProjectView) -> Tuple[str, str]:
    """
    Return a project's state as one or two words with a tone: what stops it first, then whether it needs the owner,
    then whether it is being worked.

    --- Arguments ---
    view
        The project.
    --- Returns ---
        The words, and one of the TONE_* values.
    """

    # What stops it comes first
    if not view.is_active:
        state = ("Not active", TONE_DIM)
    elif view.pause is not None:
        state = ("Paused", TONE_WARN)
    elif len(list_column(view, Status.REVIEW)) > 0 or len(view.reviews_waiting) > 0:
        state = ("Needs you", TONE_INFO)
    elif len(list_column(view, Status.IN_PROGRESS)) > 0:
        state = ("Working", TONE_YES)
    elif len(list_column(view, Status.BLOCKED)) > 0:
        state = ("Blocked", TONE_NO)
    elif len(list_column(view, Status.TODO)) + len(list_column(view, Status.MERGE)) > 0:
        state = ("Queued", TONE_DIM)
    else:
        state = ("Idle", TONE_DIM)

    # Return output
    return state


# Work out the figures
def get_figures(site: SiteView, view: ProjectView | None = None) -> Figures:
    """
    Return the figures of the platform, or of one project.

    --- Arguments ---
    site
        The platform.
    view
        The project to count; None counts every project.
    --- Returns ---
        The figures.
    """

    # What is on the boards now
    projects = [view] if view is not None else site.projects
    names = {project.name for project in projects}
    n_waiting = sum(len(project.reviews_waiting) + len(list_bare_reviews(project)) for project in projects)
    n_progress = sum(len(list_column(project, Status.IN_PROGRESS)) for project in projects)
    n_blocked = sum(len(list_column(project, Status.BLOCKED)) for project in projects)

    # What ran: every agent's runs for the platform, a project's own for a project
    runs = [run for run in site.runs if view is None or run.project in names]
    def is_today(run: RunRecord) -> bool:
        return datetime.fromisoformat(run.started_at).astimezone(site.now.tzinfo).date() == site.now.date()
    today = [run for run in runs if is_today(run)]

    # What finished: each card that reached Done, once
    start = (site.now - WINDOW).astimezone(site.now.tzinfo)
    finished = {
        (event.project, event.card_id) for event in site.events
        if event.kind == KIND_MOVED and "\u2192 Done" in event.text and event.project in names
        and datetime.fromisoformat(event.created_at) >= start
    }
    figures = Figures(
        n_waiting=n_waiting,
        n_progress=n_progress,
        n_blocked=n_blocked,
        n_finished=len(finished),
        n_runs_today=len(today),
        cost_today=sum(get_run_cost(run) for run in today),
        n_runs_week=len(runs),
        cost_week=sum(get_run_cost(run) for run in runs),
    )

    # Return output
    return figures


# List what needs the owner
def list_attention(site: SiteView, view: ProjectView | None = None) -> List[Attention]:
    """
    Return what needs the owner's attention, most pressing first: accounts that cannot run and a pause of all work
    (for the whole platform only), then each project's reviews to decide, cards in Review without slides, blocked
    cards, and a board that could not be read.

    --- Arguments ---
    site
        The platform.
    view
        The project to list for; None lists for every project, and names the project on each line.
    --- Returns ---
        The lines.
    """

    # For the whole platform: accounts that cannot run, and a pause of everything
    items: List[Attention] = []
    if view is None:
        waiting: Dict[str, List[MemberView]] = {}
        for member in [*site.staff, *(member for project in site.projects for member in project.members)]:
            if member.limited_until is not None and member.limited_until > site.now:
                waiting.setdefault(member.account, []).append(member)
        for account, members in waiting.items():
            until = members[0].limited_until
            assert until is not None
            items.append(Attention(
                label="Usage limit",
                tone=TONE_WARN,
                title=f"{account} cannot run",
                detail=f"Until {until.astimezone(site.now.tzinfo):%a %b %-d, %H:%M} · {len(members)} agent(s) wait",
                href=TEAM_PATH,
            ))
        if site.pause_all is not None:
            reason = f": {site.pause_all}" if site.pause_all != "" else ""
            items.append(Attention(
                label="Paused",
                tone=TONE_WARN,
                title="All card work is paused",
                detail=f"No worker starts a card until it is lifted{reason}",
                href=ACTIVITY_PATH,
            ))

    # Per project: what waits for a decision, what is stuck, and a board that cannot be read
    for project in ([view] if view is not None else site.projects):
        where = f"{project.name} · " if view is None else ""
        for review in project.reviews_waiting:
            version = f"version {review.version} · " if review.version > 1 else ""
            items.append(Attention(
                label="Review",
                tone=TONE_INFO,
                title=review.card_title,
                detail=f"{where}{version}presented {render_ago(review.created_at, site.now)}",
                href=f"{REVIEW_PATH}{review.key}",
            ))
        for card in list_bare_reviews(project):
            first = card.body.strip().splitlines()[0] if card.body.strip() != "" else ""
            asked = first.startswith(WAITING_START)
            items.append(Attention(
                label="Question" if asked else "Review",
                tone=TONE_WARN if asked else TONE_INFO,
                title=get_card_name(card),
                detail=where + (first.replace("**", "") if asked else "In Review on the board, with no slides yet"),
                href=get_card_path(project.name, get_card_key(card)),
            ))
        for card in list_column(project, Status.BLOCKED):
            items.append(Attention(
                label="Blocked",
                tone=TONE_NO,
                title=get_card_name(card),
                detail=f"{where}Blocked" + (f" · {card.worker}" if card.worker is not None else ""),
                href=get_card_path(project.name, get_card_key(card)),
            ))
        if project.board_problem != "":
            items.append(Attention(
                label="Board",
                tone=TONE_WARN,
                title=f"The board of {project.name} could not be read",
                detail=project.board_problem,
                href=f"{PROJECT_PATH}{get_slug(project.name)}",
            ))

    # Return output
    return items


# ------------------------------------
# --- Parts of pages
# ------------------------------------

# Write a column's chip
def render_status(status: Status | None) -> str:
    """Return a card's column as a chip."""
    chip = render_chip(status.value, STATUS_TONES.get(status, TONE_DIM)) if status is not None else ""
    return chip


# Write a panel
def render_panel(title: str, inside: Sequence[str], *, empty: str = "", more: Tuple[str, str] | None = None) -> str:
    """
    Return a panel: a titled box around a list of rows.

    --- Arguments ---
    title
        The panel's title.
    inside
        Its rows, as HTML.
    empty
        What it says when there are no rows.
    more
        A link beside the title, as its words and its address.
    --- Returns ---
        The panel's HTML.
    """
    link = f'<a href="{html.escape(more[1], quote=True)}">{html.escape(more[0])}</a>' if more is not None else ""
    rows = "".join(inside) if len(inside) > 0 else f'<p class="empty">{html.escape(empty)}</p>'
    markup = f'<section class="panel"><h2><span>{html.escape(title)}</span>{link}</h2>{rows}</section>'
    return markup


# Write what needs the owner
def render_attention(items: Sequence[Attention]) -> List[str]:
    """Return the lines of what needs the owner as rows for a panel, one link each."""
    rows = [
        f'<a class="item" href="{html.escape(item.href, quote=True)}"><b>{html.escape(item.title)}</b>'
        f"<span>{render_chip(item.label, item.tone)}{html.escape(item.detail)}</span></a>"
        for item in items
    ]
    return rows


# Write one event
def render_event(event: Event, now: datetime, *, is_named: bool, has_card: bool = True) -> str:
    """
    Return one event as a row for a panel: what kind it is, when, and the start of its text.

    --- Arguments ---
    event
        The event.
    now
        The current time.
    is_named
        True to say the project's name, for a list across projects.
    has_card
        True to link to the card the event is about; False on that card's own page.
    --- Returns ---
        The row's HTML.
    """

    # The line above the text: its kind, where, and when
    name, tone = EVENT_NAMES.get(event.kind, (event.kind.replace("_", " ").capitalize(), TONE_DIM))
    meta = [render_chip(name, tone)]
    if is_named:
        meta.append(f"<span>{html.escape(event.project)}</span>")
    meta.append(f"<span>{render_ago(event.created_at, now)}</span>")
    if event.card_id != "" and has_card:
        meta.append(f'<a href="{get_card_path(event.project, event.card_id)}">Card</a>')

    # The start of its text
    lines = [line for line in event.text[:EVENT_CHARS].splitlines() if line.strip() != ""][:EVENT_LINES]
    text = "<br>".join(render_inline(line) for line in lines)
    text += "…" if len(event.text) > EVENT_CHARS else ""
    markup = f'<div class="event"><div class="meta">{"".join(meta)}</div><div class="text">{text}</div></div>'

    # Return output
    return markup


# Write a table of runs
def render_runs(runs: Sequence[RunRecord], now: datetime, *, is_named: bool, has_card: bool = True) -> str:
    """
    Return runs as a table: when, who, on what, how it ended, how long it took and what it cost.

    --- Arguments ---
    runs
        The runs, in the order to show them.
    now
        The current time.
    is_named
        True for a column with each run's project, for a list across projects.
    has_card
        True for a column with what each run was on; False on a card's own page, where every run is on that card.
    --- Returns ---
        The table's HTML, or a line saying there are none.
    """

    # No runs is a line
    if len(runs) == 0:
        return '<p class="empty">No runs.</p>'

    # One row per run
    rows: List[str] = []
    for run in runs:
        name, tone = OUTCOME_NAMES.get(run.outcome or "", ((run.outcome or "Running").capitalize(), TONE_INFO))
        took = "running"
        if run.finished_at is not None:
            seconds = (datetime.fromisoformat(run.finished_at) - datetime.fromisoformat(run.started_at)).total_seconds()
            took = f"{int(seconds)} s" if seconds < 90 else f"{int(seconds // 60)} min"
        what = html.escape(run.card_title or "")
        if run.card_item_id == MANAGER_RUN_CARD or run.card_item_id == "":
            what = html.escape((run.trigger_kind or "message").capitalize())
        else:
            what = f'<a href="{get_card_path(run.project, run.card_item_id)}">{what}</a>'
        cells = [
            f'<td class="tight">{render_ago(run.started_at, now)}</td>',
            f"<td>{html.escape(run.project)}</td>" if is_named else "",
            f'<td class="tight">{html.escape(run.worker or run.agent)}</td>',
            f"<td>{what}</td>" if has_card else "",
            f'<td class="tight">{render_chip(name, tone)}</td>',
            f'<td class="num">{took}</td>',
            f'<td class="num">{render_cost(get_run_cost(run))}</td>',
        ]
        rows.append(f"<tr>{''.join(cells)}</tr>")
    heads = ["When", "Project" if is_named else "", "Who", "On" if has_card else "", "Ended", "Took", "Cost"]
    numbers = ("Took", "Cost")
    head = "".join(
        f'<th class="num">{name}</th>' if name in numbers else f"<th>{name}</th>" for name in heads if name != ""
    )
    markup = f'<div class="scroll"><table class="rows"><tr>{head}</tr>{"".join(rows)}</table></div>'

    # Return output
    return markup


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Serves nothing and reads no board."""

    # Import test tools
    from datetime import timezone
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.state.runs import RunRecord

    # The shelf keeps the last good reading when a board cannot be read
    shelf = BoardShelf()
    moment = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    cards = [
        Card(card_id="c1", title="Paint <the> shed", status=Status.REVIEW, number=1, body="**Waiting on Ada: Red?** x"),
        Card(card_id="c2", title="Dig the pond", status=Status.REVIEW, number=2, worker="Rake"),
        Card(card_id="c3", title="Plant bulbs", status=Status.TODO, number=3),
        Card(card_id="c4", title="Fix the gate", status=Status.BLOCKED, worker="Rake"),
        Card(card_id="c5", title="Old idea", status=Status.TODO, number=5, is_open=False),
    ]
    def fail() -> Dict[str, List[Card]]:
        raise RuntimeError("offline")
    assert shelf.get("Garden") == BoardCopy()
    assert refresh_boards(shelf, ["Garden", "Shed"], lambda: {"Garden": cards}, now=lambda: moment) == []
    assert shelf.get("Garden") == BoardCopy(cards=cards, taken_at=moment)
    assert shelf.get("Shed") == BoardCopy(cards=[], taken_at=moment)
    lines = refresh_boards(shelf, ["Garden", "Pond"], fail, now=lambda: moment)
    assert lines == ["The boards could not be read: offline"]
    assert shelf.get("Garden") == BoardCopy(cards=cards, taken_at=moment, problem="offline")
    assert shelf.get("Pond") == BoardCopy(problem="offline")
    assert shelf.unread(["Garden", "Pond"]) == ["Pond"] and shelf.unread(["Garden"]) == []

    # A site with one project that needs the owner and one that is off
    now = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)
    def stamp(hours: float) -> str:
        return (now - timedelta(hours=hours)).isoformat(timespec="seconds")
    review = Review(
        key="k" * 16,
        token="t",
        project="Garden",
        card_id="c2",
        card_title="Dig the pond",
        version=2,
        created_at=stamp(2),
    )
    decided = Review(key="d" * 16, token="t", project="Garden", card_id="c9", card_title="Old", decision="approve")
    rake = MemberView(name="Rake", role="Worker", project="Garden", account="Plus", limited_until=now + WINDOW)
    garden = ProjectView(
        name="Garden",
        cards=cards,
        board_problem="offline",
        members=[MemberView(name="Gardener", role="Manager", project="Garden", account="Max"), rake],
        reviews=[review, decided],
    )
    shed = ProjectView(name="The Shed", is_active=False)
    def make_run(run_id: int, hours: float, cost: float | None, outcome: str | None = "done") -> RunRecord:
        run = RunRecord(
            run_id=run_id,
            project="Garden",
            agent="claude_code",
            card_item_id="c2" if run_id != 3 else MANAGER_RUN_CARD,
            card_title="Dig the pond",
            session_ref=None,
            started_at=stamp(hours),
            finished_at=stamp(hours - 0.5) if outcome is not None else None,
            outcome=outcome,
            summary=None,
            question=None,
            error=None,
            input_tokens=None,
            output_tokens=None,
            cost_usd=99.0,
            worker="Rake",
            trigger_kind="message" if run_id == 3 else "card",
            own_cost_usd=cost,
        )
        return run
    events = [
        Event(project="Garden", kind=KIND_MOVED, text="Dig: Merge \u2192 Done", created_at=stamp(1), card_id="c7"),
        Event(project="Garden", kind=KIND_MOVED, text="Dig: Review \u2192 Done", created_at=stamp(3), card_id="c7"),
        Event(project="Garden", kind=KIND_MOVED, text="Sow: To Do \u2192 Merge", created_at=stamp(4), card_id="c8"),
        Event(project="Garden", kind="odd_kind", text="**Bold** <b>\n\nsecond\nthird\nfourth", created_at=stamp(5)),
    ]
    site = SiteView(
        now=now,
        projects=[garden, shed],
        runs=[make_run(1, 1, 1.5), make_run(2, 30, 2.0), make_run(3, 2, None, None)],
        events=events,
        pause_all="Pruning",
    )

    # Where each project stands, and what a card is called
    assert get_project_state(garden) == ("Needs you", TONE_INFO) and get_project_state(shed) == ("Not active", TONE_DIM)
    assert get_project_state(ProjectView(name="P", pause="")) == ("Paused", TONE_WARN)
    assert get_project_state(ProjectView(name="P", cards=cards[2:3])) == ("Queued", TONE_DIM)
    assert get_project_state(ProjectView(name="P", cards=cards[3:])) == ("Blocked", TONE_NO)
    assert get_project_state(ProjectView(name="P")) == ("Idle", TONE_DIM)
    assert get_card_key(cards[0]) == "1" and get_card_key(cards[3]) == "c4"
    assert get_card_name(cards[0]) == "#1 Paint <the> shed" and get_card_name(cards[3]) == "Fix the gate"
    assert [card.card_id for card in list_bare_reviews(garden)] == ["c1"]

    # The figures: a card that reached Done twice counts once, and a run without a cost of its own costs nothing
    figures = get_figures(site)
    assert (figures.n_waiting, figures.n_progress, figures.n_blocked, figures.n_finished) == (2, 0, 1, 1)
    assert (figures.n_runs_today, figures.cost_today, figures.n_runs_week, figures.cost_week) == (2, 1.5, 3, 3.5)
    assert get_figures(site, shed) == Figures()

    # What needs the owner: the limit and the pause first, then the review, the question, the blocked card, the board
    items = list_attention(site)
    assert [item.label for item in items] == ["Usage limit", "Paused", "Review", "Question", "Blocked", "Board"]
    assert items[0].title == "Plus cannot run" and "1 agent(s) wait" in items[0].detail
    assert items[2].href == f"{REVIEW_PATH}{review.key}" and items[2].detail == "Garden · version 2 · presented 2 h ago"
    assert items[3].detail == "Garden · Waiting on Ada: Red? x" and items[3].href == "/project/garden/card/1"
    assert items[4].detail == "Garden · Blocked · Rake" and items[4].href == "/project/garden/card/c4"
    own = list_attention(site, garden)
    assert [item.label for item in own] == ["Review", "Question", "Blocked", "Board"]
    assert own[0].detail == "version 2 · presented 2 h ago" and list_attention(site, shed) == []
    rows = render_attention(items)
    assert 'href="/project/garden/card/1"><b>#1 Paint &lt;the&gt; shed</b>' in rows[3]
    assert '<span class="chip no">Blocked</span>Garden · Blocked · Rake' in rows[4]

    # Parts: an event shows the start of its text, safely, and a table of runs links each card
    shown = render_event(events[3], now, is_named=True)
    assert '<span class="chip">Odd kind</span><span>Garden</span><span>5 h ago</span>' in shown
    assert "<b>Bold</b> &lt;b&gt;<br>second<br>third</div>" in shown and "fourth" not in shown
    assert '<a href="/project/garden/card/c7">Card</a>' in render_event(events[0], now, is_named=False)
    table = render_runs(site.runs, now, is_named=True)
    assert "<th>Project</th>" in table and '<a href="/project/garden/card/c2">Dig the pond</a>' in table
    assert '<td class="num">30 min</td><td class="num">$1.50</td>' in table
    assert "<td>Message</td>" in table and '<span class="chip info">Running</span>' in table
    assert '<td class="num">running</td><td class="num">$0.00</td>' in table
    assert "<th>Project</th>" not in render_runs(site.runs, now, is_named=False)
    assert "<th>On</th>" not in render_runs(site.runs, now, is_named=False, has_card=False)
    assert ">Card</a>" not in render_event(events[0], now, is_named=False, has_card=False)
    assert render_runs([], now, is_named=False) == '<p class="empty">No runs.</p>'
    assert render_panel("A <b>", [], empty="None.") == (
        '<section class="panel"><h2><span>A &lt;b&gt;</span></h2><p class="empty">None.</p></section>'
    )
    assert '<a href="/x">More</a></h2><i>row</i>' in render_panel("A", ["<i>row</i>"], more=("More", "/x"))
    assert render_status(Status.BLOCKED) == '<span class="chip no">Blocked</span>' and render_status(None) == ""

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
