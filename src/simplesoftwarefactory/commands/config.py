# Documentation
"""
Config Command

Shows every setting in effect and the file it came from. Settings are read from more than one place: this machine's
config, each project's own file in its repo, and the secrets from the `.env` or the environment. When something is not
what you expect, this says which file to open.

A secret's value is never printed, only whether it is set and where.

Usage:
    simplesf config           # everything
    simplesf config path      # only where the config file is
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from pathlib import Path
    from typing import Dict, List, Mapping, Sequence, Tuple

# Regular imports
import os
import json
import tomllib
import argparse
from dotenv import dotenv_values

# Local imports
from simplesoftwarefactory.folders import CLONE_ROOT, CONFIG_PATH, STATE_DIR
from simplesoftwarefactory.folders import ConfigMissingError, explain_missing_config
from simplesoftwarefactory.registry import PROJECT_FILE, load_registry, read_project_settings
from simplesoftwarefactory.settings import DEFAULT_ENGINES, ENGINE_SECRETS, ENGINES_TABLE, ENV_PATH


# ------------------------------------
# --- Constants
# ------------------------------------

# Where a setting can come from, besides a file
ORIGIN_DEFAULT     = "the built-in default"
ORIGIN_ENVIRONMENT = "the environment"

# The key the projects are listed under
PROJECTS_KEY = "projects"


# ------------------------------------
# --- Functions
# ------------------------------------

# Spread a table's keys out as dotted names
def flatten(table: Mapping[str, object], prefix: str = "") -> List[Tuple[str, object]]:
    """
    Return a decoded table's values by dotted key, going into tables but not into lists.

    --- Arguments ---
    table
        The decoded table.
    prefix
        What every key starts with.
    --- Returns ---
        Pairs of dotted key and value, in the table's order.
    """

    # Walk the table, naming nested keys by their path
    pairs: List[Tuple[str, object]] = []
    for key, value in table.items():
        if isinstance(value, dict):
            pairs += flatten(value, prefix=f"{prefix}{key}.")
        else:
            pairs.append((f"{prefix}{key}", value))

    # Return output
    return pairs


# Say where each secret comes from
def list_secrets(*, env_values: Mapping[str, str | None], environment: Mapping[str, str]) -> List[Tuple[str, str]]:
    """
    Return each of the engines' secrets with where it is set, never its value.

    --- Arguments ---
    env_values
        The `.env` file's values.
    environment
        The process's environment, which wins over the file.
    --- Returns ---
        Pairs of secret name and where it is set, or that it is not.
    """

    # One line per secret, the environment first as it wins
    secrets = []
    for name in dict.fromkeys(ENGINE_SECRETS.values()):
        where = "not set"
        if environment.get(name):
            where = f"set, from {ORIGIN_ENVIRONMENT}"
        elif env_values.get(name):
            where = f"set, from {ENV_PATH}"
        secrets.append((name, where))

    # Return output
    return secrets


# Lay out settings with their origins
def format_rows(rows: Sequence[Tuple[str, object, object]]) -> List[str]:
    """
    Return one line per setting: its key and value, then where it came from, in a column.

    --- Arguments ---
    rows
        Triples of key, value and origin.
    --- Returns ---
        The lines.
    """

    # Align the origins
    settings = [f"{key} = {json.dumps(value, default=str)}" for key, value, origin in rows]
    width = max((len(setting) for setting in settings), default=0)
    lines = [f"  {setting.ljust(width)}   # {row[2]}" for setting, row in zip(settings, rows)]

    # Return output
    return lines


# Describe everything in effect
def describe_config(
    config_path: Path,
    *,
    state_dir: Path,
    env_values: Mapping[str, str | None],
    environment: Mapping[str, str],
) -> List[str]:
    """
    Return the lines `simplesf config` prints. Reads the config and each project's own file.

    --- Arguments ---
    config_path
        The config file.
    state_dir
        The state folder in use.
    env_values
        The `.env` file's values.
    environment
        The process's environment.
    --- Returns ---
        The lines: the files in use, the machine's settings, the secrets, then each project's settings.
    """

    # The files in use
    document = tomllib.loads(config_path.read_text())
    lines = [f"Config: {config_path}", f"State:  {state_dir}", "", "This machine:"]
    def name_origin(origin: Path) -> str:
        return config_path.name if origin == config_path else PROJECT_FILE.as_posix()

    # The machine's settings, and the engines left to their defaults
    rows: List[Tuple[str, object, object]] = [
        (key, value, config_path.name)
        for key, value in flatten({key: value for key, value in document.items() if key != PROJECTS_KEY})
    ]
    chosen = document.get(ENGINES_TABLE, {})
    defaults = {job: engine for job, engine in DEFAULT_ENGINES.items() if job not in chosen}
    rows += [(f"{ENGINES_TABLE}.{job}", engine, ORIGIN_DEFAULT) for job, engine in defaults.items()]
    lines += format_rows(rows)

    # The secrets
    lines += ["", "Secrets:"]
    lines += [f"  {name}: {where}" for name, where in list_secrets(env_values=env_values, environment=environment)]

    # Each project, by the name the registry gives it
    registry = load_registry(config_path=config_path, only="")
    names = {entry.project.folder: entry.project.name for entry in registry.entries}
    for item in document.get(PROJECTS_KEY, []):
        settings = read_project_settings(item=item, base=config_path.parent, config_path=config_path)
        lines += ["", f"Project {names.get(settings.folder, settings.folder.name)!r}, in {settings.folder}:"]
        pairs = flatten(settings.values)
        lines += format_rows([(key, value, name_origin(settings.origins[key.split(".")[0]])) for key, value in pairs])
    if len(names) == 0:
        lines += ["", "No projects yet: `simplesf init` in a repo adds one."]

    # Return output
    return lines


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the config command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="config", description="Show every setting in effect and where it came from.")
    parser.add_argument("what", nargs="?", default="show", choices=("show", "path"), help="What to show.")
    arguments = parser.parse_args(arguments_line)

    # Only the file's place
    if arguments.what == "path":
        print(CONFIG_PATH)
        return

    # Everything
    if not CONFIG_PATH.exists():
        raise ConfigMissingError(explain_missing_config(CONFIG_PATH, clone_root=CLONE_ROOT))
    lines = describe_config(
        CONFIG_PATH,
        state_dir=STATE_DIR,
        env_values=dotenv_values(dotenv_path=ENV_PATH),
        environment=os.environ,
    )
    print("\n".join(lines))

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
    from pathlib import Path
    from simplesoftwarefactory.registry import build_project_file

    # Nested tables become dotted keys; lists stay whole
    assert flatten({"a": 1, "b": {"c": [1, 2], "d": {"e": "x"}}}) == [("a", 1), ("b.c", [1, 2]), ("b.d.e", "x")]

    # A secret is reported by where it is set, the environment first, and never by its value
    secrets = dict(list_secrets(env_values={"GITHUB_TOKEN": "ghp_file"}, environment={"WEB_PASSWORD": "pw"}))
    assert secrets["GITHUB_TOKEN"].startswith("set, from") and str(ENV_PATH) in secrets["GITHUB_TOKEN"]
    assert secrets["WEB_PASSWORD"] == f"set, from {ORIGIN_ENVIRONMENT}" and secrets["DISCORD_BOT_TOKEN"] == "not set"

    # Each setting is shown with the file it came from: the config, the project's own file, or a default
    with tempfile.TemporaryDirectory() as folder_text:
        root = Path(folder_text).resolve()
        config_path = root / "config.toml"
        garden = root / "garden"
        (garden / PROJECT_FILE).parent.mkdir(parents=True)
        (garden / PROJECT_FILE).write_text(build_project_file(name="Garden", daily_cap=5))
        config_path.write_text(
            'owner = "Ada"\n[engines]\nboard = "web"\n[dispatcher]\ntimezone = "UTC"\nstart_hour = 7\n'
            "end_hour = 21\nrun_time_limit_minutes = 180\nstall_hours = 6\nmax_concurrent_runs = 1\n"
            '[[projects]]\nfolder = "garden"\ndaily_cap = 9\n')
        lines = describe_config(config_path, state_dir=root / "state", env_values={"GITHUB_TOKEN": "ghp_secret"},
                                environment={})
        text = "\n".join(lines)
        def origin_of(setting: str) -> str:
            line = next(line for line in lines if line.strip().startswith(setting))
            return line.split("# ")[1]
        assert origin_of('owner = "Ada"') == config_path.name
        assert origin_of('engines.board = "web"') == config_path.name
        assert origin_of('engines.chat = "discord"') == ORIGIN_DEFAULT
        assert origin_of('name = "Garden"') == PROJECT_FILE.as_posix()
        assert origin_of("daily_cap = 9") == config_path.name
        assert f"Project 'Garden', in {garden}:" in text and "ghp_secret" not in text

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
