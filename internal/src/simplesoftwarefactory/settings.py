# Documentation
"""
Settings

Where the platform's configuration lives, and which tool does each of its jobs.

All configuration is in one folder, CONFIG_DIR: `config/` beside the code (git-ignored, so a private config repo can be
cloned there), or the folder the SSF_CONFIG variable names. It holds three files:

- `platform.toml`: the owner and this machine's setup. The registry reads most of it; this module reads the parts that
  choose and configure tools.
- `projects.toml`: the projects and their teams (the registry).
- `.env`: secrets only, such as access tokens. Never committed.

Each job that more than one tool can do has an engine, chosen in `platform.toml`:

    [engines]                    # Optional: left out, each job uses the tool shown here
    board  = "github_projects"   # Where the cards are
    forge  = "github"            # Where the code is hosted and reviewed
    chat   = "discord"           # Where the owner and the agents talk
    checks = "docker"            # How a project's builds and tests are run

    [github]                     # What the GitHub engines need
    board_owner = "ada-lovelace" # The login that owns the board
    board = 1                    # The board's number
    host = "github.com"          # Optional: a GitHub Enterprise server's host

An engine's options are the table named after it (the two GitHub engines share `[github]`), plus its secret from the
`.env` as `token` when it has one (ENGINE_SECRETS). A missing secret is not an error here: the engine that needs it says
so when it is used, so a machine without chat can still run cards.

Loading never changes the process environment: child processes such as git and the agents must not inherit a token.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple

# Regular imports
import os
import tomllib
from pathlib import Path
from dataclasses import dataclass, replace
from dotenv import dotenv_values

# Local imports
from simplesoftwarefactory.git_sync import GitLogin
from simplesoftwarefactory.datatypes.cards import BoardSource
from simplesoftwarefactory.datatypes.pulls import ForgeSource
from simplesoftwarefactory.datatypes.messages import ChatSource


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
ENV_VIKUNJA_TOKEN     = "VIKUNJA_TOKEN"
ENV_WEB_PASSWORD      = "WEB_PASSWORD"

# The jobs an engine is chosen for, each with the tool used when the config names none
JOB_BOARD  = "board"
JOB_FORGE  = "forge"
JOB_CHAT   = "chat"
JOB_CHECKS = "checks"
DEFAULT_ENGINES = {
    JOB_BOARD  : "github_projects",
    JOB_FORGE  : "github",
    JOB_CHAT   : "discord",
    JOB_CHECKS : "docker",
}

# The platform.toml table an engine's options come from, where it is not the engine's own name
ENGINE_SECTIONS = {
    "github_projects" : "github",
}

# The platform.toml tables that belong to the engines: the one that chooses them, and the ones that configure them
ENGINES_TABLE = "engines"
ENGINE_TABLES = ("github", "discord", "vikunja", "web")

# The secret each engine is handed as its `token` option, by the variable that holds it
ENGINE_SECRETS = {
    "github"          : ENV_GITHUB_TOKEN,
    "github_projects" : ENV_GITHUB_TOKEN,
    "discord"         : ENV_DISCORD_BOT_TOKEN,
    "vikunja"         : ENV_VIKUNJA_TOKEN,
    "web"             : ENV_WEB_PASSWORD,
}

# The option that carries an engine's secret, and the one that narrows a board to one project's repo
OPTION_TOKEN = "token"
OPTION_REPO  = "repo"
OPTION_HOST  = "host"


# ------------------------------------
# --- Data structures
# ------------------------------------

# Which tool does each job, and how to reach it
@dataclass(frozen=True, kw_only=True)
class Settings:
    """
    The platform's tools: one source per job, each naming its engine and carrying what that engine needs.

    --- Attributes ---
    board
        The board every project's cards are on, before it is narrowed to one project.
    forge
        Where the projects' code is hosted and reviewed.
    chat
        Where the owner and the agents talk.
    checks
        The name of the engine that runs projects' builds and tests.
    """

    board  : BoardSource
    forge  : ForgeSource
    chat   : ChatSource
    checks : str = DEFAULT_ENGINES[JOB_CHECKS]

    # The token of the forge, for the code that still reaches GitHub directly
    @property
    def github_token(self) -> str:
        """Return the forge's token."""
        return str(self.forge.options.get(OPTION_TOKEN, ""))

    # The board's owner, for the code that still reaches GitHub directly
    @property
    def board_owner(self) -> str:
        """Return the login that owns the board."""
        return str(self.board.options.get("board_owner", ""))

    # The forge's host, for the code that still reaches GitHub directly
    @property
    def github_host(self) -> str:
        """Return the forge's host."""
        return str(self.forge.options.get(OPTION_HOST, "github.com"))


# ------------------------------------
# --- Functions
# ------------------------------------

# Combine the .env file with the process environment, without exporting anything
def read_environment(env_path: Path = ENV_PATH) -> Dict[str, str]:
    """
    Read the secrets: the `.env` file's values, overlaid by the process environment, which wins.

    --- Arguments ---
    env_path
        Where the `.env` file is.
    --- Returns ---
        Variable names to values. Nothing is exported to the process environment.
    """

    # Read the file, dropping names without a value
    values_raw = dotenv_values(dotenv_path=env_path)
    values_file = {name: value for name, value in values_raw.items() if value is not None}
    environment = {**values_file, **os.environ}

    # Return output
    return environment


# Collect what one engine needs from the config and the secrets
def get_engine_options(engine: str, platform: Mapping[str, Any], environment: Mapping[str, str]) -> Dict[str, Any]:
    """
    Build an engine's options: its table in platform.toml, and its secret as `token` when one is set.

    --- Arguments ---
    engine
        The engine's name.
    platform
        The decoded platform.toml.
    environment
        The secrets, by variable name.
    --- Returns ---
        The options the engine is handed in its source.
    """

    # Start from the engine's table
    section = platform.get(ENGINE_SECTIONS.get(engine, engine), {})
    options = dict(section) if isinstance(section, dict) else {}

    # Add its secret, when the engine has one and it is set
    secret = environment.get(ENGINE_SECRETS.get(engine, ""), "").strip()
    if secret != "":
        options[OPTION_TOKEN] = secret

    # Return output
    return options


# Build the settings from the decoded config and the secrets
def parse_settings(environment: Mapping[str, str], platform: Mapping[str, Any]) -> Settings:
    """
    Choose each job's engine and gather its options.

    --- Arguments ---
    environment
        The secrets, by variable name: the `.env` overlaid by the process environment.
    platform
        The decoded platform.toml.
    --- Returns ---
        The platform's tools.
    """

    # Read the chosen engines, falling back to the defaults
    chosen = platform.get(ENGINES_TABLE, {})
    if not isinstance(chosen, dict) or any(job not in DEFAULT_ENGINES for job in chosen):
        raise ValueError(f"[engines] in {PLATFORM_PATH} may set only {', '.join(DEFAULT_ENGINES)}.")
    engines = {job: str(chosen.get(job, default)).strip() for job, default in DEFAULT_ENGINES.items()}

    # Build one source per job
    settings = Settings(
        board=BoardSource(
            engine=engines[JOB_BOARD],
            options=get_engine_options(engines[JOB_BOARD], platform, environment),
        ),
        forge=ForgeSource(
            engine=engines[JOB_FORGE],
            options=get_engine_options(engines[JOB_FORGE], platform, environment),
        ),
        chat=ChatSource(
            engine=engines[JOB_CHAT],
            options=get_engine_options(engines[JOB_CHAT], platform, environment),
        ),
        checks=engines[JOB_CHECKS],
    )

    # Return output
    return settings


# Load the settings from the config folder and the process environment
def load_settings(env_path: Path = ENV_PATH, platform_path: Path = PLATFORM_PATH) -> Settings:
    """
    Read the `.env` file and platform.toml and build the settings, without changing the process environment.

    --- Arguments ---
    env_path
        Where the `.env` file is.
    platform_path
        Where platform.toml is.
    --- Returns ---
        The platform's tools.
    """

    # Fail loudly when there is no config yet
    if not platform_path.exists():
        raise ValueError(
            f"No {platform_path.name} in {platform_path.parent}. Run scripts/setup.py, or set {CONFIG_VARIABLE} to "
            f"your config folder.",
        )

    # Read the files and build the settings
    platform = tomllib.loads(platform_path.read_text())
    settings = parse_settings(environment=read_environment(env_path=env_path), platform=platform)

    # Return output
    return settings


# Narrow the shared board to one project's cards
def get_board_source(settings: Settings, *, repo: str | None) -> BoardSource:
    """
    Return the board source for one project: the platform's board, narrowed to the cards of the project's repo.

    --- Arguments ---
    settings
        The platform's tools.
    repo
        The project's repo, as owner/name. None leaves the board whole.
    --- Returns ---
        The source to load the project's board from.
    """

    # Add the project's repo to the board's options
    source = settings.board
    if repo is not None:
        source = replace(source, options={**source.options, OPTION_REPO: repo})

    # Return output
    return source


# Build git's sign-in for the forge
def get_git_login(settings: Settings) -> GitLogin | None:
    """
    Return the account git uses to reach the forge, from the forge's token and host.

    --- Arguments ---
    settings
        The platform's tools.
    --- Returns ---
        The sign-in, or None when the forge has no token, so git uses the machine's own login.
    """

    # Without a token, git is left to the machine's own credentials
    token = settings.github_token
    if token == "":
        return None
    login = GitLogin(token=token, host=settings.github_host)

    # Return output
    return login


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile

    # Left out, each job uses today's tool; the GitHub engines share the [github] table and the GitHub token
    environment = {ENV_GITHUB_TOKEN: "ghp_example"}
    platform = {"github": {"board_owner": "octocat", "board": 3}}
    settings = parse_settings(environment=environment, platform=platform)
    assert (settings.board.engine, settings.forge.engine) == ("github_projects", "github")
    assert (settings.chat.engine, settings.checks) == ("discord", "docker")
    assert settings.board.options == {"board_owner": "octocat", "board": 3, "token": "ghp_example"}
    assert settings.forge.options["token"] == "ghp_example"
    assert settings.board_owner == "octocat" and settings.github_host == "github.com"

    # A secret never appears in the printed form, and a missing one is simply absent
    assert "ghp_example" not in repr(settings)
    assert OPTION_TOKEN not in settings.chat.options

    # The config chooses other engines, each configured by its own table
    platform_other = {
        "engines": {"board": "vikunja", "checks": "local"},
        "vikunja": {"url": "http://localhost:3456"},
        "github": {"host": "git.example.test"},
    }
    settings_other = parse_settings(environment={ENV_VIKUNJA_TOKEN: "tk"}, platform=platform_other)
    assert settings_other.board.engine == "vikunja" and settings_other.checks == "local"
    assert settings_other.board.options == {"url": "http://localhost:3456", "token": "tk"}
    assert settings_other.github_host == "git.example.test"

    # A job the platform does not have is refused
    try:
        parse_settings(environment={}, platform={"engines": {"mail": "smtp"}})
        raise AssertionError("An unknown job was accepted")
    except ValueError as error:
        assert "[engines]" in str(error)

    # A project's board is the shared one narrowed to its repo
    narrowed = get_board_source(settings, repo="octocat/garden")
    assert narrowed.options[OPTION_REPO] == "octocat/garden" and OPTION_REPO not in settings.board.options
    assert get_board_source(settings, repo=None) is settings.board

    # Git signs in with the forge's token on the forge's host, or not at all without one
    login = get_git_login(settings_other)
    assert login is None
    login = get_git_login(settings)
    assert login is not None and (login.token, login.host) == ("ghp_example", "github.com")

    # Loading the files never exports the .env's values to child processes
    with tempfile.TemporaryDirectory() as folder:
        env_path = Path(folder) / ".env"
        platform_path = Path(folder) / "platform.toml"
        env_path.write_text("GITHUB_TOKEN=ghp_secret\nDISCORD_BOT_TOKEN=abc\n")
        try:
            load_settings(env_path=env_path, platform_path=platform_path)
            raise AssertionError("A missing platform.toml was accepted")
        except ValueError as error:
            assert "platform.toml" in str(error) and CONFIG_VARIABLE in str(error)
        platform_path.write_text('[github]\nboard_owner = "octocat"\n')
        saved = {name: os.environ.pop(name) for name in (ENV_GITHUB_TOKEN, ENV_DISCORD_BOT_TOKEN) if name in os.environ}
        try:
            settings_loaded = load_settings(env_path=env_path, platform_path=platform_path)
            assert settings_loaded.github_token == "ghp_secret"
            assert settings_loaded.chat.options[OPTION_TOKEN] == "abc"
            assert ENV_GITHUB_TOKEN not in os.environ
        finally:
            os.environ.update(saved)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
