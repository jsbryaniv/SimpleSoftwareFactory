# Documentation
"""
Board Command Line

Read and change one project's cards on the shared board from the terminal. Managers use it to
run their project's board; the owner can use it too. Cards are named by issue number. A thin
wrapper: it builds a board command, checks it (manager.validate_action), and carries it out as the
bot (manager.apply_actions), which also posts card moves to Discord.

Usage (always with --project, as named in projects.toml):
    python scripts/board_cli.py --project "Animal Facts" list
    python scripts/board_cli.py --project "Animal Facts" show 12
    python scripts/board_cli.py --project "Animal Facts" add --title "..." --body-file body.md \
        --done-when "..." [--worker NAME] [--status Backlog] [--blocked-by 12 13] [--after 11|top]
        [--auto-merge] [--owner-review] [--start 2026-12-01T07:00:00-07:00] [--repeat 1d]
        [--repeat-until TIME]
        [--repos owner/name ...]   (other repos it changes; the bot's Write there is checked)
        [--due 2026-12-03T17:00:00-07:00]
    python scripts/board_cli.py --project "Animal Facts" edit 12 [--title ...] [--body-file ...]
        [--done-when ...] [--worker NAME]
    python scripts/board_cli.py --project "Animal Facts" move 12 --status Backlog [--after 11]
    python scripts/board_cli.py --project "Animal Facts" link 13 --blocked-by 12   (or unlink)
    python scripts/board_cli.py --project "Animal Facts" auto-merge 12 on
    python scripts/board_cli.py --project "Animal Facts" owner-review 12 on
    python scripts/board_cli.py --project "Animal Facts" close 12 --reason "..."
    python scripts/board_cli.py --project "Animal Facts" tell-worker 12 --text "..."
    python scripts/board_cli.py --project "Animal Facts" tell-manager --text "..."   (the overseer)
    python scripts/board_cli.py --project "Animal Facts" ask-manager --text "..."    (the overseer;
        the manager's answer comes back to her as a message, and wakes her)
    python scripts/board_cli.py --project "Animal Facts" dispatch
    python scripts/board_cli.py --project "Animal Facts" reset-session --worker NAME \
        [--reason "..."]   (retires a worker's broken session; its next run starts fresh)

Pausing card work (the overseer or the owner; no worker or manager card runs start, but the cycle,
Discord replies, the overseer's updates and reminders, and the health check keep going, and a
pause survives reboots):
    python scripts/board_cli.py pause [--project NAME] [--reason "..."]   (no --project: all)
    python scripts/board_cli.py resume [--project NAME]
    python scripts/board_cli.py paused

Overseer's reminders need no --project:
    python scripts/board_cli.py remind-overseer --at 2026-11-29T07:00:00-07:00 [--every 6h] \
        [--until TIME] --text "..."            (--at now works too)
    python scripts/board_cli.py reminders [--all]
    python scripts/board_cli.py cancel-reminder 3
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, List
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
    from simplesoftwarefactory.registry import ProjectEntry, Registry

# Regular imports
import os
import re
import sys
import argparse
from datetime import datetime, UTC
from pathlib import Path

# Local imports
from simplesoftwarefactory.state.alerts import add_alert
from simplesoftwarefactory.state.holds import PAUSE_ALL, clear_pause, is_paused, list_pauses, set_pause
from simplesoftwarefactory.state.messages import MESSAGE_RELAYED, add_message
from simplesoftwarefactory.state.reminders import cancel_reminder, get_reminder, list_reminders
from simplesoftwarefactory.state.sessions import get_live_session, save_session
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.git_sync import get_github_repo
from simplesoftwarefactory.launcher import reset_session
from simplesoftwarefactory.registry import Registry, find_entry, find_member, load_registry
from simplesoftwarefactory.dispatcher import start_manager_process, start_worker_process
from simplesoftwarefactory.posts import KIND_RELAYED
from simplesoftwarefactory.board.engines.github_projects.api import STATUSES, find_card_by_number, get_open_pull
from simplesoftwarefactory.board.engines.github_projects.api import load_board
from simplesoftwarefactory.manager import _format_digest_card, apply_actions, get_team_roles
from simplesoftwarefactory.manager import ROLE_MANAGER, ROLE_VARIABLE, validate_action
from simplesoftwarefactory.overseer import NO_ASK_VARIABLE, TOP_AGENT_VARIABLE
from simplesoftwarefactory.overseer import ask_manager, format_reminder
from simplesoftwarefactory.overseer import set_reminder
from simplesoftwarefactory.dispatcher import fetch_commit_author
from simplesoftwarefactory.repo_access import PERMISSION_WRITE, find_bad_repos, get_bot_permission
from simplesoftwarefactory.repo_access import parse_repos, request_access


# ------------------------------------
# --- Constants
# ------------------------------------

# Commands about the overseer's reminders, which need no project
REMINDER_COMMANDS = ("remind-overseer", "reminders", "cancel-reminder")


# ------------------------------------
# --- Helpers
# ------------------------------------

# Read a position argument: a card number or "top"
def _position(value: str) -> int | str:
    """Return "top" or the card number."""
    return "top" if value == "top" else int(value.lstrip("#"))


# Build the board command from parsed arguments
def build_action(arguments: argparse.Namespace) -> Dict[str, Any]:
    """Return the board command dict for manager.apply_actions."""

    # Read the body from a file or the argument
    body = getattr(arguments, "body", None)
    if getattr(arguments, "body_file", None) is not None:
        body = Path(arguments.body_file).read_text()

    # Build per command
    command = arguments.command
    action: Dict[str, Any] = {}
    if command == "add":
        action = {"do": "add_card", "title": arguments.title, "body": body or "",
                  "done_when": arguments.done_when, "status": arguments.status}
        if arguments.blocked_by:
            action["blocked_by"] = arguments.blocked_by
        if arguments.auto_merge:
            action["auto_merge"] = True
        if arguments.owner_review:
            action["owner_review"] = True
        if arguments.worker is not None:
            action["worker"] = arguments.worker
        for name in ("start", "repeat", "repeat_until", "due"):
            if getattr(arguments, name) is not None:
                action[name] = getattr(arguments, name)
        if arguments.repos is not None:
            action["repos"] = parse_repos(text=" ".join(arguments.repos))
    if command == "edit":
        action = {"do": "edit_card", "card": arguments.card}
        for name, value in (("title", arguments.title), ("body", body),
                            ("done_when", arguments.done_when), ("worker", arguments.worker),
                            ("start", arguments.start), ("repeat", arguments.repeat),
                            ("due", arguments.due),
                            ("repeat_until", arguments.repeat_until)):
            if value is not None:
                action[name] = value
        if arguments.repos is not None:
            action["repos"] = parse_repos(text=" ".join(arguments.repos))
    if command == "move":
        action = {"do": "move_card", "card": arguments.card, "status": arguments.status}
    if command in ("link", "unlink"):
        action = {"do": command, "card": arguments.card, "blocked_by": arguments.blocked_by}
    if command == "auto-merge":
        action = {"do": "set_auto_merge", "card": arguments.card, "on": arguments.on == "on"}
    if command == "owner-review":
        action = {"do": "set_owner_review", "card": arguments.card, "on": arguments.on == "on"}
    if command == "close":
        action = {"do": "close_card", "card": arguments.card, "reason": arguments.reason}
    if command == "tell-worker":
        action = {"do": "tell_worker", "card": arguments.card, "text": arguments.text}
    if command == "dispatch":
        action = {"do": "dispatch"}
    if getattr(arguments, "after", None) is not None:
        action["after"] = _position(arguments.after)

    # Return output
    return action


# Carry out a reminder command
def run_reminder_command(arguments: argparse.Namespace, registry: Registry, *,
                         db_path: Path | None = None, now: datetime | None = None) -> str:
    """
    Set, list or cancel the overseer's reminders. Writes to the state store.

    Returns
    -------
    str
        What to print.

    Raises
    ------
    SystemExit
        If the command is refused or a value can't be read.
    """
    if registry.overseer is None:
        raise SystemExit("The platform has no overseer to remind.")
    timezone = registry.dispatcher.timezone
    connection = open_state() if db_path is None else open_state(db_path=db_path)
    try:
        if arguments.command == "remind-overseer":
            try:
                number = set_reminder(connection=connection, text=arguments.text,
                                      at_text=arguments.at, every_text=arguments.every,
                                      until_text=arguments.until, now=now or datetime.now(UTC),
                                      timezone=timezone, role=os.environ.get(ROLE_VARIABLE),
                                      agent=os.environ.get(TOP_AGENT_VARIABLE))
            except ValueError as error:
                raise SystemExit(str(error)) from error
            reminder = get_reminder(connection=connection, reminder_id=number)
            assert reminder is not None
            return f"Set {format_reminder(reminder=reminder, timezone=timezone)}"
        if arguments.command == "reminders":
            reminders = list_reminders(connection=connection, include_done=arguments.all)
            if len(reminders) == 0:
                return "No reminders."
            return "\n".join(format_reminder(reminder=reminder, timezone=timezone)
                             for reminder in reminders)
        if os.environ.get(ROLE_VARIABLE) == ROLE_MANAGER:
            raise SystemExit("Reminders are the overseer's.")
        if not cancel_reminder(connection=connection, reminder_id=arguments.reminder):
            raise SystemExit(f"Reminder #{arguments.reminder} isn't set (or already ended).")
        return f"Cancelled reminder #{arguments.reminder}."
    finally:
        connection.close()


# Retire one worker's live session in a project
def reset_worker_session(
    connection: sqlite3.Connection,
    entry: ProjectEntry,
    worker: str,
    reason: str,
) -> str:
    """
    Retire a worker's live session in the project (a shared worker's session there only), so
    its next run starts fresh. Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    entry : ProjectEntry
        The project's registry entry.
    worker : str
        The worker's name (any case): one of the project's own workers or a shared worker.
    reason : str
        Why, for the record.

    Returns
    -------
    str
        What was retired, or that there was no live session.

    Raises
    ------
    ValueError
        If the name is not one of the project's workers.
    """

    # Find the worker (never the manager: its session is not a worker's)
    workers = [*entry.workers, *entry.shared]
    member = find_member(entry=entry, name=worker)
    if member is None or member not in workers:
        names = ", ".join(member.name for member in workers)
        raise ValueError(f"{worker!r} is not one of {entry.project.name}'s workers ({names}).")

    # Retire its session
    session = reset_session(connection=connection, project=entry.project, member=member,
                            reason=reason)
    if session is None:
        return f"{member.name} has no live session in {entry.project.name}; nothing to reset."
    return (f"Retired {member.name}'s session {session.session_ref} in {entry.project.name} "
            f"(started {session.created_at}): {reason}. Its next run starts fresh.")


# Check the bot's access to a card's other repos, right after it is planned
def check_repo_access(
    settings: Settings,
    connection: sqlite3.Connection,
    registry: Registry,
    project_name: str,
    card_number: int | None,
    card_title: str,
    repos: List[str],
    bot_login: str,
    now: datetime,
    *,
    permission_of: Callable[..., str] = get_bot_permission,
    start_overseer: Callable[[str], None] | None = None,
) -> List[str]:
    """
    Check the bot has Write on each of a card's other repos, and for any it lacks, get it fixed
    (repo_access.request_access: the overseer for the owner's repos, else a ping). The card is kept
    either way: it is planned, so access can be granted before it is due. Writes to the state
    store.

    Returns
    -------
    List[str]
        One line per repo, such as "Access: ada-lovelace/site write", plus what was done.
    """
    lines = []
    for repo in repos:
        permission = permission_of(settings=settings, repo=repo)
        lines.append(f"Access: {repo} {permission}")
        if permission != PERMISSION_WRITE:
            done = request_access(connection=connection, registry=registry, settings=settings,
                                  project_name=project_name, card_number=card_number,
                                  card_title=card_title, repo=repo, permission=permission,
                                  now=now, bot_login=bot_login, start_overseer=start_overseer)
            lines.append(f"  {done}")
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for the board commands."""

    # Create parser
    parser = argparse.ArgumentParser(description="Read and change one project's cards.")
    parser.add_argument("--project", help="Project name from projects.toml (every command "
                                          "but the reminders needs it).")
    commands = parser.add_subparsers(dest="command", required=True)

    # Reading
    commands.add_parser("list", help="Every card, in board order.")
    parser_show = commands.add_parser("show", help="One card in full.")
    parser_show.add_argument("card", type=int)

    # Cards
    parser_add = commands.add_parser("add", help="Add a card (an issue in the project's repo).")
    parser_add.add_argument("--title", required=True)
    parser_add.add_argument("--body")
    parser_add.add_argument("--body-file")
    parser_add.add_argument("--done-when", required=True)
    parser_add.add_argument("--status", default="To Do", choices=list(STATUSES))
    parser_add.add_argument("--blocked-by", type=int, nargs="*")
    parser_add.add_argument("--after", help="A card number, or top.")
    parser_add.add_argument("--auto-merge", action="store_true")
    parser_add.add_argument("--owner-review", action="store_true",
                            help="The owner reviews it before it merges (a major change).")
    parser_add.add_argument("--worker", help="The team member who works it.")
    parser_add.add_argument("--start", help="When it may be worked (ISO 8601).")
    parser_add.add_argument("--repeat", help="How often it comes back: 1h, 1d, 1w, ...")
    parser_add.add_argument("--repeat-until", help="The last time a copy may start.")
    parser_add.add_argument("--repos", nargs="*", help="Other repos it changes (owner/name).")
    parser_add.add_argument("--due", help="Its deadline (ISO 8601): due-soon cards go first.")
    parser_edit = commands.add_parser("edit", help="Change a card's title, body or done-when.")
    parser_edit.add_argument("card", type=int)
    parser_edit.add_argument("--title")
    parser_edit.add_argument("--body")
    parser_edit.add_argument("--body-file")
    parser_edit.add_argument("--done-when")
    parser_edit.add_argument("--worker", help="The team member who works it.")
    parser_edit.add_argument("--start", help='When it may be worked ("" clears it).')
    parser_edit.add_argument("--repeat", help='How often it comes back ("" stops it).')
    parser_edit.add_argument("--repeat-until", help="The last time a copy may start.")
    parser_edit.add_argument("--repos", nargs="*",
                             help='Other repos it changes (owner/name; "" clears them).')
    parser_edit.add_argument("--due", help='Its deadline (ISO 8601; "" clears it).')
    parser_move = commands.add_parser("move", help="Change a card's status or place.")
    parser_move.add_argument("card", type=int)
    parser_move.add_argument("--status", required=True, choices=list(STATUSES))
    parser_move.add_argument("--after", help="A card number, or top.")
    for name in ("link", "unlink"):
        parser_link = commands.add_parser(name, help=f"{name.title()} 'blocked by'.")
        parser_link.add_argument("card", type=int)
        parser_link.add_argument("--blocked-by", type=int, required=True)
    parser_auto = commands.add_parser("auto-merge",
                                      help="Merge without the owner's review, or not.")
    parser_auto.add_argument("card", type=int)
    parser_auto.add_argument("on", choices=["on", "off"])
    parser_owner = commands.add_parser("owner-review",
                                       help="The owner reviews it before it merges, or not.")
    parser_owner.add_argument("card", type=int)
    parser_owner.add_argument("on", choices=["on", "off"])
    parser_close = commands.add_parser("close", help="Close a card as not planned.")
    parser_close.add_argument("card", type=int)
    parser_close.add_argument("--reason", required=True)

    # The worker
    parser_tell = commands.add_parser("tell-worker", help="Pass a message to the worker.")
    parser_tell.add_argument("card", type=int)
    parser_tell.add_argument("--text", required=True)
    commands.add_parser("dispatch", help="Wake the workers now.")
    parser_reset = commands.add_parser("reset-session",
                                       help="Retire a worker's broken session; its next run "
                                            "starts fresh.")
    parser_reset.add_argument("--worker", required=True, help="The worker's name.")
    parser_reset.add_argument("--reason", default="reset by hand", help="Why, for the record.")

    # The manager, from the overseer
    parser_relay = commands.add_parser("tell-manager",
                                       help="Relay an instruction to the project's manager.")
    parser_relay.add_argument("--text", required=True)
    parser_ask = commands.add_parser("ask-manager",
                                     help="Ask the project's manager a question; the answer "
                                          "comes back to the overseer.")
    parser_ask.add_argument("--text", required=True, help="The question, in plain words.")

    # Overseer's reminders (no project)
    parser_remind = commands.add_parser("remind-overseer",
                                        help="Remind the overseer at a time, once or repeating.")
    parser_remind.add_argument("--at", required=True,
                               help="When it is first due: ISO 8601 with an offset, or now.")
    parser_remind.add_argument("--every", help="How often it repeats: 15m, 6h, 1d, 1w, ...")
    parser_remind.add_argument("--until", help="The last time a repeating one may fire.")
    parser_remind.add_argument("--text", required=True, help="What she is reminded of.")
    parser_reminders = commands.add_parser("reminders", help="The overseer's reminders.")
    parser_reminders.add_argument("--all", action="store_true",
                                  help="Include done and cancelled ones.")
    parser_cancel = commands.add_parser("cancel-reminder", help="Cancel one of her reminders.")
    parser_cancel.add_argument("reminder", type=int)

    # Pausing card work (the overseer or the owner)
    parser_pause = commands.add_parser("pause", help="Pause card work: every project, or "
                                                     "--project's.")
    parser_pause.add_argument("--reason", help="Why, for the record.")
    commands.add_parser("resume", help="Resume card work: every project, or --project's.")
    commands.add_parser("paused", help="What is paused.")

    # Return output
    return parser


# Pause, resume, or list pauses
def run_pause_command(connection: sqlite3.Connection, registry: Registry, command: str,
                      project_name: str | None, reason: str | None = None) -> str:
    """
    Carry out pause, resume or paused, for one project or (with no project) every project.
    Writes to the state store. Return what happened, for the terminal.
    """

    # What is paused
    if command == "paused":
        rows = list_pauses(connection=connection)
        if len(rows) == 0:
            return "Nothing is paused."
        return "\n".join(
            f"{'Every project' if row['scope'] == PAUSE_ALL else row['scope']}: paused "
            f"since {row['since']}" + (f" ({row['reason']})" if row["reason"] else "")
            for row in rows)

    # Pause or resume one project, or all of them
    scope = PAUSE_ALL
    if project_name is not None:
        scope = find_entry(registry=registry, name=project_name).project.name
    target = "every project" if scope == PAUSE_ALL else scope
    if command == "pause":
        if set_pause(connection=connection, scope=scope, reason=reason):
            return f"Card work paused for {target}."
        return f"Card work was already paused for {target}."
    if clear_pause(connection=connection, scope=scope):
        still = [row["scope"] for row in list_pauses(connection=connection)]
        note = ""
        if PAUSE_ALL in still:
            note = " Every project is still paused, though (resume with no --project)."
        elif project_name is None and len(still) > 0:
            note = f" Still paused on their own: {', '.join(still)}."
        return f"Card work resumed for {target}.{note}"
    return f"Card work wasn't paused for {target}."


# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Parse arguments
    parser = build_parser()
    arguments = parser.parse_args()
    registry = load_registry()

    # The overseer's reminders: the state store only, no project
    if arguments.command in REMINDER_COMMANDS:
        print(run_reminder_command(arguments=arguments, registry=registry))
        return

    # Pausing card work: the state store only; the overseer's and the owner's, not a manager's
    if arguments.command in ("pause", "resume", "paused"):
        if arguments.command != "paused" and os.environ.get(ROLE_VARIABLE) == ROLE_MANAGER:
            raise SystemExit(f"Managers can't {arguments.command} card work; ask the overseer.")
        connection = open_state()
        try:
            print(run_pause_command(connection=connection, registry=registry,
                                    command=arguments.command, project_name=arguments.project,
                                    reason=getattr(arguments, "reason", None)))
        except ValueError as error:
            raise SystemExit(str(error)) from error
        finally:
            connection.close()
        return

    # Find the project
    if arguments.project is None:
        parser.error(f"{arguments.command} needs --project")
    settings = load_settings()
    entry = find_entry(registry=registry, name=arguments.project)
    project = entry.project

    # Resetting a worker's session needs only the state store
    if arguments.command == "reset-session":
        connection = open_state()
        try:
            print(reset_worker_session(connection=connection, entry=entry,
                                       worker=arguments.worker, reason=arguments.reason))
        except ValueError as error:
            raise SystemExit(str(error)) from error
        finally:
            connection.close()
        return

    # Everything else works on the project's GitHub repo
    repo = get_github_repo(folder=project.folder)
    if repo is None:
        raise SystemExit(f"{project.name}'s folder has no GitHub repo.")

    # Reading commands
    if arguments.command in ("list", "show"):
        board = load_board(settings=settings, board_number=project.board_number, repo=repo)
        if arguments.command == "show":
            card = find_card_by_number(board=board, number=arguments.card)
            print(_format_digest_card(card=card, with_body=True,
                                      default_worker=entry.workers[0].name))
            return
        for card in board.cards:
            issue = card.issue
            if issue is None:
                continue
            extras = ""
            if len(issue.open_blockers) > 0:
                extras += " blocked by " + ", ".join(f"#{n}" for n in issue.open_blockers)
            pull = get_open_pull(card=card)
            if pull is not None:
                extras += f" (PR #{pull.number})"
            worker = card.worker or "-"
            if card.start is not None:
                extras += f" starts {card.start}"
            if card.due is not None:
                extras += f" due {card.due}"
            if card.repeat is not None:
                extras += f" every {card.repeat}"
            print(f"#{issue.number:<4} {card.status or '-':<12} {worker:<12} {card.title}{extras}")
        return

    # Relaying to the manager: say so in its channel, queue it, and wake it
    role = os.environ.get(ROLE_VARIABLE)
    if arguments.command in ("tell-manager", "ask-manager") and role == ROLE_MANAGER:
        raise SystemExit(f"Managers can't use {arguments.command}; it is the overseer's.")
    if arguments.command == "tell-manager":
        sender = os.environ.get(TOP_AGENT_VARIABLE) or (
            registry.overseer.name if registry.overseer is not None else "the overseer")
        connection = open_state()
        add_alert(connection=connection, project=project.name, kind=KIND_RELAYED,
                        speaker=sender, text=f"For {entry.manager.name}: {arguments.text}")
        add_message(connection=connection, project=project.name,
                          text=f"From {sender}, relaying for {registry.owner}: {arguments.text}",
                          kind=MESSAGE_RELAYED)
        connection.close()
        start_manager_process(project_name=project.name)
        print(f"Relayed to {entry.manager.name} and woke it.")
        return

    # Asking the manager: store the question, say so in its channel, and wake it
    if arguments.command == "ask-manager":
        connection = open_state()
        try:
            question_id = ask_manager(connection=connection, registry=registry, entry=entry,
                                      text=arguments.text, now=datetime.now(UTC), role=role,
                                      no_ask=os.environ.get(NO_ASK_VARIABLE) == "1",
                                      asker=os.environ.get(TOP_AGENT_VARIABLE))
        except ValueError as error:
            raise SystemExit(str(error)) from error
        finally:
            connection.close()
        start_manager_process(project_name=project.name)
        print(f"Asked {entry.manager.name} (question #{question_id}) and woke it. The answer "
              f"comes back to you as a message.")
        return

    # Changing commands (entries in --repos that aren't owner/name are skipped and said)
    action = build_action(arguments=arguments)
    for bad in find_bad_repos(text=" ".join(getattr(arguments, "repos", None) or [])):
        print(f"Skipped {bad!r} in --repos: not owner/name")
    if "repos" in action:
        action["repos"] = parse_repos(text=" ".join(action["repos"]), own_repo=repo)
    try:
        validate_action(action=action)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    connection = open_state()
    lines, wake = apply_actions(settings=settings, connection=connection,
                                project_name=project.name, board_number=project.board_number,
                                repo=repo, actions=[action], roles=get_team_roles(entry=entry))

    # A card naming other repos: check the bot's access there now, while it is planned
    if len(action.get("repos", [])) > 0 and not any(line.startswith("Could not")
                                                    for line in lines):
        number = arguments.card if arguments.command == "edit" else None
        added = re.match(r"Added #(\d+)", lines[0]) if lines else None
        if added is not None:
            number = int(added.group(1))
        title = arguments.title or (f"#{number}" if number is not None else "the card")
        lines += check_repo_access(settings=settings, connection=connection, registry=registry,
                                   project_name=project.name, card_number=number,
                                   card_title=title, repos=action["repos"],
                                   bot_login=fetch_commit_author(settings=settings).name,
                                   now=datetime.now(UTC))
    connection.close()
    for line in lines:
        print(line)
    if wake:
        names = ", ".join(member.name for member in [*entry.workers, *entry.shared])
        if entry.active:
            start_worker_process(project_name=project.name)
            print(f"Woke {names}.")
        else:
            print(f"{project.name} is paused, so {names} were not woken.")
    if any(line.startswith("Could not") for line in lines):
        sys.exit(1)

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the parser; the commands need GitHub and the state."""

    # Pausing: every project or one, lifted one at a time, in the state store
    import tempfile
    import tomllib
    from pathlib import Path
    from simplesoftwarefactory.registry import parse_registry
    registry_test = parse_registry(document=tomllib.loads("""
        owner = "Ada"
        [github]
        board_owner = "ada-lovelace"
        board = 7
        [dispatcher]
        timezone = "America/Hermosillo"
        start_hour = 7
        end_hour = 21
        run_time_limit_minutes = 180
        stall_hours = 6
        max_concurrent_runs = 1
        [[projects]]
        name = "Animal Facts"
        folder = "~/Code/AnimalFacts"
        active = true
        daily_cap = 1
    """))
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def pause_command(command: str, project: str | None = None) -> str:
            return run_pause_command(connection=connection, registry=registry_test,
                                     command=command, project_name=project, reason="pruning")
        assert pause_command("paused") == "Nothing is paused."
        assert pause_command("pause") == "Card work paused for every project."
        assert pause_command("pause", "Animal Facts") == "Card work paused for Animal Facts."
        assert is_paused(connection=connection, project="Animal Facts")
        assert "Every project: paused since" in pause_command("paused")
        assert pause_command("resume", "Animal Facts").endswith("still paused, though "
                                                               "(resume with no --project).")
        assert pause_command("resume") == "Card work resumed for every project."
        assert not is_paused(connection=connection, project="Animal Facts")
        assert pause_command("resume") == "Card work wasn't paused for every project."
        try:
            pause_command("pause", "Nowhere")
            raise AssertionError("Expected an unknown project to raise")
        except ValueError:
            pass
        connection.close()

    # ask-manager sits next to tell-manager and needs its question
    parser = build_parser()
    arguments = parser.parse_args(["--project", "Animal Facts", "ask-manager", "--text", "Ready?"])
    assert (arguments.command, arguments.text) == ("ask-manager", "Ready?")
    arguments = parser.parse_args(["--project", "Animal Facts", "tell-manager", "--text", "Go."])
    assert (arguments.command, arguments.text) == ("tell-manager", "Go.")

    # A deadline goes into add and edit
    arguments = parser.parse_args(["--project", "P", "add", "--title", "T", "--done-when", "D",
                                   "--due", "2026-12-03T17:00:00-07:00"])
    assert build_action(arguments=arguments)["due"] == "2026-12-03T17:00:00-07:00"
    arguments = parser.parse_args(["--project", "P", "edit", "12", "--due", ""])
    assert build_action(arguments=arguments) == {"do": "edit_card", "card": 12, "due": ""}
    arguments = parser.parse_args(["--project", "Animal Facts", "tell-manager", "--text", "Go."])
    assert (arguments.command, arguments.text) == ("tell-manager", "Go.")
    try:
        parser.parse_args(["--project", "Animal Facts", "ask-manager"])
        raise AssertionError("Expected ask-manager without --text to be refused")
    except SystemExit:
        pass

    # --repos on add and edit, and "" clears them
    arguments = parser.parse_args(["--project", "Chess", "add", "--title", "Site PR",
                                   "--done-when", "x", "--repos", "a/b", "c/d"])
    assert build_action(arguments=arguments)["repos"] == ["a/b", "c/d"]
    arguments = parser.parse_args(["--project", "Chess", "edit", "16", "--repos", ""])
    assert build_action(arguments=arguments)["repos"] == []
    arguments = parser.parse_args(["--project", "Chess", "edit", "16", "--title", "T"])
    assert "repos" not in build_action(arguments=arguments)

    # The access check: write is fine; anything less is sent to be fixed, and the card is kept
    import tempfile
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
    from simplesoftwarefactory.projects import Member as MemberCheck
    from simplesoftwarefactory.registry import DispatcherSettings, Registry
    settings_check = Settings(github_token="t", board_owner="ada-lovelace")
    registry_check = Registry(
        dispatcher=DispatcherSettings(timezone="UTC", start_hour=7, end_hour=21,
                                      run_time_limit_minutes=180, stall_hours=6,
                                      max_concurrent_runs=1),
        entries=[], overseer=MemberCheck(name="Overseer", agent="claude_code"), owner="Ada")
    permissions = {"ada-lovelace/site": "read", "grace/tools": "write", "other/repo": "none"}
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        woken: List[str] = []
        lines = check_repo_access(
            settings=settings_check, connection=connection, registry=registry_check,
            project_name="Chess", card_number=16, card_title="Site PR",
            repos=list(permissions), bot_login="bot", now=datetime.now(UTC),
            permission_of=lambda settings, repo: permissions[repo],
            start_overseer=lambda name: woken.append(name))
        assert lines == ["Access: ada-lovelace/site read",
                         "  asked Overseer to grant Write on ada-lovelace/site",
                         "Access: grace/tools write",
                         "Access: other/repo none",
                         "  pinged Ada: the bot needs Write on other/repo"], lines
        assert woken == ["Overseer"]
        connection.close()

    # reset-session needs a worker, and has a default reason
    arguments = parser.parse_args(["--project", "Recipe Box", "reset-session",
                                   "--worker", "Tinker"])
    assert (arguments.command, arguments.worker, arguments.reason) == (
        "reset-session", "Tinker", "reset by hand")

    # It retires the worker's live session (a shared worker's in this project only)
    import tempfile
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.registry import ProjectEntry
    from simplesoftwarefactory.launcher import get_session_key
    tinker = Member(name="Tinker", agent="qwen_code")
    soup = Member(name="SoupCoder", agent="claude_code")
    manager = Member(name="Keeper", agent="claude_code")
    with tempfile.TemporaryDirectory() as folder:
        entry = ProjectEntry(project=Project(name="Recipe Box", folder=Path(folder),
                                             board_number=7, owner="Ada"),
                             active=True, daily_cap=10, manager=manager, workers=[tinker],
                             shared=[soup])
        connection = open_state(db_path=Path(folder) / "state.db")
        for project_name, member in (("Recipe Box", tinker), ("Recipe Box", soup),
                                     ("Animal Facts", soup), ("Recipe Box", manager)):
            save_session(connection=connection, project=project_name,
                               agent=get_session_key(member=member),
                               session_ref=f"s-{member.name}")
        line = reset_worker_session(connection=connection, entry=entry, worker="tinker",
                                    reason="looping")
        assert "Retired Tinker's session s-Tinker" in line and "looping" in line, line
        assert get_live_session(connection=connection, project="Recipe Box",
                                      agent=get_session_key(member=tinker)) is None
        assert "no live session" in reset_worker_session(connection=connection, entry=entry,
                                                         worker="Tinker", reason="again")
        reset_worker_session(connection=connection, entry=entry, worker="SoupCoder", reason="x")
        assert get_live_session(connection=connection, project="Animal Facts",
                                      agent=get_session_key(member=soup)) is not None
        for name in ("Keeper", "Nobody"):
            try:
                reset_worker_session(connection=connection, entry=entry, worker=name, reason="x")
                raise AssertionError(f"Expected {name} to be refused")
            except ValueError as error:
                assert "not one of Recipe Box's workers" in str(error)
        assert get_live_session(connection=connection, project="Recipe Box",
                                      agent=get_session_key(member=manager)) is not None
        connection.close()

    # Reminders need no project: set, list and cancel them in a temporary state store
    import tempfile
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member
    from simplesoftwarefactory.registry import DispatcherSettings
    dispatcher = DispatcherSettings(timezone="America/Hermosillo", start_hour=7, end_hour=21,
                                    run_time_limit_minutes=180, stall_hours=6,
                                    max_concurrent_runs=1)
    registry = Registry(dispatcher=dispatcher, entries=[],
                        overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE))
    now = datetime(2026, 11, 28, 20, 0, tzinfo=UTC)
    role_saved = os.environ.pop(ROLE_VARIABLE, None)
    with tempfile.TemporaryDirectory() as folder:
        db_path = Path(folder) / "state.db"
        def run(*words: str) -> str:
            return run_reminder_command(arguments=parser.parse_args(list(words)),
                                        registry=registry, db_path=db_path, now=now)
        assert run("reminders") == "No reminders."
        output = run("remind-overseer", "--at", "2026-11-28T19:00:00-07:00", "--every", "6h",
                     "--text", "Check Recipe Box")
        assert output == ("Set #1 · next 2026-11-28T19:00:00-07:00 · every 6h · "
                          "Check Recipe Box")
        assert run("reminders").startswith("#1 · next")
        assert run("cancel-reminder", "1") == "Cancelled reminder #1."
        assert run("reminders") == "No reminders."
        assert run("reminders", "--all") == "#1 · cancelled · every 6h · Check Recipe Box"
        for words in (("cancel-reminder", "1"),
                      ("remind-overseer", "--at", "soon", "--text", "x")):
            try:
                run(*words)
                raise AssertionError(f"Expected {words!r} to be refused")
            except SystemExit:
                pass
        os.environ[ROLE_VARIABLE] = ROLE_MANAGER
        try:
            run("remind-overseer", "--at", "now", "--text", "x")
            raise AssertionError("Expected a manager's reminder to be refused")
        except SystemExit:
            pass
        finally:
            os.environ.pop(ROLE_VARIABLE, None)
            if role_saved is not None:
                os.environ[ROLE_VARIABLE] = role_saved

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
