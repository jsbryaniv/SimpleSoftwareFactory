
# Soup Coder — Motifs

Back to the [overview](chap01_overview.md).

A motif is the preferred solution to a design problem that keeps coming up. Where the other chapters give rules for
single lines and functions, a motif shows a whole pattern: the problem, the solution, and the code that implements it.

Motifs are added only when a real case calls for one. The guide does not invent patterns for problems it has not met
yet.


## Unset: deferred initialization

### Mark deferred attributes with `Unset`

When an object is built in stages, mark each attribute that is intentionally not yet set with the `Unset` marker,
never with `None` when `None` is also a valid value.

**The problem.** Some classes have two initialization periods: one where the object is created, and a later one where
some of its attributes are filled in, such as a weather station whose sensor offsets are known only after its first
calibration. In between, the code must be able to tell an attribute that is intentionally left unset from one that
holds a real value. `None` cannot do this when `None` is itself a valid value. It also forces the attribute's type to
`X | None`, so every later use has to handle a `None` that, once the object is complete, can never occur.

**The solution.** A single marker object, `UNSET`, stands for "not set yet". Two functions use it: `unset()` returns
the marker, typed so it can be assigned to an attribute of any type, and `is_unset(x)` checks for it. The attribute
keeps its real type, such as `List[float]`, and the type checker treats every later use as that type. The marker also
refuses to be read as true or false, so a forgotten check such as `if self.offsets:` fails loudly instead of quietly
treating "not set yet" as a value.

**Usage.** Give the attribute its real type and the marker as its starting value. In a dataclass, use
`field(default_factory=unset)`, since a dataclass default must not be a function call. Check with `is_unset` before
the attribute is filled in, wherever that matters.

```python
# Hold one weather station
@dataclass(kw_only=True)
class Station:
    """A station whose sensor offsets are set by its first calibration."""

    name: str
    offsets: List[float] = field(default_factory=unset)
```

**When not to use it.** When `None` is not a valid value and callers are meant to handle the missing case themselves,
type the attribute `X | None` instead. `Unset` is for values that will always be filled in before the object is used.

**Implementation.** The module lives with the project's utilities, as `utils/unset.py`:

```python
# Documentation
"""
Unset / Missing Attribute Helpers

This file creates a framework for handling unset values during class initialization.

The problem it solves is classes with two initialization periods: one where the object is created, and another where
its attributes are populated. During the first period we want to tell apart attributes that are intentionally left
unset from those that are missing, without setting them to None or some other sentinel that could break type checking.

The solution is a special object, Unset, used as the value of attributes that are intentionally left unset, plus two
functions: unset() to create one and is_unset(x) to check for one.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Regular imports
import pytest
from dataclasses import dataclass, field


# Mark a value as intentionally not yet set
class Unset:
    """
    Marker for a value that is intentionally not yet set.

    Only one instance exists, `UNSET`. Create it with `unset()`; check it with `is_unset()`.
    """

    # Show the marker clearly when debugging
    def __repr__(self) -> str:
        return "Unset"

    # Refuse truth tests, which would read the marker as a value
    def __bool__(self) -> bool:
        raise TypeError("an Unset value has no truth value; check it with is_unset()")


# The single unset marker
UNSET = Unset()


# Return the unset marker, typed to fit any attribute
def unset() -> Any:  # noqa: ANN401  stands in for any attribute type
    """
    Return the unset marker, typed `Any` to fit any attribute.

    --- Returns ---
        The single `Unset` instance, `UNSET`.
    """

    # Return output
    return UNSET


# Check whether a value is the unset marker
def is_unset(x: object) -> bool:
    """
    Check whether a value is the unset marker.

    --- Arguments ---
    x
        Any value.
    --- Returns ---
        True if `x` is `UNSET`.
    """

    # Compare against the single marker
    is_marker = x is UNSET

    # Return output
    return is_marker


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Define a station whose offsets are set later
    @dataclass(kw_only=True)
    class Station:
        name: str
        offsets: List[float] = field(default_factory=unset)

    # Create the station before it is calibrated
    station = Station(name="harbor")
    assert is_unset(station.offsets)

    # Fill in the offsets once it is calibrated
    station.offsets = [0.2, -0.1]
    assert not is_unset(station.offsets)

    # Refuse to read the marker as true or false
    with pytest.raises(TypeError):
        bool(UNSET)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
```

*Checked by: review*
