# Documentation
"""
Project Pages

The pages of the app that are about one project: the project's own page, with a tab each for its overview, board,
team, charter, activity and reviews, and a page per card, which ties together the card's text, its pull requests, the
runs on it and every version of its review. Read-only: cards are changed on the board itself, and work is decided on
the review pages (see review_pages).

The pages are a route for the platform's own web server (utils.web_pages):

    GET /project/SLUG               one project; `?tab=NAME` opens one of TABS, the overview otherwise
    GET /project/SLUG/card/KEY      one card, named by its number or by the board's own ID of it

Each page is written from a SiteView (see site_views), which whoever serves the pages gathers afresh per request.
What only these pages need is read when they are asked for: a charter, a card's runs, the versions of its review.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, List, Sequence
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.site_views import ProjectView, SiteView
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.utils.web_pages import PageRequest, Route

# Regular imports
import html

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.page_shell import ACTIVITY_PATH, PROJECT_PATH, PROJECTS_PATH, REVIEW_PATH, TONE_INFO
from simplesoftwarefactory.page_shell import TONE_WARN, get_card_path, get_slug, render_ago, render_chip, render_cost
from simplesoftwarefactory.page_shell import render_inline, render_markdown, render_page, render_time
from simplesoftwarefactory.review_decks import DECISION_APPROVE, DECISION_REVISE
from simplesoftwarefactory.site_views import COLUMNS, EVENTS_LONG, MemberView
from simplesoftwarefactory.site_views import get_card_key, get_card_name, get_figures, get_project_state, get_run_cost
from simplesoftwarefactory.site_views import list_attention, list_column, render_attention, render_event
from simplesoftwarefactory.site_views import render_panel, render_runs, render_status
from simplesoftwarefactory.utils.web_pages import METHOD_GET, PageReply


# ------------------------------------
# --- Constants
# ------------------------------------

# The tabs of a project's page, in order, each with its name. The first is the one a bare address opens.
TAB_OVERVIEW = "overview"
TAB_BOARD    = "board"
TAB_TEAM     = "team"
TAB_CHARTER  = "charter"
TAB_ACTIVITY = "activity"
TAB_REVIEWS  = "reviews"
TABS = (
    (TAB_OVERVIEW, "Overview"),
    (TAB_BOARD, "Board"),
    (TAB_TEAM, "Team"),
    (TAB_CHARTER, "Charter"),
    (TAB_ACTIVITY, "Activity"),
    (TAB_REVIEWS, "Reviews"),
)

# The name of the query value that opens a tab, and the part of a card's address before its key
QUERY_TAB = "tab"
CARD_PART = "/card/"

# How many cards, events and runs the short lists show
NEXT_CARDS      = 5
EVENTS_OVERVIEW = 8
EVENTS_TAB      = 60
RUNS_TAB        = 60

# What a review's standing is called, with the tone of its chip
REVIEW_STATES = {
    DECISION_APPROVE : ("Approved", "yes"),
    DECISION_REVISE  : ("Sent back for changes", TONE_WARN),
    ""               : ("Waiting for you", TONE_INFO),
}


# ------------------------------------
# --- Parts of the pages
# ------------------------------------

# Write the facts of a card
def list_card_facts(card: Card) -> List[str]:
    """Return what matters about a card besides its text, as short pieces of HTML: who, its labels, its dates."""
    facts: List[str] = []
    if card.worker is not None:
        facts.append(html.escape(card.worker))
    facts += [html.escape(label) for label in card.labels]
    facts += [f"PR #{pull.number}" for pull in card.pulls]
    if card.start is not None:
        facts.append(f"starts {html.escape(render_time(card.start))}")
    if card.repeat is not None:
        facts.append(f"every {html.escape(card.repeat)}")
    if card.due is not None:
        facts.append(f"due {html.escape(render_time(card.due))}")
    if len(card.blockers) > 0:
        facts.append("blocked by " + ", ".join(f"#{number}" for number in card.blockers))
    return facts


# Write one card as a row
def render_card_row(view: ProjectView, card: Card) -> str:
    """Return a card as a row for a panel, linked to its page."""
    facts = " · ".join(list_card_facts(card))
    markup = (
        f'<a class="item" href="{get_card_path(view.name, get_card_key(card))}">'
        f"<b>{html.escape(get_card_name(card))}</b><span>{facts}</span></a>"
    )
    return markup


# Write a project's board
def render_board(view: ProjectView) -> str:
    """
    Return a project's open cards as columns, each card linked to its page. A column without cards is left out. A
    board that has never been read says so, rather than showing no cards.
    """

    # A board not read yet has no cards to show, so it is not called empty
    if not view.is_read:
        return '<p class="empty">The board has not been read yet.</p>'

    # One column per status that has cards
    columns: List[str] = []
    for status in COLUMNS:
        cards = list_column(view, status)
        if len(cards) == 0:
            continue
        tiles: List[str] = []
        for card in cards:
            number = f'<span class="num">#{card.number}</span> ' if card.number is not None else ""
            facts = " · ".join(list_card_facts(card))
            meta = f'<span class="meta">{facts}</span>' if facts != "" else ""
            tiles.append(
                f'<a class="card" href="{get_card_path(view.name, get_card_key(card))}">'
                f"{number}{html.escape(card.title)}{meta}</a>",
            )
        columns.append(
            f'<div class="column"><h3><span>{html.escape(status.value)}</span><span>{len(cards)}</span></h3>'
            f'<div class="stack">{"".join(tiles)}</div></div>',
        )
    markup = f'<div class="board">{"".join(columns)}</div>' if len(columns) > 0 else '<p class="empty">No cards.</p>'

    # Return output
    return markup


# Write one review as a row
def render_review_row(review: Review, site: SiteView, *, version: int = 0) -> str:
    """
    Return a review as a row for a panel, linked to its page.

    --- Arguments ---
    review
        The review, or one version of it.
    site
        The platform, for the current time.
    version
        Which version this is, to name it and link to it by number. Zero names the card and links to the latest.
    --- Returns ---
        The row's HTML.
    """
    name, tone = REVIEW_STATES.get(review.decision, (review.decision, ""))
    title = f"Version {version}" if version > 0 else review.card_title
    address = f"{REVIEW_PATH}{review.key}" + (f"?version={version}" if version > 0 else "")
    when = render_ago(review.decided_at or review.created_at, site.now)
    words = html.escape(review.headline) if version > 0 else f"{review.version} version(s)"
    markup = (
        f'<a class="item" href="{address}"><b>{html.escape(title)}</b>'
        f"<span>{render_chip(name, tone)}{when} · {words}</span></a>"
    )
    return markup


# ------------------------------------
# --- Writing the pages
# ------------------------------------

# Write the top of a project's page
def render_project_head(site: SiteView, view: ProjectView, tab: str) -> List[str]:
    """Return what stands above a project's tabs, and the tabs: where it is, its name and state, and its links."""

    # Its name, its state, and where its repo and board are
    state, tone = get_project_state(view)
    links: List[str] = []
    if view.repo_url is not None:
        links.append(f'<a href="{html.escape(view.repo_url, quote=True)}">Repository</a>')
    if view.board_url is not None:
        links.append(f'<a href="{html.escape(view.board_url, quote=True)}">Board, to change cards</a>')
    links.append(html.escape(view.board_note))
    if view.pause is not None:
        links.append("Card work is paused" + (f": {html.escape(view.pause)}" if view.pause != "" else ""))
    elif not view.is_active:
        links.append("Not active: the platform is not working this project")

    # The tabs, with how many things are behind those that count
    address = f"{PROJECT_PATH}{get_slug(view.name)}"
    counts = {
        TAB_BOARD   : len([card for card in view.cards if card.is_open and card.status != Status.DONE]),
        TAB_TEAM    : len(view.members),
        TAB_REVIEWS : len(view.reviews),
    }
    tabs: List[str] = []
    for key, name in TABS:
        marked = ' class="on"' if key == tab else ""
        count = f'<span class="n">{counts[key]}</span>' if key in counts else ""
        target = address if key == TAB_OVERVIEW else f"{address}?{QUERY_TAB}={key}"
        tabs.append(f'<a href="{target}"{marked}>{name}{count}</a>')
    parts = [
        f'<div class="crumbs"><a href="{PROJECTS_PATH}">Projects</a> / {html.escape(view.name)}</div>',
        f"<h1>{html.escape(view.name)}{render_chip(state, tone)}</h1>",
        f'<p class="sub">{" · ".join(link for link in links if link != "")}</p>',
        f'<div class="tabs">{"".join(tabs)}</div>',
    ]

    # Return output
    return parts


# One worker's session on the team tab: the owner's hold, or the button to take it, and the line to resume it by hand
def render_session(view: ProjectView, member: MemberView) -> str:
    """
    Return the session cell of a worker whose session the owner can take: the button to open it in VS Code, or, while
    the owner has it, since when and the button to hand it back. The resume line is always there to copy, so a phone
    can use it too. Other agents get nothing.
    """

    # Only a worker whose session can be taken has a cell
    if not member.can_hand_over:
        return ""
    project = html.escape(view.name, quote=True)
    worker = html.escape(member.name, quote=True)

    # Held: since when, and whether it has been out for more than a day; or open to take
    parts: List[str] = []
    if member.hold_since != "":
        since = html.escape(member.hold_since[:16].replace("T", " "))
        text = f"With the owner since {since} UTC"
        if member.hold_is_long:
            text += " " + render_chip("Over a day", TONE_WARN)
        parts.append(text)
        parts.append(f'<button type="button" class="owner" data-action="hand-back" '
                     f'data-project="{project}" data-worker="{worker}">Hand back</button>')
    else:
        parts.append(f'<button type="button" class="owner" data-action="open" '
                     f'data-project="{project}" data-worker="{worker}">Open in VS Code</button>')

    # The line to resume the live session by hand, and where the page reports what the button did
    if member.resume_line != "":
        parts.append(f'<code class="resume">{html.escape(member.resume_line)}</code>')
    parts.append('<span class="owner-note"></span>')

    # Return output
    return "<br>".join(parts)


# The script behind the session buttons: it asks this machine to take or give back the session, and follows the VS Code
# link it gets back. From another machine the reply says to open the page on the machine itself.
OWNER_SCRIPT = """<script>
  for (const button of document.querySelectorAll("button.owner")) {
    button.addEventListener("click", async () => {
      const note = button.closest("td").querySelector(".owner-note");
      note.textContent = "Working…";
      let reply;
      try {
        const response = await fetch("/api/owner/" + button.dataset.action, {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({project: button.dataset.project, worker: button.dataset.worker}),
        });
        reply = await response.json();
      } catch (error) {
        note.textContent = "The platform did not answer.";
        return;
      }
      note.textContent = reply.lines.join(" ");
      if (reply.ok && reply.link) {
        window.location.href = reply.link;
      }
      if (reply.ok) {
        setTimeout(() => window.location.reload(), 2000);
      }
    });
  }
</script>"""


# Write one project's page
def render_project(site: SiteView, view: ProjectView, tab: str = TAB_OVERVIEW, charter: str = "") -> str:
    """
    Return one project's page with one of its tabs open.

    --- Arguments ---
    site
        The platform.
    view
        The project.
    tab
        Which of TABS is open. One that is not a tab opens the overview.
    charter
        The text of the project's charter, which only the charter's tab shows.
    --- Returns ---
        The page's HTML.
    """

    # Validate inputs
    tab = tab if tab in [key for key, _ in TABS] else TAB_OVERVIEW
    parts = render_project_head(site, view, tab)
    events = [event for event in site.events if event.project == view.name]
    runs = [run for run in site.runs if run.project == view.name]

    # The overview: the figures, what needs the owner and what is being worked, beside what happened last
    if tab == TAB_OVERVIEW:
        figures = get_figures(site, view)
        def tile(label: str, value: str) -> str:
            return f'<div class="tile"><div class="label">{label}</div><div class="value">{value}</div></div>'
        tiles = [
            tile("Waiting for you", str(figures.n_waiting)),
            tile("In progress", str(figures.n_progress)),
            tile("Finished, 7 days", str(figures.n_finished)),
            tile("Runs, 7 days", str(figures.n_runs_week)),
            tile("Cost, 7 days", render_cost(figures.cost_week)),
        ]
        working = [render_card_row(view, card) for card in list_column(view, Status.IN_PROGRESS)]
        queued = list_column(view, Status.TODO)
        more = (f"All {len(queued)} on the board", f"{PROJECT_PATH}{get_slug(view.name)}?{QUERY_TAB}={TAB_BOARD}")
        short = [event for event in events if event.kind not in EVENTS_LONG][:EVENTS_OVERVIEW]
        parts += [
            f'<div class="tiles">{"".join(tiles)}</div>',
            '<div class="split"><div>',
            render_panel(
                "Needs your attention",
                render_attention(list_attention(site, view)),
                empty="Nothing needs you here.",
            ),
            render_panel("In progress", working, empty="No card is being worked."),
            render_panel(
                "Next up",
                [render_card_row(view, card) for card in queued[:NEXT_CARDS]],
                empty="Nothing waits in To Do.",
                more=more if len(queued) > NEXT_CARDS else None,
            ),
            "</div><div>",
            render_panel(
                "Recent activity",
                [render_event(event, site.now, is_named=False) for event in short],
                empty="Nothing has happened yet.",
                more=("All activity", f"{PROJECT_PATH}{get_slug(view.name)}?{QUERY_TAB}={TAB_ACTIVITY}"),
            ),
            "</div></div>",
        ]

    # The board
    elif tab == TAB_BOARD:
        parts.append(render_board(view))

    # The team: who works here, on what, and what each one ran
    elif tab == TAB_TEAM:
        rows: List[str] = []
        for member in view.members:
            own = [run for run in runs if run.worker == member.name]
            account = html.escape(member.account)
            if member.limited_until is not None and member.limited_until > site.now:
                until = f"{member.limited_until.astimezone(site.now.tzinfo):%a %b %-d, %H:%M}"
                account += f" {render_chip(f'Limited until {until}', TONE_WARN)}"
            cells = [
                f"<td><b>{html.escape(member.name)}</b></td>",
                f'<td class="tight">{html.escape(member.role)}</td>',
                f'<td class="tight">{html.escape(member.tool)}</td>',
                f'<td class="tight">{html.escape(member.model or "Default")}</td>',
                f"<td>{account}</td>",
                f"<td>{html.escape(member.scope)}</td>",
                f'<td class="tight">{render_ago(own[0].started_at if len(own) > 0 else None, site.now)}</td>',
                f'<td class="num">{len(own)}</td>',
                f'<td class="num">{render_cost(sum(get_run_cost(run) for run in own))}</td>',
                f"<td>{render_session(view, member)}</td>",
            ]
            rows.append(f"<tr>{''.join(cells)}</tr>")
        heads = (
            "<th>Agent</th><th>Role</th><th>Tool</th><th>Model</th><th>Account</th><th>What it is for</th>"
            '<th>Last run</th><th class="num">Runs, 7 d</th><th class="num">Cost, 7 d</th><th>Session</th>'
        )
        table = f'<div class="scroll"><table class="rows"><tr>{heads}</tr>{"".join(rows)}</table></div>'
        cap = f"Each worker may start {view.daily_cap} card(s) a day." if view.daily_cap > 0 else ""
        parts += [
            f'<section class="panel">{table if len(rows) > 0 else """<p class="empty">No agents.</p>"""}</section>',
            f'<p class="sub">{cap}</p>',
        ]
        if any(member.can_hand_over for member in view.members):
            parts.append(OWNER_SCRIPT)

    # The charter
    elif tab == TAB_CHARTER:
        text = render_markdown(charter) if charter.strip() != "" else "<p>This project has no charter.</p>"
        parts.append(f'<section class="panel"><div class="pad prose">{text}</div></section>')

    # The activity: this project's events beside its runs
    elif tab == TAB_ACTIVITY:
        cost = sum(get_run_cost(run) for run in runs[:RUNS_TAB])
        parts += [
            '<div class="split"><div>',
            render_panel(
                "Events",
                [render_event(event, site.now, is_named=False) for event in events[:EVENTS_TAB]],
                empty="Nothing has happened yet.",
                more=("Every project", ACTIVITY_PATH),
            ),
            "</div><div>",
            f'<section class="panel"><h2><span>Runs, 7 days</span><span>{len(runs[:RUNS_TAB])} shown · '
            f"{render_cost(cost)}</span></h2>{render_runs(runs[:RUNS_TAB], site.now, is_named=False)}</section>",
            "</div></div>",
        ]

    # The reviews: each card's, with where it stands
    else:
        parts.append(render_panel(
            "Reviews",
            [render_review_row(review, site) for review in view.reviews],
            empty="No work of this project has been presented yet.",
        ))
    page = render_page(view.name, parts, section=PROJECTS_PATH)

    # Return output
    return page


# Write one card's page
def render_card_page(
        site: SiteView,
        view: ProjectView,
        card: Card,
        *,
        runs: Sequence[RunRecord] = (),
        versions: Sequence[Review] = (),
    ) -> str:
    """
    Return one card's page: its text, beside every version of its review, its pull requests, the runs on it and what
    happened to it.

    --- Arguments ---
    site
        The platform.
    view
        The card's project.
    card
        The card, as last read.
    runs
        The runs on the card, newest first.
    versions
        Every version of the card's review, oldest first.
    --- Returns ---
        The page's HTML.
    """

    # Where it is, what it is called, and what matters about it
    address = f"{PROJECT_PATH}{get_slug(view.name)}"
    facts = [render_status(card.status) if card.is_open else render_chip("Closed")]
    facts += [render_chip(card.worker)] if card.worker is not None else []
    facts += [render_chip(label) for label in card.labels]
    facts += [f"<span>{fact}</span>" for fact in list_card_facts(card) if fact.startswith(("starts", "every", "due"))]
    if len(card.blockers) > 0:
        facts.append("<span>blocked by " + ", ".join(
            f'<a href="{get_card_path(view.name, str(number))}">#{number}</a>' for number in card.blockers
        ) + "</span>")
    if card.url is not None:
        facts.append(f'<a href="{html.escape(card.url, quote=True)}">Open on the board</a>')
    parts = [
        f'<div class="crumbs"><a href="{PROJECTS_PATH}">Projects</a> / <a href="{address}">{html.escape(view.name)}'
        f'</a> / <a href="{address}?{QUERY_TAB}={TAB_BOARD}">Board</a></div>',
        f"<h1>{html.escape(get_card_name(card))}</h1>",
        f'<div class="facts">{"".join(facts)}</div>',
        '<div class="split"><div>',
    ]

    # Its text
    inside = []
    if card.done_when is not None and card.done_when.strip() != "":
        inside.append(f"<p><b>Done when:</b> {render_inline(card.done_when)}</p>")
    inside.append(render_markdown(card.body) or "<p>This card has no text.</p>")
    parts.append(
        f'<section class="panel"><h2><span>The card</span></h2><div class="pad prose">{"".join(inside)}</div>'
        "</section>",
    )
    parts.append(
        f'<section class="panel"><h2><span>Runs</span><span>{len(runs)} · '
        f"{render_cost(sum(get_run_cost(run) for run in runs))}</span></h2>"
        f"{render_runs(runs, site.now, is_named=False, has_card=False)}</section>",
    )
    parts.append("</div><div>")

    # Every version of its review, newest first, its pull requests, and what happened to it
    numbered = list(enumerate(versions, start=1))
    parts.append(render_panel(
        "Review",
        [render_review_row(review, site, version=number) for number, review in reversed(numbered)],
        empty="This card has not been presented to you.",
    ))
    pulls = [
        f'<a class="item" href="{html.escape(pull.url, quote=True)}"><b>Pull request #{pull.number}</b>'
        f"<span>{html.escape(pull.state.value.capitalize())}</span></a>"
        for pull in card.pulls
    ]
    parts.append(render_panel("Pull requests", pulls, empty="This card has no pull request."))
    events = [event for event in site.events if event.project == view.name and event.card_id == card.card_id]
    parts.append(render_panel(
        "What happened",
        [render_event(event, site.now, is_named=False, has_card=False) for event in events],
        empty="Nothing recent.",
    ))
    parts.append("</div></div>")
    page = render_page(get_card_name(card), parts, section=PROJECTS_PATH)

    # Return output
    return page


# ------------------------------------
# --- The route
# ------------------------------------

# Build the project pages
def build_project_route(
        load_site: Callable[[], SiteView],
        *,
        read_charter: Callable[[str], str],
        list_card_runs: Callable[[str, str], Sequence[RunRecord]],
        list_card_reviews: Callable[[str, str], Sequence[Review]],
    ) -> Route:
    """
    Return the route for the pages of one project and of one card.

    --- Arguments ---
    load_site
        Returns the platform as the pages show it, gathered afresh for each request.
    read_charter
        Returns the text of a project's charter, by project name; empty for none.
    list_card_runs
        Returns the runs on a card, newest first, by project name and the board's own ID of the card.
    list_card_reviews
        Returns every version of a card's review, oldest first, by the same two.
    --- Returns ---
        The route, for `start_pages`.
    """

    # Answer the project pages' own requests, and leave the rest to other routes
    def route(request: PageRequest) -> PageReply | None:
        if request.method != METHOD_GET or not request.path.startswith(PROJECT_PATH):
            return None
        slug, _, key = request.path[len(PROJECT_PATH):].strip("/").partition(CARD_PART.strip("/"))
        slug, key = slug.strip("/"), key.strip("/")
        site = load_site()
        views = [view for view in site.projects if get_slug(view.name) == slug]
        if len(views) == 0:
            return None
        view = views[0]
        if CARD_PART not in request.path:
            tab = request.query.get(QUERY_TAB, TAB_OVERVIEW)
            charter = read_charter(view.name) if tab == TAB_CHARTER else ""
            return PageReply(body=render_project(site, view, tab, charter).encode())
        cards = [card for card in view.cards if key != "" and key in (str(card.number), card.card_id)]
        if len(cards) == 0:
            return None
        card = cards[0]
        page = render_card_page(
            site,
            view,
            card,
            runs=list_card_runs(view.name, card.card_id),
            versions=list_card_reviews(view.name, card.card_id),
        )
        return PageReply(body=page.encode())

    # Return output
    return route


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Serves nothing and reads no board."""

    # Import test tools
    from datetime import datetime, timedelta, timezone
    from simplesoftwarefactory.datatypes.cards import Card, PullRef, PullState
    from simplesoftwarefactory.posts import KIND_MOVED
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.site_views import Event, MemberView, ProjectView, SiteView
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.utils.web_pages import PageRequest

    # A project with cards in several columns, a team, a review in two versions, a run and an event
    now = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)
    def stamp(hours: float) -> str:
        return (now - timedelta(hours=hours)).isoformat(timespec="seconds")
    pull = PullRef(number=7, state=PullState.OPEN, url="https://example.org/pull/7")
    cards = [
        Card(
            card_id="c2",
            title="Dig the <pond>",
            status=Status.REVIEW,
            number=2,
            pulls=(pull,),
            worker="Rake",
            body="## Plan\n- Dig",
            done_when="It holds water",
            url="https://example.org/2",
            blockers=(3,),
        ),
        Card(card_id="c3", title="Plant bulbs", status=Status.TODO, number=3),
        Card(card_id="c4", title="Buy seeds", status=Status.DONE, number=4),
        Card(card_id="c5", title="Old idea", status=Status.TODO, number=5, is_open=False),
        Card(card_id="draft-6", title="A draft", status=Status.IN_PROGRESS),
    ]
    first = Review(
        key="a" * 16,
        token="t",
        project="Garden",
        card_id="c2",
        card_title="Dig the <pond>",
        headline="Dug it.",
        decision=DECISION_REVISE,
        created_at=stamp(30),
        decided_at=stamp(20),
    )
    second = Review(
        key="b" * 16,
        token="t",
        project="Garden",
        card_id="c2",
        card_title="Dig the <pond>",
        version=2,
        headline="Dug it deeper.",
        created_at=stamp(2),
    )
    garden = ProjectView(
        name="Garden",
        pause="Out of <soil>",
        daily_cap=3,
        cards=cards,
        board_note="Board as of 12:00",
        board_url="https://example.org/board",
        repo_url="https://example.org/repo",
        members=[
            MemberView(name="Gardener", role="Manager", project="Garden", tool="Claude Code", account="Max"),
            MemberView(name="Rake", role="Worker", project="Garden", tool="Qwen Code", account="Plus", scope="Digs."),
        ],
        reviews=[second],
    )
    run = RunRecord(
        run_id=1,
        project="Garden",
        agent="qwen_code",
        card_item_id="c2",
        card_title="Dig the <pond>",
        session_ref=None,
        started_at=stamp(3),
        finished_at=stamp(2.5),
        outcome="done",
        summary=None,
        question=None,
        error=None,
        input_tokens=None,
        output_tokens=None,
        cost_usd=1.25,
        worker="Rake",
        own_cost_usd=1.25,
    )
    site = SiteView(
        now=now,
        projects=[garden, ProjectView(name="The Shed", is_active=False)],
        runs=[run],
        events=[
            Event(
                project="Garden",
                kind=KIND_MOVED,
                text="Dig: In Progress \u2192 Review",
                created_at=stamp(2),
                card_id="c2",
            ),
        ],
    )
    asked: List[str] = []
    def read_charter(name: str) -> str:
        asked.append(name)
        return "# Charter: Garden\n\nGrow things."
    route = build_project_route(
        lambda: site,
        read_charter=read_charter,
        list_card_runs=lambda project, card_id: [run] if card_id == "c2" else [],
        list_card_reviews=lambda project, card_id: [first, second] if card_id == "c2" else [],
    )
    def get(path: str, **query: str) -> str | None:
        reply = route(PageRequest(method="GET", path=path, query=query))
        return reply.body.decode() if reply is not None else None

    # The overview: the head with its links and tabs, the figures, what needs the owner, what is worked and next
    page = get(f"{PROJECT_PATH}garden")
    assert page is not None and asked == []
    assert '<h1>Garden<span class="chip warn">Paused</span></h1>' in page
    assert '<a href="https://example.org/repo">Repository</a>' in page and "Board as of 12:00" in page
    assert "Card work is paused: Out of &lt;soil&gt;" in page
    assert '<a href="/project/garden" class="on">Overview</a>' in page
    assert '<a href="/project/garden?tab=board">Board<span class="n">3</span></a>' in page
    assert '<div class="label">Cost, 7 days</div><div class="value">$1.25</div>' in page
    assert f'href="/review/{second.key}"><b>Dig the &lt;pond&gt;</b>' in page
    assert 'href="/project/garden/card/draft-6"><b>A draft</b>' in page
    assert 'href="/project/garden/card/3"><b>#3 Plant bulbs</b>' in page and "Dig: In Progress" in page

    # The board: a column per status with cards, each card linked, and nothing that is closed
    board = get(f"{PROJECT_PATH}garden", tab=TAB_BOARD)
    assert board is not None and "<h3><span>Review</span><span>1</span></h3>" in board
    assert '<a class="card" href="/project/garden/card/2"><span class="num">#2</span> Dig the &lt;pond&gt;' in board
    assert '<span class="meta">Rake · PR #7 · blocked by #3</span>' in board
    assert "<h3><span>Done</span><span>1</span></h3>" in board and "Old idea" not in board
    assert get(f"{PROJECT_PATH}the-shed", tab=TAB_BOARD).count("No cards.") == 1  # type: ignore[union-attr]

    # A board never read says so, and does not claim to be empty
    unread_board = render_board(ProjectView(name="The Shed", is_read=False))
    assert "The board has not been read yet." in unread_board and "No cards" not in unread_board

    # The team, the charter (read only for its tab), the activity and the reviews
    team = get(f"{PROJECT_PATH}garden/", tab=TAB_TEAM)
    assert team is not None and "<td>Digs.</td>" in team and "Each worker may start 3 card(s) a day." in team
    assert '<td class="tight">3 h ago</td><td class="num">1</td><td class="num">$1.25</td>' in team

    # A worker the owner can take: the button to take it and the line to resume by hand; held: since when, the button
    # to hand it back, and a day's warning once it has been out that long; a manager has no cell
    owned = ProjectView(name="Garden")
    free = MemberView(name="Rake", role="Worker", project="Garden", tool="Claude Code", can_hand_over=True,
                      resume_line="cd /w && claude --resume s-1")
    free_cell = render_session(owned, free)
    assert 'data-action="open"' in free_cell and "Open in VS Code" in free_cell and "claude --resume s-1" in free_cell
    long_held = MemberView(name="Rake", role="Worker", project="Garden", tool="Claude Code", can_hand_over=True,
                           hold_since="2026-12-29T10:00:00+00:00", hold_is_long=True)
    held_cell = render_session(owned, long_held)
    assert "With the owner since 2026-12-29 10:00 UTC" in held_cell and 'data-action="hand-back"' in held_cell
    assert "Over a day" in held_cell and 'data-action="open"' not in held_cell
    manager = MemberView(name="Gardener", role="Manager", project="Garden", tool="Claude Code")
    assert render_session(owned, manager) == ""
    assert OWNER_SCRIPT.startswith("<script>") and "/api/owner/" in OWNER_SCRIPT
    charter = get(f"{PROJECT_PATH}garden", tab=TAB_CHARTER)
    assert charter is not None and "<h2>Charter: Garden</h2><p>Grow things.</p>" in charter and asked == ["Garden"]
    activity = get(f"{PROJECT_PATH}garden", tab=TAB_ACTIVITY)
    assert activity is not None and "1 shown · $1.25" in activity and "Dig: In Progress" in activity
    reviews = get(f"{PROJECT_PATH}garden", tab=TAB_REVIEWS)
    assert reviews is not None and '<span class="chip info">Waiting for you</span>2 h ago · 2 version(s)' in reviews
    assert get(f"{PROJECT_PATH}garden", tab="no-such-tab") == page

    # A card's page, by its number or by its ID: its text, both versions of its review, its pull request and its run
    card = get(f"{PROJECT_PATH}garden/card/2")
    assert card is not None and card == get(f"{PROJECT_PATH}garden/card/c2")
    assert "<h1>#2 Dig the &lt;pond&gt;</h1>" in card and '<span class="chip info">Review</span>' in card
    assert '<a href="/project/garden?tab=board">Board</a>' in card
    assert "<b>Done when:</b> It holds water" in card and "<h3>Plan</h3><ul><li>Dig</li></ul>" in card
    assert 'blocked by <a href="/project/garden/card/3">#3</a>' in card
    assert '<a href="https://example.org/2">Open on the board</a>' in card
    assert card.index("Version 2") < card.index("Version 1")
    assert f'href="/review/{second.key}?version=2"><b>Version 2</b>' in card and "Dug it deeper." in card
    assert '<span class="chip warn">Sent back for changes</span>20 h ago · Dug it.' in card
    assert '<a class="item" href="https://example.org/pull/7"><b>Pull request #7</b><span>Open</span>' in card
    assert "<span>1 · $1.25</span>" in card and "Dig: In Progress" in card
    bare = get(f"{PROJECT_PATH}garden/card/3")
    assert bare is not None and "has not been presented" in bare and "no pull request" in bare and "No runs." in bare
    assert "This card has no text." in bare

    # Anything else is left to other routes
    assert get(f"{PROJECT_PATH}pond") is None and get(f"{PROJECT_PATH}garden/card/99") is None
    assert get(f"{PROJECT_PATH}garden/card/") is None and get("/home") is None
    assert route(PageRequest(method="POST", path=f"{PROJECT_PATH}garden", query={})) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
