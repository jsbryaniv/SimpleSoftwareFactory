# Documentation
"""
Docker Check Engine

Runs a check in a locked-down Docker container: the host user, no capabilities, resource limits, only the worker's
folder, and no network or only package registries through an allowlisting proxy.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
import os
import re
import time
import uuid
import subprocess
from pathlib import Path

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.agents.engines.claude_code import PACKAGE_DOMAINS
from simplesoftwarefactory.utils.locks import wait_for_lock
from simplesoftwarefactory.checks.specs import CHECKS_DIR_RELATIVE, DEFAULT_MAX_CHECKS, NETWORK_REGISTRIES
from simplesoftwarefactory.checks.specs import SLOT_DIR, TIMEOUT_EXIT
from simplesoftwarefactory.checks.specs import CheckResult, CheckSpec
from simplesoftwarefactory.checks.specs import build_result, get_log_path, take_check_slot


# The checks' network and its proxy (scripts/install_services.py installs both)
CHECKS_NETWORK  = "ssf-checks"


PROXY_CONTAINER = "ssf-checks-proxy"


PROXY_PORT      = 8888


PROXY_URL       = f"http://{PROXY_CONTAINER}:{PROXY_PORT}"


PROXY_DIR       = STATE_HOME / "simplesoftwarefactory" / "checks-proxy"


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


# Seconds a stopped container is given to go
KILL_TIMEOUT_SECONDS = 30


# Build the docker command for one check
def build_check_command(spec: CheckSpec, folder: Path, check_id: str, *,
                        uid: int | None = None, gid: int | None = None) -> List[str]:
    """
    Return the `docker run` command for one check on a worker's folder: the host user, no
    capabilities or new privileges, limits, only the folder (its .env covered), and no network
    or the checks' proxied network.

    --- Arguments ---
    spec
        The check.
    folder
        The worker's folder (absolute), mounted at /work.
    check_id
        Names the container, so it can be stopped.
    uid, gid : int | None
        The user to run as; None for this process's (the host user's).
    --- Returns ---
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
    lock = wait_for_lock(path=proxy_dir / "filter.lock")
    assert lock is not None  # No deadline: the wait ends only with the lock
    with lock:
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


# Run one check and record its output
def run_check_docker(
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

    --- Arguments ---
    spec
        The check.
    folder
        The folder it runs on (a worker's, or run_check.py's scratch checkout).
    request_id
        The request's ID, naming the log.
    slots
        Checks allowed at once across the platform.
    docker
        The docker command (replaced in tests).
    slot_dir, proxy_dir : Path
        Where the slot locks and the proxy's filter live (replaced in tests).
    timeout_seconds
        The time limit; None for the check's own.
    --- Returns ---
        How it ended.
    """

    # The log, and the time limit
    started = time.monotonic()
    limit = timeout_seconds if timeout_seconds is not None else spec.timeout_minutes * 60.0
    deadline = started + limit
    log_path = get_log_path(folder=folder, request_id=request_id)
    def finish(exit_code: int | None, timed_out: bool, error: str | None = None) -> CheckResult:
        return build_result(spec, folder, request_id, started=started, exit_code=exit_code, is_timed_out=timed_out,
                            error=error)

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
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from simplesoftwarefactory.checks.specs import parse_checks

    # Two checks to run: one without network, one that reaches package registries
    specs, _ = parse_checks(text="""
        [checks.jekyll-build]
        description = "The site through Jekyll"
        image = "ruby:3.1"
        command = "bundle exec jekyll build"
        network = "registries"
        extra_domains = ["rubygems.org", "index.rubygems.org"]

        [checks.unit]
        description = "Unit tests"
        image = "python:3.12"
        command = "python -m pytest"
    """)
    unit = specs["unit"]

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
        result = run_check_docker(spec=unit, folder=folder, request_id="r1", docker=str(fake),
                           slot_dir=slot_dir, proxy_dir=root / "proxy")
        assert (result.exit_code, result.timed_out, result.error) == (2, False, None)
        assert result.tail.endswith("line 1\nline 2") and "pulled python:3.12" in result.tail
        assert result.log == ".cache/checks/logs/r1.log"
        assert (folder / result.log).exists()
        slow = CheckSpec(name="slow", description="x", image="x", command="slow")
        result = run_check_docker(spec=slow, folder=folder, request_id="r2", docker=str(fake),
                           slot_dir=slot_dir, proxy_dir=root / "proxy", timeout_seconds=2)
        assert result.timed_out and result.exit_code == TIMEOUT_EXIT
        assert "time limit ran out" in result.tail

        # A registries check opens the proxy to its domains while it runs, then closes it
        result = run_check_docker(spec=specs["jekyll-build"], folder=folder, request_id="r3",
                           docker=str(fake), slot_dir=slot_dir, proxy_dir=root / "proxy")
        assert result.exit_code == 2
        filter_now = (root / "proxy" / PROXY_FILTER).read_text()
        assert "rubygems" not in filter_now and "registry\\.npmjs\\.org" in filter_now
        assert list((root / "proxy" / PROXY_RUNNING).iterdir()) == []

        # No slot frees before the limit: the check doesn't run
        held = [take_check_slot(slots=1, deadline=0, slot_dir=slot_dir)]
        result = run_check_docker(spec=unit, folder=folder, request_id="r4", docker=str(fake),
                           slots=1, slot_dir=slot_dir, proxy_dir=root / "proxy",
                           timeout_seconds=0.1)
        assert result.exit_code is None and "slot" in (result.error or "")
        for slot_file in held:
            if slot_file is not None:
                slot_file.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
