# Documentation
"""
Discord Bridge

Runs the chat bridge (`simplesoftwarefactory.chat`) on the chat tool the config names, until stopped. On the
platform's machine it runs as a service installed by `scripts/install_services.py`, which restarts it if it exits.

Needs DISCORD_BOT_TOKEN in .env.

Usage:
    python scripts/discord_bridge.py
"""

# Annotation imports
from __future__ import annotations

# Regular imports
from dataclasses import replace

# Local imports
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.board.core import get_board_url
from simplesoftwarefactory.chat.core import run_chat
from simplesoftwarefactory.chat.bridge import Wakers
from simplesoftwarefactory.dispatcher import start_manager_process, start_worker_process
from simplesoftwarefactory.dispatcher import start_overseer_process


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Say which chat to bridge, with the board's address for its pinned links
    settings = load_settings()
    source = replace(
        settings.chat,
        options={**settings.chat.options, "board_url": get_board_url(settings.board) or ""},
    )
    wakers = Wakers(
        start_worker=start_worker_process,
        start_manager=start_manager_process,
        start_top=start_overseer_process,
    )

    # Run the bridge until stopped
    connection = open_state()
    run_chat(connection, wakers, source=source)
    connection.close()

# Run main when executed directly
if __name__ == "__main__":
    main()
