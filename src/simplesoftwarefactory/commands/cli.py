# Documentation
"""
The `ssf` Command

The one command a pip install puts on the path. It names the platform's commands and hands the rest of the line to
the one asked for, so `ssf dispatch status` is `python -m simplesoftwarefactory.commands.dispatch status`. A command
is imported only when it is asked for, so `ssf` alone lists them without loading any engine.

Usage:
    ssf                     list the commands
    ssf --version           the installed version
    ssf COMMAND --help      one command's own usage
    ssf COMMAND ARGUMENTS   run it
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Callable, Sequence

# Regular imports
import sys
import importlib
from importlib.metadata import version

# Local imports
from simplesoftwarefactory.folders import ConfigMissingError


# ------------------------------------
# --- Constants
# ------------------------------------

# The program's name
PROGRAM = "ssf"

# The package the commands' modules are in
COMMANDS_PACKAGE = "simplesoftwarefactory.commands"

# The commands in the order a new install meets them: the name typed, with what it does
COMMANDS = {
    "setup"            : "Make the config folder by asking a few questions.",
    "doctor"           : "Check this machine is ready, and say how to fix what is not.",
    "new-project"      : "Set up a new project on the platform.",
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
    Return the text `ssf` prints when no command is named.

    --- Returns ---
        The usage and the commands, one per line.
    """

    # One aligned line per command
    width = max(len(name) for name in COMMANDS)
    lines = [f"usage: {PROGRAM} COMMAND [ARGUMENTS]", "", "Commands:"]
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
) -> None:
    """
    Entry point for the `ssf` command.

    --- Arguments ---
    arguments_line
        The command line after the program's name. None reads the process's own.
    load
        Imports a command's module by name.
    """

    # With no command named, list them
    line = list(arguments_line) if arguments_line is not None else sys.argv[1:]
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
    module = load(module_name)
    try:
        module.main(line[1:])  # type: ignore[attr-defined]
    except ConfigMissingError as error:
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
    def fail(line: Sequence[str]) -> None:
        raise ConfigMissingError("No platform.toml. Run `ssf setup`.")
    try:
        main(["doctor"], load=lambda module_name: SimpleNamespace(main=fail))
        raise AssertionError("a missing config went unreported")
    except SystemExit as error:
        assert str(error) == "ssf: No platform.toml. Run `ssf setup`."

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
