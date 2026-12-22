# Documentation
"""
Processes

Starting and stopping other programs the same way on every operating system: a background process that outlives the
one that started it, and a command with a time limit that takes its child processes down with it.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import IO, Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple
    from pathlib import Path

# Regular imports
import os
import signal
import subprocess
from dataclasses import dataclass


# How long a stopped process gets to end on its own before it is killed, in seconds
STOP_GRACE_SECONDS = 10.0


# What a finished command left behind
@dataclass(frozen=True, kw_only=True)
class CommandResult:
    """
    The result of running a command to its end or to its time limit.

    --- Attributes ---
    code
        The command's exit code, or None if it was stopped by the time limit.
    stdout
        What the command wrote to standard output.
    stderr
        What the command wrote to standard error.
    is_timed_out
        True if the command was stopped by the time limit.
    """

    code         : int | None
    stdout       : str
    stderr       : str
    is_timed_out : bool


# Build the options that put a new process in a group of its own
def _get_group_options() -> Dict[str, Any]:
    """
    Return the `Popen` options that start a process in its own group, so it and its children can be stopped together
    and a signal to the parent does not reach it.

    --- Returns ---
        Keyword options for `subprocess.Popen`.
    """

    # A new process group on Windows, a new session elsewhere
    if os.name == "nt":
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    else:
        options = {"start_new_session": True}

    # Return output
    return options


# Start a program in the background, logging to a file
def start_background(command: Sequence[str], *, log_path: Path, environment: Mapping[str, str] | None = None) -> int:
    """
    Start a command that keeps running after this process ends, with its output appended to a log file.

    --- Arguments ---
    command
        The program and its arguments.
    log_path
        The file its output is appended to, created along with its folder if it is not there.
    environment
        The environment it runs in. None passes this process's own.
    --- Returns ---
        The new process's ID.
    """

    # Start the process with its output going to the log
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a") as log_file:
        process = subprocess.Popen(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=dict(environment) if environment is not None else None,
            **_get_group_options(),
        )
    process_id = process.pid

    # Return output
    return process_id


# Stop a process and every process it started
def stop_process_tree(process: subprocess.Popen[str], *, grace_seconds: float = STOP_GRACE_SECONDS) -> None:
    """
    Stop a process started in its own group, along with its children: ask first, then kill after a grace period.

    --- Arguments ---
    process
        The process to stop, started with a group of its own.
    grace_seconds
        How long it gets to end on its own before it is killed.
    """

    # Nothing to stop once it has ended
    if process.poll() is not None:
        return

    # Windows stops the whole tree by its root's ID
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        process.wait()
        return

    # Elsewhere, ask the group to end, then kill what is left
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
    except ProcessLookupError:
        process.wait()


# Run a command to its end, or stop it at a time limit
def run_command(
        command: Sequence[str],
        *,
        folder: Path | None = None,
        text_input: str | None = None,
        environment: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        output: IO[str] | None = None,
    ) -> CommandResult:
    """
    Run a command and collect its output. At the time limit the command and its children are stopped, and what it
    wrote so far is kept.

    --- Arguments ---
    command
        The program and its arguments.
    folder
        The folder it runs in. None runs it in this process's folder.
    text_input
        Text sent to its standard input.
    environment
        The environment it runs in. None passes this process's own.
    timeout_seconds
        The time limit. None lets it run for as long as it takes.
    output
        An open file that receives everything it writes, as it writes it. None collects its output in the result.
    --- Returns ---
        Its exit code and output, and whether the time limit stopped it.
    """

    # Start the command in a group of its own
    process = subprocess.Popen(
        list(command),
        cwd=folder,
        stdin=subprocess.PIPE if text_input is not None else subprocess.DEVNULL,
        stdout=output if output is not None else subprocess.PIPE,
        stderr=subprocess.STDOUT if output is not None else subprocess.PIPE,
        text=True,
        env=dict(environment) if environment is not None else None,
        **_get_group_options(),
    )

    # Wait for it, stopping the whole tree at the time limit
    is_timed_out = False
    try:
        stdout, stderr = process.communicate(input=text_input, timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        is_timed_out = True
        stop_process_tree(process=process)
        stdout, stderr = process.communicate()
    result = CommandResult(
        code=None if is_timed_out else process.returncode,
        stdout=stdout or "",
        stderr=stderr or "",
        is_timed_out=is_timed_out,
    )

    # Return output
    return result


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import sys
    import time
    import tempfile
    from pathlib import Path

    # A command's output and exit code come back, with its input passed in
    echoed = run_command(command=[sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"], text_input="hi")
    assert (echoed.code, echoed.stdout.strip(), echoed.is_timed_out) == (0, "HI", False)
    failed = run_command(command=[sys.executable, "-c", "import sys; sys.exit(3)"])
    assert failed.code == 3

    # A command past its time limit is stopped, and what it wrote is kept
    slow = "import time; print('started', flush=True); time.sleep(60)"
    stopped = run_command(command=[sys.executable, "-c", slow], timeout_seconds=1.0)
    assert stopped.is_timed_out and stopped.code is None and "started" in stopped.stdout

    # A background process writes to its log after the call returns
    with tempfile.TemporaryDirectory() as folder_text:
        log_path = Path(folder_text) / "logs" / "job.log"
        start_background(command=[sys.executable, "-c", "print('done')"], log_path=log_path)
        deadline = time.monotonic() + 10.0
        while "done" not in log_path.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "done" in log_path.read_text()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
