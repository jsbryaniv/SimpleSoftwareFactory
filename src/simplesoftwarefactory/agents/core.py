# Documentation
"""
Agents

The public entry point for running an agent: one session of an agent tool, in a folder, on a task. Each agent tool is
an engine in `engines/`; this file lists them in a router and exposes one function, `run_agent`, that runs the chosen
engine. What the agent was asked and what it reports back (its outcome file) are the caller's business: an engine only
starts the tool, waits, and says what happened.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple
    from pathlib import Path
    from simplesoftwarefactory.accounts import Account

# Local imports
from simplesoftwarefactory.utils.function_router import FunctionRouterBase
from simplesoftwarefactory.utils.function_router import EngineChoice
from simplesoftwarefactory.datatypes.runs import AgentRun



# Route "run an agent once on a task" to its engine
class RunAgentRouter(FunctionRouterBase[AgentRun]):
    """The agent engines for this operation, each loaded only when it runs."""

    # Load the memory engine
    def memory(self) -> Callable[..., AgentRun]:
        from simplesoftwarefactory.agents.engines.memory import run_agent_memory
        return run_agent_memory

    # Load the claude code engine
    def claude_code(self) -> Callable[..., AgentRun]:
        from simplesoftwarefactory.agents.engines.claude_code import run_agent_claude_code
        return run_agent_claude_code

    # Load the qwen code engine
    def qwen_code(self) -> Callable[..., AgentRun]:
        from simplesoftwarefactory.agents.engines.qwen_code.core import run_agent_qwen_code
        return run_agent_qwen_code

    # Load the kiro engine
    def kiro(self) -> Callable[..., AgentRun]:
        from simplesoftwarefactory.agents.engines.kiro import run_agent_kiro
        return run_agent_kiro


# The routers every agent call goes through
_ROUTER_RUN_AGENT = RunAgentRouter()


# Run an agent once on a task
def run_agent(
        folder: Path,
        prompt: str,
        *,
        engine: EngineChoice,
        session_ref: str | None = None,
        timeout_seconds: float,
        model: str | None = None,
        account: Account | None = None,
        compact_at: float | None = None,
        is_sandboxed: bool = True,
        forge_token: str | None = None,
        timezone: str = "UTC",
        environment: Mapping[str, str] | None = None,
        **options: object,
    ) -> AgentRun:
    """
    Run one session of an agent tool on a task, and say what happened.

    --- Arguments ---
    folder
        The folder the agent works in.
    prompt
        The task.
    engine
        The agent tool to run, as its route method or its name.
    session_ref
        The session to resume, or None to start one.
    timeout_seconds
        The run's time limit.
    model
        The model to use, or None for the account's default.
    account
        The account that pays, or None for the tool's default.
    compact_at
        The fraction of the context window at which the session is compacted.
    is_sandboxed
        True to run contained, as workers do. False runs with the machine's access.
    forge_token
        A forge token for an uncontained run, so it can act on the forge.
    timezone
        The time zone a usage limit's reset time is read in.
    environment
        Variables to add to the agent's environment, such as who its commits are made as.
    options
        Options that only the chosen engine takes.
    --- Returns ---
        What happened: the session used, any error, and what the run spent.
    """

    # Run the agent's engine
    run = _ROUTER_RUN_AGENT(
        folder=folder,
        prompt=prompt,
        engine=engine,
        session_ref=session_ref,
        timeout_seconds=timeout_seconds,
        model=model,
        account=account,
        compact_at=compact_at,
        is_sandboxed=is_sandboxed,
        forge_token=forge_token,
        timezone=timezone,
        environment=environment,
        **options,
    )

    # Return output
    return run



# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    import pytest
    from pathlib import Path
    from simplesoftwarefactory.agents.engines.memory import MemoryAgent, MemoryStep

    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        store  = MemoryAgent(steps=[MemoryStep(files={"outcome.json": "{}"})])

        # The chosen engine runs, with its own option passed through
        run = run_agent(folder, "Add castling.", engine="memory", timeout_seconds=60.0, model="small", store=store)
        assert (run.error, run.session_ref, run.model) == (None, "memory-session-1", "small")
        assert (folder / "outcome.json").exists() and store.calls[0].is_sandboxed

        # The next run resumes the session it is given
        run = run_agent(folder, "Go on.", engine=RunAgentRouter.memory, session_ref=run.session_ref,
                        timeout_seconds=60.0, store=store)
        assert run.session_ref == "memory-session-1" and store.calls[1].session_ref == "memory-session-1"

        # An unknown engine fails at once, naming the engines there are
        with pytest.raises(ValueError):
            run_agent(folder, "Add castling.", engine="abacus", timeout_seconds=60.0)

    # Every engine accepts each public function's arguments
    _ROUTER_RUN_AGENT.check_engines(reference=run_agent)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
