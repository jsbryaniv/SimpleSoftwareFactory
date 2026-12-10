# Documentation
"""
Run Check

Runs one of a project's checks (a real build or test in a container, checks.py) from the
command line, for anyone on the platform's machine with Docker: the overseer, a manager, or the
owner. It is the same check a worker runs with its `check` command, on the same container limits and
check slots.

It works in a scratch checkout of the project at $STATE_HOME/simplesoftwarefactory/checks/<project>/
(made once, then reset to the ref each time), never in a worker's or the manager's checkout.
The checks always come from project/checks.toml on the default branch.

Usage:
    python scripts/run_check.py --project "Chess Club" --list
    python scripts/run_check.py --project "Chess Club" --check jekyll-build [--ref REF]

REF is a branch (card/12-...), a commit, or pr/<number>; the default is the default branch. The
exit status is the check's own (124 if its time limit stopped it, 2 if it didn't run).
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import re
import sys
import uuid
import argparse
from pathlib import Path

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.settings import get_git_login, load_settings
from simplesoftwarefactory.registry import find_entry, load_registry
from simplesoftwarefactory.git_sync import checkout_ref, ensure_clone, ensure_local_exclude
from simplesoftwarefactory.git_sync import get_default_branch
from simplesoftwarefactory.checks.core import run_check
from simplesoftwarefactory.checks.specs import CHECKS_DIR_RELATIVE, load_checks


# ------------------------------------
# --- Constants
# ------------------------------------

# Where the scratch checkouts live, one per project
SCRATCH_ROOT = STATE_HOME / "simplesoftwarefactory" / "checks"


# ------------------------------------
# --- Functions
# ------------------------------------

# Name a project's scratch checkout
def get_scratch_folder(project_name: str) -> Path:
    """Return the project's scratch checkout for checks."""
    return SCRATCH_ROOT / re.sub(r"[^a-z0-9]+", "-", project_name.lower()).strip("-")


# Define argument parser
def build_parser() -> argparse.ArgumentParser:
    """Return the parser for this script."""
    parser = argparse.ArgumentParser(description="Run one of a project's checks.")
    parser.add_argument("--project", required=True, help="Project name from projects.toml.")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--check", help="The check to run.")
    choice.add_argument("--list", action="store_true", help="List the project's checks.")
    parser.add_argument("--ref", help="A branch, a commit or pr/<number> (default: the default "
                                      "branch).")
    return parser


# Define main entry point
def main() -> None:
    """Entrypoint for this script."""

    # Parse arguments, and make the scratch checkout match the ref
    arguments = build_parser().parse_args()
    settings = load_settings()
    registry = load_registry()
    entry = find_entry(registry=registry, name=arguments.project)
    folder = get_scratch_folder(project_name=entry.project.name)
    problem = ensure_clone(folder=folder, source=entry.project.folder,
                           login=get_git_login(settings))
    if problem is not None:
        raise SystemExit(f"Could not make the scratch checkout: {problem}")
    ensure_local_exclude(folder=folder, path=f"/{CHECKS_DIR_RELATIVE.parts[0]}/")
    base = get_default_branch(folder=folder, login=get_git_login(settings))
    problem = checkout_ref(folder=folder, ref=arguments.ref or base, login=get_git_login(settings))
    if problem is not None:
        raise SystemExit(problem)

    # The checks, from the default branch
    specs, problems = load_checks(folder=folder, base=base)
    for found in problems:
        print(f"checks.toml has a problem: {found}")
    if arguments.list:
        for spec in specs.values():
            print(f"{spec.name}: {spec.description} (up to {spec.timeout_minutes} min)")
        if len(specs) == 0:
            print(f"{entry.project.name} has no checks.")
        return
    spec = specs.get(arguments.check)
    if spec is None:
        raise SystemExit(f"{arguments.check!r} is not a check of {entry.project.name}. Its "
                         f"checks: {', '.join(specs) or 'none'}")

    # Run it, and print the result as the worker's command does
    print(f"Running {spec.name!r} on {arguments.ref or base} in {folder} ...", flush=True)
    result = run_check(spec=spec, folder=folder, request_id=f"cli-{uuid.uuid4().hex[:12]}",
                       slots=registry.dispatcher.max_concurrent_checks)
    if result.error:
        print(result.error)
    print(result.tail)
    if result.exit_code is None:
        sys.exit(2)
    stopped = " (stopped by its time limit)" if result.timed_out else ""
    print(f"\nCheck {spec.name!r} exited with {result.exit_code}{stopped} after "
          f"{result.seconds:.0f} s. Full log: {folder / (result.log or '')}")
    sys.exit(result.exit_code)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Covers the parser and the refs; running needs Docker."""

    # The parser takes a check or --list, and a ref
    from simplesoftwarefactory.git_sync import resolve_ref
    parser = build_parser()
    arguments = parser.parse_args(["--project", "Chess Club", "--check", "jekyll-build",
                                   "--ref", "pr/12"])
    assert (arguments.check, arguments.ref) == ("jekyll-build", "pr/12")
    assert parser.parse_args(["--project", "X", "--list"]).list
    for bad in (["--project", "X"], ["--project", "X", "--list", "--check", "y"]):
        try:
            parser.parse_args(bad)
            raise AssertionError(f"Expected {bad} to be refused")
        except SystemExit:
            pass

    # pr/12 is the pull request's head on GitHub; a branch and a commit are taken as they are
    assert resolve_ref(ref="pr/12")[0] == "+refs/pull/12/head:refs/remotes/origin/pr/12"
    assert resolve_ref(ref="card/12-x") == (None, "origin/card/12-x")
    assert resolve_ref(ref="0123abc") == (None, "0123abc")
    assert get_scratch_folder(project_name="Chess Club").name == "chess-club"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
