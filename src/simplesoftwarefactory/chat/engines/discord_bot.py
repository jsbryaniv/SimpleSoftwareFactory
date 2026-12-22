# Documentation
"""
Discord Chat Engine

The only code that talks to Discord. It runs all the time as one bot connected to the owner's server, and carries the
bridge's work (`chat/bridge.py`) over Discord:

- Channels the bridge wants are created when missing, so there are no channel IDs to configure.
- Posts are sent every FLUSH_SECONDS through a webhook per channel, so each shows its speaker's name.
- One pinned message at the top of each project's channel links its board, repo, charter and roadmap. It is edited in
  place when a link changes, checked every PIN_REFRESH_LOOPS sends.
- A person's message is handed to the bridge as it arrives; the 👀 reaction shows it was queued for an agent.
- The server's owner is the platform's owner: only their message in #general is a broadcast.
- A voice note is transcribed on this machine (speech.py) and passed on as "(voice) <words>". A reply that answers
  it, in the same channel, is also sent with a spoken clip of its first part. Both need a [voice] table.

The file is named `discord_bot` so that running it directly does not hide the `discord` library it imports.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.chat.bridge import Wakers
    from simplesoftwarefactory.datatypes.messages import ChatSource

# Regular imports
import io
import asyncio
import traceback
from datetime import datetime, UTC
import discord
from discord.ext import tasks

# Local imports
from simplesoftwarefactory.datatypes.messages import ChatMessage, ChatPost
from simplesoftwarefactory.git_sync import get_default_branch, get_github_repo, has_remote_file
from simplesoftwarefactory.posts import KIND_MANAGER_REPLY, KIND_OVERSEER_REPLY, KIND_REPLY, KIND_REVIEW
from simplesoftwarefactory.posts import get_channel_name
from simplesoftwarefactory.speech import is_audio_file, speakable, synthesize_speech, transcribe_audio
from simplesoftwarefactory.chat.bridge import FLUSH_SECONDS, PIN_FILES, PIN_MARKER, build_pin_text
from simplesoftwarefactory.chat.bridge import get_wanted_channels, list_due_wakes, list_posts, mark_post_sent
from simplesoftwarefactory.chat.bridge import take_message, wake


# ------------------------------------
# --- Constants
# ------------------------------------

# The options of a chat source this engine reads
OPTION_TOKEN       = "token"         # The bot's token
OPTION_BOARD_URL   = "board_url"     # The board's web address, for the pinned links

# The reaction that shows a message was queued for an agent
RECEIVED_REACTION = "👀"

# The longest name Discord gives a thread, in characters
THREAD_NAME_CHARS = 100

# How many send loops pass between checks of the pinned messages
PIN_REFRESH_LOOPS = 30

# The name of the webhook the bot posts through in each channel
WEBHOOK_NAME = "SimpleSoftwareFactory"

# The replies read aloud when they answer a voice note
SPOKEN_KINDS = (KIND_REPLY, KIND_MANAGER_REPLY, KIND_OVERSEER_REPLY)


# ------------------------------------
# --- Voice
# ------------------------------------

# Join the transcripts of a message's voice notes into its words, or None when there are none
def join_transcript(parts: list[str]) -> str | None:
    """
    Return the words of a message's voice notes, joined in order, or None when no note had any words.

    --- Arguments ---
    parts
        The transcript of each voice note, in order; an empty one has no words.
    --- Returns ---
        The joined words, or None.
    """

    # Join the non-empty parts
    words = " ".join(part for part in parts if part).strip()
    return words if words != "" else None


# Compose the text a message is passed on as: its voice words, with anything typed after them
def build_voice_text(words: str, typed: str) -> str:
    """
    Return "(voice) <words>", then the typed text on its own line when there is any.

    --- Arguments ---
    words
        The words the voice notes were transcribed to.
    typed
        The text the message also carried, possibly empty.
    --- Returns ---
        The text to pass on.
    """

    # Tag the words, and keep anything typed after them
    text = f"(voice) {words}"
    return text if typed == "" else f"{text}\n{typed}"

# Whether a stored reply answers a voice note, so that it is read aloud too
def is_reply_to_voice(voice_at: datetime | None, created_at: str, kind: str) -> bool:
    """
    Return True if a reply answers a voice note: a voice note came in on its channel, the reply is a kind that is read
    aloud, and it was stored after the voice note.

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


# ------------------------------------
# --- Bot
# ------------------------------------

# The bot
class DiscordBridge(discord.Client):
    """
    The Discord bot: sends stored posts and hands people's messages to the bridge.

    --- Attributes ---
    connection
        Open state database.
    wakers
        The functions that start agents.
    load
        Reads the platform's projects and agents, called for every loop and message.
    board_url
        The board's web address, for the pinned links.
    last_wake
        When each agent was last started, as (role, name).
    """

    # Set up the client
    def __init__(
            self,
            connection: sqlite3.Connection,
            wakers: Wakers,
            *,
            load: Callable[[], Registry],
            board_url: str,
        ) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.connection = connection
        self.wakers = wakers
        self.load = load
        self.board_url = board_url
        self.last_wake: Dict[Tuple[str, str], datetime] = {}
        self.loops_until_pins = 0
        self.webhooks: Dict[int, discord.Webhook] = {}
        self.voice_channels: Dict[str, datetime] = {}  # Channel -> when its last voice note came in

    # Start the send loop once connected
    async def setup_hook(self) -> None:
        """Start the loop that sends posts."""
        self.flush_loop.start()

    # Log the connection
    async def on_ready(self) -> None:
        """Say which server the bot reached."""
        guild_names = ", ".join(guild.name for guild in self.guilds) or "no server yet"
        print(f"Connected as {self.user} to {guild_names}", flush=True)

    # Make sure the channels exist, and return them by name
    async def ensure_channels(self, guild: discord.Guild, registry: Registry) -> Dict[str, discord.TextChannel]:
        """Create the channels the bridge wants that the server lacks, and return every text channel by name."""
        channels = {channel.name: channel for channel in guild.text_channels}
        for name in get_wanted_channels(registry=registry):
            if name not in channels:
                channels[name] = await guild.create_text_channel(name=name)
                print(f"Created #{name}", flush=True)
        return channels

    # Keep each project channel's pinned message current
    async def refresh_pins(self, registry: Registry, channels: Dict[str, discord.TextChannel]) -> None:
        """Pin each project's links in its channel, or edit the pin when a link changed."""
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
            text = build_pin_text(
                entry.project.name,
                self.board_url,
                repo,
                base,
                files,
                manager_name=entry.manager.name,
                worker_names=[member.name for member in [*entry.workers, *entry.shared]],
            )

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
        """Return the webhook the bot posts through in a channel, making it the first time."""
        if channel.id not in self.webhooks:
            found = [hook for hook in await channel.webhooks() if hook.name == WEBHOOK_NAME]
            hook = found[0] if len(found) > 0 else await channel.create_webhook(name=WEBHOOK_NAME)
            self.webhooks[channel.id] = hook
        return self.webhooks[channel.id]

    # Send a post as its speaker, with an optional voice clip, returning its Discord message ID
    async def send_as(self, channel: discord.TextChannel, text: str, name: str, audio: bytes | None = None) -> str:
        """Send text to a channel under a speaker's name, with a WAV clip attached when there is one, and return the
        new message's ID."""
        hook = await self.get_webhook(channel=channel)
        files = [] if audio is None else [discord.File(io.BytesIO(audio), filename="reply.wav")]
        sent = await hook.send(
            content=text,
            username=name,
            wait=True,
            allowed_mentions=discord.AllowedMentions.none(),
            files=files,
        )
        return str(sent.id)

    # Transcribe a message's voice notes on this machine, or say why there are none
    async def transcribe_voice(self, message: discord.Message, voice_files: list[discord.Attachment],
                               registry: Registry) -> str | None:
        """
        Transcribe a message's voice notes here. When there are no words, or no voice service, the channel is told
        and None is returned.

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

        # Voice notes are off unless config.toml has a [voice] table
        if registry.voice is None:
            await message.channel.send(content="Voice notes are off on this platform. Please type it instead.")
            return None

        # Transcribe each audio attachment, off the event loop
        parts: list[str] = []
        try:
            for attachment in voice_files:
                audio = await attachment.read()
                parts.append(await asyncio.to_thread(
                    transcribe_audio, settings=registry.voice, audio=audio,
                    content_type=attachment.content_type or "audio/ogg"))
        except Exception as error:  # noqa: BLE001
            # Say it failed, in the channel and in the service's log
            print(f"Voice transcription failed: {error}", flush=True)
            await message.channel.send(content="I could not transcribe that voice message. Please type it instead.")
            return None

        # Join the words; an empty transcript is said in the channel
        words = join_transcript(parts)
        if words is None:
            await message.channel.send(
                content="I could not hear any words in that voice message. Please type it instead.")
            return None
        return words

    # The voice clip for a reply that answers a voice note, if it does
    async def spoken_reply(self, registry: Registry, post: ChatPost) -> bytes | None:
        """
        Make a voice clip of a reply that answers a voice note in its channel, from its first part. The channel's voice
        note is then used up. The text is still sent when the clip cannot be made.

        --- Arguments ---
        registry
            The platform's settings, with the [voice] table.
        post
            The reply, with its channel, kind and time.
        --- Returns ---
            The WAV clip, or None when the post does not answer a voice note or speech fails.
        """

        # Only a reply to a waiting voice note is read aloud
        voice_at = self.voice_channels.get(post.channel)
        if registry.voice is None or not is_reply_to_voice(
                voice_at=voice_at, created_at=post.created_at, kind=post.kind):
            return None
        del self.voice_channels[post.channel]

        # Make the clip, off the event loop
        try:
            return await asyncio.to_thread(synthesize_speech, settings=registry.voice, text=speakable(post.text))
        except Exception as error:  # noqa: BLE001
            print(f"Spoken reply failed: {error}", flush=True)
            return None

    # Send unsent posts, and start again the agents whose messages have waited
    @tasks.loop(seconds=FLUSH_SECONDS)
    async def flush_loop(self) -> None:
        """Run one pass of the bridge's outgoing side."""
        try:
            # Find the server and keep its channels
            if len(self.guilds) == 0:
                return
            guild = self.guilds[0]
            registry = self.load()
            channels = await self.ensure_channels(guild=guild, registry=registry)

            # Check the pinned links now and then
            if self.loops_until_pins <= 0:
                await self.refresh_pins(registry=registry, channels=channels)
                self.loops_until_pins = PIN_REFRESH_LOOPS
            self.loops_until_pins -= 1

            # Send the stored posts
            for post in list_posts(self.connection, registry):
                channel = channels.get(post.channel)
                if channel is None:
                    continue
                audio = await self.spoken_reply(registry=registry, post=post)
                message_id = await self.send_as(channel=channel, text=post.text, name=post.speaker, audio=audio)
                mark_post_sent(self.connection, post, message_id)

            # Start again whoever has waited
            for role, name in list_due_wakes(self.connection, registry, self.last_wake):
                wake(registry, self.wakers, self.last_wake, role=role, name=name)

        except Exception:  # noqa: BLE001
            # Keep the loop alive whatever went wrong; the error lands in the service's log
            traceback.print_exc()

    # Wait for the connection before the first send
    @flush_loop.before_loop
    async def before_flush_loop(self) -> None:
        """Hold the send loop until the bot is connected."""
        await self.wait_until_ready()

    # Answer a message without adding to its channel
    async def answer_in_thread(self, message: discord.Message, note: str) -> None:
        """Post a note in a thread on the message it answers, so the channel itself stays clear. Where a thread
        cannot be made, the note is a reply to the message instead."""
        try:
            thread = await message.create_thread(name=note.split(":")[0][:THREAD_NAME_CHARS])
            await thread.send(content=note)
        except discord.HTTPException:
            await message.reply(content=note, mention_author=False)

    # Hand a person's message to the bridge
    async def on_message(self, message: discord.Message) -> None:
        """Queue a person's message for its agent, mark it received, and start the agent."""

        # Leave bots, webhooks and direct messages alone
        if message.author.bot or message.webhook_id is not None or message.guild is None:
            return

        # Start from the typed text, and pick out the audio attachments
        registry = self.load()
        channel_name = getattr(message.channel, "name", "")
        text = message.content.strip()
        voice_files = [attachment for attachment in message.attachments
                       if is_audio_file(content_type=attachment.content_type, filename=attachment.filename)]

        # Transcribe any voice notes, and pass the words on as "(voice) <words>"; the next reply here is read aloud
        if len(voice_files) > 0:
            words = await self.transcribe_voice(message=message, voice_files=voice_files, registry=registry)
            if words is None:
                return
            text = build_voice_text(words=words, typed=text)
            self.voice_channels[channel_name] = datetime.now(UTC)
        if text == "":
            return

        # Report the message the way every chat engine does
        reply_to = None
        if message.reference is not None and message.reference.message_id is not None:
            reply_to = str(message.reference.message_id)
        heard = ChatMessage(
            ref=str(message.id),
            channel=channel_name,
            text=text,
            is_owner=message.guild.owner_id is not None and message.author.id == message.guild.owner_id,
            reply_to=reply_to,
        )

        # Let the bridge queue it, then show it was received and start its agents
        receipt = take_message(self.connection, registry, heard)
        if not receipt.is_taken:
            return
        await message.add_reaction(RECEIVED_REACTION)
        for role, name in receipt.wakes:
            wake(registry, self.wakers, self.last_wake, role=role, name=name)
        if receipt.note is not None:
            await self.answer_in_thread(message, receipt.note)
        print(f"Message in #{heard.channel} queued; started {len(receipt.wakes)} agent(s)", flush=True)


# ------------------------------------
# --- Engine
# ------------------------------------

# Run the bridge on Discord until stopped
def run_chat_discord(
        connection: sqlite3.Connection,
        wakers: Wakers,
        *,
        source: ChatSource,
        load: Callable[[], Registry],
    ) -> None:
    """
    Connect the bot to Discord and carry the bridge's work until the process is stopped.

    --- Arguments ---
    connection
        Open state database.
    wakers
        The functions that start agents.
    source
        The chat, holding the bot's token and the board's web address in its options.
    load
        Reads the platform's projects and agents.
    """

    # Read what the bot needs from the source
    token = source.options.get(OPTION_TOKEN)
    if not isinstance(token, str) or token == "":
        raise ValueError(f"A Discord chat source needs the bot's token in its {OPTION_TOKEN!r} option.")
    board_url = str(source.options.get(OPTION_BOARD_URL, ""))

    # Run the bot
    bridge = DiscordBridge(connection, wakers, load=load, board_url=board_url)
    bridge.run(token=token)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Discord itself is not reached; the bridge's logic is tested in chat/bridge.py."""

    # Import test tools
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.chat.bridge import Wakers

    # A source without a token is refused before anything connects
    wakers = Wakers(start_worker=print, start_manager=print)
    try:
        run_chat_discord(None, wakers, source=ChatSource(engine="discord"), load=lambda: None)  # type: ignore[arg-type]
        raise AssertionError("A source without a token was accepted")
    except ValueError:
        pass

    # The bot is built without connecting, and waits to check pins on its first loop
    import asyncio
    async def build() -> DiscordBridge:
        return DiscordBridge(None, wakers, load=lambda: None, board_url="https://x/1")  # type: ignore[arg-type]
    bridge = asyncio.run(build())
    assert bridge.board_url == "https://x/1" and bridge.loops_until_pins == 0 and bridge.last_wake == {}
    assert bridge.voice_channels == {}

    # Voice words: none means none, parts join in order, and typed text follows the words
    assert join_transcript(["", "  "]) is None and join_transcript(["Hi.", "", "there"]) == "Hi. there"
    assert build_voice_text(words="Hi.", typed="") == "(voice) Hi."
    assert build_voice_text(words="Hi.", typed="Also this.") == "(voice) Hi.\nAlso this."

    # A reply is read aloud only when it answers a voice note in its channel: a speakable kind, stored after it.
    # A naive time counts as UTC, and a bad time is not an answer
    voice_at = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    later = "2026-12-21T12:05:00+00:00"
    assert is_reply_to_voice(voice_at=voice_at, created_at=later, kind=KIND_REPLY)
    assert is_reply_to_voice(voice_at=voice_at, created_at="2026-12-21T12:05:00", kind=KIND_OVERSEER_REPLY)
    assert not is_reply_to_voice(voice_at=None, created_at=later, kind=KIND_REPLY)
    assert not is_reply_to_voice(voice_at=voice_at, created_at="2026-12-21T11:59:00+00:00", kind=KIND_REPLY)
    assert not is_reply_to_voice(voice_at=voice_at, created_at=later, kind=KIND_REVIEW)
    assert not is_reply_to_voice(voice_at=voice_at, created_at="not a time", kind=KIND_REPLY)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
