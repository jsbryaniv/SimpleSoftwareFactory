# Documentation
"""
Prepare Repo Command

Gives a project's repo what the platform relies on there (on GitHub: its labels and the review-labels workflow, which
tags a card's issue within seconds of a review). New projects get this when they are made; run it for a project whose
repo was made some other way, and again after the platform's repo files change. It is safe to rerun.

Usage:
    python -m simplesoftwarefactory.commands.prepare_repo --project "My Project"
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import List, Sequence
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

# Regular imports
import argparse

# Local imports
from simplesoftwarefactory.settings import load_settings
from simplesoftwarefactory.projects import get_project_repo
from simplesoftwarefactory.forge.core import prepare_repo
from simplesoftwarefactory.registry import find_entry, get_default_project, load_registry


# ------------------------------------
# --- Functions
# ------------------------------------

# Prepare one project's repo
def prepare_project(forge: ForgeSource, registry: Registry, project_name: str) -> List[str]:
    """
    Give a project's repo what the platform relies on.

    --- Arguments ---
    forge
        The forge the repo is on.
    registry
        The platform's projects.
    project_name
        The project, by its name in config.toml.
    --- Returns ---
        One line per step taken.
    """

    # Find the repo
    entry = find_entry(registry=registry, name=project_name)
    repo = get_project_repo(entry.project)
    if repo is None:
        raise ValueError(
            f"{entry.project.name} has no repo: set `repo` in its project file or its block in config.toml.",
        )

    # Prepare it
    lines = prepare_repo(forge, repo=repo)

    # Return output
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the prepare-repo command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(
        prog="prepare_repo",
        description="Give a project's repo what the platform relies on.",
    )
    parser.add_argument("--project", help="The project's name (default: the one whose repo this is run in).")
    arguments = parser.parse_args(arguments_line)

    # Prepare, or stop with the reason
    try:
        registry = load_registry()
        lines = prepare_project(load_settings().forge, registry, get_default_project(registry, arguments.project))
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print("\n".join(lines))

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Prepares a repo on a memory forge."""

    # Import test tools
    import pytest
    from pathlib import Path
    from simplesoftwarefactory.accounts import AGENT_CLAUDE_CODE
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE, MemoryForge
    from simplesoftwarefactory.projects import Project
    from simplesoftwarefactory.registry import DispatcherSettings, Member, ProjectEntry, Registry

    # A platform with one project, whose repo may be named
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    def make_registry(repo: str | None) -> Registry:
        entry = ProjectEntry(
            project=Project(name="Garden", folder=Path("/nonexistent/garden"), board_number=1, owner="Ada", repo=repo),
            active=True,
            daily_cap=1,
            manager=Member(name="Gardener", agent=AGENT_CLAUDE_CODE),
            workers=[],
        )
        return Registry(dispatcher=dispatcher, entries=[entry], owner="Ada")
    store = MemoryForge()
    forge = ForgeSource(engine="memory", options={OPTION_STORE: store})

    # The project's repo is prepared
    lines = prepare_project(forge, make_registry("ada/garden"), "Garden")
    assert store.prepared == ["ada/garden"] and len(lines) == 1

    # A project without a repo is refused, with what to do about it
    with pytest.raises(ValueError, match="set `repo` in its project file"):
        prepare_project(forge, make_registry(None), "Garden")
    assert store.prepared == ["ada/garden"]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
