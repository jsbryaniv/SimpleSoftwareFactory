# Documentation
"""
Command Exchange

How a sandboxed agent uses the platform's commands without holding any secret. The agent's sandbox keeps it from the
config folder, the tokens and often the network, so it cannot run the board command itself. Instead its folder gets a
small client (`.cache/platform/run`, see command_client.py) that writes a request file, and while the agent runs, a
watcher in the platform's own process picks each request up, runs the command with the platform's access and the
agent's role, and writes back what it printed.

The agent chooses only the command's name, from the few its role may use, and its arguments. Its role is set by the
platform, so a command's own rules about who may do what still hold. An argument that names a file outside the
agent's folder is refused, so the agent cannot have the platform read a file its sandbox hides.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from types import TracebackType
    from typing import Callable, Dict, List, Mapping, Sequence, Tuple

# Regular imports
import os
import re
import sys
import json
import shutil
import threading
import subprocess
from pathlib import Path
from dataclasses import dataclass, field


# ------------------------------------
# --- Constants
# ------------------------------------

# The exchange folder in an agent's folder, the client's name there, and the client's source
EXCHANGE_RELATIVE = Path(".cache") / "platform"
CLIENT_NAME       = "run"
CLIENT_SOURCE     = Path(__file__).resolve().parent / "command_client.py"

# The package the platform's commands are modules of
COMMANDS_PACKAGE = "simplesoftwarefactory.commands"

# The command that starts Python on this system, as a sandboxed agent should type it
PYTHON = "python" if os.name == "nt" else "python3"

# What a request's ID looks like, how often the watcher looks for requests, and how long one command may take
REQUEST_ID_PATTERN = re.compile(r"^[0-9a-f]{16}$")
WATCH_SECONDS      = 0.5
COMMAND_SECONDS    = 30 * 60.0


# ------------------------------------
# --- Functions
# ------------------------------------

# Say how an agent types one of the platform's commands
def get_command_line(name: str, *, python: str, is_sandboxed: bool) -> str:
    """
    Return the start of the command line an agent runs one of the platform's commands with.

    --- Arguments ---
    name
        The command's name, such as "board".
    python
        The Python the platform itself runs on, for an agent with the machine's access.
    is_sandboxed
        True for an agent that reaches the commands through the exchange.
    --- Returns ---
        The command line up to the command's own arguments.
    """

    # A sandboxed agent asks through the client; any other runs the module itself
    if is_sandboxed:
        line = f"{PYTHON} {EXCHANGE_RELATIVE.as_posix()}/{CLIENT_NAME} {name}"
    else:
        line = f"{python} -m {COMMANDS_PACKAGE}.{name}"

    # Return output
    return line


# Get an agent's folder ready to ask for commands
def prepare_exchange(folder: Path) -> Path:
    """
    Make the exchange folder with the client in it, clearing whatever an earlier run left.

    --- Arguments ---
    folder
        The agent's folder.
    --- Returns ---
        The exchange folder.
    """

    # Start from empty request and result folders, with a fresh copy of the client
    exchange = folder / EXCHANGE_RELATIVE
    for name in ("requests", "running", "results"):
        shutil.rmtree(exchange / name, ignore_errors=True)
        (exchange / name).mkdir(parents=True, exist_ok=True)
    shutil.copy(CLIENT_SOURCE, exchange / CLIENT_NAME)

    # Return output
    return exchange


# Find an argument that reaches outside the agent's folder
def find_outside_path(arguments: Sequence[str], folder: Path) -> str | None:
    """
    Return the first argument that names an existing file or folder outside the agent's folder, or None.

    --- Arguments ---
    arguments
        The command's arguments, as the agent wrote them.
    folder
        The agent's folder; a relative argument is read from there.
    --- Returns ---
        The offending argument, or None when every argument is plain text or stays inside.
    """

    # Read each argument as a path and see where it lands
    root = folder.resolve()
    for argument in arguments:
        try:
            path = Path(argument).expanduser()
            path = (path if path.is_absolute() else root / path).resolve()
            is_outside = path.exists() and path != root and not path.is_relative_to(root)
        except (OSError, RuntimeError, ValueError):
            is_outside = False
        if is_outside:
            return argument

    # Return output
    return None


# Write a file so that it appears all at once
def write_json(path: Path, document: Mapping[str, object]) -> None:
    """Write a JSON file under a temporary name, then give it its own, so a reader never sees half of it."""
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(document) + "\n")
    temporary.replace(path)


# ------------------------------------
# --- Classes
# ------------------------------------

# Run the commands an agent asks for during its run
@dataclass
class CommandWatcher:
    """
    A thread that runs the platform commands a sandboxed agent requests while it runs; use it as a context manager
    around the run. It takes each request once, runs it if the agent may use that command, and writes the result.
    One command at a time. On exit, the command in progress finishes and requests not yet started are answered as
    dropped.

    --- Attributes ---
    folder
        The agent's folder.
    commands
        The names of the commands this agent may use.
    environment
        Variables added to the platform's own for each command: the agent's role and who it commits as.
    run
        Runs one command line. Replaced in tests.
    interval
        Seconds between looks for requests.
    """

    folder      : Path
    commands    : Tuple[str, ...]
    environment : Dict[str, str] = field(default_factory=dict)
    run         : Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    interval    : float = WATCH_SECONDS
    _stop       : threading.Event = field(default_factory=threading.Event, init=False)
    _thread     : threading.Thread | None = field(default=None, init=False)

    # Make the exchange and start watching
    def __enter__(self) -> CommandWatcher:
        prepare_exchange(self.folder)
        self._thread = threading.Thread(target=self._watch, name="command-watcher", daemon=True)
        self._thread.start()
        return self

    # Stop watching and answer what is left
    def __exit__(
            self,
            kind: type[BaseException] | None,
            value: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        exchange = self.folder / EXCHANGE_RELATIVE
        for path in [*(exchange / "requests").glob("*.json"), *(exchange / "running").glob("*.json")]:
            if REQUEST_ID_PATTERN.match(path.stem) is not None:
                dropped = {"error": "Dropped: the run ended before the command started."}
                write_json(exchange / "results" / path.name, dropped)
            path.unlink(missing_ok=True)

    # Look for requests until stopped
    def _watch(self) -> None:
        while not self._stop.is_set():
            if not self.handle_next():
                self._stop.wait(self.interval)

    # Take the oldest request, once, and answer it
    def handle_next(self) -> bool:
        """Answer the oldest waiting request. Return False when none is waiting."""
        exchange = self.folder / EXCHANGE_RELATIVE
        requests = sorted((exchange / "requests").glob("*.json"), key=lambda path: path.stat().st_mtime)
        for path in requests:
            target = exchange / "running" / path.name
            try:
                os.rename(path, target)
            except OSError:
                continue
            if REQUEST_ID_PATTERN.match(path.stem) is not None:
                try:
                    request = json.loads(target.read_text())
                except (OSError, ValueError):
                    request = None
                result = self.answer(request if isinstance(request, dict) else {})
                write_json(exchange / "results" / path.name, result)
            target.unlink(missing_ok=True)
            return True
        return False

    # Run one request
    def answer(self, request: Mapping[str, object]) -> Dict[str, object]:
        """
        Run the command a request names, if the agent may, and return what to write back.

        --- Arguments ---
        request
            The request as the agent wrote it: `command` and `arguments`.
        --- Returns ---
            `status` and `output` for a command that ran, or `error` for one that was not run.
        """

        # Only this agent's commands, with plain text arguments that stay inside its folder
        name = request.get("command")
        arguments = request.get("arguments", [])
        if not isinstance(name, str) or name not in self.commands:
            return {"error": f"{name!r} is not a command here. Yours: {', '.join(self.commands)}."}
        if not isinstance(arguments, list) or not all(isinstance(argument, str) for argument in arguments):
            return {"error": "A command's arguments have to be a list of text."}
        outside = find_outside_path(arguments, self.folder)
        if outside is not None:
            return {"error": f"{outside!r} is outside your folder: only files inside it can be named."}

        # Run it as the platform, from the agent's folder, in the agent's role
        line: List[str] = [sys.executable, "-m", f"{COMMANDS_PACKAGE}.{name}", *arguments]
        try:
            completed = self.run(
                line,
                cwd=self.folder,
                env={**os.environ, **self.environment},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=COMMAND_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"error": f"The command was stopped after {COMMAND_SECONDS / 60:.0f} minutes."}
        except OSError as error:
            return {"error": f"The platform could not run the command: {error}"}
        result: Dict[str, object] = {"status": completed.returncode, "output": completed.stdout or ""}

        # Return output
        return result


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Runs the real client against a watcher whose commands are stand-ins."""

    # Import test tools
    import tempfile

    # An agent with the machine's access runs the module; a sandboxed one asks through the client
    assert get_command_line("board", python="/venv/python", is_sandboxed=False) == (
        "/venv/python -m simplesoftwarefactory.commands.board")
    assert get_command_line("board", python="/venv/python", is_sandboxed=True) == f"{PYTHON} .cache/platform/run board"

    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "garden"
        folder.mkdir()
        (folder / "notes.md").write_text("Notes.")
        secret = Path(temporary) / "secret.env"
        secret.write_text("TOKEN=x")

        # Plain text and files inside the folder may be named; a file outside may not, however it is spelled
        assert find_outside_path(["--title", "Plant tulips", "notes.md", str(folder / "notes.md")], folder) is None
        assert find_outside_path(["--body-file", str(secret)], folder) == str(secret)
        assert find_outside_path(["../secret.env"], folder) == "../secret.env"

        # Stand in for the commands: record each line and its role, and print a line
        calls: List[Tuple[List[str], str, Path]] = []
        def run_recorded(
                line: List[str],
                *,
                cwd: Path,
                env: Dict[str, str],
                **options: object,
            ) -> subprocess.CompletedProcess[str]:
            calls.append((line[1:], env["SIMPLESF_ROLE"], cwd))
            is_refused = "close" in line
            return subprocess.CompletedProcess(
                args=line,
                returncode=1 if is_refused else 0,
                stdout="Could not close card\n" if is_refused else "#1 Plant tulips\n",
            )

        # Ask through the real client while the watcher runs
        def ask(*line: str) -> Tuple[int, str]:
            completed = subprocess.run(
                [sys.executable, str(folder / EXCHANGE_RELATIVE / CLIENT_NAME), *line],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            return completed.returncode, completed.stdout
        watcher = CommandWatcher(
            folder=folder,
            commands=("board",),
            environment={"SIMPLESF_ROLE": "manager"},
            run=run_recorded,
            interval=0.02,
        )
        with watcher:

            # A command the agent may use runs as the platform, in the agent's role and folder
            assert ask("board", "--project", "Garden", "list") == (0, "#1 Plant tulips\n")
            assert calls == [(["-m", "simplesoftwarefactory.commands.board", "--project", "Garden", "list"],
                              "manager", folder)]

            # A command's own failure comes back with its status
            assert ask("board", "close", "1") == (1, "Could not close card\n")

            # Other commands, and files outside the folder, are refused without running anything
            status, printed = ask("new_project", "--name", "Pond")
            assert status == 2 and "'new_project' is not a command here. Yours: board." in printed
            status, printed = ask("board", "open-pull", "--body-file", str(secret))
            assert status == 2 and "is outside your folder" in printed
            assert len(calls) == 2

        # A request the run ended before is answered as dropped, and a malformed one is not run
        prepare_exchange(folder)
        waiting = folder / EXCHANGE_RELATIVE / "requests" / "0123456789abcdef.json"
        waiting.write_text(json.dumps({"command": "board", "arguments": []}))
        watcher.__exit__(None, None, None)
        result = json.loads((folder / EXCHANGE_RELATIVE / "results" / waiting.name).read_text())
        assert "Dropped" in result["error"] and not waiting.exists()
        assert "list of text" in str(watcher.answer({"command": "board", "arguments": "list"})["error"])

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
