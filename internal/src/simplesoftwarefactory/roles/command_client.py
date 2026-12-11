# Documentation
"""
Command Client

The platform's commands, for an agent that runs sandboxed. The platform copies this file into the agent's folder as
`.cache/platform/run`. The agent holds no secrets and may have no network: it asks, and the platform, which has both,
runs the command and hands back what it printed.

    python3 .cache/platform/run board --project "Garden Planner" list
    python3 .cache/platform/run run_check --project "Garden Planner" --check tests
    python3 .cache/platform/run --result <id>      # wait again for one still running

It writes `requests/<id>.json` atomically and waits for `results/<id>.json`. It waits at most 8 minutes, because some
agent tools stop a command after 10; if the command is still running then, it says how to wait again and exits 3.
Otherwise it prints the command's output and exits with the command's own status (2 if it was not run).

This file runs on its own, with nothing but Python's standard library.
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import os
import sys
import json
import time
import uuid
from pathlib import Path


# ------------------------------------
# --- Constants
# ------------------------------------

# The exchange folder: where this file is copied to
EXCHANGE = Path(__file__).resolve().parent

# The command that starts Python on this system, for the line that says what to run next
PYTHON = "python" if os.name == "nt" else "python3"

# How long to wait in one call, and how often to look, in seconds
WAIT_SECONDS = 8 * 60
POLL_SECONDS = 0.5

# Exit codes of this command itself
EXIT_STILL_RUNNING = 3
EXIT_NOT_RUN       = 2

# What to say when it is called with nothing to do
USAGE = "Usage: run COMMAND [ARGUMENTS ...]   or   run --result ID"


# ------------------------------------
# --- Functions
# ------------------------------------

# Ask for a command
def request_command(exchange: Path, command: str, arguments: list[str]) -> str:
    """
    Write a request for a command, atomically.

    --- Arguments ---
    exchange
        The exchange folder.
    command
        The platform command's name, such as "board".
    arguments
        Its arguments.
    --- Returns ---
        The request's ID.
    """

    # Write the request under a temporary name, then give it its own
    request_id = uuid.uuid4().hex[:16]
    requests = exchange / "requests"
    requests.mkdir(parents=True, exist_ok=True)
    temporary = requests / f".{request_id}.tmp"
    temporary.write_text(json.dumps({"id": request_id, "command": command, "arguments": arguments}) + "\n")
    temporary.replace(requests / f"{request_id}.json")

    # Return output
    return request_id


# Wait for a command's result and print it
def wait_for_result(
        exchange: Path,
        request_id: str,
        *,
        wait_seconds: float = WAIT_SECONDS,
        poll_seconds: float = POLL_SECONDS,
    ) -> int:
    """
    Wait for a request's result, then print what the command printed.

    --- Arguments ---
    exchange
        The exchange folder.
    request_id
        The request's ID.
    wait_seconds
        The longest to wait.
    poll_seconds
        How often to look for the result.
    --- Returns ---
        The command's exit status, EXIT_NOT_RUN if the platform did not run it, or EXIT_STILL_RUNNING if it did not
        end in time.
    """

    # Wait for the result file
    path = exchange / "results" / f"{request_id}.json"
    started = time.monotonic()
    while not path.exists():
        if time.monotonic() - started >= wait_seconds:
            print(f"Still running: {PYTHON} .cache/platform/run --result {request_id}")
            return EXIT_STILL_RUNNING
        time.sleep(poll_seconds)

    # Print what the command printed, or why it was not run
    result = json.loads(path.read_text())
    if result.get("output"):
        print(str(result["output"]).rstrip("\n"))
    if result.get("error"):
        print(result["error"])
        return EXIT_NOT_RUN
    status = int(result.get("status", EXIT_NOT_RUN))

    # Return output
    return status


# Define main
def main(arguments: list[str] | None = None, exchange: Path = EXCHANGE) -> int:
    """
    Entry point: ask for a command and wait for it, or wait again for an earlier one.

    --- Arguments ---
    arguments
        The command line after the program's name. None reads the process's own.
    exchange
        The exchange folder.
    --- Returns ---
        The exit status.
    """

    # Read the command line by hand, so the command's own options pass through untouched
    line = list(sys.argv[1:] if arguments is None else arguments)
    if len(line) == 0 or line[0] in ("-h", "--help"):
        print(USAGE)
        return EXIT_NOT_RUN
    if line[0] == "--result":
        if len(line) != 2:
            print(USAGE)
            return EXIT_NOT_RUN
        return wait_for_result(exchange=exchange, request_id=line[1])

    # Ask, then wait
    request_id = request_command(exchange=exchange, command=line[0], arguments=line[1:])
    status = wait_for_result(exchange=exchange, request_id=request_id)

    # Return output
    return status


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Plays the platform's part by writing result files itself."""

    # Imports
    import io
    import tempfile
    import contextlib

    with tempfile.TemporaryDirectory() as temporary:
        exchange = Path(temporary)
        (exchange / "results").mkdir()

        # A request names its command and arguments
        request_id = request_command(exchange=exchange, command="board", arguments=["--project", "Garden", "list"])
        request = json.loads((exchange / "requests" / f"{request_id}.json").read_text())
        assert request == {"id": request_id, "command": "board", "arguments": ["--project", "Garden", "list"]}

        # Wait for a result and return what was printed with the status
        def wait(result: dict[str, object] | None) -> tuple[int, str]:
            if result is not None:
                (exchange / "results" / f"{request_id}.json").write_text(json.dumps(result))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = wait_for_result(exchange=exchange, request_id=request_id, wait_seconds=0.05, poll_seconds=0.01)
            return status, output.getvalue()

        # A command still running says how to wait again
        status, printed = wait(None)
        assert status == EXIT_STILL_RUNNING and f".cache/platform/run --result {request_id}" in printed

        # A finished command's output and status come back; one that was refused says why
        assert wait({"status": 0, "output": "#1 Plant tulips\n"}) == (0, "#1 Plant tulips\n")
        assert wait({"status": 1, "output": "Could not move card\n"}) == (1, "Could not move card\n")
        assert wait({"error": "'gh' is not a command here."}) == (EXIT_NOT_RUN, "'gh' is not a command here.\n")

        # Called with nothing to do, it says how it is used
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main([], exchange=exchange) == EXIT_NOT_RUN and main(["--result"], exchange=exchange) == EXIT_NOT_RUN
        assert output.getvalue().count(USAGE) == 2

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    sys.exit(main())
