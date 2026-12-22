# Documentation
"""
Board

The public entry points for a project's board: reading its cards and changing them. Each board tool is an engine in
`engines/`; this file lists them in routers and exposes one function per operation, which runs the engine the board's
source names. Nothing above this file knows which board tool is behind a card.

A board's engine is chosen once, in the config, and travels with the board: `load_board` takes the source, and every
later call routes by the source the board came from.

Every project shares one board, so a pass over many projects reads it once with `load_boards` and never once per
project: a board tool that counts its requests runs out of them otherwise.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from typing import Dict, List

# Local imports
from simplesoftwarefactory.utils.function_router import FunctionRouterBase
from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card, CardField, Status



# Route "read a project's cards from its board" to its engine
class LoadBoardRouter(FunctionRouterBase[Board]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., Board]:
        from simplesoftwarefactory.board.engines.memory import load_board_memory
        return load_board_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., Board]:
        from simplesoftwarefactory.board.engines.github_projects.core import load_board_github_projects
        return load_board_github_projects

    # Load the web engine
    def web(self) -> Callable[..., Board]:
        from simplesoftwarefactory.board.engines.web import load_board_web
        return load_board_web


# Route "keep one project's cards of a whole board" to its engine
class NarrowBoardRouter(FunctionRouterBase[Board]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., Board]:
        from simplesoftwarefactory.board.engines.memory import narrow_board_memory
        return narrow_board_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., Board]:
        from simplesoftwarefactory.board.engines.github_projects.core import narrow_board_github_projects
        return narrow_board_github_projects

    # Load the web engine
    def web(self) -> Callable[..., Board]:
        from simplesoftwarefactory.board.engines.web import narrow_board_web
        return narrow_board_web


# Route "add a card at the bottom of a board" to its engine
class AddCardRouter(FunctionRouterBase[Card]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., Card]:
        from simplesoftwarefactory.board.engines.memory import add_card_memory
        return add_card_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., Card]:
        from simplesoftwarefactory.board.engines.github_projects.core import add_card_github_projects
        return add_card_github_projects

    # Load the web engine
    def web(self) -> Callable[..., Card]:
        from simplesoftwarefactory.board.engines.web import add_card_web
        return add_card_web


# Route "change a card's title or description" to its engine
class EditCardRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import edit_card_memory
        return edit_card_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import edit_card_github_projects
        return edit_card_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import edit_card_web
        return edit_card_web


# Route "move a card to another column" to its engine
class MoveCardRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import move_card_memory
        return move_card_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import move_card_github_projects
        return move_card_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import move_card_web
        return move_card_web


# Route "set one of a card's fields" to its engine
class SetCardFieldRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import set_card_field_memory
        return set_card_field_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import set_card_field_github_projects
        return set_card_field_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import set_card_field_web
        return set_card_field_web


# Route "move a card up or down its board" to its engine
class SetCardPositionRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import set_card_position_memory
        return set_card_position_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import set_card_position_github_projects
        return set_card_position_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import set_card_position_web
        return set_card_position_web


# Route "put a label on a card or take it off" to its engine
class SetCardLabelRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import set_card_label_memory
        return set_card_label_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import set_card_label_github_projects
        return set_card_label_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import set_card_label_web
        return set_card_label_web


# Route "mark a card as blocked by another, or free it" to its engine
class SetCardBlockerRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import set_card_blocker_memory
        return set_card_blocker_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import set_card_blocker_github_projects
        return set_card_blocker_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import set_card_blocker_web
        return set_card_blocker_web


# Route "close a card" to its engine
class CloseCardRouter(FunctionRouterBase[None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.memory import close_card_memory
        return close_card_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.github_projects.core import close_card_github_projects
        return close_card_github_projects

    # Load the web engine
    def web(self) -> Callable[..., None]:
        from simplesoftwarefactory.board.engines.web import close_card_web
        return close_card_web


# Route "make a board ready for the teams that use it" to its engine
class PrepareBoardRouter(FunctionRouterBase[List[str]]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.board.engines.memory import prepare_board_memory
        return prepare_board_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.board.engines.github_projects.core import prepare_board_github_projects
        return prepare_board_github_projects

    # Load the web engine
    def web(self) -> Callable[..., List[str]]:
        from simplesoftwarefactory.board.engines.web import prepare_board_web
        return prepare_board_web


# Route "say where a board's page is" to its engine
class GetBoardUrlRouter(FunctionRouterBase[str | None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.board.engines.memory import get_board_url_memory
        return get_board_url_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.board.engines.github_projects.core import get_board_url_github_projects
        return get_board_url_github_projects

    # Load the web engine
    def web(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.board.engines.web import get_board_url_web
        return get_board_url_web


# Route "say what closes a card from a pull request" to its engine
class GetClosingTextRouter(FunctionRouterBase[str | None]):
    """The board engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.board.engines.memory import get_closing_text_memory
        return get_closing_text_memory

    # Load the github projects engine
    def github_projects(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.board.engines.github_projects.core import get_closing_text_github_projects
        return get_closing_text_github_projects

    # Load the web engine
    def web(self) -> Callable[..., str | None]:
        from simplesoftwarefactory.board.engines.web import get_closing_text_web
        return get_closing_text_web


# The routers every board call goes through
_ROUTER_LOAD_BOARD         = LoadBoardRouter()
_ROUTER_NARROW_BOARD       = NarrowBoardRouter()
_ROUTER_ADD_CARD           = AddCardRouter()
_ROUTER_EDIT_CARD          = EditCardRouter()
_ROUTER_MOVE_CARD          = MoveCardRouter()
_ROUTER_SET_CARD_FIELD     = SetCardFieldRouter()
_ROUTER_SET_CARD_POSITION  = SetCardPositionRouter()
_ROUTER_SET_CARD_LABEL     = SetCardLabelRouter()
_ROUTER_SET_CARD_BLOCKER   = SetCardBlockerRouter()
_ROUTER_CLOSE_CARD         = CloseCardRouter()
_ROUTER_PREPARE_BOARD      = PrepareBoardRouter()
_ROUTER_GET_BOARD_URL      = GetBoardUrlRouter()
_ROUTER_GET_CLOSING_TEXT   = GetClosingTextRouter()


# Read a project's cards from its board
def load_board(source: BoardSource) -> Board:
    """
    Read a project's cards from its board, as they stand now.

    --- Arguments ---
    source
        Which board, the project's slice of it, and how to reach it.
    --- Returns ---
        The project's open cards, top first.
    """

    # Run the board's engine
    board = _ROUTER_LOAD_BOARD(source=source, engine=source.engine)

    # Return output
    return board


# Keep one project's cards of a whole board
def narrow_board(board: Board, *, repo: str) -> Board:
    """
    Return one project's cards out of a snapshot of the whole board, without reading the board again. The result is
    what `load_board` returns for that project's source, as the board stood when the snapshot was taken.

    --- Arguments ---
    board
        A snapshot of every project's cards, read from a source that names no project.
    repo
        The project's repo, as owner/name.
    --- Returns ---
        The project's open cards, top first, on a board whose changes go to that project.
    """

    # Run the board's engine
    board_project = _ROUTER_NARROW_BOARD(board=board, repo=repo, engine=board.source.engine)

    # Return output
    return board_project


# Read several projects' cards with one read of the board
def load_boards(source: BoardSource, *, repos: Sequence[str]) -> Dict[str, Board]:
    """
    Read the cards of several projects from the board they share, reading the board once however many projects
    there are. For a pass that goes through the projects one after another.

    --- Arguments ---
    source
        The whole board: a source that names no project.
    repos
        The projects' repos, as owner/name.
    --- Returns ---
        Each project's board by its repo, all as the board stood at the one read. Empty, and nothing read, without
        repos.
    """

    # Read the whole board once, then give each project its own cards
    boards: Dict[str, Board] = {}
    if len(repos) > 0:
        board_whole = load_board(source=source)
        boards = {repo: narrow_board(board_whole, repo=repo) for repo in repos}

    # Return output
    return boards


# Add a card at the bottom of a board
def add_card(
        board: Board,
        *,
        title: str,
        body: str = "",
        status: Status = Status.BACKLOG,
        done_when: str | None = None,
        worker: str | None = None,
        labels: Tuple[str, ...] = (),
    ) -> Card:
    """
    Add a card to a board.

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
        The new card.
    """

    # Run the board's engine
    card = _ROUTER_ADD_CARD(
        board=board,
        title=title,
        body=body,
        status=status,
        done_when=done_when,
        worker=worker,
        labels=labels,
        engine=board.source.engine,
    )

    # Return output
    return card


# Change a card's title or description
def edit_card(
        board: Board,
        card: Card,
        *,
        title: str | None = None,
        body: str | None = None,
    ) -> None:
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

    # Run the board's engine
    _ROUTER_EDIT_CARD(board=board, card=card, title=title, body=body, engine=board.source.engine)


# Move a card to another column
def move_card(
        board: Board,
        card: Card,
        *,
        status: Status,
    ) -> None:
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

    # Run the board's engine
    _ROUTER_MOVE_CARD(board=board, card=card, status=status, engine=board.source.engine)


# Set one of a card's fields
def set_card_field(
        board: Board,
        card: Card,
        *,
        name: CardField,
        text: str | None,
    ) -> None:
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

    # Run the board's engine
    _ROUTER_SET_CARD_FIELD(board=board, card=card, name=name, text=text, engine=board.source.engine)


# Move a card up or down its board
def set_card_position(
        board: Board,
        card: Card,
        *,
        after: Card | None,
    ) -> None:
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

    # Run the board's engine
    _ROUTER_SET_CARD_POSITION(board=board, card=card, after=after, engine=board.source.engine)


# Put a label on a card or take it off
def set_card_label(
        board: Board,
        card: Card,
        *,
        label: str,
        is_on: bool,
    ) -> None:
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

    # Run the board's engine
    _ROUTER_SET_CARD_LABEL(board=board, card=card, label=label, is_on=is_on, engine=board.source.engine)


# Mark a card as blocked by another, or free it
def set_card_blocker(
        board: Board,
        card: Card,
        *,
        blocker: Card,
        is_blocking: bool,
    ) -> None:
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

    # Run the board's engine
    _ROUTER_SET_CARD_BLOCKER(
        board=board,
        card=card,
        blocker=blocker,
        is_blocking=is_blocking,
        engine=board.source.engine,
    )


# Close a card
def close_card(
        board: Board,
        card: Card,
        *,
        comment: str,
        is_done: bool,
    ) -> None:
    """
    Close a card with a comment.

    --- Arguments ---
    board
        The card's board.
    card
        The card to close.
    comment
        What to say on the card as it closes.
    is_done
        True if its work was finished, False if it was dropped.
    """

    # Run the board's engine
    _ROUTER_CLOSE_CARD(board=board, card=card, comment=comment, is_done=is_done, engine=board.source.engine)


# Make a board ready for the teams that use it
def prepare_board(
        source: BoardSource,
        *,
        workers: Dict[str, str],
        readme: str,
    ) -> List[str]:
    """
    Give a board whatever the platform relies on, creating only what is missing.

    --- Arguments ---
    source
        Which board, and how to reach it.
    workers
        Every team member's name, with its role.
    readme
        The board's description.
    --- Returns ---
        One line per thing that changed.
    """

    # Run the board's engine
    lines = _ROUTER_PREPARE_BOARD(source=source, workers=workers, readme=readme, engine=source.engine)

    # Return output
    return lines


# Say where a board's page is
def get_board_url(source: BoardSource) -> str | None:
    """
    Return the web address of a board, for links to it.

    --- Arguments ---
    source
        Which board, and how to reach it.
    --- Returns ---
        The address of the board's page, or None for a board without one.
    """

    # Run the board's engine
    url = _ROUTER_GET_BOARD_URL(source=source, engine=source.engine)

    # Return output
    return url


# Say what, in a pull request's description, closes a card when it merges
def get_closing_text(board: Board, card: Card) -> str | None:
    """
    Return the line that, written in a pull request's description, ties the pull request to a card: the board then
    shows the pull request on the card and closes the card when it merges.

    --- Arguments ---
    board
        The card's board.
    card
        The card the pull request is for.
    --- Returns ---
        The line to write, or None for a board that does not follow pull requests. The platform then tracks the
        pull request itself and closes the card when it merges.
    """

    # Run the board's engine
    text = _ROUTER_GET_CLOSING_TEXT(board=board, card=card, engine=board.source.engine)

    # Return output
    return text



# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import pytest
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard

    # A board is read, added to and changed through the public functions
    store  = MemoryBoard(title="Chess")
    source = BoardSource(engine="memory", options={OPTION_STORE: store})
    board  = load_board(source=source)
    first  = add_card(board, title="Add castling", status=Status.TODO, done_when="It castles.")
    second = add_card(board, title="Add en passant", worker="Wk", labels=("auto-merge",))
    assert (first.number, second.status, second.labels) == (1, Status.BACKLOG, ("auto-merge",))

    # Each change shows on the next read
    move_card(board, second, status=Status.TODO)
    edit_card(board, second, body="Capture in passing.")
    set_card_field(board, second, name=CardField.DUE, text="2026-12-24")
    set_card_label(board, second, label="owner-review", is_on=True)
    set_card_blocker(board, second, blocker=first, is_blocking=True)
    set_card_position(board, second, after=None)
    card = load_board(source=source).cards[0]
    assert (card.number, card.status, card.body, card.due) == (2, Status.TODO, "Capture in passing.", "2026-12-24")
    assert (card.labels, card.blockers) == (("auto-merge", "owner-review"), (1,))

    # Closing a card takes it off the board and frees what it blocked
    close_card(board, first, comment="Merged.", is_done=True)
    cards = load_board(source=source).cards
    assert [card.number for card in cards] == [2] and cards[0].blockers == ()

    # Several projects' boards come from one read; a memory board has one project, so each gets every card
    boards = load_boards(source, repos=["ada/chess", "ada/pond"])
    assert list(boards) == ["ada/chess", "ada/pond"]
    assert all([card.number for card in board.cards] == [2] for board in boards.values())
    assert load_boards(BoardSource(engine="corkboard"), repos=[]) == {}

    # Preparing a board reports what changed, once
    assert len(prepare_board(source=source, workers={"Wk": "worker"}, readme="How it works.")) == 2
    assert prepare_board(source=source, workers={"Wk": "worker"}, readme="How it works.") == []

    # An unknown engine fails at once, naming the engines there are
    with pytest.raises(ValueError):
        load_board(source=BoardSource(engine="corkboard"))

    # Every engine accepts each public function's arguments
    _ROUTER_LOAD_BOARD.check_engines(reference=load_board)
    _ROUTER_NARROW_BOARD.check_engines(reference=narrow_board)
    _ROUTER_ADD_CARD.check_engines(reference=add_card)
    _ROUTER_EDIT_CARD.check_engines(reference=edit_card)
    _ROUTER_MOVE_CARD.check_engines(reference=move_card)
    _ROUTER_SET_CARD_FIELD.check_engines(reference=set_card_field)
    _ROUTER_SET_CARD_POSITION.check_engines(reference=set_card_position)
    _ROUTER_SET_CARD_LABEL.check_engines(reference=set_card_label)
    _ROUTER_SET_CARD_BLOCKER.check_engines(reference=set_card_blocker)
    _ROUTER_CLOSE_CARD.check_engines(reference=close_card)
    _ROUTER_PREPARE_BOARD.check_engines(reference=prepare_board)
    _ROUTER_GET_BOARD_URL.check_engines(reference=get_board_url)
    _ROUTER_GET_CLOSING_TEXT.check_engines(reference=get_closing_text)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
