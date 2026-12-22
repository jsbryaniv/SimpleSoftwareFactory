# Documentation
"""
Setup

Makes this machine's config by asking a few questions: config.toml (you, where the cards and the chat are, working
hours) and, beside it, .env with the platform's tokens (readable only by you). It offers the tools that need nothing
else installed first, a board and a chat page the platform serves itself, and GitHub's board or Discord for those who
want them. It never overwrites an existing config.toml or .env: edit those by hand. With a yes to the last question,
the config's folder becomes a git repo of its own (.env kept out of it), so its history is kept and the platform
commits its own edits there.

The config is the per-user one, or the file `simplesf --config` or SIMPLESF_CONFIG names (folders.py). A config that
is not the default one also gets a state folder of its own beside it.

Usage:
    simplesf setup         # answer the questions
    simplesf doctor        # then check everything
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
from simplesoftwarefactory.folders import CONFIG_PATH, CONFIG_VARIABLE, DEFAULT_CONFIG_PATH, ENV_FILE
from simplesoftwarefactory.folders import STATE_KEY, STATE_NAME


# ------------------------------------
# --- Constants
# ------------------------------------

# The file it writes beside the config so its folder can be a git repo
GITIGNORE_NAME = ".gitignore"

# config.toml, filled in from the answers
CONFIG_TEMPLATE = """\
# This machine's settings for SimpleSoftwareFactory. Every key is explained in
# https://github.com/jsbryaniv/SimpleSoftwareFactory/blob/main/config.example/config.toml
{state}
version = 1
owner = "{owner}"                    # How agents name you
{overseer}
[engines]
board = "{board_engine}"
chat = "{chat_engine}"

[github]
board_owner = "{board_owner}"        # The GitHub login that owns the repos
{board}{single_login}
[dispatcher]
timezone = "{timezone}"
start_hour = {start_hour}  # Cards are worked from here ...
end_hour = {end_hour}  # ... until here (messages are answered at any hour)
run_time_limit_minutes = 180         # Safety net: a run still going is stopped and resumed later
stall_hours = 6                      # An In Progress card with no run this long is reported
max_concurrent_runs = 1              # Most workers running at once, across all projects

# The projects this machine runs. `simplesf init`, `simplesf add` and `simplesf new-project` add them below.
"""

# The line that gives a config other than the default one its own state folder
STATE_LINE = f'{STATE_KEY} = "{STATE_NAME}"                  # This config\'s own state, beside it\n'

# The board's line, when the board is a GitHub Projects one
BOARD_LINE = "board = {board}                      # The board's number\n"

# The line for a platform that acts as the owner, with no GitHub account of its own
SINGLE_LOGIN_LINE = "single_login = true                  # The token is your own: there is no second account\n"

# The overseer's line, when there is one
OVERSEER_LINE = 'overseer = {{ name = "Overseer" }}   # Above every project\'s manager\n'

# The answers that choose each tool, and the engine each stands for
BOARDS = {"web": "web", "github": "github_projects"}
CHATS  = {"web": "web", "discord": "discord"}

# .env, filled in from the answers
ENV_HEADER      = "# Secrets only: never commit this file.\n"
ENV_GITHUB_LINE = "GITHUB_TOKEN={github_token}\n"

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


# Build config.toml's text
def build_config(answers: Dict[str, str], *, is_default: bool = True) -> str:
    """Return config.toml for the answers, checking it reads back. A config that is not the default one names its
    own state folder."""
    text = CONFIG_TEMPLATE.format(
        state="" if is_default else STATE_LINE,
        owner=answers["owner"].replace('"', ""),
        overseer=OVERSEER_LINE.format() if answers["overseer"] == "y" else "",
        board_engine=BOARDS[answers["board_engine"]],
        chat_engine=CHATS[answers["chat_engine"]],
        board_owner=answers["board_owner"],
        board=BOARD_LINE.format(board=int(answers["board"])) if answers["board"] != "" else "",
        single_login=SINGLE_LOGIN_LINE if answers["own_account"] != "y" else "",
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


# Ask one question with a fixed set of answers
def ask_choice(question: str, choices: Sequence[str], *, read: Callable[[str], str] = input) -> str:
    """
    Ask until the answer is one of the choices. The first choice is the default.

    --- Arguments ---
    question
        What to ask.
    choices
        The answers accepted.
    read
        Reads a visible answer. Replaced in tests.
    --- Returns ---
        The choice made.
    """
    while True:
        answer = ask(f"{question} ({'/'.join(choices)})", choices[0], read=read).lower()
        if answer in choices:
            return answer


# Write the config and the files beside it
def write_config(
    config_path: Path,
    answers: Dict[str, str],
    *,
    should_use_git: bool,
    is_default: bool = True,
) -> None:
    """Write config.toml and, beside it, .env (mode 600) when there is a token to keep, and make the folder a git
    repo if asked. Refuses to overwrite config.toml or .env."""
    folder = config_path.parent
    env_path = folder / ENV_FILE
    for path in (config_path, env_path):
        if path.exists():
            raise SystemExit(f"{path} already exists; edit it by hand.")
    folder.mkdir(parents=True, exist_ok=True)
    config_path.write_text(build_config(answers=answers, is_default=is_default))
    env_text = ""
    if answers["github_token"] != "":
        env_text += ENV_GITHUB_LINE.format(github_token=answers["github_token"])
    if answers["discord_token"] != "":
        env_text += ENV_DISCORD_LINE.format(discord_token=answers["discord_token"])
    if env_text != "":
        env_path.touch(mode=0o600)
        env_path.chmod(0o600)
        env_path.write_text(ENV_HEADER + env_text)
    (folder / GITIGNORE_NAME).write_text(f"{ENV_FILE}\n{STATE_NAME}/\n")
    if should_use_git and not (folder / ".git").exists():
        for arguments in (["init", "-q"], ["add", config_path.name, GITIGNORE_NAME],
                          ["commit", "-q", "-m", "Platform config"]):
            subprocess.run(["git", *arguments], cwd=folder, check=True)


# Ask everything and write the config
def run_setup(config_path: Path = CONFIG_PATH, *, read: Callable[[str], str] = input) -> None:
    """
    Ask the questions and write the config.

    --- Arguments ---
    config_path
        The config file to make.
    read
        Reads a visible answer. Replaced in tests.
    """

    # Where the cards and the chat are
    print(f"Config: {config_path} (`simplesf --config FILE` or {CONFIG_VARIABLE} names another).\n")
    answers = {"owner": ask("Your name, as the agents should call you", read=read)}
    print("\nThe platform can serve its own board and chat pages, which need nothing else set up.")
    answers["board_engine"] = ask_choice("Where are the cards kept?", list(BOARDS), read=read)
    answers["chat_engine"] = ask_choice("Where do you talk to the agents?", list(CHATS), read=read)

    # GitHub, where the code is
    print("\nThe code is on GitHub. The platform can act as you, or as a second GitHub account of its own.")
    answers["board_owner"] = ask("Your GitHub login (owner of the repos)", get_gh_login(), read=read)
    answers["board"] = ""
    if answers["board_engine"] == "github":
        answers["board"] = ask("The GitHub board's number, from .../projects/N", read=read)
    own_account = ask("Does the platform have a GitHub account of its own? (y/n)", "n", read=read)
    answers["own_account"] = own_account.lower()[:1]

    # The schedule
    answers["timezone"] = ask("\nYour time zone", detect_timezone(), read=read)
    answers["start_hour"] = ask("Work on cards from (hour, 0-23)", "7", read=read)
    answers["end_hour"] = ask("... until (hour, 1-24)", "21", read=read)
    answers["overseer"] = ask("An overseer above the project managers? (y/n)", "y", read=read).lower()[:1]

    # The secrets
    answers["github_token"] = ask(
        "\nThe GitHub token (empty to supply GITHUB_TOKEN in the environment yourself)",
        is_secret=True,
        is_optional=True,
    )
    answers["discord_token"] = ""
    if answers["chat_engine"] == "discord":
        answers["discord_token"] = ask("The Discord bot's token", is_secret=True, is_optional=True)

    # Write it
    should_use_git = ask("Keep the config's history in git? (y/n)", "n", read=read).lower().startswith("y")
    is_default = config_path == DEFAULT_CONFIG_PATH
    write_config(config_path, answers, should_use_git=should_use_git, is_default=is_default)
    print(f"\nWrote {config_path}.")

    # Done
    return


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(arguments_line: Sequence[str] | None = None) -> None:
    """
    Ask the questions and write the config.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    """
    argparse.ArgumentParser(prog="setup", description="Make this machine's config.").parse_args(arguments_line)
    run_setup()
    print("Next: `simplesf doctor` checks everything; `simplesf init` inside a repo makes it a project.")


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Writes only to a temporary folder."""

    # Imports
    import tempfile
    from simplesoftwarefactory.registry import parse_registry

    # The answers make a config the registry accepts
    answers = {"owner": "Ada", "board_owner": "ada-lovelace", "board": "3", "board_engine": "github",
               "chat_engine": "discord", "own_account": "y",
               "timezone": "America/New_York", "start_hour": "8", "end_hour": "20",
               "overseer": "y", "github_token": "ghp_x", "discord_token": "d_x"}
    config = tomllib.loads(build_config(answers=answers))
    registry = parse_registry(document=config)
    assert registry.owner == "Ada" and registry.board_number == 3 and registry.overseer is not None
    assert registry.dispatcher.start_hour == 8 and registry.entries == []
    assert config["engines"] == {"board": "github_projects", "chat": "discord"} and STATE_KEY not in config
    assert "single_login" not in config["github"]

    # The tools that need nothing else: no board number, no overseer, the owner's own login, its own state
    answers_web = {**answers, "board": "", "board_engine": "web", "chat_engine": "web", "own_account": "n",
                   "overseer": "n", "discord_token": ""}
    config_web = tomllib.loads(build_config(answers=answers_web, is_default=False))
    assert config_web["engines"] == {"board": "web", "chat": "web"} and config_web[STATE_KEY] == STATE_NAME
    assert config_web["github"] == {"board_owner": "ada-lovelace", "single_login": True}
    assert "overseer" not in config_web and parse_registry(document=config_web).board_number == 0
    replies_choice = iter(["trello", "GitHub"])
    assert ask_choice("Board?", list(BOARDS), read=lambda prompt: next(replies_choice)) == "github"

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
        config_path = folder / "config.toml"
        write_config(config_path, answers, should_use_git=True)
        assert (folder / ENV_FILE).stat().st_mode & 0o777 == 0o600
        assert "GITHUB_TOKEN=ghp_x" in (folder / ENV_FILE).read_text()
        assert "DISCORD_BOT_TOKEN=d_x" in (folder / ENV_FILE).read_text()
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=folder,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        assert sorted(tracked) == [GITIGNORE_NAME, config_path.name]
        try:
            write_config(config_path, answers, should_use_git=False)
            raise AssertionError("Expected an existing config to be refused")
        except SystemExit as error:
            assert "already exists" in str(error)
        # With no token to keep there is no secrets file
        other_path = Path(temporary) / "other" / "config.toml"
        write_config(other_path, {**answers_web, "github_token": ""}, should_use_git=False, is_default=False)
        assert not (other_path.parent / ENV_FILE).exists() and STATE_KEY in other_path.read_text()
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
