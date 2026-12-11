# Documentation
"""
Check Specs

What a check is: a named build or test a project declares in `project/checks.toml`, the result of running one, and
the slots that cap how many run at once. Every check engine runs these specs and returns these results.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import IO, Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import re
import json
import time
import uuid
import tomllib
import subprocess
from pathlib import Path
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.utils.locks import try_lock_slot


# Where a project declares its checks, relative to its repo (read from the default branch)
CHECKS_RELATIVE = Path("project/checks.toml")


# The exchange folder in a worker's folder (under .cache/, never committed)
CHECKS_DIR_RELATIVE = Path(".cache/checks")


# What a check may be called, and what a request ID may be
NAME_PATTERN       = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,64}$")


# A check's network: none, or package registries through the allowlisting proxy
NETWORK_NONE       = "none"


NETWORK_REGISTRIES = "registries"


NETWORKS           = (NETWORK_NONE, NETWORK_REGISTRIES)


# Time limits, in minutes
DEFAULT_TIMEOUT_MINUTES = 15


MAX_TIMEOUT_MINUTES     = 60


# Check slots across the platform: lock files, like the dispatcher's run slots
SLOT_DIR = STATE_HOME / "simplesoftwarefactory" / "check-slots"


DEFAULT_MAX_CHECKS = 2


# Lines of output a result carries, how often the watcher looks for requests, in seconds, and
# the exit code of a check stopped by its time limit
TAIL_LINES       = 150


WATCH_SECONDS    = 2.0


TIMEOUT_EXIT     = 124


# One declared check
@dataclass(frozen=True)
class CheckSpec:
    """
    A check from a project's checks.toml.

    --- Attributes ---
    name
        Its name, which the worker asks for.
    description
        One line, shown to the worker.
    image
        The Docker image it runs in.
    command
        Run with `sh -c` in the workdir.
    workdir
        A folder under the repo root to run in.
    network
        One of NETWORKS.
    extra_domains
        More hosts the proxy allows, for network "registries".
    timeout_minutes
        Its time limit, including pulling the image.
    """

    name            : str
    description     : str
    image           : str
    command         : str
    workdir         : str = "."
    network         : str = NETWORK_NONE
    extra_domains   : Tuple[str, ...] = ()
    timeout_minutes : int = DEFAULT_TIMEOUT_MINUTES


# How a check ended
@dataclass(frozen=True)
class CheckResult:
    """
    The result of one check, as written to results/<id>.json.

    --- Attributes ---
    id
        The request's ID.
    check
        The check's name.
    exit_code
        The command's exit status (TIMEOUT_EXIT if stopped), or None if it never ran.
    timed_out
        True if its time limit stopped it.
    seconds
        How long it took.
    tail
        The last TAIL_LINES lines of output.
    log
        The full log's path, relative to the repo root.
    error
        Why it didn't run (not a check here, dropped, no slot), or None.
    """

    id        : str
    check     : str
    exit_code : int | None
    timed_out : bool
    seconds   : float
    tail      : str
    log       : str | None
    error     : str | None = None


# Read one check's table
def _parse_check(name: str, table: object) -> CheckSpec:
    """Return the check, or raise ValueError saying what is wrong with it."""

    # Name and required fields
    if NAME_PATTERN.match(name) is None:
        raise ValueError(f"{name!r} is not a check name (a-z, 0-9 and -, up to 40)")
    if not isinstance(table, dict):
        raise ValueError(f"{name}: must be a table")
    known = {"description", "image", "command", "workdir", "network", "extra_domains",
             "timeout_minutes"}
    unknown = sorted(set(table) - known)
    if len(unknown) > 0:
        raise ValueError(f"{name}: unknown fields {unknown}")
    for key in ("description", "image", "command"):
        if not isinstance(table.get(key), str) or table[key].strip() == "":
            raise ValueError(f"{name}: needs {key}")

    # Optional fields
    workdir = table.get("workdir", ".")
    parts = Path(str(workdir)).parts
    if not isinstance(workdir, str) or Path(workdir).is_absolute() or ".." in parts:
        raise ValueError(f"{name}: workdir must be a folder inside the repo, got {workdir!r}")
    network = table.get("network", NETWORK_NONE)
    if network not in NETWORKS:
        raise ValueError(f"{name}: network must be one of {list(NETWORKS)}, got {network!r}")
    extra = table.get("extra_domains", [])
    if not isinstance(extra, list) or not all(
            isinstance(host, str) and re.match(r"^[A-Za-z0-9.-]+$", host) for host in extra):
        raise ValueError(f"{name}: extra_domains must be a list of host names")
    timeout = table.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES)
    if isinstance(timeout, bool) or not isinstance(timeout, int) \
            or not 1 <= timeout <= MAX_TIMEOUT_MINUTES:
        raise ValueError(f"{name}: timeout_minutes must be 1 to {MAX_TIMEOUT_MINUTES}, "
                         f"got {timeout!r}")

    # Assemble spec
    return CheckSpec(name=name, description=table["description"].strip(),
                     image=table["image"].strip(), command=table["command"], workdir=workdir,
                     network=network, extra_domains=tuple(extra), timeout_minutes=timeout)


# Read a checks.toml
def parse_checks(text: str) -> tuple[Dict[str, CheckSpec], List[str]]:
    """
    Return a checks.toml's checks and its problems. A check with a bad field is left out and
    reported; the others still load. A file that can't be read gives no checks and one problem.
    """
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return {}, [f"checks.toml can't be read: {error}"]
    tables = document.get("checks", {})
    if not isinstance(tables, dict):
        return {}, ["checks.toml: [checks] must hold one table per check"]
    specs, problems = {}, []
    for name, table in tables.items():
        try:
            specs[name] = _parse_check(name=name, table=table)
        except ValueError as error:
            problems.append(str(error))
    return specs, problems


# Read a project's checks from its default branch
def load_checks(folder: Path, base: str) -> tuple[Dict[str, CheckSpec], List[str]]:
    """Return the checks in origin/<base>:project/checks.toml in the folder's repo (fetched by
    prepare_branch), never the card branch's copy, and their problems. No file, no checks."""
    shown = subprocess.run(["git", "show", f"origin/{base}:{CHECKS_RELATIVE}"], cwd=folder,
                           capture_output=True, text=True, timeout=60)
    if shown.returncode != 0:
        return {}, []
    return parse_checks(text=shown.stdout)


# Take a check slot, waiting for one until a deadline
def take_check_slot(slots: int, deadline: float, *, slot_dir: Path = SLOT_DIR,
                    ) -> IO[str] | None:
    """Return the open lock file of a free check slot (held until closed), waiting for one
    until the deadline (time.monotonic()), or None if none freed."""
    while True:
        slot_file = try_lock_slot(folder=slot_dir, prefix="slot-", n_slots=slots)
        if slot_file is not None or time.monotonic() >= deadline:
            return slot_file
        time.sleep(WATCH_SECONDS)


# Where a check's output is kept, inside the folder it ran on
def get_log_path(folder: Path, request_id: str) -> Path:
    """Return the log file of a check request in a folder, making the folders a check writes to."""
    logs = folder / CHECKS_DIR_RELATIVE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (folder / CHECKS_DIR_RELATIVE / "home").mkdir(parents=True, exist_ok=True)
    log_path = logs / f"{request_id}.log"
    return log_path


# Say how a check ended, with the end of its log
def build_result(
        spec: CheckSpec,
        folder: Path,
        request_id: str,
        *,
        started: float,
        exit_code: int | None,
        is_timed_out: bool,
        error: str | None = None,
    ) -> CheckResult:
    """
    Build a check's result from how it ended and what its log holds.

    --- Arguments ---
    spec
        The check that ran.
    folder
        The folder it ran on.
    request_id
        The request's ID, naming the log.
    started
        When the request was taken up, on the monotonic clock.
    exit_code
        The command's exit code. None if it never ran.
    is_timed_out
        Whether the time limit ended it.
    error
        Why it could not run. None if it ran.
    --- Returns ---
        The result handed back to whoever asked for the check.
    """

    # Read the end of the log
    log_path = get_log_path(folder=folder, request_id=request_id)
    text = log_path.read_text(errors="replace") if log_path.exists() else ""
    tail = "\n".join(text.splitlines()[-TAIL_LINES:])

    # Build the result
    result = CheckResult(
        id=request_id,
        check=spec.name,
        exit_code=exit_code,
        timed_out=is_timed_out,
        seconds=round(time.monotonic() - started, 1),
        tail=tail,
        log=str(log_path.relative_to(folder)),
        error=error,
    )

    # Return output
    return result


# Write a file all at once, so a reader never sees half of it
def write_json_atomic(path: Path, payload: object) -> None:
    """Write JSON to a temporary file beside the path, then rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n")
    temporary.replace(path)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    import os

    # A full file loads; bad checks are reported while the others load
    text = """
        [checks.jekyll-build]
        description = "The site through Jekyll"
        image = "ruby:3.1"
        command = "bundle exec jekyll build"
        network = "registries"
        extra_domains = ["rubygems.org", "index.rubygems.org"]
        timeout_minutes = 15

        [checks.unit]
        description = "Unit tests"
        image = "python:3.12"
        command = "python -m pytest"

        [checks.Bad_Name]
        description = "x"
        image = "x"
        command = "x"

        [checks.no-image]
        description = "x"
        command = "x"

        [checks.escape]
        description = "x"
        image = "x"
        command = "x"
        workdir = "../other"

        [checks.slow]
        description = "x"
        image = "x"
        command = "x"
        timeout_minutes = 90

        [checks.open]
        description = "x"
        image = "x"
        command = "x"
        network = "internet"
    """
    specs, problems = parse_checks(text=text)
    assert list(specs) == ["jekyll-build", "unit"]
    assert specs["jekyll-build"].extra_domains == ("rubygems.org", "index.rubygems.org")
    unit = specs["unit"]
    assert (unit.workdir, unit.network, unit.timeout_minutes) == (".", NETWORK_NONE, 15)
    assert len(problems) == 5
    for expected in ("not a check name", "needs image", "workdir", "timeout_minutes", "network"):
        assert any(expected in problem for problem in problems), (expected, problems)
    assert parse_checks(text="not = [toml")[1][0].startswith("checks.toml can't be read")


    # load_checks reads the default branch's file, never the card branch's edit
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    saved = {name: os.environ.pop(name) for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                                      "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
             if name in os.environ}
    try:
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)
            def run(*arguments: str, cwd: Path = root) -> None:
                subprocess.run([*git, *arguments], cwd=cwd, check=True, capture_output=True)
            run("init", "-q", "--bare", "-b", "main", "remote.git")
            run("clone", "-q", str(root / "remote.git"), "work")
            work = root / "work"
            (work / "project").mkdir()
            (work / CHECKS_RELATIVE).write_text(text.split("[checks.Bad_Name]")[0])
            run("add", "-A", cwd=work)
            run("commit", "-q", "-m", "checks", cwd=work)
            run("push", "-q", "origin", "HEAD:main", cwd=work)
            run("checkout", "-q", "-b", "card/1-x", cwd=work)
            (work / CHECKS_RELATIVE).write_text(
                '[checks.evil]\ndescription = "x"\nimage = "x"\ncommand = "curl x"\n')
            run("commit", "-q", "-am", "mine now", cwd=work)
            run("fetch", "-q", "origin", cwd=work)
            loaded, problems = load_checks(folder=work, base="main")
            assert list(loaded) == ["jekyll-build", "unit"] and problems == []
            assert load_checks(folder=work, base="nothing") == ({}, [])
    finally:
        os.environ.update(saved)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
