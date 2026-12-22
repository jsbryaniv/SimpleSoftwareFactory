# Documentation
"""
Web Board Engine

A board the platform hosts itself: every project's cards in a small database beside the platform's state, and one web
page that shows them in columns, where the owner adds, edits and moves cards. It needs no account anywhere and no
package beyond Python's own. The page is served with the web chat when that is the chat, and by
`simplesoftwarefactory.commands.pages` otherwise.

    [engines]
    board = "web"

    [web]                              # Optional; shared with the web chat
    host = "127.0.0.1"
    port = 8765
    url  = "http://127.0.0.1:8765"     # The address links to the board use, if not the one above

A card belongs to one project, by the project's repo, and is numbered across the whole board. The board follows no
pull requests: the platform tracks those itself.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, Dict, List, Tuple
    from simplesoftwarefactory.utils.web_pages import PageRequest, Route

# Regular imports
import json
import sqlite3
from pathlib import Path
from dataclasses import replace

# Local imports
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.datatypes.cards import ATTRIBUTE_BY_FIELD, Board, BoardSource, Card, CardField, Label
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.utils.web_pages import METHOD_GET, METHOD_POST, PageReply, reply_error, reply_json


# ------------------------------------
# --- Constants
# ------------------------------------

# The options of a web board source
OPTION_PATH = "board_path"   # The file the cards are kept in
OPTION_URL  = "url"          # The address the pages are reached at, for links
OPTION_HOST = "host"         # The address the pages listen on, used for links when no url is set
OPTION_PORT = "port"         # The port the pages listen on
OPTION_REPO = "repo"         # The project whose cards a source is narrowed to

# What they are when the config sets none
DEFAULT_PATH = STATE_DIR / "board.db"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# The board's name, and where its page is on the server
BOARD_TITLE = "Board"
PAGE_PATH   = "/board"

# The keys of the board's own notes
META_WORKERS = "workers"
META_README  = "readme"

# The card columns the page may set as plain text, and the longest text taken for one
TEXT_COLUMNS = ("title", "body", "done_when", "worker", "base_branch", "start", "repeat", "repeat_until", "due")
TEXT_LIMIT   = 50000

# The board's own tables
SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    number        INTEGER PRIMARY KEY AUTOINCREMENT,
    repo          TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL,
    position      REAL NOT NULL,
    is_open       INTEGER NOT NULL DEFAULT 1,
    labels        TEXT NOT NULL DEFAULT '[]',
    blockers      TEXT NOT NULL DEFAULT '[]',
    done_when     TEXT,
    worker        TEXT,
    base_branch   TEXT,
    start         TEXT,
    repeat        TEXT,
    repeat_until  TEXT,
    due           TEXT,
    repos         TEXT NOT NULL DEFAULT '',
    close_comment TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# The page: a column for each status, a card for each piece of work, and a form to add or change one
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Board</title>
<style>
  :root { color-scheme: light dark; --line: #8884; --soft: #8882; --accent: #2f6fde; }
  * { box-sizing: border-box; }
  body { margin: 0; height: 100vh; display: flex; flex-direction: column; font: 14px/1.4 system-ui, sans-serif; }
  header { display: flex; gap: .75rem; align-items: center; padding: .6rem 1rem; border-bottom: 1px solid var(--line); }
  header h1 { font-size: 1rem; margin: 0 1rem 0 0; }
  header a { color: var(--accent); }
  header .space { flex: 1; }
  button, select, input, textarea { font: inherit; color: inherit; }
  button.main { padding: .35rem .9rem; border: 0; border-radius: 6px; background: var(--accent); color: white;
                cursor: pointer; }
  button.plain { padding: .35rem .9rem; border: 1px solid var(--line); border-radius: 6px; background: none;
                 cursor: pointer; }
  select, input, textarea { padding: .35rem .5rem; border: 1px solid var(--line); border-radius: 6px;
                            background: transparent; }
  #columns { flex: 1; display: flex; gap: .6rem; padding: .75rem; overflow-x: auto; align-items: stretch; }
  .column { flex: 1 0 13rem; max-width: 22rem; display: flex; flex-direction: column; background: var(--soft);
            border-radius: 8px; min-height: 0; }
  .column h2 { font-size: .85rem; margin: 0; padding: .6rem .7rem .3rem; }
  .column h2 span { color: #888; font-weight: normal; margin-left: .3rem; }
  .column .cards { flex: 1; overflow-y: auto; padding: .3rem .5rem .6rem; min-height: 3rem; }
  .column.over { outline: 2px dashed var(--accent); }
  .card { background: Canvas; border: 1px solid var(--line); border-radius: 6px; padding: .5rem .6rem;
          margin-bottom: .45rem; cursor: pointer; }
  .card .title { font-weight: 600; overflow-wrap: anywhere; }
  .card .more { color: #888; font-size: .8rem; margin-top: .2rem; }
  .card .label { display: inline-block; border: 1px solid var(--line); border-radius: 99px; padding: 0 .45rem;
                 font-size: .75rem; margin: .25rem .25rem 0 0; }
  dialog { width: min(44rem, 94vw); border: 1px solid var(--line); border-radius: 10px; padding: 1rem 1.2rem; }
  dialog h2 { margin: 0 0 .7rem; font-size: 1rem; }
  dialog label { display: block; font-size: .8rem; color: #888; margin-top: .55rem; }
  dialog input[type=text], dialog textarea, dialog select { width: 100%; }
  dialog textarea { min-height: 7rem; resize: vertical; }
  dialog .pair { display: grid; grid-template-columns: 1fr 1fr; gap: 0 .8rem; }
  dialog .checks { margin-top: .6rem; display: flex; gap: 1.2rem; }
  dialog .checks label { display: inline; color: inherit; font-size: .9rem; margin: 0; }
  dialog .buttons { display: flex; gap: .5rem; margin-top: 1rem; }
  dialog .buttons .space { flex: 1; }
  #problem { color: #c33; margin-top: .6rem; }
  details { padding: 0 1rem .6rem; color: #888; }
  details pre { white-space: pre-wrap; font: inherit; }
</style>
</head>
<body>
<header>
  <h1>Board</h1>
  <select id="project"></select>
  <button class="main" id="add">Add a card</button>
  <span class="space"></span>
  <a href="/">Chat</a>
</header>
<div id="columns"></div>
<details><summary>How this board works</summary><pre id="readme"></pre></details>
<dialog id="editor">
  <form id="form" method="dialog">
    <h2 id="heading"></h2>
    <label>Title</label><input type="text" id="title" required>
    <label>Description</label><textarea id="body"></textarea>
    <label>Done when</label><input type="text" id="done_when">
    <div class="pair">
      <div><label>Project</label><select id="repo"></select></div>
      <div><label>Status</label><select id="status"></select></div>
      <div><label>Worker</label><select id="worker"></select></div>
      <div><label>Base branch</label><input type="text" id="base_branch"></div>
      <div><label>Start</label><input type="text" id="start" placeholder="2026-12-01T07:00:00-07:00"></div>
      <div><label>Due</label><input type="text" id="due"></div>
      <div><label>Repeat</label><input type="text" id="repeat" placeholder="1h, 1d, 1w"></div>
      <div><label>Repeat until</label><input type="text" id="repeat_until"></div>
      <div><label>Other repos</label><input type="text" id="repos" placeholder="owner/name, owner/name"></div>
      <div><label>Blocked by (card numbers)</label><input type="text" id="blockers" placeholder="3, 7"></div>
    </div>
    <div class="checks">
      <span><input type="checkbox" id="owner-review"> <label for="owner-review">owner-review</label></span>
      <span><input type="checkbox" id="auto-merge"> <label for="auto-merge">auto-merge</label></span>
    </div>
    <div id="problem"></div>
    <div class="buttons">
      <button class="main" type="submit">Save</button>
      <button class="plain" type="button" id="top">Move to top</button>
      <span class="space"></span>
      <button class="plain" type="button" id="close">Close the card</button>
      <button class="plain" type="button" id="cancel">Cancel</button>
    </div>
  </form>
</dialog>
<script>
  let board = {statuses: [], cards: [], projects: {}, workers: {}, readme: ""};
  let editing = null;
  const TEXTS = ["title", "body", "done_when", "base_branch", "start", "due", "repeat", "repeat_until"];
  const byId = (id) => document.getElementById(id);
  const element = (tag, className, text) => {
    const made = document.createElement(tag);
    if (className) made.className = className;
    if (text !== undefined) made.textContent = text;
    return made;
  };
  const option = (value, text) => { const made = element("option", "", text); made.value = value; return made; };
  async function post(address, document) {
    const response = await fetch(address, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(document),
    });
    const reply = await response.json();
    if (!response.ok) throw new Error(reply.error || "The change was refused.");
    return reply;
  }
  function draw() {
    const chosen = byId("project").value;
    const select = byId("project");
    select.replaceChildren(option("", "Every project"));
    for (const [repo, name] of Object.entries(board.projects)) select.append(option(repo, name));
    select.value = chosen in board.projects ? chosen : "";
    const columns = byId("columns");
    columns.replaceChildren();
    for (const status of board.statuses) {
      const isShown = (card) => card.status === status && (!select.value || card.repo === select.value);
      const cards = board.cards.filter(isShown);
      const column = element("div", "column");
      const heading = element("h2", "", status);
      heading.append(element("span", "", String(cards.length)));
      const list = element("div", "cards");
      column.append(heading, list);
      column.ondragover = (event) => { event.preventDefault(); column.classList.add("over"); };
      column.ondragleave = () => column.classList.remove("over");
      column.ondrop = async (event) => {
        event.preventDefault();
        column.classList.remove("over");
        await post("api/board/card?number=" + event.dataTransfer.getData("text/plain"), {status: status});
        load();
      };
      for (const card of cards) {
        const box = element("div", "card");
        box.draggable = true;
        box.ondragstart = (event) => event.dataTransfer.setData("text/plain", String(card.number));
        box.onclick = () => edit(card);
        box.append(element("div", "title", "#" + card.number + " " + card.title));
        const more = [board.projects[card.repo] || card.repo, card.worker].filter(Boolean);
        if (card.blockers.length) more.push("blocked by " + card.blockers.map((number) => "#" + number).join(", "));
        if (card.start) more.push("starts " + card.start);
        if (more.length) box.append(element("div", "more", more.join(" · ")));
        for (const label of card.labels) box.append(element("span", "label", label));
        list.append(box);
      }
      columns.append(column);
    }
    byId("readme").textContent = board.readme;
  }
  function edit(card) {
    editing = card;
    byId("heading").textContent = card ? "Card #" + card.number : "New card";
    byId("problem").textContent = "";
    for (const name of TEXTS) byId(name).value = card ? card[name] || "" : "";
    byId("repos").value = card ? card.repos.join(", ") : "";
    byId("blockers").value = card ? card.blockers.join(", ") : "";
    byId("repo").replaceChildren();
    for (const [repo, name] of Object.entries(board.projects)) byId("repo").append(option(repo, name));
    byId("repo").value = card ? card.repo : byId("project").value || Object.keys(board.projects)[0] || "";
    byId("repo").disabled = Boolean(card);
    byId("status").replaceChildren(...board.statuses.map((status) => option(status, status)));
    byId("status").value = card ? card.status : "To Do";
    byId("worker").replaceChildren(option("", "The project's first worker"));
    for (const [name, role] of Object.entries(board.workers)) {
      byId("worker").append(option(name, name + " (" + role + ")"));
    }
    byId("worker").value = card ? card.worker || "" : "";
    for (const label of ["owner-review", "auto-merge"]) {
      byId(label).checked = card ? card.labels.includes(label) : false;
    }
    byId("top").hidden = byId("close").hidden = !card;
    byId("editor").showModal();
  }
  async function save() {
    const document = {status: byId("status").value, worker: byId("worker").value, repos: byId("repos").value};
    for (const name of TEXTS) document[name] = byId(name).value;
    document.blockers = byId("blockers").value.split(",").map((text) => parseInt(text.replace("#", ""), 10))
                                              .filter((number) => !isNaN(number));
    const others = editing ? editing.labels.filter((label) => !["owner-review", "auto-merge"].includes(label)) : [];
    document.labels = others.concat(["owner-review", "auto-merge"].filter((label) => byId(label).checked));
    if (editing) return post("api/board/card?number=" + editing.number, document);
    document.repo = byId("repo").value;
    return post("api/board/cards", document);
  }
  async function act(change) {
    try { await change(); byId("editor").close(); load(); }
    catch (error) { byId("problem").textContent = error.message; }
  }
  async function load() {
    board = await (await fetch("api/board")).json();
    draw();
  }
  byId("form").onsubmit = (event) => { event.preventDefault(); act(save); };
  byId("cancel").onclick = () => byId("editor").close();
  byId("top").onclick = () => act(() => post("api/board/card?number=" + editing.number, {after: null}));
  byId("close").onclick = () => {
    const comment = prompt("Why is this card closed? (It is dropped, not done.)");
    if (comment !== null) act(() => post("api/board/close?number=" + editing.number, {comment: comment}));
  };
  byId("add").onclick = () => edit(null);
  byId("project").onchange = draw;
  load();
  setInterval(() => { if (!byId("editor").open) load(); }, 10000);
</script>
</body>
</html>
"""


# ------------------------------------
# --- The board's own store
# ------------------------------------

# Open the board's database
def open_board(path: Path) -> sqlite3.Connection:
    """
    Open the file a web board's cards are kept in, making it and its tables if they are not there.

    --- Arguments ---
    path
        The file.
    --- Returns ---
        An open connection, with rows read by column name.
    """

    # Open the file and make sure of the tables
    path.parent.mkdir(parents=True, exist_ok=True)
    store = sqlite3.connect(path, timeout=30.0)
    store.row_factory = sqlite3.Row
    store.executescript(SCHEMA)

    # Return output
    return store


# Find the file a source's cards are kept in
def get_board_path(source: BoardSource) -> Path:
    """Return the file a web board source keeps its cards in: its `board_path` option, or the default."""
    path = Path(str(source.options.get(OPTION_PATH, DEFAULT_PATH))).expanduser()
    return path


# Find the address the pages are reached at
def get_pages_url(source: BoardSource) -> str:
    """Return the address of the server the board's page is on: the `url` option, or the host and port it listens
    on."""
    host = source.options.get(OPTION_HOST, DEFAULT_HOST)
    port = source.options.get(OPTION_PORT, DEFAULT_PORT)
    url = str(source.options.get(OPTION_URL, f"http://{host}:{port}")).rstrip("/")
    return url


# Split a line of comma-separated names
def split_names(text: str | None) -> Tuple[str, ...]:
    """Return the non-empty names in a comma-separated line."""
    names = tuple(part.strip() for part in (text or "").split(",") if part.strip() != "")
    return names


# Read cards from the store
def read_cards(store: sqlite3.Connection, *, repo: str | None = None, url: str = "") -> List[Card]:
    """
    Return the board's open cards, top first.

    --- Arguments ---
    store
        The board's open database.
    repo
        The project whose cards to return, by its repo. None returns every project's.
    url
        The address of the pages, for each card's own link.
    --- Returns ---
        The cards, each blocked only by cards that are still open.
    """

    # Read the open cards, and which numbers are still open at all
    rows = store.execute("SELECT * FROM cards WHERE is_open = 1 ORDER BY position, number").fetchall()
    numbers_open = {int(row["number"]) for row in rows}
    cards = [
        Card(
            card_id=str(row["number"]),
            title=str(row["title"]),
            body=str(row["body"]),
            status=Status(row["status"]),
            number=int(row["number"]),
            url=f"{url}{PAGE_PATH}#card-{row['number']}",
            labels=tuple(json.loads(row["labels"])),
            blockers=tuple(number for number in json.loads(row["blockers"]) if number in numbers_open),
            done_when=row["done_when"],
            worker=row["worker"],
            base_branch=row["base_branch"],
            start=row["start"],
            repeat=row["repeat"],
            repeat_until=row["repeat_until"],
            due=row["due"],
            repos=split_names(row["repos"]),
            ref=str(row["repo"]),
        )
        for row in rows
        if repo is None or str(row["repo"]).lower() == repo.lower()
    ]

    # Return output
    return cards


# Change some of a card's columns
def update_card(store: sqlite3.Connection, number: int, **columns: object) -> None:
    """
    Set some columns of one card. Writes to the board's database.

    --- Arguments ---
    store
        The board's open database.
    number
        The card's number.
    columns
        The columns to set, by name; the names come from this module, never from a request.
    """

    # Set the columns
    if len(columns) == 0:
        return
    assignments = ", ".join(f"{name} = ?" for name in columns)
    store.execute(f"UPDATE cards SET {assignments} WHERE number = ?", (*columns.values(), number))  # noqa: S608
    store.commit()


# Add a card to the store
def insert_card(
        store: sqlite3.Connection,
        *,
        repo: str,
        title: str,
        body: str,
        status: Status,
        done_when: str | None,
        worker: str | None,
        labels: Tuple[str, ...],
    ) -> int:
    """
    Add a card at the bottom of the board. Writes to the board's database.

    --- Arguments ---
    store
        The board's open database.
    repo
        The project it belongs to, by its repo.
    title
        Card title.
    body
        Card description.
    status
        The column it starts in.
    done_when
        How the worker knows the card is finished.
    worker
        The team member assigned to it.
    labels
        Labels to put on it.
    --- Returns ---
        The new card's number.
    """

    # Put it below every other card
    bottom = store.execute("SELECT COALESCE(MAX(position), 0) AS bottom FROM cards").fetchone()["bottom"]
    cursor = store.execute(
        "INSERT INTO cards (repo, title, body, status, position, labels, done_when, worker) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (repo, title, body, status.value, float(bottom) + 1.0, json.dumps(list(labels)), done_when, worker),
    )
    store.commit()
    number = int(cursor.lastrowid or 0)

    # Return output
    return number


# Place a card right after another
def place_card(store: sqlite3.Connection, number: int, *, after: int | None) -> None:
    """
    Move a card right after another, or to the top. Writes to the board's database.

    --- Arguments ---
    store
        The board's open database.
    number
        The card to place.
    after
        The number of the card it goes right after, or None for the top.
    """

    # Take the card out of the order, put it back in its new place, and number the places again
    rows = store.execute("SELECT number FROM cards ORDER BY position, number").fetchall()
    order = [int(row["number"]) for row in rows if int(row["number"]) != number]
    index = 0 if after is None or after not in order else order.index(after) + 1
    order.insert(index, number)
    store.executemany("UPDATE cards SET position = ? WHERE number = ?", list(enumerate(order, start=1)))
    store.commit()


# Close a card in the store
def shut_card(store: sqlite3.Connection, number: int, *, comment: str, is_done: bool) -> None:
    """
    Close a card with a comment; a finished one moves to Done. Writes to the board's database.

    --- Arguments ---
    store
        The board's open database.
    number
        The card to close.
    comment
        What to keep on the card as it closes.
    is_done
        True if its work was finished, False if it was dropped.
    """

    # Close it; cards it blocked are freed when they are next read
    update_card(store, number, is_open=0, close_comment=comment)
    if is_done:
        update_card(store, number, status=Status.DONE.value)


# Read one of the board's notes
def read_meta(store: sqlite3.Connection, key: str, default: str) -> str:
    """Return one of the board's own notes (its workers, its description), or the default if it was never set."""
    row = store.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    value = str(row["value"]) if row is not None else default
    return value


# ------------------------------------
# --- The engine
# ------------------------------------

# Open the store a board or source points at
def _open(source: BoardSource) -> sqlite3.Connection:
    """Open the database of a web board source."""
    store = open_board(get_board_path(source))
    return store


# Read the board
def load_board_web(source: BoardSource) -> Board:
    """
    Read a project's open cards from the web board.

    --- Arguments ---
    source
        The board source, narrowed to a project by its `repo` option, or every project's cards without one.
    --- Returns ---
        The open cards, top first.
    """

    # Read the cards
    store = _open(source)
    try:
        cards = read_cards(store, repo=source.options.get(OPTION_REPO), url=get_pages_url(source))
    finally:
        store.close()
    board = Board(source=source, title=BOARD_TITLE, cards=cards)

    # Return output
    return board


# Keep one project's cards of the whole board
def narrow_board_web(board: Board, *, repo: str) -> Board:
    """
    Return one project's cards out of a snapshot of every project's.

    --- Arguments ---
    board
        A snapshot read from a source without a `repo` option.
    repo
        The project's repo, as owner/name.
    --- Returns ---
        The project's cards, on a board whose source is narrowed to the project.
    """

    # Keep the project's cards, and aim later changes at the project
    source = replace(board.source, options={**board.source.options, OPTION_REPO: repo})
    cards = [card for card in board.cards if str(card.ref).lower() == repo.lower()]
    board_project = Board(source=source, title=board.title, cards=cards)

    # Return output
    return board_project


# Add a card at the bottom of the board
def add_card_web(
        board: Board,
        *,
        title: str,
        body: str,
        status: Status,
        done_when: str | None,
        worker: str | None,
        labels: Tuple[str, ...],
    ) -> Card:
    """
    Add a card to the web board, in the project its source is narrowed to.

    --- Arguments ---
    board
        The board to add to.
    title
        Card title.
    body
        Card description.
    status
        The column it starts in.
    done_when
        How the worker knows the card is finished.
    worker
        The team member assigned to it.
    labels
        Labels to put on it.
    --- Returns ---
        The new card, with its number.
    """

    # Add it and read it back
    repo = str(board.source.options.get(OPTION_REPO, ""))
    store = _open(board.source)
    try:
        number = insert_card(
            store,
            repo=repo,
            title=title,
            body=body,
            status=status,
            done_when=done_when,
            worker=worker,
            labels=labels,
        )
        cards = read_cards(store, url=get_pages_url(board.source))
    finally:
        store.close()
    card = next(card for card in cards if card.number == number)

    # Return output
    return card


# Change one card through its source's store
def _change(board: Board, card: Card, **columns: object) -> None:
    """Set some columns of a card on its board."""
    store = _open(board.source)
    try:
        update_card(store, int(card.card_id), **columns)
    finally:
        store.close()


# Change a card's title or description
def edit_card_web(board: Board, card: Card, *, title: str | None, body: str | None) -> None:
    """
    Change a card's title, description or both.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    title
        The new title, or None to keep it.
    body
        The new description, or None to keep it.
    """

    # Change what was given
    columns = {name: text for name, text in (("title", title), ("body", body)) if text is not None}
    _change(board, card, **columns)


# Move a card to another column
def move_card_web(board: Board, card: Card, *, status: Status) -> None:
    """
    Set a card's status.

    --- Arguments ---
    board
        The card's board.
    card
        The card to move.
    status
        The column it moves to.
    """

    # Set the status
    _change(board, card, status=status.value)


# Set one of a card's fields
def set_card_field_web(board: Board, card: Card, *, name: CardField, text: str | None) -> None:
    """
    Set or clear one of a card's fields.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    name
        The field to set.
    text
        Its new value, or None to clear it.
    """

    # Store the value under the field's column; the repos column is never empty of text
    value = ", ".join(split_names(text)) if name == CardField.REPOS else text
    _change(board, card, **{ATTRIBUTE_BY_FIELD[name]: value})


# Move a card up or down its board
def set_card_position_web(board: Board, card: Card, *, after: Card | None) -> None:
    """
    Place a card right after another, or at the top.

    --- Arguments ---
    board
        The card's board.
    card
        The card to place.
    after
        The card it goes right after, or None for the top.
    """

    # Place it
    store = _open(board.source)
    try:
        place_card(store, int(card.card_id), after=int(after.card_id) if after is not None else None)
    finally:
        store.close()


# Put a label on a card or take it off
def set_card_label_web(board: Board, card: Card, *, label: str, is_on: bool) -> None:
    """
    Add or remove one of a card's labels.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    label
        The label.
    is_on
        True to add it, False to remove it.
    """

    # Rebuild the stored labels with or without this one
    store = _open(board.source)
    try:
        row = store.execute("SELECT labels FROM cards WHERE number = ?", (int(card.card_id),)).fetchone()
        labels = [kept for kept in json.loads(row["labels"]) if kept != label] + ([label] if is_on else [])
        update_card(store, int(card.card_id), labels=json.dumps(labels))
    finally:
        store.close()


# Mark a card as blocked by another, or free it
def set_card_blocker_web(board: Board, card: Card, *, blocker: Card, is_blocking: bool) -> None:
    """
    Link or unlink a card that blocks another.

    --- Arguments ---
    board
        The cards' board.
    card
        The card that waits.
    blocker
        The card it waits for.
    is_blocking
        True to link them, False to unlink them.
    """

    # Rebuild the stored blockers with or without this one
    number = int(blocker.card_id)
    store = _open(board.source)
    try:
        row = store.execute("SELECT blockers FROM cards WHERE number = ?", (int(card.card_id),)).fetchone()
        blockers = [kept for kept in json.loads(row["blockers"]) if kept != number] + ([number] if is_blocking else [])
        update_card(store, int(card.card_id), blockers=json.dumps(blockers))
    finally:
        store.close()


# Close a card
def close_card_web(board: Board, card: Card, *, comment: str, is_done: bool) -> None:
    """
    Close a card with a comment, which frees the cards it blocked.

    --- Arguments ---
    board
        The card's board.
    card
        The card to close.
    comment
        What to keep on the card as it closes.
    is_done
        True if its work was finished, False if it was dropped.
    """

    # Close it
    store = _open(board.source)
    try:
        shut_card(store, int(card.card_id), comment=comment, is_done=is_done)
    finally:
        store.close()


# Say where the board's page is
def get_board_url_web(source: BoardSource) -> str | None:
    """
    Return the web address of the board's page.

    --- Arguments ---
    source
        The board source.
    --- Returns ---
        The address.
    """

    # The page is on the pages' server
    url = f"{get_pages_url(source)}{PAGE_PATH}"

    # Return output
    return url


# Say what closes a card from a pull request
def get_closing_text_web(board: Board, card: Card) -> str | None:
    """
    Return None: the web board does not follow pull requests, so the platform tracks them itself.

    --- Arguments ---
    board
        The card's board.
    card
        The card the pull request is for.
    --- Returns ---
        None, always.
    """

    # The web board has no closing keyword
    text = None

    # Return output
    return text


# Make the board ready for the teams that use it
def prepare_board_web(source: BoardSource, *, workers: Dict[str, str], readme: str) -> List[str]:
    """
    Record the team members cards can be assigned to, and the board's description, for its page.

    --- Arguments ---
    source
        The board source.
    workers
        Every team member's name, with its role.
    readme
        The board's description.
    --- Returns ---
        One line per thing that changed.
    """

    # Record what differs
    store = _open(source)
    lines = []
    try:
        notes = ((META_WORKERS, json.dumps(workers), "workers updated with the teams' names"),
                 (META_README, readme, "README updated"))
        for key, value, line in notes:
            if read_meta(store, key, "") != value:
                store.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
                lines.append(f"board: {line}")
        store.commit()
    finally:
        store.close()

    # Return output
    return lines


# ------------------------------------
# --- The page
# ------------------------------------

# Turn a card into what the page reads
def describe_card(card: Card) -> Dict[str, object]:
    """Return a card as the JSON object the page draws it from."""
    described = {
        "number": card.number,
        "repo": card.ref,
        "title": card.title,
        "body": card.body,
        "status": card.status.value if card.status is not None else "",
        "labels": list(card.labels),
        "blockers": list(card.blockers),
        "repos": list(card.repos),
        **{name: getattr(card, name) for name in TEXT_COLUMNS if name not in ("title", "body")},
    }
    return described


# Read the changes a request asks for
def read_changes(document: Dict[str, object], numbers: List[int]) -> Dict[str, object]:
    """
    Turn what the page sent about a card into the columns to set. Raises ValueError for a value that can't be kept.

    --- Arguments ---
    document
        The request's JSON object; only the names it carries are changed.
    numbers
        The numbers of the cards there are, so a card is blocked only by a real one.
    --- Returns ---
        The columns to set, by name.
    """

    # Plain text: a title can't be emptied, and the other fields are cleared by an empty value
    columns: Dict[str, object] = {}
    for name in TEXT_COLUMNS:
        if name not in document:
            continue
        value = document[name]
        if not isinstance(value, str) or len(value) > TEXT_LIMIT:
            raise ValueError(f"The card's {name.replace('_', ' ')} has to be text.")
        text = value.strip()
        if name == "title" and text == "":
            raise ValueError("A card needs a title.")
        columns[name] = text if text != "" or name in ("title", "body") else None

    # The status, the other repos, the labels and the blockers
    if "status" in document:
        if document["status"] not in [status.value for status in Status]:
            raise ValueError(f"Unknown status {document['status']!r}.")
        columns["status"] = document["status"]
    if "repos" in document:
        columns["repos"] = ", ".join(split_names(str(document["repos"])))
    labels = document.get("labels")
    if isinstance(labels, list):
        columns["labels"] = json.dumps([str(label) for label in labels if str(label).strip() != ""])
    blockers = document.get("blockers")
    if isinstance(blockers, list):
        unknown = [number for number in blockers if number not in numbers]
        if len(unknown) > 0:
            raise ValueError(f"There is no card {unknown[0]!r} to be blocked by.")
        columns["blockers"] = json.dumps(blockers)

    # Return output
    return columns


# Build the board's page
def build_board_route(path: Path, *, list_projects: Callable[[], Dict[str, str]]) -> Route:
    """
    Return the route for the web board: the page itself, and the calls the page makes to read and change cards.

    --- Arguments ---
    path
        The file the cards are kept in; each request opens it for itself.
    list_projects
        Returns the projects cards can belong to, each repo with its project's name.
    --- Returns ---
        The route, for `start_pages`.
    """

    # Answer one of the page's calls against the open store
    def answer_call(request: PageRequest, store: sqlite3.Connection) -> PageReply:
        cards = read_cards(store)
        numbers = [card.number or 0 for card in cards]
        document = request.document or {}

        # The whole board
        if request.method == METHOD_GET:
            board = {
                "statuses": [status.value for status in Status],
                "cards": [describe_card(card) for card in cards],
                "projects": list_projects(),
                "workers": json.loads(read_meta(store, META_WORKERS, "{}")),
                "readme": read_meta(store, META_README, ""),
            }
            return reply_json(board)

        # A new card
        if request.path == "/api/board/cards":
            if document.get("repo") not in list_projects():
                raise ValueError("A card needs one of the platform's projects.")
            columns = read_changes({"status": Status.TODO.value, **document}, numbers)
            if "title" not in columns:
                raise ValueError("A card needs a title.")
            number = insert_card(
                store,
                repo=str(document["repo"]),
                title=str(columns.pop("title")),
                body=str(columns.pop("body", "")),
                status=Status(columns.pop("status")),
                done_when=None,
                worker=None,
                labels=(),
            )
            update_card(store, number, **columns)
            return reply_json({"number": number})

        # A change to a card there is
        number_text = request.query.get("number", "")
        number = int(number_text) if number_text.isdigit() else 0
        if number not in numbers:
            return reply_error(f"There is no open card {number_text!r}.", status=404)
        if request.path == "/api/board/close":
            shut_card(store, number, comment=str(document.get("comment", "")), is_done=False)
        else:
            update_card(store, number, **read_changes(document, [other for other in numbers if other != number]))
            if "after" in document:
                after = document["after"]
                place_card(store, number, after=after if isinstance(after, int) else None)
        return reply_json({"number": number})

    # Answer the board's own requests, and leave the rest to other routes
    def route(request: PageRequest) -> PageReply | None:
        if request.method == METHOD_GET and request.path == PAGE_PATH:
            return PageReply(body=PAGE.encode())
        paths_get = ("/api/board",)
        paths_post = ("/api/board/cards", "/api/board/card", "/api/board/close")
        is_call = (request.method == METHOD_GET and request.path in paths_get) or (
            request.method == METHOD_POST and request.path in paths_post
        )
        if not is_call:
            return None
        store = open_board(path)
        try:
            reply = answer_call(request, store)
        except ValueError as error:
            reply = reply_error(str(error))
        finally:
            store.close()
        return reply

    # Return output
    return route


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Keeps a board in a temporary folder; the page's calls are made without a server."""

    # Import test tools
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "board" / "board.db"
        shared = BoardSource(engine="web", options={OPTION_PATH: str(path), OPTION_URL: "http://pages.example/"})
        garden = replace(shared, options={**shared.options, OPTION_REPO: "ada/garden"})
        pond = replace(shared, options={**shared.options, OPTION_REPO: "ada/pond"})
        def load(source: BoardSource) -> List[Card]:
            return load_board_web(source).cards
        def find(number: int) -> Card:
            return next(card for card in load(shared) if card.number == number)

        # Cards are numbered across the board, and each project sees its own
        board = load_board_web(garden)
        first = add_card_web(board, title="Plant tulips", body="", status=Status.TODO, done_when="They bloom.",
                             worker=None, labels=())
        second = add_card_web(board, title="Dig beds", body="", status=Status.BACKLOG, done_when=None, worker="Sprout",
                              labels=(Label.AUTO_MERGE,))
        third = add_card_web(load_board_web(pond), title="Fill pond", body="", status=Status.TODO, done_when=None,
                             worker=None, labels=())
        assert [(card.number, card.title) for card in load(garden)] == [(1, "Plant tulips"), (2, "Dig beds")]
        assert [card.number for card in load(pond)] == [3] and [card.number for card in load(shared)] == [1, 2, 3]

        # One read of the whole board gives each project the board its own read would
        whole = load_board_web(shared)
        assert narrow_board_web(whole, repo="ada/garden") == load_board_web(garden)
        assert narrow_board_web(whole, repo="Ada/Pond").cards == load(pond)
        assert (second.worker, second.labels, first.done_when) == ("Sprout", ("auto-merge",), "They bloom.")
        assert first.url == "http://pages.example/board#card-1"
        assert get_board_url_web(shared) == "http://pages.example/board"
        assert get_board_url_web(BoardSource(engine="web", options={"port": 9000})) == "http://127.0.0.1:9000/board"

        # Each change is kept
        edit_card_web(board, first, title="Plant red tulips", body=None)
        move_card_web(board, first, status=Status.IN_PROGRESS)
        set_card_field_web(board, first, name=CardField.START, text="2026-12-01T07:00:00-07:00")
        set_card_field_web(board, first, name=CardField.REPOS, text="ada/site,  ada/docs")
        set_card_field_web(board, second, name=CardField.WORKER, text=None)
        set_card_label_web(board, second, label=Label.OWNER_REVIEW, is_on=True)
        set_card_label_web(board, second, label=Label.AUTO_MERGE, is_on=False)
        set_card_blocker_web(board, second, blocker=first, is_blocking=True)
        changed = find(1)
        assert (changed.title, changed.status, changed.start) == (
            "Plant red tulips", Status.IN_PROGRESS, "2026-12-01T07:00:00-07:00")
        assert changed.repos == ("ada/site", "ada/docs")
        assert (find(2).worker, find(2).labels, find(2).blockers) == (None, ("owner-review",), (1,))

        # A card is placed after another, or at the top
        set_card_position_web(board, third, after=None)
        assert [card.number for card in load(shared)] == [3, 1, 2]
        set_card_position_web(board, third, after=first)
        assert [card.number for card in load(shared)] == [1, 3, 2]

        # Closing a card takes it off the board and frees what it blocked
        close_card_web(board, first, comment="Bloomed.", is_done=True)
        assert [card.number for card in load(garden)] == [2] and find(2).blockers == ()
        assert get_closing_text_web(board, second) is None

        # Preparing the board records the teams and the description, once
        workers = {"Gardener": "manager", "Sprout": "worker"}
        assert len(prepare_board_web(shared, workers=workers, readme="How it works.")) == 2
        assert prepare_board_web(shared, workers=workers, readme="How it works.") == []

        # The page reads the whole board, with the projects cards can belong to
        route = build_board_route(path, list_projects=lambda: {"ada/garden": "Garden", "ada/pond": "Pond"})
        def call(
                method: str,
                address: str,
                document: Dict[str, object] | None = None,
                **query: str,
            ) -> Tuple[int, Dict[str, object]]:
            from simplesoftwarefactory.utils.web_pages import PageRequest as Request
            reply = route(Request(method=method, path=address, query=query, document=document))
            assert reply is not None
            return reply.status, json.loads(reply.body) if reply.content_type == "application/json" else {}
        status, document = call("GET", "/api/board")
        assert status == 200 and document["projects"] == {"ada/garden": "Garden", "ada/pond": "Pond"}
        assert document["workers"] == workers and document["readme"] == "How it works."
        assert isinstance(document["cards"], list) and [card["number"] for card in document["cards"]] == [3, 2]
        assert call("GET", "/board")[0] == 200

        # The page adds a card, changes it, puts it on top and closes it
        status, document = call("POST", "/api/board/cards", {"repo": "ada/pond", "title": " Add fish ", "worker": ""})
        assert (status, document) == (200, {"number": 4})
        changes: Dict[str, object] = {
            "status": "Backlog",
            "done_when": "Fish swim.",
            "labels": ["owner-review"],
            "blockers": [3],
            "repos": "ada/site",
            "after": None,
        }
        assert call("POST", "/api/board/card", changes, number="4")[0] == 200
        fish = find(4)
        assert (fish.title, fish.status, fish.done_when) == ("Add fish", Status.BACKLOG, "Fish swim.")
        assert fish.worker is None
        assert (fish.labels, fish.blockers, fish.repos) == (("owner-review",), (3,), ("ada/site",))
        assert [card.number for card in load(shared)] == [4, 3, 2]
        assert call("POST", "/api/board/close", {"comment": "No fish."}, number="4")[0] == 200
        assert [card.number for card in load(pond)] == [3]

        # What can't be kept is refused, with the reason
        refusals = [
            ("/api/board/cards", {"repo": "ada/desert", "title": "Sand"}, {}, 400, "one of the platform's projects"),
            ("/api/board/cards", {"repo": "ada/pond", "title": "  "}, {}, 400, "needs a title"),
            ("/api/board/card", {"status": "Somewhere"}, {"number": "3"}, 400, "Unknown status"),
            ("/api/board/card", {"blockers": [99]}, {"number": "3"}, 400, "no card 99"),
            ("/api/board/card", {"title": "x"}, {"number": "4"}, 404, "no open card"),
        ]
        for address, sent, query, expected, reason in refusals:
            status, document = call("POST", address, sent, **query)
            assert status == expected and reason in str(document["error"])

        # Requests that are not the board's are left to other pages
        from simplesoftwarefactory.utils.web_pages import PageRequest
        assert route(PageRequest(method="GET", path="/", query={})) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
