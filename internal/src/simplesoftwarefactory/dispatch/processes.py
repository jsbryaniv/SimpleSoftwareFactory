# Documentation
"""
Dispatch Processes

Starts the platform's agents, each as its own background process that outlives the one that started it. Every
process runs the dispatch command of this package, so nothing depends on where the platform's scripts are installed,
and appends its output to a log file under the state directory: one per project, and one for the top-level agents.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry

# Regular imports
import sys

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.utils.processes import start_background
from simplesoftwarefactory.registry import find_entry, load_registry


# ------------------------------------
# --- Constants
# ------------------------------------

# Where the agents' output is logged
LOG_DIR = STATE_HOME / "simplesoftwarefactory" / "logs"

# The module that runs one dispatch command, and the commands it takes
COMMAND_MODULE  = "simplesoftwarefactory.commands.dispatch"
COMMAND_WORK    = "work"
COMMAND_MANAGE  = "manage"
COMMAND_OVERSEE = "oversee"

# The log file the top-level agents share
LOG_TOP_AGENTS = "overseer"


# ------------------------------------
# --- Functions
# ------------------------------------

# Build the command line of one dispatch command
def build_command(command: str, *arguments: str) -> List[str]:
    """Return the command line that runs one dispatch command with this Python."""
    line = [sys.executable, "-m", COMMAND_MODULE, command, *arguments]
    return line


# Locate a log file
def get_log_path(name: str, *, log_dir: Path = LOG_DIR) -> Path:
    """Return the log file for a project or agent name: lowercase, with dashes for spaces."""
    path = log_dir / f"{name.lower().replace(' ', '-')}.log"
    return path


# Start a project's workers, each as a background process
def start_worker_processes(
        project_name: str,
        *,
        load: Callable[[], Registry] = load_registry,
        log_dir: Path = LOG_DIR,
        start: Callable[..., int] = start_background,
    ) -> List[str]:
    """
    Start a worker pass for each of a project's workers, shared ones too, each in its own process. A worker with no
    card of its own ends at once.

    --- Arguments ---
    project_name
        The project.
    load
        Reads the registry, for the project's team.
    log_dir
        The folder the project's log is in.
    start
        Starts a background process. Replaced in tests.
    --- Returns ---
        The names of the workers started.
    """

    # Start one process per worker
    entry = find_entry(registry=load(), name=project_name)
    names = [member.name for member in [*entry.workers, *entry.shared]]
    for name in names:
        command = build_command(COMMAND_WORK, "--project", project_name, "--worker", name)
        start(command, log_path=get_log_path(project_name, log_dir=log_dir))

    # Return output
    return names


# Start a project's manager as a background process
def start_manager_process(
        project_name: str,
        *,
        log_dir: Path = LOG_DIR,
        start: Callable[..., int] = start_background,
    ) -> None:
    """
    Start the manager of a project in its own process.

    --- Arguments ---
    project_name
        The project.
    log_dir
        The folder the project's log is in.
    start
        Starts a background process. Replaced in tests.
    """

    # Start the process
    command = build_command(COMMAND_MANAGE, "--project", project_name)
    start(command, log_path=get_log_path(project_name, log_dir=log_dir))


# Start a top-level agent as a background process
def start_top_agent_process(
        agent_name: str | None = None,
        *,
        log_dir: Path = LOG_DIR,
        start: Callable[..., int] = start_background,
    ) -> None:
    """
    Start a top-level agent in its own process: the overseer, or the secretary by name.

    --- Arguments ---
    agent_name
        The agent's name. None means the overseer.
    log_dir
        The folder the top-level agents' log is in.
    start
        Starts a background process. Replaced in tests.
    """

    # Start the process
    arguments = ["--agent", agent_name] if agent_name is not None else []
    command = build_command(COMMAND_OVERSEE, *arguments)
    start(command, log_path=get_log_path(LOG_TOP_AGENTS, log_dir=log_dir))


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Starts nothing: the process starter is replaced."""

    # Import test tools
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry

    # Record the processes instead of starting them
    started: List[Tuple[List[str], Path]] = []
    def start(command: List[str], *, log_path: Path) -> int:
        started.append((command[1:], log_path))
        return 1

    # Build a registry with one project, two workers and a shared worker
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    entry = ProjectEntry(
        project=Project(name="Animal Facts", folder=Path("/tmp/facts"), board_number=1, owner="Ada"),
        active=True,
        daily_cap=10,
        manager=Member(name="Zookeeper", agent=AGENT_CLAUDE_CODE),
        workers=[Member(name="CodeMonkey", agent=AGENT_CLAUDE_CODE), Member(name="Owl", agent=AGENT_CLAUDE_CODE)],
        shared=[Member(name="Scribe", agent=AGENT_CLAUDE_CODE)],
    )
    registry = Registry(dispatcher=dispatcher, entries=[entry])
    log_dir = Path("/tmp/logs")

    # Each worker gets its own process, logging to the project's file
    names = start_worker_processes("Animal Facts", load=lambda: registry, log_dir=log_dir, start=start)
    assert names == ["CodeMonkey", "Owl", "Scribe"] and len(started) == 3
    command, log_path = started[0]
    assert command == ["-m", COMMAND_MODULE, "work", "--project", "Animal Facts", "--worker", "CodeMonkey"]
    assert log_path == log_dir / "animal-facts.log"

    # The manager and the top-level agents
    start_manager_process("Animal Facts", log_dir=log_dir, start=start)
    assert started[-1] == (["-m", COMMAND_MODULE, "manage", "--project", "Animal Facts"], log_dir / "animal-facts.log")
    start_top_agent_process(log_dir=log_dir, start=start)
    assert started[-1] == (["-m", COMMAND_MODULE, "oversee"], log_dir / "overseer.log")
    start_top_agent_process("Secretary", log_dir=log_dir, start=start)
    assert started[-1][0] == ["-m", COMMAND_MODULE, "oversee", "--agent", "Secretary"]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
