# Documentation
"""
Settings

Where the platform's configuration lives, and the settings every module needs.

All configuration is in one folder, CONFIG_DIR: `config/` beside the code (git-ignored, so a
private config repo can be cloned there), or the folder the SSF_CONFIG variable names. It holds
three files:
- platform.toml: the owner and this machine's setup: the board, the schedule, the overseer and
  shared workers, a local model server, and accounts (registry.py reads it);
- projects.toml: the projects and their teams (registry.py);
- .env: secrets only, such as the bot's GitHub token and the Discord bot token (see
  .env.example). Never committed.
If the folder is in a git repo, the platform commits and pushes the edits it makes itself
(config_sync.py), and pulls it each cycle when it is a repo of its own.

This module reads the GitHub settings into one typed Settings object: the token from the .env,
the board's owner from platform.toml. Parsing is a pure function, so it can be tested without
the real files; any missing value fails loudly, naming it and its file. The Discord bot token is
loaded on its own (load_discord_token), so only the Discord bridge needs it.

Per-project values, such as each project's team, do not live here. They belong to the registry.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, Mapping

# Regular imports
import os
import tomllib
from pathlib import Path
from dataclasses import dataclass
from dotenv import dotenv_values


# ------------------------------------
# --- Constants
# ------------------------------------

# Repository root: settings.py -> simplesoftwarefactory -> src -> internal -> root
REPO_ROOT = Path(__file__).resolve().parents[3]

# The config folder: SSF_CONFIG if set, else config/ beside the code
CONFIG_VARIABLE = "SSF_CONFIG"
CONFIG_DIR = Path(os.environ.get(CONFIG_VARIABLE) or REPO_ROOT / "config").expanduser()

# Its files
PLATFORM_PATH = CONFIG_DIR / "platform.toml"
PROJECTS_PATH = CONFIG_DIR / "projects.toml"
ENV_PATH      = CONFIG_DIR / ".env"

# Environment variable names
ENV_GITHUB_TOKEN      = "GITHUB_TOKEN"
ENV_DISCORD_BOT_TOKEN = "DISCORD_BOT_TOKEN"


# ------------------------------------
# --- Data structures
# ------------------------------------

# Hold the settings every module needs
@dataclass(frozen=True)
class Settings:
    """
    Typed settings loaded from the environment.

    Attributes
    ----------
    github_token : str
        Classic personal access token of the bot's machine account (scopes: repo, project,
        workflow).
    board_owner : str
        GitHub login of the account that owns the board (platform.toml's [github]).
    github_host : str
        The GitHub host: github.com, or a GitHub Enterprise server's (platform.toml's [github] host).
    """

    github_token : str
    board_owner  : str
    github_host  : str = "github.com"

    def __repr__(self) -> str:
        # Never print the token
        return f"Settings(board_owner={self.board_owner!r})"


# ------------------------------------
# --- Functions
# ------------------------------------

# Read one required variable, failing loudly if it is missing or blank
def _read_required(environment: Mapping[str, str], name: str) -> str:
    """Return the value of a required variable, or raise if missing or blank."""

    # Check presence
    if name not in environment or environment[name].strip() == "":
        raise ValueError(f"Missing required setting {name}. Add it to {ENV_PATH}.")

    # Return value
    value = environment[name].strip()
    return value


# Combine the .env file with the process environment, without exporting anything
def _read_environment(env_path: Path) -> Dict[str, str]:
    """Return the .env values overlaid by the process environment (which wins)."""
    values_raw = dotenv_values(dotenv_path=env_path)
    values_file = {name: value for name, value in values_raw.items() if value is not None}
    return {**values_file, **os.environ}


# Build settings from the environment and platform.toml
def parse_settings(environment: Mapping[str, str], platform: Mapping[str, Any]) -> Settings:
    """
    Build a Settings object from the secrets and the decoded platform.toml.

    Parameters
    ----------
    environment : Mapping[str, str]
        Variable names to values: the .env overlaid by the process environment.
    platform : Mapping[str, Any]
        Decoded platform.toml. Untyped because it is a config file.

    Returns
    -------
    Settings
        The parsed settings.

    Raises
    ------
    ValueError
        If the token or the board's owner is missing or blank.
    """

    # Read values
    github_token = _read_required(environment=environment, name=ENV_GITHUB_TOKEN)
    board_owner = str(platform.get("github", {}).get("board_owner", "")).strip()
    if board_owner == "":
        raise ValueError(f"Missing board_owner in the [github] section of {PLATFORM_PATH}: the "
                         f"GitHub login that owns the board.")

    # Assemble settings
    settings = Settings(
        github_token=github_token,
        board_owner=board_owner,
        github_host=str(platform.get("github", {}).get("host", "github.com")).strip() or "github.com",
    )

    # Return output
    return settings


# Load settings from the config folder and the process environment
def load_settings(env_path: Path = ENV_PATH, platform_path: Path = PLATFORM_PATH) -> Settings:
    """
    Read the .env file and platform.toml and parse the settings, without changing the process
    environment.

    Variables already set in the process environment take precedence over the .env file.
    The .env values are deliberately not exported: child processes (git, gh, agents) must never
    inherit the bot's token.

    Parameters
    ----------
    env_path : Path
        Location of the .env file. Defaults to the config folder's.
    platform_path : Path
        Location of platform.toml. Defaults to the config folder's.

    Returns
    -------
    Settings
        The parsed settings.

    Raises
    ------
    ValueError
        If a required value is missing or blank, or platform.toml is missing.
    """

    # Read the files
    if not platform_path.exists():
        raise ValueError(f"No {platform_path.name} in {platform_path.parent}. Run "
                         f"scripts/setup.py, or set {CONFIG_VARIABLE} to your config folder.")
    platform = tomllib.loads(platform_path.read_text())

    # Parse settings
    settings = parse_settings(environment=_read_environment(env_path=env_path), platform=platform)

    # Return output
    return settings


# Load the Discord bot token
def load_discord_token(env_path: Path = ENV_PATH) -> str:
    """
    Read the Discord bot token from the .env file or the process environment, without
    exporting it.

    Parameters
    ----------
    env_path : Path
        Location of the .env file. Defaults to the config folder's.

    Returns
    -------
    str
        The token.

    Raises
    ------
    ValueError
        If the token is missing or blank.
    """
    environment = _read_environment(env_path=env_path)
    token = _read_required(environment=environment, name=ENV_DISCORD_BOT_TOKEN)
    return token


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # The token comes from the environment, the board's owner from platform.toml
    environment = {ENV_GITHUB_TOKEN: "ghp_example"}
    platform = {"github": {"board_owner": "octocat"}}
    settings = parse_settings(environment=environment, platform=platform)
    assert settings.board_owner == "octocat"

    # The token never appears in the printed form
    assert "ghp_example" not in repr(settings)

    # A missing or blank value fails loudly and names it
    for environment_bad, platform_bad, expected in (
            ({}, platform, ENV_GITHUB_TOKEN),
            ({ENV_GITHUB_TOKEN: "   "}, platform, ENV_GITHUB_TOKEN),
            (environment, {"github": {"board_owner": " "}}, "board_owner"),
            (environment, {}, "board_owner")):
        try:
            parse_settings(environment=environment_bad, platform=platform_bad)
            raise AssertionError(f"Expected {environment_bad}, {platform_bad} to raise")
        except ValueError as error:
            assert expected in str(error)

    # Loading the files never exports the .env's values to child processes
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        env_path = Path(folder) / ".env"
        platform_path = Path(folder) / "platform.toml"
        env_path.write_text("GITHUB_TOKEN=ghp_secret\n")
        try:
            load_settings(env_path=env_path, platform_path=platform_path)
            raise AssertionError("Expected a missing platform.toml to raise")
        except ValueError as error:
            assert "platform.toml" in str(error) and CONFIG_VARIABLE in str(error)
        platform_path.write_text('[github]\nboard_owner = "octocat"\n')
        os.environ.pop(ENV_GITHUB_TOKEN, None)
        settings_loaded = load_settings(env_path=env_path, platform_path=platform_path)
        assert settings_loaded.github_token == "ghp_secret"
        assert settings_loaded.board_owner == "octocat"
        assert ENV_GITHUB_TOKEN not in os.environ

        # The Discord token is read the same way, and only when asked for
        os.environ.pop(ENV_DISCORD_BOT_TOKEN, None)
        try:
            load_discord_token(env_path=env_path)
            raise AssertionError("Expected a missing Discord token to raise")
        except ValueError as error:
            assert ENV_DISCORD_BOT_TOKEN in str(error)
        env_path.write_text("DISCORD_BOT_TOKEN=abc\n")
        assert load_discord_token(env_path=env_path) == "abc"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
