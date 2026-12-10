# Documentation
"""
Schedule

The time rules for cards (pure). A card can wait for a start time and repeat on a schedule,
using three text fields on the board:

- **Start**: when the card may be worked, in ISO 8601 with an offset, such as
  `2026-12-01T07:00:00-07:00` or `2026-12-01T14:00:00Z`. A date alone, such as `2026-12-01`,
  means midnight in the dispatcher's time zone. A card with no start may be worked now.
- **Repeat**: how often the card comes back, as a number and a unit: `30m`, `1h`, `1d`, `1w`,
  `2w`. A repeating card's next copy is made as soon as the card is picked up, starting one
  interval after this card's start (skipping any times already past), so a slow review never
  delays the cadence and only one future copy exists at a time.
- **Repeat until**: the last time a copy may start; none means forever.

Stopping is explicit: clear Repeat on the latest card. A start or repeat that can't be read
never blocks a card: it is worked as if the field were empty, and the digest shows the text.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Regular imports
import re
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta


# ------------------------------------
# --- Constants
# ------------------------------------

# Repeat units, and the shape a Repeat field must have
UNITS = {
    "m": timedelta(minutes=1),
    "h": timedelta(hours=1),
    "d": timedelta(days=1),
    "w": timedelta(weeks=1),
}
INTERVAL_PATTERN = re.compile(r"^\s*(\d+)\s*([mhdw])\s*$", re.IGNORECASE)

# A date with no time
DATE_PATTERN = re.compile(r"^\s*\d{4}-\d{2}-\d{2}\s*$")


# ------------------------------------
# --- Functions
# ------------------------------------

# Read a start or end time
def parse_time(text: str | None, timezone: str) -> datetime | None:
    """
    Return the time a field holds, or None if it can't be read.

    A date alone is midnight, and a time with no offset, in the dispatcher's zone.

    --- Arguments ---
    text
        ISO 8601 with an offset (or Z), or a date alone.
    timezone
        The dispatcher's IANA time zone.
    --- Returns ---
        The time, time zone aware, or None.
    """

    # No text means no time
    if text is None or text.strip() == "":
        return None

    # Read the time; a value that can't be read means no time
    try:
        if DATE_PATTERN.match(text):
            moment = datetime.fromisoformat(text.strip())
        else:
            moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        moment = None

    # Read a time with no offset in the dispatcher's zone
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(timezone))

    # Return output
    return moment


# Read a repeat interval
def parse_interval(text: str | None) -> timedelta | None:
    """Return the interval a Repeat field holds (`1h`, `1d`, `2w`, ...), or None."""

    # Read the number and unit; no text, a bad shape, or zero means no interval
    match = INTERVAL_PATTERN.match(text) if text is not None else None
    if match is None or int(match.group(1)) == 0:
        return None

    # Return output
    return int(match.group(1)) * UNITS[match.group(2).lower()]


# Write a time the way the board shows it
def format_time(moment: datetime, timezone: str) -> str:
    """Return a time in ISO 8601 with the dispatcher's offset, to the second."""
    return moment.astimezone(ZoneInfo(timezone)).isoformat(timespec="seconds")


# Check whether a card may be worked yet
def has_started(start_text: str | None, now: datetime, timezone: str) -> bool:
    """Return True if a card's start time has come (or it has none, or it can't be read)."""

    # Read the start; a missing or unreadable start never blocks the card
    start = parse_time(text=start_text, timezone=timezone)
    is_started = start is None or start <= now

    # Return output
    return is_started


# Work out when a repeating card's next copy starts
def get_next_start(
        start_text: str | None,
        repeat_text: str | None,
        until_text: str | None,
        now: datetime,
        timezone: str,
    ) -> datetime | None:
    """
    Return when the next copy of a repeating card starts, or None for no next copy.

    --- Arguments ---
    start_text
        This card's Start.
    repeat_text
        This card's Repeat.
    until_text
        This card's Repeat until.
    now
        Time zone aware current time.
    timezone
        The dispatcher's time zone.
    --- Returns ---
        One interval on from the start, past now, or None for no next copy.
    """

    # A card that doesn't repeat has no next copy
    interval = parse_interval(text=repeat_text)
    if interval is None:
        return None

    # One interval on from this card's start, then on past now
    start = parse_time(text=start_text, timezone=timezone) or now
    next_start = start + interval
    if next_start <= now:
        missed = (now - next_start) // interval + 1
        next_start += missed * interval

    # A next start past Repeat until means no next copy
    until = parse_time(text=until_text, timezone=timezone)
    next_start = next_start if until is None or next_start <= until else None

    # Return output
    return next_start


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Times with offsets, Z, and dates alone (midnight in the dispatcher's zone)
    zone = "America/Hermosillo"
    start = parse_time(text="2026-12-01T07:00:00-07:00", timezone=zone)
    assert start is not None and start.utcoffset() == timedelta(hours=-7)
    assert parse_time(text="2026-12-01T14:00:00Z", timezone=zone) == start
    moment = parse_time(text="2026-12-01", timezone=zone) or start
    assert format_time(moment=moment, timezone=zone) == "2026-12-01T00:00:00-07:00"
    assert parse_time(text="next Tuesday", timezone=zone) is None
    assert parse_time(text=None, timezone=zone) is None

    # Intervals
    assert parse_interval(text="1h") == timedelta(hours=1)
    assert parse_interval(text="2W") == timedelta(weeks=2)
    assert parse_interval(text="daily") is None and parse_interval(text="0d") is None

    # A card waits for its start; an unreadable start never blocks it
    before = datetime.fromisoformat("2026-12-01T06:59:00-07:00")
    after = datetime.fromisoformat("2026-12-01T07:00:00-07:00")
    assert not has_started(start_text="2026-12-01T07:00:00-07:00", now=before, timezone=zone)
    assert has_started(start_text="2026-12-01T07:00:00-07:00", now=after, timezone=zone)
    assert has_started(start_text="soon", now=before, timezone=zone)

    # The next copy starts one interval on, skipping missed times, until Repeat until
    daily = get_next_start(
        start_text="2026-12-01T07:00:00-07:00",
        repeat_text="1d",
        until_text=None,
        now=after,
        timezone=zone,
    )
    assert daily == datetime.fromisoformat("2026-12-02T07:00:00-07:00")
    late = datetime.fromisoformat("2026-12-04T09:00:00-07:00")
    caught_up = get_next_start(
        start_text="2026-12-01T07:00:00-07:00",
        repeat_text="1d",
        until_text=None,
        now=late,
        timezone=zone,
    )
    assert caught_up == datetime.fromisoformat("2026-12-05T07:00:00-07:00")
    ended = get_next_start(
        start_text="2026-12-01T07:00:00-07:00",
        repeat_text="1d",
        until_text="2026-12-01T23:00:00-07:00",
        now=after,
        timezone=zone,
    )
    assert ended is None
    assert get_next_start(
        start_text=None,
        repeat_text=None,
        until_text=None,
        now=after,
        timezone=zone,
    ) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
