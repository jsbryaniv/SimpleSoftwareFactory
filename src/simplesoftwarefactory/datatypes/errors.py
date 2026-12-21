# Documentation
"""
Errors

The errors every part of the platform shares. An engine raises `ToolError`, or a subclass of its own, when the tool it
speaks to refuses a request or cannot be reached, so the code that called it can report the problem without knowing
which tool it was.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple


# Signal that a tool refused a request or could not be reached
class ToolError(RuntimeError):
    """Raised by an engine when its board, forge, chat or agent tool fails a request."""


# Signal that a tool refuses requests until its allowance is back
class RateLimitError(ToolError):
    """
    Raised by an engine when its tool refuses a request because the account has used up what it may ask for now.
    Nothing is wrong with the request: the same one goes through later, so a pass that meets it stops and the next
    one tries again.
    """


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A tool error carries its message and is caught as a runtime error
    try:
        raise ToolError("The board is unreachable.")
    except RuntimeError as error:
        assert str(error) == "The board is unreachable."

    # A rate limit is a tool error, so code that reports tool errors reports it too
    assert issubclass(RateLimitError, ToolError)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
