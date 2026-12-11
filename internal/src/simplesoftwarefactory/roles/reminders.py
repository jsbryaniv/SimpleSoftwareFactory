# Documentation
"""
Reminders

The reminders a top-level agent keeps for itself: check-ins and follow-ups it sets with the board command. The
dispatcher's cycle fires each due reminder once, as a message marked as a reminder, which starts the agent's run
like a message from the owner. A repeating reminder comes back every interval until its end or until it is
cancelled; a missed cycle fires it once, not once per missed time.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.state.reminders import Reminder

# Regular imports
from datetime import timedelta

# Local imports
from simplesoftwarefactory.state.messages import MESSAGE_REMINDER, add_message
from simplesoftwarefactory.state.reminders import add_reminder, list_due_reminders, mark_reminder_fired
from simplesoftwarefactory.roles.board_actions import ROLE_MANAGER
from simplesoftwarefactory.schedule import format_time, get_next_start, parse_interval, parse_time


# ------------------------------------
# --- Constants
# ------------------------------------

# The shortest interval a reminder may repeat at (the dispatcher's cycle)
REMINDER_MIN_EVERY = timedelta(minutes=15)

# How far in the past a reminder may be set (a typo, not a wish to fire now)
REMINDER_PAST_GRACE = timedelta(minutes=5)

# How much of a reminder's text one line shows
REMINDER_LINE_CHARS = 200


# ------------------------------------
# --- Functions
# ------------------------------------

# Describe a reminder in one line
def format_reminder(reminder: Reminder, *, timezone: str) -> str:
    """
    Return a reminder as one line: number, when next, how often, until when, and text.

    --- Arguments ---
    reminder
        The reminder.
    timezone
        The time zone its times are shown in.
    --- Returns ---
        The line.
    """

    # Number and state
    parts = [f"#{reminder.reminder_id}"]
    if reminder.cancelled_at is not None:
        parts.append("cancelled")
    elif reminder.next_at is None:
        parts.append("done")
    else:
        parts.append(f"next {format_time(moment=reminder.next_at, timezone=timezone)}")

    # How often, and until when
    if reminder.every is not None:
        until = ""
        if reminder.until is not None:
            until = f" until {format_time(moment=reminder.until, timezone=timezone)}"
        parts.append(f"every {reminder.every}{until}")
    line = " · ".join(parts) + f" · {reminder.text.strip()[:REMINDER_LINE_CHARS]}"

    # Return output
    return line


# Read when a reminder repeats and ends
def parse_repeat(
        every_text: str | None,
        until_text: str | None,
        *,
        at: datetime,
        timezone: str,
    ) -> Tuple[str | None, datetime | None]:
    """
    Check how often a reminder repeats and when it ends.

    --- Arguments ---
    every_text
        How often it repeats (`6h`, `1d`, ...), or None for a one-off.
    until_text
        The last time it may fire, for a repeating one.
    at
        When it is first due.
    timezone
        The time zone a time without an offset is read in.
    --- Returns ---
        The interval as stored (None for a one-off), and the end (None for no end).
    """

    # How often
    every = None
    if every_text:
        interval = parse_interval(text=every_text)
        if interval is None:
            raise ValueError(f"Can't read --every {every_text!r}: use 15m, 6h, 1d, 1w, ...")
        if interval < REMINDER_MIN_EVERY:
            raise ValueError("--every must be at least 15m, the dispatcher's cycle.")
        every = every_text.strip()

    # Until when
    until = None
    if until_text:
        if every is None:
            raise ValueError("--until needs --every: a one-off reminder has no end.")
        until = parse_time(text=until_text, timezone=timezone)
        if until is None:
            raise ValueError(f"Can't read --until {until_text!r}: use ISO 8601.")
        if until < at:
            raise ValueError("--until is before --at.")

    # Return output
    return every, until


# Set a reminder for a top-level agent
def set_reminder(
        connection: sqlite3.Connection,
        text: str,
        *,
        at_text: str,
        every_text: str | None,
        until_text: str | None,
        now: datetime,
        timezone: str,
        role: str | None,
        agent_name: str | None = None,
    ) -> int:
    """
    Check and store a reminder for a top-level agent. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    text
        What the agent is reminded of.
    at_text
        When it is first due: ISO 8601 (read in the time zone without an offset), or "now".
    every_text
        How often it repeats (`6h`, `1d`, ...), or None for a one-off.
    until_text
        The last time it may fire, for a repeating one.
    now
        Time zone aware current time.
    timezone
        The dispatcher's time zone.
    role
        The role that runs the command: a manager may not.
    agent_name
        The top-level agent setting it, which the reminder fires to. None means the overseer.
    --- Returns ---
        The reminder's number.
    """

    # Who and what
    if role == ROLE_MANAGER:
        raise ValueError("Reminders are the overseer's; managers use repeating cards instead.")
    if text.strip() == "":
        raise ValueError("The reminder's text is empty.")

    # When
    at = now if at_text.strip().lower() == "now" else parse_time(text=at_text, timezone=timezone)
    if at is None:
        raise ValueError(f"Can't read --at {at_text!r}: use ISO 8601, such as 2026-12-01T07:00:00-07:00, or now")
    if at < now - REMINDER_PAST_GRACE:
        raise ValueError(f"--at {at_text!r} is in the past.")
    every, until = parse_repeat(every_text, until_text, at=at, timezone=timezone)

    # Store it
    reminder_id = add_reminder(
        connection=connection,
        text=text.strip(),
        at=at,
        every=every,
        until=until,
        agent=agent_name,
    )

    # Return output
    return reminder_id


# Fire the due reminders
def fire_reminders(connection: sqlite3.Connection, registry: Registry, *, now: datetime) -> List[str]:
    """
    Queue each due reminder as a message for the top-level agent that set it (the overseer, if that one is gone),
    once per due time, and set when it is next due: one interval on, past any times a missed cycle skipped, or
    done. Writes to the state store; the caller wakes the agents.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its top-level agents and time zone.
    now
        Time zone aware current time.
    --- Returns ---
        One line per reminder fired, for logs.
    """

    # Without an overseer, nobody to remind
    lines: List[str] = []
    if registry.overseer is None:
        return lines

    # Each due reminder, once
    timezone = registry.dispatcher.timezone
    for reminder in list_due_reminders(connection=connection, now=now):
        if reminder.next_at is None:
            continue
        agent = registry.top_agent_named(reminder.agent) or registry.overseer
        due = format_time(moment=reminder.next_at, timezone=timezone)
        how_often = f", every {reminder.every}" if reminder.every is not None else ""
        add_message(
            connection,
            agent.name,
            f"Reminder #{reminder.reminder_id} (due {due}{how_often}): {reminder.text}",
            kind=MESSAGE_REMINDER,
            source_ref=f"reminder:{reminder.reminder_id}:{reminder.next_at.isoformat()}",
        )

        # When it is next due, if ever
        until = format_time(moment=reminder.until, timezone=timezone) if reminder.until is not None else None
        next_at = get_next_start(
            start_text=due,
            repeat_text=reminder.every,
            until_text=until,
            now=now,
            timezone=timezone,
        )
        mark_reminder_fired(connection=connection, reminder_id=reminder.reminder_id, next_at=next_at)
        done = "" if next_at is not None else ", done"
        lines.append(f"{agent.name}: reminder #{reminder.reminder_id} fired{done}")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Sets, fires and lists reminders in a temporary state store."""

    # Import test tools
    import tempfile
    from datetime import UTC, datetime
    from pathlib import Path
    import pytest
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member
    from simplesoftwarefactory.registry import DispatcherSettings, Registry
    from simplesoftwarefactory.roles.board_actions import ROLE_OVERSEER
    from simplesoftwarefactory.state.messages import list_pending_messages, mark_messages_consumed
    from simplesoftwarefactory.state.reminders import cancel_reminder, get_reminder, list_reminders
    from simplesoftwarefactory.state.store import open_state

    # A platform with an overseer, and one with a secretary too
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    overseer = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    secretary = Member(name="Secretary", agent=AGENT_CLAUDE_CODE, model="haiku")
    registry = Registry(dispatcher=dispatcher, entries=[], overseer=overseer)
    registry_pair = Registry(dispatcher=dispatcher, entries=[], overseer=overseer, secretary=secretary)
    hermosillo = "America/Hermosillo"

    # Reminders are checked when set
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime(2026, 11, 28, 20, 0, tzinfo=UTC)  # 1 pm in Hermosillo
        def remind(
                text: str,
                at_text: str,
                every_text: str | None = None,
                until_text: str | None = None,
                *,
                role: str | None = None,
                moment: datetime = now,
            ) -> int:
            return set_reminder(
                connection,
                text,
                at_text=at_text,
                every_text=every_text,
                until_text=until_text,
                now=moment,
                timezone=hermosillo,
                role=role,
            )
        refused: List[Tuple[str, str | None, str | None, str | None]] = [
            ("tomorrow", None, None, None),
            ("2026-11-28T12:00:00-07:00", None, None, None),                             # An hour ago
            ("now", "5m", None, None),
            ("now", "often", None, None),
            ("now", None, "2026-12-01T00:00:00-07:00", None),                            # Until needs every
            ("2026-11-29T07:00:00-07:00", "6h", "2026-11-29T01:00:00-07:00", None),      # Until before at
            ("now", None, None, ROLE_MANAGER),
        ]
        for at_text, every_text, until_text, role in refused:
            with pytest.raises(ValueError):
                remind("x", at_text, every_text, until_text, role=role)
        with pytest.raises(ValueError):
            remind("  ", "now")

        # A one-off: nothing before its time, once in the first cycle after, then done
        once = remind("Merge the site PR", "2026-11-28T14:30:00-07:00", role=ROLE_OVERSEER)
        assert fire_reminders(connection, registry, now=now) == []
        after = datetime(2026, 11, 28, 21, 45, tzinfo=UTC)  # The 2:45 pm cycle
        assert fire_reminders(connection, registry, now=after) == [f"Overseer: reminder #{once} fired, done"]
        assert fire_reminders(connection, registry, now=after + timedelta(minutes=15)) == []
        queued = list_pending_messages(connection=connection, project="Overseer")
        text_once = f"Reminder #{once} (due 2026-11-28T14:30:00-07:00): Merge the site PR"
        assert [(each.kind, each.text) for each in queued] == [(MESSAGE_REMINDER, text_once)]
        mark_messages_consumed(connection=connection, message_ids=[each.message_id for each in queued])

        # A repeating one, every 6 hours until an end; a missed stretch fires once, not twice
        every = remind("Check Recipe Box", "2026-11-28T19:00:00-07:00", "6h", "2026-11-29T13:00:00-07:00")
        fire_at = datetime(2026, 11, 29, 2, 0, tzinfo=UTC)  # 7 pm in Hermosillo
        assert len(fire_reminders(connection, registry, now=fire_at)) == 1
        reminder = get_reminder(connection=connection, reminder_id=every)
        assert reminder is not None and reminder.next_at == datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
        missed = datetime(2026, 11, 29, 14, 30, tzinfo=UTC)  # 7:30 am: 1 am and 7 am missed
        assert len(fire_reminders(connection, registry, now=missed)) == 1
        reminder = get_reminder(connection=connection, reminder_id=every)
        assert reminder is not None and reminder.next_at == datetime(2026, 11, 29, 20, 0, tzinfo=UTC)
        last = datetime(2026, 11, 29, 20, 0, tzinfo=UTC)  # 1 pm, its end: the last time
        assert fire_reminders(connection, registry, now=last) == [f"Overseer: reminder #{every} fired, done"]
        texts = [each.text for each in list_pending_messages(connection=connection, project="Overseer")]
        assert len(texts) == 3 and texts[0].startswith(f"Reminder #{every} (due ")
        assert ", every 6h): Check Recipe Box" in texts[0]

        # Cancelled: never fires again, and listed only with the done ones
        stop = remind("Nightly look", "now", "1d", moment=last)
        assert cancel_reminder(connection=connection, reminder_id=stop)
        assert fire_reminders(connection, registry, now=last + timedelta(days=3)) == []
        assert list_reminders(connection=connection) == []
        everything = list_reminders(connection=connection, include_done=True)
        listed = [format_reminder(each, timezone=hermosillo) for each in everything]
        assert listed[0] == f"#{stop} · cancelled · every 1d · Nightly look"
        assert listed[-1] == f"#{once} · done · Merge the site PR"

        # A pending one is listed with its next time
        soon = remind("Standup check", "2026-11-30T07:00:00-07:00", "1w", moment=last)
        line = format_reminder(list_reminders(connection=connection)[0], timezone=hermosillo)
        assert line == f"#{soon} · next 2026-11-30T07:00:00-07:00 · every 1w · Standup check"

        # No overseer: nothing fires
        nobody = Registry(dispatcher=dispatcher, entries=[])
        assert fire_reminders(connection, nobody, now=datetime(2026, 12, 1, tzinfo=UTC)) == []
        connection.close()

    # A reminder fires to the top-level agent that set it; one with no agent goes to the overseer
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        now = datetime.now(UTC)
        add_reminder(connection=connection, text="Pay the rent", at=now - timedelta(minutes=1), agent="Secretary")
        add_reminder(connection=connection, text="Check the mail", at=now - timedelta(minutes=1))
        assert len(fire_reminders(connection, registry_pair, now=now)) == 2
        def list_reminded(name: str) -> List[str]:
            waiting = list_pending_messages(connection=connection, project=name)
            return [each.text.split(": ", 1)[1] for each in waiting if each.kind == MESSAGE_REMINDER]
        assert list_reminded("Secretary") == ["Pay the rent"]
        assert list_reminded("Overseer") == ["Check the mail"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
