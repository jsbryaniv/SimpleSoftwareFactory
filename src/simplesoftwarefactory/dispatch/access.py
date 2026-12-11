# Documentation
"""
Dispatch Access

A card may name other repos it changes. The platform clones them for the worker, pushes the worker's branch there
and opens the pull requests, all as its own account, so that account needs write access to each. This module
checks that access and gets missing access fixed: for a repo the platform can open to itself, a top-level agent is
asked to grant it (once per repo a day); for any other, the owner is told (once per repo a day).

The check runs when a card is planned, with the board command, and before each run, as a backstop.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.registry import Registry
    from simplesoftwarefactory.datatypes.pulls import ForgeSource

# Regular imports
import sys
from dataclasses import dataclass
from zoneinfo import ZoneInfo

# Local imports
from simplesoftwarefactory.datatypes.pulls import Permission
from simplesoftwarefactory.forge.core import can_grant_write, get_identity, get_permission
from simplesoftwarefactory.state.alerts import add_alert, has_alert_mentioning_since
from simplesoftwarefactory.state.messages import add_message
from simplesoftwarefactory.posts import KIND_ACCESS


# ------------------------------------
# --- Constants
# ------------------------------------

# The platform's commands a request names
GRANT_ACCESS_COMMAND = "simplesoftwarefactory.commands.grant_access"
BOARD_COMMAND        = "simplesoftwarefactory.commands.board"


# ------------------------------------
# --- Classes
# ------------------------------------

# The card a repo's access is needed for
@dataclass(frozen=True, kw_only=True)
class AccessNeed:
    """
    Where write access is missing, and the card that needs it.

    --- Attributes ---
    project_name
        The card's project.
    card_title
        The card's title.
    repo
        The repo the platform cannot write to, as "owner/name".
    permission
        What the platform may do there now.
    card_number
        The card's number, or None for a card not on the board yet.
    card_id
        The card's ID, so the owner's notice is tied to it, or None.
    """

    project_name : str
    card_title   : str
    repo         : str
    permission   : Permission
    card_number  : int | None = None
    card_id      : str | None = None


# ------------------------------------
# --- Functions
# ------------------------------------

# Decide who fixes missing access, and tell them
def request_access(
        connection: sqlite3.Connection,
        registry: Registry,
        forge: ForgeSource,
        need: AccessNeed,
        *,
        now: datetime,
        start_top_agent: Callable[[str], Any],
    ) -> str:
    """
    Get the platform write access to a repo a card needs. If the platform can open the repo to itself and there is
    a top-level agent, queue that agent a message asking it to grant the access, once per repo a day, and wake it;
    otherwise tell the owner, once per repo a day. Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform, for its top-level agents, the owner's name and the time zone.
    forge
        The forge the repo is on.
    need
        The repo and the card that needs it.
    now
        Time zone aware current time.
    start_top_agent
        Starts a top-level agent, by its name.
    --- Returns ---
        What was done, for logs and the board command's output.
    """

    # Name the card and the local day
    number = f"#{need.card_number} " if need.card_number is not None else ""
    local = now.astimezone(ZoneInfo(registry.dispatcher.timezone))
    repo, project_name, owner = need.repo, need.project_name, registry.owner

    # A repo the platform can open to itself: the secretary, or else the overseer, grants it
    agent = registry.daily_agent()
    if agent is not None and can_grant_write(forge, repo=repo):
        python = sys.executable
        move = ""
        if need.card_number is not None:
            move = (
                f", and if the card is Blocked for this, move it back with `{python} -m {BOARD_COMMAND} "
                f"--project \"{project_name}\" move {need.card_number} --status \"To Do\"`"
            )
        text = (
            f"Platform: its account has {need.permission} access to {repo}, and {project_name} card "
            f"{number}(\"{need.card_title}\") needs write access there. It's {owner}'s repo, so grant it with "
            f"`{python} -m {GRANT_ACCESS_COMMAND} --repo {repo}`, tell {owner} you did{move}."
        )
        message_id = add_message(connection, agent.name, text, source_ref=f"access:{repo.lower()}:{local.date()}")
        if message_id is None:
            return f"already asked {agent.name} today to grant write access to {repo}"
        start_top_agent(agent.name)
        return f"asked {agent.name} to grant write access to {repo}"

    # Anyone else's repo: the owner is told
    start_of_day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    is_told = has_alert_mentioning_since(
        connection=connection,
        project=project_name,
        kind=KIND_ACCESS,
        text=repo,
        since=start_of_day,
    )
    if is_told:
        return f"already told {owner} today about write access to {repo}"
    account_name = get_identity(forge).name
    add_alert(
        connection,
        project_name,
        KIND_ACCESS,
        (
            f"{project_name} card {number}needs the platform's account to have write access to {repo} (it has "
            f"{need.permission}). Invite {account_name}, or change the card."
        ),
        card_item_id=need.card_id,
    )
    note = f"told {owner}: the platform needs write access to {repo}"

    # Return output
    return note


# Check the platform's access to a card's other repos, and get what is missing fixed
def check_card_access(
        connection: sqlite3.Connection,
        registry: Registry,
        forge: ForgeSource,
        *,
        project_name: str,
        card_title: str,
        repos: Sequence[str],
        now: datetime,
        start_top_agent: Callable[[str], Any],
        card_number: int | None = None,
        card_id: str | None = None,
    ) -> List[str]:
    """
    Check that the platform can write to each of a card's other repos, and for any it cannot, ask for the access.
    The card is kept either way: it is planned, so access can be granted before it is worked. Reads the forge and
    writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    registry
        The platform.
    forge
        The forge the repos are on.
    project_name
        The card's project.
    card_title
        The card's title.
    repos
        The other repos the card changes.
    now
        Time zone aware current time.
    start_top_agent
        Starts a top-level agent, by its name.
    card_number
        The card's number, if it has one yet.
    card_id
        The card's ID, if it has one yet.
    --- Returns ---
        One line per repo, such as "Access: ada-lovelace/site write", plus what was done about each gap.
    """

    # Check each repo, and ask where write access is missing
    lines = []
    for repo in repos:
        permission = get_permission(forge, repo=repo)
        lines.append(f"Access: {repo} {permission}")
        if permission != Permission.WRITE:
            need = AccessNeed(
                project_name=project_name,
                card_title=card_title,
                repo=repo,
                permission=permission,
                card_number=card_number,
                card_id=card_id,
            )
            note = request_access(connection, registry, forge, need, now=now, start_top_agent=start_top_agent)
            lines.append(f"  {note}")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Checks and requests access on a memory forge and a temporary state store."""

    # Import test tools
    import tempfile
    from datetime import UTC, datetime
    from pathlib import Path
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member
    from simplesoftwarefactory.registry import DispatcherSettings, Registry
    from simplesoftwarefactory.state.alerts import list_unsent_alerts
    from simplesoftwarefactory.state.messages import list_pending_messages
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.datatypes.pulls import ForgeSource
    from simplesoftwarefactory.forge.engines.memory import OPTION_STORE, MemoryForge

    # A forge where the owner is ada-lovelace, and the platform reads two repos and can't see a third
    permissions = {
        "ada-lovelace/site" : Permission.READ,
        "grace/tools"       : Permission.WRITE,
        "other/repo"        : Permission.NONE,
    }
    store = MemoryForge(owner="ada-lovelace", permission_by_repo=permissions)
    forge = ForgeSource(engine="memory", options={OPTION_STORE: store})
    dispatcher = DispatcherSettings(
        timezone="America/Hermosillo",
        start_hour=7,
        end_hour=21,
        run_time_limit_minutes=180,
        stall_hours=6,
        max_concurrent_runs=1,
    )
    overseer = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    registry = Registry(dispatcher=dispatcher, entries=[], overseer=overseer, owner="Ada")
    now = datetime.now(UTC)
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        woken: List[str] = []
        def ask(repo: str, platform: Registry = registry) -> str:
            need = AccessNeed(
                project_name="Chess",
                card_title="Site PR",
                repo=repo,
                permission=Permission.READ,
                card_number=16,
                card_id="I_16",
            )
            return request_access(connection, platform, forge, need, now=now, start_top_agent=woken.append)

        # The owner's repo: the overseer is asked once a day, with the commands to run
        assert ask("ada-lovelace/site") == "asked Overseer to grant write access to ada-lovelace/site"
        assert ask("ada-lovelace/site").startswith("already asked") and woken == ["Overseer"]
        message = list_pending_messages(connection=connection, project="Overseer")[0]
        assert f"-m {GRANT_ACCESS_COMMAND} --repo ada-lovelace/site" in message.text
        assert 'move 16 --status "To Do"' in message.text and "It's Ada's repo" in message.text

        # Anyone else's repo: the owner is told once a day, on the card
        assert ask("someone/else") == "told Ada: the platform needs write access to someone/else"
        assert ask("someone/else").startswith("already told")
        alerts = [row for row in list_unsent_alerts(connection=connection) if row["kind"] == KIND_ACCESS]
        assert len(alerts) == 1 and "Invite bot" in alerts[0]["text"] and alerts[0]["card_item_id"] == "I_16"

        # Without a top-level agent the owner is told about their own repo too
        nobody = Registry(dispatcher=dispatcher, entries=[], owner="Ada")
        assert ask("ada-lovelace/other", nobody).startswith("told Ada")
        connection.close()

    # A planned card: write is fine; anything less is sent to be fixed, and every repo is reported
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        woken = []
        lines = check_card_access(
            connection,
            registry,
            forge,
            project_name="Chess",
            card_title="Site PR",
            repos=list(permissions),
            now=now,
            start_top_agent=woken.append,
            card_number=16,
        )
        assert lines == [
            "Access: ada-lovelace/site read",
            "  asked Overseer to grant write access to ada-lovelace/site",
            "Access: grace/tools write",
            "Access: other/repo none",
            "  told Ada: the platform needs write access to other/repo",
        ]
        assert woken == ["Overseer"]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
