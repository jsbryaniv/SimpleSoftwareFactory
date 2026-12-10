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
import asyncio
import traceback
from datetime import datetime, timedelta, UTC
import discord
from discord.ext import tasks

# Local imports
from simplesoftwarefactory import state
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.git_sync import get_default_branch, get_github_repo, has_remote_file
from simplesoftwarefactory.posts import NEEDS_YOU_CHANNEL, PLATFORM_NAME, SPEAKER_MANAGER
from simplesoftwarefactory.posts import SPEAKER_WORKER, WORKER_KINDS, get_channel_name, get_speaker
from simplesoftwarefactory.posts import route_post, KIND_RELAYED
from simplesoftwarefactory.posts import KIND_MANAGER_REPLY, KIND_OVERSEER_REPLY, KIND_REPLY
from simplesoftwarefactory.speech import is_audio_file, speakable
from simplesoftwarefactory.speech import synthesize_speech, transcribe_audio

# The replies read aloud when they answer a voice note
SPOKEN_KINDS = (KIND_REPLY, KIND_MANAGER_REPLY, KIND_OVERSEER_REPLY)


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


# Whether a stored reply answers a voice note, so it is read aloud too
def is_reply_to_voice(voice_at: datetime | None, created_at: str, kind: str) -> bool:
    """
    Return True if a reply answers a voice note: a voice note came in on its channel, the reply is
    a speakable kind, and it was stored after the voice note.

    --- Arguments ---
    voice_at
        When the channel's last voice note came in, or None if none is waiting.
    created_at
        When the reply was stored, as an ISO 8601 string.
    kind
        The reply's post kind.

    --- Returns ---
        True if the reply should be read aloud.
    """

    # No voice note waiting, or not a reply that is read aloud
    if voice_at is None or kind not in SPOKEN_KINDS:
        return False

    # Read the stored time; a bad one is not a reply to a voice note
    try:
        stored = datetime.fromisoformat(created_at)
    except ValueError:
        return False

    # Treat a naive time as UTC, then compare
    if stored.tzinfo is None:
        stored = stored.replace(tzinfo=UTC)
    return stored >= voice_at


# The note posted in #general once a broadcast is delivered
def build_delivery_note(managers: List[str]) -> str:
    """Return "Sent to N managers: names." for the managers reached, or a note that none were."""
    if len(managers) == 0:
        return "Sent to no managers: no project is active."
    word = "manager" if len(managers) == 1 else "managers"
    return f"Sent to {len(managers)} {word}: {', '.join(managers)}."


# List the channel names the server should have
def get_wanted_channels(registry: Registry) -> List[str]:
    """Return needs-you, one channel per top agent (the overseer's, and the secretary's, those
    the platform has), and one per project."""
    names = [NEEDS_YOU_CHANNEL]
    for agent in registry.top_agents():
        names.append(get_channel_name(project_name=agent.name))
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
    start_overseer : Callable[[str], None]
        Starts a top agent (the overseer, or the secretary, by name), normally as a separate
        process.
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
        start_overseer: Callable[[str], None] | None = None,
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
        self.voice_channels: Dict[str, datetime] = {}  # Channel -> when a voice note came in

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

    # Send a post as its speaker, with an optional voice clip
    async def send_as(self, channel: discord.TextChannel, text: str, name: str,
                      audio: bytes | None = None) -> str:
        """
        Post a message to a channel through its webhook, as the given speaker.

        --- Arguments ---
        channel
            The channel to post in.
        text
            The message's text.
        name
            The speaker's name, shown as the webhook's name.
        audio
            A WAV clip to attach, or None for text only.

        --- Returns ---
            The Discord message ID of the post.
        """

        # Find the channel's webhook
        hook = await self.get_webhook(channel=channel)

        # Attach the clip, if there is one
        extra = {} if audio is None else {"file": discord.File(io.BytesIO(audio),
                                                               filename="reply.wav")}

        # Post, and return the message ID
        sent = await hook.send(content=text, username=name, wait=True,
                               allowed_mentions=discord.AllowedMentions.none(), **extra)
        return str(sent.id)

    # Transcribe a voice note here, or say why not
    async def transcribe_voice(self, message: discord.Message,
                               voice_files: List[discord.Attachment],
                               registry: Registry) -> str | None:
        """
        Transcribe a message's voice notes on this machine. When there are no words, the channel
        is told so and None is returned.

        --- Arguments ---
        message
            The Discord message with the voice notes.
        voice_files
            The message's audio attachments.
        registry
            The platform's settings, with the [voice] table.

        --- Returns ---
            The words in the voice notes, or None after telling the channel why there are none.
        """

        # Voice notes are off unless platform.toml has a [voice] table
        if registry.voice is None:
            await message.channel.send(content="Voice notes are off on this platform. Please type "
                                               "it instead.")
            return None

        # Transcribe each audio attachment, off the event loop
        parts: List[str] = []
        try:
            for attachment in voice_files:
                audio = await attachment.read()
                parts.append(await asyncio.to_thread(
                    transcribe_audio, settings=registry.voice, audio=audio,
                    content_type=attachment.content_type or "audio/ogg"))
        except Exception as error:

            # Say it failed, in the channel and in the journal
            print(f"Voice transcription failed: {error}", flush=True)
            await message.channel.send(content="I could not transcribe that voice message. Please "
                                               "type it instead.")
            return None

        # Join the words; an empty transcript is said in the channel
        words = " ".join(part for part in parts if part).strip()
        if words == "":
            await message.channel.send(content="I could not hear any words in that voice message. "
                                               "Please type it instead.")
            return None

        # Return the words
        return words

    # The voice clip to read a reply aloud, if it answers a voice note
    async def spoken_reply(self, registry: Registry, channel_name: str, kind: str,
                           created_at: str, text: str) -> bytes | None:
        """
        Make a voice clip of a reply that answers a voice note, from its first part. The channel's
        pending voice note is then used up. The text is still sent when the clip cannot be made.

        --- Arguments ---
        registry
            The platform's settings, with the [voice] table.
        channel_name
            The channel the reply goes to.
        kind
            The reply's post kind.
        created_at
            When the reply was stored, as an ISO 8601 string.
        text
            The reply's text, which is cut to its speakable words.

        --- Returns ---
            The WAV clip, or None when the reply does not answer a voice note or speech fails.
        """

        # Only a reply to a pending voice note is read aloud
        voice_at = self.voice_channels.get(channel_name)
        if registry.voice is None or not is_reply_to_voice(voice_at=voice_at,
                                                           created_at=created_at, kind=kind):
            return None

        # Use up the pending voice note
        del self.voice_channels[channel_name]

        # Make the clip, off the event loop
        try:
            return await asyncio.to_thread(synthesize_speech, settings=registry.voice,
                                           text=speakable(text))
        except Exception as error:

            # The text is still sent without the clip
            print(f"Spoken reply failed: {error}", flush=True)
            return None

    # Start a project's worker or manager and remember when
    def wake(self, role: str, project_name: str) -> None:
        top = load_registry().top_agent_named(project_name)
        if top is not None:
            if self.start_overseer is not None:
                self.start_overseer(top.name)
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
                # Read a reply aloud if it answers a voice note
                audio = await self.spoken_reply(registry=registry, channel_name=channel_name,
                                                kind=row["kind"], created_at=row["created_at"],
                                                text=text)

                # Post the reply, with the clip when there is one
                message_id = await self.send_as(channel=channel, text=text, name=name, audio=audio)
                state.mark_alert_sent(connection=self.connection, alert_id=row["id"],
                                      discord_message_id=message_id)

            # Retry waking managers (Discord messages) and active workers (card feedback)
            now = datetime.now(UTC)
            active = [entry.project.name for entry in registry.entries if entry.active]
            for role, for_cards in (("manager", False), ("worker", True)):
                waiting = state.list_projects_with_waiting_messages(
                    connection=self.connection,
                    received_before=now - timedelta(seconds=FLUSH_SECONDS),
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

        # Start from the typed text, and pick out the audio attachments
        text = message.content.strip()
        voice_files = [attachment for attachment in message.attachments
                       if is_audio_file(content_type=attachment.content_type,
                                        filename=attachment.filename)]

        # Transcribe any voice notes, and pass the words on as "(voice) <words>"
        if len(voice_files) > 0:
            words = await self.transcribe_voice(message=message, voice_files=voice_files,
                                                registry=registry)
            if words is None:
                return
            text = f"(voice) {words}" if text == "" else f"(voice) {words}\n{text}"

            # Mark the channel, so the next reply in it is read aloud too
            self.voice_channels[channel_name] = datetime.now(UTC)

        # Nothing to pass on
        if text == "":
            return

        # A message in #general from the owner goes to every active project's manager; others are
        # ignored
        if channel_name == GENERAL_CHANNEL:
            if is_owner_broadcast(channel_name=channel_name, author_id=message.author.id,
                                 owner_id=message.guild.owner_id, is_bot=message.author.bot):
                targets = queue_broadcast(connection=self.connection, registry=registry,
                                          text=text,
                                          source_prefix=f"general-{message.id}")
                await message.add_reaction(RECEIVED_REACTION)
                for entry in targets:
                    self.wake(role="manager", project_name=entry.project.name)
                managers = [f"{entry.manager.name} ({entry.project.name})" for entry in targets]
                await message.channel.send(content=build_delivery_note(managers=managers))
                print(f"Broadcast queued for {len(targets)} manager(s)", flush=True)
            return

        # A message in a top agent's channel (the overseer's, or the secretary's) goes to that agent
        top = next((agent for agent in registry.top_agents()
                    if channel_name == get_channel_name(project_name=agent.name)), None)
        if top is not None:
            state.add_message(connection=self.connection, project=top.name,
                              text=f"{registry.owner}: {text}")
            await message.add_reaction(RECEIVED_REACTION)
            self.wake(role="manager", project_name=top.name)
            print(f"Message queued for {top.name}", flush=True)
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

        # Queue and wake
        state.add_message(connection=self.connection, project=project_name,
                          text=f"{registry.owner}: {text}", card_item_id=card)
        await message.add_reaction(RECEIVED_REACTION)
        if card is None:
            self.wake(role="manager", project_name=project_name)
            print(f"Message queued for {project_name}'s manager", flush=True)
        elif entry.active:
            self.wake(role="worker", project_name=project_name)
            print(f"Message queued for {project_name}'s worker", flush=True)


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
    registry_secretary = Registry(dispatcher=dispatcher, entries=registry.entries,
                                  overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE),
                                  secretary=Member(name="Secretary", agent=AGENT_CLAUDE_CODE))
    assert get_wanted_channels(registry=registry_secretary)[:3] == [
        "needs-you", "overseer", "secretary"]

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

    # A reply is read aloud when it is a speakable reply stored after a voice note in its channel:
    # not a card's worker's move, not one stored before the voice note, not without a voice note
    from simplesoftwarefactory.posts import KIND_BLOCKED
    voice_at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    after = "2026-12-10T12:01:00+00:00"
    before = "2026-12-10T11:59:00+00:00"
    assert is_reply_to_voice(voice_at=voice_at, created_at=after, kind=KIND_OVERSEER_REPLY)
    assert is_reply_to_voice(voice_at=voice_at, created_at=after, kind=KIND_MANAGER_REPLY)
    assert not is_reply_to_voice(voice_at=voice_at, created_at=before, kind=KIND_OVERSEER_REPLY)
    assert not is_reply_to_voice(voice_at=voice_at, created_at=after, kind=KIND_BLOCKED)
    assert not is_reply_to_voice(voice_at=None, created_at=after, kind=KIND_OVERSEER_REPLY)
    assert not is_reply_to_voice(voice_at=voice_at, created_at="not a time", kind=KIND_REPLY)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
