# Documentation
"""
Hand-Back Command

Gives a worker's session back after `simplesf open`. The worker's next run is shown the owner's commits and that the
owner worked in its session, once, and the live session follows the newest one in the folder if the owner's resume gave
it a new ID.

Usage:
    simplesf hand-back WORKER [--project NAME]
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
from simplesoftwarefactory.dispatch.owner_session import find_worker, hand_back_owner_session
from simplesoftwarefactory.dispatch.slots import get_worker_folder
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.roles.worker import get_session_key
from simplesoftwarefactory.state.store import open_state


# ------------------------------------
# --- Main
# ------------------------------------

# Build the command's parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for `simplesf hand-back`."""
    parser = argparse.ArgumentParser(
        prog="simplesf hand-back",
        description="Give a worker's session back to it, after `simplesf open`.",
    )
    parser.add_argument("worker", help="the worker's name")
    parser.add_argument("--project", default=None, help="the project, when more than one has a worker of that name")
    return parser


# Entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for `simplesf hand-back`: release the worker's hold and leave its next run a note of the owner's work.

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
        raise SystemExit(f"simplesf hand-back: {error}") from error

    # Release it
    connection = open_state()
    try:
        lines = hand_back_owner_session(
            connection,
            project=entry.project.name,
            worker=member.name,
            agent=get_session_key(member=member),
            folder=get_worker_folder(entry.project.name, member.name),
        )
    finally:
        connection.close()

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
