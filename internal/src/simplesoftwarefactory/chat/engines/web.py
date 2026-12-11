# Documentation
"""
Web Chat Engine

A chat the platform hosts itself: one web page, served from this machine, with a channel for each project and the
shared ones, where the owner writes to the agents and reads what they post. It needs no account anywhere and no
package beyond Python's own. The messages are kept in a small database of its own beside the platform's state.

It listens on this machine only unless platform.toml says otherwise:

    [engines]
    chat = "web"

    [web]                 # Optional
    host = "127.0.0.1"    # "0.0.0.0" lets other machines on the network open the page
    port = 8765

Whoever can open the page writes as the owner, so a page served to other machines should have a password: set
WEB_CHAT_PASSWORD in the .env and the browser asks for it (any user name). The password crosses the network as it is
typed, so serve it only on a network you trust, or behind something that adds HTTPS.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from datetime import datetime
    from typing import Callable, Dict, List, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.messages import ChatSource

# Regular imports
import hmac
import json
import time
import base64
import sqlite3
import threading
import socketserver
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.datatypes.messages import ChatMessage
from simplesoftwarefactory.chat.bridge import Wakers, get_wanted_channels, list_due_wakes, list_posts
from simplesoftwarefactory.chat.bridge import mark_post_sent, take_message, wake


# ------------------------------------
# --- Constants
# ------------------------------------

# The options of a web chat source
OPTION_HOST      = "host"        # The address to listen on
OPTION_PORT      = "port"        # The port to listen on
OPTION_PATH      = "path"        # The file the messages are kept in
OPTION_TOKEN     = "token"       # The page's password, from the .env; without one the page is open
OPTION_BOARD_URL = "board_url"   # The board's web address, linked from the page

# What they are when the config sets none
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = STATE_HOME / "simplesoftwarefactory" / "chat.db"

# How long the bridge rests between passes, in seconds
PASS_SECONDS = 2.0

# The names messages are posted under
SPEAKER_OWNER    = "You"
SPEAKER_PLATFORM = "Platform"

# Most messages one request returns, and the longest message taken
MESSAGE_LIMIT = 200
TEXT_LIMIT    = 20000

# The chat's own tables
SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    name TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS messages (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    channel  TEXT NOT NULL,
    speaker  TEXT NOT NULL,
    text     TEXT NOT NULL,
    sent_at  REAL NOT NULL,
    is_owner INTEGER NOT NULL DEFAULT 0,
    reply_to INTEGER,
    is_read  INTEGER NOT NULL DEFAULT 0,
    is_taken INTEGER NOT NULL DEFAULT 0
);
"""

# The page: channels on the left, the open channel's messages on the right, and a box to write in
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SimpleSoftwareFactory</title>
<style>
  :root { color-scheme: light dark; --line: #8884; --soft: #8882; --accent: #2f6fde; }
  * { box-sizing: border-box; }
  body { margin: 0; height: 100vh; display: flex; font: 15px/1.45 system-ui, sans-serif; }
  nav { width: 14rem; border-right: 1px solid var(--line); padding: .75rem; overflow-y: auto; }
  nav h1 { font-size: 1rem; margin: 0 0 .75rem; }
  nav button { display: block; width: 100%; text-align: left; padding: .35rem .5rem; margin-bottom: 2px;
               border: 0; border-radius: 6px; background: none; color: inherit; font: inherit; cursor: pointer; }
  nav button.open { background: var(--soft); font-weight: 600; }
  nav a { display: block; margin-top: 1rem; padding: 0 .5rem; color: var(--accent); }
  main { flex: 1; display: flex; flex-direction: column; min-width: 0; }
  #messages { flex: 1; overflow-y: auto; padding: 1rem; }
  .message { margin-bottom: .8rem; max-width: 60rem; }
  .message .who { font-weight: 600; }
  .message .when, .message .mark { color: #888; font-size: .8rem; margin-left: .4rem; }
  .message .text { white-space: pre-wrap; overflow-wrap: anywhere; }
  .message .quote { border-left: 3px solid var(--line); padding-left: .5rem; color: #888; font-size: .85rem;
                    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .message button { border: 0; background: none; color: var(--accent); cursor: pointer; font-size: .8rem; }
  form { border-top: 1px solid var(--line); padding: .75rem; }
  #replying { color: #888; font-size: .85rem; margin-bottom: .35rem; }
  .row { display: flex; gap: .5rem; }
  textarea { flex: 1; resize: vertical; min-height: 2.6rem; padding: .5rem; font: inherit; border-radius: 6px;
             border: 1px solid var(--line); background: transparent; color: inherit; }
  form button[type=submit] { padding: 0 1rem; border: 0; border-radius: 6px; background: var(--accent);
                             color: white; font: inherit; cursor: pointer; }
</style>
</head>
<body>
<nav><h1>SimpleSoftwareFactory</h1><div id="channels"></div><span id="board"></span></nav>
<main>
  <div id="messages"></div>
  <form id="form">
    <div id="replying" hidden></div>
    <div class="row">
      <textarea id="text" placeholder="Write a message. Enter sends; Shift+Enter makes a new line."></textarea>
      <button type="submit">Send</button>
    </div>
  </form>
</main>
<script>
  let channel = null, lastId = 0, replyTo = null;
  const byId = (id) => document.getElementById(id);
  const element = (tag, className, text) => {
    const made = document.createElement(tag);
    if (className) made.className = className;
    if (text !== undefined) made.textContent = text;
    return made;
  };
  const texts = {};
  function setReply(message) {
    replyTo = message ? message.id : null;
    byId("replying").hidden = !message;
    if (message) byId("replying").textContent = "Replying to " + message.speaker + ": " + message.text.slice(0, 80);
  }
  function show(message) {
    texts[message.id] = message.speaker + ": " + message.text;
    const box = element("div", "message");
    const head = element("div");
    head.append(element("span", "who", message.speaker));
    head.append(element("span", "when", new Date(message.sent_at * 1000).toLocaleString()));
    if (message.is_owner && message.is_taken) head.append(element("span", "mark", "received"));
    const reply = element("button", "", "Reply");
    reply.type = "button";
    reply.onclick = () => { setReply(message); byId("text").focus(); };
    head.append(reply);
    box.append(head);
    if (message.reply_to && texts[message.reply_to]) box.append(element("div", "quote", texts[message.reply_to]));
    box.append(element("div", "text", message.text));
    byId("messages").append(box);
  }
  async function loadChannels() {
    const reply = await (await fetch("api/channels")).json();
    if (!channel && reply.channels.length) channel = reply.channels[0];
    const list = byId("channels");
    list.replaceChildren();
    for (const name of reply.channels) {
      const button = element("button", name === channel ? "open" : "", "# " + name);
      button.onclick = () => { channel = name; lastId = 0; setReply(null); byId("messages").replaceChildren();
                               loadChannels(); loadMessages(); };
      list.append(button);
    }
    const board = byId("board");
    board.replaceChildren();
    if (reply.board_url) {
      const link = element("a", "", "Open the board");
      link.href = reply.board_url; link.target = "_blank"; link.rel = "noopener";
      board.append(link);
    }
  }
  async function loadMessages() {
    if (!channel) return;
    const asked = channel;
    const address = "api/messages?channel=" + encodeURIComponent(asked) + "&after=" + lastId;
    const reply = await (await fetch(address)).json();
    if (asked !== channel) return;
    const pane = byId("messages");
    const atEnd = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 80;
    for (const message of reply.messages) { show(message); lastId = Math.max(lastId, message.id); }
    if (reply.messages.length && atEnd) pane.scrollTop = pane.scrollHeight;
  }
  async function send() {
    const text = byId("text").value.trim();
    if (!text || !channel) return;
    byId("text").value = "";
    await fetch("api/messages", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({channel: channel, text: text, reply_to: replyTo}),
    });
    setReply(null);
    loadMessages();
  }
  byId("form").onsubmit = (event) => { event.preventDefault(); send(); };
  byId("text").onkeydown = (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); send(); }
  };
  loadChannels().then(loadMessages);
  setInterval(loadMessages, 3000);
  setInterval(loadChannels, 30000);
</script>
</body>
</html>
"""


# ------------------------------------
# --- The chat's own store
# ------------------------------------

# Open the chat's database
def open_chat(path: Path) -> sqlite3.Connection:
    """
    Open the file a web chat's messages are kept in, making it and its tables if they are not there.

    --- Arguments ---
    path
        The file.
    --- Returns ---
        An open connection, with rows read by column name.
    """

    # Open the file and make sure of the tables
    path.parent.mkdir(parents=True, exist_ok=True)
    chat = sqlite3.connect(path, timeout=30.0)
    chat.row_factory = sqlite3.Row
    chat.executescript(SCHEMA)

    # Return output
    return chat


# Add a message to a channel
def add_chat_message(
        chat: sqlite3.Connection,
        channel: str,
        speaker: str,
        text: str,
        *,
        is_owner: bool = False,
        reply_to: int | None = None,
        now: float | None = None,
    ) -> int:
    """
    Store one message in a channel. Writes to the chat's database.

    --- Arguments ---
    chat
        The chat's open database.
    channel
        The channel's name.
    speaker
        The name it is shown under.
    text
        What it says.
    is_owner
        Whether a person wrote it on the page, so the bridge has yet to read it.
    reply_to
        The ID of the message it replies to, or None.
    now
        When it was sent, in seconds since 1970. None means the clock's.
    --- Returns ---
        The message's ID.
    """

    # Insert the row
    cursor = chat.execute(
        "INSERT INTO messages (channel, speaker, text, sent_at, is_owner, reply_to) VALUES (?, ?, ?, ?, ?, ?)",
        (channel, speaker, text, time.time() if now is None else now, int(is_owner), reply_to),
    )
    chat.commit()
    message_id = int(cursor.lastrowid or 0)

    # Return output
    return message_id


# List a channel's messages
def list_chat_messages(chat: sqlite3.Connection, channel: str, *, after: int = 0) -> List[Dict[str, object]]:
    """
    Return a channel's messages after a given one, oldest first, as the page reads them.

    --- Arguments ---
    chat
        The chat's open database.
    channel
        The channel's name.
    after
        The ID of the last message already seen; 0 returns the newest ones there are.
    --- Returns ---
        At most MESSAGE_LIMIT messages, each a dictionary of its columns.
    """

    # The newest ones at first, then whatever came since
    if after <= 0:
        rows = chat.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE channel = ? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (channel, MESSAGE_LIMIT),
        ).fetchall()
    else:
        rows = chat.execute(
            "SELECT * FROM messages WHERE channel = ? AND id > ? ORDER BY id LIMIT ?",
            (channel, after, MESSAGE_LIMIT),
        ).fetchall()
    messages = [
        {
            "id": row["id"],
            "speaker": row["speaker"],
            "text": row["text"],
            "sent_at": row["sent_at"],
            "is_owner": bool(row["is_owner"]),
            "is_taken": bool(row["is_taken"]),
            "reply_to": row["reply_to"],
        }
        for row in rows
    ]

    # Return output
    return messages


# List the channels
def list_chat_channels(chat: sqlite3.Connection) -> List[str]:
    """Return the chat's channel names, in the order they were made."""
    names = [str(row["name"]) for row in chat.execute("SELECT name FROM channels ORDER BY rowid")]
    return names


# ------------------------------------
# --- The bridge
# ------------------------------------

# Run one pass of the bridge
def run_pass(
        connection: sqlite3.Connection,
        chat: sqlite3.Connection,
        wakers: Wakers,
        registry: Registry,
        last_wake: Dict[Tuple[str, str], datetime],
    ) -> None:
    """
    Make one pass over a web chat: keep its channels, take in what was written on the page, send the stored posts,
    and start again any agent whose messages have waited. Writes to both databases.

    --- Arguments ---
    connection
        Open state database.
    chat
        The chat's open database.
    wakers
        The functions that start agents.
    registry
        The platform's projects and agents.
    last_wake
        When the bridge last started each agent, as (role, name). Updated in place.
    """

    # Keep the channels
    for name in get_wanted_channels(registry=registry):
        chat.execute("INSERT OR IGNORE INTO channels (name) VALUES (?)", (name,))
    chat.commit()

    # Take in what was written on the page
    rows = chat.execute("SELECT * FROM messages WHERE is_owner = 1 AND is_read = 0 ORDER BY id").fetchall()
    for row in rows:
        message = ChatMessage(
            ref=str(row["id"]),
            channel=str(row["channel"]),
            text=str(row["text"]),
            reply_to=str(row["reply_to"]) if row["reply_to"] is not None else None,
        )
        receipt = take_message(connection, registry, message)
        chat.execute("UPDATE messages SET is_read = 1, is_taken = ? WHERE id = ?", (int(receipt.is_taken), row["id"]))
        chat.commit()
        for role, name in receipt.wakes:
            wake(registry, wakers, last_wake, role=role, name=name)
        if receipt.note is not None:
            add_chat_message(chat, message.channel, SPEAKER_PLATFORM, receipt.note)

    # Send the stored posts
    channels = set(list_chat_channels(chat))
    for post in list_posts(connection, registry):
        if post.channel not in channels:
            continue
        message_id = add_chat_message(chat, post.channel, post.speaker, post.text)
        mark_post_sent(connection, post, str(message_id))

    # Start again whoever has waited
    for role, name in list_due_wakes(connection, registry, last_wake):
        wake(registry, wakers, last_wake, role=role, name=name)


# ------------------------------------
# --- The page's server
# ------------------------------------

# Build the class that answers the page's requests
def build_handler(path: Path, *, password: str, board_url: str) -> type[BaseHTTPRequestHandler]:
    """
    Return the request handler for one web chat: the page itself, and the three calls the page makes.

    --- Arguments ---
    path
        The file the messages are kept in; each request opens it for itself.
    password
        The password the browser must give. Empty leaves the page open.
    board_url
        The board's web address, linked from the page. Empty shows no link.
    --- Returns ---
        The handler class.
    """

    # The handler, closed over this chat's settings
    class ChatHandler(BaseHTTPRequestHandler):
        """Answers one request to the chat's page."""

        # Stay quiet: the bridge's log is for the bridge
        def log_message(self, format: str, *arguments: object) -> None:  # noqa: A002
            return

        # Send a reply
        def reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="SimpleSoftwareFactory"')
            self.end_headers()
            self.wfile.write(body)

        # Send a reply as JSON
        def reply_json(self, status: int, document: Dict[str, object]) -> None:
            self.reply(status, json.dumps(document).encode(), "application/json")

        # Check the browser's password
        def is_allowed(self) -> bool:
            if password == "":
                return True
            given = ""
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):
                try:
                    given = base64.b64decode(header[6:]).decode().partition(":")[2]
                except ValueError:
                    given = ""
            is_right = hmac.compare_digest(given.encode(), password.encode())
            if not is_right:
                self.reply(401, b"Password needed.", "text/plain")
            return is_right

        # The page, the channels and a channel's messages
        def do_GET(self) -> None:  # noqa: N802
            if not self.is_allowed():
                return
            address = urlparse(self.path)
            query = parse_qs(address.query)
            if address.path in ("/", "/index.html"):
                self.reply(200, PAGE.encode(), "text/html; charset=utf-8")
                return
            chat = open_chat(path)
            try:
                if address.path == "/api/channels":
                    self.reply_json(200, {"channels": list_chat_channels(chat), "board_url": board_url})
                elif address.path == "/api/messages":
                    channel = query.get("channel", [""])[0]
                    after_text = query.get("after", ["0"])[0]
                    after = int(after_text) if after_text.isdigit() else 0
                    self.reply_json(200, {"messages": list_chat_messages(chat, channel, after=after)})
                else:
                    self.reply(404, b"Not found.", "text/plain")
            finally:
                chat.close()

        # A message written on the page
        def do_POST(self) -> None:  # noqa: N802
            if not self.is_allowed():
                return
            if urlparse(self.path).path != "/api/messages":
                self.reply(404, b"Not found.", "text/plain")
                return
            length_text = self.headers.get("Content-Length", "0")
            length = int(length_text) if length_text.isdigit() else 0
            try:
                document = json.loads(self.rfile.read(min(length, 4 * TEXT_LIMIT)) or b"{}")
            except ValueError:
                document = None
            channel = document.get("channel") if isinstance(document, dict) else None
            text = document.get("text") if isinstance(document, dict) else None
            reply_to = document.get("reply_to") if isinstance(document, dict) else None
            chat = open_chat(path)
            try:
                is_good = (
                    isinstance(channel, str)
                    and channel in list_chat_channels(chat)
                    and isinstance(text, str)
                    and 0 < len(text.strip()) <= TEXT_LIMIT
                )
                if not is_good or not isinstance(channel, str) or not isinstance(text, str):
                    self.reply_json(400, {"error": "A message needs a known channel and some text."})
                    return
                message_id = add_chat_message(
                    chat,
                    channel,
                    SPEAKER_OWNER,
                    text.strip(),
                    is_owner=True,
                    reply_to=reply_to if isinstance(reply_to, int) else None,
                )
                self.reply_json(200, {"id": message_id})
            finally:
                chat.close()

    # Return output
    return ChatHandler


# The page's server
class ChatServer(ThreadingHTTPServer):
    """A threaded HTTP server that starts at once: it skips the lookup of this machine's own name, which the
    standard server makes when it binds and which can take many seconds."""

    # Handler threads end with the process
    daemon_threads = True

    # Bind without looking up the machine's name
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = int(self.server_address[1])


# Start serving the page
def start_server(path: Path, *, host: str, port: int, password: str, board_url: str) -> ThreadingHTTPServer:
    """
    Start the page's server in a thread of its own.

    --- Arguments ---
    path
        The file the messages are kept in.
    host
        The address to listen on.
    port
        The port to listen on; 0 picks a free one.
    password
        The password the browser must give. Empty leaves the page open.
    board_url
        The board's web address, linked from the page.
    --- Returns ---
        The running server; `shutdown()` stops it.
    """

    # Start it
    handler = build_handler(path, password=password, board_url=board_url)
    server = ChatServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # Return output
    return server


# Run the bridge until stopped
def run_chat_web(
        connection: sqlite3.Connection,
        wakers: Wakers,
        *,
        source: ChatSource,
        load: Callable[[], Registry],
    ) -> None:
    """
    Serve the chat's page and carry messages between it and the state store until interrupted.

    --- Arguments ---
    connection
        Open state database.
    wakers
        The functions that start agents.
    source
        The chat: where to listen, where its messages are kept, and its password.
    load
        Reads the platform's projects and agents, called again on every pass.
    """

    # Read the options
    host = str(source.options.get(OPTION_HOST, DEFAULT_HOST))
    port = int(source.options.get(OPTION_PORT, DEFAULT_PORT))
    path = Path(str(source.options.get(OPTION_PATH, DEFAULT_PATH))).expanduser()
    password = str(source.options.get(OPTION_TOKEN, ""))
    board_url = str(source.options.get(OPTION_BOARD_URL, ""))

    # Serve the page, and make passes until interrupted
    chat = open_chat(path)
    server = start_server(path, host=host, port=port, password=password, board_url=board_url)
    print(f"Chat page: http://{host}:{server.server_address[1]}/", flush=True)
    last_wake: Dict[Tuple[str, str], datetime] = {}
    try:
        while True:
            run_pass(connection, chat, wakers, load(), last_wake)
            time.sleep(PASS_SECONDS)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        chat.close()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Serves the page on a free local port, for the length of the test."""

    # Import test tools
    import tempfile
    import urllib.error
    import urllib.request
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.alerts import add_alert
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.posts import KIND_MOVED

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

    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        path = Path(folder) / "chat" / "chat.db"
        chat = open_chat(path)
        started: List[Tuple[str, str]] = []
        wakers = Wakers(
            start_worker=lambda name: started.append(("worker", name)),
            start_manager=lambda name: started.append(("manager", name)),
        )
        last_wake: Dict[Tuple[str, str], datetime] = {}

        # The first pass makes the channels and sends a worker's post under the worker's name
        add_alert(connection=connection, project="Garden", kind=KIND_MOVED, text="Moved to Review", card_item_id="c1")
        run_pass(connection, chat, wakers, registry, last_wake)
        assert list_chat_channels(chat) == ["needs-you", "garden"]
        posted = list_chat_messages(chat, "garden")
        assert [(message["speaker"], message["text"]) for message in posted] == [("Bill", "Moved to Review")]

        # The page is served, and reads the channels and their messages
        server = start_server(path, host="127.0.0.1", port=0, password="", board_url="https://board.example/1")
        base = f"http://127.0.0.1:{server.server_address[1]}"
        def call(
                address: str,
                document: Dict[str, object] | None = None,
                *,
                password: str | None = None,
            ) -> Tuple[int, bytes]:
            data = json.dumps(document).encode() if document is not None else None
            request = urllib.request.Request(base + address, data=data)
            if password is not None:
                request.add_header("Authorization", "Basic " + base64.b64encode(f"ada:{password}".encode()).decode())
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as error:
                return error.code, error.read()
        status, body = call("/")
        assert status == 200 and b"<title>SimpleSoftwareFactory</title>" in body
        status, body = call("/api/channels")
        assert json.loads(body) == {"channels": ["needs-you", "garden"], "board_url": "https://board.example/1"}
        status, body = call("/api/messages?channel=garden&after=0")
        assert [message["text"] for message in json.loads(body)["messages"]] == ["Moved to Review"]
        assert call("/api/nothing")[0] == 404

        # A reply written on the page reaches the worker of the card it is about, and is marked received
        post_id = int(str(posted[0]["id"]))
        status, body = call("/api/messages", {"channel": "garden", "text": " Looks good ", "reply_to": post_id})
        assert status == 200
        assert call("/api/messages", {"channel": "elsewhere", "text": "Hello?"})[0] == 400
        assert call("/api/messages", {"channel": "garden", "text": "  "})[0] == 400
        run_pass(connection, chat, wakers, registry, last_wake)
        written = list_chat_messages(chat, "garden", after=post_id)
        assert [(m["speaker"], m["text"], m["is_taken"]) for m in written] == [("You", "Looks good", True)]
        assert started == [("worker", "Garden")]
        pending = list_pending_messages(connection=connection, project="Garden")
        assert len(pending) == 1 and "Looks good" in pending[0].text and pending[0].card_item_id == "c1"

        # A message is taken in once
        run_pass(connection, chat, wakers, registry, last_wake)
        assert len(list_pending_messages(connection=connection, project="Garden")) == 1
        server.shutdown()
        server.server_close()

        # With a password, nothing is served without it
        locked = start_server(path, host="127.0.0.1", port=0, password="tulips", board_url="")
        base = f"http://127.0.0.1:{locked.server_address[1]}"
        assert call("/")[0] == 401 and call("/api/channels", password="roses")[0] == 401
        assert call("/api/messages", {"channel": "garden", "text": "Hi"})[0] == 401
        assert call("/api/channels", password="tulips")[0] == 200
        locked.shutdown()
        locked.server_close()
        chat.close()
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
