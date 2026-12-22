# Documentation
"""
Self Update

Keeps the platform machine's copy of the platform identical to its main branch on GitHub, so a
merged change is live within one dispatcher cycle (15 minutes) with nobody deploying it by hand.

At the start of each timer cycle, update_platform:
1. Fetches, and stops if main has not moved.
2. Hard-resets the checkout to origin/main and removes untracked files. Ignored files (.venv,
   .env, caches) are kept. That copy is never edited by hand, so nothing is lost.
3. Reinstalls the package, with its dev extras, if pyproject.toml changed. If pytest is
   missing (an environment built without the dev extras), it installs them first.
4. Runs the platform's tests. If they fail, it resets back to the previous commit (and
   reinstalls again if needed), so a bad merge never stops the dispatcher, and reports the
   failure once per commit. If the tests could not run at all (no test runner, a timeout, a
   failed install), that is a deploy problem and not a failing commit: the running commit stays,
   the new one is retried each cycle, and the problem is reported once.
5. Restarts the always-running services that run the platform's code, the chat bridge and the
   pages (or reruns the service installer if it changed, which restarts them too), so every
   process runs the new code. The caller then restarts the cycle itself in the new code.

Only the timer's service updates itself, and only when config.toml's [dispatcher] turns on
`self_update`: then commands/install_services.py sets SELF_UPDATE_VARIABLE in its unit. A cycle
run by hand never touches the checkout. Turn it on only for a copy whose origin you control,
since every push to that main branch then runs here.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import List

# Regular imports
import sys
import subprocess
from pathlib import Path
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.folders import STATE_DIR
from simplesoftwarefactory.folders import CLONE_ROOT


# ------------------------------------
# --- Constants
# ------------------------------------

# Set by the timer's service unit; without it, nothing updates
SELF_UPDATE_VARIABLE = "SIMPLESF_SELF_UPDATE"

# Set after an update, when the cycle restarts itself in the new code
UPDATED_VARIABLE = "SIMPLESF_UPDATED"

# The branch the platform runs
BRANCH = "main"

# Files whose change needs more than a restart
PYPROJECT        = "pyproject.toml"
INSTALLER        = "src/simplesoftwarefactory/commands/install_services.py"
INSTALLER_MODULE = "simplesoftwarefactory.commands.install_services"

# The always-running services that run the platform's code (commands/install_services.py names
# them). Each keeps the code it started with until restarted; one that is not installed is skipped.
RESTART_UNITS = ("simplesf-discord.service", "simplesf-pages.service", "simplesf-speech.service")

# Seconds allowed for the install, the check for pytest, and the tests
INSTALL_TIMEOUT_SECONDS    = 600
HAS_PYTEST_TIMEOUT_SECONDS = 60
TEST_TIMEOUT_SECONDS       = 600

# Where the last commit whose tests failed is remembered, so it is reported once
FAILED_PATH = STATE_DIR / "deploy_failed_commit"

# Where a commit that could not be tested at all (no test runner, a timeout, a failed install) is
# remembered, so its problem is reported once. Such a commit is retried each cycle, not skipped.
PROBLEM_PATH = STATE_DIR / "deploy_problem_commit"


# ------------------------------------
# --- Data structures
# ------------------------------------

# What an update did
@dataclass(frozen=True)
class UpdateResult:
    """
    The result of bringing the platform up to date.

    --- Attributes ---
    old
        The commit running before.
    new
        The commit running after (the same as old if nothing changed or the update failed).
    error
        Why the new commit was not deployed, or None.
    """

    old   : str
    new   : str
    error : str | None


# ------------------------------------
# --- Helpers
# ------------------------------------

# Run a command in the platform's folder
def _run(arguments: List[str], timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """Run a command in the repo root and return the finished process."""
    return subprocess.run(arguments, cwd=CLONE_ROOT, capture_output=True, text=True,
                          timeout=timeout)


# Return the commit a ref points at
def _commit(ref: str) -> str:
    """Return the full hash of a git ref."""
    return _run(["git", "rev-parse", ref]).stdout.strip()


# Reset the checkout to a commit
def _reset(commit: str) -> None:
    """Hard-reset to a commit and remove untracked files (ignored files are kept)."""
    _run(["git", "reset", "-q", "--hard", commit])
    _run(["git", "clean", "-q", "-fd"])


# Reinstall the package, with its dev extras (pytest and ruff, which the tests need)
def _install() -> str | None:
    """Run the editable install with the dev extras. Return error text, or None."""
    pip = Path(sys.executable).parent / "pip"
    try:
        installed = _run([str(pip), "install", "-q", "-e", ".[dev]"],
                         timeout=INSTALL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return f"pip install timed out after {INSTALL_TIMEOUT_SECONDS} seconds"
    if installed.returncode != 0:
        return f"pip install failed: {installed.stderr.strip()[-500:]}"
    return None


# Whether this environment can import pytest (the dev extras are installed)
def _has_pytest() -> bool:
    """Return True if the platform's Python can import pytest."""
    try:
        found = _run([sys.executable, "-c", "import pytest"], timeout=HAS_PYTEST_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return found.returncode == 0


# Run the platform's tests
def _test() -> tuple[bool, str | None]:
    """
    Run the test suite. Return (ran, error): ran is True only when the tests ran to a verdict,
    and error is None if they pass. A missing runner, a timeout or a pytest crash is not a
    verdict: ran is False, so the commit is not marked as failing.
    """
    if not _has_pytest():
        return False, "pytest cannot be imported, even after installing the dev extras"
    try:
        tested = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                      timeout=TEST_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return False, f"the tests timed out after {TEST_TIMEOUT_SECONDS} seconds"
    output = (tested.stdout + tested.stderr).strip()[-800:]
    if tested.returncode == 1:
        return True, f"tests failed: {output}"
    if tested.returncode != 0:
        return False, f"pytest could not run (exit {tested.returncode}): {output}"
    return True, None


# ------------------------------------
# --- Functions
# ------------------------------------

# Bring this machine's copy up to date with main
def update_platform() -> UpdateResult:
    """
    Deploy the latest main if it passes the tests; otherwise keep the running commit.
    Writes to the platform's checkout and its virtual environment, and restarts its services.

    --- Returns ---
        What was running, what runs now, and any error.
    """

    # Only a clone updates itself: an installed package is upgraded by whatever installed it
    if CLONE_ROOT is None:
        return UpdateResult(old="", new="", error=None)

    # Fetch, and stop if main has not moved
    old = _commit(ref="HEAD")
    fetched = _run(["git", "fetch", "-q", "origin", BRANCH])
    if fetched.returncode != 0:
        return UpdateResult(old=old, new=old, error=f"git fetch failed: {fetched.stderr.strip()}")
    new = _commit(ref=f"origin/{BRANCH}")
    if new == old:
        return UpdateResult(old=old, new=old, error=None)

    # Skip a commit already known to fail, until main moves again
    if FAILED_PATH.exists() and FAILED_PATH.read_text().strip() == new:
        return UpdateResult(old=old, new=old, error=None)

    # Switch to it, reinstalling if the dependencies changed
    changed = _run(["git", "diff", "--name-only", old, new]).stdout.split()
    _reset(commit=new)
    error = _install() if PYPROJECT in changed else None

    # An environment built without the dev extras has no test runner: install them (once), then test
    if error is None and not _has_pytest():
        error = _install()
    ran = False
    if error is None:
        ran, error = _test()

    # The tests ran and failed: roll back, and remember the commit so it is reported once
    if error is not None and ran:
        _reset(commit=old)
        if PYPROJECT in changed:
            _install()
        FAILED_PATH.parent.mkdir(parents=True, exist_ok=True)
        FAILED_PATH.write_text(new + "\n")
        return UpdateResult(old=old, new=old, error=error)

    # Could not test or install it: a deploy problem, not a failing commit. Keep the running
    # commit, retry it next cycle, and report the problem once.
    if error is not None:
        _reset(commit=old)
        if PYPROJECT in changed:
            _install()
        reported = PROBLEM_PATH.exists() and PROBLEM_PATH.read_text().strip() == new
        PROBLEM_PATH.parent.mkdir(parents=True, exist_ok=True)
        PROBLEM_PATH.write_text(new + "\n")
        return UpdateResult(old=old, new=old, error=None if reported else error)

    # Restart the always-running services in the new code (try-restart leaves a stopped one stopped)
    if INSTALLER in changed:
        _run([sys.executable, "-m", INSTALLER_MODULE])
    else:
        for unit in RESTART_UNITS:
            _run(["systemctl", "--user", "try-restart", unit])

    # Return output
    FAILED_PATH.unlink(missing_ok=True)
    PROBLEM_PATH.unlink(missing_ok=True)
    result = UpdateResult(old=old, new=new, error=None)
    return result


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Checks the setup only: updating needs the real checkout."""

    # The checkout this module would update is the platform's own repo
    assert CLONE_ROOT is not None and (CLONE_ROOT / PYPROJECT).exists()
    assert (CLONE_ROOT / INSTALLER).exists()

    # Updating, with every command stubbed: a missing test runner is installed (with the dev
    # extras) and the commit deploys; a commit is marked failed only when its tests ran and
    # failed; a commit whose tests could not run keeps the running commit, is retried, and its
    # problem is reported once
    import tempfile
    world: dict = {"present": False, "install_ok": True, "tests": "pass", "changed": "",
                   "calls": []}

    def finished(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)

    def fake_run(arguments: List[str], timeout: float = 120) -> subprocess.CompletedProcess[str]:
        world["calls"].append(arguments)
        if arguments[:2] == ["git", "rev-parse"]:
            return finished(out=("old" if arguments[2] == "HEAD" else "new") + "\n")
        if arguments[:3] == ["git", "diff", "--name-only"]:
            return finished(out=world["changed"])
        if arguments[1:2] == ["install"]:
            world["present"] = world["install_ok"]
            return finished() if world["install_ok"] else finished(1, err="no index")
        if arguments[1:] == ["-c", "import pytest"]:
            return finished(0 if world["present"] else 1)
        if arguments[1:3] == ["-m", "pytest"]:
            if world["tests"] == "timeout":
                raise subprocess.TimeoutExpired(cmd=arguments, timeout=timeout)
            if world["tests"] == "fail":
                return finished(1, out="1 failed")
            if world["tests"] == "crash":
                return finished(3, err="internal error")
            return finished()
        return finished()

    def update(**settings: object) -> UpdateResult:
        world.update(settings)
        world["calls"] = []
        return update_platform()

    def ran_tests() -> bool:
        return any(call[1:3] == ["-m", "pytest"] for call in world["calls"])

    def installed_dev() -> bool:
        return any(".[dev]" in call for call in world["calls"])

    def restarted() -> List[str]:
        return [call[3] for call in world["calls"] if call[:3] == ["systemctl", "--user", "try-restart"]]

    saved = {name: globals()[name] for name in ("_run", "FAILED_PATH", "PROBLEM_PATH")}
    with tempfile.TemporaryDirectory() as folder_update:
        globals()["_run"] = fake_run
        globals()["FAILED_PATH"] = Path(folder_update) / "failed"
        globals()["PROBLEM_PATH"] = Path(folder_update) / "problem"
        failed, problem = Path(folder_update) / "failed", Path(folder_update) / "problem"
        try:
            # Pytest missing: the dev extras are installed before the tests, and the commit deploys
            result = update(present=False, install_ok=True, tests="pass", changed="")
            assert result == UpdateResult(old="old", new="new", error=None)
            assert installed_dev() and ran_tests()
            install_at = next(i for i, call in enumerate(world["calls"]) if ".[dev]" in call)
            test_at = next(i for i, call in enumerate(world["calls"])
                           if call[1:3] == ["-m", "pytest"])
            assert install_at < test_at and not failed.exists() and not problem.exists()

            # A deployed commit restarts every always-running service; a changed installer is
            # rerun in their place, as it restarts them itself
            assert restarted() == list(RESTART_UNITS)
            result = update(present=True, install_ok=True, tests="pass", changed=INSTALLER + "\n")
            assert result.new == "new" and restarted() == []
            assert [sys.executable, "-m", INSTALLER_MODULE] in world["calls"]

            # Tests that really fail: the commit is marked failed and rolled back, once
            failed.unlink(missing_ok=True)
            result = update(present=True, install_ok=True, tests="fail", changed="")
            assert result.new == "old" and result.error and result.error.startswith("tests failed")
            assert failed.read_text() == "new\n" and not problem.exists()
            assert ["git", "reset", "-q", "--hard", "old"] in world["calls"] and restarted() == []
            result = update(present=True, install_ok=True, tests="fail", changed="")
            assert result.error is None and not ran_tests()  # skipped while main is the same

            # The dev extras cannot be installed: a deploy problem, not a failing commit, reported
            # once; it is retried each cycle until it clears
            failed.unlink(missing_ok=True)
            problem.unlink(missing_ok=True)
            result = update(present=False, install_ok=False, tests="pass", changed="")
            assert result.new == "old" and result.error and result.error.startswith("pip install")
            assert not failed.exists() and problem.read_text() == "new\n"
            result = update(present=False, install_ok=False, tests="pass", changed="")
            assert result.error is None and installed_dev()  # retried, not reported again
            result = update(present=False, install_ok=True, tests="pass", changed="")
            assert result == UpdateResult(old="old", new="new", error=None)
            assert not problem.exists()

            # Tests that time out, or a pytest that crashes, are not a failing commit either
            for tests, prefix in (("timeout", "the tests timed out"),
                                  ("crash", "pytest could not run")):
                problem.unlink(missing_ok=True)
                result = update(present=True, install_ok=True, tests=tests, changed="")
                assert result.error and result.error.startswith(prefix)
                assert not failed.exists() and problem.read_text() == "new\n"
                problem.unlink(missing_ok=True)
        finally:
            for name, value in saved.items():
                globals()[name] = value

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
