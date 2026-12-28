# Documentation
"""
Board Actions

The changes a manager or the owner makes to a project's board through the platform's board command: add, edit,
move, close and link cards, set who works one and how its work is reviewed, and pass a message to a card's worker.
Each action is a small dictionary, checked against ACTION_FIELDS before anything is done, and carried out through
the board router, so the same actions work on any board.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.datatypes.cards import Board, BoardSource, Card

# Local imports
from simplesoftwarefactory.datatypes.cards import CardField, Label, Status
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.board.core import add_card, close_card, edit_card, load_board, set_card_blocker
from simplesoftwarefactory.board.core import set_card_field, set_card_label, set_card_position
from simplesoftwarefactory.board.rules import find_card_by_number, is_owner_review
from simplesoftwarefactory.state.messages import add_message
from simplesoftwarefactory.dispatch.notices import move_card_and_post
from simplesoftwarefactory.projects import ROLE_MANAGER, ROLE_WORKER
from simplesoftwarefactory.schedule import parse_interval, parse_time


# ------------------------------------
# --- Constants
# ------------------------------------

# The actions, by the name each has in an action's "do"
ACTION_ADD_CARD         = "add_card"
ACTION_EDIT_CARD        = "edit_card"
ACTION_MOVE_CARD        = "move_card"
ACTION_CLOSE_CARD       = "close_card"
ACTION_LINK             = "link"
ACTION_UNLINK           = "unlink"
ACTION_SET_AUTO_MERGE   = "set_auto_merge"
ACTION_SET_OWNER_REVIEW = "set_owner_review"
ACTION_TELL_WORKER      = "tell_worker"
ACTION_DISPATCH         = "dispatch"

# The fields an action may set on a card, and what each is called in an action
FIELD_KEYS = {
    CardField.START        : "start",
    CardField.REPEAT       : "repeat",
    CardField.REPEAT_UNTIL : "repeat_until",
    CardField.DUE          : "due",
    CardField.REPOS        : "repos",
}

# Each action's fields: name -> (type, required)
ACTION_FIELDS: Dict[str, Dict[str, Tuple[type | Tuple[type, ...], bool]]] = {
    ACTION_ADD_CARD: {
        "title"        : (str, True),
        "body"         : (str, True),
        "done_when"    : (str, True),
        "status"       : (str, False),
        "blocked_by"   : (list, False),
        "auto_merge"   : (bool, False),
        "owner_review" : (bool, False),
        "after"        : ((int, str), False),
        "worker"       : (str, False),
        "start"        : (str, False),
        "repeat"       : (str, False),
        "repeat_until" : (str, False),
        "due"          : (str, False),
        "repos"        : (list, False),
    },
    ACTION_EDIT_CARD: {
        "card"         : (int, True),
        "title"        : (str, False),
        "body"         : (str, False),
        "done_when"    : (str, False),
        "worker"       : (str, False),
        "start"        : (str, False),
        "repeat"       : (str, False),
        "repeat_until" : (str, False),
        "due"          : (str, False),
        "repos"        : (list, False),
    },
    ACTION_MOVE_CARD        : {"card": (int, True), "status": (str, True), "after": ((int, str), False)},
    ACTION_CLOSE_CARD       : {"card": (int, True), "reason": (str, True)},
    ACTION_LINK             : {"card": (int, True), "blocked_by": (int, True)},
    ACTION_UNLINK           : {"card": (int, True), "blocked_by": (int, True)},
    ACTION_SET_AUTO_MERGE   : {"card": (int, True), "on": (bool, True)},
    ACTION_SET_OWNER_REVIEW : {"card": (int, True), "on": (bool, True)},
    ACTION_TELL_WORKER      : {"card": (int, True), "text": (str, True)},
    ACTION_DISPATCH         : {},
}


# ------------------------------------
# --- Checking an action
# ------------------------------------

# Validate one board action
def validate_action(action: Dict[str, Any]) -> None:
    """
    Check a board action against ACTION_FIELDS: a known action, with every required field, each of the right type,
    no unknown field, a known status, and times and intervals that can be read. Raises ValueError otherwise.

    --- Arguments ---
    action
        The action, with its name under "do".
    """

    # A known action
    name = action.get("do")
    if name not in ACTION_FIELDS:
        raise ValueError(f"Unknown command {name!r}; known: {list(ACTION_FIELDS)}")

    # Each field present when required, and of the right type
    fields = ACTION_FIELDS[name]
    for key, (field_type, is_required) in fields.items():
        if key not in action:
            if is_required:
                raise ValueError(f"{name!r} needs {key!r}")
            continue
        value = action[key]
        if not isinstance(value, field_type) or (field_type is int and isinstance(value, bool)):
            raise ValueError(f"{name!r} has a bad {key!r}: {value!r}")
    unknown = set(action) - set(fields) - {"do"}
    if len(unknown) > 0:
        raise ValueError(f"{name!r} has unknown fields {sorted(unknown)}")

    # A status, times and an interval the platform can read
    statuses = [status.value for status in Status]
    if "status" in action and action["status"] not in statuses:
        raise ValueError(f"Unknown status {action['status']!r}; known: {statuses}")
    for key in ("start", "repeat_until", "due"):
        if action.get(key) and parse_time(text=action[key], timezone="UTC") is None:
            raise ValueError(f"Can't read {key} {action[key]!r}: use ISO 8601, such as 2026-12-01T07:00:00-07:00")
    if action.get("repeat") and parse_interval(text=action["repeat"]) is None:
        raise ValueError(f"Can't read repeat {action['repeat']!r}: use 30m, 1h, 1d, 1w, ...")


# ------------------------------------
# --- Parts of an action
# ------------------------------------

# Find the team member a card is given to
def get_team_name(roles: Dict[str, str], name: str) -> str:
    """Return a team member's name as the team spells it, whatever case it was given in, or raise if nobody on the
    team has it."""
    names = {known.lower(): known for known in roles}
    if name.lower() not in names:
        raise ValueError(f"{name!r} is not on this project's team: {list(roles)}")
    team_name = names[name.lower()]
    return team_name


# Set the card fields an action names
def set_action_fields(board: Board, card: Card, action: Dict[str, Any]) -> str:
    """
    Set a card's schedule, deadline and other repos from an action. An empty value clears a field. Writes to the
    board.

    --- Arguments ---
    board
        The card's board.
    card
        The card to change.
    action
        The action, which may name any of the fields.
    --- Returns ---
        What was set, starting "; ", or an empty string.
    """

    # Set each field the action names
    changes = []
    for field, key in FIELD_KEYS.items():
        if key not in action:
            continue
        text = ", ".join(action[key]) if isinstance(action[key], list) else action[key]
        set_card_field(board, card, name=field, text=text or None)
        changes.append(f"{field} {text or '(cleared)'}")
    note = "; " + ", ".join(changes) if len(changes) > 0 else ""

    # Return output
    return note


# Place a card after another, or at the top
def place_card(board: Board, card: Card, after: int | str) -> None:
    """Move a card right after the card with a number, or to the top for "top". Writes to the board."""
    anchor = None if after == "top" else find_card_by_number(board, number=int(after))
    set_card_position(board, card, after=anchor)


# ------------------------------------
# --- The actions
# ------------------------------------

# Add a card
def add_action_card(board: Board, action: Dict[str, Any], roles: Dict[str, str]) -> str:
    """
    Add a card with everything the action gives it: its description, worker, labels, blockers, place and schedule.
    Writes to the board.

    --- Arguments ---
    board
        The project's board.
    action
        The add action.
    roles
        The project's team, name to role.
    --- Returns ---
        A line saying what was added.
    """

    # Add the card with its labels and worker
    worker = get_team_name(roles, action["worker"]) if "worker" in action else None
    labels = []
    if action.get("auto_merge"):
        labels.append(Label.AUTO_MERGE.value)
    if action.get("owner_review"):
        labels.append(Label.OWNER_REVIEW.value)
    status = Status(action.get("status", Status.TODO))
    card = add_card(
        board,
        title=action["title"],
        body=action["body"],
        status=status,
        done_when=action["done_when"],
        worker=worker,
        labels=tuple(labels),
    )

    # Link its blockers and place it
    for number in action.get("blocked_by", []):
        set_card_blocker(board, card, blocker=find_card_by_number(board, number=int(number)), is_blocking=True)
    if "after" in action:
        place_card(board, card, action["after"])

    # Set its schedule
    who = f" for {worker}" if worker is not None else ""
    who += set_action_fields(board, card, action)
    number_text = card.number if card.number is not None else "?"
    line = f"Added #{number_text} {action['title']!r} to {status}{who}"

    # Return output
    return line


# Change a card
def edit_action_card(board: Board, action: Dict[str, Any], roles: Dict[str, str]) -> str:
    """
    Change a card's title, description, Done when, worker and schedule, whichever the action names. Writes to the
    board.

    --- Arguments ---
    board
        The project's board.
    action
        The edit action.
    roles
        The project's team, name to role.
    --- Returns ---
        A line saying what was edited.
    """

    # Change its text
    card = find_card_by_number(board, number=action["card"])
    if "title" in action or "body" in action:
        edit_card(board, card, title=action.get("title"), body=action.get("body"))
    if "done_when" in action:
        set_card_field(board, card, name=CardField.DONE_WHEN, text=action["done_when"])

    # Change its worker and schedule
    who = ""
    if "worker" in action:
        worker = get_team_name(roles, action["worker"])
        set_card_field(board, card, name=CardField.WORKER, text=worker)
        who = f", now {worker}'s"
    who += set_action_fields(board, card, action)
    line = f"Edited #{action['card']}{who}"

    # Return output
    return line


# Carry out one action
def apply_action(
        connection: sqlite3.Connection,
        project_name: str,
        board: Board,
        action: Dict[str, Any],
        roles: Dict[str, str],
    ) -> Tuple[str, bool]:
    """
    Do one action on a board. Writes to the board and the state store.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The project.
    board
        The project's board, as it stands now.
    action
        The action, already validated.
    roles
        The project's team, name to role.
    --- Returns ---
        A line saying what was done, and whether the workers should be woken.
    """

    # Do the action by its name
    name = action["do"]
    manager_name = next((member for member, role in roles.items() if role == ROLE_MANAGER), None)
    should_wake = False
    if name == ACTION_ADD_CARD:
        line = add_action_card(board, action, roles)
    elif name == ACTION_EDIT_CARD:
        line = edit_action_card(board, action, roles)
    elif name == ACTION_MOVE_CARD:
        card = find_card_by_number(board, number=action["card"])
        status = Status(action["status"])
        if status == Status.MERGE and card.status == Status.REVIEW and is_owner_review(card=card):
            raise ValueError(
                f"#{action['card']} is labeled owner-review: it goes to Merge when the owner approves its pull "
                f"request, or moves the card there themselves.",
            )
        if card.status != status:
            move_card_and_post(connection, project_name, board, card, status=status, speaker=manager_name)
        if "after" in action:
            place_card(board, card, action["after"])
        line = f"Moved #{action['card']} to {status}"
    elif name == ACTION_CLOSE_CARD:
        card = find_card_by_number(board, number=action["card"])
        close_card(board, card, comment=action["reason"], is_done=False)
        line = f"Closed #{action['card']}: {action['reason']}"
    elif name in (ACTION_LINK, ACTION_UNLINK):
        card = find_card_by_number(board, number=action["card"])
        blocker = find_card_by_number(board, number=action["blocked_by"])
        set_card_blocker(board, card, blocker=blocker, is_blocking=name == ACTION_LINK)
        verb = "Linked" if name == ACTION_LINK else "Unlinked"
        line = f"{verb} #{action['card']} blocked by #{action['blocked_by']}"
    elif name in (ACTION_SET_AUTO_MERGE, ACTION_SET_OWNER_REVIEW):
        card = find_card_by_number(board, number=action["card"])
        label = Label.AUTO_MERGE if name == ACTION_SET_AUTO_MERGE else Label.OWNER_REVIEW
        set_card_label(board, card, label=label.value, is_on=action["on"])
        what = "Auto-merge" if name == ACTION_SET_AUTO_MERGE else "Owner review"
        line = f"{what} {'on' if action['on'] else 'off'} for #{action['card']}"
    elif name == ACTION_TELL_WORKER:
        card = find_card_by_number(board, number=action["card"])
        add_message(
            connection=connection,
            project=project_name,
            text=f"From {manager_name or 'the project manager'}: {action['text']}",
            card_item_id=card.card_id,
        )
        line = f"Told the worker on #{action['card']}"
        should_wake = True
    else:
        line = "Woke the workers"
        should_wake = True

    # Return output
    return line, should_wake


# Carry out a list of actions
def apply_actions(
        connection: sqlite3.Connection,
        project_name: str,
        source: BoardSource,
        actions: List[Dict[str, Any]],
        *,
        roles: Dict[str, str],
    ) -> Tuple[List[str], bool]:
    """
    Do each action in order, reading the board again before each one. A failed action is reported and the rest
    still run. Writes to the board and the state store.

    --- Arguments ---
    connection
        Open state database.
    project_name
        The project.
    source
        The project's board.
    actions
        The actions, already validated.
    roles
        The project's team, name to role, which a card's worker must be one of.
    --- Returns ---
        One line per action, and whether the workers should be woken.
    """

    # Do each action on the board as it stands
    lines = []
    should_wake = False
    for action in actions:
        board = load_board(source)
        try:
            line, should_wake_now = apply_action(connection, project_name, board, action, roles)
            lines.append(line)
            should_wake = should_wake or should_wake_now
        except (ToolError, ValueError, RuntimeError) as error:
            lines.append(f"Could not {action['do'].replace('_', ' ')}: {error}")

    # Return output
    return lines, should_wake


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path
    import pytest
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card

    # Good actions pass; a bad one says what is wrong with it
    validate_action({"do": "add_card", "title": "T", "body": "B", "done_when": "D", "repeat": "1d"})
    validate_action({"do": "move_card", "card": 3, "status": "Backlog", "after": "top"})
    validate_action({"do": "dispatch"})
    bad_actions = [
        ({"do": "delete_everything"}, "Unknown command"),
        ({"do": "add_card", "title": "T", "body": "B"}, "needs 'done_when'"),
        ({"do": "move_card", "card": True, "status": "Done"}, "bad 'card'"),
        ({"do": "move_card", "card": 3, "status": "Somewhere"}, "Unknown status"),
        ({"do": "close_card", "card": 3, "reason": "x", "extra": 1}, "unknown fields"),
        ({"do": "edit_card", "card": 3, "start": "tomorrow"}, "Can't read start"),
        ({"do": "edit_card", "card": 3, "repeat": "often"}, "Can't read repeat"),
    ]
    for action, message in bad_actions:
        with pytest.raises(ValueError, match=message):
            validate_action(action)

    # A board with two cards and a team
    store = MemoryBoard(cards=[
        Card(card_id="c1", title="Otter fact", status=Status.TODO, number=1, done_when="x"),
        Card(card_id="c2", title="Owl fact", status=Status.TODO, number=2, done_when="x"),
    ])
    source = BoardSource(engine="memory", options={OPTION_STORE: store})
    roles = {"Birdwatcher": ROLE_MANAGER, "Scribbler": ROLE_WORKER}
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def apply(*actions: Dict[str, Any]) -> Tuple[List[str], bool]:
            for action in actions:
                validate_action(action)
            return apply_actions(connection, "Bird Notes", source, list(actions), roles=roles)
        def get_card(number: int) -> Card:
            return [card for card in store.cards if card.number == number][0]

        # Adding a card sets everything it was given, and puts it where asked
        lines, should_wake = apply({
            "do": "add_card",
            "title": "Bat fact",
            "body": "Write one.",
            "done_when": "A fact is written.",
            "worker": "scribbler",
            "blocked_by": [1],
            "auto_merge": True,
            "after": "top",
            "repeat": "1d",
            "repos": ["grace/site"],
        })
        new = store.cards[0]
        assert lines == [f"Added #{new.number} 'Bat fact' to To Do for Scribbler; Repeat 1d, Repos grace/site"]
        assert not should_wake and new.worker == "Scribbler" and new.labels == (Label.AUTO_MERGE,)
        assert new.blockers == (1,) and new.repeat == "1d" and new.repos == ("grace/site",)

        # Editing changes only what is named; an empty value clears a field
        lines, _ = apply({"do": "edit_card", "card": 2, "title": "Barn owl fact", "worker": "Birdwatcher", "due": ""})
        assert lines == ["Edited #2, now Birdwatcher's; Due (cleared)"]
        assert (get_card(2).title, get_card(2).worker, get_card(2).due) == ("Barn owl fact", "Birdwatcher", None)

        # Moving, linking, labeling and closing
        lines, _ = apply(
            {"do": "move_card", "card": 1, "status": "Backlog"},
            {"do": "link", "card": 2, "blocked_by": 1},
            {"do": "unlink", "card": 2, "blocked_by": 1},
            {"do": "set_owner_review", "card": 2, "on": True},
            {"do": "set_auto_merge", "card": new.number, "on": False},
            {"do": "close_card", "card": 1, "reason": "Not needed."},
        )
        assert lines[0] == "Moved #1 to Backlog" and lines[3] == "Owner review on for #2"
        assert lines[-1] == "Closed #1: Not needed." and not get_card(1).is_open
        assert get_card(2).blockers == () and get_card(2).labels == (Label.OWNER_REVIEW,)
        assert get_card(new.number or 0).labels == ()

        # A message for a card's worker is queued, and wakes the workers; so does a plain dispatch
        lines, should_wake = apply({"do": "tell_worker", "card": 2, "text": "Use metric."})
        messages = list_pending_messages(connection=connection, project="Bird Notes")
        assert should_wake and messages[0].text == "From Birdwatcher: Use metric." and messages[0].card_item_id == "c2"
        assert apply({"do": "dispatch"}) == (["Woke the workers"], True)

        # A failed action is reported, and the rest still run
        lines, _ = apply(
            {"do": "edit_card", "card": 2, "worker": "Nobody"},
            {"do": "move_card", "card": 2, "status": "In Progress"},
        )
        assert lines[0].startswith("Could not edit card: 'Nobody' is not on this project's team")
        assert lines[1] == "Moved #2 to In Progress" and get_card(2).status == Status.IN_PROGRESS

        # An owner-reviewed card waiting in Review is the owner's to send to Merge, not the manager's
        lines, _ = apply(
            {"do": "move_card", "card": 2, "status": "Review"},
            {"do": "move_card", "card": 2, "status": "Merge"},
        )
        assert lines[1].startswith("Could not move card: #2 is labeled owner-review")
        assert get_card(2).status == Status.REVIEW
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
