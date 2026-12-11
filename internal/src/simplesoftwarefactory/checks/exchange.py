# Documentation
"""
Check Exchange

How a worker asks for a check from inside its sandbox: it drops a request file in `.cache/checks/` in its folder, and
a watcher thread on the platform's side runs the check and writes the result back.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from types import TracebackType

# Regular imports
import os
import json
import shutil
import threading
from pathlib import Path
from dataclasses import asdict, dataclass, field

# Local imports
from simplesoftwarefactory.checks.specs import CHECKS_DIR_RELATIVE, REQUEST_ID_PATTERN, WATCH_SECONDS
from simplesoftwarefactory.checks.specs import CheckResult, CheckSpec, write_json_atomic
from simplesoftwarefactory.checks.core import run_check


# The worker's command, copied into the exchange folder before each run
CLIENT_SOURCE = Path(__file__).with_name("check_client.py")


CLIENT_NAME   = "check"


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

    --- Attributes ---
    folder
        The worker's folder.
    specs
        This run's checks.
    runner
        Runs one check (run_check; replaced in tests).
    interval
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
            except Exception as error:  # noqa: BLE001 (any platform fault must still answer the worker)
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
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    import time

    # Two checks a project might declare
    specs = {
        "jekyll-build": CheckSpec(name="jekyll-build", description="The site", image="ruby:3.1", command="build"),
        "unit": CheckSpec(name="unit", description="Unit tests", image="python:3.12", command="python -m pytest"),
    }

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
