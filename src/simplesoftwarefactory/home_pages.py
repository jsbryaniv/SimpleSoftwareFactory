# Documentation
"""
Home Pages

The pages of the app that are about the whole platform: the home page, which says what needs the owner and how the
platform is doing, then a page that lists every project, one with everything that happened, and one with every agent.
Read-only: cards are changed on the board itself, and work is decided on the review pages (see review_pages).

The pages are a route for the platform's own web server (utils.web_pages):

    GET /home                   what needs the owner, the figures, every project, the latest events ("/" too)
    GET /projects               every project in one table
    GET /activity               the latest events and runs; `?project=SLUG` keeps one project's
    GET /team                   every agent, with its tool, model, account and what it ran

Each page is written from a SiteView (see site_views), which whoever serves the pages gathers afresh per request.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, List, Sequence
    from simplesoftwarefactory.site_views import MemberView, ProjectView, SiteView
    from simplesoftwarefactory.utils.web_pages import PageRequest, Route

# Regular imports
import html

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.page_shell import ACTIVITY_PATH, PROJECT_PATH, PROJECTS_PATH, REVIEWS_PATH, TEAM_PATH
from simplesoftwarefactory.page_shell import TONE_WARN, get_slug, render_ago, render_chip, render_cost, render_page
from simplesoftwarefactory.site_views import COLUMNS_COUNTED, EVENTS_LONG
from simplesoftwarefactory.site_views import get_card_name, get_figures, get_project_state, get_run_cost
from simplesoftwarefactory.site_views import list_attention, list_column, render_attention, render_event
from simplesoftwarefactory.site_views import render_panel, render_runs
from simplesoftwarefactory.utils.web_pages import HOME_PATH, METHOD_GET, PageReply


# ------------------------------------
# --- Constants
# ------------------------------------

# The other address of the home page, for a server where nothing else is at the root
ROOT_PATH = "/"

# How many events the home page shows, and how many events and runs the activity page shows
EVENTS_HOME = 10
EVENTS_PAGE = 150
RUNS_PAGE   = 60

# The name of the query value that keeps one project's activity
QUERY_PROJECT = "project"


# ------------------------------------
# --- Writing the pages
# ------------------------------------

# Write a tile
def render_tile(label: str, value: str, *, tone: str = "") -> str:
    """Return one figure as a tile: a small label over a large value, coloured by a tone when it has one."""
    kind = f" {tone}" if tone != "" else ""
    markup = (
        f'<div class="tile"><div class="label">{html.escape(label)}</div>'
        f'<div class="value{kind}">{value}</div></div>'
    )
    return markup


# Write one project's tile
def render_project_tile(view: ProjectView) -> str:
    """Return a project as a tile for the home page: its state, how many cards are where, and what it is on now."""

    # How many cards are where, as a bar and as words
    counts = [(len(list_column(view, status)), name, status) for status, name in COLUMNS_COUNTED]
    bar = "".join(f'<i class="{name}" style="flex: {count}"></i>' for count, name, _ in counts if count > 0)
    words = " · ".join(f"{count} {status.value.lower()}" for count, _, status in counts if count > 0)
    if not view.is_read:
        words = "Board not read yet"

    # What it is on now: the card being worked, else what waits for the owner, else what is next
    working = list_column(view, Status.IN_PROGRESS)
    queued = list_column(view, Status.TODO)
    if len(working) > 0:
        now = f"Working on {get_card_name(working[0])}"
    elif len(view.reviews_waiting) + len(list_column(view, Status.REVIEW)) > 0:
        now = "Waiting for your review"
    elif len(queued) > 0:
        now = f"Next: {get_card_name(queued[0])}"
    else:
        now = view.board_note if len(view.cards) == 0 else "Nothing to do"
    state, tone = get_project_state(view)
    markup = (
        f'<a class="proj" href="{PROJECT_PATH}{get_slug(view.name)}">'
        f'<div class="name"><span>{html.escape(view.name)}</span>{render_chip(state, tone)}</div>'
        f'<div class="bar">{bar}</div><div class="counts">{html.escape(words or "No open cards")}</div>'
        f'<div class="now">{html.escape(now)}</div></a>'
    )

    # Return output
    return markup


# Write the home page
def render_home(site: SiteView) -> str:
    """Return the home page: the figures, what needs the owner beside the latest events, then every project."""

    # The figures
    figures = get_figures(site)
    n_active = len([view for view in site.projects if view.is_active])
    parts = [
        "<h1>Home</h1>",
        f'<p class="sub">{site.now:%A, %B %-d} · {n_active} active project(s)</p>',
        '<div class="tiles">',
        render_tile("Waiting for you", str(figures.n_waiting), tone=TONE_WARN if figures.n_waiting > 0 else ""),
        render_tile("In progress", str(figures.n_progress)),
        render_tile("Finished, 7 days", str(figures.n_finished)),
        render_tile("Runs today", str(figures.n_runs_today)),
        render_tile("Cost today", render_cost(figures.cost_today)),
        render_tile("Cost, 7 days", render_cost(figures.cost_week)),
        "</div>",
    ]

    # What needs the owner, beside what happened last
    attention = render_panel(
        "Needs your attention",
        render_attention(list_attention(site)),
        empty="Nothing needs you right now.",
        more=("All reviews", REVIEWS_PATH),
    )
    events = [event for event in site.events if event.kind not in EVENTS_LONG][:EVENTS_HOME]
    activity = render_panel(
        "Recent activity",
        [render_event(event, site.now, is_named=True) for event in events],
        empty="Nothing has happened yet.",
        more=("All activity", ACTIVITY_PATH),
    )
    parts.append(f'<div class="split"><div>{attention}</div><div>{activity}</div></div>')

    # Every project
    parts.append('<h2 class="section">Projects</h2>')
    tiles = "".join(render_project_tile(view) for view in site.projects)
    parts.append(f'<div class="grid">{tiles}</div>' if tiles != "" else "<p>No projects yet.</p>")
    page = render_page("Home", parts, section=HOME_PATH)

    # Return output
    return page


# Write the page that lists the projects
def render_projects(site: SiteView) -> str:
    """Return the page with every project in one table: its state, its open cards, its manager and what it ran."""

    # One row per project
    rows: List[str] = []
    for view in site.projects:
        figures = get_figures(site, view)
        state, tone = get_project_state(view)
        managers = [member.name for member in view.members if member.role == "Manager"]
        runs = [run for run in site.runs if run.project == view.name]
        cells = [
            f'<td><a href="{PROJECT_PATH}{get_slug(view.name)}"><b>{html.escape(view.name)}</b></a></td>',
            f'<td class="tight">{render_chip(state, tone)}</td>',
            f'<td class="num">{figures.n_waiting}</td>',
            f'<td class="num">{figures.n_progress}</td>',
            f'<td class="num">{len(list_column(view, Status.TODO))}</td>',
            f'<td class="num">{figures.n_blocked}</td>',
            f'<td class="tight">{html.escape(", ".join(managers))}</td>',
            f'<td class="num">{figures.n_runs_week}</td>',
            f'<td class="num">{render_cost(figures.cost_week)}</td>',
            f'<td class="tight">{render_ago(runs[0].started_at if len(runs) > 0 else None, site.now)}</td>',
        ]
        rows.append(f"<tr>{''.join(cells)}</tr>")
    heads = (
        "<th>Project</th><th>State</th>"
        '<th class="num">For you</th><th class="num">In progress</th><th class="num">To do</th>'
        '<th class="num">Blocked</th><th>Manager</th><th class="num">Runs, 7 d</th><th class="num">Cost, 7 d</th>'
        "<th>Last run</th>"
    )
    table = f'<div class="scroll"><table class="rows"><tr>{heads}</tr>{"".join(rows)}</table></div>'
    body = table if len(rows) > 0 else '<p class="empty">No projects yet.</p>'
    parts = [
        "<h1>Projects</h1>",
        f'<p class="sub">{len(site.projects)} project(s)</p>',
        f'<section class="panel">{body}</section>',
    ]
    page = render_page("Projects", parts, section=PROJECTS_PATH)

    # Return output
    return page


# Write the page of everything that happened
def render_activity(site: SiteView, slug: str = "") -> str:
    """
    Return the page of what happened: the latest events beside the latest runs, for every project or for one.

    --- Arguments ---
    site
        The platform.
    slug
        The slug of the project to keep; empty keeps every project, and so does one no project has.
    --- Returns ---
        The page's HTML.
    """

    # Which project, if any
    names = [view.name for view in site.projects if get_slug(view.name) == slug and slug != ""]
    name = names[0] if len(names) > 0 else ""
    events = [event for event in site.events if name == "" or event.project == name][:EVENTS_PAGE]
    runs = [run for run in site.runs if name == "" or run.project == name][:RUNS_PAGE]

    # The links that choose a project
    def link(label: str, target: str, is_on: bool) -> str:
        marked = ' class="on"' if is_on else ""
        return f'<a href="{target}"{marked}>{html.escape(label)}</a>'
    tabs = [link("All projects", ACTIVITY_PATH, name == "")]
    tabs += [
        link(view.name, f"{ACTIVITY_PATH}?{QUERY_PROJECT}={get_slug(view.name)}", view.name == name)
        for view in site.projects
    ]

    # Events beside runs
    is_named = name == ""
    cost = sum(get_run_cost(run) for run in runs)
    parts = [
        "<h1>Activity</h1>",
        f'<p class="sub">{html.escape(name or "Every project")} · the last 7 days of runs and the latest events</p>',
        f'<div class="tabs">{"".join(tabs)}</div>',
        '<div class="split"><div>',
        render_panel(
            "Events",
            [render_event(event, site.now, is_named=is_named) for event in events],
            empty="Nothing has happened yet.",
        ),
        "</div><div>",
        f'<section class="panel"><h2><span>Runs</span><span>{len(runs)} shown · {render_cost(cost)}</span></h2>'
        f"{render_runs(runs, site.now, is_named=is_named)}</section>",
        "</div></div>",
    ]
    page = render_page("Activity", parts, section=ACTIVITY_PATH)

    # Return output
    return page


# Write the page of every agent
def render_team(site: SiteView) -> str:
    """Return the page of every agent: who serves all projects, then each project's team, with what each one ran."""

    # One row per agent
    def render_member(member: MemberView) -> str:
        runs = [
            run for run in site.runs
            if run.worker == member.name and (member.project == "" or run.project == member.project)
        ]
        where = "Every project"
        if member.project != "":
            where = f'<a href="{PROJECT_PATH}{get_slug(member.project)}">{html.escape(member.project)}</a>'
        account = html.escape(member.account)
        if member.limited_until is not None and member.limited_until > site.now:
            until = f"{member.limited_until.astimezone(site.now.tzinfo):%a %b %-d, %H:%M}"
            account += f" {render_chip(f'Limited until {until}', TONE_WARN)}"
        cells = [
            f"<td><b>{html.escape(member.name)}</b></td>",
            f'<td class="tight">{html.escape(member.role)}</td>',
            f"<td>{where}</td>",
            f'<td class="tight">{html.escape(member.tool)}</td>',
            f'<td class="tight">{html.escape(member.model or "Default")}</td>',
            f"<td>{account}</td>",
            f'<td class="tight">{render_ago(runs[0].started_at if len(runs) > 0 else None, site.now)}</td>',
            f'<td class="num">{len(runs)}</td>',
            f'<td class="num">{render_cost(sum(get_run_cost(run) for run in runs))}</td>',
        ]
        return f"<tr>{''.join(cells)}</tr>"
    members = [*site.staff, *(member for view in site.projects for member in view.members)]
    heads = (
        "<th>Agent</th><th>Role</th><th>Project</th><th>Tool</th><th>Model</th><th>Account</th><th>Last run</th>"
        '<th class="num">Runs, 7 d</th><th class="num">Cost, 7 d</th>'
    )
    rows = "".join(render_member(member) for member in members)
    table = f'<div class="scroll"><table class="rows"><tr>{heads}</tr>{rows}</table></div>'
    body = table if len(members) > 0 else '<p class="empty">No agents yet.</p>'
    accounts = sorted({member.account for member in members if member.account != ""})
    parts = [
        "<h1>Team</h1>",
        f'<p class="sub">{len(members)} agent(s) on {len(accounts)} account(s)</p>',
        f'<section class="panel">{body}</section>',
    ]
    page = render_page("Team", parts, section=TEAM_PATH)

    # Return output
    return page


# ------------------------------------
# --- The route
# ------------------------------------

# Build the home pages
def build_home_route(load_site: Callable[[], SiteView]) -> Route:
    """
    Return the route for the home page and the pages of every project, all activity and every agent.

    --- Arguments ---
    load_site
        Returns the platform as the pages show it, gathered afresh for each request.
    --- Returns ---
        The route, for `start_pages`. It takes the root address too, so it goes after any route that wants the root.
    """

    # Answer the home pages' own requests, and leave the rest to other routes
    def route(request: PageRequest) -> PageReply | None:
        reply = None
        if request.method != METHOD_GET:
            return reply
        if request.path in (HOME_PATH, ROOT_PATH):
            reply = PageReply(body=render_home(load_site()).encode())
        elif request.path == PROJECTS_PATH:
            reply = PageReply(body=render_projects(load_site()).encode())
        elif request.path == ACTIVITY_PATH:
            reply = PageReply(body=render_activity(load_site(), request.query.get(QUERY_PROJECT, "")).encode())
        elif request.path == TEAM_PATH:
            reply = PageReply(body=render_team(load_site()).encode())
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
    from datetime import datetime, timedelta, timezone
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.posts import KIND_MANAGER_REPLY, KIND_MOVED
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.site_views import Event, MemberView, ProjectView, SiteView
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.utils.web_pages import PageRequest

    # A platform with a project that needs the owner, one being worked, and one that is off
    now = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)
    def stamp(hours: float) -> str:
        return (now - timedelta(hours=hours)).isoformat(timespec="seconds")
    review = Review(
        key="k" * 16,
        token="t",
        project="Garden",
        card_id="c2",
        card_title="Dig the pond",
        created_at=stamp(2),
    )
    garden = ProjectView(
        name="Garden",
        cards=[
            Card(card_id="c2", title="Dig the pond", status=Status.REVIEW, number=2),
            Card(card_id="c3", title="Plant <bulbs>", status=Status.TODO, number=3),
        ],
        members=[
            MemberView(name="Gardener", role="Manager", project="Garden", tool="Claude Code", account="Max"),
            MemberView(
                name="Rake",
                role="Worker",
                project="Garden",
                tool="Qwen Code",
                model="qwen-plus",
                account="Plus",
                limited_until=now + timedelta(days=1),
            ),
        ],
        reviews=[review],
    )
    line_it = Card(card_id="p1", title="Line it", status=Status.IN_PROGRESS, number=1)
    pond = ProjectView(name="Koi Pond", cards=[line_it])
    shed = ProjectView(name="The Shed", is_active=False, board_note="Board not read yet", is_read=False)
    run = RunRecord(
        run_id=1,
        project="Garden",
        agent="qwen_code",
        card_item_id="c2",
        card_title="Dig the pond",
        session_ref=None,
        started_at=stamp(3),
        finished_at=stamp(2.5),
        outcome="done",
        summary=None,
        question=None,
        error=None,
        input_tokens=None,
        output_tokens=None,
        cost_usd=2.5,
        worker="Rake",
        own_cost_usd=2.5,
    )
    site = SiteView(
        now=now,
        projects=[garden, pond, shed],
        staff=[MemberView(name="Overseer", role="Overseer", tool="Claude Code", account="Max")],
        runs=[run],
        events=[
            Event(project="Garden", kind=KIND_MANAGER_REPLY, text="A long reply.", created_at=stamp(1)),
            Event(project="Koi Pond", kind=KIND_MOVED, text="Line it: To Do \u2192 In Progress", created_at=stamp(2)),
        ],
    )
    route = build_home_route(lambda: site)
    def get(path: str, **query: str) -> str | None:
        reply = route(PageRequest(method="GET", path=path, query=query))
        return reply.body.decode() if reply is not None else None

    # The home page: the figures, what needs the owner, the short events, and a tile per project
    home = get(HOME_PATH)
    assert home is not None and '<div class="counts">Board not read yet</div>' in home
    assert home is not None and home == get(ROOT_PATH)
    assert '<div class="label">Waiting for you</div><div class="value warn">1</div>' in home
    assert '<div class="label">Cost today</div><div class="value">$2.50</div>' in home
    assert "Monday, January 5 · 2 active project(s)" in home
    assert f'href="/review/{review.key}"><b>Dig the pond</b>' in home and "Plus cannot run" in home
    assert "Line it: To Do" in home and "A long reply." not in home
    assert 'href="/project/garden"><div class="name"><span>Garden</span>' in home
    assert '<span>Garden</span><span class="chip info">Needs you</span>' in home
    assert '<i class="review" style="flex: 1"></i><i class="todo" style="flex: 1"></i>' in home
    assert "1 review · 1 to do" in home and "Waiting for your review" in home
    assert "Working on #1 Line it" in home and "Board not read yet" in home
    assert f'<a href="{HOME_PATH}" class="on">Home</a>' in home

    # Every project in one table
    projects = get(PROJECTS_PATH)
    assert projects is not None and '<a href="/project/koi-pond"><b>Koi Pond</b></a>' in projects
    assert '<td class="tight">Gardener</td><td class="num">1</td><td class="num">$2.50</td>' in projects
    assert '<td class="tight">3 h ago</td>' in projects and '<td class="tight">never</td>' in projects

    # What happened, for every project and for one
    activity = get(ACTIVITY_PATH)
    assert activity is not None and "A long reply." in activity and "Line it: To Do" in activity
    assert "<th>Project</th>" in activity and "1 shown · $2.50" in activity
    assert f'<a href="{ACTIVITY_PATH}?project=koi-pond">Koi Pond</a>' in activity
    own = get(ACTIVITY_PATH, project="koi-pond")
    assert own is not None and "A long reply." not in own and "Line it: To Do" in own and "No runs." in own
    assert f'<a href="{ACTIVITY_PATH}?project=koi-pond" class="on">Koi Pond</a>' in own
    assert get(ACTIVITY_PATH, project="no-such") == activity

    # Every agent, with the account that cannot run marked
    team = get(TEAM_PATH)
    assert team is not None and "3 agent(s) on 2 account(s)" in team
    assert "<td><b>Overseer</b></td>" in team and "<td>Every project</td>" in team
    assert '<td class="tight">qwen-plus</td><td>Plus <span class="chip warn">Limited until Tue Jan 6, 18:00' in team
    assert '<td class="tight">3 h ago</td><td class="num">1</td><td class="num">$2.50</td>' in team
    assert '<td class="tight">Default</td>' in team

    # Anything else is left to other routes
    assert get(f"{PROJECT_PATH}garden") is None and get(REVIEWS_PATH) is None
    assert route(PageRequest(method="POST", path=HOME_PATH, query={})) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
