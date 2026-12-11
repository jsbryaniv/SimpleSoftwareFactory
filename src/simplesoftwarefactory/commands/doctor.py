# Documentation
"""
Doctor Command

Checks that this machine is ready to run the platform, and says how to fix each problem. What it checks follows
the tools the config chooses: the config folder, the command-line tools the chosen engines and the team's agents
need, the forge's account and the board, the chat, each project's folder and repo, and the local model server. It
only reads: nothing is changed.

Usage:
    python -m simplesoftwarefactory.commands.doctor            # Every check; exits 1 if any fails
    python -m simplesoftwarefactory.commands.doctor --offline  # Skip the checks that call the forge, chat or model
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.settings import Settings

# Regular imports
import argparse
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from importlib.util import find_spec

# Third-party imports
import requests

# Local imports
from simplesoftwarefactory.datatypes.pulls import Permission
from simplesoftwarefactory.board.core import load_board
from simplesoftwarefactory.chat.core import DISCORD_MISSING
from simplesoftwarefactory.forge.core import get_identity, get_permission
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_KIRO, AGENT_QWEN_CODE, get_project_repo
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.folders import CONFIG_DIR, CONFIG_VARIABLE
from simplesoftwarefactory.settings import ENV_PATH, OPTION_HOST, OPTION_TOKEN
from simplesoftwarefactory.settings import PLATFORM_PATH, PROJECTS_PATH, load_settings


# ------------------------------------
# --- Constants
# ------------------------------------

# Where to read more
SETUP_GUIDE = "https://github.com/jsbryaniv/SimpleSoftwareFactory/blob/main/docs/setup.md"

# The engines whose checks are special to them
ENGINE_GITHUB  = "github"
ENGINE_DISCORD = "discord"
ENGINE_DOCKER  = "docker"

# The option that says the forge's token is the only login on this machine
OPTION_SINGLE_LOGIN = "single_login"

# The token scopes a GitHub account needs: repos and pull requests, the board, and the review workflow file
GITHUB_SCOPES = ("repo", "project", "workflow")
GITHUB_API    = "https://api.github.com"

# Discord's API
DISCORD_API = "https://discord.com/api/v10"

# Seconds to wait on any web request, and on any command
TIMEOUT_SECONDS         = 15
COMMAND_TIMEOUT_SECONDS = 60

# How much of an error a check shows
DETAIL_CHARS = 300

# The platform's commands a fix names
COMMAND_PREFIX = "ssf"

# The command-line tool each agent engine runs, and how to get it
AGENT_TOOLS = {
    AGENT_CLAUDE_CODE : ("claude", "Install Claude Code (https://claude.com/claude-code) and log in."),
    AGENT_QWEN_CODE   : ("qwen", "Install Qwen Code (`npm install -g @qwen-code/qwen-code`)."),
    AGENT_KIRO        : ("kiro-cli", "Install the Kiro CLI (https://kiro.dev/docs/cli/) and run `kiro-cli login`."),
}


# ------------------------------------
# --- Classes
# ------------------------------------

# One check's result
@dataclass(frozen=True, kw_only=True)
class Check:
    """
    The result of one check.

    --- Attributes ---
    name
        What was checked.
    is_ok
        Whether it passed.
    detail
        What was found.
    fix
        How to fix it, when it failed.
    """

    name   : str
    is_ok  : bool
    detail : str
    fix    : str = ""


# ------------------------------------
# --- Checks
# ------------------------------------

# The config folder's files
def check_config() -> List[Check]:
    """
    Check the config folder and its three files, without loading them.

    --- Returns ---
        One check per file, and one for the secrets file's permissions when others can read it.
    """

    # The folder itself
    where = f"{CONFIG_DIR} (set {CONFIG_VARIABLE} to use another folder)"
    if not CONFIG_DIR.is_dir():
        fix = f"Run `{COMMAND_PREFIX} setup` to make it."
        return [Check(name="Config folder", is_ok=False, detail=f"{where} doesn't exist", fix=fix)]
    checks = [Check(name="Config folder", is_ok=True, detail=where)]

    # Its files; projects.toml may be missing until the first project
    fixes = {
        PLATFORM_PATH : f"Run `{COMMAND_PREFIX} setup`.",
        PROJECTS_PATH : f"Optional until the first project: `{COMMAND_PREFIX} new-project` makes it.",
        ENV_PATH      : f"Run `{COMMAND_PREFIX} setup`, or make it by hand: {SETUP_GUIDE} lists its keys.",
    }
    for path, fix in fixes.items():
        if path.is_file():
            checks.append(Check(name=path.name, is_ok=True, detail="found"))
        else:
            checks.append(Check(name=path.name, is_ok=path == PROJECTS_PATH, detail=f"{path} is missing", fix=fix))

    # Secrets are the owner's alone, where the system has file modes
    if os.name == "posix" and ENV_PATH.is_file() and ENV_PATH.stat().st_mode & 0o077:
        fix = f"chmod 600 {ENV_PATH}"
        checks.append(Check(name=".env permissions", is_ok=False, detail="readable by other users", fix=fix))

    # Return output
    return checks


# List the command-line tools this setup needs
def list_tools(settings: Settings | None, registry: Registry | None) -> List[Tuple[str, str]]:
    """
    List the command-line tools the chosen engines and the team's agents run, each with how to get it.

    --- Arguments ---
    settings
        The chosen engines, or None if the config could not be read.
    registry
        The team, or None if the config could not be read.
    --- Returns ---
        Tool names with their fixes, in the order to check them.
    """

    # Git always; the owner's gh login only where the forge acts as the owner too
    tools = [("git", "Install git.")]
    is_github = settings is not None and settings.forge.engine == ENGINE_GITHUB
    if settings is not None and is_github and not settings.forge.options.get(OPTION_SINGLE_LOGIN, False):
        tools.append(("gh", "Install the GitHub CLI and run `gh auth login` as yourself (the owner)."))

    # The tool of each agent engine a team member runs on
    agents = {member.agent for member in registry.list_members()} if registry is not None else set()
    tools += [AGENT_TOOLS[agent] for agent in AGENT_TOOLS if agent in agents]

    # Docker, when checks run in containers
    if settings is not None and settings.checks == ENGINE_DOCKER:
        tools.append(("docker", "Install Docker and let your user run it, or set [engines] checks = \"local\"."))

    # Return output
    return tools


# The tools the platform runs
def check_tools(
        settings: Settings | None,
        registry: Registry | None,
        *,
        run: Callable[..., subprocess.CompletedProcess[str]],
        find: Callable[[str], str | None] = shutil.which,
        system: str | None = None,
    ) -> List[Check]:
    """
    Check each command-line tool this setup needs is installed and, where it matters, working.

    --- Arguments ---
    settings
        The chosen engines, or None if the config could not be read.
    registry
        The team, or None if the config could not be read.
    run
        Runs a command. Replaced in tests.
    find
        Finds a command on the path. Replaced in tests.
    system
        The operating system's name. None asks the machine.
    --- Returns ---
        One check per tool, then one per tool that also has to answer.
    """

    # Each tool is on the path
    checks = []
    names = []
    for tool, fix in list_tools(settings, registry):
        path = find(tool)
        names.append(tool)
        checks.append(Check(name=tool, is_ok=path is not None, detail=path or "not found", fix=fix))

    # Docker's daemon answers, and gh is logged in
    if "docker" in names and find("docker") is not None:
        info = run(["docker", "info", "--format", "{{.ServerVersion}}"])
        detail = info.stdout.strip() or info.stderr.strip()[:DETAIL_CHARS]
        fix = "Start Docker, and make sure your user can run `docker info` without sudo."
        checks.append(Check(name="Docker daemon", is_ok=info.returncode == 0, detail=detail, fix=fix))
    if "gh" in names and find("gh") is not None:
        login = run(["gh", "api", "user", "--jq", ".login"])
        detail = login.stdout.strip() or login.stderr.strip()[:DETAIL_CHARS]
        fix = "Run `gh auth login` as yourself (the owner, not the platform's account)."
        checks.append(Check(name="gh login", is_ok=login.returncode == 0, detail=detail, fix=fix))

    # What keeps the platform running: systemd where there is one, else the serve command
    system = system if system is not None else platform.system()
    serve = f"`{COMMAND_PREFIX} serve`"
    if system == "Linux" and run(["systemctl", "--user", "is-system-running"]).stdout.strip() != "":
        detail = f"systemd user services (`{COMMAND_PREFIX} install-services`), or keep {serve} running"
    else:
        detail = f"no systemd user services on {system}: keep {serve} running"
    checks.append(Check(name="Scheduler", is_ok=True, detail=detail))

    # Return output
    return checks


# A GitHub token's scopes
def check_github_token(settings: Settings, *, get: Callable[..., Any] = requests.get) -> List[Check]:
    """
    Check a GitHub token's scopes, where GitHub reports them, and that it is not the owner's own account unless
    the config says this machine has a single login.

    --- Arguments ---
    settings
        The forge's token and host.
    get
        Sends a web request. Replaced in tests.
    --- Returns ---
        The checks, or none when GitHub does not answer (the forge's own check reports that).
    """

    # Ask GitHub who the token is, and which scopes it has
    options = settings.forge.options
    host = str(options.get(OPTION_HOST, "github.com"))
    api = GITHUB_API if host == "github.com" else f"https://{host}/api/v3"
    headers = {"Authorization": f"Bearer {options.get(OPTION_TOKEN, '')}"}
    response = get(f"{api}/user", timeout=TIMEOUT_SECONDS, headers=headers)
    if response.status_code != 200:
        return []
    login = response.json().get("login", "?")

    # A classic token lists its scopes; a fine-grained one lists none, and is checked by what it can do
    checks = []
    scopes = [scope.strip() for scope in response.headers.get("X-OAuth-Scopes", "").split(",") if scope.strip()]
    missing = [scope for scope in GITHUB_SCOPES if scope not in scopes]
    if len(scopes) > 0:
        fix = f"Give the token the {' and '.join(missing)} scope(s)."
        checks.append(Check(name="Token scopes", is_ok=len(missing) == 0, detail=", ".join(scopes), fix=fix))

    # With two logins, the platform's account is not the owner's
    is_single_login = bool(options.get(OPTION_SINGLE_LOGIN, False))
    if not is_single_login and login.lower() == str(options.get("board_owner", "")).lower():
        fix = (
            "Use a separate account for the platform, so agents never act as you; or, if this machine can have only "
            "your login, set single_login = true under [github] in platform.toml."
        )
        checks.append(Check(name="Platform account", is_ok=False, detail=f"{login} is the owner's account", fix=fix))

    # Return output
    return checks


# The forge's account and the board
def check_forge_and_board(settings: Settings) -> List[Check]:
    """
    Check the forge answers as the platform's account, and that the board loads.

    --- Arguments ---
    settings
        The chosen forge and board.
    --- Returns ---
        One check for the forge, one for the board, and a GitHub token's own checks.
    """

    # The forge's account
    checks = []
    try:
        account = get_identity(settings.forge)
        checks.append(Check(name="Forge account", is_ok=True, detail=f"{account.name} on {settings.forge.engine}"))
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        fix = f"Put the account's token in {ENV_PATH}, and check [engines] and the forge's table in platform.toml."
        checks.append(Check(name="Forge account", is_ok=False, detail=str(error)[:DETAIL_CHARS], fix=fix))
    if settings.forge.engine == ENGINE_GITHUB:
        checks += check_github_token(settings)

    # The board
    try:
        board = load_board(settings.board)
        detail = f"\"{board.title}\" on {settings.board.engine}, {len(board.cards)} cards"
        checks.append(Check(name="Board", is_ok=True, detail=detail))
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        fix = f"Check the board's table in platform.toml and that the platform's account can edit it ({SETUP_GUIDE})."
        checks.append(Check(name="Board", is_ok=False, detail=str(error)[:DETAIL_CHARS], fix=fix))

    # Return output
    return checks


# The Discord bot
def check_discord(token: str | None, *, get: Callable[..., Any] = requests.get) -> List[Check]:
    """
    Check the Discord bot's token and that it is in exactly one server.

    --- Arguments ---
    token
        The bot's token, or None if none is set.
    get
        Sends a web request. Replaced in tests.
    --- Returns ---
        One check for the bot, and one for its server when the token works.
    """

    # The library the Discord chat runs on is an optional part of the platform
    if find_spec("discord") is None:
        return [Check(name="Discord bot", is_ok=False, detail="discord.py is not installed", fix=DISCORD_MISSING)]

    # The token is set and Discord accepts it
    if not token:
        fix = "Make a bot in Discord's Developer Portal and put its token in .env."
        return [Check(name="Discord bot", is_ok=False, detail="DISCORD_BOT_TOKEN is empty", fix=fix)]
    headers = {"Authorization": f"Bot {token}"}
    me = get(f"{DISCORD_API}/users/@me", headers=headers, timeout=TIMEOUT_SECONDS)
    if me.status_code != 200:
        fix = "Reset the bot's token in the Developer Portal and update .env."
        return [Check(name="Discord bot", is_ok=False, detail=f"Discord answered {me.status_code}", fix=fix)]

    # It is in one server
    guilds = get(f"{DISCORD_API}/users/@me/guilds", headers=headers, timeout=TIMEOUT_SECONDS)
    n_servers = len(guilds.json()) if guilds.status_code == 200 else 0
    fix = f"Invite the bot to exactly one private server, with the permissions in {SETUP_GUIDE}."
    checks = [
        Check(name="Discord bot", is_ok=True, detail=me.json().get("username", "?")),
        Check(name="Discord server", is_ok=n_servers == 1, detail=f"in {n_servers} server(s)", fix=fix),
    ]

    # Return output
    return checks


# Each project's folder, repo and the platform's access to it
def check_projects(settings: Settings | None, registry: Registry) -> List[Check]:
    """
    Check every active project has a folder, a repo the platform can name, and write access to it.

    --- Arguments ---
    settings
        The chosen forge, to ask for the platform's access. None skips that, for an offline run.
    registry
        The projects.
    --- Returns ---
        One check per active project.
    """

    # Each active project
    checks = []
    for entry in registry.entries:
        if not entry.active:
            continue
        project = entry.project
        name = project.name

        # Its folder exists, and its repo is named in projects.toml or readable from the folder's origin
        if not project.folder.is_dir():
            fix = "Clone the project's repo there, or fix `folder` in projects.toml."
            checks.append(Check(name=name, is_ok=False, detail=f"{project.folder} doesn't exist", fix=fix))
            continue
        repo = get_project_repo(project)
        if repo is None:
            fix = f"Add `repo = \"owner/name\"` to {name}'s entry in projects.toml."
            detail = f"no repo is set, and {project.folder}'s origin doesn't name one"
            checks.append(Check(name=name, is_ok=False, detail=detail, fix=fix))
            continue
        branch = f", branch {project.branch}" if project.branch is not None else ""
        if settings is None:
            checks.append(Check(name=name, is_ok=True, detail=f"{repo}{branch}"))
            continue

        # The platform can write to it
        try:
            permission = get_permission(settings.forge, repo=repo)
        except (RuntimeError, ValueError, KeyError, OSError) as error:
            checks.append(Check(name=name, is_ok=False, detail=f"{repo}: {str(error)[:DETAIL_CHARS]}"))
            continue
        fix = f"Give the platform's account write access to {repo} (`{COMMAND_PREFIX} grant-access --repo {repo}`)."
        detail = f"{repo}{branch}, {permission} access"
        checks.append(Check(name=name, is_ok=permission == Permission.WRITE, detail=detail, fix=fix))

    # Return output
    return checks


# The local model server
def check_model_server(registry: Registry, *, get: Callable[..., Any] = requests.get) -> List[Check]:
    """
    Check the local model server answers, if platform.toml has one.

    --- Arguments ---
    registry
        The platform, for its model server.
    get
        Sends a web request. Replaced in tests.
    --- Returns ---
        One check, or none without a model server.
    """

    # No server, or no model file to serve
    server = registry.model_server
    if server is None:
        return []
    if not (server.model_dir.expanduser() / server.model_file).is_file():
        fix = "Download the model file there before installing the services."
        detail = f"{server.model_dir}/{server.model_file} is missing"
        return [Check(name="Model file", is_ok=False, detail=detail, fix=fix)]

    # The server answers
    url = server.get_host_url()
    try:
        is_ok, detail = get(f"{url}/models", timeout=TIMEOUT_SECONDS).status_code == 200, f"{url} answered"
    except requests.RequestException as error:
        is_ok, detail = False, f"{url}: {type(error).__name__}"
    fix = f"Run `{COMMAND_PREFIX} install-services`, then read the model server's log."
    checks = [Check(name="Model server", is_ok=is_ok, detail=detail, fix=fix)]

    # Return output
    return checks


# ------------------------------------
# --- Functions
# ------------------------------------

# Run a command, capturing its output
def run_command(arguments: List[str]) -> subprocess.CompletedProcess[str]:
    """
    Run a command, never raising for a missing tool, a failure or a timeout.

    --- Arguments ---
    arguments
        The command line.
    --- Returns ---
        The finished process; one that could not run has exit status 1 and the reason as its error output.
    """

    # Turn what would be raised into a failed result
    try:
        done = subprocess.run(arguments, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        done = subprocess.CompletedProcess(args=arguments, returncode=1, stdout="", stderr=str(error))

    # Return output
    return done


# Format one check for the terminal
def format_check(check: Check) -> str:
    """Return a check as a line, with its fix on the next line when it failed."""
    line = f"{'ok ' if check.is_ok else 'BAD'}  {check.name}: {check.detail}"
    if not check.is_ok and check.fix:
        line += f"\n       Fix: {check.fix}"
    return line


# Run every check
def run_checks(*, is_offline: bool) -> List[Check]:
    """
    Run the checks in order, skipping those that need what an earlier one found broken.

    --- Arguments ---
    is_offline
        True to skip the checks that call the forge, the chat or the model server.
    --- Returns ---
        Every check that ran.
    """

    # The config folder, then what it says
    checks = check_config()
    registry = settings = None
    try:
        registry = load_registry()
        detail = f"owner {registry.owner}, {len(registry.entries)} project(s)"
        checks.append(Check(name="platform.toml and projects.toml", is_ok=True, detail=detail))
    except (ValueError, KeyError, OSError) as error:
        fix = f"See {SETUP_GUIDE}."
        checks.append(Check(name="platform.toml and projects.toml", is_ok=False, detail=str(error), fix=fix))
    try:
        settings = load_settings()
        detail = f"board {settings.board.engine}, forge {settings.forge.engine}, chat {settings.chat.engine}"
        checks.append(Check(name="Engines", is_ok=True, detail=f"{detail}, checks {settings.checks}"))
    except (ValueError, KeyError, OSError) as error:
        fix = "Check [engines] in platform.toml, and the secrets in .env."
        checks.append(Check(name="Engines", is_ok=False, detail=str(error), fix=fix))

    # The tools, the projects, then what needs the network
    checks += check_tools(settings, registry, run=run_command)
    if registry is not None:
        checks += check_projects(None if is_offline else settings, registry)
    if not is_offline and settings is not None:
        checks += check_forge_and_board(settings)
        if settings.chat.engine == ENGINE_DISCORD:
            checks += check_discord(settings.chat.options.get(OPTION_TOKEN))
    if not is_offline and registry is not None:
        checks += check_model_server(registry)

    # Return output
    return checks


# ------------------------------------
# --- Main
# ------------------------------------

# Define main entry point
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Entry point for the doctor command: run every check, print the results, and exit 1 if any failed.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """

    # Parse arguments
    parser = argparse.ArgumentParser(prog="doctor", description="Check this machine is ready to run the platform.")
    parser.add_argument("--offline", action="store_true", help="Skip the checks that need the network.")
    arguments = parser.parse_args(arguments_line)

    # Run and print the checks
    checks = run_checks(is_offline=arguments.offline)
    for check in checks:
        print(format_check(check))
    n_failed = len([check for check in checks if not check.is_ok])
    guide = f" See {SETUP_GUIDE}." if n_failed > 0 else ""
    print(f"\n{len(checks) - n_failed} passed, {n_failed} to fix.{guide}")
    raise SystemExit(1 if n_failed > 0 else 0)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs offline, on a memory board and forge."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    from simplesoftwarefactory.projects import Member, Project
    from simplesoftwarefactory.registry import DispatcherSettings, ProjectEntry, Registry
    from simplesoftwarefactory.settings import Settings
    from simplesoftwarefactory.board.engines.memory import OPTION_STORE, MemoryBoard
    from simplesoftwarefactory.forge.engines.memory import MemoryForge
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE as OPTION_FORGE_STORE
    from simplesoftwarefactory.datatypes.cards import BoardSource
    from simplesoftwarefactory.datatypes.messages import ChatSource
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

    # A failed check carries its fix; a passing one doesn't show it
    bad = Check(name="gh", is_ok=False, detail="not found", fix="Install it.")
    assert format_check(bad) == "BAD  gh: not found\n       Fix: Install it."
    assert format_check(Check(name="gh", is_ok=True, detail="/bin/gh", fix="x")) == "ok   gh: /bin/gh"

    # A command that can't run is a failed result, not an exception
    assert run_command(["definitely-not-a-command-xyz"]).returncode == 1

    # A platform with one worker on each agent tool
    dispatcher = DispatcherSettings(
        timezone="UTC",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    def make_registry(folder: Path, repo: str | None) -> Registry:
        entry = ProjectEntry(
            project=Project(name="Garden", folder=folder, board_number=1, owner="Ada", repo=repo, branch="develop"),
            active=True,
            daily_cap=1,
            manager=Member(name="Gardener", agent=AGENT_CLAUDE_CODE),
            workers=[Member(name="Sprout", agent=AGENT_QWEN_CODE)],
        )
        return Registry(dispatcher=dispatcher, entries=[entry], owner="Ada")
    def make_settings(forge_engine: str, checks: str, **forge_options: object) -> Settings:
        settings = Settings(
            board=BoardSource(engine="memory", options={OPTION_STORE: MemoryBoard(title="Plans")}),
            forge=ForgeSource(engine=forge_engine, options=dict(forge_options)),
            chat=ChatSource(engine="memory"),
            checks=checks,
        )
        return settings

    # The tools follow the engines: two GitHub logins need gh and docker checks need Docker; one login needs neither
    registry = make_registry(Path("/nonexistent/garden"), None)
    two_logins = make_settings(ENGINE_GITHUB, ENGINE_DOCKER)
    one_login = make_settings(ENGINE_GITHUB, "local", single_login=True)
    assert [tool for tool, _ in list_tools(two_logins, registry)] == ["git", "gh", "claude", "qwen", "docker"]
    assert [tool for tool, _ in list_tools(one_login, registry)] == ["git", "claude", "qwen"]
    assert [tool for tool, _ in list_tools(None, None)] == ["git"]

    # The tool checks use the finder and the runner they are given, on any system
    calls: List[List[str]] = []
    def run_recorded(arguments: List[str]) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        return subprocess.CompletedProcess(args=arguments, returncode=0, stdout="ok\n", stderr="")
    def find(tool: str) -> str | None:
        return None if tool == "qwen" else f"/bin/{tool}"
    checks = check_tools(two_logins, registry, run=run_recorded, find=find, system="Windows")
    assert [check.name for check in checks] == [
        "git", "gh", "claude", "qwen", "docker", "Docker daemon", "gh login", "Scheduler",
    ]
    assert [check.name for check in checks if not check.is_ok] == ["qwen"]
    assert "no systemd user services on Windows" in checks[-1].detail and ["systemctl"] not in [c[:1] for c in calls]
    assert "systemd user services (" in check_tools(None, None, run=run_recorded, find=find, system="Linux")[-1].detail

    # A project needs a folder, a repo that can be named, and write access
    store = MemoryForge(permission_by_repo={"ada/garden": Permission.READ})
    memory = make_settings("memory", "local", **{OPTION_FORGE_STORE: store})
    missing = check_projects(None, registry)
    assert len(missing) == 1 and not missing[0].is_ok and "doesn't exist" in missing[0].detail
    with tempfile.TemporaryDirectory() as folder_text:
        unnamed = check_projects(None, make_registry(Path(folder_text), None))[0]
        assert not unnamed.is_ok and 'Add `repo = "owner/name"`' in unnamed.fix
        named = make_registry(Path(folder_text), "ada/garden")
        assert check_projects(None, named)[0].detail == "ada/garden, branch develop"
        read_only = check_projects(memory, named)[0]
        assert not read_only.is_ok and read_only.detail == "ada/garden, branch develop, read access"
        assert "grant-access --repo ada/garden" in read_only.fix

    # The forge's account and the board are checked through their engines
    names = [(check.name, check.is_ok, check.detail) for check in check_forge_and_board(memory)]
    assert names == [("Forge account", True, "bot on memory"), ("Board", True, '"Plans" on memory, 0 cards')]
    broken = make_settings("memory", "local")
    assert [check.is_ok for check in check_forge_and_board(broken)] == [False, True]

    # A GitHub token: missing scopes are named, and the owner's own account is refused unless it is the only login
    def get_user(url: str, **options: object) -> SimpleNamespace:
        headers = {"X-OAuth-Scopes": "repo, project"}
        return SimpleNamespace(status_code=200, json=lambda: {"login": "Ada"}, headers=headers)
    owner_token = make_settings(ENGINE_GITHUB, "local", token="t", board_owner="ada")
    found = check_github_token(owner_token, get=get_user)
    assert [(check.name, check.is_ok) for check in found] == [("Token scopes", False), ("Platform account", False)]
    assert "workflow" in found[0].fix and "single_login = true" in found[1].fix
    single = make_settings(ENGINE_GITHUB, "local", token="t", board_owner="ada", single_login=True)
    assert [check.name for check in check_github_token(single, get=get_user)] == ["Token scopes"]

    # Without a model server there is nothing to check
    assert check_model_server(registry) == []

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
