# Documentation
"""
Local Check Engine

Runs a check as a plain process on this machine, for installs without Docker. The check's command runs in the
platform's own shell, in the folder, as the platform's user: nothing confines it, so its image and network settings
are not applied and the tools it needs must already be installed. Use it only for projects whose checks you trust.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from pathlib import Path
    from simplesoftwarefactory.checks.specs import CheckResult, CheckSpec

# Regular imports
import os
import time

# Local imports
from simplesoftwarefactory.utils.processes import run_command
from simplesoftwarefactory.checks.specs import DEFAULT_MAX_CHECKS, SLOT_DIR, TIMEOUT_EXIT
from simplesoftwarefactory.checks.specs import build_result, get_log_path, take_check_slot


# Build the shell command that runs a check's command line
def get_shell_command(command: str) -> List[str]:
    """Return the program and arguments that run a command line in this machine's shell."""
    if os.name == "nt":
        shell_command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
    else:
        shell_command = ["sh", "-c", command]
    return shell_command


# Run one check as a plain process and record its output
def run_check_local(
        spec: CheckSpec,
        folder: Path,
        request_id: str,
        *,
        slots: int = DEFAULT_MAX_CHECKS,
        slot_dir: Path = SLOT_DIR,
        timeout_seconds: float | None = None,
    ) -> CheckResult:
    """
    Run a check on a folder as a process of this machine: take a check slot, run the command in the check's working
    folder, and stop it and everything it started at its time limit.

    --- Arguments ---
    spec
        The check.
    folder
        The folder it runs on.
    request_id
        The request's ID, naming the log.
    slots
        Checks allowed at once across the platform.
    slot_dir
        Where the slot locks live.
    timeout_seconds
        The time limit, which counts the wait for a slot. None uses the check's own.
    --- Returns ---
        How the check ended.
    """

    # Set the time limit and the log
    started = time.monotonic()
    limit = timeout_seconds if timeout_seconds is not None else spec.timeout_minutes * 60.0
    deadline = started + limit
    log_path = get_log_path(folder=folder, request_id=request_id)

    # Wait for a slot; without one the check does not run
    slot_file = take_check_slot(slots=slots, deadline=deadline, slot_dir=slot_dir)
    if slot_file is None:
        result = build_result(
            spec,
            folder,
            request_id,
            started=started,
            exit_code=None,
            is_timed_out=True,
            error="No check slot freed up before the check's time limit.",
        )
        return result

    # Run the command, writing everything it prints to the log
    try:
        with open(log_path, "w") as log:
            log.write(f"$ {spec.command}\n")
            log.flush()
            ended = run_command(
                get_shell_command(command=spec.command),
                folder=folder / spec.workdir,
                timeout_seconds=max(1.0, deadline - time.monotonic()),
                output=log,
            )
            if ended.is_timed_out:
                log.write(f"\nStopped: the check's {limit / 60:.0f}-minute time limit ran out.\n")
    finally:
        slot_file.close()

    # Say how it ended
    result = build_result(
        spec,
        folder,
        request_id,
        started=started,
        exit_code=TIMEOUT_EXIT if ended.is_timed_out else ended.code,
        is_timed_out=ended.is_timed_out,
    )

    # Return output
    return result


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import sys
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.checks.specs import CheckSpec

    # Set up a folder with a subfolder to run in
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        folder = root / "work"
        (folder / "site").mkdir(parents=True)
        slot_dir = root / "slots"
        python = f'"{sys.executable}"'

        # A failing check reports its exit code and the end of its output
        failing = CheckSpec(
            name="unit",
            description="Unit tests",
            image="none",
            command=f"{python} -c \"print('line 1'); print('line 2'); raise SystemExit(2)\"",
        )
        result = run_check_local(failing, folder, "r1", slot_dir=slot_dir)
        assert (result.exit_code, result.timed_out, result.error) == (2, False, None)
        assert result.tail.endswith("line 1\nline 2")
        assert result.log is not None and (folder / result.log).exists()

        # A check runs in its working folder
        placed = CheckSpec(
            name="where",
            description="Says where it runs",
            image="none",
            command=f"{python} -c \"import os; print(os.path.basename(os.getcwd()))\"",
            workdir="site",
        )
        assert run_check_local(placed, folder, "r2", slot_dir=slot_dir).tail.endswith("site")

        # A slow check is stopped at its limit
        slow = CheckSpec(
            name="slow",
            description="Sleeps",
            image="none",
            command=f"{python} -c \"import time; time.sleep(30)\"",
        )
        result = run_check_local(slow, folder, "r3", slot_dir=slot_dir, timeout_seconds=1)
        assert result.timed_out and result.exit_code == TIMEOUT_EXIT
        assert "time limit ran out" in result.tail

        # With every slot taken until the limit, the check does not run
        held = take_check_slot(slots=1, deadline=0, slot_dir=slot_dir)
        assert held is not None
        result = run_check_local(failing, folder, "r4", slots=1, slot_dir=slot_dir, timeout_seconds=0.1)
        assert result.exit_code is None and "slot" in (result.error or "")
        held.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
