# Documentation
"""
Agent Run Result

The agent-neutral result every agent module returns. The launcher reads only this, so adding
an agent never changes the launcher.
"""

# Annotation imports
from __future__ import annotations

# Regular imports
from typing import Protocol
from pathlib import Path
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.accounts import Account


# ------------------------------------
# --- Data structures
# ------------------------------------

# What happened when an agent process ran
@dataclass(frozen=True)
class AgentRunResult:
    """
    The result of running an agent once, before the outcome file is checked.

    Attributes
    ----------
    session_ref : str | None
        The agent's reference for the session it used, for resuming later. None if unknown.
    error : str | None
        Why the run failed at the agent level (crash, timeout, refusal, usage limit).
        None if the agent finished normally.
    session_lost : bool
        True if the agent could not resume the requested session. The launcher retires it.
    limited : bool
        True if the agent refused the run because its usage limit was reached. Nothing was
        worked, so the card is retried later instead of counting as failed.
    timed_out : bool
        True if the run was stopped by the time limit. Its work so far is kept and the session
        (session_ref, chosen before the run started) is resumed next time.
    context_full : bool
        True if the run died because its session no longer fit the model's context. The
        session is retired, and the card retried once in a fresh session before it is blocked.
    input_tokens : int | None
        Input tokens used, if the agent reports them.
    output_tokens : int | None
        Output tokens used, if the agent reports them.
    cost_usd : float | None
        Cost the agent reports, if any.
    model : str | None
        The model the run used, as the agent reports it (recorded in the run log), if known.
    fresh_input_tokens : int | None
        Input tokens that were neither cache reads nor cache writes, if the agent says so.
    cache_write_tokens : int | None
        Input tokens written to the prompt cache, if the agent says so.
    cache_read_tokens : int | None
        Input tokens read from the prompt cache, if the agent says so.
    """

    session_ref   : str | None
    error         : str | None
    session_lost  : bool
    input_tokens  : int | None
    output_tokens : int | None
    cost_usd      : float | None
    limited       : bool = False
    timed_out     : bool = False
    context_full  : bool = False
    model         : str | None = None
    fresh_input_tokens : int | None = None
    cache_write_tokens : int | None = None
    cache_read_tokens  : int | None = None


# Signature every agent module's run_agent function follows
class AgentRunner(Protocol):
    """
    Run an agent once: (folder, prompt, session_ref, timeout), plus compact_at, the fraction of
    the context window at which the agent compacts the session (None: the agent's own default),
    the model, and the account that pays for it (None: the tool's default account).
    """

    def __call__(
        self,
        folder: Path,
        prompt: str,
        session_ref: str | None,
        timeout: float,
        /,
        *,
        compact_at: float | None = None,
        model: str | None = None,
        account: Account | None = None,
    ) -> AgentRunResult: ...


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A failed run carries its error and no usage
    result = AgentRunResult(
        session_ref=None,
        error="timed out after 900 seconds",
        session_lost=False,
        input_tokens=None,
        output_tokens=None,
        cost_usd=None,
    )
    assert result.error is not None and result.session_ref is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
