# Documentation
"""
Dispatch Command

The dispatcher's entry point. A scheduler runs `cycle` every 15 minutes; each cycle starts a background process
for each worker of each active project (`work --worker`), which runs that worker's next card. `status` shows what
each worker would do next, without running anything.

Each process's output goes to a log file under the state directory.

Usage:
    python -m simplesoftwarefactory.commands.dispatch cycle                  # What the scheduler runs
    python -m simplesoftwarefactory.commands.dispatch sync                   # Reviews only, no worker
    python -m simplesoftwarefactory.commands.dispatch cycle --any-time       # Ignore working hours
    python -m simplesoftwarefactory.commands.dispatch work --project "Garden Planner" [--worker Sprout]
    python -m simplesoftwarefactory.commands.dispatch manage --project "Garden Planner"
    python -m simplesoftwarefactory.commands.dispatch oversee [--agent Secretary]
    python -m simplesoftwarefactory.commands.dispatch status                 # Next card, runs today, alerts
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.registry import Registry

# Regular imports
import argparse
import os
import sys
from datetime import UTC, datetime, timedelta

# Local imports
from simplesoftwarefactory.board.core import load_boards
from simplesoftwarefactory.state.alerts import add_alert, has_alert_mentioning_since, list_alerts
from simplesoftwarefactory.state.holds import PAUSE_ALL, is_paused, list_pauses
from simplesoftwarefactory.state.runs import count_runs_since
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.dispatch.cycle import run_cycle
from simplesoftwarefactory.dispatch.decide import decide_work, filter_member_board, get_start_of_day
from simplesoftwarefactory.dispatch.processes import COMMAND_MANAGE, COMMAND_OVERSEE, COMMAND_WORK
from simplesoftwarefactory.dispatch.processes import start_manager_process, start_top_agent_process
from simplesoftwarefactory.dispatch.processes import start_worker_processes
from simplesoftwarefactory.dispatch.review import sync_reviews
from simplesoftwarefactory.dispatch.top_agents import keep_top_agents_current
from simplesoftwarefactory.dispatch.work import WorkPass, work_project
from simplesoftwarefactory.roles.manager import ManagerPass, run_manager
from simplesoftwarefactory.roles.overseer import OverseerPass, run_overseer
from simplesoftwarefactory.roles.worker import run_card
from simplesoftwarefactory.accounts import list_local_accounts
from simplesoftwarefactory.config_sync import pull_config
from simplesoftwarefactory.health import check_local_servers
from simplesoftwarefactory.datatypes.errors import RateLimitError
from simplesoftwarefactory.posts import KIND_FAILED, KIND_USAGE_LIMIT, PLATFORM_NAME
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.registry import find_entry, find_member, get_default_project, load_registry
from simplesoftwarefactory.self_update import SELF_UPDATE_VARIABLE, UPDATED_VARIABLE, update_platform
from simplesoftwarefactory.settings import get_board_source, load_settings


# ------------------------------------
# --- Constants
# ------------------------------------

# The commands that run no agent themselves
COMMAND_CYCLE  = "cycle"
COMMAND_SYNC   = "sync"
COMMAND_STATUS = "status"

# How many recent alerts the status shows
STATUS_ALERTS = 10

# How much of an update's error the owner is told
UPDATE_ERROR_CHARS = 600

# A rate limit is told to the owner once in this long, however many passes it stops; the phrase finds the last time
RATE_LIMIT_NOTICE = timedelta(hours=24)
RATE_LIMIT_PHRASE = "is refusing the platform's requests"
RATE_LIMIT_ERROR_CHARS = 300


# ------------------------------------
# --- Functions
# ------------------------------------

# Print one line of a log
def say(line: str) -> None:
    """Print a line with the time in front, at once, so a log shows when each thing happened."""
    print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}", flush=True)
    return


# Bring the platform and its config up to date before a cycle
def update_first(arguments_line: Sequence[str]) -> None:
    """
    Deploy the platform's latest code and pull its config repo, when the scheduler asks for it by setting the
    self-update variable. A cycle run by hand never updates. After a deploy the process restarts itself in the new
    code, so this does not return then. Writes to the platform's checkout, its config folder and the state store.

    --- Arguments ---
    arguments_line
        The command line to restart with.
    """

    # Only when the scheduler asks for it
    if not os.environ.get(SELF_UPDATE_VARIABLE):
        return

    # Deploy the latest code once, then restart in it
    if not os.environ.get(UPDATED_VARIABLE):
        update = update_platform()
        if update.error is not None:
            say(f"platform update to {update.new[:7]} not deployed: {update.error}")
            connection = open_state()
            add_alert(
                connection,
                PLATFORM_NAME,
                KIND_FAILED,
                (
                    f"The latest platform code was not deployed (still running {update.old[:7]}): "
                    f"{update.error[:UPDATE_ERROR_CHARS]}"
                ),
            )
            connection.close()
        elif update.new != update.old:
            say(f"platform updated {update.old[:7]} -> {update.new[:7]}")
            os.execve(sys.executable, [sys.executable, *arguments_line], {**os.environ, UPDATED_VARIABLE: "1"})

    # Bring a config repo of its own up to date too
    problem = pull_config()
    if problem is not None:
        say(f"config not updated: {problem}")
    return


# Check the local model servers the team runs on
def check_model_servers(connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> List[str]:
    """
    Check each local model server a team member runs on, and this machine's own even when nobody does, so the
    owner hears if one stays down. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its members' accounts and its own model server.
    now
        Time zone aware current time.
    --- Returns ---
        One line per change, for logs.
    """

    # This machine's own server first, then the members'
    server = registry.model_server
    accounts = [registry.accounts[server.name]] if server is not None else []
    accounts += [member.get_account() for member in registry.list_members()]
    lines = check_local_servers(
        connection=connection,
        accounts=list_local_accounts(accounts=accounts),
        now=now,
        own_server=server.name if server is not None else None,
    )

    # Return output
    return lines


# Note a pass that a rate limit stopped
def report_rate_limit(connection: sqlite3.Connection, error: RateLimitError, *, now: datetime) -> str:
    """
    Return the log line for a pass that a tool's rate limit stopped, and tell the owner, once per RATE_LIMIT_NOTICE.
    The pass is not a failure: the next one carries on. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    error
        The tool's refusal.
    now
        Time zone aware current time.
    --- Returns ---
        The line for the log.
    """

    # Tell the owner once, not at every pass
    since = now - RATE_LIMIT_NOTICE
    if not has_alert_mentioning_since(connection, PLATFORM_NAME, KIND_USAGE_LIMIT, RATE_LIMIT_PHRASE, since):
        text = (
            f"A tool {RATE_LIMIT_PHRASE}: its account has asked for more than it may for now. Passes stop early "
            f"and carry on by themselves once it answers again, so nothing is lost. If this keeps happening, the "
            f"platform asks for more than the account allows.\n> {str(error)[:RATE_LIMIT_ERROR_CHARS]}"
        )
        add_alert(connection=connection, project=PLATFORM_NAME, kind=KIND_USAGE_LIMIT, text=text)
    line = f"stopped by a rate limit, the next pass carries on: {error}"

    # Return output
    return line


# Run one cycle
def run_cycle_command(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        *,
        now: datetime,
        is_any_time: bool = False,
        start_worker: Callable[[str], Any] = start_worker_processes,
        start_manager: Callable[[str], None] = start_manager_process,
        start_top_agent: Callable[[str], Any] = start_top_agent_process,
        check_servers: Callable[..., List[str]] = check_model_servers,
    ) -> List[str]:
    """
    Run one cycle: the projects, then the local model servers, then the top-level agents. A rate limit on the
    board or the forge ends the projects' part only. Starts processes and writes to the boards, the forge and the
    state store.

    --- Arguments ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    registry
        The projects and the dispatcher's settings.
    now
        Time zone aware current time.
    is_any_time
        True to act as if inside working hours, for runs made by hand.
    start_worker
        Starts the workers of a project, by project name.
    start_manager
        Starts the manager of a project, by project name.
    start_top_agent
        Starts a top-level agent, by its name.
    check_servers
        Checks the local model servers. Replaced in tests.
    --- Returns ---
        One line per thing that happened.
    """

    # The projects, for as far as the board and the forge answer
    try:
        lines = run_cycle(
            settings,
            connection,
            registry,
            now,
            start_worker=start_worker,
            start_manager=start_manager,
            is_any_time=is_any_time,
        )
    except RateLimitError as error:
        lines = [report_rate_limit(connection, error, now=now)]

    # The model servers (paused or not), then the top-level agents
    lines += check_servers(connection, registry, now=now)
    lines += keep_top_agents_current(
        connection,
        registry,
        now,
        start_top_agent=start_top_agent,
        is_any_time=is_any_time,
    )

    # Return output
    return lines


# Run a project's workers in the foreground
def run_work_command(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        project_name: str,
        *,
        worker_name: str | None = None,
        run: Callable[..., Any] = run_card,
    ) -> List[str]:
    """
    Run the next card of one worker, or of each of a project's workers in turn. Writes to the board, the forge,
    the workers' copies of the repo and the state store.

    --- Arguments ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    registry
        The projects and the dispatcher's settings.
    project_name
        The project.
    worker_name
        One worker's name. None runs each worker in turn.
    run
        Runs one card with a worker's agent. Replaced in tests.
    --- Returns ---
        One line per worker, saying what happened.
    """

    # Find the workers to run
    entry = find_entry(registry=registry, name=project_name)
    members = [*entry.workers, *entry.shared]
    if worker_name is not None:
        member = find_member(entry=entry, name=worker_name)
        if member is None or member == entry.manager:
            names = [worker.name for worker in members]
            raise SystemExit(f"{project_name} has no worker {worker_name!r}; it has {names}.")
        members = [member]

    # Run each worker's pass
    lines = []
    for member in members:
        say(f"{project_name} · {member.name}: worker starting")
        work = WorkPass(
            settings=settings,
            connection=connection,
            entry=entry,
            member=member,
            dispatcher=registry.dispatcher,
            now=datetime.now(UTC),
            run_card=run,
            start_manager=start_manager_process,
            start_overseer=start_top_agent_process,
        )
        line = work_project(work)
        say(line)
        lines.append(line)

    # Return output
    return lines


# Run one project's manager in the foreground
def run_manage_command(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        project_name: str,
    ) -> str:
    """
    Run a project's manager once: on its waiting messages, or its own next card. Writes to the board, the forge,
    the manager's checkout and the state store.

    --- Arguments ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    registry
        The projects and the dispatcher's settings.
    project_name
        The project.
    --- Returns ---
        One line saying what happened.
    """

    # Run the manager
    say(f"{project_name}: manager starting")
    work = ManagerPass(
        settings=settings,
        connection=connection,
        entry=find_entry(registry=registry, name=project_name),
        dispatcher=registry.dispatcher,
        start_top_agent=start_top_agent_process,
        overseer_name=registry.overseer.name if registry.overseer is not None else None,
    )
    line = run_manager(work)
    say(line)

    # Return output
    return line


# Run a top-level agent in the foreground
def run_oversee_command(
        settings: Settings,
        connection: sqlite3.Connection,
        registry: Registry,
        *,
        agent_name: str | None = None,
    ) -> str:
    """
    Run a top-level agent once on its waiting messages: the overseer, or the one named. Writes to the agent's
    folder and the state store.

    --- Arguments ---
    settings
        Where the board and the forge are.
    connection
        Open state database.
    registry
        The platform's top-level agents.
    agent_name
        The agent to run. None runs the overseer.
    --- Returns ---
        One line saying what happened.
    """

    # Find the agent
    member = registry.top_agent_named(agent_name) if agent_name is not None else registry.overseer
    if member is None and agent_name is not None:
        raise SystemExit(f"No top-level agent named {agent_name!r}.")
    if member is None:
        raise SystemExit("The platform has no overseer.")

    # Run it
    say(f"{member.name} starting")
    line = run_overseer(OverseerPass(settings=settings, connection=connection, registry=registry, agent=member))
    say(line)

    # Return output
    return line


# Show what each project would do next
def build_status(settings: Settings, connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> str:
    """
    Return each worker's next action and runs today, and the recent alerts. Reads the boards and the state store.

    --- Arguments ---
    settings
        Where the board is.
    connection
        Open state database.
    registry
        The projects and the dispatcher's settings.
    now
        Time zone aware current time.
    --- Returns ---
        The status, as lines of text.
    """

    # Read the shared board once for the active projects
    repos = {entry.project.name: get_project_repo(entry.project) for entry in registry.entries if entry.active}
    boards = load_boards(
        get_board_source(settings, repo=None),
        repos=[repo for repo in repos.values() if repo is not None],
    )

    # Each project's workers
    start_of_day = get_start_of_day(now=now, dispatcher=registry.dispatcher)
    lines = ["Projects:"]
    for entry in registry.entries:
        project = entry.project
        if not entry.active:
            lines.append(f"  {project.name}: inactive")
            continue
        repo = repos[project.name]
        if repo is None:
            lines.append(f"  {project.name}: it has no repo on the forge")
            continue
        board = boards[repo]
        is_card_paused = is_paused(connection=connection, project=project.name)
        for member in [*entry.workers, *entry.shared]:
            n_runs = count_runs_since(
                connection=connection,
                project=project.name,
                since=start_of_day,
                worker=member.name,
            )
            decision = decide_work(filter_member_board(board, entry, member), n_runs, entry.daily_cap)
            action = decision.skip_reason
            if decision.card is not None:
                action = f"next: {decision.card.title!r}"
            if is_card_paused:
                action = "card work is paused, so nothing runs"
            cap = f"{n_runs}/{entry.daily_cap} runs today"
            lines.append(f"  {project.name} · {member.name} ({member.agent}): {action} ({cap})")

    # What is paused, since when and why
    lines += ["", "Paused:"]
    pauses = list_pauses(connection=connection)
    if len(pauses) == 0:
        lines.append("  nothing is paused")
    for row in pauses:
        scope_shown = "Every project" if row["scope"] == PAUSE_ALL else row["scope"]
        why = f" ({row['reason']})" if row["reason"] else ""
        lines.append(f"  {scope_shown}: paused since {row['since']}{why}")

    # Recent alerts
    lines += ["", "Recent alerts (newest first):"]
    for row in list_alerts(connection=connection, limit=STATUS_ALERTS):
        lines.append(f"  {row['created_at']} [{row['kind']}] {row['project']}: {row['text']}")
    status = "\n".join(lines)

    # Return output
    return status


# ------------------------------------
# --- Main
# ------------------------------------

# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for the dispatcher's commands."""

    # Create parser
    parser = argparse.ArgumentParser(prog="dispatch", description="Run the dispatcher.")
    commands = parser.add_subparsers(dest="command", required=True)

    # The cycle and the review sync
    parser_cycle = commands.add_parser(COMMAND_CYCLE, help="Start a worker for each active project.")
    parser_cycle.add_argument("--any-time", action="store_true", help="Ignore working hours.")
    commands.add_parser(COMMAND_SYNC, help="Review pull requests and board links now (no worker).")

    # One worker, manager or top-level agent in the foreground
    parser_work = commands.add_parser(COMMAND_WORK, help="Run a project's next card(s) now.")
    parser_work.add_argument("--project", help="The project's name (default: the one whose repo this is run in).")
    parser_work.add_argument("--worker", help="One worker's name (default: each in turn).")
    parser_manage = commands.add_parser(COMMAND_MANAGE, help="Answer the owner's messages with the manager.")
    parser_manage.add_argument("--project", help="The project's name (default: the one whose repo this is run in).")
    parser_oversee = commands.add_parser(COMMAND_OVERSEE, help="Answer a top-level agent's waiting messages now.")
    parser_oversee.add_argument("--agent", default=None, help="The agent to run: the secretary, else the overseer.")

    # The status
    commands.add_parser(COMMAND_STATUS, help="Show each project's next action and recent alerts.")

    # Return output
    return parser


# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the dispatch command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments; a scheduled cycle deploys the latest code first
    line = list(arguments_line) if arguments_line is not None else sys.argv[1:]
    arguments = build_parser().parse_args(line)
    if arguments.command == COMMAND_CYCLE:
        update_first(["-m", "simplesoftwarefactory.commands.dispatch", *line])

    # Load everything
    settings = load_settings()
    registry = load_registry()
    connection = open_state()
    now = datetime.now(UTC)

    # Run command
    if arguments.command == COMMAND_CYCLE:
        for text in run_cycle_command(settings, connection, registry, now=now, is_any_time=arguments.any_time):
            print(f"{now.isoformat(timespec='seconds')} {text}")
    if arguments.command == COMMAND_SYNC:
        try:
            lines = sync_reviews(settings, connection, registry, start_manager=start_manager_process)
        except RateLimitError as error:
            lines = [report_rate_limit(connection, error, now=now)]
        for text in lines:
            print(f"{now.isoformat(timespec='seconds')} {text}")
    project_name = ""
    if arguments.command in (COMMAND_WORK, COMMAND_MANAGE):
        try:
            project_name = get_default_project(registry, arguments.project)
        except ValueError as error:
            raise SystemExit(str(error)) from error
    if arguments.command == COMMAND_WORK:
        run_work_command(settings, connection, registry, project_name, worker_name=arguments.worker)
    if arguments.command == COMMAND_MANAGE:
        run_manage_command(settings, connection, registry, project_name)
    if arguments.command == COMMAND_OVERSEE:
        run_oversee_command(settings, connection, registry, agent_name=arguments.agent)
    if arguments.command == COMMAND_STATUS:
        print(build_status(settings, connection, registry, now=now))
    connection.close()

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs the commands on a memory board and forge, starting no process."""

    # Import test tools
    import tempfile
    from simplesoftwarefactory.state.holds import clear_pause, set_pause
    from pathlib import Path
    import pytest
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.state.messages import add_message
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource, Card, Status
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

    # The parser reads each command
    parser = build_parser()
    assert parser.parse_args(["cycle", "--any-time"]).any_time
    assert parser.parse_args(["work", "--project", "Garden Planner"]).worker is None
    assert parser.parse_args(["oversee", "--agent", "Secretary"]).agent == "Secretary"
    assert parser.parse_args(["manage"]).project is None
    with pytest.raises(SystemExit):
        parser.parse_args(["sweep"])

    # A platform with one active project, one inactive one, and an overseer
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=0,
        end_hour=24,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    def make_entry(name: str, repo: str, *, is_active: bool) -> ProjectEntry:
        entry = ProjectEntry(
            project=Project(name=name, folder=Path("/tmp/x"), board_number=7, owner="Ada", repo=repo),
            active=is_active,
            daily_cap=3,
            manager=Member(name="Gardener", agent=AGENT_CLAUDE_CODE),
            workers=[Member(name="Sprout", agent=AGENT_QWEN_CODE)],
        )
        return entry
    entries = [
        make_entry("Garden Planner", "ada/garden", is_active=True),
        make_entry("Old", "ada/old", is_active=False),
    ]
    registry = Registry(
        dispatcher=dispatcher,
        entries=entries,
        overseer=Member(name="Overseer", agent=AGENT_CLAUDE_CODE),
    )
    card = Card(card_id="I_1", title="Plant the beds", status=Status.TODO, number=1, done_when="Beds planted.")
    settings = Settings(
        board=BoardSource(engine="memory", options={OPTION_STORE: MemoryBoard(cards=[card])}),
        forge=ForgeSource(engine="memory", options={OPTION_FORGE_STORE: MemoryForge()}),
        chat=ChatSource(engine="memory"),
        checks="local",
    )
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime(2027, 2, 1, 12, 0, tzinfo=UTC)

        # The status says what each worker would do next
        status = build_status(settings, connection, registry, now=now)
        assert "  Garden Planner · Sprout (qwen_code): next: 'Plant the beds' (0/3 runs today)" in status
        assert "  Old: inactive" in status and "Recent alerts (newest first):" in status
        assert "Paused:\n  nothing is paused" in status

        # A paused project says so, with when and why, and its workers are not shown a next card
        set_pause(connection=connection, scope="Garden Planner", reason="Waiting for seeds")
        status = build_status(settings, connection, registry, now=now)
        assert "  Garden Planner: paused since " in status and "(Waiting for seeds)" in status
        assert "card work is paused, so nothing runs" in status and "next: 'Plant the beds'" not in status
        clear_pause(connection=connection, scope="Garden Planner")
        assert "next: 'Plant the beds'" in build_status(settings, connection, registry, now=now)

        # A cycle starts the project's workers, checks the model servers and wakes the overseer
        started: List[Tuple[str, str]] = []
        def check_servers(connection_checked: sqlite3.Connection, platform: Registry, *, now: datetime) -> List[str]:
            return ["servers checked"]
        add_message(connection, "Garden Planner", "Ada: more tomatoes.")
        lines = run_cycle_command(
            settings,
            connection,
            registry,
            now=now,
            start_worker=lambda name: started.append(("work", name)),
            start_manager=lambda name: started.append(("manage", name)),
            start_top_agent=lambda name: started.append(("oversee", name)),
            check_servers=check_servers,
        )
        assert ("manage", "Garden Planner") in started and ("work", "Garden Planner") in started
        assert ("oversee", "Overseer") in started and "servers checked" in lines
        assert "Overseer: daily update requested" in lines and "Overseer: monthly review requested" in lines

        # A rate limit stops the projects' part only, and the owner is told once however many passes it stops.
        # Notices are stamped with the real time, so these cycles run at it
        def refuse(name: str) -> None:
            raise RateLimitError("API rate limit exceeded")
        def cycle_limited() -> List[str]:
            add_message(connection, "Garden Planner", "Ada: and beans.")
            lines = run_cycle_command(settings, connection, registry, now=datetime.now(UTC), start_worker=refuse,
                                      start_manager=refuse, start_top_agent=lambda name: None,
                                      check_servers=check_servers)
            return lines
        expected = "stopped by a rate limit, the next pass carries on: API rate limit exceeded"
        assert cycle_limited()[:2] == [expected, "servers checked"] and cycle_limited()[0] == expected
        notices = [row["text"] for row in list_alerts(connection=connection, limit=50)
                   if row["kind"] == KIND_USAGE_LIMIT]
        assert len(notices) == 1 and RATE_LIMIT_PHRASE in notices[0] and "API rate limit exceeded" in notices[0]

        # A worker or agent the platform doesn't have is refused by name
        with pytest.raises(SystemExit, match="has no worker 'Nobody'"):
            run_work_command(settings, connection, registry, "Garden Planner", worker_name="Nobody")
        with pytest.raises(SystemExit, match="No top-level agent named 'Nobody'"):
            run_oversee_command(settings, connection, registry, agent_name="Nobody")
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
