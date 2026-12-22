# Documentation
"""
Memory Agent Engine

An agent that follows a script: each run takes the next step from a `MemoryAgent`, writes the files that step names
into the run's folder, and reports the result the step holds. It is the agent the tests run on, standing in for a
real agent tool so a whole run can be played out without one.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Set, Tuple
    from pathlib import Path
    from simplesoftwarefactory.accounts import Account

# Regular imports
from typing import Dict, List
from dataclasses import dataclass, field, replace

# Local imports
from simplesoftwarefactory.datatypes.runs import AgentRun


# One scripted run
@dataclass(kw_only=True)
class MemoryStep:
    """
    What the scripted agent does on one run.

    --- Attributes ---
    files
        Files to write in the run's folder, as text by relative path. An outcome file goes here.
    run
        The result to report. The session is filled in when the step leaves it out.
    """

    files : Dict[str, str] = field(default_factory=dict)
    run   : AgentRun = field(default_factory=AgentRun)


# One call the scripted agent received
@dataclass(frozen=True, kw_only=True)
class MemoryCall:
    """
    What the scripted agent was asked on one run.

    --- Attributes ---
    folder
        The folder it ran in.
    prompt
        The task it was given.
    session_ref
        The session it was asked to resume, or None for a new one.
    model
        The model it was asked to use.
    is_sandboxed
        True if it was run contained.
    environment
        The variables it was given on top of its own environment.
    """

    folder       : Path
    prompt       : str
    session_ref  : str | None
    model        : str | None
    is_sandboxed : bool
    environment  : Dict[str, str] = field(default_factory=dict)
    effort       : str | None = None


# A scripted agent
@dataclass(kw_only=True)
class MemoryAgent:
    """
    The script a memory agent follows, and a record of what it was asked.

    --- Attributes ---
    steps
        What to do on each coming run, in order. A run with no step left finishes normally, writing nothing.
    calls
        Every run so far, in order.
    """

    steps : List[MemoryStep] = field(default_factory=list)
    calls : List[MemoryCall] = field(default_factory=list)


# Run the scripted agent once
def run_agent_memory(
        folder: Path,
        prompt: str,
        *,
        session_ref: str | None,
        timeout_seconds: float,
        model: str | None,
        account: Account | None,
        compact_at: float | None,
        is_sandboxed: bool,
        forge_token: str | None,
        timezone: str,
        environment: Mapping[str, str] | None,
        store: MemoryAgent,
        effort: str | None = None,
    ) -> AgentRun:
    """
    Play the next step of a memory agent's script.

    --- Arguments ---
    folder
        The folder the agent works in.
    prompt
        The task.
    session_ref
        The session to resume, or None to start one.
    timeout_seconds
        The run's time limit. Unused: a scripted run is instant.
    model
        The model to use.
    account
        The account that pays. Unused.
    compact_at
        When to compact the session. Unused.
    is_sandboxed
        True to run contained.
    forge_token
        A forge token for an uncontained run. Unused.
    timezone
        The time zone a limit's reset time is read in. Unused.
    environment
        Variables to add to the agent's environment. Recorded with the call.
    store
        The script to follow, which also records this call.
    --- Returns ---
        The step's result, on the resumed session or a new one.
    """

    # Record the call and take the next step
    store.calls.append(MemoryCall(
        folder=folder,
        prompt=prompt,
        session_ref=session_ref,
        model=model,
        is_sandboxed=is_sandboxed,
        environment=dict(environment or {}),
        effort=effort,
    ))
    step = store.steps.pop(0) if len(store.steps) > 0 else MemoryStep()

    # Write the step's files
    for relative, text in step.files.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    # Report the step's result, on the resumed session or a new one
    session_used = session_ref or f"memory-session-{len(store.calls)}"
    run          = step.run
    if run.session_ref is None and not run.is_session_lost:
        run = replace(run, session_ref=session_used)
    if run.model is None:
        run = replace(run, model=model)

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
    from pathlib import Path

    # Run the scripted agent with the options every engine takes
    def run(store: MemoryAgent, folder: Path, session_ref: str | None) -> AgentRun:
        result = run_agent_memory(
            folder,
            "Add castling.",
            session_ref=session_ref,
            timeout_seconds=60.0,
            model="small",
            account=None,
            compact_at=None,
            is_sandboxed=True,
            forge_token=None,
            timezone="UTC",
            environment={"GIT_AUTHOR_NAME": "bot"},
            store=store,
        )
        return result

    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        store  = MemoryAgent(steps=[
            MemoryStep(files={".cache/agent/outcome.json": '{"outcome": "done"}'}),
            MemoryStep(run=AgentRun(error="usage limit", is_limited=True)),
        ])

        # The first step writes its files and starts a session
        first = run(store, folder, None)
        assert (folder / ".cache/agent/outcome.json").read_text() == '{"outcome": "done"}'
        assert (first.session_ref, first.error, first.model) == ("memory-session-1", None, "small")

        # The second step reports its own result, on the resumed session
        second = run(store, folder, first.session_ref)
        assert second.is_limited and second.session_ref == "memory-session-1"

        # With the script used up, a run finishes normally and writes nothing
        third = run(store, folder, None)
        assert third.error is None and third.session_ref == "memory-session-3"
        assert [call.session_ref for call in store.calls] == [None, "memory-session-1", None]

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
