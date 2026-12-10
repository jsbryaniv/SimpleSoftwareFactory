# Documentation
"""
Agent Runs

What comes back from running an agent once, whatever agent tool ran it: whether it finished, why not if it didn't, the
session it used, and what it spent.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from datetime import datetime

# Regular imports
from dataclasses import dataclass


# What happened when an agent ran once
@dataclass(frozen=True, kw_only=True)
class AgentRun:
    """
    The result of running an agent once, before anything it wrote is checked.

    --- Attributes ---
    session_ref
        The agent tool's name for the session it used, for resuming later. None if unknown.
    error
        Why the run failed (a crash, a refusal, a limit), or None if the agent finished normally.
    is_session_lost
        True if the agent tool could not resume the session it was asked to.
    is_limited
        True if the run was refused by a usage limit, so nothing was worked.
    limited_until
        When the usage limit lifts, if the agent tool said. None when it did not.
    is_timed_out
        True if the run was stopped by the time limit. Its work so far is kept.
    is_context_full
        True if the session outgrew the model's context, so it can't be resumed.
    model
        The model the run used, as the agent tool names it.
    input_tokens
        Input tokens used, if reported.
    output_tokens
        Output tokens used, if reported.
    cost_usd
        The session's running cost, if reported.
    fresh_input_tokens
        Input tokens that were neither read from nor written to the prompt cache.
    cache_write_tokens
        Input tokens written to the prompt cache.
    cache_read_tokens
        Input tokens read from the prompt cache.
    """

    session_ref        : str | None = None
    error              : str | None = None
    is_session_lost    : bool = False
    is_limited         : bool = False
    limited_until      : datetime | None = None
    is_timed_out       : bool = False
    is_context_full    : bool = False
    model              : str | None = None
    input_tokens       : int | None = None
    output_tokens      : int | None = None
    cost_usd           : float | None = None
    fresh_input_tokens : int | None = None
    cache_write_tokens : int | None = None
    cache_read_tokens  : int | None = None


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A run that finished normally carries no error and no flags
    finished = AgentRun(session_ref="s-1", model="small")
    assert finished.error is None
    assert not (finished.is_limited or finished.is_timed_out or finished.is_context_full or finished.is_session_lost)

    # A failed run carries why
    failed = AgentRun(error="timed out after 900 seconds", is_timed_out=True)
    assert failed.is_timed_out and failed.session_ref is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
