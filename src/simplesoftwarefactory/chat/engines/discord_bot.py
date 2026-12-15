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
import traceback
import discord
from discord.ext import tasks

# Local imports
from simplesoftwarefactory.datatypes.messages import ChatMessage
from simplesoftwarefactory.git_sync import get_default_branch, get_github_repo, has_remote_file
from simplesoftwarefactory.posts import get_channel_name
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

    # Send a post as its speaker, returning its Discord message ID
    async def send_as(self, channel: discord.TextChannel, text: str, name: str) -> str:
        """Send text to a channel under a speaker's name, and return the new message's ID."""
        hook = await self.get_webhook(channel=channel)
        sent = await hook.send(
            content=text,
            username=name,
            wait=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return str(sent.id)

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
                message_id = await self.send_as(channel=channel, text=post.text, name=post.speaker)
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

        # Report the message the way every chat engine does
        reply_to = None
        if message.reference is not None and message.reference.message_id is not None:
            reply_to = str(message.reference.message_id)
        heard = ChatMessage(
            ref=str(message.id),
            channel=getattr(message.channel, "name", ""),
            text=message.content,
            is_owner=message.guild.owner_id is not None and message.author.id == message.guild.owner_id,
            reply_to=reply_to,
        )

        # Let the bridge queue it, then show it was received and start its agents
        registry = self.load()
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

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
