# Documentation
"""
The `simplesf` Command

The one command a pip install puts on the path. It names the platform's commands and hands the rest of the line to
the one asked for, so `simplesf dispatch status` is `python -m simplesoftwarefactory.commands.dispatch status`. A
command is imported only when it is asked for, so `simplesf` alone lists them without loading any engine.

Usage:
    simplesf                     list the commands
    simplesf --version           the installed version
    simplesf COMMAND --help      one command's own usage
    simplesf COMMAND ARGUMENTS   run it
    simplesf --config FILE COMMAND ...   use another config file than the default (the same as setting SIMPLESF_CONFIG)

Nothing of the platform is imported before the config is chosen: where its files are is worked out once, when the
first module loads (folders.py).
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, MutableMapping, Sequence

# Regular imports
import os
import sys
import importlib
from importlib.metadata import version


# ------------------------------------
# --- Constants
# ------------------------------------

# The program's name
PROGRAM = "simplesf"

# The package the commands' modules are in
COMMANDS_PACKAGE = "simplesoftwarefactory.commands"

# The commands in the order a new install meets them: the name typed, with what it does
COMMANDS = {
    "init"             : "Set up the repo you are in as a project (and the platform, the first time).",
    "setup"            : "Make this machine's config by asking a few questions.",
    "doctor"           : "Check this machine is ready, and say how to fix what is not.",
    "add"              : "Add a repo that has its own project file to this machine's projects.",
    "new-project"      : "Start a new project: its repo, its first files and its place here.",
    "config"           : "Show every setting in effect and the file it came from.",
    "backup"           : "Copy the state and reviews to the [backup] folder now, if config.toml names one.",
    "open"             : "Take a worker's Claude Code session for hands-on work in VS Code.",
    "hand-back"        : "Give a worker its session back after `simplesf open`, with the owner's commits noted.",
    "serve"            : "Keep the platform running from this terminal.",
    "install-services" : "Keep the platform running as Linux services instead.",
    "dispatch"         : "Run the dispatcher by hand, or ask its status.",
    "board"            : "Read and change one project's cards.",
    "chat"             : "Run the chat bridge until stopped.",
    "pages"            : "Serve the web board's page until stopped.",
    "run-check"        : "Run one of a project's checks.",
    "usage-report"     : "Break usage down by role and trigger.",
    "prepare-repo"     : "Give a project's repo what the platform relies on.",
    "grant-access"     : "Give the platform's account write access to a repo.",
}

# What asks for the list, and for the version
HELP_WORDS    = ("-h", "--help", "help")
VERSION_WORDS = ("-V", "--version", "version")

# The package whose installed version is the platform's
PACKAGE = "simplesoftwarefactory"

# The option that names the config file, and the variable it sets for this process and those it starts
CONFIG_OPTION   = "--config"
CONFIG_VARIABLE = "SIMPLESF_CONFIG"


# ------------------------------------
# --- Functions
# ------------------------------------

# Name a command's module
def get_module_name(command: str) -> str | None:
    """
    Return the module a command's name stands for. Underscores are read as hyphens, so the modules' own names work.

    --- Arguments ---
    command
        The name as typed.
    --- Returns ---
        The module's dotted name, or None when there is no such command.
    """

    # Look the name up in its hyphen form
    name = command.replace("_", "-")
    module_name = None
    if name in COMMANDS:
        module_name = f"{COMMANDS_PACKAGE}.{name.replace('-', '_')}"

    # Return output
    return module_name


# Write the list of commands
def format_usage() -> str:
    """
    Return the text `simplesf` prints when no command is named.

    --- Returns ---
        The usage and the commands, one per line.
    """

    # One aligned line per command
    width = max(len(name) for name in COMMANDS)
    lines = [f"usage: {PROGRAM} [{CONFIG_OPTION} FILE] COMMAND [ARGUMENTS]", "", "Commands:"]
    for name, summary in COMMANDS.items():
        lines.append(f"  {name.ljust(width)}  {summary}")
    lines.extend(["", f"`{PROGRAM} COMMAND --help` shows one command's own usage; `{PROGRAM} --version` the version."])
    usage = "\n".join(lines)

    # Return output
    return usage


# ------------------------------------
# --- Main
# ------------------------------------

# Define main
def main(
    arguments_line: Sequence[str] | None = None,
    *,
    load: Callable[[str], object] = importlib.import_module,
    environment: MutableMapping[str, str] | None = None,
) -> None:
    """
    Entry point for the `simplesf` command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    load
        Imports a command's module by name.
    environment
        Where the chosen config file is recorded. None is the process's own environment.
    """

    # Take the config file's name off the front, and record it before anything of the platform loads
    line = list(arguments_line) if arguments_line is not None else sys.argv[1:]
    if environment is None:
        environment = os.environ
    if len(line) > 0 and (line[0] == CONFIG_OPTION or line[0].startswith(f"{CONFIG_OPTION}=")):
        name, _, value = line.pop(0).partition("=")
        if value == "" and len(line) > 0:
            value = line.pop(0)
        if value == "":
            raise SystemExit(f"{PROGRAM}: {CONFIG_OPTION} needs a file.")
        environment[CONFIG_VARIABLE] = os.path.abspath(os.path.expanduser(value))

    # With no command named, list them
    if len(line) == 0 or line[0] in HELP_WORDS:
        print(format_usage())
        return
    if line[0] in VERSION_WORDS:
        print(f"{PROGRAM} {version(PACKAGE)}")
        return

    # Hand the rest of the line to the command
    module_name = get_module_name(line[0])
    if module_name is None:
        raise SystemExit(f"{PROGRAM}: no command named {line[0]!r}.\n\n{format_usage()}")
    # Working out where the platform's files are can itself refuse the config (folders.py), as a ValueError
    try:
        from simplesoftwarefactory.folders import ConfigError
    except ValueError as error:
        raise SystemExit(f"{PROGRAM}: {error}") from error
    try:
        module = load(module_name)
        module.main(line[1:])  # type: ignore[attr-defined]
    except ConfigError as error:
        raise SystemExit(f"{PROGRAM}: {error}") from error

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs no command: the modules are stood in for."""

    # Import test tools
    from types import SimpleNamespace
    from importlib.util import find_spec

    # Every command names a module that exists and has a main
    for name in COMMANDS:
        module_name = get_module_name(name)
        assert module_name is not None and find_spec(module_name) is not None, name
    assert get_module_name("new_project") == f"{COMMANDS_PACKAGE}.new_project"
    assert get_module_name("nothing") is None

    # The real backup command takes its arguments through the entry point, as the others do: --help exits 0 before
    # any config is read (a main with no parameters once crashed here)
    try:
        main(["backup", "--help"])
        raise AssertionError("Expected backup --help to exit")
    except SystemExit as exit_:
        assert exit_.code == 0

    # The owner's hand-off commands take their arguments the same way
    for command in ["open", "hand-back"]:
        try:
            main([command, "--help"])
            raise AssertionError(f"Expected {command} --help to exit")
        except SystemExit as exit_:
            assert exit_.code == 0

    # The usage lists every command
    usage = format_usage()
    assert all(f"  {name} " in usage for name in COMMANDS)

    # The rest of the line reaches the command asked for
    calls = []
    def load(module_name: str) -> object:
        module = SimpleNamespace(main=lambda line: calls.append((module_name, line)))
        return module
    main(["dispatch", "status"], load=load)
    main(["run_check", "--project", "Garden"], load=load)
    assert calls == [
        (f"{COMMANDS_PACKAGE}.dispatch", ["status"]),
        (f"{COMMANDS_PACKAGE}.run_check", ["--project", "Garden"]),
    ]

    # A command run before the platform is set up ends with one line saying so
    from simplesoftwarefactory.folders import ConfigMissingError
    def fail(line: Sequence[str]) -> None:
        raise ConfigMissingError("No config. Run `simplesf setup`.")
    try:
        main(["doctor"], load=lambda module_name: SimpleNamespace(main=fail))
        raise AssertionError("a missing config went unreported")
    except SystemExit as error:
        assert str(error) == "simplesf: No config. Run `simplesf setup`."

    # The config file named on the line is recorded for the command, in either spelling, and taken off the line
    for config_line in (["--config", "/x/work.toml"], ["--config=/x/work.toml"]):
        chosen: dict[str, str] = {}
        main([*config_line, "dispatch", "status"], load=load, environment=chosen)
        assert chosen == {CONFIG_VARIABLE: os.path.abspath("/x/work.toml")}
        assert calls.pop() == (f"{COMMANDS_PACKAGE}.dispatch", ["status"])

    # No command lists them and runs nothing; an unknown one is an error
    main([], load=load)
    main(["--help"], load=load)
    main(["--version"], load=load)
    assert len(calls) == 2
    try:
        main(["nothing"], load=load)
        raise AssertionError("an unknown command ran")
    except SystemExit as error:
        assert "no command named 'nothing'" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
