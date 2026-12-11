# Documentation
"""
Agent Results

What every agent engine does with its tool's raw result before handing it back: fit it to the shared run type, and
read when a usage limit lifts from the tool's own words.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.agents.base import AgentRunResult

# Regular imports
from datetime import UTC, datetime

# Local imports
from simplesoftwarefactory.datatypes.runs import AgentRun
from simplesoftwarefactory.usage_limits import parse_reset_time


# Fit an engine's raw result to the shared run type
def convert_result(result: AgentRunResult, *, timezone: str, now: datetime | None = None) -> AgentRun:
    """
    Turn an agent tool's result into a shared run, reading a usage limit's reset time from its error.

    --- Arguments ---
    result
        The result as the engine's own code built it.
    timezone
        The time zone a reset time is read in when the error names none.
    now
        The current time, time zone aware. None means the clock's.
    --- Returns ---
        The same result in the shared type, with when a usage limit lifts if the error says.
    """

    # Read when a usage limit lifts from the error, if it says
    limited_until = None
    if result.limited and result.error is not None:
        limited_until = parse_reset_time(text=result.error, now=now or datetime.now(UTC), timezone=timezone)

    # Assemble the shared run
    run = AgentRun(
        session_ref=result.session_ref,
        error=result.error,
        is_session_lost=result.session_lost,
        is_limited=result.limited,
        limited_until=limited_until,
        is_timed_out=result.timed_out,
        is_context_full=result.context_full,
        model=result.model,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost_usd=result.cost_usd,
        fresh_input_tokens=result.fresh_input_tokens,
        cache_write_tokens=result.cache_write_tokens,
        cache_read_tokens=result.cache_read_tokens,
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
    from simplesoftwarefactory.agents.base import AgentRunResult

    # A limited run carries when its limit lifts, read from the tool's own words
    now     = datetime(2026, 12, 8, 17, 0, tzinfo=UTC)
    limited = AgentRunResult(session_ref="s-1", error="You've hit your limit · resets 11pm (UTC)", session_lost=False,
                             input_tokens=None, output_tokens=None, cost_usd=None, limited=True)
    run     = convert_result(result=limited, timezone="UTC", now=now)
    assert run.is_limited and run.limited_until == datetime(2026, 12, 8, 23, 0, tzinfo=UTC)

    # A limit that names no time carries none, and a normal run carries its usage across
    vague    = AgentRunResult(session_ref=None, error="usage limit", session_lost=False, input_tokens=None,
                              output_tokens=None, cost_usd=None, limited=True)
    assert convert_result(result=vague, timezone="UTC", now=now).limited_until is None
    finished = AgentRunResult(session_ref="s-2", error=None, session_lost=False, input_tokens=120, output_tokens=30,
                              cost_usd=0.02, model="small", cache_read_tokens=100)
    run      = convert_result(result=finished, timezone="UTC", now=now)
    assert (run.session_ref, run.input_tokens, run.cost_usd, run.model, run.cache_read_tokens) == (
        "s-2", 120, 0.02, "small", 100)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
