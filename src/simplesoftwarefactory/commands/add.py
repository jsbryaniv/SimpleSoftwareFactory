# Documentation
"""
Add Command

Adds a repo to this machine's projects. The repo carries its own settings in `.simplesf/project.toml` (written by
`simplesf init` or `simplesf new-project`, perhaps on someone else's machine), so adding it is one line in the
config: its folder. From then on the platform works its cards along with every other project's.

Usage:
    simplesf add                  # the repo you are in
    simplesf add ~/Code/Garden    # another one
    simplesf add --paused         # listed, but not worked until `active = false` is taken out of its block
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Sequence

# Regular imports
import argparse
from pathlib import Path

# Local imports
from simplesoftwarefactory.folders import CONFIG_PATH
from simplesoftwarefactory.registry import PROJECT_FILE, register_project


# ------------------------------------
# --- Functions
# ------------------------------------

# Find the top of the repo a folder is in
def find_repo_root(folder: Path) -> Path | None:
    """
    Return the top folder of the git repo this folder is in, or None when it is in none.

    --- Arguments ---
    folder
        A folder, such as the one a command is run in.
    --- Returns ---
        The nearest folder at or above it that holds a `.git`.
    """

    # Walk up to the first folder with a .git (a folder in a clone, a file in a worktree)
    here = folder.resolve()
    repo_root = next((parent for parent in (here, *here.parents) if (parent / ".git").exists()), None)

    # Return output
    return repo_root


# Write a folder the way the config should hold it
def get_folder_text(folder: Path, *, home: Path | None = None) -> str:
    """
    Return the folder as text for the config: from `~` when it is under the home folder, so the same line works for
    another user with the same layout.

    --- Arguments ---
    folder
        The folder.
    home
        The home folder. None asks the system.
    --- Returns ---
        The text, with forward slashes.
    """

    # Shorten the home folder to ~
    here = folder.resolve()
    home = (home if home is not None else Path.home()).resolve()
    folder_text = here.as_posix()
    if here.is_relative_to(home) and here != home:
        folder_text = "~/" + here.relative_to(home).as_posix()

    # Return output
    return folder_text


# Add a repo that has its own project file
def add_project(folder: Path, *, config_path: Path = CONFIG_PATH, is_active: bool = True) -> str:
    """
    Add a repo to the config's projects. Writes to the config file.

    --- Arguments ---
    folder
        A folder in the repo.
    config_path
        The config file.
    is_active
        Whether this machine works the project's cards from the start.
    --- Returns ---
        A line saying what was added.
    --- Raises ---
    ValueError
        If the folder is in no repo, the repo has no project file, or it is already a project.
    """

    # The repo, which must carry its own settings
    repo_root = find_repo_root(folder)
    if repo_root is None:
        raise ValueError(f"{folder} is not in a git repo.")
    if not (repo_root / PROJECT_FILE).is_file():
        raise ValueError(f"{repo_root} has no {PROJECT_FILE.as_posix()}. Run `simplesf init` there to make it.")

    # List it, and name it as the registry now knows it
    registry = register_project(get_folder_text(repo_root), config_path=config_path, is_active=is_active)
    entry = next(entry for entry in registry.entries if entry.project.folder.resolve() == repo_root)
    line = f"Added {entry.project.name!r} ({repo_root}) to {config_path}"

    # Return output
    return line


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the add command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="add", description="Add a repo with a project file to the projects.")
    parser.add_argument("folder", nargs="?", default=".", help="A folder in the repo. Defaults to the one you are in.")
    parser.add_argument("--paused", action="store_true", help="List it without working its cards yet.")
    arguments = parser.parse_args(arguments_line)

    # Add it
    try:
        print(add_project(Path(arguments.folder), is_active=not arguments.paused))
    except ValueError as error:
        raise SystemExit(str(error)) from error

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
    from simplesoftwarefactory.registry import build_project_file

    # A folder under the home folder is written from ~
    assert get_folder_text(Path("/home/ada/Code/Garden"), home=Path("/home/ada")) == "~/Code/Garden"
    assert get_folder_text(Path("/srv/Garden"), home=Path("/home/ada")) == "/srv/Garden"

    # A repo with its own file is added from any folder inside it; one without, or outside a repo, is refused
    with tempfile.TemporaryDirectory() as folder_text:
        root = Path(folder_text).resolve()
        config_path = root / "config.toml"
        config_path.write_text(
            'owner = "Ada"\n[engines]\nboard = "web"\n[dispatcher]\ntimezone = "UTC"\nstart_hour = 7\n'
            "end_hour = 21\nrun_time_limit_minutes = 180\nstall_hours = 6\nmax_concurrent_runs = 1\n")
        garden = root / "garden"
        (garden / ".git").mkdir(parents=True)
        (garden / "beds").mkdir()
        assert find_repo_root(garden / "beds") == garden and find_repo_root(root) is None
        for folder, expected in ((root, "not in a git repo"), (garden, "simplesf init")):
            try:
                add_project(folder, config_path=config_path)
                raise AssertionError(f"Expected {expected!r}")
            except ValueError as error:
                assert expected in str(error), error
        (garden / PROJECT_FILE).parent.mkdir()
        (garden / PROJECT_FILE).write_text(build_project_file(name="Garden", daily_cap=5))
        line = add_project(garden / "beds", config_path=config_path, is_active=False)
        assert line == f"Added 'Garden' ({garden}) to {config_path}"
        assert "active = false" in config_path.read_text()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
