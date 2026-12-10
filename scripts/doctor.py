# Documentation
"""
Doctor

Checks that this machine is ready to run the platform, and says how to fix each problem:
the config folder, the tools it runs (git, gh, Claude Code, Docker, systemd, Qwen Code when a
member uses it), the bot's GitHub token and the board, the Discord bot, each project's folder
and the bot's access to its repo, and the local model server. It only reads: nothing is changed.

Usage:
    python scripts/doctor.py           # every check; exits 1 if any fails
    python scripts/doctor.py --offline # skip the checks that call GitHub, Discord or the model
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, List
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.settings import Settings

# Regular imports
import shutil
import argparse
import platform
import subprocess
from dataclasses import dataclass

# Third-party imports
import requests
from dotenv import dotenv_values

# Local imports
from simplesoftwarefactory.settings import CONFIG_DIR, CONFIG_VARIABLE, ENV_DISCORD_BOT_TOKEN
from simplesoftwarefactory.settings import ENV_PATH, PLATFORM_PATH, PROJECTS_PATH, load_settings
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.projects import AGENT_QWEN_CODE
from simplesoftwarefactory.board.engines.github_projects.api import load_board
from simplesoftwarefactory.git_sync import get_github_repo
from simplesoftwarefactory.repo_access import get_bot_permission


# ------------------------------------
# --- Constants
# ------------------------------------

# Where to read more
SETUP_GUIDE = "docs/setup.md"

# The token scopes the bot needs: repos and pull requests, the board, and the review workflow file
REQUIRED_SCOPES = ("repo", "project", "workflow")

# Discord's API
DISCORD_API = "https://discord.com/api/v10"

# Seconds to wait on any web request
TIMEOUT = 15


# ------------------------------------
# --- Data structures
# ------------------------------------

# One check's result
@dataclass(frozen=True)
class Check:
    """
    The result of one check.

    Parameters
    ----------
    name : str
        What was checked.
    ok : bool
        Whether it passed.
    detail : str
        What was found.
    fix : str
        How to fix it, when it failed.
    """

    name   : str
    ok     : bool
    detail : str
    fix    : str = ""


# ------------------------------------
# --- Checks
# ------------------------------------

# The config folder's files
def check_config() -> List[Check]:
    """Check the config folder and its three files, without loading them."""
    checks = []
    where = f"{CONFIG_DIR} (set {CONFIG_VARIABLE} to use another folder)"
    if not CONFIG_DIR.is_dir():
        return [Check(name="Config folder", ok=False, detail=f"{where} doesn't exist",
                      fix="Run `python scripts/setup.py` to make it.")]
    checks.append(Check(name="Config folder", ok=True, detail=where))
    for path, fix in ((PLATFORM_PATH, "Run `python scripts/setup.py`, or copy config.example/."),
                      (PROJECTS_PATH, "Optional until the first project: scripts/new_project.py "
                                      "makes it."),
                      (ENV_PATH, "Copy config.example/.env.example to it and fill it in.")):
        if path.is_file():
            checks.append(Check(name=path.name, ok=True, detail="found"))
        else:
            checks.append(Check(name=path.name, ok=path == PROJECTS_PATH,
                                detail=f"{path} is missing", fix=fix))
    if ENV_PATH.is_file() and ENV_PATH.stat().st_mode & 0o077:
        checks.append(Check(name=".env permissions", ok=False,
                            detail="readable by other users",
                            fix=f"chmod 600 {ENV_PATH}"))
    return checks


# The tools the platform runs
def check_tools(registry: Registry | None, run: Callable[..., subprocess.CompletedProcess[str]]
                ) -> List[Check]:
    """Check each command-line tool is installed and, where it matters, working."""
    checks = []
    tools = [("git", "Install git."),
             ("gh", "Install the GitHub CLI and run `gh auth login` as yourself (the owner)."),
             ("claude", "Install Claude Code (https://claude.com/claude-code) and log in."),
             ("docker", "Install Docker and add your user to the docker group.")]
    members = [] if registry is None else [member for entry in registry.entries
                                           for member in [entry.manager, *entry.workers]]
    if any(member.agent == AGENT_QWEN_CODE and member.account is not None
           and member.account.url is None for member in members):
        tools.append(("qwen", "Install Qwen Code (`npm install -g @qwen-code/qwen-code`) for "
                              "your Qwen Code members' accounts."))
    for tool, fix in tools:
        path = shutil.which(tool)
        checks.append(Check(name=tool, ok=path is not None, detail=path or "not found", fix=fix))
    if shutil.which("docker") is not None:
        info = run(["docker", "info", "--format", "{{.ServerVersion}}"])
        checks.append(Check(name="Docker daemon", ok=info.returncode == 0,
                            detail=info.stdout.strip() or info.stderr.strip()[:200],
                            fix="Start Docker, and make sure your user can run `docker info` "
                                "without sudo."))
    if shutil.which("gh") is not None:
        login = run(["gh", "api", "user", "--jq", ".login"])
        checks.append(Check(name="gh login", ok=login.returncode == 0,
                            detail=login.stdout.strip() or login.stderr.strip()[:200],
                            fix="Run `gh auth login` as yourself (the owner, not the bot)."))
    if platform.system() == "Linux":
        systemd = run(["systemctl", "--user", "is-system-running"])
        checks.append(Check(name="systemd user services", ok=systemd.stdout.strip() != "",
                            detail=systemd.stdout.strip() or "unavailable",
                            fix="The services need systemd user services (`systemctl --user`)."))
    else:
        checks.append(Check(name="systemd user services", ok=False,
                            detail=f"{platform.system()} has none",
                            fix="The always-on services need Linux; elsewhere run "
                                "`scripts/dispatch.py` and `scripts/discord_bridge.py` by hand."))
    return checks


# The bot's GitHub token and the board
def check_github(settings: Settings, registry: Registry) -> List[Check]:
    """Check the bot's token, its scopes, and that the board loads with the fields it needs."""
    checks = []
    response = requests.get("https://api.github.com/user", timeout=TIMEOUT,
                            headers={"Authorization": f"Bearer {settings.github_token}"})
    if response.status_code != 200:
        return [Check(name="Bot token", ok=False, detail=f"GitHub answered {response.status_code}",
                      fix="Make a classic token on the bot's account with the repo, project and "
                          "workflow scopes, and put it in .env as GITHUB_TOKEN.")]
    login = response.json().get("login", "?")
    scopes = [scope.strip() for scope in response.headers.get("X-OAuth-Scopes", "").split(",")]
    missing = [scope for scope in REQUIRED_SCOPES if scope not in scopes]
    checks.append(Check(name="Bot token", ok=len(missing) == 0,
                        detail=f"{login}, scopes: {', '.join(scope for scope in scopes if scope)}",
                        fix=f"Give the token the {' and '.join(missing)} scope(s)."))
    if login.lower() == settings.board_owner.lower():
        checks.append(Check(name="Bot account", ok=False, detail=f"{login} is the board's owner",
                            fix="Use a separate GitHub account for the bot, so agents never act "
                                "as you."))
    try:
        board = load_board(settings=settings, board_number=registry.board_number)
        checks.append(Check(name="Board", ok=True,
                            detail=f"{settings.board_owner}'s #{registry.board_number}, "
                                   f"\"{board.schema.title}\", {len(board.cards)} cards"))
    except Exception as error:
        checks.append(Check(name="Board", ok=False, detail=str(error)[:300],
                            fix=f"Check [github] in platform.toml, that the bot can edit the "
                                f"board, and that it has a text field named \"Done when\" "
                                f"({SETUP_GUIDE})."))
    return checks


# The Discord bot
def check_discord(token: str | None) -> List[Check]:
    """Check the Discord bot's token and that it is in exactly one server."""
    if not token:
        return [Check(name="Discord bot", ok=False, detail="DISCORD_BOT_TOKEN is empty",
                      fix="Make a bot in Discord's Developer Portal and put its token in .env.")]
    headers = {"Authorization": f"Bot {token}"}
    me = requests.get(f"{DISCORD_API}/users/@me", headers=headers, timeout=TIMEOUT)
    if me.status_code != 200:
        return [Check(name="Discord bot", ok=False, detail=f"Discord answered {me.status_code}",
                      fix="Reset the bot's token in the Developer Portal and update .env.")]
    guilds = requests.get(f"{DISCORD_API}/users/@me/guilds", headers=headers, timeout=TIMEOUT)
    count = len(guilds.json()) if guilds.status_code == 200 else 0
    return [Check(name="Discord bot", ok=True, detail=me.json().get("username", "?")),
            Check(name="Discord server", ok=count == 1, detail=f"in {count} server(s)",
                  fix="Invite the bot to exactly one private server, with the permissions in "
                      f"{SETUP_GUIDE} (step 3).")]


# Each project's folder and the bot's access to its repo
def check_projects(settings: Settings | None, registry: Registry) -> List[Check]:
    """Check every active project's folder is a GitHub checkout the bot can write to."""
    checks = []
    for entry in registry.entries:
        if not entry.active:
            continue
        folder = entry.project.folder
        repo = get_github_repo(folder=folder) if folder.is_dir() else None
        if repo is None:
            checks.append(Check(name=entry.project.name, ok=False,
                                detail=f"{folder} is not a checkout of a GitHub repo",
                                fix="Clone the project's repo there, or fix `folder` in "
                                    "projects.toml."))
            continue
        if settings is None:
            checks.append(Check(name=entry.project.name, ok=True, detail=repo))
            continue
        permission = get_bot_permission(settings=settings, repo=repo)
        checks.append(Check(name=entry.project.name, ok=permission == "write",
                            detail=f"{repo}, bot has {permission}",
                            fix=f"Invite the bot to {repo} with Write "
                                f"(`python scripts/grant_access.py --repo {repo}`)."))
    return checks


# The local model server
def check_model_server(registry: Registry) -> List[Check]:
    """Check the local model server, if platform.toml has one, answers."""
    server = registry.model_server
    if server is None:
        return []
    if not (server.model_dir.expanduser() / server.model_file).is_file():
        return [Check(name="Model file", ok=False,
                      detail=f"{server.model_dir}/{server.model_file} is missing",
                      fix="Download the model file there before installing the services.")]
    try:
        response = requests.get(f"{server.get_host_url()}/models", timeout=TIMEOUT)
        ok, detail = response.status_code == 200, f"{server.get_host_url()} answered"
    except requests.RequestException as error:
        ok, detail = False, f"{server.get_host_url()}: {type(error).__name__}"
    return [Check(name="Model server", ok=ok, detail=detail,
                  fix="Run `python scripts/install_services.py`, then see `journalctl --user "
                      "-u ssf-local-model`.")]


# ------------------------------------
# --- Functions
# ------------------------------------

# Run a command, capturing its output
def run_command(arguments: List[str]) -> subprocess.CompletedProcess[str]:
    """Run a command and return its result, never raising for a missing tool or failure."""
    try:
        return subprocess.run(arguments, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args=arguments, returncode=1, stdout="",
                                           stderr=str(error))


# Format one check for the terminal
def format_check(check: Check) -> str:
    """Return a check as a line, with its fix on the next line when it failed."""
    line = f"{'ok ' if check.ok else 'BAD'}  {check.name}: {check.detail}"
    if not check.ok and check.fix:
        line += f"\n       Fix: {check.fix}"
    return line


# Run every check
def run_checks(*, offline: bool) -> List[Check]:
    """Run the checks in order, skipping those that need what an earlier one found broken."""

    # The config folder, then what it says
    checks = check_config()
    registry = settings = None
    try:
        registry = load_registry()
        checks.append(Check(name="platform.toml and projects.toml", ok=True,
                            detail=f"owner {registry.owner}, {len(registry.entries)} project(s)"))
    except Exception as error:
        checks.append(Check(name="platform.toml and projects.toml", ok=False, detail=str(error),
                            fix=f"See config.example/ and {SETUP_GUIDE}."))
    try:
        settings = load_settings()
        checks.append(Check(name=".env contents", ok=True, detail="GITHUB_TOKEN set"))
    except Exception as error:
        checks.append(Check(name=".env contents", ok=False, detail=str(error),
                            fix="Fill in config.example/.env.example's variables in .env."))

    # The tools, then the services
    checks += check_tools(registry=registry, run=run_command)
    if registry is not None:
        checks += check_projects(settings=None if offline else settings, registry=registry)
    if not offline:
        if settings is not None and registry is not None:
            checks += check_github(settings=settings, registry=registry)
        environment = dotenv_values(ENV_PATH) if ENV_PATH.is_file() else {}
        checks += check_discord(token=environment.get(ENV_DISCORD_BOT_TOKEN))
        if registry is not None:
            checks += check_model_server(registry=registry)

    # Return output
    return checks


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main() -> None:
    """Run every check and print the results."""
    parser = argparse.ArgumentParser(description="Check this machine is ready to run the "
                                                 "platform.")
    parser.add_argument("--offline", action="store_true",
                        help="Skip the checks that call GitHub, Discord or the model server.")
    arguments = parser.parse_args()
    checks = run_checks(offline=arguments.offline)
    for check in checks:
        print(format_check(check))
    failed = [check for check in checks if not check.ok]
    print(f"\n{len(checks) - len(failed)} passed, {len(failed)} to fix."
          + (f" See {SETUP_GUIDE}." if failed else ""))
    raise SystemExit(1 if failed else 0)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs offline."""

    # A failed check carries its fix; a passing one doesn't show it
    bad = Check(name="gh", ok=False, detail="not found", fix="Install it.")
    assert format_check(bad) == "BAD  gh: not found\n       Fix: Install it."
    assert format_check(Check(name="gh", ok=True, detail="/bin/gh", fix="x")) == "ok   gh: /bin/gh"

    # A command that can't run is a failed result, not an exception
    assert run_command(["definitely-not-a-command-xyz"]).returncode == 1

    # The tool checks use the runner they are given
    calls: List[List[str]] = []
    def fake_run(arguments: List[str]) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        return subprocess.CompletedProcess(args=arguments, returncode=0, stdout="ok\n", stderr="")
    names = [check.name for check in check_tools(registry=None, run=fake_run)]
    assert names[:4] == ["git", "gh", "claude", "docker"] and "systemd user services" in names

    # A project whose folder isn't a checkout is reported with a fix
    from simplesoftwarefactory.registry import parse_registry
    registry_test = parse_registry(document={
        "owner": "Ada", "github": {"board_owner": "ada-lovelace", "board": 1},
        "dispatcher": {"timezone": "UTC", "start_hour": 7, "end_hour": 21,
                       "run_time_limit_minutes": 180, "stall_hours": 6,
                       "max_concurrent_runs": 1},
        "projects": [{"name": "Garden", "folder": "/nonexistent/garden", "active": True,
                      "daily_cap": 1}]})
    project_checks = check_projects(settings=None, registry=registry_test)
    assert len(project_checks) == 1 and not project_checks[0].ok
    assert check_model_server(registry=registry_test) == []

    # Done
    print(f"All tests passed for {__file__}")
    return


# Run main when executed directly
if __name__ == "__main__":
    main()
