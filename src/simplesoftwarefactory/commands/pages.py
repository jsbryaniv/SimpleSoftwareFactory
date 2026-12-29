# Documentation
"""
Pages Command

Serves the platform's own pages, until stopped: the app (the home page, a page per project and per card, all
activity and every agent), the pages the owner reviews finished work on, and the web board's page when the board is
the web one. With the web chat, the chat command serves
these beside its own page and this command is not needed. It listens where config.toml's [web] table says (this
machine only, port 8765, unless set), and asks for WEB_PASSWORD when the .env has one.

Usage:
    python -m simplesoftwarefactory.commands.pages
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path
    from typing import Callable, Dict, List, Sequence, Tuple
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.state.runs import RunRecord
    from simplesoftwarefactory.utils.web_pages import Route

# Regular imports
import os
import time
import argparse
import threading
import subprocess
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from functools import partial

# Local imports
from simplesoftwarefactory.registry import ONLY_VARIABLE, load_registry
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE
from simplesoftwarefactory.projects import CHARTER_RELATIVE, get_charter_path, get_project_repo
from simplesoftwarefactory.utils.web_pages import DEFAULT_HOST, DEFAULT_PORT, OPTION_HOST, OPTION_PORT
from simplesoftwarefactory.utils.web_pages import get_pages_url, start_pages
from simplesoftwarefactory.utils.web_pages import HOME_PATH
from simplesoftwarefactory.settings import OPTION_TOKEN, get_board_source, get_forge_host, load_settings
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.state.alerts import list_alerts
from simplesoftwarefactory.state.holds import PAUSE_ALL, get_usage_limit, list_pauses
from simplesoftwarefactory.state.owner_sessions import get_owner_hold, is_hold_stale
from simplesoftwarefactory.state.sessions import get_live_session
from simplesoftwarefactory.dispatch.owner_session import find_worker, get_resume_line, get_vscode_link
from simplesoftwarefactory.dispatch.owner_session import hand_back_owner_session, open_owner_session
from simplesoftwarefactory.owner_pages import ACTION_OPEN, build_owner_route
from simplesoftwarefactory.dispatch.slots import get_worker_folder, try_lock_worker
from simplesoftwarefactory.roles.worker import get_session_key
from simplesoftwarefactory.state.runs import list_card_runs, list_runs_since
from simplesoftwarefactory.review_decks import REVIEWS_DIR, list_card_reviews, list_latest_reviews
from simplesoftwarefactory.home_pages import build_home_route
from simplesoftwarefactory.project_pages import build_project_route
from simplesoftwarefactory.site_views import EVENTS_HIDDEN, WINDOW, BoardShelf, Event, MemberView, ProjectView, SiteView
from simplesoftwarefactory.site_views import refresh_boards
from simplesoftwarefactory.board.core import get_board_url, load_boards
from simplesoftwarefactory.review_pages import LIST_PATH, build_review_route
from simplesoftwarefactory.dispatch.owner_decision import apply_decision
from simplesoftwarefactory.board.engines.web import PAGE_PATH, build_board_route, get_board_path


# ------------------------------------
# --- Constants
# ------------------------------------

# The engine that serves pages: the board whose page this serves, and the chat that serves these pages itself
ENGINE_WEB = "web"

# How often the copies of the boards the home pages show are read again, in seconds
REFRESH_SECONDS = 300.0

# How soon a board that has never been read is tried again, in seconds: a boot can start the pages before the network
# is up, so the first reads fail, and the next one should not wait for REFRESH_SECONDS. Kept under a minute.
RETRY_SECONDS = 45.0

# How long reading a charter from a project's folder may take, in seconds
CHARTER_SECONDS = 10.0

# How many of the latest events the pages are handed, before the hidden kinds are left out
EVENTS_MAX = 800

# The forge whose repos have a page of their own to link to
FORGE_GITHUB = "github"

# What each role is called
ROLE_MANAGER   = "Manager"
ROLE_WORKER    = "Worker"
ROLE_SHARED    = "Shared worker"
ROLE_OVERSEER  = "Overseer"
ROLE_SECRETARY = "Secretary"
ROLE_ADVISOR = "Advisor"


# ------------------------------------
# --- Functions
# ------------------------------------

# List the projects cards can belong to
def list_projects(registry: Registry) -> Dict[str, str]:
    """
    Return the platform's projects as the web board names them.

    --- Arguments ---
    registry
        The platform's projects.
    --- Returns ---
        Each project's repo with its name; a project without a repo has no cards and is left out.
    """

    # Name each project's repo
    projects = {}
    for entry in registry.entries:
        repo = get_project_repo(entry.project)
        if repo is not None:
            projects[repo] = entry.project.name

    # Return output
    return projects


# Read a project's charter
def read_charter(project: Project) -> str:
    """
    Return the text of a project's charter as its repo has it: from the branch its cards merge into, as last fetched,
    since the folder itself may be on another branch. Falls back to the file in the folder.

    --- Arguments ---
    project
        The project.
    --- Returns ---
        The charter's text, or empty if the project has none.
    """

    # Ask git for the merged charter, then fall back to the file as it is in the folder
    text: str | None = None
    ref = f"origin/{project.branch}" if project.branch is not None else "origin/HEAD"
    try:
        shown = subprocess.run(
            ["git", "-C", str(project.folder), "show", f"{ref}:{CHARTER_RELATIVE.as_posix()}"],
            capture_output=True,
            text=True,
            timeout=CHARTER_SECONDS,
        )
        text = shown.stdout if shown.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        text = None
    if text is None:
        path = get_charter_path(project.folder)
        text = path.read_text(errors="replace") if path.is_file() else ""

    # Return output
    return text


# Show one agent
def build_member_view(connection: sqlite3.Connection, member: Member, role: str, project: str = "") -> MemberView:
    """
    Return one agent as the pages show it, with until when its account cannot run.

    --- Arguments ---
    connection
        The state database, for the account's usage limit.
    member
        The agent.
    role
        What it is on its team, one of the ROLE_* values.
    project
        The project it works on, or empty for one that serves every project.
    --- Returns ---
        The agent's view.
    """
    account = member.get_account()
    limit = get_usage_limit(connection=connection, agent=account.name)

    # A worker of a project: its checkout, its live session and how to resume it, and whether the owner has it
    folder, session_ref, resume_line, hold_since, hold_is_long = "", "", "", "", False
    can_hand_over = False
    if role == ROLE_WORKER and project != "":
        folder_path = get_worker_folder(project, member.name)
        agent = get_session_key(member=member)
        live = get_live_session(connection=connection, project=project, agent=agent)
        folder = str(folder_path)
        session_ref = live.session_ref if live is not None else ""
        resume_line = get_resume_line(agent, folder_path, session_ref) if session_ref != "" else ""
        can_hand_over = member.agent in (AGENT_CLAUDE_CODE, AGENT_QWEN_CODE)
        hold = get_owner_hold(connection=connection, project=project, worker=member.name)
        if hold is not None:
            hold_since = hold.since
            hold_is_long = is_hold_stale(hold, now=datetime.now(timezone.utc))
    view = MemberView(
        name=member.name,
        role=role,
        project=project,
        tool=member.agent.replace("_", " ").title(),
        model=member.model or "",
        account=account.name,
        scope=member.scope,
        limited_until=limit.until if limit is not None else None,
        folder=folder,
        session_ref=session_ref,
        resume_line=resume_line,
        hold_since=hold_since,
        hold_is_long=hold_is_long,
        can_hand_over=can_hand_over,
    )
    return view


# Gather what the app's pages show
def load_site(
        settings: Settings,
        registry: Registry,
        connection: sqlite3.Connection,
        shelf: BoardShelf,
        *,
        reviews_dir: Path = REVIEWS_DIR,
        now: datetime | None = None,
    ) -> SiteView:
    """
    Return the platform as the app's pages show it: every project with its cards as last read, its team and its
    reviews, then the runs of the last WINDOW and the latest events.

    --- Arguments ---
    settings
        The platform's settings.
    registry
        The platform's projects.
    connection
        The state database, for what is paused, what ran and what happened.
    shelf
        The copies of the boards.
    reviews_dir
        Where reviews are kept.
    now
        The current time; None asks the clock.
    --- Returns ---
        The platform's view.
    """

    # What is paused, what was presented, and the time as the owner reads it
    pauses = {row["scope"]: row["reason"] or "" for row in list_pauses(connection)}
    reviews = list_latest_reviews(reviews_dir=reviews_dir)
    zone = ZoneInfo(registry.dispatcher.timezone)
    moment = (now if now is not None else datetime.now(timezone.utc)).astimezone(zone)

    # One view per project
    projects: List[ProjectView] = []
    for entry in registry.entries:
        name = entry.project.name
        copy = shelf.get(name)
        note = "Board not read yet"
        if copy.taken_at is not None:
            note = f"Board as of {copy.taken_at.astimezone(zone):%H:%M}"
        repo = get_project_repo(entry.project)
        has_page = repo is not None and settings.forge.engine == FORGE_GITHUB
        members = [build_member_view(connection, entry.manager, ROLE_MANAGER, name)]
        members += [build_member_view(connection, worker, ROLE_WORKER, name) for worker in entry.workers]
        members += [build_member_view(connection, worker, ROLE_SHARED, name) for worker in entry.shared]
        projects.append(ProjectView(
            name=name,
            is_active=entry.active,
            pause=pauses.get(name, pauses.get(PAUSE_ALL)),
            daily_cap=entry.daily_cap,
            cards=copy.cards,
            board_note=note,
            board_problem=copy.problem,
            is_read=copy.taken_at is not None,
            board_url=get_board_url(settings.board),
            repo_url=f"https://{get_forge_host(settings)}/{repo}" if has_page else None,
            members=members,
            reviews=[review for review in reviews if review.project == name],
        ))

    # Who serves every project, what ran, and what happened
    staff = [
        build_member_view(connection, member, role)
        for member, role in ((registry.overseer, ROLE_OVERSEER), (registry.secretary, ROLE_SECRETARY),
                             (registry.advisor, ROLE_ADVISOR))
        if member is not None
    ]
    events = [
        Event(
            project=row["project"],
            kind=row["kind"],
            text=row["text"],
            created_at=row["created_at"],
            card_id=row["card_item_id"] or "",
        )
        for row in list_alerts(connection, limit=EVENTS_MAX)
        if row["kind"] not in EVENTS_HIDDEN
    ]
    site = SiteView(
        now=moment,
        projects=projects,
        staff=staff,
        runs=list_runs_since(connection, moment - WINDOW),
        events=events,
        pause_all=pauses.get(PAUSE_ALL),
    )

    # Return output
    return site


# Read every project's cards from the board they share
def load_cards(settings: Settings, registry: Registry) -> Dict[str, List[Card]]:
    """
    Return each project's cards by project name, as the board has them now, from one read of the board. A project
    without a repo has none.
    """

    # Read the board once for every project that has a repo
    repos = {entry.project.name: get_project_repo(entry.project) for entry in registry.entries}
    boards = load_boards(
        get_board_source(settings, repo=None),
        repos=[repo for repo in repos.values() if repo is not None],
    )
    cards = {name: boards[repo].cards if repo is not None else [] for name, repo in repos.items()}

    # Return output
    return cards


# How long to wait before reading the boards again: RETRY_SECONDS while any of the projects' boards has never been read
# (or none are known yet), else REFRESH_SECONDS
def get_wait_seconds(shelf: BoardShelf, names: Sequence[str]) -> float:
    """Return how long to wait before the next reading, given which boards have never been read."""
    is_waiting = len(names) == 0 or len(shelf.unread(names)) > 0
    return RETRY_SECONDS if is_waiting else REFRESH_SECONDS


# Keep the boards' copies fresh from a thread of its own
def keep_boards_fresh(
        settings: Settings,
        shelf: BoardShelf,
        *,
        load: Callable[[], Registry] = load_registry,
    ) -> threading.Thread:
    """
    Start reading the projects' boards again and again, every REFRESH_SECONDS and all in one read, so the home
    pages have something recent to show. The thread ends with the process.

    --- Arguments ---
    settings
        The platform's settings.
    shelf
        Where the copies are kept.
    load
        Reads the platform's projects, called again before each round.
    --- Returns ---
        The thread, already started.
    """

    # Read every board, then wait, for as long as the process runs
    def run() -> None:
        names: List[str] = []
        while True:
            try:
                registry = load()
                names = [entry.project.name for entry in registry.entries]
                def read(registry: Registry = registry) -> Dict[str, List[Card]]:
                    return load_cards(settings, registry)
                for line in refresh_boards(shelf, names, read, now=lambda: datetime.now(timezone.utc)):
                    print(line, flush=True)
            except Exception as error:  # noqa: BLE001 (a round that fails must not end the rounds)
                print(f"The boards could not be read: {error}", flush=True)
            time.sleep(get_wait_seconds(shelf, names))
    thread = threading.Thread(target=run, name="boards", daemon=True)
    thread.start()

    # Return output
    return thread


# Build the pages the platform serves itself
# Carry out the owner's action on a worker's session, for the project page's buttons
def act_on_owner_session(
        action: str,
        project: str,
        worker: str,
        *,
        load: Callable[[], Registry],
        open_store: Callable[[], sqlite3.Connection],
    ) -> Tuple[List[str], str | None]:
    """
    Take a worker's session for the owner ("open"), or give it back ("hand-back"), as the same commands do from a
    terminal. "open" holds the worker's lock while the hold is taken, so no run starts between. Writes to the state
    store and the worker's folder's state.

    --- Arguments ---
    action
        ACTION_OPEN or ACTION_HAND_BACK.
    project
        The project's name.
    worker
        The worker's name.
    load
        Reads the platform's projects.
    open_store
        Opens the state database.
    --- Returns ---
        The lines to show, and the VS Code link for "open" (None for "hand-back"). Raises ValueError for an unknown
        worker.
    """

    # Find the worker and its checkout
    entry, member = find_worker(load().entries, worker, project)
    project_name = entry.project.name
    folder = get_worker_folder(project_name, member.name)
    agent = get_session_key(member=member)
    connection = open_store()
    try:
        if action == ACTION_OPEN:
            lock_file = try_lock_worker(project_name, member.name)
            if lock_file is None:
                text = f"{member.name}: a run is in progress. Wait for it to finish, then try again. Nothing changed."
                return [text], None
            try:
                lines = open_owner_session(connection, project=project_name, worker=member.name, agent=agent,
                                           folder=folder, is_running=False, run_code=lambda _folder: True)
            finally:
                lock_file.close()
            return lines, get_vscode_link(folder)
        lines = hand_back_owner_session(connection, project=project_name, worker=member.name, agent=agent,
                                        folder=folder)
        return lines, None
    finally:
        connection.close()


def build_routes(
        settings: Settings,
        *,
        load: Callable[[], Registry] = load_registry,
        reviews_dir: Path = REVIEWS_DIR,
        open_store: Callable[[], sqlite3.Connection] = open_state,
        shelf: BoardShelf | None = None,
    ) -> List[Route]:
    """
    Return the platform's own pages as a list of routes: the review pages, the web board's page when the board is
    the web one, and the app's pages. The home pages go last, since they take the root address when nothing else does.

    --- Arguments ---
    settings
        The platform's settings.
    load
        Reads the platform's projects, called again whenever a page asks for them.
    reviews_dir
        Where reviews are kept.
    open_store
        Opens the state database, once for each decision the owner makes and each page of the app shown.
    shelf
        The copies of the boards the app's pages show, kept fresh by `keep_boards_fresh`. None shows no cards.
    --- Returns ---
        The routes to serve.
    """

    # The owner's decision on a review, carried out against the board and the state store as they are now
    def decide(review: Review, decision: str, note: str) -> None:
        connection = open_store()
        try:
            line = apply_decision(review, decision, note, settings=settings, connection=connection, registry=load())
        finally:
            connection.close()
        print(line, flush=True)
    routes = [build_review_route(decide, reviews_dir=reviews_dir)]

    # Only the web board has a page of the platform's own
    if settings.board.engine == ENGINE_WEB:
        path = get_board_path(settings.board)
        routes.append(build_board_route(path, list_projects=lambda: list_projects(load())))

    # The app's pages, from the projects, the state store and the reviews as they are at each request
    boards = shelf if shelf is not None else BoardShelf()
    def view() -> SiteView:
        connection = open_store()
        try:
            site = load_site(settings, load(), connection, boards, reviews_dir=reviews_dir)
        finally:
            connection.close()
        return site
    def read_project_charter(name: str) -> str:
        entries = [entry for entry in load().entries if entry.project.name == name]
        return read_charter(entries[0].project) if len(entries) > 0 else ""
    def list_runs_on_card(project: str, card_id: str) -> List[RunRecord]:
        connection = open_store()
        try:
            runs = list_card_runs(connection, project, card_id)
        finally:
            connection.close()
        return runs
    routes.append(build_project_route(
        view,
        read_charter=read_project_charter,
        list_card_runs=list_runs_on_card,
        list_card_reviews=partial(list_card_reviews, reviews_dir=reviews_dir),
    ))
    routes.append(build_owner_route(partial(act_on_owner_session, load=load, open_store=open_store)))
    routes.append(build_home_route(view))

    # Return output
    return routes


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the pages command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="pages", description="Serve the platform's own pages until stopped.")
    parser.parse_args(arguments_line)

    # The pages are every project's, even when what started this is limited to one
    os.environ.pop(ONLY_VARIABLE, None)

    # Find what to serve, and where
    settings = load_settings()
    shelf = BoardShelf()
    routes = build_routes(settings, shelf=shelf)
    keep_boards_fresh(settings, shelf)
    options = settings.web
    host = str(options.get(OPTION_HOST, DEFAULT_HOST))
    port = int(options.get(OPTION_PORT, DEFAULT_PORT))

    # Serve until interrupted
    server = start_pages(routes, host=host, port=port, password=str(options.get(OPTION_TOKEN, "")))
    print(f"Listening on http://{host}:{server.server_address[1]}", flush=True)
    print(f"Home: {get_pages_url(options)}{HOME_PATH}", flush=True)
    print(f"Reviews: {get_pages_url(options)}{LIST_PATH}", flush=True)
    if settings.board.engine == ENGINE_WEB:
        print(f"Board: {get_pages_url(options)}{PAGE_PATH}", flush=True)
    try:
        while True:
            time.sleep(3600.0)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Keeps a board in a temporary folder and serves nothing."""

    # Import test tools
    import json
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.board.core import add_card, load_board
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import Status
    from simplesoftwarefactory.state.holds import set_pause
    from simplesoftwarefactory.state.alerts import add_alert
    from simplesoftwarefactory.state.runs import start_run
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.datatypes.cards import BoardSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.board.engines.web import OPTION_PATH
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.utils.web_pages import PageRequest

    # A platform with one project that names its repo and one that has none
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    def make_entry(name: str, repo: str | None) -> ProjectEntry:
        entry = ProjectEntry(
            project=Project(name=name, folder=Path("/nonexistent") / name, board_number=1, owner="Ada", repo=repo),
            active=True,
            daily_cap=1,
            manager=Member(name="Gardener", agent=AGENT_CLAUDE_CODE),
            workers=[],
        )
        return entry
    registry = Registry(
        dispatcher=dispatcher,
        entries=[make_entry("Garden", "ada/garden"), make_entry("Shed", None)],
        owner="Ada",
    )
    assert list_projects(registry) == {"ada/garden": "Garden"}

    # The review pages are always served; the web board adds its page, which reads the projects afresh
    def make_settings(board: BoardSource) -> Settings:
        settings = Settings(
            board=board,
            forge=ForgeSource(engine="memory"),
            chat=ChatSource(engine="memory"),
            checks="local",
        )
        return settings
    with tempfile.TemporaryDirectory() as folder:
        reviews_dir = Path(folder) / "reviews"
        settings_memory = make_settings(BoardSource(engine="memory"))
        def open_store() -> sqlite3.Connection:
            return open_state(Path(folder) / "state.db")
        shelf = BoardShelf()
        routes = build_routes(
            settings_memory,
            load=lambda: registry,
            reviews_dir=reviews_dir,
            open_store=open_store,
            shelf=shelf,
        )
        assert len(routes) == 4
        reply = routes[0](PageRequest(method="GET", path=LIST_PATH, query={}))
        assert reply is not None and b"Nothing is waiting for you." in reply.body

        # The owner's actions take a worker's session and give it back, as the terminal commands do; the page gets
        # the VS Code link for an open, and an unknown worker is refused
        from types import SimpleNamespace
        from typing import Any
        from simplesoftwarefactory.owner_pages import ACTION_HAND_BACK
        from simplesoftwarefactory.state.owner_sessions import is_owner_held
        crew: Any = SimpleNamespace(entries=[SimpleNamespace(project=SimpleNamespace(name="Garden"),
                                                             workers=[SimpleNamespace(name="Rake",
                                                                                      agent="claude_code")])])
        lines, link = act_on_owner_session(ACTION_OPEN, "Garden", "Rake", load=lambda: crew, open_store=open_store)
        assert any("the owner has the session" in line for line in lines) and link is not None
        assert link.startswith("vscode://file/") and link.endswith("/garden/rake")
        connection = open_store()
        assert is_owner_held(connection, "Garden", "Rake")
        connection.close()
        lines, link = act_on_owner_session(ACTION_HAND_BACK, "Garden", "Rake", load=lambda: crew,
                                           open_store=open_store)
        assert link is None and any("handed back" in line for line in lines)
        try:
            act_on_owner_session(ACTION_OPEN, "Garden", "Nobody", load=lambda: crew, open_store=open_store)
            raise AssertionError("Expected an unknown worker to be refused")
        except ValueError:
            pass

        # The app's pages show each project with its cards as last read, its team, and what is paused
        def get_page(path: str, **query: str) -> str:
            for route in routes[1:]:
                reply = route(PageRequest(method="GET", path=path, query=query))
                if reply is not None:
                    return reply.body.decode()
            raise AssertionError(f"no page at {path}")
        assert "Board not read yet" in get_page(HOME_PATH)
        store = MemoryBoard()
        source = BoardSource(engine="memory", options={OPTION_STORE: store})
        card = add_card(load_board(source), title="Dig the pond", done_when="It holds water", status=Status.TODO)
        settings_board = make_settings(source)
        n_reads = store.n_reads
        cards_read = load_cards(settings_board, registry)
        assert [card.title for card in cards_read["Garden"]] == ["Dig the pond"] and store.n_reads == n_reads + 1
        assert cards_read["Shed"] == [] and "Pond" not in cards_read
        moment = datetime(2026, 1, 5, 19, 30, tzinfo=timezone.utc)
        refresh_boards(shelf, ["Garden"], lambda: load_cards(settings_board, registry), now=lambda: moment)
        connection = open_store()
        set_pause(connection, "Shed", "Roof first")
        run_id = start_run(connection, "Garden", AGENT_CLAUDE_CODE, card.card_id, card.title, worker="Gardener")
        add_alert(connection=connection, project="Garden", kind="moved", text="Dig the pond: Backlog \u2192 To Do")
        add_alert(connection=connection, project="Garden", kind="summary", text="A daily summary")
        site = load_site(settings_memory, registry, connection, shelf, reviews_dir=reviews_dir, now=moment)
        connection.close()
        assert [view.name for view in site.projects] == ["Garden", "Shed"] and site.now.hour == 19
        assert [view.is_read for view in site.projects] == [True, False]
        assert RETRY_SECONDS < 60 and get_wait_seconds(shelf, ["Garden"]) == REFRESH_SECONDS
        assert get_wait_seconds(shelf, ["Garden", "Shed"]) == RETRY_SECONDS
        assert get_wait_seconds(shelf, []) == RETRY_SECONDS
        assert [(member.name, member.role, member.tool) for member in site.projects[0].members] == [
            ("Gardener", "Manager", "Claude Code"),
        ]
        assert site.projects[0].repo_url is None and site.projects[1].pause == "Roof first" and site.pause_all is None
        assert [run.run_id for run in site.runs] == [run_id] and [event.kind for event in site.events] == ["moved"]
        home = get_page(HOME_PATH)
        assert "Next: #1 Dig the pond" in home and '<span class="chip warn">Paused</span>' in home
        page = get_page("/project/garden", tab="board")
        assert "Board as of 19:30" in page and "Dig the pond" in page
        assert "has no charter" in get_page("/project/garden", tab="charter")
        assert "Card work is paused: Roof first" in get_page("/project/shed")
        card_page = get_page("/project/garden/card/1")
        assert "<b>Done when:</b> It holds water" in card_page and "<span>1 · $0.00</span>" in card_page
        assert "<td><b>Gardener</b></td>" in get_page("/team") and "Dig the pond: Backlog" in get_page("/activity")
        board = BoardSource(engine=ENGINE_WEB, options={OPTION_PATH: str(Path(folder) / "board.db")})
        routes = build_routes(make_settings(board), load=lambda: registry, reviews_dir=reviews_dir)
        assert len(routes) == 5
        reply = routes[1](PageRequest(method="GET", path="/api/board", query={}))
        assert reply is not None and json.loads(reply.body)["projects"] == {"ada/garden": "Garden"}

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
