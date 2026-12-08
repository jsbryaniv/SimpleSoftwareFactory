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

# Regular imports
import re
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta


# ------------------------------------
# --- Constants
# ------------------------------------

# Repeat units
UNITS = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1),
         "w": timedelta(weeks=1)}
INTERVAL_PATTERN = re.compile(r"^\s*(\d+)\s*([mhdw])\s*$", re.IGNORECASE)

# A date with no time
DATE_PATTERN = re.compile(r"^\s*\d{4}-\d{2}-\d{2}\s*$")


# ------------------------------------
# --- Functions
# ------------------------------------

# Read a start or end time
def parse_time(text: str | None, timezone: str) -> datetime | None:
    """
    Return the time a field holds, time zone aware, or None if it is empty or can't be read.

    Parameters
    ----------
    text : str | None
        ISO 8601 with an offset (or Z), or a date alone.
    timezone : str
        IANA time zone a date alone, or a time without an offset, is read in.

    Returns
    -------
    datetime | None
        The time, or None.
    """
    if text is None or text.strip() == "":
        return None
    try:
        if DATE_PATTERN.match(text):
            moment = datetime.fromisoformat(text.strip())
        else:
            moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(timezone))
    return moment


# Read a repeat interval
def parse_interval(text: str | None) -> timedelta | None:
    """Return the interval a Repeat field holds (`1h`, `1d`, `2w`, ...), or None."""
    if text is None:
        return None
    match = INTERVAL_PATTERN.match(text)
    if match is None or int(match.group(1)) == 0:
        return None
    return int(match.group(1)) * UNITS[match.group(2).lower()]


# Write a time the way the board shows it
def format_time(moment: datetime, timezone: str) -> str:
    """Return a time in ISO 8601 with the dispatcher's offset, to the second."""
    return moment.astimezone(ZoneInfo(timezone)).isoformat(timespec="seconds")


# Check whether a card may be worked yet
def has_started(start_text: str | None, now: datetime, timezone: str) -> bool:
    """Return True if a card's start time has come (or it has none, or it can't be read)."""
    start = parse_time(text=start_text, timezone=timezone)
    return start is None or start <= now


# Work out when a repeating card's next copy starts
def get_next_start(
    start_text: str | None,
    repeat_text: str | None,
    until_text: str | None,
    now: datetime,
    timezone: str,
) -> datetime | None:
    """
    Return when the next copy of a repeating card starts: one interval after this card's start
    (or after now, if it has none), skipping times already past. None if the card doesn't
    repeat, or the next start would be after its Repeat until.

    Parameters
    ----------
    start_text : str | None
        This card's Start.
    repeat_text : str | None
        This card's Repeat.
    until_text : str | None
        This card's Repeat until.
    now : datetime
        Time zone aware current time.
    timezone : str
        The dispatcher's time zone.

    Returns
    -------
    datetime | None
        The next copy's start, or None for no next copy.
    """

    # Not repeating
    interval = parse_interval(text=repeat_text)
    if interval is None:
        return None

    # One interval on from this card's start, then on past now
    start = parse_time(text=start_text, timezone=timezone) or now
    next_start = start + interval
    if next_start <= now:
        missed = (now - next_start) // interval + 1
        next_start += missed * interval

    # Stop after Repeat until
    until = parse_time(text=until_text, timezone=timezone)
    if until is not None and next_start > until:
        return None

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
    assert format_time(moment=parse_time(text="2026-12-01", timezone=zone) or start,
                       timezone=zone) == "2026-12-01T00:00:00-07:00"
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
    daily = get_next_start(start_text="2026-12-01T07:00:00-07:00", repeat_text="1d",
                           until_text=None, now=after, timezone=zone)
    assert daily == datetime.fromisoformat("2026-12-02T07:00:00-07:00")
    late = datetime.fromisoformat("2026-12-04T09:00:00-07:00")
    caught_up = get_next_start(start_text="2026-12-01T07:00:00-07:00", repeat_text="1d",
                               until_text=None, now=late, timezone=zone)
    assert caught_up == datetime.fromisoformat("2026-12-05T07:00:00-07:00")
    assert get_next_start(start_text="2026-12-01T07:00:00-07:00", repeat_text="1d",
                          until_text="2026-12-01T23:00:00-07:00", now=after,
                          timezone=zone) is None
    assert get_next_start(start_text=None, repeat_text=None, until_text=None, now=after,
                          timezone=zone) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
