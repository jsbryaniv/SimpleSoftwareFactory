# Documentation
"""
Pages Command

Serves the platform's own pages, until stopped: the pages the owner reviews finished work on, and the web board's
page when the board is the web one. With the web chat, the chat command serves these beside its own page and this
command is not needed. It listens where config.toml's [web] table says (this machine only, port 8765, unless set),
and asks for WEB_PASSWORD when the .env has one.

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
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.review_decks import Review
    from simplesoftwarefactory.utils.web_pages import Route

# Regular imports
import os
import time
import argparse

# Local imports
from simplesoftwarefactory.registry import ONLY_VARIABLE, load_registry
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.utils.web_pages import DEFAULT_HOST, DEFAULT_PORT, OPTION_HOST, OPTION_PORT
from simplesoftwarefactory.utils.web_pages import get_pages_url, start_pages
from simplesoftwarefactory.settings import OPTION_TOKEN, load_settings
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.review_decks import REVIEWS_DIR
from simplesoftwarefactory.review_pages import LIST_PATH, build_review_route
from simplesoftwarefactory.dispatch.owner_decision import apply_decision
from simplesoftwarefactory.board.engines.web import PAGE_PATH, build_board_route, get_board_path


# ------------------------------------
# --- Constants
# ------------------------------------

# The board engine whose page this serves
ENGINE_WEB = "web"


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


# Build the pages the platform serves itself
def build_routes(
        settings: Settings,
        *,
        load: Callable[[], Registry] = load_registry,
        reviews_dir: Path = REVIEWS_DIR,
        open_store: Callable[[], sqlite3.Connection] = open_state,
    ) -> List[Route]:
    """
    Return the platform's own pages as a list of routes: the review pages, and the web board's page when the board
    is the web one.

    --- Arguments ---
    settings
        The platform's settings.
    load
        Reads the platform's projects, called again whenever a page asks for them.
    reviews_dir
        Where reviews are kept.
    open_store
        Opens the state database, once for each decision the owner makes.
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
    routes = build_routes(settings)
    options = settings.web
    host = str(options.get(OPTION_HOST, DEFAULT_HOST))
    port = int(options.get(OPTION_PORT, DEFAULT_PORT))

    # Serve until interrupted
    server = start_pages(routes, host=host, port=port, password=str(options.get(OPTION_TOKEN, "")))
    print(f"Listening on http://{host}:{server.server_address[1]}", flush=True)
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
        routes = build_routes(settings_memory, load=lambda: registry, reviews_dir=reviews_dir)
        assert len(routes) == 1
        reply = routes[0](PageRequest(method="GET", path=LIST_PATH, query={}))
        assert reply is not None and b"Nothing is waiting for you." in reply.body
        board = BoardSource(engine=ENGINE_WEB, options={OPTION_PATH: str(Path(folder) / "board.db")})
        routes = build_routes(make_settings(board), load=lambda: registry, reviews_dir=reviews_dir)
        assert len(routes) == 2
        reply = routes[1](PageRequest(method="GET", path="/api/board", query={}))
        assert reply is not None and json.loads(reply.body)["projects"] == {"ada/garden": "Garden"}

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
