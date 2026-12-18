# Documentation
"""
Pages Command

Serves the platform's own pages, until stopped: the home page with a page per project, the pages the owner reviews
finished work on, and the web board's page when the board is the web one. With the web chat, the chat command serves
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
    from typing import Callable, Dict, List, Sequence
    from simplesoftwarefactory.projects import Project
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.cards import Card
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.utils.web_pages import Route

# Regular imports
import os
import time
import argparse
import threading
import subprocess
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Local imports
from simplesoftwarefactory.registry import ONLY_VARIABLE, load_registry
from simplesoftwarefactory.projects import CHARTER_RELATIVE, get_charter_path, get_project_repo
from simplesoftwarefactory.utils.web_pages import DEFAULT_HOST, DEFAULT_PORT, OPTION_HOST, OPTION_PORT
from simplesoftwarefactory.utils.web_pages import get_pages_url, start_pages
from simplesoftwarefactory.utils.web_pages import HOME_PATH
from simplesoftwarefactory.settings import OPTION_TOKEN, get_board_source, load_settings
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.state.holds import PAUSE_ALL, list_pauses
from simplesoftwarefactory.review_decks import REVIEWS_DIR, list_latest_reviews
from simplesoftwarefactory.home_pages import BoardShelf, ProjectView, build_home_route, refresh_boards
from simplesoftwarefactory.board.core import get_board_url, load_board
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

# How long reading a charter from a project's folder may take, in seconds
CHARTER_SECONDS = 10.0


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


# Gather what the home pages show
def list_views(
        settings: Settings,
        registry: Registry,
        connection: sqlite3.Connection,
        shelf: BoardShelf,
        *,
        reviews_dir: Path = REVIEWS_DIR,
    ) -> List[ProjectView]:
    """
    Return every project as the home pages show it: whether it is worked, its cards as last read, its charter and
    the reviews that wait for the owner.

    --- Arguments ---
    settings
        The platform's settings.
    registry
        The platform's projects.
    connection
        The state database, for what is paused.
    shelf
        The copies of the boards.
    reviews_dir
        Where reviews are kept.
    --- Returns ---
        One view per project, in the config's order.
    """

    # What is paused, and what waits for a decision
    pauses = {row["scope"]: row["reason"] or "" for row in list_pauses(connection)}
    waiting = [review for review in list_latest_reviews(reviews_dir=reviews_dir) if review.decision == ""]
    zone = ZoneInfo(registry.dispatcher.timezone)

    # One view per project
    views: List[ProjectView] = []
    for entry in registry.entries:
        name = entry.project.name
        copy = shelf.get(name)
        note = "Board not read yet"
        if copy.taken_at is not None:
            note = f"Board as of {copy.taken_at.astimezone(zone):%H:%M}"
        if copy.problem != "":
            note += f" · It could not be read since: {copy.problem}"
        views.append(ProjectView(
            name=name,
            is_active=entry.active,
            pause=pauses.get(name, pauses.get(PAUSE_ALL)),
            cards=copy.cards,
            board_note=note,
            board_url=get_board_url(settings.board),
            charter=read_charter(entry.project),
            reviews=[review for review in waiting if review.project == name],
        ))

    # Return output
    return views


# Read one project's cards from its board
def load_cards(settings: Settings, registry: Registry, name: str) -> List[Card]:
    """Return a project's cards as its board has them now; none for a project without a repo."""
    repos = [get_project_repo(entry.project) for entry in registry.entries if entry.project.name == name]
    cards: List[Card] = []
    if len(repos) > 0 and repos[0] is not None:
        cards = load_board(get_board_source(settings, repo=repos[0])).cards
    return cards


# Keep the boards' copies fresh from a thread of its own
def keep_boards_fresh(
        settings: Settings,
        shelf: BoardShelf,
        *,
        load: Callable[[], Registry] = load_registry,
    ) -> threading.Thread:
    """
    Start reading every project's board again and again, every REFRESH_SECONDS, so the home pages have something
    recent to show. The thread ends with the process.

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
        while True:
            try:
                registry = load()
                names = [entry.project.name for entry in registry.entries]
                def read(name: str, registry: Registry = registry) -> List[Card]:
                    return load_cards(settings, registry, name)
                for line in refresh_boards(shelf, names, read, now=lambda: datetime.now(timezone.utc)):
                    print(line, flush=True)
            except Exception as error:  # noqa: BLE001 (a round that fails must not end the rounds)
                print(f"The boards could not be read: {error}", flush=True)
            time.sleep(REFRESH_SECONDS)
    thread = threading.Thread(target=run, name="boards", daemon=True)
    thread.start()

    # Return output
    return thread


# Build the pages the platform serves itself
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
    the web one, and the home pages. The home pages go last, since they take the root address when nothing else does.

    --- Arguments ---
    settings
        The platform's settings.
    load
        Reads the platform's projects, called again whenever a page asks for them.
    reviews_dir
        Where reviews are kept.
    open_store
        Opens the state database, once for each decision the owner makes and each home page shown.
    shelf
        The copies of the boards the home pages show, kept fresh by `keep_boards_fresh`. None shows no cards.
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

    # The home pages, from the projects, the pauses and the reviews as they are at each request
    boards = shelf if shelf is not None else BoardShelf()
    def view() -> List[ProjectView]:
        connection = open_store()
        try:
            views = list_views(settings, load(), connection, boards, reviews_dir=reviews_dir)
        finally:
            connection.close()
        return views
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
    from simplesoftwarefactory.board.core import add_card
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import Status
    from simplesoftwarefactory.state.holds import set_pause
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
        assert len(routes) == 2
        reply = routes[0](PageRequest(method="GET", path=LIST_PATH, query={}))
        assert reply is not None and b"Nothing is waiting for you." in reply.body

        # The home pages show each project with its cards as last read, and what is paused
        def get_home(path: str) -> str:
            reply = routes[-1](PageRequest(method="GET", path=path, query={}))
            assert reply is not None
            return reply.body.decode()
        assert "<b>Garden</b><span>Board not read yet</span>" in get_home(HOME_PATH)
        store = MemoryBoard()
        source = BoardSource(engine="memory", options={OPTION_STORE: store})
        add_card(load_board(source), title="Dig the pond", done_when="It holds water", status=Status.TODO)
        settings_board = make_settings(source)
        assert [card.title for card in load_cards(settings_board, registry, "Garden")] == ["Dig the pond"]
        assert load_cards(settings_board, registry, "Shed") == [] and load_cards(settings_board, registry, "Pond") == []
        moment = datetime(2026, 1, 5, 19, 30, tzinfo=timezone.utc)
        refresh_boards(shelf, ["Garden"], lambda name: load_cards(settings_board, registry, name), now=lambda: moment)
        connection = open_store()
        set_pause(connection, "Shed", "Roof first")
        connection.close()
        home = get_home(HOME_PATH)
        assert "<b>Garden</b><span>1 to do</span>" in home and '<span class="paused">Paused</span>' in home
        page = get_home("/project/garden")
        assert "Board as of 19:30" in page and "Dig the pond" in page and "has no charter" in page
        assert "Card work is paused</span>: Roof first" in get_home("/project/shed")
        board = BoardSource(engine=ENGINE_WEB, options={OPTION_PATH: str(Path(folder) / "board.db")})
        routes = build_routes(make_settings(board), load=lambda: registry, reviews_dir=reviews_dir)
        assert len(routes) == 3
        reply = routes[1](PageRequest(method="GET", path="/api/board", query={}))
        assert reply is not None and json.loads(reply.body)["projects"] == {"ada/garden": "Garden"}

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
