# Documentation
"""
Chat Command

Runs the chat bridge on the chat the config names, until stopped: it queues what people write for the agents, starts
those agents, and sends the posts the platform has stored. On a machine with services it is kept running by them
(`simplesoftwarefactory.commands.install_services`); elsewhere `simplesoftwarefactory.commands.serve` keeps it running.

Usage:
    python -m simplesoftwarefactory.commands.chat
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, List, Sequence
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.datatypes.messages import ChatSource

# Regular imports
import os
import argparse
from dataclasses import replace

# Local imports
from simplesoftwarefactory.chat.core import run_chat
from simplesoftwarefactory.chat.bridge import Wakers
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.board.core import get_board_url
from simplesoftwarefactory.site_views import BoardShelf
from simplesoftwarefactory.commands.pages import ENGINE_WEB, build_routes, keep_boards_fresh
from simplesoftwarefactory.dispatch.processes import start_manager_process, start_top_agent_process
from simplesoftwarefactory.dispatch.processes import start_worker_processes
from simplesoftwarefactory.dispatch.slots import LOCK_DIR
from simplesoftwarefactory.registry import ONLY_VARIABLE
from simplesoftwarefactory.utils.locks import try_lock


# ------------------------------------
# --- Constants
# ------------------------------------

# The chat options that carry the board's address, for the links the bridge shows, and the pages to serve with it
OPTION_BOARD_URL = "board_url"
OPTION_ROUTES    = "routes"

# The lock that keeps the bridge to one on a machine
BRIDGE_LOCK = "chat-bridge.lock"


# ------------------------------------
# --- Functions
# ------------------------------------

# Say which chat to bridge
def build_source(settings: Settings, *, shelf: BoardShelf | None = None) -> ChatSource:
    """
    Return the chat source the bridge runs on: the configured one, with the board's address added for its links,
    and the platform's own pages for the web chat to serve beside its own.

    --- Arguments ---
    settings
        The platform's settings.
    shelf
        The copies of the boards the home pages show. None shows no cards.
    --- Returns ---
        The chat source.
    """

    # Add the board's address, and the platform's own pages for a chat that serves pages
    board_url = get_board_url(settings.board) or ""
    routes = build_routes(settings, shelf=shelf)
    options = {**settings.chat.options, OPTION_BOARD_URL: board_url, OPTION_ROUTES: routes}
    source = replace(settings.chat, options=options)

    # Return output
    return source


# Say how the bridge starts agents
def build_wakers(
        *,
        start_workers: Callable[[str], List[str]] = start_worker_processes,
        start_manager: Callable[[str], None] = start_manager_process,
        start_top_agent: Callable[[str], None] = start_top_agent_process,
    ) -> Wakers:
    """
    Return the functions the bridge starts agents with, each as a background process.

    --- Arguments ---
    start_workers
        Starts a project's workers. Replaced in tests.
    start_manager
        Starts a project's manager. Replaced in tests.
    start_top_agent
        Starts a top-level agent by name. Replaced in tests.
    --- Returns ---
        The wakers.
    """

    # A worker wake starts every worker of the project; one with no card ends at once
    def start_worker(project_name: str) -> None:
        start_workers(project_name)
    wakers = Wakers(start_worker=start_worker, start_manager=start_manager, start_top=start_top_agent)

    # Return output
    return wakers


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the chat command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="chat", description="Run the chat bridge until stopped.")
    parser.parse_args(arguments_line)

    # The chat is every project's, even when what started this is limited to one, and one bridge serves it: a
    # second would take the first one's messages
    os.environ.pop(ONLY_VARIABLE, None)
    lock_file = try_lock(path=LOCK_DIR / BRIDGE_LOCK)
    if lock_file is None:
        print("A chat bridge is already running on this machine, so this one is not needed.", flush=True)
        return

    # Run the bridge until stopped
    connection = open_state()
    try:
        settings = load_settings()
        shelf = BoardShelf()
        if settings.chat.engine == ENGINE_WEB:
            keep_boards_fresh(settings, shelf)
        run_chat(connection, build_wakers(), source=build_source(settings, shelf=shelf))
    finally:
        connection.close()
        lock_file.close()

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Starts nothing."""

    # Import test tools
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.datatypes.cards import BoardSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard

    # The source keeps the chat's own options and gains the board's address (empty for a board without one)
    settings = Settings(
        board=BoardSource(engine="memory", options={OPTION_STORE: MemoryBoard(title="Plans")}),
        forge=ForgeSource(engine="memory"),
        chat=ChatSource(engine="memory", options={"guild": "garden"}),
        checks="local",
    )
    source = build_source(settings)
    assert source.engine == "memory" and source.options["guild"] == "garden"
    assert source.options[OPTION_BOARD_URL] == (get_board_url(settings.board) or "")
    assert len(source.options[OPTION_ROUTES]) == 3

    # Each waker starts its own kind of agent
    started: List[str] = []
    def start_workers(project_name: str) -> List[str]:
        started.append(f"workers of {project_name}")
        return ["Sprout"]
    wakers = build_wakers(
        start_workers=start_workers,
        start_manager=lambda project_name: started.append(f"manager of {project_name}"),
        start_top_agent=lambda agent_name: started.append(f"top agent {agent_name}"),
    )
    wakers.start_worker("Garden")
    wakers.start_manager("Garden")
    assert wakers.start_top is not None
    wakers.start_top("Overseer")
    assert started == ["workers of Garden", "manager of Garden", "top agent Overseer"]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
