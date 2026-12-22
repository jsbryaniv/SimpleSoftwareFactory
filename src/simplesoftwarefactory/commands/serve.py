# Documentation
"""
Serve Command

Keeps the platform running from one terminal, on any system: it starts the board sync every 2 minutes and the
dispatcher's cycle every 15, and keeps the chat bridge running, each as its own process with its output in the logs
folder. It is what the timers and services of `simplesoftwarefactory.commands.install_services` do on Linux, for
machines without them (Windows, macOS) or for trying the platform out. Run one or the other, not both.

A job is never started while its last start is still running, so a slow cycle is skipped, not doubled. Stop it with
Ctrl+C: the chat bridge stops with it; agents already started finish their runs.

Run inside a project's repo, it keeps that project alone running, with no overseer: the jobs it starts are limited
to it (registry.ONLY_VARIABLE). Anywhere else, or with --all, it runs every project. A project is only ever worked
by one runner at a time, so this and the services, or two of these, can be up together.

Usage:
    simplesf serve                  # the project whose repo you are in, else every project
    simplesf serve --all            # every project, wherever you are
    simplesf serve --project NAME   # one project, from anywhere
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, Dict, List, Protocol, Sequence, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.settings import Settings

    # What the loop needs of a started process
    class Process(Protocol):
        """A started process that can be asked whether it ended, and told to stop."""

        def poll(self) -> int | None: ...  # noqa: D102
        def terminate(self) -> None: ...  # noqa: D102

# Regular imports
import os
import sys
import time
import argparse
import subprocess
from pathlib import Path
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.registry import ONLY_VARIABLE, find_entry_at, load_registry
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.dispatch.processes import COMMAND_MODULE, LOG_DIR, get_log_path


# ------------------------------------
# --- Constants
# ------------------------------------

# The modules the jobs run
CHAT_MODULE  = "simplesoftwarefactory.commands.chat"
PAGES_MODULE = "simplesoftwarefactory.commands.pages"

# How often each job starts, in seconds; the chat bridge's is how soon it restarts after it exits
SYNC_SECONDS  = 120.0
CYCLE_SECONDS = 900.0
CHAT_SECONDS  = 30.0

# How long the loop sleeps between looks at the clock
TICK_SECONDS = 5.0

# A chat engine whose bridge makes one pass and returns, so there is nothing to keep running
CHAT_ENGINE_MEMORY = "memory"

# The engine whose pages the platform serves itself
ENGINE_WEB = "web"


# ------------------------------------
# --- Classes
# ------------------------------------

# One thing the loop keeps starting
@dataclass(frozen=True, kw_only=True)
class Job:
    """
    A command the loop starts again and again, never while its last start is still running.

    --- Attributes ---
    name
        The job's name, which is also its log file's.
    arguments
        The Python arguments that run it, after the interpreter.
    interval_seconds
        The least time between two starts.
    """

    name             : str
    arguments        : Tuple[str, ...]
    interval_seconds : float


# ------------------------------------
# --- Functions
# ------------------------------------

# Say which projects to run
def choose_project(registry: Registry, name: str | None, *, is_all: bool, folder: Path) -> str | None:
    """
    Return the one project to keep running, or None for all of them.

    --- Arguments ---
    registry
        Every project.
    name
        The project asked for by name, or None.
    is_all
        Whether every project was asked for.
    folder
        The folder the command is run in.
    --- Returns ---
        The project named, else the one whose repo the folder is in unless all were asked for, else None.
    --- Raises ---
    SystemExit
        If the project named does not exist, or one is named along with all.
    """

    # The one named must exist
    if name is not None and is_all:
        raise SystemExit("Give --project or --all, not both.")
    if name is not None and all(entry.project.name != name for entry in registry.entries):
        known = [entry.project.name for entry in registry.entries]
        raise SystemExit(f"No project named {name!r}. Projects: {known}")

    # Otherwise the one here, unless all were asked for
    only = name
    if only is None and not is_all:
        entry = find_entry_at(registry, folder)
        only = entry.project.name if entry is not None else None

    # Return output
    return only


# Say what to keep running
def list_jobs(settings: Settings) -> List[Job]:
    """
    Return the jobs that keep a platform with these settings running.

    --- Arguments ---
    settings
        The platform's settings.
    --- Returns ---
        The board sync, the cycle, the chat bridge when the chat has one to keep running, and the platform's own
        pages when the web chat is not there to serve them.
    """

    # The dispatcher's two timers
    jobs = [
        Job(name="sync", arguments=("-m", COMMAND_MODULE, "sync"), interval_seconds=SYNC_SECONDS),
        Job(name="cycle", arguments=("-m", COMMAND_MODULE, "cycle"), interval_seconds=CYCLE_SECONDS),
    ]

    # The chat bridge, restarted when it exits
    if settings.chat.engine != CHAT_ENGINE_MEMORY:
        jobs.append(Job(name="chat", arguments=("-m", CHAT_MODULE), interval_seconds=CHAT_SECONDS))

    # The platform's own pages (the reviews, and the web board), when the web chat is not there to serve them
    if settings.chat.engine != ENGINE_WEB:
        jobs.append(Job(name="pages", arguments=("-m", PAGES_MODULE), interval_seconds=CHAT_SECONDS))

    # Return output
    return jobs


# Start a job's process
def start_job(job: Job, *, log_dir: Path = LOG_DIR) -> Process:
    """
    Start a job with this Python, its output appended to its log file.

    --- Arguments ---
    job
        The job.
    log_dir
        The folder its log file is in, made if it is not there.
    --- Returns ---
        The started process.
    """

    # Start it with its output going to the log
    log_path = get_log_path(f"serve-{job.name}", log_dir=log_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a") as log_file:
        process = subprocess.Popen(
            [sys.executable, *job.arguments],
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

    # Return output
    return process


# Start whatever is due
def run_tick(
        jobs: Sequence[Job],
        running: Dict[str, Process],
        next_start: Dict[str, float],
        *,
        now: float,
        start: Callable[[Job], Process] = start_job,
    ) -> List[str]:
    """
    Start each job that is due and not still running, and note when it is next due.

    --- Arguments ---
    jobs
        The jobs to keep starting.
    running
        The last process started for each job, by its name. Updated in place.
    next_start
        The time each job is next due, by its name. Updated in place; a job not in it is due now.
    now
        The time, in seconds on the same clock as `next_start`.
    start
        Starts a job's process. Replaced in tests.
    --- Returns ---
        The names of the jobs started.
    """

    # Start the due jobs
    started = []
    for job in jobs:
        process = running.get(job.name)
        is_running = process is not None and process.poll() is None
        if is_running or now < next_start.get(job.name, now):
            continue
        running[job.name] = start(job)
        next_start[job.name] = now + job.interval_seconds
        started.append(job.name)

    # Return output
    return started


# Keep the platform running
def serve(
        jobs: Sequence[Job],
        *,
        n_ticks: int | None = None,
        start: Callable[[Job], Process] = start_job,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        say: Callable[[str], None] = print,
    ) -> None:
    """
    Start the jobs when they are due until interrupted, then stop the ones still running.

    --- Arguments ---
    jobs
        The jobs to keep starting.
    n_ticks
        How many looks at the clock to take. None goes on until interrupted.
    start
        Starts a job's process. Replaced in tests.
    clock
        Reads the time in seconds. Replaced in tests.
    sleep
        Waits between looks at the clock. Replaced in tests.
    say
        Reports what was started. Replaced in tests.
    """

    # Loop until told to stop
    running: Dict[str, Process] = {}
    next_start: Dict[str, float] = {}
    n_done = 0
    try:
        while n_ticks is None or n_done < n_ticks:
            for name in run_tick(jobs, running, next_start, now=clock(), start=start):
                say(f"{time.strftime('%H:%M:%S')} started {name}")
            n_done += 1
            sleep(TICK_SECONDS)
    except KeyboardInterrupt:
        say("Stopping.")

    # Stop what is still running
    for process in running.values():
        if process.poll() is None:
            process.terminate()


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the serve command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="serve", description="Keep the platform running from this terminal.")
    parser.add_argument("--all", action="store_true", help="Every project, even when run inside one's repo.")
    parser.add_argument("--project", help="One project, by name, from anywhere.")
    arguments = parser.parse_args(arguments_line)

    # Which projects: the one named, the one whose repo this is run in, or all of them. The jobs are told through
    # the environment they are started in.
    only = choose_project(load_registry(only=""), arguments.project, is_all=arguments.all, folder=Path.cwd())
    os.environ.pop(ONLY_VARIABLE, None)
    if only is not None:
        os.environ[ONLY_VARIABLE] = only
    scope = f"the {only} project (--all runs every project)" if only is not None else "every project"

    # Serve until interrupted
    jobs = list_jobs(load_settings())
    names = ", ".join(job.name for job in jobs)
    print(f"Running {names} for {scope}. Logs are in {LOG_DIR}. Ctrl+C stops.", flush=True)
    serve(jobs)

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Starts one real process, a Python that prints a line."""

    # Import test tools
    import tempfile
    from simplesoftwarefactory.registry import parse_registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.datatypes.cards import BoardSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.datatypes.messages import ChatSource

    # In a project's repo it is that project; elsewhere, or when asked, every project
    def make_registry(names: Sequence[str]) -> Registry:
        document = {
            "owner": "Ada",
            "engines": {"board": "web"},
            "dispatcher": {"timezone": "UTC", "start_hour": 7, "end_hour": 21, "run_time_limit_minutes": 180,
                           "stall_hours": 6, "max_concurrent_runs": 1},
            "projects": [{"name": name, "folder": f"/nonexistent/{name}", "daily_cap": 1} for name in names],
        }
        registry = parse_registry(document=document)
        return registry
    registry = make_registry(["garden", "shed"])
    here = Path("/nonexistent/garden/beds")
    assert choose_project(registry, None, is_all=False, folder=here) == "garden"
    assert choose_project(registry, None, is_all=True, folder=here) is None
    assert choose_project(registry, "shed", is_all=False, folder=here) == "shed"
    assert choose_project(registry, None, is_all=False, folder=Path("/nonexistent")) is None
    for name, is_all in (("barn", False), ("shed", True)):
        try:
            choose_project(registry, name, is_all=is_all, folder=here)
            raise AssertionError("A wrong choice of project was accepted")
        except SystemExit:
            pass

    # A process that ends when the test says so
    class FakeProcess:
        def __init__(self) -> None:
            self.is_ended = False
            self.is_terminated = False
        def poll(self) -> int | None:
            return 0 if self.is_ended else None
        def terminate(self) -> None:
            self.is_terminated = True

    # The chat bridge is a job only for a chat that keeps running
    def make_settings(chat_engine: str, board_engine: str = "memory") -> Settings:
        settings = Settings(
            board=BoardSource(engine=board_engine),
            forge=ForgeSource(engine="memory"),
            chat=ChatSource(engine=chat_engine),
            checks="local",
        )
        return settings
    assert [job.name for job in list_jobs(make_settings("memory"))] == ["sync", "cycle", "pages"]
    jobs = list_jobs(make_settings("discord"))
    assert [job.name for job in jobs] == ["sync", "cycle", "chat", "pages"]
    assert jobs[0].arguments == ("-m", "simplesoftwarefactory.commands.dispatch", "sync")
    assert [job.name for job in list_jobs(make_settings("web", "web"))] == ["sync", "cycle", "chat"]
    assert [job.name for job in list_jobs(make_settings("discord", "web"))] == ["sync", "cycle", "chat", "pages"]

    # Everything starts at once; nothing starts again before its interval, or while it is still running
    processes: Dict[str, FakeProcess] = {}
    def start(job: Job) -> FakeProcess:
        processes[job.name] = FakeProcess()
        return processes[job.name]
    running: Dict[str, Process] = {}
    next_start: Dict[str, float] = {}
    assert run_tick(jobs, running, next_start, now=0.0, start=start) == ["sync", "cycle", "chat", "pages"]
    for process in processes.values():
        process.is_ended = True
    assert run_tick(jobs, running, next_start, now=29.0, start=start) == []
    assert run_tick(jobs, running, next_start, now=30.0, start=start) == ["chat", "pages"]
    assert run_tick(jobs, running, next_start, now=120.0, start=start) == ["sync"]
    assert run_tick(jobs, running, next_start, now=900.0, start=start) == ["cycle"]
    processes["sync"].is_ended = True
    assert run_tick(jobs, running, next_start, now=905.0, start=start) == ["sync"]
    assert run_tick(jobs, running, next_start, now=1020.0, start=start) == []

    # The loop reports what it starts, and stops what is still running when it ends
    said: List[str] = []
    times = iter([0.0, 5.0, 10.0])
    serve(jobs[:1], n_ticks=3, start=start, clock=lambda: next(times), sleep=lambda seconds: None, say=said.append)
    assert len(said) == 1 and said[0].endswith("started sync")
    assert processes["sync"].is_terminated

    # An interrupt ends the loop cleanly
    def interrupt(seconds: float) -> None:
        raise KeyboardInterrupt
    serve(jobs[:1], start=start, clock=lambda: 0.0, sleep=interrupt, say=said.append)
    assert said[-1] == "Stopping." and processes["sync"].is_terminated

    # A real job runs with this Python and logs its output
    with tempfile.TemporaryDirectory() as temporary:
        job = Job(name="hello", arguments=("-c", "print('hello from a job')"), interval_seconds=1.0)
        process = start_job(job, log_dir=Path(temporary))
        assert isinstance(process, subprocess.Popen) and process.wait(timeout=60) == 0
        assert (Path(temporary) / "serve-hello.log").read_text().strip() == "hello from a job"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
