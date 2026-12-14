# Documentation
"""
Home Pages

The pages the owner starts from: one that says what is waiting for them and lists every project, and one per project
with what is waiting there, its board and its charter. Made to be read on a phone, and read-only: cards are changed
on the board itself, and work is decided on the review pages (see review_pages).

The pages are a route for the platform's own web server (utils.web_pages):

    GET /home               what is waiting for the owner, then every project ("/" too, when nothing else takes it)
    GET /project/SLUG       one project: what is waiting, its board and its charter

Reading a board can take seconds, so the pages never read one themselves. They show the copies on a BoardShelf, which
whoever serves the pages keeps fresh with `refresh_boards`.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from datetime import datetime
    from typing import Callable, Dict, List, Sequence
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.utils.web_pages import PageRequest, Route

# Regular imports
import re
import html
import threading
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.review_pages import LIST_PATH, REVIEW_PATH, STYLE
from simplesoftwarefactory.utils.web_pages import HOME_PATH, METHOD_GET, PageReply


# ------------------------------------
# --- Constants
# ------------------------------------

# Where one project's page is, before its slug
PROJECT_PATH = "/project/"

# The other address of the home page, for a server where nothing else is at the root
ROOT_PATH = "/"

# The columns in the order the page shows them: the owner's turn first, then the order work moves in
COLUMNS = (
    Status.REVIEW,
    Status.IN_PROGRESS,
    Status.TODO,
    Status.MERGE,
    Status.BLOCKED,
    Status.BACKLOG,
    Status.DONE,
)

# The columns that start closed, since they are long and rarely what the owner came for
COLUMNS_CLOSED = (Status.BACKLOG, Status.DONE)

# The columns counted beside a project's name on the home page
COLUMNS_COUNTED = (Status.REVIEW, Status.IN_PROGRESS, Status.TODO, Status.MERGE, Status.BLOCKED)

# The look these pages add to the review pages' own
STYLE_HOME = """
  body { display: block; }
  main.list h1 { margin: .6rem 0 .2rem; overflow-wrap: anywhere; }
  main.list .state { font-size: .9rem; color: var(--dim); margin: 0 0 .4rem; }
  main.list .paused, main.list a.item span.paused { color: var(--no); font-weight: 600; }
  main.list a.item span.paused { display: inline; }
  main.list .more { display: inline-block; margin-top: .4rem; }
  details.column { border: 1px solid var(--line); border-radius: 10px; margin-bottom: .6rem; }
  details.column > summary { padding: .7rem .9rem; font-weight: 600; cursor: pointer; }
  details.column > summary span { color: var(--dim); font-weight: 400; }
  details.card { border-top: 1px solid var(--line); padding: .6rem .9rem; }
  details.card > summary { cursor: pointer; overflow-wrap: anywhere; }
  details.card > summary .meta { display: block; font-size: .85rem; color: var(--dim); }
  .prose { overflow-wrap: anywhere; }
  main.list .prose h2 { font-size: 1.25rem; text-transform: none; letter-spacing: 0; color: inherit;
                        margin: 1.4rem 0 .4rem; }
  .prose h3 { font-size: 1.1rem; margin: 1.2rem 0 .3rem; }
  .prose h4, .prose h5, .prose h6 { font-size: 1rem; margin: 1rem 0 .3rem; }
  .prose p, .prose ul, .prose ol, .prose pre, .prose blockquote { margin: 0 0 .8rem; }
  .prose ul, .prose ol { padding-left: 1.3rem; }
  .prose code { font: .9em ui-monospace, monospace; background: var(--soft); border-radius: 4px; padding: 0 .25rem; }
  .prose pre { background: var(--soft); border-radius: 8px; padding: .7rem; overflow-x: auto; }
  .prose pre code { background: none; padding: 0; }
  .prose blockquote { border-left: 3px solid var(--line); padding-left: .8rem; color: var(--dim); }
  .prose .table { overflow-x: auto; margin: 0 0 .8rem; }
  .prose table { border-collapse: collapse; font-size: .9rem; }
  .prose th, .prose td { border: 1px solid var(--line); padding: .3rem .5rem; text-align: left; vertical-align: top; }
  .prose hr { border: 0; border-top: 1px solid var(--line); margin: 1.2rem 0; }
"""

# Both pages. Their placeholders are filled by render_page.
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__TITLE__</title>
<style>__STYLE__</style>
</head>
<body>
<main class="list">
__BODY__
</main>
</body>
</html>
"""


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
    cards
        Its cards, as last read.
    board_note
        A line on how fresh the cards are, such as "Board as of 12:41".
    board_url
        The board's own address, where cards are changed, if it has one.
    charter
        The text of its charter, or empty if it has none.
    reviews
        Its reviews that wait for the owner's decision, newest first.
    """

    name       : str
    is_active  : bool = True
    pause      : str | None = None
    cards      : List[Card] = field(default_factory=list)
    board_note : str = ""
    board_url  : str | None = None
    charter    : str = ""
    reviews    : List[Review] = field(default_factory=list)


# ------------------------------------
# --- Keeping the copies fresh
# ------------------------------------

# Read every project's board once
def refresh_boards(
        shelf: BoardShelf,
        names: Sequence[str],
        load_cards: Callable[[str], Sequence[Card]],
        *,
        now: Callable[[], datetime],
    ) -> List[str]:
    """
    Read each project's board and keep the copy on the shelf. A board that cannot be read keeps its last copy, with
    the reason beside it.

    --- Arguments ---
    shelf
        Where the copies are kept.
    names
        The projects to read, by name.
    load_cards
        Reads one project's cards from its board, by project name.
    now
        Tells the time, asked once per board as each is read.
    --- Returns ---
        One line per board that could not be read.
    """

    # Read each board, and carry on past one that fails
    lines: List[str] = []
    for name in names:
        try:
            shelf.keep(name, load_cards(name), now=now())
        except Exception as error:  # noqa: BLE001 (one board that fails must not stop the others)
            shelf.keep_problem(name, str(error))
            lines.append(f"{name}: the board could not be read: {error}")

    # Return output
    return lines


# ------------------------------------
# --- Writing the pages
# ------------------------------------

# Name a project in an address
def get_slug(name: str) -> str:
    """Return a project's name as it appears in its page's address: lowercase, with hyphens between words."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug


# Turn a line of Markdown into HTML
def render_inline(line: str) -> str:
    """Return one line as HTML, with `code`, **bold**, *italic* and [links](https://...) marked and the rest escaped."""

    # Code spans are kept as written; the rest is marked up
    pieces = re.split(r"(`[^`]+`)", html.escape(line))
    for index, piece in enumerate(pieces):
        if piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            pieces[index] = f"<code>{piece[1:-1]}</code>"
            continue
        piece = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', piece)
        piece = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", piece)
        piece = re.sub(r"(?<![*\w])\*([^*\s][^*]*)\*(?![*\w])", r"<i>\1</i>", piece)
        pieces[index] = piece
    markup = "".join(pieces)

    # Return output
    return markup


# Turn Markdown into HTML
def render_markdown(text: str) -> str:
    """
    Return a Markdown text as HTML: headings, paragraphs, lists, tables, quotes, rules and fenced code. A heading is
    shown one level lower than written, since the page has a title of its own. What is not understood is shown as
    written, and nothing in the text can add markup of its own.

    --- Arguments ---
    text
        The Markdown.
    --- Returns ---
        The HTML, safe to place in a page.
    """

    # The block being gathered: its kind and its lines
    parts: List[str] = []
    kind = ""
    held: List[str] = []

    # Write the gathered block and start afresh
    def close() -> None:
        nonlocal kind, held
        if kind == "p":
            parts.append("<p>" + " ".join(render_inline(line) for line in held) + "</p>")
        elif kind in ("ul", "ol"):
            parts.append(f"<{kind}>" + "".join(f"<li>{render_inline(line)}</li>" for line in held) + f"</{kind}>")
        elif kind == "quote":
            parts.append("<blockquote>" + " ".join(render_inline(line) for line in held) + "</blockquote>")
        elif kind == "code":
            parts.append("<pre><code>" + html.escape("\n".join(held)) + "</code></pre>")
        elif kind == "table":
            rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in held]
            has_head = len(rows) > 1 and all(re.fullmatch(r":?-{2,}:?", cell) for cell in rows[1])
            body = rows[2:] if has_head else rows
            markup = "<table>"
            if has_head:
                markup += "<tr>" + "".join(f"<th>{render_inline(cell)}</th>" for cell in rows[0]) + "</tr>"
            for row in body:
                markup += "<tr>" + "".join(f"<td>{render_inline(cell)}</td>" for cell in row) + "</tr>"
            parts.append(f'<div class="table">{markup}</table></div>')
        kind, held = "", []
        return

    # Add a line to the block of its kind, closing a block of another kind first
    def hold(line_kind: str, line: str) -> None:
        nonlocal kind
        if kind != line_kind:
            close()
            kind = line_kind
        held.append(line)
        return

    # Go through the lines
    for line in text.splitlines():
        stripped = line.strip()
        heading = re.fullmatch(r"(#{1,6})\s+(.*?)\s*#*", stripped)
        bullet = re.fullmatch(r"[-*+]\s+(.*)", stripped)
        number = re.fullmatch(r"\d+[.)]\s+(.*)", stripped)
        if kind == "code":
            if stripped.startswith("```"):
                close()
            else:
                held.append(line)
        elif stripped.startswith("```"):
            close()
            kind = "code"
        elif stripped == "":
            close()
        elif heading is not None:
            close()
            level = min(len(heading.group(1)) + 1, 6)
            parts.append(f"<h{level}>{render_inline(heading.group(2))}</h{level}>")
        elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            close()
            parts.append("<hr>")
        elif stripped.startswith("|"):
            hold("table", stripped)
        elif bullet is not None:
            hold("ul", bullet.group(1))
        elif number is not None:
            hold("ol", number.group(1))
        elif stripped.startswith(">"):
            hold("quote", stripped.lstrip("> "))
        elif kind in ("ul", "ol", "quote") and line.startswith((" ", "\t")):
            held[-1] += " " + stripped
        else:
            hold("p", stripped)
    close()
    markup = "".join(parts)

    # Return output
    return markup


# Shorten a time as a card gives it
def render_time(text: str) -> str:
    """Return a card's time for reading: an ISO time as its date, hour and minute, anything else as written."""
    match = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})", text)
    shown = f"{match.group(1)} {match.group(2)}" if match is not None else text
    return shown


# Write one card
def render_card(card: Card) -> str:
    """Return one card as HTML: its number and title, a line of what matters about it, and its text when opened."""

    # The line under the title
    facts: List[str] = []
    if card.worker is not None:
        facts.append(html.escape(card.worker))
    facts += [html.escape(label) for label in card.labels]
    facts += [f'<a href="{html.escape(pull.url, quote=True)}">PR #{pull.number}</a>' for pull in card.pulls]
    if card.start is not None:
        facts.append(f"starts {html.escape(render_time(card.start))}")
    if card.repeat is not None:
        facts.append(f"every {html.escape(card.repeat)}")
    if card.due is not None:
        facts.append(f"due {html.escape(render_time(card.due))}")
    if len(card.blockers) > 0:
        facts.append("blocked by " + ", ".join(f"#{number}" for number in card.blockers))
    meta = f'<span class="meta">{" · ".join(facts)}</span>' if len(facts) > 0 else ""

    # What opening the card shows
    inside: List[str] = []
    if card.done_when is not None:
        inside.append(f"<p><b>Done when:</b> {render_inline(card.done_when)}</p>")
    inside.append(render_markdown(card.body))
    if card.url is not None:
        inside.append(f'<p><a href="{html.escape(card.url, quote=True)}">Open the card</a></p>')
    number = f"#{card.number} " if card.number is not None else ""
    markup = (
        f'<details class="card"><summary>{number}{html.escape(card.title)}{meta}</summary>'
        f'<div class="prose">{"".join(inside)}</div></details>'
    )

    # Return output
    return markup


# Write a project's board
def render_board(cards: Sequence[Card]) -> str:
    """Return a project's cards as HTML: one block per column that has cards, the long ones closed."""

    # One block per column
    parts: List[str] = []
    for status in COLUMNS:
        column = [card for card in cards if card.status == status and card.is_open]
        if len(column) == 0:
            continue
        is_open = "" if status in COLUMNS_CLOSED else " open"
        parts.append(
            f'<details class="column"{is_open}><summary>{html.escape(status.value)} <span>{len(column)}</span>'
            f"</summary>{''.join(render_card(card) for card in column)}</details>",
        )
    markup = "".join(parts) or "<p>No cards.</p>"

    # Return output
    return markup


# List what waits for the owner in one project
def list_waiting(view: ProjectView, *, is_named: bool) -> List[str]:
    """
    Return what waits for the owner in a project as HTML items: each review to decide, then each card in Review
    that has no review of its own.

    --- Arguments ---
    view
        The project.
    is_named
        True to say the project's name on each item, for a list across projects.
    --- Returns ---
        The items, one link each.
    """

    # The reviews, then the cards in Review that no waiting review covers
    where = f"{html.escape(view.name)} · " if is_named else ""
    items = [
        f'<a class="item" href="{REVIEW_PATH}{review.key}"><b>{html.escape(review.card_title)}</b>'
        f"<span>{where}Review the slides, then approve or ask for changes</span></a>"
        for review in view.reviews
    ]
    covered = {review.card_id for review in view.reviews}
    for card in view.cards:
        if card.status != Status.REVIEW or not card.is_open or card.card_id in covered:
            continue
        address = html.escape(card.url or f"{PROJECT_PATH}{get_slug(view.name)}", quote=True)
        number = f"#{card.number} " if card.number is not None else ""
        items.append(
            f'<a class="item" href="{address}"><b>{number}{html.escape(card.title)}</b>'
            f"<span>{where}In Review on the board</span></a>",
        )

    # Return output
    return items


# Fill the page
def render_page(title: str, body: Sequence[str]) -> str:
    """Return a whole page from its title and the parts of its body."""
    page = (
        PAGE
        .replace("__STYLE__", STYLE + STYLE_HOME)
        .replace("__TITLE__", html.escape(title))
        .replace("__BODY__", "".join(body))
    )
    return page


# Write the home page
def render_home(views: Sequence[ProjectView]) -> str:
    """Return the home page: what waits for the owner across every project, then one line per project."""

    # What waits for the owner
    waiting = [item for view in views for item in list_waiting(view, is_named=True)]
    parts = ["<h1>Home</h1>", "<h2>Waiting for you</h2>"]
    parts += waiting or ["<p>Nothing is waiting for you.</p>"]
    parts.append(f'<a class="more" href="{LIST_PATH}">Every review, decided ones too</a>')

    # One line per project: whether it is being worked, and how many cards are where
    parts.append("<h2>Projects</h2>")
    for view in views:
        facts: List[str] = []
        if not view.is_active:
            facts.append("Not active")
        if view.pause is not None:
            facts.append('<span class="paused">Paused</span>')
        for status in COLUMNS_COUNTED:
            count = len([card for card in view.cards if card.status == status and card.is_open])
            if count > 0:
                facts.append(f"{count} {html.escape(status.value.lower())}")
        line = " · ".join(facts) or html.escape(view.board_note or "No open work")
        parts.append(
            f'<a class="item" href="{PROJECT_PATH}{get_slug(view.name)}"><b>{html.escape(view.name)}</b>'
            f"<span>{line}</span></a>",
        )
    if len(views) == 0:
        parts.append("<p>No projects yet.</p>")
    page = render_page("Home", parts)

    # Return output
    return page


# Write one project's page
def render_project(view: ProjectView) -> str:
    """Return one project's page: what waits for the owner there, its board and its charter."""

    # Its name and whether it is being worked
    parts = [f'<a class="back" href="{HOME_PATH}">‹ Home</a>', f"<h1>{html.escape(view.name)}</h1>"]
    if view.pause is not None:
        reason = f": {html.escape(view.pause)}" if view.pause != "" else ""
        parts.append(f'<p class="state"><span class="paused">Card work is paused</span>{reason}</p>')
    elif not view.is_active:
        parts.append('<p class="state">Not active: the platform is not working this project.</p>')

    # What waits for the owner
    parts.append("<h2>Waiting for you</h2>")
    parts += list_waiting(view, is_named=False) or ["<p>Nothing is waiting for you.</p>"]

    # Its board
    parts.append("<h2>Board</h2>")
    note = html.escape(view.board_note)
    if view.board_url is not None:
        note += f' · <a href="{html.escape(view.board_url, quote=True)}">Open the board</a>'
    parts += [f'<p class="state">{note}</p>', render_board(view.cards)]

    # Its charter
    parts.append("<h2>Charter</h2>")
    charter = render_markdown(view.charter) if view.charter.strip() != "" else "<p>This project has no charter.</p>"
    parts.append(f'<div class="prose">{charter}</div>')
    page = render_page(view.name, parts)

    # Return output
    return page


# ------------------------------------
# --- The route
# ------------------------------------

# Build the home pages
def build_home_route(list_views: Callable[[], Sequence[ProjectView]]) -> Route:
    """
    Return the route for the home page and the projects' pages.

    --- Arguments ---
    list_views
        Returns every project as the pages show it, read afresh for each request.
    --- Returns ---
        The route, for `start_pages`. It takes the root address too, so it goes after any route that wants the root.
    """

    # Answer the home pages' own requests, and leave the rest to other routes
    def route(request: PageRequest) -> PageReply | None:
        reply = None
        if request.method != METHOD_GET:
            return reply
        if request.path in (HOME_PATH, ROOT_PATH):
            reply = PageReply(body=render_home(list_views()).encode())
        elif request.path.startswith(PROJECT_PATH):
            slug = request.path[len(PROJECT_PATH):].strip("/")
            views = [view for view in list_views() if get_slug(view.name) == slug]
            if len(views) > 0:
                reply = PageReply(body=render_project(views[0]).encode())
        return reply

    # Return output
    return route


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Serves nothing and reads no board."""

    # Import test tools
    from datetime import datetime, timezone
    from simplesoftwarefactory.datatypes.cards import Card, PullRef, PullState
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.utils.web_pages import PageRequest

    # A card's time is shortened only when it is an ISO time
    assert render_time("2026-12-15T07:00:00-07:00") == "2026-12-15 07:00" and render_time("Friday") == "Friday"

    # A slug is safe in an address
    assert get_slug("Mouse Cat Dog Game") == "mouse-cat-dog-game" and get_slug("  A/B & c ") == "a-b-c"

    # Markdown becomes HTML, and markup written in it is shown, not obeyed
    text = (
        "# Charter\n\n*Status: v1.* See [the site](https://example.org/a?b=1&c=2).\n\n"
        "## Why\nOne line\nand another.\n\n"
        "- First `x*y*z`\n- Second **bold**\n  carried on\n\n1. One\n2. Two\n\n"
        "| A | B |\n|---|---|\n| 1 | <b>2</b> |\n\n"
        "```\nprint('<hi>')\n```\n\n> Quoted\n\n---\n<script>alert(1)</script>"
    )
    markup = render_markdown(text)
    assert "<h2>Charter</h2>" in markup and "<h3>Why</h3>" in markup
    assert "<i>Status: v1.</i>" in markup and '<a href="https://example.org/a?b=1&amp;c=2">the site</a>' in markup
    assert "<p>One line and another.</p>" in markup
    assert "<ul><li>First <code>x*y*z</code></li><li>Second <b>bold</b> carried on</li></ul>" in markup
    assert "<ol><li>One</li><li>Two</li></ol>" in markup
    assert "<th>A</th><th>B</th>" in markup and "<td>1</td><td>&lt;b&gt;2&lt;/b&gt;</td>" in markup
    assert "<pre><code>print(&#x27;&lt;hi&gt;&#x27;)</code></pre>" in markup
    assert "<blockquote>Quoted</blockquote><hr>" in markup
    assert "<script>" not in markup and "&lt;script&gt;" in markup
    assert render_markdown("") == "" and "javascript" not in render_inline("[x](javascript:alert(1))").split("]")[0]
    assert "<a " not in render_inline("[x](javascript:alert(1))")

    # The shelf keeps the last good reading when a board cannot be read
    shelf = BoardShelf()
    moment = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    pull = PullRef(number=7, state=PullState.OPEN, url="https://example.org/pull/7")
    cards = [
        Card(card_id="c1", title="Paint <the> shed", status=Status.REVIEW, number=1, url="https://example.org/1"),
        Card(card_id="c2", title="Dig the pond", status=Status.REVIEW, number=2, pulls=(pull,), worker="Rake"),
        Card(card_id="c3", title="Plant bulbs", status=Status.TODO, number=3, body="## Plan\n- Dig", done_when="Up"),
        Card(card_id="c4", title="Buy seeds", status=Status.DONE, number=4),
        Card(card_id="c5", title="Old idea", status=Status.TODO, number=5, is_open=False),
    ]
    def load_cards(name: str) -> List[Card]:
        if name == "Shed":
            raise RuntimeError("no such board")
        return cards
    assert shelf.get("Garden") == BoardCopy()
    lines = refresh_boards(shelf, ["Garden", "Shed"], load_cards, now=lambda: moment)
    assert lines == ["Shed: the board could not be read: no such board"]
    assert shelf.get("Garden") == BoardCopy(cards=cards, taken_at=moment)
    assert shelf.get("Shed") == BoardCopy(problem="no such board")
    shelf.keep_problem("Garden", "offline")
    assert shelf.get("Garden") == BoardCopy(cards=cards, taken_at=moment, problem="offline")

    # The pages: what waits is a review to decide, and a card in Review only when no waiting review covers it
    review = Review(key="k" * 16, token="t", project="Garden", card_id="c2", card_title="Dig the pond", worker="Rake")
    garden = ProjectView(
        name="Garden",
        pause="Out of <soil>",
        cards=cards,
        board_note="Board as of 12:00",
        board_url="https://example.org/board",
        charter="# Charter: Garden\n\nGrow things.",
        reviews=[review],
    )
    shed = ProjectView(name="The Shed", is_active=False, board_note="Board not read yet")
    route = build_home_route(lambda: [garden, shed])
    def get(path: str) -> str | None:
        reply = route(PageRequest(method="GET", path=path, query={}))
        return reply.body.decode() if reply is not None else None
    home = get(HOME_PATH)
    assert home is not None and home == get(ROOT_PATH)
    assert f'href="{REVIEW_PATH}{review.key}"' in home and "Garden · Review the slides" in home
    assert "#1 Paint &lt;the&gt; shed" in home and "Garden · In Review on the board" in home
    assert home.count("In Review on the board") == 1
    assert f'href="{PROJECT_PATH}garden"' in home and "Paused</span> · 2 review · 1 to do" in home
    assert f'href="{PROJECT_PATH}the-shed"' in home and "<span>Not active</span>" in home
    page = get(f"{PROJECT_PATH}garden")
    assert page is not None and f'href="{HOME_PATH}"' in page
    assert "Card work is paused</span>: Out of &lt;soil&gt;" in page
    assert "Board as of 12:00" in page and '<a href="https://example.org/board">Open the board</a>' in page
    assert 'open><summary>Review <span>2</span>' in page and 'open><summary>To Do <span>1</span>' in page
    assert '<details class="column"><summary>Done <span>1</span>' in page and "Old idea" not in page
    assert 'Rake · <a href="https://example.org/pull/7">PR #7</a>' in page
    assert "<b>Done when:</b> Up" in page and "<h3>Plan</h3><ul><li>Dig</li></ul>" in page
    assert "<h2>Charter: Garden</h2><p>Grow things.</p>" in page
    other = get(f"{PROJECT_PATH}the-shed/")
    assert other is not None and "Not active" in other and "No cards." in other and "has no charter" in other

    # Anything else is left to other routes
    assert get(f"{PROJECT_PATH}pond") is None and get("/reviews") is None
    assert route(PageRequest(method="POST", path=HOME_PATH, query={})) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
