# Documentation
"""
Health

Checks the local model servers that team members run on, every dispatcher cycle, and tells the
owner when one stays down. A run on a server that can't be reached only waits (usage_limits.py);
this is what notices that the server itself is broken, for example when a GPU driver update
stops the machine's model server from starting, and the only other sign would be runs waiting.

Each cycle asks each local account's server for its model list (Account.get_host_url, from this
machine). A server that doesn't answer is recorded as down from the first failure; once it has
been down DOWN_ALERT_AFTER, the owner gets one "Model down" ping with the reason: for this
machine's own server ([model_server]), the latest error line of its service's log, which says
why it won't start (a GPU driver mismatch, a missing file). When it answers again, one "Model
back" ping if they were told it was down.

The checks run whether or not card work is paused, so a pause never hides a broken server.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Callable, List

# Regular imports
import re
import subprocess
from datetime import datetime, timedelta, UTC

# Third-party imports
import requests

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, list_unsent_alerts
from simplesoftwarefactory.state.holds import clear_outage, get_outage, mark_outage_alerted, save_outage
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.accounts import Account, read_secret
from simplesoftwarefactory.posts import KIND_MODEL_BACK, KIND_MODEL_DOWN, PLATFORM_NAME


# ------------------------------------
# --- Constants
# ------------------------------------

# How long a server may be down before the owner hears about it (a restart takes a few minutes)
DOWN_ALERT_AFTER = timedelta(minutes=30)

# Seconds to wait for a server's answer
CHECK_TIMEOUT_SECONDS = 10

# This machine's model server's systemd unit (scripts/install_services.py), whose log says why
LOCAL_MODEL_UNIT = "ssf-local-model"

# A log line that explains a failure
ERROR_LINE_PATTERN = re.compile(r"error|failed|mismatch|no such file|cannot|unable", re.IGNORECASE)

# Characters of a reason kept in a ping
REASON_LENGTH = 220


# ------------------------------------
# --- Functions
# ------------------------------------

# Ask a server whether it is up
def probe(account: Account) -> str | None:
    """Return None if the account's server lists its models, else why not."""
    url = account.get_host_url()
    if url is None:
        return None
    key = read_secret(account=account)
    headers = {"Authorization": f"Bearer {key}"} if key is not None else {}
    try:
        response = requests.get(f"{url}/models", headers=headers, timeout=CHECK_TIMEOUT_SECONDS)
    except requests.RequestException as error:
        return f"no answer at {url} ({type(error).__name__})"
    if response.status_code != 200:
        return f"{url} answered {response.status_code}"
    return None


# Read why this machine's model service fails, from its log
def read_service_error(unit: str = LOCAL_MODEL_UNIT) -> str | None:
    """Return the latest error line of the model service's log, or None."""
    try:
        logged = subprocess.run(["journalctl", "--user", "-u", unit, "-n", "200", "--no-pager",
                                 "-o", "cat"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [line.strip() for line in logged.stdout.splitlines()
             if ERROR_LINE_PATTERN.search(line) is not None]
    return lines[-1] if len(lines) > 0 else None


# Check every local server members run on
def check_local_servers(
    connection: sqlite3.Connection,
    accounts: List[Account],
    now: datetime,
    *,
    check: Callable[[Account], str | None] = probe,
    explain: Callable[[], str | None] = read_service_error,
    own_server: str | None = None,
) -> List[str]:
    """
    Check each local account's server; record outages, and ping the owner once when one has been
    down DOWN_ALERT_AFTER and once when it is back. Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    accounts : List[Account]
        The local accounts to check (accounts.list_local_accounts).
    now : datetime
        Time zone aware current time.
    check : Callable[[Account], str | None]
        Returns why a server is down, or None (probe; replaced in tests).
    explain : Callable[[], str | None]
        Returns why this machine's own server fails (read_service_error; replaced in tests).
    own_server : str | None
        The name of the model server this machine runs (platform.toml's [model_server]), whose
        service log explains its failures.

    Returns
    -------
    List[str]
        One line per thing that happened, for logs.
    """
    lines = []
    for account in accounts:
        problem = check(account)

        # Up: end any outage, saying so if the owner heard about it
        if problem is None:
            cleared = clear_outage(connection=connection, name=account.name)
            if cleared is not None:
                lines.append(f"health: {account.name} answers again")
                if cleared["alerted"]:
                    add_alert(connection=connection, project=PLATFORM_NAME,
                                    kind=KIND_MODEL_BACK,
                                    text=f"{account.describe()} answers again.")
            continue

        # Down: record it, and ping once it has been down a while
        save_outage(connection=connection, name=account.name, error=problem, now=now)
        outage = get_outage(connection=connection, name=account.name)
        assert outage is not None
        since = datetime.fromisoformat(outage["since"])
        down_for = now - since
        lines.append(f"health: {account.name} down for {int(down_for.total_seconds() // 60)} "
                     f"min: {problem}")
        if down_for < DOWN_ALERT_AFTER or outage["alerted"]:
            continue
        reason = (explain() if account.name == own_server else None) or problem
        if len(reason) > REASON_LENGTH:
            reason = reason[:REASON_LENGTH - 1] + "…"
        minutes = int(down_for.total_seconds() // 60)
        add_alert(connection=connection, project=PLATFORM_NAME, kind=KIND_MODEL_DOWN,
                        text=(f"{account.describe()} has been down {minutes} min; workers on it "
                              f"can't run.\n> {reason}"))
        mark_outage_alerted(connection=connection, name=account.name)
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: the server checks are replaced."""

    # Local imports used only by the test
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.accounts import get_fallback_account
    from simplesoftwarefactory.projects import AGENT_QWEN_CODE

    local = get_fallback_account(tool=AGENT_QWEN_CODE)
    mismatch = "Failed to initialize NVML: Driver/library version mismatch"
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        def kinds() -> List[str]:
            return [row["kind"] for row in list_unsent_alerts(connection=connection)]
        def down(account: Account) -> str | None:
            return "no answer"
        def up(account: Account) -> str | None:
            return None

        # Up: nothing to say
        start = datetime.now(UTC)
        assert check_local_servers(connection=connection, accounts=[local], now=start,
                                   check=up) == []

        # Down: recorded at once, but only reported after DOWN_ALERT_AFTER, once, with the
        # service's own reason
        check_local_servers(connection=connection, accounts=[local], now=start, check=down,
                            explain=lambda: mismatch)
        assert kinds() == []
        later = start + DOWN_ALERT_AFTER + timedelta(minutes=1)
        for _ in range(2):
            check_local_servers(connection=connection, accounts=[local], now=later, check=down,
                                explain=lambda: mismatch, own_server=local.name)
        alerts = list_unsent_alerts(connection=connection)
        assert [row["kind"] for row in alerts] == [KIND_MODEL_DOWN]
        assert mismatch in alerts[0]["text"] and "down 31 min" in alerts[0]["text"]

        # Back: one ping, and a later outage is new
        lines = check_local_servers(connection=connection, accounts=[local], now=later, check=up)
        assert lines == [f"health: {local.name} answers again"]
        assert kinds() == [KIND_MODEL_DOWN, KIND_MODEL_BACK]

        # A blip shorter than DOWN_ALERT_AFTER says nothing either way
        check_local_servers(connection=connection, accounts=[local], now=later, check=down)
        check_local_servers(connection=connection, accounts=[local], now=later, check=up)
        assert kinds() == [KIND_MODEL_DOWN, KIND_MODEL_BACK]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
