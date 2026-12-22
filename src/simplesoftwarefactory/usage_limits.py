# Documentation
"""
Usage Limits

When an account hits its usage limit (Claude's 5-hour or weekly limit, Qwen Plus's quota, or,
for a local model server, a server that can't be reached), every run on it waits until the limit
resets, and the owner hears about it once (design.md section 6). An account whose sign-in ran out
waits the same way, and is tried again every SIGNED_OUT_BACKOFF until the owner has signed in.

- The reset time is read from the agent's error, such as "You've hit your 5-hour limit · resets
  11pm (America/New_York)" or "reset in 1 day and 20 hours" (parse_reset_time). If it can't be
  read, the backend waits a default back-off (DEFAULT_BACKOFF) instead of being retried every cycle.
- The limit is stored per account (accounts.py), not per project or tool: every worker, manager
  and the overseer on the Claude subscription share it, so one limit holds them all, while
  other accounts (an API account, Qwen Plus, the local model) keep running. Before any run,
  check_limit says whether its account is still limited; a run held back marks the limit as
  having work waiting. A local server that stays down is also reported by the health check
  (health.py), with the server's own error.
- One alert per limit, platform-wide, in needs-you, naming the reset time. The limit ends when
  a run on that backend gets through (clear_limit), with one more alert, that it is running
  again, only if work waited. A backend that is limited again right after its reset (the local
  model still down) extends the same limit without a new alert; one that ended over
  LIMIT_OVER_AFTER ago with no run since is over, so the next limit is a new one.

Pure parts (parsing, formatting, the back-off) are tested offline; the rest reads and writes
the state store.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3

# Regular imports
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from datetime import datetime, timedelta, UTC

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, list_unsent_alerts
from simplesoftwarefactory.state.holds import clear_usage_limit, get_usage_limit, mark_usage_limit_waiting
from simplesoftwarefactory.state.holds import save_usage_limit
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.accounts import BILLING_LOCAL, Account
from simplesoftwarefactory.posts import KIND_USAGE_BACK, KIND_USAGE_LIMIT, PLATFORM_NAME


# ------------------------------------
# --- Constants
# ------------------------------------

# How long an account waits when its error gives no reset time: a local server is tried again
# sooner, since it is usually back in minutes
DEFAULT_BACKOFF = {BILLING_LOCAL: timedelta(minutes=30)}
FALLBACK_BACKOFF = timedelta(hours=1)

# A reset time that just passed means the limit is about to lift: wait this long, not a day
JUST_PASSED = timedelta(hours=1)
JUST_PASSED_WAIT = timedelta(minutes=5)

# A stored limit that ended this long ago, with no run since, is over: a new one is new
LIMIT_OVER_AFTER = timedelta(hours=2)

# The longest wait believed (Claude's weekly limit); a later "reset" is misread text
LONGEST_WAIT = timedelta(days=8)

# "resets 11pm (America/New_York)", "resets 12:20pm", "resets Dec 1, 5pm (America/Denver)"
RESET_PATTERN = re.compile(
    r"resets?\s+(?:at\s+|on\s+)?"
    r"(?:(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)"
    r"(?:\s*\((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+-]+)*)\))?",
    re.IGNORECASE,
)
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]

# "reset in 1 day and 20 hours", "resets in 45 minutes"
RESET_IN_PATTERN = re.compile(
    r"resets?\s+in\s+(?:(?P<days>\d+)\s*days?)?(?:\s*(?:and|,)?\s*(?P<hours>\d+)\s*hours?)?"
    r"(?:\s*(?:and|,)?\s*(?P<minutes>\d+)\s*min(?:ute)?s?)?",
    re.IGNORECASE,
)

# How a sign-in that ran out is worded, and how often an account without one is tried again
SIGNED_OUT_PATTERN = re.compile(r"failed to authenticate|not logged in", re.IGNORECASE)
SIGNED_OUT_BACKOFF = timedelta(minutes=15)


# ------------------------------------
# --- Functions (pure)
# ------------------------------------

# Read the reset time from a usage limit error
def parse_reset_time(text: str, now: datetime, timezone: str) -> datetime | None:
    """
    Return when a usage limit resets, from the agent's error text.

    --- Arguments ---
    text
        The error, such as "You've hit your 5-hour limit · resets 11pm (America/New_York)".
    now
        Time zone aware current time.
    timezone
        The time zone to read a time in when the text names none (the dispatcher's).
    --- Returns ---
        The reset time (UTC), or None if the text gives none that makes sense. A time of day
        is its next occurrence; one that passed within JUST_PASSED means "about now", so the
        wait is JUST_PASSED_WAIT.
    """

    # A wait told as a length of time
    match_in = RESET_IN_PATTERN.search(text)
    if match_in is not None and any(match_in.groupdict().values()):
        wait = timedelta(
            days=int(match_in["days"] or 0),
            hours=int(match_in["hours"] or 0),
            minutes=int(match_in["minutes"] or 0),
        )
        return (now + wait).astimezone(UTC) if timedelta(0) < wait <= LONGEST_WAIT else None

    # Find the time
    match = RESET_PATTERN.search(text)
    if match is None:
        return None
    hour_on_clock = int(match["hour"])
    minute = int(match["minute"] or 0)
    if not 1 <= hour_on_clock <= 12 or minute > 59:
        return None
    hour = hour_on_clock % 12 + (12 if match["ampm"].lower() == "pm" else 0)
    try:
        zone = ZoneInfo(match["zone"] or timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo(timezone)
    local_now = now.astimezone(zone)

    # A date and time, or the next time of day
    if match["month"] is not None:
        month = MONTHS.index(match["month"].lower()[:3]) + 1
        try:
            reset = datetime(local_now.year, month, int(match["day"]), hour, minute, tzinfo=zone)
            if reset < local_now - timedelta(days=1):
                reset = reset.replace(year=local_now.year + 1)
        except ValueError:
            return None
    else:
        reset = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if reset <= local_now:
            if local_now - reset < JUST_PASSED:
                return (now + JUST_PASSED_WAIT).astimezone(UTC)
            reset += timedelta(days=1)

    # Return output
    if reset - local_now > LONGEST_WAIT:
        return None
    return reset.astimezone(UTC)


# Decide until when an account waits
def get_limit_until(account: Account, error: str | None, now: datetime, timezone: str) -> datetime:
    """Return the reset time read from the error, or now plus the account's default back-off. An account that is
    signed out has no reset time: it is tried again after SIGNED_OUT_BACKOFF."""
    if SIGNED_OUT_PATTERN.search(error or "") is not None:
        return (now + SIGNED_OUT_BACKOFF).astimezone(UTC)
    reset = parse_reset_time(text=error or "", now=now, timezone=timezone)
    if reset is not None and reset > now:
        return reset
    return (now + DEFAULT_BACKOFF.get(account.billing, FALLBACK_BACKOFF)).astimezone(UTC)


# Say a reset time the way the owner reads it
def format_reset(until: datetime, now: datetime, timezone: str) -> str:
    """Return a time such as "11:00 PM (America/New_York)", with the day if it isn't today."""
    zone = ZoneInfo(timezone)
    local = until.astimezone(zone)
    text = local.strftime("%I:%M %p").lstrip("0") + f" ({timezone})"
    if local.date() != now.astimezone(zone).date():
        text = local.strftime("%a %b ") + str(local.day) + ", " + text
    return text


# ------------------------------------
# --- State
# ------------------------------------

# Check an account before starting a run on it
def check_limit(connection: sqlite3.Connection, account: Account, now: datetime) -> datetime | None:
    """
    Return until when the account is limited, or None if a run may start. A run held back
    marks the limit as having work waiting. Writes to the state store.
    """
    limit = get_usage_limit(connection=connection, agent=account.name)
    if limit is None or limit.until <= now:
        return None
    mark_usage_limit_waiting(connection=connection, agent=account.name)
    return limit.until


# Read when an account's current limit started
def get_limit_since(connection: sqlite3.Connection, account: Account) -> datetime | None:
    """Return when the account's stored limit started, or None if it has none."""
    limit = get_usage_limit(connection=connection, agent=account.name)
    return limit.since if limit is not None else None


# Record a run the account refused for its usage limit
def record_limit(connection: sqlite3.Connection, account: Account, error: str | None,
                 now: datetime, timezone: str) -> datetime:
    """
    Store until when the account waits, and alert the owner once if this is a new limit. The run
    that hit the limit was held back, so the limit has work waiting. Writes to the state store.

    --- Returns ---
        The reset time.
    """
    key = account.name
    until = get_limit_until(account=account, error=error, now=now, timezone=timezone)
    stored = get_usage_limit(connection=connection, agent=key)
    if stored is not None and now - stored.until > LIMIT_OVER_AFTER:
        clear_usage_limit(connection=connection, agent=key)
    new = save_usage_limit(connection=connection, agent=key, until=until, error=error)
    mark_usage_limit_waiting(connection=connection, agent=key)
    if new:
        label = account.describe()
        when = format_reset(until=until, now=now, timezone=timezone)
        if SIGNED_OUT_PATTERN.search(error or "") is not None:
            text = (f"{label} is signed out on this machine, so no worker, manager or overseer runs on "
                    f"it. Sign in again there. What was asked of them is kept: they are tried again "
                    f"every {int(SIGNED_OUT_BACKOFF.total_seconds() // 60)} minutes and start by "
                    f"themselves once the sign-in works. Other accounts keep running.")
        elif account.billing == BILLING_LOCAL:
            text = (f"{label} can't be reached, so runs on it wait until {when} and are tried "
                    f"again then. If it stays down, the health check will say why.")
        else:
            text = (f"{label} hit its usage limit. It resets {when}: until then no worker, "
                    f"manager or overseer runs on it, and they start again by themselves after. "
                    f"Other accounts keep running.")
        if error:
            text += f"\n> {error.strip()[:300]}"
        add_alert(connection=connection, project=PLATFORM_NAME, kind=KIND_USAGE_LIMIT,
                        text=text)
    return until


# Record a run the account took
def clear_limit(connection: sqlite3.Connection, account: Account) -> bool:
    """
    End the account's limit, if it had one, because a run on it got through; tell the owner it is
    running again if work waited for it. Writes to the state store.

    --- Returns ---
        True if a limit was ended.
    """
    limit = clear_usage_limit(connection=connection, agent=account.name)
    if limit is None:
        return False
    if limit.waiting:
        label = account.describe()
        add_alert(connection=connection, project=PLATFORM_NAME, kind=KIND_USAGE_BACK,
                        text=f"{label} is running again; the work that waited for it has "
                             f"started.")
    return True


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Parsing and the back-off offline; the state in a temp file."""

    # Local imports used only by the test
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.accounts import AGENT_QWEN_CODE, ACCOUNT_CLAUDE_SUBSCRIPTION
    from simplesoftwarefactory.accounts import get_builtin_accounts, get_fallback_account
    claude = get_builtin_accounts()[ACCOUNT_CLAUDE_SUBSCRIPTION]
    local = get_fallback_account(tool=AGENT_QWEN_CODE)

    # Real messages: a time of day in a named zone is its next occurrence
    hermosillo = "America/Hermosillo"
    now = datetime(2026, 11, 28, 0, 45, tzinfo=UTC)  # 5:45 pm in Hermosillo
    message = "You've hit your 5-hour limit · resets 6pm (America/Hermosillo)"
    assert parse_reset_time(text=message, now=now, timezone="UTC") == datetime(
        2026, 11, 28, 1, 0, tzinfo=UTC)
    late = datetime(2026, 11, 28, 3, 45, tzinfo=UTC)  # 8:45 pm in Hermosillo
    message_late = ("Claude Code reported an error (exit 1, subtype success): You've hit your "
                    "5-hour limit · resets 11pm (America/Hermosillo)")
    assert parse_reset_time(text=message_late, now=late, timezone="UTC") == datetime(
        2026, 11, 28, 6, 0, tzinfo=UTC)

    # Without a zone, the dispatcher's; minutes; another zone; a time already past is tomorrow
    assert parse_reset_time(text="limit · resets 12:20pm", now=now, timezone=hermosillo) == (
        datetime(2026, 11, 28, 19, 20, tzinfo=UTC))
    assert parse_reset_time(text="resets 1am (America/Denver)", now=now, timezone=hermosillo) == (
        datetime(2026, 11, 28, 8, 0, tzinfo=UTC))
    assert parse_reset_time(text="resets 3pm (America/Hermosillo)", now=now,
                            timezone=hermosillo) == datetime(2026, 11, 28, 22, 0, tzinfo=UTC)

    # A wait told as a length of time; a sign-in that ran out is tried again soon, whatever its words say
    credits = "You've used up your weekly credits. Your credits are expected to reset in 1 day and 20 hours."
    assert parse_reset_time(text=credits, now=now, timezone="UTC") == now + timedelta(days=1, hours=20)
    assert parse_reset_time(text="resets in 45 minutes", now=now, timezone="UTC") == now + timedelta(minutes=45)
    signed_out = "Failed to authenticate: this login reached its time limit and cannot be renewed."
    assert get_limit_until(account=claude, error=signed_out, now=now, timezone="UTC") == now + SIGNED_OUT_BACKOFF

    # A reset that just passed is "about now", not tomorrow
    just = parse_reset_time(text="resets 5:30pm (America/Hermosillo)", now=now, timezone=hermosillo)
    assert just == now + JUST_PASSED_WAIT

    # A weekly limit names its day
    weekly = parse_reset_time(text="weekly limit · resets Dec 1, 5pm (America/Hermosillo)",
                              now=now, timezone=hermosillo)
    assert weekly == datetime(2026, 12, 2, 0, 0, tzinfo=UTC)

    # Nothing readable: no time, and the backend's default back-off
    for text in ("Usage limit reached", "resets 25:00pm", "resets Jun 1, 5pm"):
        assert parse_reset_time(text=text, now=now, timezone=hermosillo) is None, text
    assert get_limit_until(account=claude, error="Usage limit reached", now=now,
                           timezone=hermosillo) == now + timedelta(hours=1)
    assert get_limit_until(account=local, error=None, now=now,
                           timezone=hermosillo) == now + timedelta(minutes=30)
    assert get_limit_until(account=claude, error=message, now=now,
                           timezone=hermosillo) == datetime(2026, 11, 28, 1, 0, tzinfo=UTC)

    # Reset times read in the dispatcher's zone, with the day when it isn't today
    assert format_reset(until=datetime(2026, 11, 28, 6, 0, tzinfo=UTC), now=late,
                        timezone=hermosillo) == "11:00 PM (America/Hermosillo)"
    assert format_reset(until=datetime(2026, 12, 2, 0, 0, tzinfo=UTC), now=now,
                        timezone=hermosillo) == "Tue Dec 1, 5:00 PM (America/Hermosillo)"

    # In the state: one alert per limit, runs held back until the reset, other backends free
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        assert check_limit(connection=connection, account=claude, now=now) is None
        until = record_limit(connection=connection, account=claude, error=message,
                             now=now, timezone=hermosillo)
        assert until == datetime(2026, 11, 28, 1, 0, tzinfo=UTC)
        record_limit(connection=connection, account=claude, error=message,
                     now=now + timedelta(minutes=5), timezone=hermosillo)
        alerts = list_unsent_alerts(connection=connection)
        assert [(row["project"], row["kind"]) for row in alerts] == [
            (PLATFORM_NAME, KIND_USAGE_LIMIT)]
        assert "resets 6:00 PM (America/Hermosillo)" in alerts[0]["text"]
        assert check_limit(connection=connection, account=claude,
                           now=now + timedelta(minutes=14)) == until
        assert check_limit(connection=connection, account=local, now=now) is None

        # At the reset, runs start again; the first that gets through ends the limit and says
        # so, once, because work waited
        assert check_limit(connection=connection, account=claude, now=until) is None
        assert clear_limit(connection=connection, account=claude)
        assert not clear_limit(connection=connection, account=claude)
        kinds = [row["kind"] for row in list_unsent_alerts(connection=connection)]
        assert kinds == [KIND_USAGE_LIMIT, KIND_USAGE_BACK]

        # A backend limited again right after its reset extends the same limit, quietly
        record_limit(connection=connection, account=local, error="unreachable",
                     now=now, timezone=hermosillo)
        record_limit(connection=connection, account=local, error="unreachable",
                     now=now + timedelta(minutes=31), timezone=hermosillo)
        limit = get_usage_limit(connection=connection, agent=local.name)
        assert limit is not None and limit.until == now + timedelta(minutes=61)
        kinds = [row["kind"] for row in list_unsent_alerts(connection=connection)]
        assert kinds == [KIND_USAGE_LIMIT, KIND_USAGE_BACK, KIND_USAGE_LIMIT]

        # A limit long over, with no run since, doesn't silence the next one
        record_limit(connection=connection, account=local, error="unreachable",
                     now=now + timedelta(days=2), timezone=hermosillo)
        kinds = [row["kind"] for row in list_unsent_alerts(connection=connection)]
        assert kinds == [KIND_USAGE_LIMIT, KIND_USAGE_BACK, KIND_USAGE_LIMIT, KIND_USAGE_LIMIT]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
