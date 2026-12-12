# Documentation
"""
Init Command

Makes the repo you are in a project. Run it in any git repo:

1. The first time on a machine, it makes the machine's config by asking the questions of `simplesf setup`.
2. It writes the project's own settings to `.simplesf/project.toml` in the repo, to be committed with it. A repo that
   already has that file, from a teammate or another machine, keeps it.
3. It adds the repo to this machine's projects.

After it, `simplesf serve` in the repo works that project's cards, and `simplesf serve --all` anywhere works every
project's.

Usage:
    simplesf init
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, List, Sequence

# Regular imports
import argparse
from pathlib import Path

# Local imports
from simplesoftwarefactory.commands.add import add_project, find_repo_root
from simplesoftwarefactory.commands.setup import ask, run_setup
from simplesoftwarefactory.folders import CONFIG_PATH
from simplesoftwarefactory.registry import PROJECT_FILE, build_project_file


# ------------------------------------
# --- Constants
# ------------------------------------

# Runs per worker per day offered for a new project
DAILY_CAP = 10


# ------------------------------------
# --- Functions
# ------------------------------------

# Make a repo a project
def init_project(
    folder: Path,
    *,
    config_path: Path = CONFIG_PATH,
    read: Callable[[str], str] = input,
) -> List[str]:
    """
    Write the repo's own project file, asking what goes in it, unless it has one, and add the repo to the config.
    Writes to the repo and to the config file.

    --- Arguments ---
    folder
        A folder in the repo.
    config_path
        The config file, which must exist.
    read
        Reads an answer. Replaced in tests.
    --- Returns ---
        One line per thing done.
    --- Raises ---
    ValueError
        If the folder is in no repo, or the repo is already one of the config's projects.
    """

    # The repo
    repo_root = find_repo_root(folder)
    if repo_root is None:
        raise ValueError(f"{folder.resolve()} is not in a git repo. Run `git init` first, or `simplesf new-project`.")

    # Its own settings, unless it carries them already
    lines = []
    own_file = repo_root / PROJECT_FILE
    if own_file.is_file():
        lines.append(f"Kept the {PROJECT_FILE.as_posix()} already in {repo_root}")
    else:
        name = ask("The project's name", repo_root.name, read=read)
        daily_cap = int(ask("Most runs per worker per day", str(DAILY_CAP), read=read))
        own_file.parent.mkdir(parents=True, exist_ok=True)
        own_file.write_text(build_project_file(name=name, daily_cap=daily_cap))
        lines.append(f"Wrote {own_file}: commit it with the repo")

    # Its place among this machine's projects
    lines.append(add_project(repo_root, config_path=config_path))

    # Return output
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the init command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="init", description="Make the repo you are in a project.")
    parser.parse_args(arguments_line)

    # The machine's config comes first, once
    if not CONFIG_PATH.exists():
        print("This machine has no config yet, so that comes first.\n")
        run_setup()
        print()

    # Then the project
    try:
        lines = init_project(Path.cwd())
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print("\n".join(lines))
    print("Next: `simplesf doctor` checks everything; `simplesf serve` here works this project's cards.")

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Writes only to a temporary folder."""

    # Import test tools
    import tempfile
    import tomllib
    from simplesoftwarefactory.registry import load_registry

    # A repo gets its own file from the answers and a place in the config; a second run is refused
    with tempfile.TemporaryDirectory() as folder_text:
        root = Path(folder_text).resolve()
        config_path = root / "config.toml"
        config_path.write_text(
            'owner = "Ada"\n[engines]\nboard = "web"\n[dispatcher]\ntimezone = "UTC"\nstart_hour = 7\n'
            "end_hour = 21\nrun_time_limit_minutes = 180\nstall_hours = 6\nmax_concurrent_runs = 1\n")
        garden = root / "garden"
        (garden / ".git").mkdir(parents=True)
        replies = iter(["Garden Planner", ""])
        lines = init_project(garden, config_path=config_path, read=lambda prompt: next(replies))
        assert lines[0].startswith("Wrote") and lines[1].startswith("Added 'Garden Planner'")
        own = tomllib.loads((garden / PROJECT_FILE).read_text())
        assert (own["name"], own["daily_cap"]) == ("Garden Planner", DAILY_CAP)
        entry = load_registry(config_path=config_path, only="").entries[0]
        assert (entry.project.name, entry.project.folder, entry.active) == ("Garden Planner", garden, True)
        try:
            init_project(garden, config_path=config_path)
            raise AssertionError("A repo was made a project twice")
        except ValueError as error:
            assert "already a project" in str(error)

        # A repo that arrives with its file keeps it, and nothing is asked
        shed = root / "shed"
        (shed / ".git").mkdir(parents=True)
        (shed / PROJECT_FILE).parent.mkdir()
        (shed / PROJECT_FILE).write_text(build_project_file(name="Shed", daily_cap=2))
        lines_kept = init_project(shed, config_path=config_path)
        assert lines_kept[0].startswith("Kept") and "'Shed'" in lines_kept[1]

        # Outside a repo there is nothing to make a project of
        try:
            init_project(root, config_path=config_path)
            raise AssertionError("A folder outside any repo was accepted")
        except ValueError as error:
            assert "not in a git repo" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
