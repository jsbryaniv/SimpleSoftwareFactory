# Documentation
"""
Board Command

Read and change one project's cards from the terminal. Managers use it to run their project's board, the overseer
uses it across projects, and the owner can use it too. Cards are named by number. It is a thin wrapper: it builds
a board action, checks it, and carries it out through the board's engine, which also posts card moves to the chat.

Usage (with --project, as named in config.toml):
    python -m simplesoftwarefactory.commands.board --project "Garden Planner" list
    ... show 12
    ... add --title "..." --body-file body.md --done-when "..." [--worker NAME] [--status Backlog]
            [--blocked-by 12 13] [--after 11|top] [--auto-merge] [--owner-review]
            [--start 2026-12-01T07:00:00-07:00] [--repeat 1d] [--repeat-until TIME]
            [--due 2026-12-03T17:00:00-07:00] [--repos owner/name ...]
    ... edit 12 [--title ...] [--body-file ...] [--done-when ...] [--worker NAME] ...
    ... move 12 --status Backlog [--after 11]
    ... link 13 --blocked-by 12                    (or unlink)
    ... auto-merge 12 on|off
    ... owner-review 12 on|off
    ... close 12 --reason "..."
    ... tell-worker 12 --text "..."
    ... dispatch                                   (wakes the workers now)
    ... reset-session --worker NAME [--reason "..."]
    ... open-pull --branch NAME --title "..." --body-file body.md [--card 12] [--base main]
    ... merge-pull 34 --head COMMIT [--repo owner/name]
    ... present 12 --headline "..."                (a manager's: its slide deck becomes the owner's review page)
    ... tell-manager --text "..."                  (a top-level agent's)
    ... ask-manager --text "..."                   (a top-level agent's; the answer comes back to it)

Pausing card work (no --project pauses every project), and the top-level agents' reminders (no project):
    python -m simplesoftwarefactory.commands.board pause [--project NAME] [--reason "..."]
    python -m simplesoftwarefactory.commands.board resume [--project NAME]
    python -m simplesoftwarefactory.commands.board paused
    python -m simplesoftwarefactory.commands.board remind-overseer --at TIME [--every 6h] [--until TIME] --text "..."
    python -m simplesoftwarefactory.commands.board reminders [--all]
    python -m simplesoftwarefactory.commands.board cancel-reminder 3
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import ProjectEntry, Registry
    from simplesoftwarefactory.datatypes.cards import Card

# Regular imports
import argparse
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# Local imports
from simplesoftwarefactory.datatypes.cards import Status
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.board.core import get_closing_text, load_board
from simplesoftwarefactory.board.rules import find_card_by_number, get_open_pull
from simplesoftwarefactory.forge.core import merge_pull, open_pull
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.cards import add_card_pull
from simplesoftwarefactory.state.holds import PAUSE_ALL, clear_pause, list_pauses, set_pause
from simplesoftwarefactory.state.messages import MESSAGE_RELAYED, add_message
from simplesoftwarefactory.state.reminders import cancel_reminder, get_reminder, list_reminders
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.dispatch.access import check_card_access
from simplesoftwarefactory.dispatch.present import present_card
from simplesoftwarefactory.dispatch.processes import start_manager_process, start_top_agent_process
from simplesoftwarefactory.dispatch.processes import start_worker_processes
from simplesoftwarefactory.dispatch.pulls import link_card_pulls
from simplesoftwarefactory.roles.board_actions import ACTION_ADD_CARD, ACTION_CLOSE_CARD, ACTION_DISPATCH
from simplesoftwarefactory.roles.board_actions import ACTION_EDIT_CARD, ACTION_MOVE_CARD, ACTION_SET_AUTO_MERGE
from simplesoftwarefactory.roles.board_actions import ACTION_SET_OWNER_REVIEW, ACTION_TELL_WORKER
from simplesoftwarefactory.projects import ROLE_MANAGER
from simplesoftwarefactory.roles.board_actions import apply_actions, validate_action
from simplesoftwarefactory.projects import ROLE_WORKER
from simplesoftwarefactory.roles.manager import MANAGER_DIR, format_digest_card, get_manager_folder, get_team_roles
from simplesoftwarefactory.roles.overseer import NO_ASK_VARIABLE, TOP_AGENT_VARIABLE
from simplesoftwarefactory.roles.questions import ask_manager
from simplesoftwarefactory.roles.reminders import format_reminder, set_reminder
from simplesoftwarefactory.roles.run import ROLE_VARIABLE
from simplesoftwarefactory.roles.worker import reset_session
from simplesoftwarefactory.git_sync import get_default_branch
from simplesoftwarefactory.posts import KIND_RELAYED
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.registry import find_entry, find_entry_at, find_member, load_registry
from simplesoftwarefactory.repos import find_bad_repos, parse_repos
from simplesoftwarefactory.review_decks import REVIEWS_DIR
from simplesoftwarefactory.settings import get_board_source, get_git_login, load_settings


# ------------------------------------
# --- Constants
# ------------------------------------

# The commands, by the word each is run with
COMMAND_LIST          = "list"
COMMAND_SHOW          = "show"
COMMAND_ADD           = "add"
COMMAND_EDIT          = "edit"
COMMAND_MOVE          = "move"
COMMAND_LINK          = "link"
COMMAND_UNLINK        = "unlink"
COMMAND_AUTO_MERGE    = "auto-merge"
COMMAND_OWNER_REVIEW  = "owner-review"
COMMAND_CLOSE         = "close"
COMMAND_TELL_WORKER   = "tell-worker"
COMMAND_DISPATCH      = "dispatch"
COMMAND_RESET_SESSION = "reset-session"
COMMAND_OPEN_PULL     = "open-pull"
COMMAND_MERGE_PULL    = "merge-pull"
COMMAND_PRESENT       = "present"
COMMAND_TELL_MANAGER  = "tell-manager"
COMMAND_ASK_MANAGER   = "ask-manager"
COMMAND_REMIND        = "remind-overseer"
COMMAND_REMINDERS     = "reminders"
COMMAND_CANCEL        = "cancel-reminder"
COMMAND_PAUSE         = "pause"
COMMAND_RESUME        = "resume"
COMMAND_PAUSED        = "paused"

# The commands that need no project: the reminders, and pausing
REMINDER_COMMANDS = (COMMAND_REMIND, COMMAND_REMINDERS, COMMAND_CANCEL)
PAUSE_COMMANDS    = (COMMAND_PAUSE, COMMAND_RESUME, COMMAND_PAUSED)

# The commands that only a top-level agent or the owner may run
TOP_AGENT_COMMANDS = (COMMAND_TELL_MANAGER, COMMAND_ASK_MANAGER)

# The fields `add` and `edit` copy into the action when given
FIELDS_ADD  = ("worker", "start", "repeat", "repeat_until", "due")
FIELDS_EDIT = ("title", "done_when", "worker", "start", "repeat", "repeat_until", "due")

# How a line that reports a failed action starts, and the line a new card is reported with
FAILED_PREFIX = "Could not"
ADDED_PATTERN = re.compile(r"Added #(\d+)")


# ------------------------------------
# --- Classes
# ------------------------------------

# What one run of the board command works with
@dataclass(frozen=True, kw_only=True)
class BoardCall:
    """
    The platform as one run of the board command sees it.

    --- Attributes ---
    settings
        Where the board and the forge are.
    registry
        The projects and the top-level agents.
    connection
        Open state database.
    environment
        The variables the command was run with, which say which role and agent runs it.
    now
        Time zone aware current time.
    start_workers
        Starts the workers of a project, by project name.
    start_manager
        Starts the manager of a project, by project name.
    start_top_agent
        Starts a top-level agent, by its name.
    manager_dir
        The folder the managers' checkouts are in, where a manager writes its slide deck.
    reviews_dir
        The folder the owner's reviews are kept in.
    """

    settings        : Settings
    registry        : Registry
    connection      : sqlite3.Connection
    environment     : Mapping[str, str]
    now             : datetime
    start_workers   : Callable[[str], Any] = start_worker_processes
    start_manager   : Callable[[str], Any] = start_manager_process
    start_top_agent : Callable[[str], Any] = start_top_agent_process
    manager_dir     : Path = MANAGER_DIR
    reviews_dir     : Path = REVIEWS_DIR

    # The role the command is run in
    @property
    def role(self) -> str | None:
        """Return the role that runs the command, or None when a person does."""
        return self.environment.get(ROLE_VARIABLE)

    # The top-level agent the command is run by
    @property
    def top_agent_name(self) -> str | None:
        """Return the top-level agent that runs the command, or None."""
        return self.environment.get(TOP_AGENT_VARIABLE)


# ------------------------------------
# --- Building an action
# ------------------------------------

# Read a position argument: a card number or "top"
def parse_position(value: str) -> int | str:
    """Return "top", or the card number a position names."""
    position = "top" if value == "top" else int(value.lstrip("#"))
    return position


# Build the board action from parsed arguments
def build_action(arguments: argparse.Namespace) -> Dict[str, Any]:
    """
    Turn a changing command's arguments into a board action.

    --- Arguments ---
    arguments
        The parsed command line.
    --- Returns ---
        The action, with its name under "do", ready to be checked.
    """

    # Read the body from a file or the argument
    body = getattr(arguments, "body", None)
    if getattr(arguments, "body_file", None) is not None:
        body = Path(arguments.body_file).read_text()

    # Adding and editing a card
    command = arguments.command
    action: Dict[str, Any] = {}
    if command == COMMAND_ADD:
        action = {
            "do"        : ACTION_ADD_CARD,
            "title"     : arguments.title,
            "body"      : body or "",
            "done_when" : arguments.done_when,
            "status"    : arguments.status,
        }
        if arguments.blocked_by:
            action["blocked_by"] = arguments.blocked_by
        if arguments.auto_merge:
            action["auto_merge"] = True
        if arguments.owner_review:
            action["owner_review"] = True
        action.update({name: getattr(arguments, name) for name in FIELDS_ADD if getattr(arguments, name) is not None})
    if command == COMMAND_EDIT:
        action = {"do": ACTION_EDIT_CARD, "card": arguments.card}
        if body is not None:
            action["body"] = body
        action.update({name: getattr(arguments, name) for name in FIELDS_EDIT if getattr(arguments, name) is not None})
    if command in (COMMAND_ADD, COMMAND_EDIT) and arguments.repos is not None:
        action["repos"] = parse_repos(" ".join(arguments.repos))

    # The other changes
    if command == COMMAND_MOVE:
        action = {"do": ACTION_MOVE_CARD, "card": arguments.card, "status": arguments.status}
    if command in (COMMAND_LINK, COMMAND_UNLINK):
        action = {"do": command, "card": arguments.card, "blocked_by": arguments.blocked_by}
    if command == COMMAND_AUTO_MERGE:
        action = {"do": ACTION_SET_AUTO_MERGE, "card": arguments.card, "on": arguments.on == "on"}
    if command == COMMAND_OWNER_REVIEW:
        action = {"do": ACTION_SET_OWNER_REVIEW, "card": arguments.card, "on": arguments.on == "on"}
    if command == COMMAND_CLOSE:
        action = {"do": ACTION_CLOSE_CARD, "card": arguments.card, "reason": arguments.reason}
    if command == COMMAND_TELL_WORKER:
        action = {"do": ACTION_TELL_WORKER, "card": arguments.card, "text": arguments.text}
    if command == COMMAND_DISPATCH:
        action = {"do": ACTION_DISPATCH}
    if getattr(arguments, "after", None) is not None:
        action["after"] = parse_position(arguments.after)

    # Return output
    return action


# ------------------------------------
# --- Commands without a project
# ------------------------------------

# Set, list or cancel a top-level agent's reminders
def run_reminder_command(call: BoardCall, arguments: argparse.Namespace) -> str:
    """
    Carry out a reminder command. Writes to the state store. A refused command raises ValueError.

    --- Arguments ---
    call
        The platform as this run sees it.
    arguments
        The parsed command line.
    --- Returns ---
        What to print.
    """

    # Nobody to remind without an overseer
    connection, registry = call.connection, call.registry
    if registry.overseer is None:
        raise ValueError("The platform has no overseer to remind.")
    timezone = registry.dispatcher.timezone

    # Set one
    if arguments.command == COMMAND_REMIND:
        reminder_id = set_reminder(
            connection,
            arguments.text,
            at_text=arguments.at,
            every_text=arguments.every,
            until_text=arguments.until,
            now=call.now,
            timezone=timezone,
            role=call.role,
            agent_name=call.top_agent_name,
        )
        reminder = get_reminder(connection=connection, reminder_id=reminder_id)
        if reminder is None:
            raise ValueError("The reminder could not be stored.")
        return f"Set {format_reminder(reminder, timezone=timezone)}"

    # List them
    if arguments.command == COMMAND_REMINDERS:
        reminders = list_reminders(connection=connection, include_done=arguments.all)
        if len(reminders) == 0:
            return "No reminders."
        return "\n".join(format_reminder(reminder, timezone=timezone) for reminder in reminders)

    # Cancel one
    if call.role == ROLE_MANAGER:
        raise ValueError("Reminders are the overseer's.")
    if not cancel_reminder(connection=connection, reminder_id=arguments.reminder):
        raise ValueError(f"Reminder #{arguments.reminder} isn't set (or already ended).")
    text = f"Cancelled reminder #{arguments.reminder}."

    # Return output
    return text


# Pause or resume card work, or list what is paused
def run_pause_command(call: BoardCall, command: str, *, project_name: str | None, reason: str | None = None) -> str:
    """
    Carry out pause, resume or paused, for one project or, with no project, every project. Writes to the state
    store. A refused command raises ValueError.

    --- Arguments ---
    call
        The platform as this run sees it.
    command
        One of the pause commands.
    project_name
        The project to pause or resume. None means every project.
    reason
        Why card work is paused, for the record.
    --- Returns ---
        What to print.
    """

    # What is paused
    connection = call.connection
    if command == COMMAND_PAUSED:
        rows = list_pauses(connection=connection)
        lines = []
        for row in rows:
            scope_shown = "Every project" if row["scope"] == PAUSE_ALL else row["scope"]
            why = f" ({row['reason']})" if row["reason"] else ""
            lines.append(f"{scope_shown}: paused since {row['since']}{why}")
        return "\n".join(lines) if len(lines) > 0 else "Nothing is paused."

    # Pausing is a top-level agent's or the owner's, not a manager's
    if call.role == ROLE_MANAGER:
        raise ValueError(f"Managers can't {command} card work; ask the overseer.")

    # Pause one project, or all of them
    scope = PAUSE_ALL
    if project_name is not None:
        scope = find_entry(registry=call.registry, name=project_name).project.name
    target = "every project" if scope == PAUSE_ALL else scope
    if command == COMMAND_PAUSE:
        if set_pause(connection=connection, scope=scope, reason=reason):
            return f"Card work paused for {target}."
        return f"Card work was already paused for {target}."

    # Resume, and say what is still paused
    if not clear_pause(connection=connection, scope=scope):
        return f"Card work wasn't paused for {target}."
    scopes_left = [row["scope"] for row in list_pauses(connection=connection)]
    note = ""
    if PAUSE_ALL in scopes_left:
        note = " Every project is still paused, though (resume with no --project)."
    elif project_name is None and len(scopes_left) > 0:
        note = f" Still paused on their own: {', '.join(scopes_left)}."
    text = f"Card work resumed for {target}.{note}"

    # Return output
    return text


# ------------------------------------
# --- Commands on a project
# ------------------------------------

# Retire one worker's live session in a project
def reset_worker_session(connection: sqlite3.Connection, entry: ProjectEntry, worker_name: str, *, reason: str) -> str:
    """
    Retire a worker's live session in the project (a shared worker's session there only), so its next run starts
    fresh. Writes to the state store. A name that is not one of the project's workers raises ValueError.

    --- Arguments ---
    connection
        Open state database.
    entry
        The project.
    worker_name
        The worker's name, in any case: one of the project's own workers or a shared worker.
    reason
        Why, for the record.
    --- Returns ---
        What was retired, or that there was no live session.
    """

    # Find the worker (never the manager: its session is not a worker's)
    workers = [*entry.workers, *entry.shared]
    member = find_member(entry=entry, name=worker_name)
    if member is None or member not in workers:
        names = ", ".join(worker.name for worker in workers)
        raise ValueError(f"{worker_name!r} is not one of {entry.project.name}'s workers ({names}).")

    # Retire its session
    session = reset_session(connection=connection, project=entry.project, member=member, reason=reason)
    text = f"{member.name} has no live session in {entry.project.name}; nothing to reset."
    if session is not None:
        text = (
            f"Retired {member.name}'s session {session.session_ref} in {entry.project.name} (started "
            f"{session.created_at}): {reason}. Its next run starts fresh."
        )

    # Return output
    return text


# Describe one card in one line
def format_card_line(card: Card) -> str:
    """
    Return a card as one line of the list: number, status, worker, title, then what is set on it.

    --- Arguments ---
    card
        The card.
    --- Returns ---
        The line.
    """

    # What is set on the card
    extras = ""
    if len(card.blockers) > 0:
        extras += " blocked by " + ", ".join(f"#{number}" for number in card.blockers)
    pull = get_open_pull(card=card)
    if pull is not None:
        extras += f" (PR #{pull.number})"
    if card.start is not None:
        extras += f" starts {card.start}"
    if card.due is not None:
        extras += f" due {card.due}"
    if card.repeat is not None:
        extras += f" every {card.repeat}"

    # Number, status and worker in columns
    number = f"#{card.number}" if card.number is not None else "-"
    line = f"{number:<5} {card.status or '-':<12} {card.worker or '-':<12} {card.title}{extras}"

    # Return output
    return line


# Relay an instruction to a project's manager
def tell_manager(call: BoardCall, entry: ProjectEntry, text: str) -> str:
    """
    Say an instruction in the project's channel, queue it for its manager, and wake the manager. Writes to the
    state store and starts the manager.

    --- Arguments ---
    call
        The platform as this run sees it.
    entry
        The project.
    text
        The instruction.
    --- Returns ---
        What to print.
    """

    # Who relays it: the agent running the command, else the overseer
    registry, project_name = call.registry, entry.project.name
    sender = call.top_agent_name or (registry.overseer.name if registry.overseer is not None else "the overseer")

    # Say it, queue it, and wake the manager
    add_alert(call.connection, project_name, KIND_RELAYED, f"For {entry.manager.name}: {text}", speaker=sender)
    add_message(
        call.connection,
        project_name,
        f"From {sender}, relaying for {registry.owner}: {text}",
        kind=MESSAGE_RELAYED,
    )
    call.start_manager(project_name)
    line = f"Relayed to {entry.manager.name} and woke it."

    # Return output
    return line


# Ask a project's manager a question
def ask(call: BoardCall, entry: ProjectEntry, text: str) -> str:
    """
    Store a top-level agent's question for the project's manager and wake the manager. Writes to the state store
    and starts the manager. A refused question raises ValueError.

    --- Arguments ---
    call
        The platform as this run sees it.
    entry
        The project.
    text
        The question.
    --- Returns ---
        What to print.
    """

    # Store the question, within the limits, and wake the manager
    question_id = ask_manager(
        call.connection,
        call.registry,
        entry,
        text,
        now=call.now,
        role=call.role,
        is_answers_only=call.environment.get(NO_ASK_VARIABLE) == "1",
        asker_name=call.top_agent_name,
    )
    call.start_manager(entry.project.name)
    line = f"Asked {entry.manager.name} (question #{question_id}) and woke it. Its answer comes back as a message."

    # Return output
    return line


# Open a pull request from a branch, for a card or on its own
def open_branch_pull(
        call: BoardCall,
        entry: ProjectEntry,
        repo: str,
        *,
        branch: str,
        title: str,
        body: str,
        base: str | None = None,
        card_number: int | None = None,
    ) -> str:
    """
    Open a pull request in the project's repo from a branch that is already pushed. Named a card, the pull request
    is recorded against it and linked at the top of the card, and the card closes when it merges. Writes to the
    forge, the board and the state store.

    --- Arguments ---
    call
        The platform as this run sees it.
    entry
        The project.
    repo
        The project's repo, as "owner/name".
    branch
        The branch the pull request comes from.
    title
        The pull request's title.
    body
        Its description.
    base
        The branch it merges into. None uses the project's branch, or else the repo's default.
    card_number
        The card the pull request is for, or None.
    --- Returns ---
        What to print.
    """

    # Find the card, and the branch to merge into
    project = entry.project
    board = load_board(get_board_source(call.settings, repo=repo))
    card = find_card_by_number(board, number=card_number) if card_number is not None else None
    if base is None:
        base = project.branch or get_default_branch(project.folder, get_git_login(call.settings))

    # Open it, saying what it closes where the board needs that said
    closing = get_closing_text(board, card) if card is not None else None
    if closing is not None:
        body = f"{body.rstrip()}\n\n{closing}"
    pull = open_pull(call.settings.forge, repo=repo, head=branch, base=base, title=title, body=body)
    line = f"Opened pull request #{pull.number}: {pull.url}"

    # Record it against its card and link it there
    if card is not None:
        add_card_pull(
            call.connection,
            project.name,
            card_item_id=card.card_id,
            repo=repo,
            number=pull.number,
            url=pull.url,
        )
        link_card_pulls(call.connection, project.name, board, card, own=pull)
        line += f" (for card #{card.number})"

    # Return output
    return line


# Change the board with one action
def change_board(call: BoardCall, entry: ProjectEntry, repo: str, arguments: argparse.Namespace) -> List[str]:
    """
    Carry out a changing command: build its action, check it, apply it, check the platform's access to any other
    repos the card names, and wake the workers when the change calls for it. Writes to the board and the state
    store. An action that fails the check raises ValueError.

    --- Arguments ---
    call
        The platform as this run sees it.
    entry
        The project.
    repo
        The project's repo, as "owner/name".
    arguments
        The parsed command line.
    --- Returns ---
        What to print, one line per thing done; a line starting "Could not" reports a failure.
    """

    # Build and check the action; entries in --repos that are not owner/name are skipped and said
    project = entry.project
    action = build_action(arguments)
    repos_given = " ".join(getattr(arguments, "repos", None) or [])
    lines = [f"Skipped {bad!r} in --repos: not owner/name" for bad in find_bad_repos(repos_given)]
    if "repos" in action:
        action["repos"] = parse_repos(" ".join(action["repos"]), own_repo=repo)
    validate_action(action)

    # Apply it
    source = get_board_source(call.settings, repo=repo)
    roles = get_team_roles(entry)
    lines_done, should_wake = apply_actions(call.connection, project.name, source, [action], roles=roles)
    lines += lines_done
    is_failed = any(line.startswith(FAILED_PREFIX) for line in lines_done)

    # A card naming other repos: check the platform's access there now, while it is planned
    if len(action.get("repos", [])) > 0 and not is_failed:
        number = arguments.card if arguments.command == COMMAND_EDIT else None
        added = ADDED_PATTERN.match(lines_done[0]) if len(lines_done) > 0 else None
        if added is not None:
            number = int(added.group(1))
        lines += check_card_access(
            call.connection,
            call.registry,
            call.settings.forge,
            project_name=project.name,
            card_title=arguments.title or (f"#{number}" if number is not None else "the card"),
            repos=action["repos"],
            now=call.now,
            start_top_agent=call.start_top_agent,
            card_number=number,
        )

    # Wake the workers when the change gives them something to do
    if should_wake:
        names = ", ".join(member.name for member in [*entry.workers, *entry.shared])
        if entry.active:
            call.start_workers(project.name)
            lines.append(f"Woke {names}.")
        else:
            lines.append(f"{project.name} is not active, so {names} were not woken.")

    # Return output
    return lines


# Carry out one command on a project
def run_project_command(call: BoardCall, arguments: argparse.Namespace) -> List[str]:
    """
    Carry out a command that names a project. A refused command raises ValueError.

    --- Arguments ---
    call
        The platform as this run sees it.
    arguments
        The parsed command line, with its project.
    --- Returns ---
        What to print; a line starting "Could not" reports a failure.
    """

    # Resetting a worker's session needs only the state store
    command = arguments.command
    entry = find_entry(registry=call.registry, name=arguments.project)
    project = entry.project
    if command == COMMAND_RESET_SESSION:
        return [reset_worker_session(call.connection, entry, arguments.worker, reason=arguments.reason)]

    # Relaying to and asking the manager are a top-level agent's
    if command in TOP_AGENT_COMMANDS and call.role == ROLE_MANAGER:
        raise ValueError(f"Managers can't use {command}; it is the overseer's.")
    if command == COMMAND_TELL_MANAGER:
        return [tell_manager(call, entry, arguments.text)]
    if command == COMMAND_ASK_MANAGER:
        return [ask(call, entry, arguments.text)]

    # Everything else works on the project's repo
    repo = get_project_repo(project)
    if repo is None:
        raise ValueError(f"{project.name} has no repo on the forge.")

    # Reading
    if command == COMMAND_LIST:
        board = load_board(get_board_source(call.settings, repo=repo))
        return [format_card_line(card) for card in board.cards]
    if command == COMMAND_SHOW:
        board = load_board(get_board_source(call.settings, repo=repo))
        card = find_card_by_number(board, number=arguments.card)
        return [format_digest_card(card, has_body=True, default_worker=entry.workers[0].name)]

    # Pull requests: a worker's are opened and merged for it, never by it
    if command in (COMMAND_OPEN_PULL, COMMAND_MERGE_PULL) and call.role == ROLE_WORKER:
        raise ValueError(f"Workers can't use {command}; the platform opens your pull request for you.")
    if command == COMMAND_OPEN_PULL:
        body = Path(arguments.body_file).read_text() if arguments.body_file is not None else arguments.body or ""
        line = open_branch_pull(
            call,
            entry,
            repo,
            branch=arguments.branch,
            title=arguments.title,
            body=body,
            base=arguments.base,
            card_number=arguments.card,
        )
        return [line]
    if command == COMMAND_MERGE_PULL:
        repo_pull = arguments.repo or repo
        error = merge_pull(call.settings.forge, repo=repo_pull, number=arguments.number, head_ref=arguments.head)
        if error is not None:
            return [f"{FAILED_PREFIX} merge pull request #{arguments.number} in {repo_pull}: {error}"]
        return [f"Merged pull request #{arguments.number} in {repo_pull}."]

    # Presenting a card in Review to the owner, from the deck in the manager's checkout
    if command == COMMAND_PRESENT:
        if call.role == ROLE_WORKER:
            raise ValueError(f"Workers can't use {command}; the project's manager presents your card.")
        board = load_board(get_board_source(call.settings, repo=repo))
        line = present_card(
            call.settings,
            call.connection,
            entry,
            find_card_by_number(board, number=arguments.card),
            headline=arguments.headline,
            folder=get_manager_folder(project.name, manager_dir=call.manager_dir),
            reviews_dir=call.reviews_dir,
        )
        return [line]

    # Changing the board
    lines = change_board(call, entry, repo, arguments)

    # Return output
    return lines


# Carry out one command
def run_command(call: BoardCall, arguments: argparse.Namespace) -> List[str]:
    """
    Carry out one board command. A refused command raises ValueError, or ToolError when the board or the forge
    fails.

    --- Arguments ---
    call
        The platform as this run sees it.
    arguments
        The parsed command line.
    --- Returns ---
        What to print; a line starting "Could not" reports a failure.
    """

    # The commands that need no project, then the ones that do
    command = arguments.command
    if command in REMINDER_COMMANDS:
        lines = [run_reminder_command(call, arguments)]
    elif command in PAUSE_COMMANDS:
        reason = getattr(arguments, "reason", None)
        lines = [run_pause_command(call, command, project_name=arguments.project, reason=reason)]
    elif arguments.project is None:
        raise ValueError(f"{command} needs --project, or to be run inside the project's repo")
    else:
        lines = run_project_command(call, arguments)

    # Return output
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Add the arguments that describe a card
def add_card_arguments(parser: argparse.ArgumentParser, *, is_new: bool) -> None:
    """
    Add to a parser the arguments `add` and `edit` share.

    --- Arguments ---
    parser
        The command's parser.
    is_new
        True for `add`, whose title and done-when are required.
    """

    # What the card says, who works it, and when
    clears = "" if is_new else ' ("" clears it)'
    parser.add_argument("--title", required=is_new)
    parser.add_argument("--body")
    parser.add_argument("--body-file")
    parser.add_argument("--done-when", required=is_new)
    parser.add_argument("--worker", help="The team member who works it.")
    parser.add_argument("--start", help=f"When it may be worked (ISO 8601){clears}.")
    parser.add_argument("--repeat", help=f"How often it comes back: 1h, 1d, 1w, ...{clears}.")
    parser.add_argument("--repeat-until", help="The last time a copy may start.")
    parser.add_argument("--repos", nargs="*", help=f"Other repos it changes (owner/name){clears}.")
    parser.add_argument("--due", help=f"Its deadline (ISO 8601): due-soon cards go first{clears}.")
    return


# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for the board commands."""

    # Create parser
    statuses = [str(status) for status in Status]
    parser = argparse.ArgumentParser(prog="board", description="Read and change one project's cards.")
    parser.add_argument(
        "--project",
        help="The project's name; most commands need one (default: the one whose repo this is run in).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    # Reading
    commands.add_parser(COMMAND_LIST, help="Every card, in board order.")
    parser_show = commands.add_parser(COMMAND_SHOW, help="One card in full.")
    parser_show.add_argument("card", type=int)

    # Cards
    parser_add = commands.add_parser(COMMAND_ADD, help="Add a card.")
    add_card_arguments(parser_add, is_new=True)
    parser_add.add_argument("--status", default=str(Status.TODO), choices=statuses)
    parser_add.add_argument("--blocked-by", type=int, nargs="*")
    parser_add.add_argument("--after", help="A card number, or top.")
    parser_add.add_argument("--auto-merge", action="store_true")
    parser_add.add_argument("--owner-review", action="store_true", help="The owner reviews it before it merges.")
    parser_edit = commands.add_parser(COMMAND_EDIT, help="Change a card.")
    parser_edit.add_argument("card", type=int)
    add_card_arguments(parser_edit, is_new=False)
    parser_move = commands.add_parser(COMMAND_MOVE, help="Change a card's status or place.")
    parser_move.add_argument("card", type=int)
    parser_move.add_argument("--status", required=True, choices=statuses)
    parser_move.add_argument("--after", help="A card number, or top.")
    for name in (COMMAND_LINK, COMMAND_UNLINK):
        parser_link = commands.add_parser(name, help=f"{name.title()} 'blocked by'.")
        parser_link.add_argument("card", type=int)
        parser_link.add_argument("--blocked-by", type=int, required=True)
    parser_auto = commands.add_parser(COMMAND_AUTO_MERGE, help="Merge without the owner's review, or not.")
    parser_auto.add_argument("card", type=int)
    parser_auto.add_argument("on", choices=["on", "off"])
    parser_owner = commands.add_parser(COMMAND_OWNER_REVIEW, help="The owner reviews it before it merges, or not.")
    parser_owner.add_argument("card", type=int)
    parser_owner.add_argument("on", choices=["on", "off"])
    parser_close = commands.add_parser(COMMAND_CLOSE, help="Close a card as not planned.")
    parser_close.add_argument("card", type=int)
    parser_close.add_argument("--reason", required=True)

    # The workers
    parser_tell = commands.add_parser(COMMAND_TELL_WORKER, help="Pass a message to the card's worker.")
    parser_tell.add_argument("card", type=int)
    parser_tell.add_argument("--text", required=True)
    commands.add_parser(COMMAND_DISPATCH, help="Wake the workers now.")
    parser_reset = commands.add_parser(COMMAND_RESET_SESSION, help="Retire a worker's broken session.")
    parser_reset.add_argument("--worker", required=True, help="The worker's name.")
    parser_reset.add_argument("--reason", default="reset by hand", help="Why, for the record.")

    # Pull requests
    parser_open = commands.add_parser(COMMAND_OPEN_PULL, help="Open a pull request from a pushed branch.")
    parser_open.add_argument("--branch", required=True, help="The branch it comes from.")
    parser_open.add_argument("--title", required=True)
    parser_open.add_argument("--body")
    parser_open.add_argument("--body-file")
    parser_open.add_argument("--base", help="The branch it merges into (default: the project's).")
    parser_open.add_argument("--card", type=int, help="The card it is for, which closes when it merges.")
    parser_merge = commands.add_parser(COMMAND_MERGE_PULL, help="Merge a pull request at the commit you tested.")
    parser_merge.add_argument("number", type=int)
    parser_merge.add_argument("--head", required=True, help="The head commit it must still end at.")
    parser_merge.add_argument("--repo", help="Its repo (default: the project's), as owner/name.")

    # The owner's review page
    parser_present = commands.add_parser(COMMAND_PRESENT, help="Put a card in Review before the owner, as slides.")
    parser_present.add_argument("card", type=int)
    parser_present.add_argument("--headline", required=True, help="One sentence for the owner: what was done.")

    # The manager, from a top-level agent
    parser_relay = commands.add_parser(COMMAND_TELL_MANAGER, help="Relay an instruction to the project's manager.")
    parser_relay.add_argument("--text", required=True)
    parser_ask = commands.add_parser(COMMAND_ASK_MANAGER, help="Ask the project's manager a question.")
    parser_ask.add_argument("--text", required=True, help="The question, in plain words.")

    # The top-level agents' reminders (no project)
    parser_remind = commands.add_parser(COMMAND_REMIND, help="Set a reminder, once or repeating.")
    parser_remind.add_argument("--at", required=True, help="When it is first due: ISO 8601 with an offset, or now.")
    parser_remind.add_argument("--every", help="How often it repeats: 15m, 6h, 1d, 1w, ...")
    parser_remind.add_argument("--until", help="The last time a repeating one may fire.")
    parser_remind.add_argument("--text", required=True, help="What to be reminded of.")
    parser_reminders = commands.add_parser(COMMAND_REMINDERS, help="The reminders that are set.")
    parser_reminders.add_argument("--all", action="store_true", help="Include done and cancelled ones.")
    parser_cancel = commands.add_parser(COMMAND_CANCEL, help="Cancel a reminder.")
    parser_cancel.add_argument("reminder", type=int)

    # Pausing card work
    parser_pause = commands.add_parser(COMMAND_PAUSE, help="Pause card work: every project, or --project's.")
    parser_pause.add_argument("--reason", help="Why, for the record.")
    commands.add_parser(COMMAND_RESUME, help="Resume card work: every project, or --project's.")
    commands.add_parser(COMMAND_PAUSED, help="What is paused.")

    # Return output
    return parser


# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the board command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments and load the platform
    arguments = build_parser().parse_args(arguments_line)
    registry = load_registry()
    is_about_one = arguments.command not in (*REMINDER_COMMANDS, *PAUSE_COMMANDS)
    if arguments.project is None and is_about_one:
        entry_here = find_entry_at(registry, Path.cwd())
        arguments.project = entry_here.project.name if entry_here is not None else None
    connection = open_state()
    call = BoardCall(
        settings=load_settings(),
        registry=registry,
        connection=connection,
        environment=dict(os.environ),
        now=datetime.now(UTC),
    )

    # Run the command; a refused one stops with its reason
    try:
        lines = run_command(call, arguments)
    except (ValueError, ToolError) as error:
        raise SystemExit(str(error)) from error
    finally:
        connection.close()
    for line in lines:
        print(line)
    if any(line.startswith(FAILED_PREFIX) for line in lines):
        sys.exit(1)

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs the commands on a memory board and forge and a temporary state store."""

    # Import test tools
    import tempfile
    from dataclasses import replace
    import pytest
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.cards import list_card_pulls
    from simplesoftwarefactory.state.holds import is_paused
    from simplesoftwarefactory.state.messages import MESSAGE_QUESTION, list_pending_messages
    from simplesoftwarefactory.state.sessions import get_live_session, save_session
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, PullState
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource, Permission
    from simplesoftwarefactory.projects import ROLE_OVERSEER
    from simplesoftwarefactory.review_decks import DECK_DIR_RELATIVE, DECK_FILE, list_reviews
    from simplesoftwarefactory.roles.worker import get_session_key

    # The parser builds each command's action
    parser = build_parser()
    def parse(*words: str) -> argparse.Namespace:
        return parser.parse_args(list(words))
    added = parse("--project", "P", "add", "--title", "T", "--done-when", "D", "--due", "2026-12-03T17:00:00-07:00")
    assert build_action(added)["due"] == "2026-12-03T17:00:00-07:00" and build_action(added)["status"] == "To Do"
    cleared = build_action(parse("--project", "P", "edit", "12", "--due", ""))
    assert cleared == {"do": "edit_card", "card": 12, "due": ""}
    with_repos = parse("--project", "P", "add", "--title", "Site PR", "--done-when", "x", "--repos", "a/b", "c/d")
    assert build_action(with_repos)["repos"] == ["a/b", "c/d"]
    assert build_action(parse("--project", "P", "edit", "16", "--repos", ""))["repos"] == []
    assert "repos" not in build_action(parse("--project", "P", "edit", "16", "--title", "T"))
    moved = build_action(parse("--project", "P", "move", "12", "--status", "Backlog", "--after", "top"))
    assert moved == {"do": "move_card", "card": 12, "status": "Backlog", "after": "top"}
    reset = parse("--project", "P", "reset-session", "--worker", "Tinker")
    assert (reset.command, reset.worker, reset.reason) == (COMMAND_RESET_SESSION, "Tinker", "reset by hand")
    for words in (("--project", "P", "ask-manager"), ("--project", "P", "merge-pull", "3")):
        with pytest.raises(SystemExit):
            parse(*words)

    # A platform with one project, a shared worker, an overseer, and a memory board and forge
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    tinker = Member(name="Tinker", agent=AGENT_QWEN_CODE)
    helper = Member(name="Helper", agent=AGENT_CLAUDE_CODE)
    keeper = Member(name="Keeper", agent=AGENT_CLAUDE_CODE)
    entry = ProjectEntry(
        project=Project(name="Recipe Box", folder=Path("/tmp/x"), board_number=7, owner="Ada", repo="ada/recipes"),
        active=True,
        daily_cap=10,
        manager=keeper,
        workers=[tinker],
        shared=[helper],
    )
    overseer = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    registry = Registry(dispatcher=dispatcher, entries=[entry], overseer=overseer, owner="Ada")
    card = Card(card_id="I_1", title="Add soups", body="All of them.", status=Status.TODO, number=1, done_when="Done.")
    board_store = MemoryBoard(cards=[card], workers={"Keeper": "manager", "Tinker": "worker", "Helper": "worker"})
    forge_store = MemoryForge(owner="ada", permission_by_repo={"ada/site": Permission.READ})
    settings = Settings(
        board=BoardSource(engine="memory", options={OPTION_STORE: board_store}),
        forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: forge_store}),
        chat=ChatSource(engine="memory"),
        checks="local",
    )
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        started: List[Tuple[str, str]] = []
        now = datetime(2026, 11, 28, 20, 0, tzinfo=UTC)
        def run(
                *words: str,
                role: str | None = None,
                agent_name: str | None = None,
                is_answers_only: bool = False,
            ) -> List[str]:
            environment = {}
            if role is not None:
                environment[ROLE_VARIABLE] = role
            if agent_name is not None:
                environment[TOP_AGENT_VARIABLE] = agent_name
            if is_answers_only:
                environment[NO_ASK_VARIABLE] = "1"
            call = BoardCall(
                settings=settings,
                registry=registry,
                connection=connection,
                environment=environment,
                now=now,
                start_workers=lambda name: started.append(("work", name)),
                start_manager=lambda name: started.append(("manage", name)),
                start_top_agent=lambda name: started.append(("oversee", name)),
                manager_dir=Path(folder) / "managers",
                reviews_dir=Path(folder) / "reviews",
            )
            return run_command(call, parse(*words))
        def on_project(
                *words: str,
                role: str | None = None,
                agent_name: str | None = None,
                is_answers_only: bool = False,
            ) -> List[str]:
            return run(
                "--project",
                "Recipe Box",
                *words,
                role=role,
                agent_name=agent_name,
                is_answers_only=is_answers_only,
            )

        # Reading: the list, and one card in full
        assert on_project("list") == ["#1    To Do        -            Add soups"]
        shown = on_project("show", "1")[0]
        assert shown.startswith("### #1 Add soups") and "Worker: Tinker (nobody assigned)" in shown
        assert "All of them." in shown
        with pytest.raises(ValueError, match="needs --project"):
            run("list")

        # Adding a card that changes another repo: the card is added and access is checked
        lines = on_project("add", "--title", "Site PR", "--done-when", "Merged.", "--repos", "ada/site", "nope")
        assert lines[0] == "Skipped 'nope' in --repos: not owner/name" and lines[1].startswith("Added #2")
        assert lines[2:4] == ["Access: ada/site read", "  asked Overseer to grant write access to ada/site"]
        assert len(lines) == 4 and started == [("oversee", "Overseer")]
        assert on_project("dispatch")[-1] == "Woke Tinker, Helper." and started[-1] == ("work", "Recipe Box")
        assert len(on_project("list")) == 2
        with pytest.raises(ValueError):
            on_project("add", "--title", "Bad", "--done-when", "x", "--start", "tomorrow")

        # A change that fails is reported on a line of its own
        assert on_project("move", "99", "--status", "Backlog")[0].startswith(FAILED_PREFIX)

        # Opening a pull request for a card records and links it; merging needs the head that was tested
        started.clear()
        opened = on_project("open-pull", "--branch", "soups", "--title", "Soups", "--base", "main", "--card", "1")
        assert opened == ["Opened pull request #1: https://forge.test/ada/recipes/pull/1 (for card #1)"]
        recorded = list_card_pulls(connection, "Recipe Box", "I_1")
        assert [(pull.repo, pull.number) for pull in recorded] == [("ada/recipes", 1)]
        assert "https://forge.test/ada/recipes/pull/1" in board_store.cards[0].body
        with pytest.raises(ValueError, match="Workers can't use open-pull"):
            on_project("open-pull", "--branch", "x", "--title", "X", "--base", "main", role=ROLE_WORKER)
        stored = forge_store.pulls[0]
        stored.pull = replace(stored.pull, head_ref="abc123")
        refused = on_project("merge-pull", "1", "--head", "fff000")
        assert refused == [f"{FAILED_PREFIX} merge pull request #1 in ada/recipes: Head commit is abc123, not fff000."]
        assert on_project("merge-pull", "1", "--head", "abc123") == ["Merged pull request #1 in ada/recipes."]
        assert stored.pull.state == PullState.MERGED

        # A manager presents a card in Review from the deck in its checkout; a worker may not, and slides are needed
        assert on_project("move", "2", "--status", "Review")[0].startswith("Moved")
        with pytest.raises(ValueError, match="Workers can't use present"):
            on_project("present", "2", "--headline", "The site PR is ready.", role=ROLE_WORKER)
        with pytest.raises(ValueError, match="no slides to present"):
            on_project("present", "2", "--headline", "The site PR is ready.", role=ROLE_MANAGER)
        deck_dir = get_manager_folder("Recipe Box", manager_dir=Path(folder) / "managers") / DECK_DIR_RELATIVE
        deck_dir.mkdir(parents=True)
        (deck_dir / DECK_FILE).write_text('{"slides": [{"title": "The new page", "text": "It lists soups."}]}')
        presented = on_project("present", "2", "--headline", "The site PR is ready.", role=ROLE_MANAGER)
        assert presented[0].startswith("Presented #2 to Ada with 1 slide(s): ")
        reviews = list_reviews(reviews_dir=Path(folder) / "reviews")
        assert [(review.card_title, review.headline) for review in reviews] == [("Site PR", "The site PR is ready.")]

        # A top-level agent relays to the manager and asks it; a manager may do neither
        assert on_project("tell-manager", "--text", "Ship soups.", agent_name="Overseer") == [
            "Relayed to Keeper and woke it.",
        ]
        asked = on_project("ask-manager", "--text", "Ready?", role=ROLE_OVERSEER, agent_name="Overseer")
        assert asked[0].startswith("Asked Keeper (question #") and started == [("manage", "Recipe Box")] * 2
        waiting = list_pending_messages(connection=connection, project="Recipe Box")
        assert waiting[0].text == "From Overseer, relaying for Ada: Ship soups."
        assert waiting[1].kind == MESSAGE_QUESTION
        relayed = [row for row in list_unsent_alerts(connection=connection) if row["kind"] == KIND_RELAYED]
        assert (relayed[0]["speaker"], relayed[0]["text"]) == ("Overseer", "For Keeper: Ship soups.")
        with pytest.raises(ValueError, match="Managers can't use tell-manager"):
            on_project("tell-manager", "--text", "x", role=ROLE_MANAGER)
        with pytest.raises(ValueError, match="only passes on answers"):
            on_project("ask-manager", "--text", "Again?", role=ROLE_OVERSEER, is_answers_only=True)

        # Resetting retires the worker's live session, in this project only; the manager's is not a worker's
        for project_name, member in (("Recipe Box", tinker), ("Recipe Box", helper), ("Other", helper)):
            save_session(connection, project_name, get_session_key(member=member), f"s-{member.name}")
        line = on_project("reset-session", "--worker", "tinker", "--reason", "looping")[0]
        assert "Retired Tinker's session s-Tinker" in line and "looping" in line
        key_tinker, key_helper = get_session_key(member=tinker), get_session_key(member=helper)
        assert get_live_session(connection=connection, project="Recipe Box", agent=key_tinker) is None
        assert "no live session" in on_project("reset-session", "--worker", "Tinker")[0]
        on_project("reset-session", "--worker", "Helper")
        assert get_live_session(connection=connection, project="Other", agent=key_helper) is not None
        for name in ("Keeper", "Nobody"):
            with pytest.raises(ValueError, match="not one of Recipe Box's workers"):
                on_project("reset-session", "--worker", name)

        # Pausing: every project or one, lifted one at a time; a manager may look but not pause
        assert run("paused") == ["Nothing is paused."]
        assert run("pause", "--reason", "pruning") == ["Card work paused for every project."]
        assert on_project("pause") == ["Card work paused for Recipe Box."]
        assert is_paused(connection=connection, project="Recipe Box")
        assert "Every project: paused since" in run("paused", role=ROLE_MANAGER)[0]
        assert on_project("resume")[0].endswith("still paused, though (resume with no --project).")
        assert run("resume") == ["Card work resumed for every project."]
        assert not is_paused(connection=connection, project="Recipe Box")
        assert run("resume") == ["Card work wasn't paused for every project."]
        with pytest.raises(ValueError, match="Managers can't pause"):
            run("pause", role=ROLE_MANAGER)
        with pytest.raises(ValueError):
            run("--project", "Nowhere", "pause")

        # Reminders need no project: set, listed and cancelled
        assert run("reminders") == ["No reminders."]
        set_line = run("remind-overseer", "--at", "2026-11-28T19:00:00-07:00", "--every", "6h", "--text", "Check soups")
        assert set_line == ["Set #1 · next 2026-11-28T19:00:00-07:00 · every 6h · Check soups"]
        assert run("reminders")[0].startswith("#1 · next")
        assert run("cancel-reminder", "1") == ["Cancelled reminder #1."]
        assert run("reminders") == ["No reminders."]
        assert run("reminders", "--all") == ["#1 · cancelled · every 6h · Check soups"]
        for words in (("cancel-reminder", "1"), ("remind-overseer", "--at", "soon", "--text", "x")):
            with pytest.raises(ValueError):
                run(*words)
        with pytest.raises(ValueError):
            run("remind-overseer", "--at", "now", "--text", "x", role=ROLE_MANAGER)
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
