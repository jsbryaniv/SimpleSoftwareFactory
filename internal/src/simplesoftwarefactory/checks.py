# Documentation
"""
Checks

A project's real builds and tests, run by the platform in locked-down containers, so a worker
whose sandbox can't run Docker can still run them (docs/design.md section 4).

A project declares named checks in `project/checks.toml`, always read from the default branch
on GitHub (load_checks), never the card's branch, so a worker can't add or change one. Each
check is an image and a command:

    [checks.jekyll-build]
    description = "The site page through the real Jekyll build"
    image = "ruby:3.1"
    command = "bundle install && bundle exec jekyll build -s site -d .cache/checks/site"
    network = "registries"                       # "none" (default) or package registries only
    extra_domains = ["rubygems.org", "index.rubygems.org"]
    timeout_minutes = 15                         # default 15, at most 60

A run's checks are offered to its worker through files under the folder's `.cache/checks/`:
the worker's `check` command (agents/check_client.py) writes `requests/<id>.json` naming a check,
and CheckWatcher, a thread the launcher runs around the agent, runs it (run_check) and writes
`results/<id>.json` and `logs/<id>.log`. The request carries only a name: no image, command,
argument or path comes from the worker.

A check's container (build_check_command) runs as the host user (no root-owned files in the
folder), with every capability dropped, no new privileges, CPU, memory and process limits, and
nothing from the host but the worker's folder (its .env covered). Its network is none, or
`ssf-checks`, an internal Docker network whose only way out is the `ssf-checks-proxy`
allowlisting proxy (scripts/install_services.py): package registries plus the check's
extra_domains, written to the proxy's filter for the check's duration. At most
max_concurrent_checks run at once across the platform (slot lock files, like run slots).
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import IO, Any, Callable, Dict, List, Tuple
    from types import TracebackType

# Regular imports
import os
import re
import json
import time
import uuid
import fcntl
import shutil
import tomllib
import threading
import subprocess
from pathlib import Path
from dataclasses import dataclass, field, asdict

# Local imports
from simplesoftwarefactory import state
from simplesoftwarefactory.agents.claude_code import PACKAGE_DOMAINS


# ------------------------------------
# --- Constants
# ------------------------------------

# Where a project declares its checks, relative to its repo (read from the default branch)
CHECKS_RELATIVE = Path("project/checks.toml")

# The exchange folder in a worker's folder (under .cache/, never committed)
CHECKS_DIR_RELATIVE = Path(".cache/checks")

# The worker's command, copied into the exchange folder before each run
CLIENT_SOURCE = Path(__file__).parent / "agents" / "check_client.py"
CLIENT_NAME   = "check"

# What a check may be called, and what a request ID may be
NAME_PATTERN       = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,64}$")

# A check's network: none, or package registries through the allowlisting proxy
NETWORK_NONE       = "none"
NETWORK_REGISTRIES = "registries"
NETWORKS           = (NETWORK_NONE, NETWORK_REGISTRIES)

# The checks' network and its proxy (scripts/install_services.py installs both)
CHECKS_NETWORK  = "ssf-checks"
PROXY_CONTAINER = "ssf-checks-proxy"
PROXY_PORT      = 8888
PROXY_URL       = f"http://{PROXY_CONTAINER}:{PROXY_PORT}"
PROXY_DIR       = state.STATE_HOME / "simplesoftwarefactory" / "checks-proxy"
PROXY_FILTER    = "filter"         # The combined allowlist the proxy reads, in PROXY_DIR
PROXY_RUNNING   = "running"        # One file per running check with its domains, in PROXY_DIR

# The proxy's image definition and its config: deny by default, allow only the filter's hosts
PROXY_DOCKERFILE = Path(__file__).with_name("checks_proxy.Dockerfile")
PROXY_IMAGE      = "ssf-checks-proxy"
PROXY_CONFIG     = """\
Port {port}
Listen 0.0.0.0
Timeout 600
MaxClients 64
LogLevel Info
Filter "/etc/ssf-proxy/{filter}"
FilterExtended On
FilterDefaultDeny Yes
ConnectPort 443
ConnectPort 80
"""

# Limits for one check's container
CPUS        = "4"
MEMORY      = "6g"
PIDS_LIMIT  = 512

# Time limits, in minutes
DEFAULT_TIMEOUT_MINUTES = 15
MAX_TIMEOUT_MINUTES     = 60

# Check slots across the platform: lock files, like the dispatcher's run slots
SLOT_DIR = state.STATE_HOME / "simplesoftwarefactory" / "check-slots"
DEFAULT_MAX_CHECKS = 2

# Lines of output a result carries, how often the watcher looks for requests, in seconds, and
# the exit code of a check stopped by its time limit
TAIL_LINES       = 150
WATCH_SECONDS    = 2.0
TIMEOUT_EXIT     = 124

# Seconds a stopped container is given to go
KILL_TIMEOUT_SECONDS = 30


# ------------------------------------
# --- Data structures
# ------------------------------------

# One declared check
@dataclass(frozen=True)
class CheckSpec:
    """
    A check from a project's checks.toml.

    Attributes
    ----------
    name : str
        Its name, which the worker asks for.
    description : str
        One line, shown to the worker.
    image : str
        The Docker image it runs in.
    command : str
        Run with `sh -c` in the workdir.
    workdir : str
        A folder under the repo root to run in.
    network : str
        One of NETWORKS.
    extra_domains : Tuple[str, ...]
        More hosts the proxy allows, for network "registries".
    timeout_minutes : int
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

    Attributes
    ----------
    id : str
        The request's ID.
    check : str
        The check's name.
    exit_code : int | None
        The command's exit status (TIMEOUT_EXIT if stopped), or None if it never ran.
    timed_out : bool
        True if its time limit stopped it.
    seconds : float
        How long it took.
    tail : str
        The last TAIL_LINES lines of output.
    log : str | None
        The full log's path, relative to the repo root.
    error : str | None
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


# ------------------------------------
# --- Reading checks (pure)
# ------------------------------------

# Read one check's table
def _parse_check(name: str, table: Any) -> CheckSpec:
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


# ------------------------------------
# --- Running a check
# ------------------------------------

# Build the docker command for one check
def build_check_command(spec: CheckSpec, folder: Path, check_id: str, *,
                        uid: int | None = None, gid: int | None = None) -> List[str]:
    """
    Return the `docker run` command for one check on a worker's folder: the host user, no
    capabilities or new privileges, limits, only the folder (its .env covered), and no network
    or the checks' proxied network.

    Parameters
    ----------
    spec : CheckSpec
        The check.
    folder : Path
        The worker's folder (absolute), mounted at /work.
    check_id : str
        Names the container, so it can be stopped.
    uid, gid : int | None
        The user to run as; None for this process's (the host user's).

    Returns
    -------
    List[str]
        Command arguments.
    """

    # The host user, locked down, with limits
    uid = os.getuid() if uid is None else uid
    gid = os.getgid() if gid is None else gid
    command = [
        "docker", "run", "--rm", "--name", f"ssf-check-{check_id}",
        "--user", f"{uid}:{gid}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(PIDS_LIMIT), "--memory", MEMORY, "--cpus", CPUS,
    ]

    # Network: none, or the checks' network through the proxy
    if spec.network == NETWORK_REGISTRIES:
        command += ["--network", CHECKS_NETWORK]
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            command += ["-e", f"{name}={PROXY_URL}"]
    else:
        command += ["--network", "none"]

    # A writable home under the exchange folder, the folder itself, and .env covered (only if
    # it exists: Docker would otherwise make an empty, root-owned file in the folder)
    command += ["-e", f"HOME=/work/{CHECKS_DIR_RELATIVE}/home", "-v", f"{folder}:/work"]
    if (folder / ".env").exists():
        command += ["-v", "/dev/null:/work/.env:ro"]
    workdir = Path("/work") / spec.workdir
    command += ["-w", str(workdir).rstrip("/") or "/work", spec.image, "sh", "-c", spec.command]

    # Return output
    return command


# Turn domains into the proxy's allowlist
def build_proxy_filter(domains: List[str]) -> str:
    """Return tinyproxy's filter (FilterType ere, FilterDefaultDeny Yes): each domain and its
    subdomains, anchored, one per line."""
    unique = sorted({domain.lower() for domain in domains})
    return "".join(f"(^|\\.){re.escape(domain)}$\n" for domain in unique)


# Write the proxy's config and its starting allowlist (scripts/install_services.py)
def write_proxy_config(proxy_dir: Path = PROXY_DIR) -> None:
    """Write tinyproxy.conf, and the filter with only the package registries if there is none
    yet (a running check's domains are added while it runs)."""
    proxy_dir.mkdir(parents=True, exist_ok=True)
    (proxy_dir / "tinyproxy.conf").write_text(PROXY_CONFIG.format(port=PROXY_PORT,
                                                                  filter=PROXY_FILTER))
    if not (proxy_dir / PROXY_FILTER).exists():
        (proxy_dir / PROXY_FILTER).write_text(build_proxy_filter(domains=list(PACKAGE_DOMAINS)))


# Allow a check's domains through the proxy while it runs
def _update_proxy(check_id: str, domains: List[str] | None, *, docker: str,
                  proxy_dir: Path) -> None:
    """Add (domains given) or remove (None) a running check's domains, rewrite the combined
    filter, and tell the proxy to reload it (SIGUSR1). Several workers may do this at once."""
    running = proxy_dir / PROXY_RUNNING
    running.mkdir(parents=True, exist_ok=True)
    with open(proxy_dir / "filter.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mine = running / check_id
        if domains is None:
            mine.unlink(missing_ok=True)
        else:
            mine.write_text("\n".join(domains) + "\n")
        allowed = list(PACKAGE_DOMAINS)
        for path in running.iterdir():
            allowed += [line for line in path.read_text().splitlines() if line.strip()]
        temporary = proxy_dir / f"{PROXY_FILTER}.tmp"
        temporary.write_text(build_proxy_filter(domains=allowed))
        temporary.replace(proxy_dir / PROXY_FILTER)
    subprocess.run([docker, "kill", "--signal", "USR1", PROXY_CONTAINER], capture_output=True,
                   timeout=30)


# Take a check slot, waiting for one until a deadline
def take_check_slot(slots: int, deadline: float, *, slot_dir: Path = SLOT_DIR,
                    ) -> IO[str] | None:
    """Return the open lock file of a free check slot (held until closed), waiting for one
    until the deadline (time.monotonic()), or None if none freed."""
    slot_dir.mkdir(parents=True, exist_ok=True)
    while True:
        for index in range(slots):
            slot_file = open(slot_dir / f"slot-{index}.lock", "w")
            try:
                fcntl.flock(slot_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return slot_file
            except BlockingIOError:
                slot_file.close()
        if time.monotonic() >= deadline:
            return None
        time.sleep(WATCH_SECONDS)


# Run one check and record its output
def run_check(
    spec: CheckSpec,
    folder: Path,
    request_id: str,
    *,
    slots: int = DEFAULT_MAX_CHECKS,
    docker: str = "docker",
    slot_dir: Path = SLOT_DIR,
    proxy_dir: Path = PROXY_DIR,
    timeout_seconds: float | None = None,
) -> CheckResult:
    """
    Run a check in its container on a folder: take a check slot, pull the image, run it, and
    stop it at its time limit (which counts the wait for a slot and the pull). Writes
    .cache/checks/logs/<id>.log in the folder.

    Parameters
    ----------
    spec : CheckSpec
        The check.
    folder : Path
        The folder it runs on (a worker's, or run_check.py's scratch checkout).
    request_id : str
        The request's ID, naming the log.
    slots : int
        Checks allowed at once across the platform.
    docker : str
        The docker command (replaced in tests).
    slot_dir, proxy_dir : Path
        Where the slot locks and the proxy's filter live (replaced in tests).
    timeout_seconds : float | None
        The time limit; None for the check's own.

    Returns
    -------
    CheckResult
        How it ended.
    """

    # The log, and the time limit
    started = time.monotonic()
    limit = timeout_seconds if timeout_seconds is not None else spec.timeout_minutes * 60.0
    deadline = started + limit
    logs = folder / CHECKS_DIR_RELATIVE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (folder / CHECKS_DIR_RELATIVE / "home").mkdir(parents=True, exist_ok=True)
    log_path = logs / f"{request_id}.log"
    log_relative = str(log_path.relative_to(folder))
    def finish(exit_code: int | None, timed_out: bool, error: str | None = None) -> CheckResult:
        text = log_path.read_text(errors="replace") if log_path.exists() else ""
        tail = "\n".join(text.splitlines()[-TAIL_LINES:])
        return CheckResult(id=request_id, check=spec.name, exit_code=exit_code,
                           timed_out=timed_out, seconds=round(time.monotonic() - started, 1),
                           tail=tail, log=log_relative, error=error)

    # A slot
    slot_file = take_check_slot(slots=slots, deadline=deadline, slot_dir=slot_dir)
    if slot_file is None:
        return finish(exit_code=None, timed_out=True,
                      error="No check slot freed up before the check's time limit.")
    check_id = f"{request_id[:24]}-{uuid.uuid4().hex[:8]}".lower()
    try:
        with open(log_path, "w") as log:

            # Pull the image (as the platform), counted in the time limit
            log.write(f"$ {docker} pull {spec.image}\n")
            log.flush()
            try:
                pulled = subprocess.run([docker, "pull", spec.image], stdout=log,
                                        stderr=subprocess.STDOUT,
                                        timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                log.write("Stopped: the time limit ran out while pulling the image.\n")
                log.flush()
                return finish(exit_code=TIMEOUT_EXIT, timed_out=True)
            if pulled.returncode != 0:
                log.write(f"Could not pull {spec.image}.\n")
                log.flush()
                return finish(exit_code=pulled.returncode, timed_out=False,
                              error=f"Could not pull {spec.image}")

            # Open the proxy to this check's domains, then run it
            if spec.network == NETWORK_REGISTRIES:
                _update_proxy(check_id=check_id, domains=list(spec.extra_domains),
                              docker=docker, proxy_dir=proxy_dir)
            command = build_check_command(spec=spec, folder=folder, check_id=check_id)
            command[0] = docker
            log.write(f"$ {spec.command}\n")
            log.flush()
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            try:
                exit_code = process.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                subprocess.run([docker, "kill", f"ssf-check-{check_id}"], capture_output=True,
                               timeout=KILL_TIMEOUT_SECONDS)
                process.kill()
                process.wait(timeout=KILL_TIMEOUT_SECONDS)
                log.write(f"\nStopped: the check's {limit / 60:.0f}-minute time limit ran "
                          f"out.\n")
                log.flush()
                return finish(exit_code=TIMEOUT_EXIT, timed_out=True)
        return finish(exit_code=exit_code, timed_out=False)
    finally:
        if spec.network == NETWORK_REGISTRIES:
            _update_proxy(check_id=check_id, domains=None, docker=docker, proxy_dir=proxy_dir)
        slot_file.close()


# ------------------------------------
# --- The exchange with the worker
# ------------------------------------

# Write a file all at once, so a reader never sees half of it
def write_json_atomic(path: Path, payload: Any) -> None:
    """Write JSON to a temporary file beside the path, then rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n")
    temporary.replace(path)


# Get a worker's folder ready for a run's checks
def prepare_exchange(folder: Path, specs: Dict[str, CheckSpec], problems: List[str]) -> Path:
    """Make .cache/checks/ with the client and checks.json (this run's checks and any problems
    with checks.toml), clearing requests and results left from an earlier run. Return the
    exchange folder."""
    exchange = folder / CHECKS_DIR_RELATIVE
    for name in ("requests", "running", "results"):
        shutil.rmtree(exchange / name, ignore_errors=True)
        (exchange / name).mkdir(parents=True, exist_ok=True)
    shutil.copy(CLIENT_SOURCE, exchange / CLIENT_NAME)
    listing = {"checks": [{"name": spec.name, "description": spec.description,
                           "timeout_minutes": spec.timeout_minutes}
                          for spec in specs.values()],
               "problems": problems}
    write_json_atomic(path=exchange / "checks.json", payload=listing)
    return exchange


# Run the checks a worker asks for during its run
@dataclass
class CheckWatcher:
    """
    A thread that runs the checks a worker requests while its agent runs (use it as a context
    manager around the run). Every WATCH_SECONDS it takes each request file once (moving it to
    running/), runs it if it names one of this run's checks, and writes its result. One check
    at a time; a second request waits. On exit, the check in progress finishes (bounded by its
    time limit) and requests not started get a "dropped" result.

    Attributes
    ----------
    folder : Path
        The worker's folder.
    specs : Dict[str, CheckSpec]
        This run's checks.
    runner : Callable[..., CheckResult]
        Runs one check (run_check; replaced in tests).
    interval : float
        Seconds between looks for requests.
    """

    folder   : Path
    specs    : Dict[str, CheckSpec]
    runner   : Callable[..., CheckResult] = run_check
    interval : float = WATCH_SECONDS
    _stop    : threading.Event = field(default_factory=threading.Event, init=False)
    _thread  : threading.Thread | None = field(default=None, init=False)

    def __enter__(self) -> CheckWatcher:
        self._thread = threading.Thread(target=self._watch, name="check-watcher", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._drop_waiting()

    # Look for requests until stopped
    def _watch(self) -> None:
        while not self._stop.is_set():
            taken = self._take_next()
            if taken is None:
                self._stop.wait(self.interval)
                continue
            self._handle(*taken)

    # Take the oldest request, once
    def _take_next(self) -> tuple[str, Dict[str, Any]] | None:
        exchange = self.folder / CHECKS_DIR_RELATIVE
        requests = sorted((exchange / "requests").glob("*.json"),
                          key=lambda path: path.stat().st_mtime)
        for path in requests:
            request_id = path.stem
            target = exchange / "running" / path.name
            try:
                os.rename(path, target)
            except OSError:
                continue  # Taken already, or gone
            if REQUEST_ID_PATTERN.match(request_id) is None:
                target.unlink(missing_ok=True)
                continue
            try:
                request = json.loads(target.read_text())
            except (OSError, ValueError):
                request = {}
            return request_id, request if isinstance(request, dict) else {}
        return None

    # Run one request and write its result
    def _handle(self, request_id: str, request: Dict[str, Any]) -> None:
        exchange = self.folder / CHECKS_DIR_RELATIVE
        name = str(request.get("check", ""))
        spec = self.specs.get(name)
        if spec is None:
            known = ", ".join(self.specs) or "none"
            result = CheckResult(id=request_id, check=name, exit_code=None, timed_out=False,
                                 seconds=0.0, tail="", log=None,
                                 error=f"{name!r} is not a check here. This run's checks: {known}")
        else:
            try:
                result = self.runner(spec=spec, folder=self.folder, request_id=request_id)
            except Exception as error:  # A platform fault must still answer the worker
                result = CheckResult(id=request_id, check=name, exit_code=None,
                                     timed_out=False, seconds=0.0, tail="", log=None,
                                     error=f"The platform could not run the check: {error}")
        write_json_atomic(path=exchange / "results" / f"{request_id}.json",
                          payload=asdict(result))
        (exchange / "running" / f"{request_id}.json").unlink(missing_ok=True)

    # Answer requests the run ended before
    def _drop_waiting(self) -> None:
        exchange = self.folder / CHECKS_DIR_RELATIVE
        for path in [*(exchange / "requests").glob("*.json"),
                     *(exchange / "running").glob("*.json")]:
            request_id = path.stem
            if REQUEST_ID_PATTERN.match(request_id) is None:
                path.unlink(missing_ok=True)
                continue
            try:
                name = str(json.loads(path.read_text()).get("check", ""))
            except (OSError, ValueError, AttributeError):
                name = ""
            write_json_atomic(path=exchange / "results" / f"{request_id}.json",
                              payload=asdict(CheckResult(
                                  id=request_id, check=name, exit_code=None, timed_out=False,
                                  seconds=0.0, tail="", log=None,
                                  error="Dropped: the run ended before the check started.")))
            path.unlink(missing_ok=True)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: docker is a fake script, or the runner is stubbed."""

    # Local imports used only by the test
    import tempfile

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

    # The container: host user, locked down, limits, only the folder, no network by default
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        command = build_check_command(spec=unit, folder=folder, check_id="c1", uid=1000,
                                      gid=1000)
        joined = " ".join(command)
        assert command[command.index("--user") + 1] == "1000:1000"
        assert "--cap-drop ALL" in joined and "no-new-privileges" in joined
        assert f"--pids-limit {PIDS_LIMIT}" in joined and f"--memory {MEMORY}" in joined
        assert "--network none" in joined and "PROXY" not in joined
        assert [command[i + 1] for i, a in enumerate(command) if a == "-v"] == [f"{folder}:/work"]
        assert [command[i + 1] for i, a in enumerate(command) if a == "-e"] == [
            "HOME=/work/.cache/checks/home"]
        assert command[-3:] == ["sh", "-c", "python -m pytest"]
        assert command[command.index("-w") + 1] == "/work"
        assert build_check_command(spec=CheckSpec(name="x", description="x", image="x",
                                                  command="x", workdir="site"),
                                   folder=folder, check_id="c")[-6:-4] == ["-w", "/work/site"]

        # .env is covered when there is one; registries use the proxied network
        (folder / ".env").write_text("SECRET=1\n")
        command = build_check_command(spec=specs["jekyll-build"], folder=folder, check_id="c2")
        mounts = [command[i + 1] for i, a in enumerate(command) if a == "-v"]
        assert mounts == [f"{folder}:/work", "/dev/null:/work/.env:ro"]
        assert command[command.index("--network") + 1] == CHECKS_NETWORK
        assert f"HTTPS_PROXY={PROXY_URL}" in command
        assert command[command.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"

    # The proxy's allowlist: each domain and its subdomains, anchored
    proxy_filter = build_proxy_filter(domains=["rubygems.org", "RubyGems.org", "pypi.org"])
    assert proxy_filter == "(^|\\.)pypi\\.org$\n(^|\\.)rubygems\\.org$\n"
    assert re.search(proxy_filter.splitlines()[1], "index.rubygems.org")
    assert not re.search(proxy_filter.splitlines()[1], "evilrubygems.org")

    # The proxy's config denies by default and reads the filter beside it
    with tempfile.TemporaryDirectory() as proxy_text:
        write_proxy_config(proxy_dir=Path(proxy_text))
        config = (Path(proxy_text) / "tinyproxy.conf").read_text()
        assert "FilterDefaultDeny Yes" in config and f"Port {PROXY_PORT}" in config
        assert "pypi\\.org" in (Path(proxy_text) / PROXY_FILTER).read_text()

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

    # run_check with a fake docker: exit code, tail and log; a slow one is stopped at its limit
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        fake = root / "docker"
        fake.write_text('#!/bin/sh\ncase "$1" in\n  pull) echo "pulled $2" ;;\n'
                        '  kill) exit 0 ;;\n'
                        '  run) if echo "$*" | grep -q slow; then sleep 30; fi;\n'
                        '       echo "line 1"; echo "line 2"; exit 2 ;;\nesac\n')
        fake.chmod(0o755)
        folder = root / "worker"
        folder.mkdir()
        slot_dir = root / "slots"
        result = run_check(spec=unit, folder=folder, request_id="r1", docker=str(fake),
                           slot_dir=slot_dir, proxy_dir=root / "proxy")
        assert (result.exit_code, result.timed_out, result.error) == (2, False, None)
        assert result.tail.endswith("line 1\nline 2") and "pulled python:3.12" in result.tail
        assert result.log == ".cache/checks/logs/r1.log"
        assert (folder / result.log).exists()
        slow = CheckSpec(name="slow", description="x", image="x", command="slow")
        result = run_check(spec=slow, folder=folder, request_id="r2", docker=str(fake),
                           slot_dir=slot_dir, proxy_dir=root / "proxy", timeout_seconds=2)
        assert result.timed_out and result.exit_code == TIMEOUT_EXIT
        assert "time limit ran out" in result.tail

        # A registries check opens the proxy to its domains while it runs, then closes it
        result = run_check(spec=specs["jekyll-build"], folder=folder, request_id="r3",
                           docker=str(fake), slot_dir=slot_dir, proxy_dir=root / "proxy")
        assert result.exit_code == 2
        filter_now = (root / "proxy" / PROXY_FILTER).read_text()
        assert "rubygems" not in filter_now and "registry\\.npmjs\\.org" in filter_now
        assert list((root / "proxy" / PROXY_RUNNING).iterdir()) == []

        # No slot frees before the limit: the check doesn't run
        held = [take_check_slot(slots=1, deadline=0, slot_dir=slot_dir)]
        result = run_check(spec=unit, folder=folder, request_id="r4", docker=str(fake),
                           slots=1, slot_dir=slot_dir, proxy_dir=root / "proxy",
                           timeout_seconds=0.1)
        assert result.exit_code is None and "slot" in (result.error or "")
        for slot_file in held:
            if slot_file is not None:
                slot_file.close()

    # The watcher, with run_check stubbed
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        exchange = prepare_exchange(folder=folder, specs=specs, problems=["one problem"])
        assert (exchange / CLIENT_NAME).exists()
        listing = json.loads((exchange / "checks.json").read_text())
        assert [check["name"] for check in listing["checks"]] == ["jekyll-build", "unit"]
        assert listing["problems"] == ["one problem"]
        ran: List[str] = []
        gate = threading.Event()
        def runner(spec: CheckSpec, folder: Path, request_id: str) -> CheckResult:
            ran.append(request_id)
            if request_id == "b":
                gate.wait(5)
            return CheckResult(id=request_id, check=spec.name, exit_code=0, timed_out=False,
                               seconds=0.1, tail="ok", log=None)
        def request(request_id: str, check: str) -> None:
            write_json_atomic(path=exchange / "requests" / f"{request_id}.json",
                              payload={"id": request_id, "check": check})
        def result_of(request_id: str) -> Dict[str, Any] | None:
            path = exchange / "results" / f"{request_id}.json"
            return json.loads(path.read_text()) if path.exists() else None
        def wait_for(request_id: str) -> Dict[str, Any]:
            for _ in range(200):
                found = result_of(request_id)
                if found is not None:
                    return found
                time.sleep(0.02)
            raise AssertionError(f"No result for {request_id}")
        with CheckWatcher(folder=folder, specs=specs, runner=runner, interval=0.01):
            request("a", "unit")
            assert wait_for("a")["exit_code"] == 0
            request("x", "deploy")
            unknown = wait_for("x")
            assert "not a check here" in unknown["error"]
            assert "jekyll-build, unit" in unknown["error"]
            request("b", "unit")
            for _ in range(200):
                if "b" in ran:
                    break
                time.sleep(0.02)
            request("c", "unit")
            time.sleep(0.1)
            assert result_of("c") is None and ran == ["a", "b"]
            gate.set()
            assert wait_for("b")["exit_code"] == 0 and wait_for("c")["exit_code"] == 0
            assert ran == ["a", "b", "c"]
        assert ran.count("a") == 1

        # On stop, a request not started is dropped
        watcher = CheckWatcher(folder=folder, specs=specs, runner=runner, interval=60)
        with watcher:
            time.sleep(0.05)
            request("late", "unit")
        dropped = result_of("late")
        assert dropped is not None and dropped["error"].startswith("Dropped")
        assert "late" not in ran

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
