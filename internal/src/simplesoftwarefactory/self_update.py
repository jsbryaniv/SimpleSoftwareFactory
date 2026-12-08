# Documentation
"""
Self Update

Keeps the platform machine's copy of the platform identical to its main branch on GitHub, so a
merged change is live within one dispatcher cycle (15 minutes) with nobody deploying it by hand.

At the start of each timer cycle, update_platform:
1. Fetches, and stops if main has not moved.
2. Hard-resets the checkout to origin/main and removes untracked files. Ignored files (.venv,
   .env, caches) are kept. That copy is never edited by hand, so nothing is lost.
3. Reinstalls the package if internal/pyproject.toml changed.
4. Runs the platform's tests. If they fail, it resets back to the previous commit (and
   reinstalls again if needed), so a bad merge never stops the dispatcher, and reports the
   failure once per commit.
5. Restarts the Discord bridge (or reruns the service installer if it changed), so every
   process runs the new code. The caller then restarts the cycle itself in the new code.

Only the timer's service updates itself, and only when platform.toml's [dispatcher] turns on
`self_update`: then scripts/install_services.py sets SELF_UPDATE_VARIABLE in its unit. A cycle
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
from simplesoftwarefactory import state
from simplesoftwarefactory.settings import REPO_ROOT


# ------------------------------------
# --- Constants
# ------------------------------------

# Set by the timer's service unit; without it, nothing updates
SELF_UPDATE_VARIABLE = "SSF_SELF_UPDATE"

# Set after an update, when the cycle restarts itself in the new code
UPDATED_VARIABLE = "SSF_UPDATED"

# The branch the platform runs
BRANCH = "main"

# Files whose change needs more than a restart
PYPROJECT  = "internal/pyproject.toml"
INSTALLER  = "scripts/install_services.py"

# The Discord bridge's service
BRIDGE_UNIT = "ssf-discord.service"

# Seconds allowed for the install and the tests
INSTALL_TIMEOUT_SECONDS = 600
TEST_TIMEOUT_SECONDS    = 600

# Where the last commit that failed to deploy is remembered, so it is reported once
FAILED_PATH = state.STATE_HOME / "simplesoftwarefactory" / "deploy_failed_commit"


# ------------------------------------
# --- Data structures
# ------------------------------------

# What an update did
@dataclass(frozen=True)
class UpdateResult:
    """
    The result of bringing the platform up to date.

    Attributes
    ----------
    old : str
        The commit running before.
    new : str
        The commit running after (the same as old if nothing changed or the update failed).
    error : str | None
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
    return subprocess.run(arguments, cwd=REPO_ROOT, capture_output=True, text=True,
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


# Reinstall the package
def _install() -> str | None:
    """Run the editable install. Return error text, or None."""
    pip = Path(sys.executable).parent / "pip"
    installed = _run([str(pip), "install", "-q", "-e", "internal[dev]"],
                     timeout=INSTALL_TIMEOUT_SECONDS)
    if installed.returncode != 0:
        return f"pip install failed: {installed.stderr.strip()[-500:]}"
    return None


# Run the platform's tests
def _test() -> str | None:
    """Run the test suite. Return error text, or None if it passes."""
    tested = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "internal"],
                  timeout=TEST_TIMEOUT_SECONDS)
    if tested.returncode != 0:
        return f"tests failed: {(tested.stdout + tested.stderr).strip()[-800:]}"
    return None


# ------------------------------------
# --- Functions
# ------------------------------------

# Bring this machine's copy up to date with main
def update_platform() -> UpdateResult:
    """
    Deploy the latest main if it passes the tests; otherwise keep the running commit.
    Writes to the platform's checkout, its virtual environment and the bridge's service.

    Returns
    -------
    UpdateResult
        What was running, what runs now, and any error.
    """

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
    if error is None:
        error = _test()

    # Roll back on failure, and remember the commit so it is reported once
    if error is not None:
        _reset(commit=old)
        if PYPROJECT in changed:
            _install()
        FAILED_PATH.parent.mkdir(parents=True, exist_ok=True)
        FAILED_PATH.write_text(new + "\n")
        return UpdateResult(old=old, new=old, error=error)

    # Restart the long-running bridge in the new code
    if INSTALLER in changed:
        _run([sys.executable, str(REPO_ROOT / INSTALLER)])
    else:
        _run(["systemctl", "--user", "restart", BRIDGE_UNIT])

    # Return output
    FAILED_PATH.unlink(missing_ok=True)
    result = UpdateResult(old=old, new=new, error=None)
    return result


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Checks the setup only: updating needs the real checkout."""

    # The checkout this module would update is the platform's own repo
    assert (REPO_ROOT / ".git").exists() and (REPO_ROOT / PYPROJECT).exists()
    assert (REPO_ROOT / INSTALLER).exists()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
