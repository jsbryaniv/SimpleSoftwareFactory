# Documentation
"""
Check Client

The worker's `check` command: asks the platform to run one of the project's checks (a real
build or test in a container, checks.py) and prints its result. The launcher copies this file
to `.cache/checks/check` in the worker's folder before each run, so either agent runs it the same
way from the repo root, with the Python it already has (standard library only):

    python3 .cache/checks/check --list            # the checks available on this run
    python3 .cache/checks/check jekyll-build      # run one and wait for its result
    python3 .cache/checks/check --result <id>     # wait again for one still running

It writes `requests/<id>.json` atomically and waits for `results/<id>.json`, printing a line every
30 seconds. It waits at most 8 minutes, because Claude Code stops a command after 10; if the
check is still running then, it says how to wait again and exits 3. Otherwise it prints the
exit code, the time taken, the last lines of output and the log's path, and exits with the
check's own status (124 if its time limit stopped it, 2 if it didn't run).
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import os
import sys
import json
import time
import uuid
import argparse
from pathlib import Path


# ------------------------------------
# --- Constants
# ------------------------------------

# The exchange folder: where this file is copied to
EXCHANGE = Path(__file__).resolve().parent

# The command that starts Python on this system, for the lines that say what to run next
PYTHON = "python" if os.name == "nt" else "python3"

# How long to wait in one call, and how often to say so, in seconds
WAIT_SECONDS     = 8 * 60
PROGRESS_SECONDS = 30
POLL_SECONDS     = 1.0

# Exit codes of this command itself
EXIT_STILL_RUNNING = 3
EXIT_NOT_RUN       = 2


# ------------------------------------
# --- Functions
# ------------------------------------

# Print this run's checks
def list_checks(exchange: Path) -> int:
    """Print the checks in checks.json, and any problems with checks.toml. Return 0."""
    listing = json.loads((exchange / "checks.json").read_text())
    for check in listing.get("checks", []):
        print(f"{check['name']}: {check['description']} (up to {check['timeout_minutes']} min)")
    if len(listing.get("checks", [])) == 0:
        print("This project has no checks.")
    for problem in listing.get("problems", []):
        print(f"checks.toml has a problem: {problem}")
    return 0


# Ask for a check
def request_check(exchange: Path, name: str) -> str:
    """Write a request for the check, atomically. Return its ID."""
    request_id = uuid.uuid4().hex[:16]
    requests = exchange / "requests"
    requests.mkdir(parents=True, exist_ok=True)
    temporary = requests / f".{request_id}.tmp"
    temporary.write_text(json.dumps({"id": request_id, "check": name}) + "\n")
    temporary.replace(requests / f"{request_id}.json")
    return request_id


# Wait for a check's result and print it
def wait_for_result(exchange: Path, request_id: str, *, wait_seconds: float = WAIT_SECONDS,
                    progress_seconds: float = PROGRESS_SECONDS,
                    poll_seconds: float = POLL_SECONDS) -> int:
    """Wait for results/<id>.json, then print it. Return the check's exit status, or
    EXIT_STILL_RUNNING if it didn't end in time."""

    # Wait, saying so now and then
    path = exchange / "results" / f"{request_id}.json"
    started = time.monotonic()
    said = started
    while not path.exists():
        now = time.monotonic()
        if now - started >= wait_seconds:
            print(f"Still running: {PYTHON} .cache/checks/check --result {request_id}")
            return EXIT_STILL_RUNNING
        if now - said >= progress_seconds:
            print(f"Waiting for check {request_id} ({now - started:.0f} s so far)...", flush=True)
            said = now
        time.sleep(poll_seconds)

    # Print the result
    result = json.loads(path.read_text())
    if result.get("error"):
        print(f"Check {result.get('check')!r}: {result['error']}")
    if result.get("tail"):
        print(result["tail"])
    if result.get("exit_code") is None:
        return EXIT_NOT_RUN
    stopped = " (stopped by its time limit)" if result.get("timed_out") else ""
    print(f"\nCheck {result['check']!r} exited with {result['exit_code']}{stopped} after "
          f"{result['seconds']:.0f} s. Full log: {result.get('log')}")
    return int(result["exit_code"])


# Define main entry point
def main(arguments: list[str] | None = None, exchange: Path = EXCHANGE) -> int:
    """Entrypoint for this command. Return its exit status."""
    parser = argparse.ArgumentParser(prog="check", description="Run one of this project's "
                                     "checks (a real build or test) and print its result.")
    parser.add_argument("name", nargs="?", help="The check to run.")
    parser.add_argument("--list", action="store_true", help="List this run's checks.")
    parser.add_argument("--result", metavar="ID", help="Wait again for a check still running.")
    options = parser.parse_args(arguments)
    if options.list:
        return list_checks(exchange=exchange)
    if options.result:
        return wait_for_result(exchange=exchange, request_id=options.result)
    if not options.name:
        parser.print_usage()
        return EXIT_NOT_RUN
    request_id = request_check(exchange=exchange, name=options.name)
    print(f"Started check {options.name!r} ({request_id}).", flush=True)
    return wait_for_result(exchange=exchange, request_id=request_id)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. A fake watcher thread answers the requests."""

    # Local imports used only by the test
    import io
    import tempfile
    import threading
    import contextlib

    with tempfile.TemporaryDirectory() as folder_text:
        exchange = Path(folder_text)
        (exchange / "checks.json").write_text(json.dumps({
            "checks": [{"name": "unit", "description": "Unit tests", "timeout_minutes": 5}],
            "problems": ["slow: timeout_minutes must be 1 to 60, got 90"]}))

        # --list reads checks.json
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(arguments=["--list"], exchange=exchange) == 0
        assert "unit: Unit tests (up to 5 min)" in output.getvalue()
        assert "checks.toml has a problem: slow" in output.getvalue()

        # A fake watcher answers each request it finds; the request is written whole
        def watcher() -> None:
            for _ in range(500):
                for path in (exchange / "requests").glob("*.json"):
                    request = json.loads(path.read_text())
                    path.unlink()
                    results = exchange / "results"
                    results.mkdir(exist_ok=True)
                    (results / f"{request['id']}.json").write_text(json.dumps({
                        "id": request["id"], "check": request["check"], "exit_code": 1,
                        "timed_out": False, "seconds": 3.0, "tail": "1 failed",
                        "log": ".cache/checks/logs/x.log", "error": None}))
                    return
                time.sleep(0.01)
        thread = threading.Thread(target=watcher)
        thread.start()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(arguments=["unit"], exchange=exchange) == 1
        thread.join()
        assert "1 failed" in output.getvalue() and "exited with 1" in output.getvalue()
        assert list((exchange / "requests").glob("*.tmp")) == []

        # A result that never comes: "Still running", exit 3
        request_id = request_check(exchange=exchange, name="unit")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = wait_for_result(exchange=exchange, request_id=request_id, wait_seconds=0.05,
                                     poll_seconds=0.01)
        assert status == EXIT_STILL_RUNNING
        assert f"Still running: {PYTHON} .cache/checks/check --result {request_id}" in (
            output.getvalue())

        # A check that didn't run says why, and exits 2
        (exchange / "results" / "z.json").write_text(json.dumps({
            "id": "z", "check": "deploy", "exit_code": None, "timed_out": False, "seconds": 0,
            "tail": "", "log": None, "error": "'deploy' is not a check here."}))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(arguments=["--result", "z"], exchange=exchange) == EXIT_NOT_RUN
        assert "not a check here" in output.getvalue()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly (the copy in the worker's folder has no __name__ trick to do)
if __name__ == "__main__":
    sys.exit(main())
