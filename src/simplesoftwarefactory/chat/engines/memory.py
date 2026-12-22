# Documentation
"""
Memory Chat Engine

A chat kept in memory: channels of sent messages and an inbox of what people wrote, in a `MemoryChat` passed to the
engine in the chat source's options. It is the chat the tests run on, and the smallest complete example of what a chat
engine has to do. Its bridge makes one pass and returns, so a test decides when messages move.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.messages import ChatSource

# Regular imports
from typing import Dict, List, Tuple
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.datatypes.messages import ChatMessage
from simplesoftwarefactory.chat.bridge import Wakers, get_wanted_channels, list_due_wakes, list_posts
from simplesoftwarefactory.chat.bridge import mark_post_sent, take_message, wake


# The option of a chat source that holds its memory chat
OPTION_STORE = "store"


# A message the platform sent to a memory chat
@dataclass(frozen=True, kw_only=True)
class SentMessage:
    """
    One message in a memory chat's channel.

    --- Attributes ---
    ref
        The message's ID.
    speaker
        The name it was posted under.
    text
        What it says.
    """

    ref     : str
    speaker : str
    text    : str


# A chat held in memory
@dataclass(kw_only=True)
class MemoryChat:
    """
    The channels of one chat, and the messages waiting to be read from it.

    --- Attributes ---
    channels
        What the platform sent, by channel name, oldest first.
    inbox
        What people wrote that the bridge has not read yet.
    received
        The IDs of the messages the bridge queued for an agent.
    last_wake
        When the bridge last started each agent, as (role, name).
    """

    channels  : Dict[str, List[SentMessage]] = field(default_factory=dict)
    inbox     : List[ChatMessage] = field(default_factory=list)
    received  : List[str] = field(default_factory=list)
    last_wake : Dict[Tuple[str, str], datetime] = field(default_factory=dict)


# Find the memory chat a source points at
def _get_store(source: ChatSource) -> MemoryChat:
    """Return the source's memory chat, or raise if it has none."""

    # Read the store from the options
    store = source.options.get(OPTION_STORE)
    if not isinstance(store, MemoryChat):
        raise ValueError(f"A memory chat source needs a MemoryChat in its {OPTION_STORE!r} option, got {store!r}.")

    # Return output
    return store


# Put a message in a channel
def _send(store: MemoryChat, channel: str, speaker: str, text: str) -> str:
    """Add a message to a memory chat's channel and return its ID."""

    # Number messages across the whole chat
    count = sum(len(messages) for messages in store.channels.values())
    ref = f"m-{count + 1}"
    store.channels.setdefault(channel, []).append(SentMessage(ref=ref, speaker=speaker, text=text))

    # Return output
    return ref


# Run one pass of the bridge
def run_chat_memory(
        connection: sqlite3.Connection,
        wakers: Wakers,
        *,
        source: ChatSource,
        load: Callable[[], Registry],
    ) -> None:
    """
    Make one pass over a memory chat: keep its channels, take in what people wrote, send the stored posts, and start
    again any agent whose messages have waited.

    --- Arguments ---
    connection
        Open state database.
    wakers
        The functions that start agents.
    source
        The chat, holding its `MemoryChat` in its options.
    load
        Reads the platform's projects and agents.
    """

    # Keep the channels
    store = _get_store(source=source)
    registry = load()
    for name in get_wanted_channels(registry=registry):
        store.channels.setdefault(name, [])

    # Take in what people wrote
    inbox, store.inbox = store.inbox, []
    for message in inbox:
        receipt = take_message(connection, registry, message)
        if receipt.is_taken:
            store.received.append(message.ref)
        for role, name in receipt.wakes:
            wake(registry, wakers, store.last_wake, role=role, name=name)
        if receipt.note is not None:
            _send(store, message.channel, "Platform", receipt.note)

    # Send the stored posts
    for post in list_posts(connection, registry):
        if post.channel not in store.channels:
            continue
        ref = _send(store, post.channel, post.speaker, post.text)
        mark_post_sent(connection, post, ref)

    # Start again whoever has waited
    for role, name in list_due_wakes(connection, registry, store.last_wake):
        wake(registry, wakers, store.last_wake, role=role, name=name)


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
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.posts import KIND_MOVED
    from simplesoftwarefactory.datatypes.messages import ChatSource

    # Build a platform with one active project
    entry = ProjectEntry(
        project=Project(name="Garden", folder=Path("/tmp/x"), board_number=1, owner="Ada"),
        active=True,
        daily_cap=10,
        manager=Member(name="Rosa", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="Bill", agent=AGENT_CLAUDE_CODE)],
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

    # A source without a memory chat is refused
    try:
        _get_store(source=ChatSource(engine="memory"))
        raise AssertionError("A source without a store was accepted")
    except ValueError:
        pass

    # Run passes against a real state store
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        store = MemoryChat()
        source = ChatSource(engine="memory", options={OPTION_STORE: store})
        started: List[Tuple[str, str]] = []
        wakers = Wakers(
            start_worker=lambda name: started.append(("worker", name)),
            start_manager=lambda name: started.append(("manager", name)),
        )

        # The first pass makes the channels and sends a worker's post under the worker's name
        add_alert(connection=connection, project="Garden", kind=KIND_MOVED, text="Moved to Review", card_item_id="c1")
        run_chat_memory(connection, wakers, source=source, load=lambda: registry)
        assert list(store.channels) == ["needs-you", "garden"]
        assert store.channels["garden"] == [SentMessage(ref="m-1", speaker="Bill", text="Moved to Review")]

        # A broadcast is answered in #general; a reply to the worker's post wakes the worker about its card
        store.inbox += [
            ChatMessage(ref="10", channel="general", text="Heads up"),
            ChatMessage(ref="11", channel="garden", text="Looks good", reply_to="m-1"),
            ChatMessage(ref="12", channel="elsewhere", text="Hello?"),
        ]
        run_chat_memory(connection, wakers, source=source, load=lambda: registry)
        assert store.received == ["10", "11"] and store.inbox == []
        assert started == [("manager", "Garden"), ("worker", "Garden")]
        assert store.channels["general"][0].text == "Sent to 1 manager: Rosa (Garden)."
        pending = list_pending_messages(connection=connection, project="Garden")
        assert [item.card_item_id for item in pending] == [None, "c1"]

        # The broadcast's note in the project's channel went out in the same pass
        assert "Broadcast from Ada" in store.channels["garden"][-1].text
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
