# Documentation
"""
Discord Bridge

Runs the Discord bot (simplesoftwarefactory.discord_bridge) until stopped. On the platform's
machine it runs as a systemd user service installed by scripts/install_services.py, which restarts
it if it exits.

Needs DISCORD_BOT_TOKEN in .env.

Usage:
    python scripts/discord_bridge.py
"""

# Annotation imports
from __future__ import annotations

# Local imports
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.settings import load_discord_token, load_settings
from simplesoftwarefactory.discord_bridge import Bridge
from simplesoftwarefactory.dispatcher import start_manager_process, start_worker_process
from simplesoftwarefactory.dispatcher import start_overseer_process


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Load everything
    token = load_discord_token()
    connection = open_state()

    # Run the bot until stopped
    bridge = Bridge(connection=connection, start_worker=start_worker_process,
                    start_manager=start_manager_process,
                    board_owner=load_settings().board_owner,
                    start_overseer=start_overseer_process)
    bridge.run(token=token)
    connection.close()

    # Done
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
