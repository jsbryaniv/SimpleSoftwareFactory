# Documentation
"""
Open Command

Takes a worker's Claude Code session for hands-on work in VS Code. While the owner has it, the dispatcher starts no run
of that worker. Its checkout is opened in VS Code, and the resume line is printed. Refuses while a run of the worker is
going. `simplesf hand-back` gives the session back.

Usage:
    simplesf open WORKER [--project NAME]
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Sequence

# Regular imports
import argparse
import sys

# Local imports
from simplesoftwarefactory.dispatch.owner_session import find_worker, open_owner_session
from simplesoftwarefactory.dispatch.slots import get_worker_folder, try_lock_worker
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.roles.worker import get_session_key
from simplesoftwarefactory.state.store import open_state


# ------------------------------------
# --- Main
# ------------------------------------

# Build the command's parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for `simplesf open`."""
    parser = argparse.ArgumentParser(
        prog="simplesf open",
        description="Take a worker's Claude Code session for hands-on work in VS Code, and open its checkout.",
    )
    parser.add_argument("worker", help="the worker's name")
    parser.add_argument("--project", default=None, help="the project, when more than one has a worker of that name")
    return parser


# Entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for `simplesf open`: take the worker's session for the owner, open its checkout, and say how to resume.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments, then find the worker
    line = list(arguments_line) if arguments_line is not None else sys.argv[1:]
    arguments = build_parser().parse_args(line)
    try:
        entry, member = find_worker(load_registry().entries, arguments.worker, arguments.project)
    except ValueError as error:
        raise SystemExit(f"simplesf open: {error}") from error
    project = entry.project.name

    # Hold the worker's lock while the hold is taken: a run cannot start between the check and the hold
    lock_file = try_lock_worker(project, member.name)
    if lock_file is None:
        print(f"{member.name}: a run is in progress. Wait for it to finish, then run open again. Nothing changed.")
        return
    try:
        connection = open_state()
        try:
            lines = open_owner_session(
                connection,
                project=project,
                worker=member.name,
                agent=get_session_key(member=member),
                folder=get_worker_folder(project, member.name),
                is_running=False,
            )
        finally:
            connection.close()
    finally:
        lock_file.close()

    # Say what was done
    for text in lines:
        print(text)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. The arguments are parsed before any config is read, so --help and bad options never
    reach the registry."""

    # --help exits 0 and a missing worker name exits 2, both before anything is read
    for line, code in [(["--help"], 0), ([], 2)]:
        try:
            main(line)
            raise AssertionError(f"Expected {line!r} to exit")
        except SystemExit as exit_:
            assert exit_.code == code, (line, exit_.code)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
