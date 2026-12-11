# Documentation
"""
Chat

The public entry point for the platform's side of chat: the bridge that carries the owner's messages to the agents and
the agents' posts back. Each chat tool is an engine in `engines/`; this file lists them in a router and exposes one
function, `run_chat`, that runs the chosen engine's bridge. What the bridge does with messages and posts is the same
for every tool and lives in `bridge.py`; an engine supplies only the transport.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.chat.bridge import Wakers
    from simplesoftwarefactory.datatypes.messages import ChatSource

# Local imports
from simplesoftwarefactory.utils.function_router import FunctionRouterBase
from simplesoftwarefactory.registry import load_registry


# What is said when the Discord chat is chosen but its library was not installed with the platform
DISCORD_MISSING = (
    "The Discord chat needs the discord.py library, which is an optional part of the platform. Install it with "
    "the `discord` extra, for example `uv tool install \"simplesoftwarefactory[discord]\"`."
)


# Route "run the chat bridge" to its engine
class RunChatRouter(FunctionRouterBase[None]):
    """The chat engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.chat.engines.memory import run_chat_memory
        return run_chat_memory

    # Load the discord engine
    def discord(self) -> Callable[..., None]:
        try:
            from simplesoftwarefactory.chat.engines.discord_bot import run_chat_discord
        except ModuleNotFoundError as error:
            if error.name != "discord":
                raise
            raise ModuleNotFoundError(DISCORD_MISSING, name=error.name) from error
        return run_chat_discord

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.chat.engines.web import run_chat_web
        return run_chat_web


# The routers every chat call goes through
_ROUTER_RUN_CHAT = RunChatRouter()


# Run the chat bridge
def run_chat(
        connection: sqlite3.Connection,
        wakers: Wakers,
        *,
        source: ChatSource,
        load: Callable[[], Registry] = load_registry,
    ) -> None:
    """
    Carry messages between the chat and the state store: queue what people wrote for the agents, start those agents,
    and send the posts the platform has stored. A live engine runs until it is stopped; the memory engine makes one
    pass and returns.

    --- Arguments ---
    connection
        Open state database.
    wakers
        The functions that start agents.
    source
        The chat to bridge: its engine and what that engine needs.
    load
        Reads the platform's projects and agents, called again whenever the bridge needs them fresh.
    """

    # Run the chosen engine's bridge
    _ROUTER_RUN_CHAT.route(source.engine)(connection, wakers, source=source, load=load)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import add_alert
    from simplesoftwarefactory.posts import KIND_MANAGER_REPLY
    from simplesoftwarefactory.chat.bridge import Wakers
    from simplesoftwarefactory.chat.engines.memory import MemoryChat
    from simplesoftwarefactory.datatypes.messages import ChatMessage, ChatSource

    # Every engine accepts the public function's arguments
    _ROUTER_RUN_CHAT.check_engines(reference=run_chat)

    # Build a platform with one project
    project = Project(name="Garden", folder=Path("/tmp/x"), board_number=1, owner="Ada")
    entry = ProjectEntry(
        project=project,
        active=True,
        daily_cap=10,
        manager=Member(name="Rosa", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Worker", agent=AGENT_CLAUDE_CODE)],
    )
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    registry = Registry(dispatcher=dispatcher, entries=[entry], owner="Ada")

    # One pass through the router: the owner's message wakes the manager, and a stored post is sent as her
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        store = MemoryChat(inbox=[ChatMessage(ref="1", channel="garden", text="Plant beans")])
        add_alert(connection=connection, project="Garden", kind=KIND_MANAGER_REPLY, text="Beans are in.")
        started: List[str] = []
        wakers = Wakers(start_worker=started.append, start_manager=started.append)
        source = ChatSource(engine="memory", options={"store": store})
        run_chat(connection, wakers, source=source, load=lambda: registry)
        assert started == ["Garden"] and store.received == ["1"] and store.inbox == []
        assert [(sent.speaker, sent.text) for sent in store.channels["garden"]] == [("Rosa", "Beans are in.")]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
