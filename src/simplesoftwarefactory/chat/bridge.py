# Documentation
"""
Chat Bridge

What every chat engine does with the platform's side of a conversation, whatever tool carries it:

- Channels. One per project in the registry, active or not, one per top agent, and needs-you.
- Posts. The dispatcher and the agents store posts in the state store; the bridge routes the unsent ones to their
  channels, each under its speaker's name.
- Messages. A reply to one of a worker's posts goes to that worker, about that post's card. Any other message in a
  project's channel goes to the project's manager, one in a top agent's channel to that agent, and the owner's in
  #general to every active project's manager, who gets it as a card of its own (see roles/manager). Each is queued
  in the state store and its agent is started at once.
- Wakes. An agent that was busy when its message arrived is started again until a run takes the message.

An engine supplies only the transport: reading messages, sending posts, keeping channels. The bridge never runs agents
or touches a board itself; it starts them through the `Wakers` it is given.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import ProjectEntry, Registry

# Regular imports
from datetime import datetime, timedelta, UTC
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.datatypes.messages import ChatMessage, ChatPost, Receipt
from simplesoftwarefactory.state.alerts import add_alert, find_card_for_discord_message, list_unsent_alerts
from simplesoftwarefactory.state.alerts import mark_alert_sent
from simplesoftwarefactory.state.messages import BROADCAST_START, MESSAGE_RELAYED, add_message
from simplesoftwarefactory.state.messages import list_projects_with_waiting_messages
from simplesoftwarefactory.projects import ROLE_MANAGER, ROLE_WORKER
from simplesoftwarefactory.posts import KIND_RELAYED, NEEDS_YOU_CHANNEL, PLATFORM_NAME, SPEAKER_MANAGER
from simplesoftwarefactory.posts import SPEAKER_WORKER, WORKER_KINDS, get_channel_name, get_speaker, route_post


# ------------------------------------
# --- Constants
# ------------------------------------

# How often unsent posts are sent, in seconds
FLUSH_SECONDS = 20

# How long before a project with waiting messages is woken again, in seconds
WAKE_RETRY_SECONDS = 120

# The channel where the owner's message goes to every active project's manager
GENERAL_CHANNEL = "general"

# Starts a top marker of a pinned message, so an engine can find its own pin
PIN_MARKER = "📌 "

# Files linked in a project's pinned message when they exist, as (label, path)
PIN_FILES = [("Charter", "project/charter.md"), ("Roadmap", "project/roadmap.md")]


# ------------------------------------
# --- Wakes
# ------------------------------------

# How the bridge starts agents
@dataclass(frozen=True, kw_only=True)
class Wakers:
    """
    The functions that start each kind of agent, normally as a separate process.

    --- Attributes ---
    start_worker
        Starts a project's worker, by project name.
    start_manager
        Starts a project's manager, by project name.
    start_top
        Starts a top agent (the overseer or the secretary), by its name. None on a platform without one.
    """

    start_worker  : Callable[[str], None]
    start_manager : Callable[[str], None]
    start_top     : Callable[[str], None] | None = None


# Start an agent and remember when
def wake(
        registry: Registry,
        wakers: Wakers,
        last_wake: Dict[Tuple[str, str], datetime],
        *,
        role: str,
        name: str,
    ) -> None:
    """
    Start a project's worker or manager, or a top agent, and record the time in `last_wake`.

    --- Arguments ---
    registry
        The platform's projects and agents.
    wakers
        The functions that start agents.
    last_wake
        When each (role, name) was last started; updated here.
    role
        The role to start for a project.
    name
        The project, or the top agent's name.
    """

    # A top agent is started by its name; a project's agent by its role
    top = registry.top_agent_named(name)
    if top is not None:
        if wakers.start_top is not None:
            wakers.start_top(top.name)
    elif role == ROLE_WORKER:
        wakers.start_worker(name)
    else:
        wakers.start_manager(name)
    last_wake[(role, name)] = datetime.now(UTC)


# Find the agents whose messages have waited too long
def list_due_wakes(
        connection: sqlite3.Connection,
        registry: Registry,
        last_wake: Dict[Tuple[str, str], datetime],
    ) -> List[Tuple[str, str]]:
    """
    Return the agents to start again: managers with messages waiting, and active projects' workers with feedback
    waiting, that were not started in the last WAKE_RETRY_SECONDS.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform's projects and agents.
    last_wake
        When each (role, name) was last started.
    --- Returns ---
        The wakes that are due, each as (role, name).
    """

    # Check both roles: managers take chat messages, workers take card feedback
    now = datetime.now(UTC)
    names_active = [entry.project.name for entry in registry.entries if entry.active]
    wakes: List[Tuple[str, str]] = []
    for role, is_for_cards in ((ROLE_MANAGER, False), (ROLE_WORKER, True)):
        names_waiting = list_projects_with_waiting_messages(
            connection=connection,
            received_before=now - timedelta(seconds=FLUSH_SECONDS),
            for_cards=is_for_cards,
        )
        for name in names_waiting:
            if role == ROLE_WORKER and name not in names_active:
                continue
            last = last_wake.get((role, name))
            if last is None or now - last >= timedelta(seconds=WAKE_RETRY_SECONDS):
                wakes.append((role, name))

    # Return output
    return wakes


# ------------------------------------
# --- Channels and pins
# ------------------------------------

# List the channel names the chat should have
def get_wanted_channels(registry: Registry) -> List[str]:
    """Return needs-you, one channel per top agent the platform has, and one per project."""
    names = [NEEDS_YOU_CHANNEL]
    for agent in registry.top_agents():
        names.append(get_channel_name(project_name=agent.name))
    for entry in registry.entries:
        names.append(get_channel_name(project_name=entry.project.name))
    return names


# Find the project a channel belongs to
def find_project_for_channel(registry: Registry, channel_name: str) -> ProjectEntry | None:
    """Return the project whose channel has this name, or None."""
    for entry in registry.entries:
        if get_channel_name(project_name=entry.project.name) == channel_name:
            return entry
    return None


# Build a project channel's pinned message
def build_pin_text(
        project_name: str,
        board_url: str,
        repo: str | None,
        base: str | None,
        files: List[Tuple[str, str]],
        *,
        manager_name: str = "Manager",
        worker_names: List[str] | None = None,
    ) -> str:
    """
    Return the pinned message for a project's channel: links to its board, repo and files.

    --- Arguments ---
    project_name
        The project.
    board_url
        Web address of its board.
    repo
        Its repo as "owner/name", or None if it has none.
    base
        Its default branch.
    files
        (label, path) of repo files to link, already known to exist.
    manager_name
        The project's manager's name.
    worker_names
        The project's workers' names. None shows one "Worker".
    --- Returns ---
        The message. Links are in angle brackets so a chat tool shows no previews.
    """

    # Link the board, then the repo and its files
    lines = [f"{PIN_MARKER}**{project_name}**", f"Board: <{board_url}>"]
    if repo is not None:
        lines.append(f"Repo: <https://github.com/{repo}>")
        for label, path in files:
            lines.append(f"{label}: <https://github.com/{repo}/blob/{base}/{path}>")

    # Name the team and say how to reach it
    workers = ", ".join(worker_names or ["Worker"])
    lines.append(f"Team: {manager_name} (manager), {workers}.")
    lines.append(f"Write here to talk to {manager_name}. Reply to a worker's message to talk to that worker.")
    text = "\n".join(lines)

    # Return output
    return text


# ------------------------------------
# --- Posts
# ------------------------------------

# Route the unsent posts to their channels and speakers
def list_posts(connection: sqlite3.Connection, registry: Registry) -> List[ChatPost]:
    """
    Return every stored post that has not been sent, with its channel and the name it is posted under.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform's projects and agents, for the speakers' names.
    --- Returns ---
        The posts, oldest first.
    """

    # Route each stored post
    entries = {entry.project.name: entry for entry in registry.entries}
    posts: List[ChatPost] = []
    for row in list_unsent_alerts(connection=connection):
        channel, text = route_post(project_name=row["project"], kind=row["kind"], text=row["text"])

        # A post speaks as its project's manager or worker, or as the platform, unless it names its speaker
        role = get_speaker(kind=row["kind"])
        entry = entries.get(row["project"])
        speaker = PLATFORM_NAME
        if entry is not None and role == SPEAKER_MANAGER:
            speaker = entry.manager.name
        if entry is not None and role == SPEAKER_WORKER:
            speaker = entry.workers[0].name
        speaker = row["speaker"] or speaker
        posts.append(ChatPost(post_id=row["id"], channel=channel, speaker=speaker, text=text,
                              kind=row["kind"], created_at=row["created_at"]))

    # Return output
    return posts


# Record that a post reached its channel
def mark_post_sent(connection: sqlite3.Connection, post: ChatPost, message_ref: str) -> None:
    """Mark a post as sent, keeping the message it became so a reply to it can be traced to its card."""
    mark_alert_sent(connection=connection, alert_id=post.post_id, discord_message_id=message_ref)


# ------------------------------------
# --- Messages
# ------------------------------------

# Queue a broadcast for each active project's manager
def queue_broadcast(
        connection: sqlite3.Connection,
        registry: Registry,
        text: str,
        *,
        source_prefix: str,
    ) -> List[ProjectEntry]:
    """
    Queue the owner's broadcast for every active project's manager, with a note in each project's channel. Writes to
    the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform's projects and agents.
    text
        What the owner wrote.
    source_prefix
        Makes each queued copy unique, so a message seen twice is queued once.
    --- Returns ---
        The projects it went to; none if no project is active.
    """

    # Queue one copy per active project, and say so in its channel
    targets = [entry for entry in registry.entries if entry.active]
    for entry in targets:
        project = entry.project.name
        queued = add_message(
            connection=connection,
            project=project,
            text=f"{BROADCAST_START} {text}",
            kind=MESSAGE_RELAYED,
            source_ref=f"{source_prefix}-{project}",
        )
        if queued is not None:
            add_alert(
                connection=connection,
                project=project,
                kind=KIND_RELAYED,
                text=f"Broadcast from {registry.owner}, in #{GENERAL_CHANNEL}: {text}",
            )

    # Return output
    return targets


# The note posted in #general once a broadcast is delivered
def build_delivery_note(managers: List[str]) -> str:
    """Return "Sent to N managers: names." for the managers reached, or a note that none were."""
    if len(managers) == 0:
        return "Sent to no managers: no project is active."
    word = "manager" if len(managers) == 1 else "managers"
    return f"Sent to {len(managers)} {word}: {', '.join(managers)}."


# Take in one message from chat
def take_message(connection: sqlite3.Connection, registry: Registry, message: ChatMessage) -> Receipt:
    """
    Queue a person's message for the agent it is meant for, and say which agents to start. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform's projects and agents.
    message
        The message, as its chat engine reported it.
    --- Returns ---
        Whether it was queued, who to wake, and any line to answer with.
    """

    # An empty message is nobody's
    if message.text.strip() == "":
        return Receipt()

    # The owner's message in #general goes to every active project's manager; anyone else's is ignored
    if message.channel == GENERAL_CHANNEL:
        if not message.is_owner:
            return Receipt()
        targets = queue_broadcast(connection, registry, message.text, source_prefix=f"general-{message.ref}")
        managers = [f"{entry.manager.name} ({entry.project.name})" for entry in targets]
        receipt = Receipt(
            is_taken=True,
            wakes=[(ROLE_MANAGER, entry.project.name) for entry in targets],
            note=build_delivery_note(managers=managers),
        )
        return receipt

    # A message in a top agent's channel goes to that agent
    for agent in registry.top_agents():
        if message.channel == get_channel_name(project_name=agent.name):
            add_message(connection=connection, project=agent.name, text=f"{registry.owner}: {message.text}")
            return Receipt(is_taken=True, wakes=[(ROLE_MANAGER, agent.name)])

    # Anything else belongs to a project's channel, or to nobody
    entry = find_project_for_channel(registry=registry, channel_name=message.channel)
    if entry is None:
        return Receipt()
    project = entry.project.name

    # A reply to a worker's post is about that post's card
    card_id = None
    if message.reply_to is not None:
        found = find_card_for_discord_message(
            connection=connection,
            discord_message_id=message.reply_to,
            kinds=WORKER_KINDS,
        )
        if found is not None and found[0] == project:
            card_id = found[1]

    # Queue it: for the manager, or for the card's worker when the project is active
    add_message(connection=connection, project=project, text=f"{registry.owner}: {message.text}", card_item_id=card_id)
    wakes: List[Tuple[str, str]] = []
    if card_id is None:
        wakes.append((ROLE_MANAGER, project))
    elif entry.active:
        wakes.append((ROLE_WORKER, project))
    receipt = Receipt(is_taken=True, wakes=wakes)

    # Return output
    return receipt


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.posts import KIND_MOVED, KIND_REVIEW

    # Build a registry with two active projects, a paused one, and an overseer
    def make_entry(name: str, is_active: bool) -> ProjectEntry:
        project = Project(name=name, folder=Path("/tmp/x"), board_number=1, owner="Ada")
        entry = ProjectEntry(
            project=project,
            active=is_active,
            daily_cap=10,
            manager=Member(name="Manager", agent=AGENT_CLAUDE_CODE),
            workers=[Member(name="Worker", agent=AGENT_QWEN_CODE)],
        )
        return entry
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    entries = [make_entry("Animal Facts", True), make_entry("Weekly Newsletter", False), make_entry("Garden", True)]
    registry = Registry(
        dispatcher=dispatcher,
        entries=entries,
        overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE),
        owner="Ada",
    )

    # Every project gets a channel, active or not, after needs-you and the top agents'
    assert get_wanted_channels(registry=registry) == [
        "needs-you", "overseer", "animal-facts", "weekly-newsletter", "garden"]

    # An advisor gets its own channel, after the overseer's and the secretary's
    with_advisor = Registry(
        dispatcher=dispatcher,
        entries=entries,
        overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE),
        secretary=Member(name="Secretary", agent=AGENT_CLAUDE_CODE),
        advisor=Member(name="Advisor", agent=AGENT_CLAUDE_CODE, model="fable", effort="high"),
        owner="Ada",
    )
    assert get_wanted_channels(registry=with_advisor)[:4] == ["needs-you", "overseer", "secretary", "advisor"]
    found = find_project_for_channel(registry=registry, channel_name="weekly-newsletter")
    assert found is not None and not found.active
    assert find_project_for_channel(registry=registry, channel_name="needs-you") is None

    # The pin links the board, the repo and the files that exist, without previews
    pin = build_pin_text("Animal Facts", "https://x/projects/6", "s/AnimalFacts", "master",
                         [("Charter", "project/charter.md")])
    assert pin.startswith(PIN_MARKER + "**Animal Facts**")
    assert "Team: Manager (manager), Worker." in pin and "Reply to a worker's message" in pin
    assert "Charter: <https://github.com/s/AnimalFacts/blob/master/project/charter.md>" in pin
    assert build_pin_text("X", "u", None, None, []).count("\n") == 3

    # The delivery note names the managers reached
    assert build_delivery_note(managers=["Manager (Animal Facts)"]) == "Sent to 1 manager: Manager (Animal Facts)."
    assert build_delivery_note(managers=["A (X)", "B (Y)"]) == "Sent to 2 managers: A (X), B (Y)."
    assert build_delivery_note(managers=[]).startswith("Sent to no managers")

    # Run the rest against a real state store
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")

        # The owner's message in #general reaches each active project's manager, once
        broadcast = ChatMessage(ref="1", channel="general", text="Style guide v2 is out.")
        receipt = take_message(connection, registry, broadcast)
        assert receipt.is_taken and receipt.wakes == [("manager", "Animal Facts"), ("manager", "Garden")]
        assert receipt.note == "Sent to 2 managers: Manager (Animal Facts), Manager (Garden)."
        pending = list_pending_messages(connection=connection, project="Garden")
        assert [(item.text, item.kind) for item in pending] == [
            (f"{BROADCAST_START} Style guide v2 is out.", MESSAGE_RELAYED)]
        assert list_pending_messages(connection=connection, project="Weekly Newsletter") == []
        take_message(connection, registry, broadcast)
        assert len(list_pending_messages(connection=connection, project="Garden")) == 1

        # Someone else's message in #general, an empty one, and one in an unknown channel are left alone
        stranger = ChatMessage(ref="2", channel="general", text="Hi", is_owner=False)
        assert not take_message(connection, registry, stranger).is_taken
        assert not take_message(connection, registry, ChatMessage(ref="3", channel="garden", text="  ")).is_taken
        assert not take_message(connection, registry, ChatMessage(ref="4", channel="needs-you", text="Hi")).is_taken

        # A message in a project's channel goes to its manager; one in the overseer's channel to the overseer
        receipt = take_message(connection, registry, ChatMessage(ref="5", channel="garden", text="Plant beans"))
        assert receipt.wakes == [("manager", "Garden")]
        assert list_pending_messages(connection=connection, project="Garden")[-1].text == "Ada: Plant beans"
        receipt = take_message(connection, registry, ChatMessage(ref="6", channel="overseer", text="Status?"))
        assert receipt.wakes == [("manager", "Overseer")]

        # Stored posts are routed to their channels under their speakers' names
        add_alert(connection=connection, project="Garden", kind=KIND_MOVED, text="Moved", card_item_id="card-1")
        add_alert(connection=connection, project="Garden", kind=KIND_REVIEW, text="Ready for you")
        posts = [post for post in list_posts(connection, registry) if post.text != "" and "Broadcast" not in post.text]
        assert [(post.channel, post.speaker) for post in posts][0] == ("garden", "Worker")
        assert posts[1].channel == "needs-you"

        # Once a worker's post is sent, a reply to it goes to that card's worker
        mark_post_sent(connection, posts[0], "m-100")
        assert posts[0].post_id not in [post.post_id for post in list_posts(connection, registry)]
        reply = ChatMessage(ref="7", channel="garden", text="Use pole beans", reply_to="m-100")
        assert take_message(connection, registry, reply).wakes == [("worker", "Garden")]

        # Waking records the time, so nothing is due right after; a top agent is started by name
        started: List[Tuple[str, str]] = []
        wakers = Wakers(
            start_worker=lambda name: started.append(("worker", name)),
            start_manager=lambda name: started.append(("manager", name)),
            start_top=lambda name: started.append(("top", name)),
        )
        last_wake: Dict[Tuple[str, str], datetime] = {}
        wake(registry, wakers, last_wake, role="manager", name="Garden")
        wake(registry, wakers, last_wake, role="worker", name="Garden")
        wake(registry, wakers, last_wake, role="manager", name="Overseer")
        assert started == [("manager", "Garden"), ("worker", "Garden"), ("top", "Overseer")]
        assert ("manager", "Garden") not in list_due_wakes(connection, registry, last_wake)
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
