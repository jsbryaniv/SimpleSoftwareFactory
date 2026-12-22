# Documentation
"""
Run Check Command

Runs one of a project's checks (a real build or test) from the command line, for anyone on the platform's machine:
the overseer, a manager, or the owner. It is the same check a worker asks for, run by the same checks engine on
the same check slots.

It works in a scratch checkout of the project under the state directory (made once, then reset to the ref each
time), never in a worker's or the manager's checkout. The checks always come from project/checks.toml on the
default branch.

Usage:
    python -m simplesoftwarefactory.commands.run_check --project "Chess Club" --list
    python -m simplesoftwarefactory.commands.run_check --project "Chess Club" --check jekyll-build [--ref REF]

REF is a branch (card/12-...), a commit, or pr/<number>; the default is the default branch. The exit status is the
check's own (124 if its time limit stopped it, 2 if it didn't run).
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.checks.specs import CheckResult, CheckSpec

# Regular imports
import argparse
import re
import sys
import uuid
from pathlib import Path

# Local imports
from simplesoftwarefactory.checks.core import run_check
from simplesoftwarefactory.checks.specs import CHECKS_DIR_RELATIVE, load_checks
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.git_sync import checkout_ref, ensure_clone, ensure_local_exclude, get_default_branch
from simplesoftwarefactory.registry import find_entry, get_default_project, load_registry
from simplesoftwarefactory.settings import get_git_login, load_settings


# ------------------------------------
# --- Constants
# ------------------------------------

# Where the scratch checkouts live, one per project
SCRATCH_ROOT = STATE_DIR / "checks"

# The exit status of a check that did not run
EXIT_NOT_RUN = 2


# ------------------------------------
# --- Functions
# ------------------------------------

# Name a project's scratch checkout
def get_scratch_folder(project_name: str, *, scratch_root: Path = SCRATCH_ROOT) -> Path:
    """Return the project's scratch checkout for checks: its name in lowercase, with dashes."""
    folder = scratch_root / re.sub(r"[^a-z0-9]+", "-", project_name.lower()).strip("-")
    return folder


# List a project's checks
def format_checks(specs: Dict[str, CheckSpec], *, project_name: str) -> List[str]:
    """
    Describe a project's checks, one per line.

    --- Arguments ---
    specs
        The checks, by name.
    project_name
        The project, named when it has no checks.
    --- Returns ---
        The lines to print.
    """

    # One line per check
    lines = [f"{spec.name}: {spec.description} (up to {spec.timeout_minutes} min)" for spec in specs.values()]
    if len(lines) == 0:
        lines = [f"{project_name} has no checks."]

    # Return output
    return lines


# Describe how a check ended
def format_result(result: CheckResult, *, check_name: str, folder: Path) -> List[str]:
    """
    Describe a finished check the way a worker's check command does.

    --- Arguments ---
    result
        How the check ended.
    check_name
        The check.
    folder
        The checkout it ran in, where its log is.
    --- Returns ---
        The lines to print.
    """

    # Its error, the end of its output, then how it exited
    lines = [result.error] if result.error else []
    lines.append(result.tail)
    if result.exit_code is not None:
        stopped = " (stopped by its time limit)" if result.timed_out else ""
        lines.append(
            f"\nCheck {check_name!r} exited with {result.exit_code}{stopped} after {result.seconds:.0f} s. "
            f"Full log: {folder / (result.log or '')}",
        )

    # Return output
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for the run-check command."""

    # Create parser
    parser = argparse.ArgumentParser(prog="run_check", description="Run one of a project's checks.")
    parser.add_argument("--project", help="The project's name (default: the one whose repo this is run in).")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--check", help="The check to run.")
    choice.add_argument("--list", action="store_true", help="List the project's checks.")
    parser.add_argument("--ref", help="A branch, a commit or pr/<number> (default: the default branch).")

    # Return output
    return parser


# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the run-check command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments, and make the scratch checkout match the ref
    arguments = build_parser().parse_args(arguments_line)
    settings = load_settings()
    registry = load_registry()
    try:
        entry = find_entry(registry=registry, name=get_default_project(registry, arguments.project))
    except ValueError as error:
        raise SystemExit(str(error)) from error
    login = get_git_login(settings)
    folder = get_scratch_folder(entry.project.name)
    problem = ensure_clone(folder=folder, source=entry.project.folder, login=login)
    if problem is not None:
        raise SystemExit(f"Could not make the scratch checkout: {problem}")
    ensure_local_exclude(folder=folder, path=f"/{CHECKS_DIR_RELATIVE.parts[0]}/")
    base = get_default_branch(folder=folder, login=login)
    problem = checkout_ref(folder=folder, ref=arguments.ref or base, login=login)
    if problem is not None:
        raise SystemExit(problem)

    # The checks, from the default branch
    specs, problems = load_checks(folder=folder, base=base)
    for found in problems:
        print(f"checks.toml has a problem: {found}")
    if arguments.list:
        print("\n".join(format_checks(specs, project_name=entry.project.name)))
        return
    spec = specs.get(arguments.check)
    if spec is None:
        names = ", ".join(specs) or "none"
        raise SystemExit(f"{arguments.check!r} is not a check of {entry.project.name}. Its checks: {names}")

    # Run it, and print the result as the worker's command does
    print(f"Running {spec.name!r} on {arguments.ref or base} in {folder} ...", flush=True)
    result = run_check(
        spec,
        folder,
        f"cli-{uuid.uuid4().hex[:12]}",
        engine=settings.checks,
        slots=registry.dispatcher.max_concurrent_checks,
    )
    print("\n".join(format_result(result, check_name=spec.name, folder=folder)))
    sys.exit(result.exit_code if result.exit_code is not None else EXIT_NOT_RUN)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the parser, the refs and the printed lines; running needs a checks engine."""

    # Import test tools
    import pytest
    from simplesoftwarefactory.checks.specs import CheckResult
    from simplesoftwarefactory.git_sync import resolve_ref

    # The parser takes a check or --list, and a ref
    parser = build_parser()
    arguments = parser.parse_args(["--project", "Chess Club", "--check", "jekyll-build", "--ref", "pr/12"])
    assert (arguments.check, arguments.ref) == ("jekyll-build", "pr/12")
    assert parser.parse_args(["--project", "X", "--list"]).list
    for bad in (["--project", "X"], ["--project", "X", "--list", "--check", "y"]):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)

    # pr/12 is the pull request's head; a branch and a commit are taken as they are
    assert resolve_ref(ref="pr/12")[0] == "+refs/pull/12/head:refs/remotes/origin/pr/12"
    assert resolve_ref(ref="card/12-x") == (None, "origin/card/12-x")
    assert resolve_ref(ref="0123abc") == (None, "0123abc")
    assert get_scratch_folder("Chess Club").name == "chess-club"

    # A project without checks says so, and a finished check says how it exited
    assert format_checks({}, project_name="Chess Club") == ["Chess Club has no checks."]
    result = CheckResult(id="c1", check="build", exit_code=1, timed_out=False, seconds=12.4, tail="FAILED", log="x.log")
    lines = format_result(result, check_name="build", folder=Path("/tmp/scratch"))
    assert lines[0] == "FAILED" and "exited with 1 after 12 s. Full log: /tmp/scratch/x.log" in lines[1]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
