# Documentation
"""
Discord Bridge

The only code that talks to Discord (design.md section 5). It runs all the time on the platform's
machine as one bot connected to the owner's server, and does three things:

- Keeps the channels there: one per project in the registry (named as in
  posts.get_channel_name), active or not, plus needs-you. Missing channels are created, so
  there are no channel IDs to configure.
- Sends posts. The dispatcher and managers store posts in the state store; every FLUSH_SECONDS
  the bridge sends the unsent ones, routed by posts.route_post, through a webhook per channel so
  each shows its speaker: the project's manager or worker (named in projects.toml), or
  "Platform". It records each post's Discord message ID.
- Keeps one pinned message at the top of each project's channel, with links to its board, repo,
  charter and the manager's roadmap. It is edited in place when a link changes, checked every
  PIN_REFRESH_LOOPS sends.
- Hands the owner's messages to the agents. A reply to one of the worker's messages goes to the
  worker, about that message's card; any other message in a project's channel goes to the
  project's manager (manager.py). It is queued in the state store and the agent is started at
  once; the 👀 reaction shows it was
  received. If the manager is busy, the bridge retries every WAKE_RETRY_SECONDS until a run takes
  the message. Its reply comes back as a post. The same retry wakes an active project's worker
  when feedback for one of its cards is waiting (from a pull request, or passed on by the
  manager).

The bridge never runs agents or touches the board itself: workers do that, under the same lock
as the timer's.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Callable, Dict, List
    from simplesoftwarefactory.registry import ProjectEntry, Registry

# Regular imports
import io
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from pathlib import Path
import discord
from discord.ext import tasks

# Local imports
from simplesoftwarefactory import state
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.git_sync import get_default_branch, get_github_repo, has_remote_file
from simplesoftwarefactory.posts import NEEDS_YOU_CHANNEL, PLATFORM_NAME, SPEAKER_MANAGER
from simplesoftwarefactory.posts import SPEAKER_WORKER, WORKER_KINDS, get_channel_name, get_speaker
from simplesoftwarefactory.posts import route_post, split_post, ATTACHMENT_NAME, KIND_RELAYED


# ------------------------------------
# --- Constants
# ------------------------------------

# How often unsent posts are sent
FLUSH_SECONDS = 20

# How long to wait before retrying to start a worker for a waiting message
WAKE_RETRY_SECONDS = 120

# Reaction that shows a message was received
RECEIVED_REACTION = "👀"

# How many send loops between checks of the pinned messages (30 x 20 seconds = 10 minutes)
PIN_REFRESH_LOOPS = 30

# Name of the webhook the bridge posts through in each channel
WEBHOOK_NAME = "SimpleSoftwareFactory"

# How the bot's pinned message starts, so it can find its own pin again
PIN_MARKER = "📌 "

# Repo files linked from the pin, when they exist on the default branch
PIN_FILES = [("Charter", "project/charter.md"), ("Roadmap", "project/roadmap.md")]

# The channel where the owner's messages are broadcast to every active project's manager
GENERAL_CHANNEL = "general"

# The owner's messages to an agent wake it once this long has passed since the last part of them
QUIET_SECONDS = 10

# Attachments that are text (by extension or type) are read into the message, up to this size.
# Other files are listed by name and link
TEXT_EXTENSIONS = (".txt", ".md", ".log", ".json", ".py", ".csv", ".yml", ".yaml", ".toml",
                   ".ini", ".xml", ".html", ".sh")
ATTACHMENT_READ_BYTES = 1_000_000

# A message longer than this is saved to a file in the project's .cache/inbox (or the state
# folder's inbox, for the overseer), and the agent gets a preview and the path
LONG_MESSAGE_CHARS = 100_000
LONG_PREVIEW_CHARS = 2000
INBOX_DIR = state.DEFAULT_DB_PATH.parent / "inbox"


# ------------------------------------
# --- Functions (pure)
# ------------------------------------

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
    files: List[tuple[str, str]],
    manager_name: str = "Manager",
    worker_names: List[str] | None = None,
) -> str:
    """
    Return the pinned message for a project's channel: links to its board, repo and files.

    Parameters
    ----------
    project_name : str
        The project.
    board_url : str
        Web address of its board.
    repo : str | None
        Its repo as "owner/name", or None if it has none.
    base : str | None
        Its default branch.
    files : List[tuple[str, str]]
        (label, path) of repo files to link, already known to exist.
    manager_name : str
        The project's manager's name.
    worker_names : List[str] | None
        The project's workers' names (default: one "Worker").

    Returns
    -------
    str
        The message. Links are in angle brackets so Discord shows no previews.
    """
    lines = [f"{PIN_MARKER}**{project_name}**", f"Board: <{board_url}>"]
    if repo is not None:
        lines.append(f"Repo: <https://github.com/{repo}>")
        for label, path in files:
            lines.append(f"{label}: <https://github.com/{repo}/blob/{base}/{path}>")
    workers = ", ".join(worker_names or ["Worker"])
    lines.append(f"Team: {manager_name} (manager), {workers}.")
    lines.append(f"Write here to talk to {manager_name}. Reply to a worker's message to talk to "
                 f"that worker.")
    return "\n".join(lines)


# Whether a message in #general is the owner's broadcast
def is_owner_broadcast(channel_name: str, author_id: int, owner_id: int | None,
                      is_bot: bool) -> bool:
    """
    Return True for a message in #general from the server's owner (the owner, who made it), not a
    bot. Anyone else's message in #general is not a broadcast.
    """
    return (channel_name == GENERAL_CHANNEL and not is_bot and owner_id is not None
            and author_id == owner_id)


# Queue a broadcast for each active project's manager
def queue_broadcast(connection, registry: Registry, text: str,
                    source_prefix: str) -> List[ProjectEntry]:
    """
    Queue the owner's broadcast for every active project's manager, with a note in each project's
    channel. Writes to the state store. Returns the projects it went to (none if none are active).
    source_prefix makes each queued copy unique, so a message seen twice is queued once.
    """
    targets = [entry for entry in registry.entries if entry.active]
    for entry in targets:
        project = entry.project.name
        queued = state.add_message(connection=connection, project=project,
                                   text=f"{state.BROADCAST_START} {text}",
                                   kind=state.MESSAGE_RELAYED,
                                   source_ref=f"{source_prefix}-{project}")
        if queued is not None:
            state.add_alert(connection=connection, project=project, kind=KIND_RELAYED,
                            text=f"Broadcast from {registry.owner}, in #{GENERAL_CHANNEL}: {text}")
    return targets


# The note posted in #general once a broadcast is delivered
def build_delivery_note(managers: List[str]) -> str:
    """Return "Sent to N managers: names." for the managers reached, or a note that none were."""
    if len(managers) == 0:
        return "Sent to no managers: no project is active."
    word = "manager" if len(managers) == 1 else "managers"
    return f"Sent to {len(managers)} {word}: {', '.join(managers)}."


# List the channel names the server should have
@dataclass(frozen=True)
class InboundAttachment:
    """
    One file the owner attached to a message.

    Attributes
    ----------
    filename : str
        The file's name.
    url : str
        Where Discord keeps it.
    text : str | None
        The file's text, for a text-like file within the size limit; None for the others.
    """

    filename: str
    url: str
    text: str | None = None


# Whether an attachment is text the agent should read
def is_text_attachment(filename: str, content_type: str | None) -> bool:
    """Return True for a text-like file: message.txt, a text extension, or a text/* type."""
    lower = filename.lower()
    return (lower == "message.txt" or lower.endswith(TEXT_EXTENSIONS)
            or (content_type or "").startswith("text/"))


# Build the text the agent gets for a message
def build_inbound_text(content: str, attachments: List[InboundAttachment]) -> str:
    """
    Return the message's text: what was typed, then each attachment: its text when it is text,
    else its name and link. Empty when there is nothing at all.
    """
    parts = [content.strip()] if content.strip() != "" else []
    for attachment in attachments:
        if attachment.text is not None:
            parts.append(f"[Attached {attachment.filename}]\n{attachment.text.strip()}")
        else:
            parts.append(f"[Attached {attachment.filename}: {attachment.url}]")
    return "\n\n".join(parts)


# Keep a very long message in a file, with a preview
def store_long_text(text: str, folder: Path, key: str) -> str:
    """
    Return the text, or past LONG_MESSAGE_CHARS: a preview and the path of the whole message,
    saved as message-KEY.md in the folder.
    """
    if len(text) <= LONG_MESSAGE_CHARS:
        return text
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"message-{key}.md"
    path.write_text(text, encoding="utf-8")
    return (f"{text[:LONG_PREVIEW_CHARS].rstrip()}\n\n[The full message, {len(text)} characters, "
            f"is saved at {path}. Read it there.]")


# Read one attachment of an owner's message
async def read_attachment(attachment: discord.Attachment) -> InboundAttachment:
    """Return the attachment, with its text if it is a text file within the size limit."""
    text = None
    if (is_text_attachment(filename=attachment.filename, content_type=attachment.content_type)
            and attachment.size <= ATTACHMENT_READ_BYTES):
        try:
            text = (await attachment.read()).decode("utf-8", errors="replace")
        except (discord.HTTPException, OSError):
            text = None  # Listed by name and link instead
    return InboundAttachment(filename=attachment.filename, url=attachment.url, text=text)


def get_wanted_channels(registry: Registry) -> List[str]:
    """Return needs-you, the overseer's channel (if the platform has one), and one per project."""
    names = [NEEDS_YOU_CHANNEL]
    if registry.overseer is not None:
        names.append(get_channel_name(project_name=registry.overseer.name))
    for entry in registry.entries:
        names.append(get_channel_name(project_name=entry.project.name))
    return names


# ------------------------------------
# --- Bridge
# ------------------------------------

# The bot
class Bridge(discord.Client):
    """
    The Discord bot: sends stored posts and queues the owner's messages.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    start_worker : Callable[[str], None]
        Starts a project's worker, normally as a separate process.
    start_manager : Callable[[str], None]
        Starts a project's manager, normally as a separate process.
    start_overseer : Callable[[], None]
        Starts the platform's overseer, normally as a separate process.
    board_owner : str
        GitHub login that owns the boards, for board links.
    """

    # Set up the client
    def __init__(
        self,
        connection: sqlite3.Connection,
        start_worker: Callable[[str], None],
        start_manager: Callable[[str], None],
        board_owner: str,
        start_overseer: Callable[[], None] | None = None,
    ):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.connection = connection
        self.starters = {"worker": start_worker, "manager": start_manager}
        self.start_overseer = start_overseer
        self.last_wake: Dict[tuple[str, str], datetime] = {}
        self.board_owner = board_owner
        self.loops_until_pins = 0
        self.webhooks: Dict[int, discord.Webhook] = {}

    # Start the send loop once connected
    async def setup_hook(self) -> None:
        self.flush_loop.start()

    # Log the connection
    async def on_ready(self) -> None:
        guild_names = ", ".join(guild.name for guild in self.guilds) or "no server yet"
        print(f"Connected as {self.user} to {guild_names}", flush=True)

    # Make sure the channels exist, and return them by name
    async def ensure_channels(
        self,
        guild: discord.Guild,
        registry: Registry,
    ) -> Dict[str, discord.TextChannel]:
        channels = {channel.name: channel for channel in guild.text_channels}
        for name in get_wanted_channels(registry=registry):
            if name not in channels:
                channels[name] = await guild.create_text_channel(name=name)
                print(f"Created #{name}", flush=True)
        return channels

    # Keep each project channel's pinned message current
    async def refresh_pins(
        self,
        registry: Registry,
        channels: Dict[str, discord.TextChannel],
    ) -> None:
        for entry in registry.entries:
            channel = channels.get(get_channel_name(project_name=entry.project.name))
            if channel is None:
                continue

            # Work out the links from the project's folder
            folder = entry.project.folder
            repo = get_github_repo(folder=folder)
            base = get_default_branch(folder=folder) if repo is not None else None
            files = [
                (label, path) for label, path in PIN_FILES
                if base is not None and has_remote_file(folder=folder, base=base, path=path)
            ]
            board_url = (f"https://github.com/users/{self.board_owner}/projects/"
                         f"{entry.project.board_number}")
            text = build_pin_text(project_name=entry.project.name, board_url=board_url,
                                  repo=repo, base=base, files=files,
                                  manager_name=entry.manager.name,
                                  worker_names=[member.name for member in
                                                [*entry.workers, *entry.shared]])

            # Edit the bot's pin if it differs, or pin a new one
            pinned = None
            async for message in channel.pins(limit=50):
                if message.author == self.user and message.content.startswith(PIN_MARKER):
                    pinned = message
                    break
            if pinned is None:
                message = await channel.send(content=text)
                await message.pin()
                print(f"Pinned links in #{channel.name}", flush=True)
            elif pinned.content != text:
                await pinned.edit(content=text)
                print(f"Updated pinned links in #{channel.name}", flush=True)

    # Find or make the channel's webhook
    async def get_webhook(self, channel: discord.TextChannel) -> discord.Webhook:
        if channel.id not in self.webhooks:
            found = [hook for hook in await channel.webhooks() if hook.name == WEBHOOK_NAME]
            hook = found[0] if len(found) > 0 else await channel.create_webhook(name=WEBHOOK_NAME)
            self.webhooks[channel.id] = hook
        return self.webhooks[channel.id]

    # Send a post as its speaker, returning its Discord message ID
    async def send_as(self, channel: discord.TextChannel, text: str, name: str,
                      attachment: str | None = None) -> str:
        hook = await self.get_webhook(channel=channel)
        extra = {}
        if attachment is not None:
            extra["file"] = discord.File(io.BytesIO(attachment.encode("utf-8")),
                                         filename=ATTACHMENT_NAME)
        sent = await hook.send(content=text, username=name, wait=True,
                               allowed_mentions=discord.AllowedMentions.none(), **extra)
        return str(sent.id)

    # Start a project's worker or manager and remember when
    def wake(self, role: str, project_name: str) -> None:
        overseer = load_registry().overseer
        if overseer is not None and project_name == overseer.name:
            if self.start_overseer is not None:
                self.start_overseer()
        else:
            self.starters[role](project_name)
        self.last_wake[(role, project_name)] = datetime.now(UTC)

    # Send unsent posts, and retry waking projects with waiting messages
    @tasks.loop(seconds=FLUSH_SECONDS)
    async def flush_loop(self) -> None:
        try:
            # Find the server
            if len(self.guilds) == 0:
                return
            guild = self.guilds[0]
            registry = load_registry()
            channels = await self.ensure_channels(guild=guild, registry=registry)

            # Pinned links, now and then
            if self.loops_until_pins <= 0:
                await self.refresh_pins(registry=registry, channels=channels)
                self.loops_until_pins = PIN_REFRESH_LOOPS
            self.loops_until_pins -= 1

            # Send posts
            names = {entry.project.name: entry for entry in registry.entries}
            for row in state.list_unsent_alerts(connection=self.connection):
                channel_name, text = route_post(
                    project_name=row["project"],
                    kind=row["kind"],
                    text=row["text"],
                )
                channel = channels.get(channel_name)
                if channel is None:
                    continue
                speaker = get_speaker(kind=row["kind"])
                entry = names.get(row["project"])
                name = PLATFORM_NAME
                if entry is not None and speaker == SPEAKER_MANAGER:
                    name = entry.manager.name
                if entry is not None and speaker == SPEAKER_WORKER:
                    name = entry.workers[0].name
                name = row["speaker"] or name  # A post that names its speaker uses that name
                # Pings are one short message; any other post is split into parts, or sent as a
                # file past a point (see posts.split_post)
                if channel_name == NEEDS_YOU_CHANNEL:
                    parts, attachment = [text], None
                else:
                    parts, attachment = split_post(text)
                first_id = None
                for index, part in enumerate(parts):
                    last = index == len(parts) - 1
                    sent_id = await self.send_as(channel=channel, text=part, name=name,
                                                 attachment=attachment if last else None)
                    first_id = first_id or sent_id
                state.mark_alert_sent(connection=self.connection, alert_id=row["id"],
                                      discord_message_id=first_id)

            # Retry waking managers (Discord messages) and active workers (card feedback)
            now = datetime.now(UTC)
            active = [entry.project.name for entry in registry.entries if entry.active]
            for role, for_cards in (("manager", False), ("worker", True)):
                waiting = state.list_projects_with_waiting_messages(
                    connection=self.connection,
                    received_before=now - timedelta(seconds=QUIET_SECONDS),
                    for_cards=for_cards,
                )
                for project_name in waiting:
                    if role == "worker" and project_name not in active:
                        continue
                    last = self.last_wake.get((role, project_name))
                    if last is None or now - last >= timedelta(seconds=WAKE_RETRY_SECONDS):
                        self.wake(role=role, project_name=project_name)

        except Exception:
            # Keep the loop alive; the error lands in the journal
            traceback.print_exc()

    # Wait for the connection before the first send
    @flush_loop.before_loop
    async def before_flush_loop(self) -> None:
        await self.wait_until_ready()

    # Queue the owner's message for the worker (a reply to its message) or the manager, and wake it
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.webhook_id is not None or message.guild is None:
            return
        channel_name = getattr(message.channel, "name", "")
        registry = load_registry()

        # What the owner wrote and attached, as the agent reads it; nothing at all is skipped
        attachments = [await read_attachment(item) for item in message.attachments]
        body = build_inbound_text(content=message.content, attachments=attachments)
        if body.strip() == "":
            return

        # A message in #general from the owner goes to every active project's manager, at once
        if channel_name == GENERAL_CHANNEL:
            if is_owner_broadcast(channel_name=channel_name, author_id=message.author.id,
                                  owner_id=message.guild.owner_id, is_bot=message.author.bot):
                targets = queue_broadcast(connection=self.connection, registry=registry,
                                          text=body, source_prefix=f"general-{message.id}")
                await message.add_reaction(RECEIVED_REACTION)
                for entry in targets:
                    self.wake(role="manager", project_name=entry.project.name)
                managers = [f"{entry.manager.name} ({entry.project.name})" for entry in targets]
                await message.channel.send(content=build_delivery_note(managers=managers))
                print(f"Broadcast queued for {len(targets)} manager(s)", flush=True)
            return

        # The overseer's channel. Queued now; the flush loop wakes her once the owner is quiet
        overseer = registry.overseer
        if overseer is not None and channel_name == get_channel_name(project_name=overseer.name):
            text = store_long_text(text=body, folder=INBOX_DIR, key=str(message.id))
            state.add_owner_message(connection=self.connection, project=overseer.name,
                                    speaker=registry.owner, body=text,
                                    quiet_seconds=QUIET_SECONDS)
            await message.add_reaction(RECEIVED_REACTION)
            print(f"Message queued for {overseer.name}", flush=True)
            return

        # Otherwise to a project
        entry = find_project_for_channel(registry=registry, channel_name=channel_name)
        if entry is None:
            return
        project_name = entry.project.name

        # A reply to the worker's message goes to that card's worker
        card = None
        if message.reference is not None and message.reference.message_id is not None:
            found = state.find_card_for_discord_message(
                connection=self.connection,
                discord_message_id=str(message.reference.message_id),
                kinds=WORKER_KINDS,
            )
            if found is not None and found[0] == project_name:
                card = found[1]

        # Queue it (joining a part of a run of parts). The flush loop wakes the manager or the
        # card's worker once the owner has been quiet for QUIET_SECONDS
        text = store_long_text(text=body, folder=entry.project.folder / ".cache" / "inbox",
                               key=str(message.id))
        state.add_owner_message(connection=self.connection, project=project_name,
                                speaker=registry.owner, body=text, card_item_id=card,
                                quiet_seconds=QUIET_SECONDS)
        await message.add_reaction(RECEIVED_REACTION)
        print(f"Message queued for {project_name}"
              f"{'' if card is None else ' about a card'}", flush=True)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the pure channel matching; Discord itself is not used."""

    # Local imports used only by the test
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry

    # A registry with one active and one inactive project
    def make_entry(name: str, active: bool) -> ProjectEntry:
        project = Project(name=name, folder=Path("/tmp/x"), board_number=1, owner="Ada")
        return ProjectEntry(project=project, active=active, daily_cap=10,
                            manager=Member(name="Manager", agent=AGENT_CLAUDE_CODE),
                            workers=[Member(name="Worker", agent=AGENT_QWEN_CODE)])
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    registry = Registry(
        dispatcher=dispatcher,
        entries=[make_entry("Animal Facts", True), make_entry("Weekly Newsletter", False)],
    )

    # Every project gets a channel, active or not, plus needs-you (and the overseer's)
    wanted = get_wanted_channels(registry=registry)
    assert wanted == ["needs-you", "animal-facts", "weekly-newsletter"]
    registry_overseen = Registry(dispatcher=dispatcher, entries=registry.entries,
                                 overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE))
    assert get_wanted_channels(registry=registry_overseen)[:2] == ["needs-you", "overseer"]

    # Messages are matched to any project, but not to needs-you
    entry = find_project_for_channel(registry=registry, channel_name="animal-facts")
    assert entry is not None and entry.project.name == "Animal Facts"
    entry_paused = find_project_for_channel(registry=registry, channel_name="weekly-newsletter")
    assert entry_paused is not None and not entry_paused.active

    # The pin links the board, the repo and the files that exist, without previews
    pin = build_pin_text(project_name="Animal Facts", board_url="https://x/projects/6",
                         repo="s/AnimalFacts", base="master",
                         files=[("Charter", "project/charter.md")])
    assert pin.startswith(PIN_MARKER + "**Animal Facts**")
    assert "Team: Manager (manager), Worker." in pin and "Reply to a worker's message" in pin
    assert "Repo: <https://github.com/s/AnimalFacts>" in pin
    assert "Charter: <https://github.com/s/AnimalFacts/blob/master/project/charter.md>" in pin
    assert "Roadmap" not in pin
    assert build_pin_text(project_name="X", board_url="u", repo=None, base=None,
                          files=[]).count("\n") == 3
    assert find_project_for_channel(registry=registry, channel_name="needs-you") is None

    # Only the server owner's message in #general is a broadcast: not a bot's, not anyone else's
    assert is_owner_broadcast(channel_name="general", author_id=7, owner_id=7, is_bot=False)
    assert not is_owner_broadcast(channel_name="general", author_id=8, owner_id=7, is_bot=False)
    assert not is_owner_broadcast(channel_name="general", author_id=7, owner_id=7, is_bot=True)
    assert not is_owner_broadcast(channel_name="general", author_id=7, owner_id=None, is_bot=False)
    assert not is_owner_broadcast(channel_name="animal-facts", author_id=7, owner_id=7,
                                 is_bot=False)

    # The delivery note names the managers reached
    assert build_delivery_note(managers=["Manager (Animal Facts)"]) == \
        "Sent to 1 manager: Manager (Animal Facts)."
    assert build_delivery_note(managers=["A (X)", "B (Y)"]) == "Sent to 2 managers: A (X), B (Y)."
    assert build_delivery_note(managers=[]).startswith("Sent to no managers")

    # A broadcast is queued for each active project's manager, not paused ones, once per message
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        connection = state.open_state(db_path=Path(folder) / "state.db")
        registry_three = Registry(dispatcher=dispatcher, entries=[
            make_entry("Animal Facts", True), make_entry("Weekly Newsletter", False),
            make_entry("Garden", True)])
        targets = queue_broadcast(connection=connection, registry=registry_three,
                                  text="Style guide v2 is out.", source_prefix="general-1")
        assert [entry.project.name for entry in targets] == ["Animal Facts", "Garden"]
        for name in ["Animal Facts", "Garden"]:
            pending = state.list_pending_messages(connection=connection, project=name)
            assert len(pending) == 1
            assert pending[0].text == f"{state.BROADCAST_START} Style guide v2 is out."
            assert pending[0].kind == state.MESSAGE_RELAYED
        assert state.list_pending_messages(connection=connection, project="Weekly Newsletter") == []
        assert [row["kind"] for row in state.list_unsent_alerts(connection=connection)
                if row["project"] == "Animal Facts"] == [KIND_RELAYED]

        # The same message seen again is queued once
        queue_broadcast(connection=connection, registry=registry_three,
                        text="Style guide v2 is out.", source_prefix="general-1")
        assert len(state.list_pending_messages(connection=connection, project="Garden")) == 1
        connection.close()

    # Attachments: a text file is read into the message, others are listed by name and link, and
    # a message of only attachments is not skipped
    assert is_text_attachment(filename="message.txt", content_type="text/plain")
    assert is_text_attachment(filename="notes.MD", content_type=None)
    assert is_text_attachment(filename="data.bin", content_type="text/csv")
    assert not is_text_attachment(filename="photo.png", content_type="image/png")
    pasted = build_inbound_text(content="", attachments=[InboundAttachment(
        filename="message.txt", url="https://x/m", text="Long paste. " * 1000)])
    assert pasted.startswith("[Attached message.txt]\nLong paste.") and len(pasted) > 10000
    mixed = build_inbound_text(content="See these.", attachments=[
        InboundAttachment(filename="a.png", url="https://x/a.png")])
    assert mixed == "See these.\n\n[Attached a.png: https://x/a.png]"
    assert build_inbound_text(content="  ", attachments=[]) == ""

    # A message up to 100,000 characters is kept whole; longer is saved, with a preview and path
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        assert store_long_text(text="x" * 10000, folder=folder, key="7") == "x" * 10000
        stored = store_long_text(text="z" * 150_000, folder=folder, key="99")
        assert len(stored) < 3000 and "is saved at" in stored
        assert (folder / "message-99.md").read_text(encoding="utf-8") == "z" * 150_000

        # Parts of one message from the owner are joined while the owner is still pasting; a part
        # about a card stays apart; a part after the agent took the message starts a new one
        connection = state.open_state(db_path=folder / "state.db")
        first = state.add_owner_message(connection=connection, project="P", speaker="Shep",
                                        body="Part one", quiet_seconds=60)
        second = state.add_owner_message(connection=connection, project="P", speaker="Shep",
                                         body="Part two", quiet_seconds=60)
        assert first == second
        manager_texts = [message.text for message in state.list_pending_messages(
            connection=connection, project="P") if message.card_item_id is None]
        assert manager_texts == ["Shep: Part one\n\nPart two"]
        card_part = state.add_owner_message(connection=connection, project="P", speaker="Shep",
                                            body="On the card", card_item_id="I_1",
                                            quiet_seconds=60)
        assert card_part != first
        state.mark_messages_consumed(connection=connection, message_ids=[first])
        later = state.add_owner_message(connection=connection, project="P", speaker="Shep",
                                        body="Next", quiet_seconds=60)
        assert later != first

        # The agent is woken only once the owner has been quiet for the window: a part that just
        # arrived is not yet waiting, and an older one is
        now = datetime.now(UTC)
        assert "P" not in state.list_projects_with_waiting_messages(
            connection=connection, received_before=now - timedelta(seconds=QUIET_SECONDS),
            for_cards=False)
        connection.execute("UPDATE messages SET received_at = ? WHERE id = ?",
                           ("2020-01-01T00:00:00+00:00", later))
        connection.commit()
        assert "P" in state.list_projects_with_waiting_messages(
            connection=connection, received_before=now - timedelta(seconds=QUIET_SECONDS),
            for_cards=False)
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
