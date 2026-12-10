# Documentation
"""
Checks

The public entry point for running a check: a named build or test a project declares, run on a folder of its code.
Each way of running one is an engine in `engines/`; this file lists them in a router and exposes one function,
`run_check`, that runs the chosen engine. What a check is and how a worker asks for one are shared by every engine
(`specs.py`, `exchange.py`).
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from pathlib import Path
    from simplesoftwarefactory.checks.specs import CheckSpec

# Local imports
from simplesoftwarefactory.utils.function_router import FunctionRouterBase
from simplesoftwarefactory.utils.function_router import EngineChoice
from simplesoftwarefactory.checks.specs import DEFAULT_MAX_CHECKS, CheckResult


# Route "run one check on a folder" to its engine
class RunCheckRouter(FunctionRouterBase[CheckResult]):
    """The check engines for this operation, each loaded only when it runs."""

    # Load the docker engine
    def docker(self) -> Callable[..., CheckResult]:
        from simplesoftwarefactory.checks.engines.docker import run_check_docker
        return run_check_docker

    # Load the local engine
    def local(self) -> Callable[..., CheckResult]:
        from simplesoftwarefactory.checks.engines.local import run_check_local
        return run_check_local


# The routers every check call goes through
_ROUTER_RUN_CHECK = RunCheckRouter()


# Run one check and record its output
def run_check(
        spec: CheckSpec,
        folder: Path,
        request_id: str,
        *,
        engine: EngineChoice = "docker",
        slots: int = DEFAULT_MAX_CHECKS,
        timeout_seconds: float | None = None,
        **options: object,
    ) -> CheckResult:
    """
    Run a check on a folder and say how it ended. Its output is kept in `.cache/checks/logs/<id>.log` in the folder.

    --- Arguments ---
    spec
        The check.
    folder
        The folder it runs on.
    request_id
        The request's ID, naming the log.
    engine
        How the check is run, as its route method or its name.
    slots
        Checks allowed at once across the platform.
    timeout_seconds
        The time limit, which counts the wait for a slot. None uses the check's own.
    options
        Options only one engine takes, such as where its lock files live.
    --- Returns ---
        How the check ended.
    """

    # Run the chosen engine
    result = _ROUTER_RUN_CHECK.route(engine)(
        spec,
        folder,
        request_id,
        slots=slots,
        timeout_seconds=timeout_seconds,
        **options,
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
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.checks.specs import CheckSpec
    from simplesoftwarefactory.checks.engines.local import run_check_local

    # Every engine takes the arguments the public function passes
    _ROUTER_RUN_CHECK.check_engines(reference=run_check_local)

    # A check runs through the router by engine name
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        folder = root / "work"
        folder.mkdir()
        spec = CheckSpec(name="hello", description="Says hello", image="none", command="echo hello")
        result = run_check(spec, folder, "r1", engine="local", slot_dir=root / "slots")
        assert result.exit_code == 0 and result.tail.endswith("hello")

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
