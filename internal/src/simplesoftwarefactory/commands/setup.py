# Documentation
"""
Setup

Makes the config folder by asking a few questions: platform.toml (you, the board, working hours, whether there is an
overseer), an empty projects.toml, and .env with the platform's tokens (readable only by you). It asks for the default
tools (a GitHub board and repos, Discord for chat); to use others, edit platform.toml's [engines] afterwards, as
config.example/platform.toml shows. It never overwrites an existing platform.toml or .env: edit those by hand. With a
yes to the last question, the folder becomes a git repo of its own (.env kept out of it), so its history is kept and
the platform commits its own edits there.

The folder is `config/` beside the code in a clone, the per-user config folder when installed as a package, or the
one SSF_CONFIG names (folders.py). See docs/setup.md for what to make first (the platform's GitHub account and
token, the board, the chat bot).

Usage:
    python -m simplesoftwarefactory.commands.setup
    python -m simplesoftwarefactory.commands.doctor           # then check everything
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, Dict, Sequence

# Regular imports
import os
import getpass
import tomllib
import argparse
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Local imports
from simplesoftwarefactory.folders import CONFIG_DIR, CONFIG_VARIABLE


# ------------------------------------
# --- Constants
# ------------------------------------

# The files it writes
PLATFORM_NAME  = "platform.toml"
PROJECTS_NAME  = "projects.toml"
ENV_NAME       = ".env"
GITIGNORE_NAME = ".gitignore"

# platform.toml, filled in from the answers
PLATFORM_TEMPLATE = """\
# The platform's settings. Every key is explained in
# https://github.com/jsbryaniv/SimpleSoftwareFactory/blob/main/config.example/platform.toml

owner = "{owner}"                    # How agents name you
{overseer}
[github]
board_owner = "{board_owner}"        # The GitHub login that owns the board and the repos
{board}
[dispatcher]
timezone = "{timezone}"
start_hour = {start_hour}  # Cards are worked from here ...
end_hour = {end_hour}  # ... until here (messages are answered at any hour)
run_time_limit_minutes = 180         # Safety net: a run still going is stopped and resumed later
stall_hours = 6                      # An In Progress card with no run this long is reported
max_concurrent_runs = 1              # Most workers running at once, across all projects
"""

# The board's line, when the board is a GitHub Projects one
BOARD_LINE = "board = {board}                      # The board's number\n"

# The overseer's line, when there is one
OVERSEER_LINE = ('overseer = { name = "Overseer" }   '
                 '# Above every project\'s manager, in #overseer\n')

# projects.toml before the first project
PROJECTS_TEMPLATE = """\
# The projects the platform runs. The new-project command adds them; every key is explained in
# https://github.com/jsbryaniv/SimpleSoftwareFactory/blob/main/config.example/projects.toml
"""

# .env, filled in from the answers
ENV_TEMPLATE = """\
# Secrets only: never commit this file.
GITHUB_TOKEN={github_token}
"""

# The chat bot's line in .env, when Discord is the chat
ENV_DISCORD_LINE = "DISCORD_BOT_TOKEN={discord_token}\n"


# ------------------------------------
# --- Functions
# ------------------------------------

# This machine's time zone
def detect_timezone() -> str:
    """Return this machine's IANA time zone name, or "UTC" if it can't be told."""
    name = os.environ.get("TZ", "")
    if name == "":
        localtime = Path("/etc/localtime")
        if localtime.is_symlink():
            name = str(localtime.resolve()).split("zoneinfo/")[-1]
    try:
        ZoneInfo(name)
        return name
    except (ZoneInfoNotFoundError, ValueError):
        return "UTC"


# Build platform.toml's text
def build_platform(answers: Dict[str, str]) -> str:
    """Return platform.toml for the answers, checking it reads back."""
    text = PLATFORM_TEMPLATE.format(
        owner=answers["owner"].replace('"', ""),
        overseer=OVERSEER_LINE if answers["overseer"] == "y" else "",
        board_owner=answers["board_owner"],
        board=BOARD_LINE.format(board=int(answers["board"])) if answers["board"] != "" else "",
        timezone=answers["timezone"],
        start_hour=int(answers["start_hour"]),
        end_hour=int(answers["end_hour"]),
    )
    tomllib.loads(text)
    return text


# Ask one question
def ask(
        question: str,
        default: str = "",
        *,
        is_secret: bool = False,
        is_optional: bool = False,
        read: Callable[[str], str] = input,
    ) -> str:
    """
    Ask until there is an answer.

    --- Arguments ---
    question
        What to ask.
    default
        The answer when nothing is typed. Empty means there is none.
    is_secret
        Whether to hide what is typed.
    is_optional
        Whether an empty answer is accepted.
    read
        Reads a visible answer. Replaced in tests.
    --- Returns ---
        The answer, stripped.
    """
    prompt = f"{question}{f' [{default}]' if default else ''}: "
    while True:
        answer = (getpass.getpass(prompt) if is_secret else read(prompt)).strip()
        if answer == "" and default != "":
            return default
        if answer != "" or is_optional:
            return answer


# The owner's GitHub login, if gh is logged in
def get_gh_login() -> str:
    """Return the login gh is signed in as, or "" if it isn't."""
    try:
        result = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except OSError:
        return ""


# Write the folder's files
def write_config(folder: Path, answers: Dict[str, str], *, should_use_git: bool) -> None:
    """Write platform.toml, projects.toml and .env (mode 600) into the folder, and make it a git
    repo if asked. Refuses to overwrite platform.toml or .env."""
    for name in (PLATFORM_NAME, ENV_NAME):
        if (folder / name).exists():
            raise SystemExit(f"{folder / name} already exists; edit it by hand.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PLATFORM_NAME).write_text(build_platform(answers=answers))
    if not (folder / PROJECTS_NAME).exists():
        (folder / PROJECTS_NAME).write_text(PROJECTS_TEMPLATE)
    env_path = folder / ENV_NAME
    env_path.touch(mode=0o600)
    env_path.chmod(0o600)
    env_text = ENV_TEMPLATE.format(github_token=answers["github_token"])
    if answers["discord_token"] != "":
        env_text += ENV_DISCORD_LINE.format(discord_token=answers["discord_token"])
    env_path.write_text(env_text)
    (folder / GITIGNORE_NAME).write_text(f"{ENV_NAME}\n")
    if should_use_git and not (folder / ".git").exists():
        for arguments in (["init", "-q"], ["add", PLATFORM_NAME, PROJECTS_NAME, GITIGNORE_NAME],
                          ["commit", "-q", "-m", "Platform config"]):
            subprocess.run(["git", *arguments], cwd=folder, check=True)


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Ask the questions and write the config folder.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """
    argparse.ArgumentParser(prog="setup", description="Make the platform's config folder.").parse_args(arguments_line)
    print(f"Config folder: {CONFIG_DIR} (set {CONFIG_VARIABLE} first to use another).\n")
    answers = {
        "owner": ask("Your name, as the agents should call you"),
        "board_owner": ask("Your GitHub login (owner of the board and the repos)", get_gh_login()),
        "board": ask("The GitHub board's number, from .../projects/N (empty for another board)", is_optional=True),
        "timezone": ask("Your time zone", detect_timezone()),
        "start_hour": ask("Work on cards from (hour, 0-23)", "7"),
        "end_hour": ask("... until (hour, 1-24)", "21"),
        "overseer": ask("An overseer above the project managers? (y/n)", "y").lower()[:1],
        "github_token": ask("The platform's GitHub token (repo, project, workflow scopes)", is_secret=True),
        "discord_token": ask(
            "The Discord bot's token (empty if the chat is not Discord)",
            is_secret=True,
            is_optional=True,
        ),
    }
    should_use_git = ask("Keep the config folder's history in git? (y/n)", "y").lower().startswith("y")
    write_config(folder=CONFIG_DIR, answers=answers, should_use_git=should_use_git)
    print(f"\nWrote {CONFIG_DIR}. Next: python -m simplesoftwarefactory.commands.doctor")


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Writes only to a temporary folder."""

    # Imports
    import tempfile
    from simplesoftwarefactory.registry import merge_config, parse_registry

    # The answers make a platform.toml the registry accepts
    answers = {"owner": "Ada", "board_owner": "ada-lovelace", "board": "3",
               "timezone": "America/New_York", "start_hour": "8", "end_hour": "20",
               "overseer": "y", "github_token": "ghp_x", "discord_token": "d_x"}
    platform = tomllib.loads(build_platform(answers=answers))
    registry = parse_registry(document=merge_config(platform=platform, projects={}))
    assert registry.owner == "Ada" and registry.board_number == 3 and registry.overseer is not None
    assert registry.dispatcher.start_hour == 8 and registry.entries == []
    no_overseer = tomllib.loads(build_platform(answers={**answers, "overseer": "n"}))
    assert "overseer" not in no_overseer
    assert "board" not in tomllib.loads(build_platform(answers={**answers, "board": ""}))["github"]

    # A default is taken on an empty answer; an empty answer without one is asked again
    replies = iter(["", "", "Ada"])
    assert ask("Board", "7", read=lambda prompt: next(replies)) == "7"
    assert ask("Name", read=lambda prompt: next(replies)) == "Ada"
    assert ask("Token", is_optional=True, read=lambda prompt: "") == ""

    # The folder gets its files, .env private and kept out of git; nothing is overwritten
    identity = {"GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.com",
                "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "ada@example.com"}
    saved = {name: os.environ.get(name) for name in identity}
    os.environ.update(identity)
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "config"
        write_config(folder=folder, answers=answers, should_use_git=True)
        assert (folder / ENV_NAME).stat().st_mode & 0o777 == 0o600
        assert "GITHUB_TOKEN=ghp_x" in (folder / ENV_NAME).read_text()
        assert "DISCORD_BOT_TOKEN=d_x" in (folder / ENV_NAME).read_text()
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=folder,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        assert sorted(tracked) == [GITIGNORE_NAME, PLATFORM_NAME, PROJECTS_NAME]
        try:
            write_config(folder=folder, answers=answers, should_use_git=False)
            raise AssertionError("Expected an existing platform.toml to be refused")
        except SystemExit as error:
            assert "already exists" in str(error)
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    # The time zone is always a real one
    ZoneInfo(detect_timezone())

    # Done
    print(f"All tests passed for {__file__}")
    return


# Run main when executed directly
if __name__ == "__main__":
    main()
