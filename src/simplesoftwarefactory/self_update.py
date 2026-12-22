# Documentation
"""
Self Update

Keeps the platform machine's copy of the platform identical to its main branch on GitHub, so a
merged change is live within one dispatcher cycle (15 minutes) with nobody deploying it by hand.

At the start of each timer cycle, update_platform:
1. Fetches, and stops if main has not moved.
2. Hard-resets the checkout to origin/main and removes untracked files. Ignored files (.venv,
   .env, caches) are kept. That copy is never edited by hand, so nothing is lost.
3. Reinstalls the package, with the extras it has (dev, and voice when its speech packages are
   there), if pyproject.toml changed. The reinstall uses the venv's pip, or uv when the venv has
   no pip (a venv made by uv). If pytest is missing (an environment built without the dev
   extras), it installs them first. A reinstall that cannot run at all is reported, not raised.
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
import shutil
import subprocess
import importlib.util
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


# The extras a reinstall keeps: dev (pytest and ruff, which the tests need), and voice when the install has
# its speech packages, found by importing one of them in this environment (the voice extra always has faster-whisper)
VOICE_MODULE = "faster_whisper"


# Say whether this environment has the voice extra
def has_voice_extra() -> bool:
    """Return True if the speech packages of the voice extra can be found in this environment."""
    return importlib.util.find_spec(VOICE_MODULE) is not None


# The environment's pip, if its venv has one
def find_pip() -> str | None:
    """Return the path of the platform's own pip, or None when its venv has none."""
    pip_path = Path(sys.executable).parent / "pip"
    return str(pip_path) if pip_path.exists() else None


# uv, if this machine has it on the PATH
def find_uv() -> str | None:
    """Return the path of uv, or None when it is not on the PATH."""
    return shutil.which("uv")


# Choose the command that reinstalls the package, from what this environment has
def get_installer_command(python: str, *, pip: str | None, uv: str | None, extras: str) -> List[str] | None:
    """
    Return the command for an editable reinstall of the package with the given extras: the environment's pip when it
    has one, else uv (which installs into the environment named by python), else None when neither exists.

    --- Arguments ---
    python
        The environment's Python, which the reinstall is for.
    pip
        The environment's pip, if it has one, else None.
    uv
        The path of uv, if this machine has it, else None.
    extras
        The extras to install, as the bracketed list, such as "[dev,voice]".
    --- Returns ---
        The command to run in the platform's folder, or None.
    """

    # Prefer the environment's own pip, then uv
    spec = f".{extras}"
    if pip is not None:
        return [pip, "install", "-q", "-e", spec]
    if uv is not None:
        return [uv, "pip", "install", "--python", python, "-q", "-e", spec]
    return None


# Reinstall the package with the extras it has
def _install() -> tuple[bool, str | None]:
    """
    Run the editable install with the extras this environment has. Return (ran, error): ran is True when the installer
    ran to a verdict, so a failure is the new pyproject's, and False when there was no installer or it could not run.
    """

    # Choose the installer and the extras this environment has
    extras = "[dev,voice]" if has_voice_extra() else "[dev]"
    pip = find_pip()
    command = get_installer_command(sys.executable, pip=pip, uv=find_uv(), extras=extras)
    if command is None:
        return False, f"this environment has neither pip nor uv to reinstall with ({sys.executable})"

    # Run it, and say why if it could not run or failed
    name = "pip install" if pip is not None else "uv pip install"
    try:
        installed = _run(command, timeout=INSTALL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return False, f"{name} timed out after {INSTALL_TIMEOUT_SECONDS} seconds"
    except OSError as error:
        return False, f"{name} could not run: {error}"
    if installed.returncode != 0:
        return True, f"{name} failed: {installed.stderr.strip()[-500:]}"
    return True, None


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
    ran, error = _install() if PYPROJECT in changed else (False, None)

    # An environment built without the dev extras has no test runner: install them (once), then test.
    # That install is the environment's problem, so a failure there is never the commit's
    if error is None and not _has_pytest():
        ran, error = False, _install()[1]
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
                   "calls": [], "pip": True, "uv": False, "voice": False, "install_raises": False}

    def finished(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)

    def fake_run(arguments: List[str], timeout: float = 120) -> subprocess.CompletedProcess[str]:
        world["calls"].append(arguments)
        if arguments[:2] == ["git", "rev-parse"]:
            return finished(out=("old" if arguments[2] == "HEAD" else "new") + "\n")
        if arguments[:3] == ["git", "diff", "--name-only"]:
            return finished(out=world["changed"])
        if "install" in arguments[:3]:
            if world["install_raises"]:
                raise FileNotFoundError(arguments[0])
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

    def stub_pip() -> str | None:
        return "/venv/bin/pip" if world["pip"] else None

    def stub_uv() -> str | None:
        return "/usr/bin/uv" if world["uv"] else None

    def stub_voice() -> bool:
        return bool(world["voice"])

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

    saved = {name: globals()[name] for name in ("_run", "FAILED_PATH", "PROBLEM_PATH",
                                                "find_pip", "find_uv", "has_voice_extra")}
    with tempfile.TemporaryDirectory() as folder_update:
        globals()["_run"] = fake_run
        globals()["find_pip"] = stub_pip
        globals()["find_uv"] = stub_uv
        globals()["has_voice_extra"] = stub_voice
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

            # A reinstall with no pip in the venv goes through uv, into this venv, with the extras it has
            failed.unlink(missing_ok=True)
            result = update(pip=False, uv=True, voice=True, present=True, install_ok=True, tests="pass",
                            changed=PYPROJECT + "\n")
            assert result == UpdateResult(old="old", new="new", error=None)
            uv_calls = [call for call in world["calls"] if call[:1] == ["/usr/bin/uv"]]
            assert uv_calls == [["/usr/bin/uv", "pip", "install", "--python", sys.executable, "-q", "-e",
                                 ".[dev,voice]"]]
            assert not failed.exists() and not problem.exists()

            # The install keeps only the extras it has: voice is left out without its packages
            update(pip=True, uv=False, voice=False, present=True, install_ok=True, tests="pass",
                   changed=PYPROJECT + "\n")
            assert any(call[:1] == ["/venv/bin/pip"] and call[-1] == ".[dev]" for call in world["calls"])

            # Neither pip nor uv: the commit is not blamed, the problem is reported once, and nothing raises
            result = update(pip=False, uv=False, present=True, install_ok=True, tests="pass",
                            changed=PYPROJECT + "\n")
            assert result.new == "old" and result.error and result.error.startswith(
                "this environment has neither pip nor uv")
            assert not failed.exists() and problem.read_text() == "new\n"
            result = update(pip=False, uv=False, present=True, install_ok=True, tests="pass",
                            changed=PYPROJECT + "\n")
            assert result.error is None and result.new == "old"
            problem.unlink(missing_ok=True)

            # An installer that cannot start (the file is gone) is reported the same way, not raised
            result = update(pip=True, install_raises=True, present=True, install_ok=True, tests="pass",
                            changed=PYPROJECT + "\n")
            assert result.new == "old" and result.error and result.error.startswith("pip install could not run")
            assert not failed.exists() and problem.read_text() == "new\n"
            world["install_raises"] = False
            problem.unlink(missing_ok=True)

            # A pyproject that the installer rejects is a failing commit: rolled back and marked failed,
            # like a failing test, and the old install is put back
            result = update(install_ok=False, present=True, tests="pass", changed=PYPROJECT + "\n")
            assert result.new == "old" and result.error and result.error.startswith("pip install failed")
            assert failed.read_text() == "new\n" and not problem.exists()
            assert ["git", "reset", "-q", "--hard", "old"] in world["calls"]
            assert sum(1 for call in world["calls"] if "install" in call[:3]) == 2
            result = update(install_ok=False, present=True, tests="pass", changed=PYPROJECT + "\n")
            assert result.error is None  # skipped while main is the same
            failed.unlink(missing_ok=True)

            # The extras are chosen from what the environment has, for the pip path too
            result = update(voice=True, present=True, install_ok=True, tests="pass", changed=PYPROJECT + "\n")
            assert result.new == "new" and any(call[-1] == ".[dev,voice]" for call in world["calls"])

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

    # The installer and its extras: the environment's pip first, then uv, else nothing
    assert get_installer_command("py", pip="/v/pip", uv="/u/uv", extras="[dev]") == [
        "/v/pip", "install", "-q", "-e", ".[dev]"]
    assert get_installer_command("py", pip=None, uv="/u/uv", extras="[dev,voice]") == [
        "/u/uv", "pip", "install", "--python", "py", "-q", "-e", ".[dev,voice]"]
    assert get_installer_command("py", pip=None, uv=None, extras="[dev]") is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
