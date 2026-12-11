# Documentation
"""
Pages Command

Serves the web board's page on its own, until stopped, for a platform whose board is the web one but whose chat is
somewhere else. With the web chat, the chat command serves both pages and this one is not needed. It listens where
config.toml's [web] table says (this machine only, port 8765, unless set), and asks for WEB_PASSWORD when the .env
has one.

Usage:
    python -m simplesoftwarefactory.commands.pages
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, Dict, List, Sequence
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.utils.web_pages import Route

# Regular imports
import os
import time
import argparse

# Local imports
from simplesoftwarefactory.registry import ONLY_VARIABLE, load_registry
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.utils.web_pages import start_pages
from simplesoftwarefactory.settings import OPTION_TOKEN, load_settings
from simplesoftwarefactory.board.engines.web import DEFAULT_HOST, DEFAULT_PORT, OPTION_HOST, OPTION_PORT
from simplesoftwarefactory.board.engines.web import build_board_route, get_board_path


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


# Build the pages the board needs served
def build_board_routes(settings: Settings, *, load: Callable[[], Registry] = load_registry) -> List[Route]:
    """
    Return the web board's page as a list of routes, empty when the board is not the web one.

    --- Arguments ---
    settings
        The platform's settings.
    load
        Reads the platform's projects, called again whenever the page asks for them.
    --- Returns ---
        The routes to serve.
    """

    # Only the web board has a page of the platform's own
    routes = []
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
    parser = argparse.ArgumentParser(prog="pages", description="Serve the web board's page until stopped.")
    parser.parse_args(arguments_line)

    # The board is every project's, even when what started this is limited to one
    os.environ.pop(ONLY_VARIABLE, None)

    # Find what to serve
    settings = load_settings()
    routes = build_board_routes(settings)
    if len(routes) == 0:
        raise SystemExit(f"The board is {settings.board.engine!r}, not the web board: there is no page to serve.")
    options = settings.board.options
    host = str(options.get(OPTION_HOST, DEFAULT_HOST))
    port = int(options.get(OPTION_PORT, DEFAULT_PORT))

    # Serve until interrupted
    server = start_pages(routes, host=host, port=port, password=str(options.get(OPTION_TOKEN, "")))
    print(f"Board page: http://{host}:{server.server_address[1]}/board", flush=True)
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

    # The web board has a page, which reads the projects afresh; any other board has none
    def make_settings(board: BoardSource) -> Settings:
        settings = Settings(
            board=board,
            forge=ForgeSource(engine="memory"),
            chat=ChatSource(engine="memory"),
            checks="local",
        )
        return settings
    assert build_board_routes(make_settings(BoardSource(engine="memory")), load=lambda: registry) == []
    with tempfile.TemporaryDirectory() as folder:
        board = BoardSource(engine=ENGINE_WEB, options={OPTION_PATH: str(Path(folder) / "board.db")})
        routes = build_board_routes(make_settings(board), load=lambda: registry)
        reply = routes[0](PageRequest(method="GET", path="/api/board", query={}))
        assert reply is not None and json.loads(reply.body)["projects"] == {"ada/garden": "Garden"}

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
