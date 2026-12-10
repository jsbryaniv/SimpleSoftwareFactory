# Documentation
"""
Dispatch

The dispatcher's entry point. A timer runs `cycle` every 15 minutes; each cycle starts a
background process for each worker of each active project (`work --worker`), which runs that
worker's next card. `status` shows what each worker would do next, without running anything.

Worker output goes to one log file per project under the state directory.

Usage:
    python scripts/dispatch.py cycle                  # what the timer runs
    python scripts/dispatch.py sync                   # what the sync timer runs: reviews only
    python scripts/dispatch.py cycle --any-time       # ignore working hours (manual runs)
    python scripts/dispatch.py work --project "Animal Facts"   # its workers, in the foreground
    python scripts/dispatch.py work --project "Animal Facts" --worker CodeMonkey
    python scripts/dispatch.py manage --project "Animal Facts" # messages, or its own card
    python scripts/dispatch.py oversee                # Overseer answers her waiting messages
    python scripts/dispatch.py status                 # next card, runs today, recent alerts
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import os
import sys
import argparse
from datetime import datetime, UTC

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, list_alerts
from simplesoftwarefactory.state.messages import list_pending_messages
from simplesoftwarefactory.state.runs import count_runs_since
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.board.engines.github_projects.api import load_board
from simplesoftwarefactory.git_sync import get_github_repo
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.registry import find_entry, find_member, load_registry
from simplesoftwarefactory.dispatcher import decide_work, filter_member_board, get_start_of_day
from simplesoftwarefactory.dispatcher import run_cycle, sync_reviews
from simplesoftwarefactory.dispatcher import start_manager_process, start_worker_process
from simplesoftwarefactory.dispatcher import is_working_hours, start_overseer_process
from simplesoftwarefactory.overseer import queue_late_notices, request_daily_update
from simplesoftwarefactory.overseer import request_monthly_review
from simplesoftwarefactory.overseer import fire_reminders, run_overseer
from simplesoftwarefactory.dispatcher import work_project
from simplesoftwarefactory.manager import run_manager
from simplesoftwarefactory.posts import KIND_FAILED, PLATFORM_NAME
from simplesoftwarefactory.self_update import SELF_UPDATE_VARIABLE, UPDATED_VARIABLE
from simplesoftwarefactory.self_update import update_platform
from simplesoftwarefactory.config_sync import pull_config
from simplesoftwarefactory.health import check_local_servers
from simplesoftwarefactory.accounts import list_local_accounts


# ------------------------------------
# --- Commands
# ------------------------------------

# Review pull requests and board links now (the timer's sync): no worker, no self-update
def run_sync_command() -> None:
    """Run the review pass for every active project now, printing what changed."""
    settings = load_settings()
    registry = load_registry()
    connection = open_state()
    now = datetime.now(UTC)
    lines = sync_reviews(settings=settings, connection=connection, registry=registry)
    connection.close()
    for line in lines:
        print(f"{now.isoformat(timespec='seconds')} {line}")


# Run one cycle
def run_cycle_command(*, any_time: bool) -> None:
    """Bring the platform up to date (timer only), then run one cycle."""

    # On the timer, deploy the latest main first, then restart in the new code
    if os.environ.get(SELF_UPDATE_VARIABLE) and not os.environ.get(UPDATED_VARIABLE):
        update = update_platform()
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        if update.error is not None:
            print(f"{stamp} platform update to {update.new[:7]} not deployed: {update.error}")
            connection = open_state()
            add_alert(connection=connection, project=PLATFORM_NAME, kind=KIND_FAILED,
                            text=f"The latest platform code was not deployed (still running "
                                 f"{update.old[:7]}): {update.error[:600]}")
            connection.close()
        elif update.new != update.old:
            print(f"{stamp} platform updated {update.old[:7]} -> {update.new[:7]}", flush=True)
            os.execve(sys.executable, [sys.executable, *sys.argv],
                      {**os.environ, UPDATED_VARIABLE: "1"})

    # On the timer, bring a config repo of its own up to date too
    if os.environ.get(SELF_UPDATE_VARIABLE):
        problem = pull_config()
        if problem is not None:
            stamp = datetime.now(UTC).isoformat(timespec="seconds")
            print(f"{stamp} config not updated: {problem}", flush=True)

    # Load everything
    settings = load_settings()
    registry = load_registry()
    connection = open_state()
    now = datetime.now(UTC)

    # Run cycle
    lines = run_cycle(
        settings=settings,
        connection=connection,
        registry=registry,
        now=now,
        start_worker=start_worker_process,
        start_manager=start_manager_process,
        ignore_hours=any_time,
    )

    # The local model servers: the owner hears if one stays down (this machine's own always,
    # since the owner may use it directly too). This runs paused or not.
    server = registry.model_server
    own = [registry.accounts[server.name]] if server is not None else []
    servers = list_local_accounts(accounts=[*own, *[member.get_account()
                                                    for member in registry.list_members()]])
    lines += check_local_servers(connection=connection, accounts=servers, now=now,
                                 own_server=server.name if server is not None else None)

    # The top agents (the overseer, and the secretary if there is one): the daily update each
    # working morning (to the secretary when there is one), the overseer's monthly review on the
    # first workday of each month, late notices, their due reminders
    # (any hour), and any messages left waiting for each
    if registry.overseer is not None:
        working = any_time or is_working_hours(now=now, dispatcher=registry.dispatcher)
        daily = registry.daily_agent()
        if working and request_daily_update(connection=connection, registry=registry, now=now):
            lines.append(f"{daily.name}: daily update requested")
        if working and request_monthly_review(connection=connection, registry=registry, now=now):
            lines.append(f"{registry.overseer.name}: monthly review requested")
        lines += queue_late_notices(connection=connection, registry=registry, now=now)
        lines += fire_reminders(connection=connection, registry=registry, now=now)
        for agent in registry.top_agents():
            if len(list_pending_messages(connection=connection, project=agent.name)) > 0:
                start_overseer_process(agent=agent.name)
                lines.append(f"{agent.name}: started for waiting messages")
    connection.close()

    # Print what happened
    for line in lines:
        print(f"{now.isoformat(timespec='seconds')} {line}")

    # Done
    return


# Run a project's workers in the foreground
def run_work_command(project_name: str, worker_name: str | None) -> None:
    """Run the next card of one worker (or of each worker in turn) now, printing the results."""

    # Load everything
    settings = load_settings()
    registry = load_registry()
    entry = find_entry(registry=registry, name=project_name)
    members = [*entry.workers, *entry.shared]
    if worker_name is not None:
        member = find_member(entry=entry, name=worker_name)
        if member is None or member == entry.manager:
            names = [worker.name for worker in members]
            raise SystemExit(f"{project_name} has no worker {worker_name!r}; it has {names}.")
        members = [member]
    connection = open_state()

    # Work
    for member in members:
        now = datetime.now(UTC)
        print(f"{now.isoformat(timespec='seconds')} {project_name} · {member.name}: worker "
              f"starting", flush=True)
        line = work_project(
            settings=settings,
            connection=connection,
            entry=entry,
            member=member,
            dispatcher=registry.dispatcher,
            now=now,
        )
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)
    connection.close()

    # Done
    return


# Run one project's manager in the foreground
def run_manage_command(project_name: str) -> None:
    """Answer the owner's waiting Discord messages with the project's manager, and print the
    result."""

    # Load everything
    settings = load_settings()
    registry = load_registry()
    entry = find_entry(registry=registry, name=project_name)
    connection = open_state()

    # Manage
    now = datetime.now(UTC)
    print(f"{now.isoformat(timespec='seconds')} {project_name}: manager starting", flush=True)
    line = run_manager(
        settings=settings,
        connection=connection,
        entry=entry,
        dispatcher=registry.dispatcher,
        overseer_name=registry.overseer.name if registry.overseer is not None else None,
    )
    connection.close()
    print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)

    # Done
    return


# Run a top agent (the overseer, or the secretary) in the foreground
def run_oversee_command(agent: str | None = None) -> None:
    """Answer a top agent's waiting messages now (the overseer's, or the named one's), and print
    the result."""
    settings = load_settings()
    registry = load_registry()
    member = registry.top_agent_named(agent) if agent is not None else registry.overseer
    if member is None:
        raise SystemExit(f"No top agent named {agent!r}." if agent is not None
                         else "The platform has no overseer.")
    connection = open_state()
    now = datetime.now(UTC)
    print(f"{now.isoformat(timespec='seconds')} {member.name} starting", flush=True)
    line = run_overseer(settings=settings, connection=connection, registry=registry,
                        agent=member)
    connection.close()
    print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)
    return


# Show what each project would do next
def run_status_command() -> None:
    """Print each project's next action, runs today, and recent alerts."""

    # Load everything
    settings = load_settings()
    registry = load_registry()
    connection = open_state()
    now = datetime.now(UTC)
    start_of_day = get_start_of_day(now=now, dispatcher=registry.dispatcher)

    # Each project
    print("Projects:")
    for entry in registry.entries:
        project = entry.project
        if not entry.active:
            print(f"  {project.name}: inactive")
            continue
        repo = get_github_repo(folder=project.folder)
        if repo is None:
            print(f"  {project.name}: its folder has no GitHub repo")
            continue
        board = load_board(settings=settings, board_number=project.board_number, repo=repo)
        for member in [*entry.workers, *entry.shared]:
            runs_today = count_runs_since(
                connection=connection,
                project=project.name,
                since=start_of_day,
                worker=member.name,
            )
            board_member = filter_member_board(board=board, entry=entry, member=member)
            decision = decide_work(board=board_member, runs_today=runs_today,
                                   daily_cap=entry.daily_cap)
            if decision.card is not None:
                action = f"next: {decision.card.title!r}"
            else:
                action = decision.skip_reason
            print(f"  {project.name} · {member.name} ({member.agent}): {action} "
                  f"({runs_today}/{entry.daily_cap} runs today)")

    # Recent alerts
    print("\nRecent alerts (newest first):")
    for row in list_alerts(connection=connection, limit=10):
        print(f"  {row['created_at']} [{row['kind']}] {row['project']}: {row['text']}")
    connection.close()

    # Done
    return


# ------------------------------------
# --- Main
# ------------------------------------

# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for the cycle, work and status commands."""

    # Create parser
    parser = argparse.ArgumentParser(description="Run the dispatcher.")
    commands = parser.add_subparsers(dest="command", required=True)

    # cycle
    parser_cycle = commands.add_parser("cycle", help="Start a worker for each active project.")
    parser_cycle.add_argument("--any-time", action="store_true", help="Ignore working hours.")

    # sync
    commands.add_parser("sync", help="Review pull requests and board links now (no worker).")

    # work
    parser_work = commands.add_parser("work", help="Run a project's next card(s) now.")
    parser_work.add_argument("--project", required=True, help="Project name from projects.toml.")
    parser_work.add_argument("--worker", help="One worker's name (default: each in turn).")

    # manage
    parser_manage = commands.add_parser("manage",
                                        help="Answer the owner's messages with the manager.")
    parser_manage.add_argument("--project", required=True, help="Project name from projects.toml.")

    # oversee
    parser_oversee = commands.add_parser("oversee", help="Answer the overseer's (or the "
                                         "secretary's) waiting messages now.")
    parser_oversee.add_argument("--agent", default=None,
                                help="The top agent to run: the secretary, else the overseer.")

    # status
    commands.add_parser("status", help="Show each project's next action and recent alerts.")

    # Return output
    return parser


# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Parse arguments
    arguments = build_parser().parse_args()

    # Run command
    if arguments.command == "cycle":
        run_cycle_command(any_time=arguments.any_time)
    if arguments.command == "sync":
        run_sync_command()
    if arguments.command == "work":
        run_work_command(project_name=arguments.project, worker_name=arguments.worker)
    if arguments.command == "manage":
        run_manage_command(project_name=arguments.project)
    if arguments.command == "oversee":
        run_oversee_command(agent=arguments.agent)
    if arguments.command == "status":
        run_status_command()

    # Done
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
