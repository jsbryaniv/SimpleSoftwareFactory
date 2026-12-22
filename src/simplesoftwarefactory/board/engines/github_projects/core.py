# Documentation
"""
GitHub Projects Board Engine

A board on GitHub Projects: one board shared by every project, a swimlane per repository, and each card an issue in its
project's repo. This file fits that board to the shared card types; `api.py` beside it speaks GitHub's GraphQL.

A source for this engine carries four options: `owner` (the account that owns the board), `number` (the board's
number, from its web address), `repo` (the project's repo, as "owner/name": its slice of the board) and `token`.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from dataclasses import replace

# Local imports
from simplesoftwarefactory.utils.github_api import HOST_GITHUB
from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
from simplesoftwarefactory.datatypes.cards import FIELDS_SCHEDULE, Board, BoardSource, Card, CardField, Mergeable
from simplesoftwarefactory.datatypes.cards import PullRef, PullState, Status
from simplesoftwarefactory.board.engines.github_projects.api import add_issue_card, close_issue_done, ensure_text_fields
from simplesoftwarefactory.board.engines.github_projects.api import set_blocked_by, set_card_worker, set_done_when
from simplesoftwarefactory.board.engines.github_projects.api import set_label, set_text_field, sync_status_options
from simplesoftwarefactory.board.engines.github_projects.api import sync_worker_options, update_board_readme
from simplesoftwarefactory.board.engines.github_projects.api import wait_for_card
from simplesoftwarefactory.board.engines.github_projects.api import Card as CardGithub
from simplesoftwarefactory.board.engines.github_projects.api import close_card as close_card_api
from simplesoftwarefactory.board.engines.github_projects.api import edit_card as edit_card_api
from simplesoftwarefactory.board.engines.github_projects.api import filter_board as filter_board_api
from simplesoftwarefactory.board.engines.github_projects.api import load_board as load_board_api
from simplesoftwarefactory.board.engines.github_projects.api import move_card as move_card_api
from simplesoftwarefactory.board.engines.github_projects.api import set_card_position as set_card_position_api


# The options a GitHub Projects source carries
OPTION_OWNER  = "board_owner"
OPTION_NUMBER = "board"
OPTION_REPO   = "repo"
OPTION_TOKEN  = "token"
OPTION_HOST   = "host"

# Where an issue's page is
URL_ISSUE = "https://{host}/{repo}/issues/{number}"

# Where a board's page is
URL_BOARD = "https://{host}/users/{owner}/projects/{number}"


# Build the credentials the GitHub calls take
def _get_settings(source: BoardSource) -> Settings:
    """Return the token and board owner from a source's options."""
    if OPTION_TOKEN not in source.options or OPTION_OWNER not in source.options:
        raise ValueError(
            "The GitHub board needs a token (GITHUB_TOKEN in the config folder's .env) and its owner "
            "(`board_owner` under [github] in config.toml).",
        )
    settings = Settings(
        github_token=source.options[OPTION_TOKEN],
        board_owner=source.options[OPTION_OWNER],
        github_host=source.options.get(OPTION_HOST, HOST_GITHUB),
    )
    return settings


# Fit one GitHub card to the shared card type
def convert_card(card_github: CardGithub, *, host: str = HOST_GITHUB) -> Card:
    """
    Turn a card as GitHub Projects describes it into a shared card.

    --- Arguments ---
    card_github
        The card as read from GitHub.
    host
        The GitHub host the card's links point at.
    --- Returns ---
        The same card in the shared type, with the GitHub card kept as its reference.
    """

    # Read what the card's issue adds; a draft card has none
    issue    = card_github.issue
    number   = issue.number if issue is not None else None
    url      = URL_ISSUE.format(host=host, repo=issue.repo, number=issue.number) if issue is not None else None
    is_open  = issue is None or issue.state == "OPEN"
    labels   = tuple(issue.labels) if issue is not None else ()
    blockers = tuple(issue.open_blockers) if issue is not None else ()
    pulls    = tuple(
        PullRef(
            number=pull.number,
            state=PullState(pull.state),
            url=pull.url,
            repo=pull.repo,
            mergeable=Mergeable(pull.mergeable),
            head_ref=pull.head_oid,
        )
        for pull in (issue.pulls if issue is not None else [])
    )

    # A status the platform does not know is no status
    statuses = [status.value for status in Status]
    status   = Status(card_github.status) if card_github.status in statuses else None

    # Assemble the shared card
    card = Card(
        card_id=card_github.item_id,
        title=card_github.title,
        body=card_github.body,
        status=status,
        number=number,
        url=url,
        is_open=is_open,
        labels=labels,
        blockers=blockers,
        pulls=pulls,
        done_when=card_github.done_when,
        worker=card_github.worker,
        base_branch=card_github.base_branch,
        start=card_github.start,
        repeat=card_github.repeat,
        repeat_until=card_github.repeat_until,
        due=card_github.due,
        repos=tuple(card_github.repos),
        ref=card_github,
    )

    # Return output
    return card


# Read the board
def load_board_github_projects(source: BoardSource) -> Board:
    """
    Download the project's cards from GitHub Projects.

    --- Arguments ---
    source
        The board source, with the board's owner and number, the project's repo and a token.
    --- Returns ---
        The project's cards, top first.
    """

    # Download the board, keeping the project's own cards
    board_github = load_board_api(
        settings=_get_settings(source=source),
        board_number=source.options[OPTION_NUMBER],
        repo=source.options.get(OPTION_REPO),
    )

    # Fit it to the shared types
    host  = source.options.get(OPTION_HOST, HOST_GITHUB)
    board = Board(
        source=source,
        title=board_github.schema.title,
        cards=[convert_card(card_github, host=host) for card_github in board_github.cards],
        ref=board_github,
    )

    # Return output
    return board


# Keep one project's cards of the whole board
def narrow_board_github_projects(board: Board, *, repo: str) -> Board:
    """
    Return one project's cards out of a snapshot of the whole board: the issue cards from the project's repo.

    --- Arguments ---
    board
        A snapshot read from a source without a `repo` option.
    repo
        The project's repo, as owner/name.
    --- Returns ---
        The project's cards, on a board whose source is narrowed to the project.
    """

    # Keep the project's cards, in the shared types and in GitHub's own
    source        = replace(board.source, options={**board.source.options, OPTION_REPO: repo})
    board_github  = filter_board_api(board=board.ref, repo=repo)
    item_ids      = {card_github.item_id for card_github in board_github.cards}
    board_project = Board(
        source=source,
        title=board.title,
        cards=[card for card in board.cards if card.card_id in item_ids],
        ref=board_github,
    )

    # Return output
    return board_project


# Add a card at the bottom of the board
def add_card_github_projects(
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
    Create an issue in the project's repo and add it to the board as a card.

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
        The new card, once GitHub shows it as an issue.
    """

    # Create the issue and its card, and wait for GitHub to show them
    settings = _get_settings(source=board.source)
    repo     = board.source.options[OPTION_REPO]
    item_id  = add_issue_card(
        settings=settings,
        board=board.ref,
        repo=repo,
        title=title,
        body=body,
        status=status.value,
    )
    board_github, card_github = wait_for_card(
        settings=settings,
        board_number=board.source.options[OPTION_NUMBER],
        item_id=item_id,
        repo=repo,
    )

    # Set what the card was given
    if done_when is not None:
        set_done_when(settings=settings, board=board_github, card=card_github, text=done_when)
    if worker is not None:
        set_card_worker(settings=settings, board=board_github, card=card_github, name=worker)
    for label in labels:
        set_label(settings=settings, card=card_github, label=label, on=True)

    # Read the card back as it now stands
    board_now, card_now = wait_for_card(
        settings=settings,
        board_number=board.source.options[OPTION_NUMBER],
        item_id=item_id,
        repo=repo,
    )
    card = convert_card(card_now, host=board.source.options.get(OPTION_HOST, HOST_GITHUB))

    # Return output
    return card


# Change a card's title or description
def edit_card_github_projects(board: Board, card: Card, *, title: str | None, body: str | None) -> None:
    """
    Change the title, description or both of a card's issue.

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

    # Edit the issue
    edit_card_api(settings=_get_settings(source=board.source), card=card.ref, title=title, body=body)


# Move a card to another column
def move_card_github_projects(board: Board, card: Card, *, status: Status) -> None:
    """
    Set a card's Status on the board.

    --- Arguments ---
    board
        The card's board.
    card
        The card to move.
    status
        The column it moves to.
    """

    # Set the Status field
    move_card_api(settings=_get_settings(source=board.source), board=board.ref, card=card.ref, status=status.value)


# Set one of a card's fields
def set_card_field_github_projects(board: Board, card: Card, *, name: CardField, text: str | None) -> None:
    """
    Set or clear one of a card's fields on the board.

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

    # The worker is one of a fixed set of options, and Done when has a field of its own; the rest are text
    settings = _get_settings(source=board.source)
    if name == CardField.WORKER:
        set_card_worker(settings=settings, board=board.ref, card=card.ref, name=text or "")
    elif name == CardField.DONE_WHEN:
        set_done_when(settings=settings, board=board.ref, card=card.ref, text=text or "")
    else:
        set_text_field(settings=settings, board=board.ref, card=card.ref, name=name.value, text=text or "")


# Move a card up or down its board
def set_card_position_github_projects(board: Board, card: Card, *, after: Card | None) -> None:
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

    # Set the position
    set_card_position_api(
        settings=_get_settings(source=board.source),
        board=board.ref,
        card=card.ref,
        after=after.ref if after is not None else None,
    )


# Put a label on a card or take it off
def set_card_label_github_projects(board: Board, card: Card, *, label: str, is_on: bool) -> None:
    """
    Add or remove a label on a card's issue.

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

    # Set the label
    set_label(settings=_get_settings(source=board.source), card=card.ref, label=label, on=is_on)


# Mark a card as blocked by another, or free it
def set_card_blocker_github_projects(board: Board, card: Card, *, blocker: Card, is_blocking: bool) -> None:
    """
    Link or unlink the issue that blocks a card's issue.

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

    # Set the link
    set_blocked_by(settings=_get_settings(source=board.source), card=card.ref, blocker=blocker.ref, linked=is_blocking)


# Close a card
def close_card_github_projects(board: Board, card: Card, *, comment: str, is_done: bool) -> None:
    """
    Close a card's issue with a comment: as completed, or as not planned and archived off the board.

    --- Arguments ---
    board
        The card's board.
    card
        The card to close.
    comment
        What to say on the issue as it closes.
    is_done
        True if its work was finished, False if it was dropped.
    """

    # Close as completed, or as not planned
    settings = _get_settings(source=board.source)
    if is_done:
        close_issue_done(settings=settings, card=card.ref, comment=comment)
    else:
        close_card_api(settings=settings, board=board.ref, card=card.ref, reason=comment)


# Say where the board's page is
def get_board_url_github_projects(source: BoardSource) -> str | None:
    """
    Return the web address of the GitHub Projects board.

    --- Arguments ---
    source
        The board source, with the board's owner and number.
    --- Returns ---
        The address of the board's page.
    """

    # Build the address from the owner and the number
    url = URL_BOARD.format(
        host=source.options.get(OPTION_HOST, HOST_GITHUB),
        owner=source.options[OPTION_OWNER],
        number=source.options[OPTION_NUMBER],
    )

    # Return output
    return url


# Say what closes a card from a pull request
def get_closing_text_github_projects(board: Board, card: Card) -> str | None:
    """
    Return GitHub's closing keyword for the card's issue. A pull request that carries it in its description is
    linked to the issue, shown on the card, and closes the issue when it merges.

    --- Arguments ---
    board
        The card's board.
    card
        The card the pull request is for.
    --- Returns ---
        The closing line, or None for a card that is only a note, with no issue.
    """

    # Name the issue by its number
    text = f"Closes #{card.number}" if card.number is not None else None

    # Return output
    return text


# Make the board ready for the teams that use it
def prepare_board_github_projects(source: BoardSource, *, workers: Dict[str, str], readme: str) -> List[str]:
    """
    Give the board the fields, options and description the platform relies on, creating only what is missing.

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

    # Read the whole board: its fields are shared by every project
    settings     = _get_settings(source=source)
    board_github = load_board_api(settings=settings, board_number=source.options[OPTION_NUMBER])

    # Create what is missing, noting each change
    lines = []
    if sync_worker_options(settings=settings, board=board_github, roles=workers):
        lines.append("board: Worker field updated with the teams' names")
    if sync_status_options(settings=settings, board=board_github):
        lines.append("board: Merge status added to the Status field")
    if ensure_text_fields(settings=settings, board=board_github, names=tuple(name.value for name in FIELDS_SCHEDULE)):
        lines.append("board: schedule fields added (Start, Repeat, Repeat until)")
    if update_board_readme(settings=settings, board=board_github, readme=readme):
        lines.append("board: README updated")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    from simplesoftwarefactory.board.engines.github_projects.api import Board as BoardGithub
    from simplesoftwarefactory.board.engines.github_projects.api import BoardSchema, IssueRef
    from simplesoftwarefactory.board.engines.github_projects.api import PullRef as PullRefGithub

    # An issue card carries its number, link, labels, blockers and pull requests across
    pull_github  = PullRefGithub(number=9, state="OPEN", url="u9", mergeable="CONFLICTING", head_oid="h9", repo="g/c")
    issue        = IssueRef(node_id="N_5", number=5, repo="grace/chess", state="OPEN", open_blockers=[3],
                            pulls=[pull_github], labels=["auto-merge"])
    card_github  = CardGithub(item_id="I_5", title="Add castling", body="Both sides.", status="To Do",
                              done_when="It castles.", issue=issue, worker="Wk", due="2026-12-24",
                              repos=("grace/site",))
    card         = convert_card(card_github=card_github)
    assert (card.card_id, card.number, card.status) == ("I_5", 5, Status.TODO)
    assert card.url == "https://github.com/grace/chess/issues/5"
    assert (card.labels, card.blockers, card.repos) == (("auto-merge",), (3,), ("grace/site",))
    assert card.pulls == (PullRef(number=9, state=PullState.OPEN, url="u9", repo="g/c",
                                  mergeable=Mergeable.CONFLICTING, head_ref="h9"),)
    assert (card.done_when, card.worker, card.due, card.is_open) == ("It castles.", "Wk", "2026-12-24", True)
    assert card.ref is card_github

    # One project's cards are kept out of a whole board, and later changes aim at that project
    schema       = BoardSchema(project_id="P_1", title="Work", status_field_id="F_1", status_option_ids={})
    issue_other  = IssueRef(node_id="N_7", number=7, repo="grace/garden", state="OPEN")
    card_other   = CardGithub(item_id="I_7", title="Plant tulips", body="", status="To Do", done_when=None,
                              issue=issue_other)
    board_github = BoardGithub(schema=schema, cards=[card_other, card_github])
    source       = BoardSource(engine="github_projects", options={OPTION_NUMBER: 7})
    whole        = Board(source=source, title="Work", ref=board_github,
                         cards=[convert_card(card_github=one) for one in board_github.cards])
    chess        = narrow_board_github_projects(whole, repo="Grace/Chess")
    assert [one.number for one in chess.cards] == [5] and chess.ref.cards == [card_github]
    assert chess.source.options == {OPTION_NUMBER: 7, OPTION_REPO: "Grace/Chess"} and chess.ref.schema is schema
    assert OPTION_REPO not in whole.source.options and len(whole.cards) == 2

    # A draft card has no number, and an unknown status is no status
    draft = convert_card(card_github=CardGithub(item_id="I_6", title="Idea", body="", status="Someday", done_when=None))
    assert (draft.number, draft.url, draft.status, draft.is_open) == (None, None, None, True)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
