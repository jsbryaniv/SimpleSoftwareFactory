# Documentation
"""
Repo Access

Cross-repo work (docs/design.md section 3): a card may name other repos it changes,
in its Repos field. The platform clones them for the worker, pushes the worker's branch there
and opens the pull requests, all as the bot, so the bot needs Write on each. This module reads
the Repos field, checks the bot's access, and gets missing access fixed:

- parse_repos: the field's text to repo names (owner/name), the card's own repo left out.
- get_bot_permission: "write", "read" or "none", from GitHub's view of the repo as the bot.
- gh_owner, accept_invitation, grant_bot_write: the owner's `gh` login invites the bot with Write,
  and the bot accepts. Only for the owner's own repos (owned by the board's owner).
- request_access: who fixes missing access. For the owner's repo with an overseer, Overseer is asked
  (once per repo a day) to grant it with scripts/grant_access.py; otherwise the owner is pinged
  (once per repo a day).

The access check runs when a card is planned (board_cli.py add and edit), at project setup
(new_project.py --other-repo), and in the dispatcher before each run, as a backstop.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Any, Callable, List
    from datetime import datetime
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
    from simplesoftwarefactory.registry import Registry

# Regular imports
import os
import re
import sys
import subprocess
from zoneinfo import ZoneInfo

# Local imports
from simplesoftwarefactory.state.alerts import add_alert, has_alert_mentioning_since, list_unsent_alerts
from simplesoftwarefactory.state.messages import add_message, list_pending_messages
from simplesoftwarefactory.state.store import open_state
from simplesoftwarefactory.settings import REPO_ROOT
from simplesoftwarefactory.utils.github_api import GitHubApiError, run_rest


# ------------------------------------
# --- Constants
# ------------------------------------

# A repo name as GitHub allows it: owner/name
REPO_PATTERN = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")

# What the bot may do in a repo
PERMISSION_WRITE = "write"
PERMISSION_READ  = "read"
PERMISSION_NONE  = "none"

# The command the overseer (or the owner) grants access with
GRANT_SCRIPT = REPO_ROOT / "scripts" / "grant_access.py"

# Environment variables that would make gh act as the bot instead of the owner
BOT_TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")


# ------------------------------------
# --- Parsing (pure)
# ------------------------------------

# Split a Repos field into its entries
def _split(text: str | None) -> List[str]:
    """Return the field's entries, split on commas and whitespace."""
    return [part for part in re.split(r"[,\s]+", text or "") if part != ""]


# Read a card's Repos field
def parse_repos(text: str | None, own_repo: str | None = None) -> List[str]:
    """
    Return the repos a card's Repos field names, in order: split on commas and spaces, without
    duplicates (in any case), without the card's own repo, and without entries that aren't
    owner/name (find_bad_repos lists those).

    Parameters
    ----------
    text : str | None
        The field's value, such as "ada-lovelace/ada-lovelace.github.io, grace/site".
    own_repo : str | None
        The card's own repo, which needs no entry.

    Returns
    -------
    List[str]
        The other repos.
    """

    # Keep valid, new, other repos
    seen = {own_repo.lower()} if own_repo else set()
    repos = []
    for entry in _split(text=text):
        if REPO_PATTERN.match(entry) is None or entry.lower() in seen:
            continue
        seen.add(entry.lower())
        repos.append(entry)

    # Return output
    return repos


# List a Repos field's entries that aren't repo names
def find_bad_repos(text: str | None) -> List[str]:
    """Return the entries of a Repos field that aren't owner/name, so they can be reported."""
    return [entry for entry in _split(text=text) if REPO_PATTERN.match(entry) is None]


# Whether a repo is the owner's own
def is_owners_repo(settings: Settings, repo: str) -> bool:
    """Return True if the repo belongs to the board's owner (the owner)."""
    return repo.split("/")[0].lower() == settings.board_owner.lower()


# ------------------------------------
# --- GitHub
# ------------------------------------

# Read the bot's access to a repo
def get_bot_permission(settings: Settings, repo: str, *,
                       rest: Callable[..., Any] = run_rest) -> str:
    """
    Return what the bot may do in a repo: "write" (push and open pull requests), "read", or
    "none" (GitHub answers 404: the repo is private and hidden from the bot, or doesn't exist).

    Parameters
    ----------
    settings : Settings
        The bot's token.
    repo : str
        owner/name.
    rest : Callable[..., Any]
        Sends the REST request (github_api.run_rest; replaced in tests).

    Returns
    -------
    str
        One of PERMISSION_WRITE, PERMISSION_READ, PERMISSION_NONE.

    Raises
    ------
    GitHubApiError
        If GitHub fails in any other way.
    """

    # Ask GitHub, as the bot
    try:
        payload = rest(method="GET", path=f"/repos/{repo}", token=settings.github_token, host=settings.github_host)
    except GitHubApiError as error:
        if "HTTP 404" in str(error):
            return PERMISSION_NONE
        raise

    # Read its permissions
    permissions = (payload or {}).get("permissions") or {}
    if permissions.get("push") or permissions.get("admin") or permissions.get("maintain"):
        return PERMISSION_WRITE
    if permissions.get("pull"):
        return PERMISSION_READ
    return PERMISSION_NONE


# Run gh as the owner (the repo's owner), never as the bot
def gh_owner(arguments: List[str], *, check: bool = True,
             runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
             ) -> subprocess.CompletedProcess[str]:
    """
    Run gh with this machine's own login (the owner's), ignoring any bot token in the environment.

    Raises
    ------
    SystemExit
        If check is True and gh fails (scripts stop there).
    """
    environment = {key: value for key, value in os.environ.items()
                   if key not in BOT_TOKEN_VARIABLES}
    done = runner(["gh", *arguments], capture_output=True, text=True, env=environment,
                  timeout=120)
    if check and done.returncode != 0:
        raise SystemExit(f"gh {' '.join(arguments[:3])} failed: {done.stderr.strip()}")
    return done


# Accept the bot's pending invitation to a repo
def accept_invitation(settings: Settings, repo: str, *,
                      rest: Callable[..., Any] = run_rest) -> bool:
    """Accept the bot's pending invitation to a repo, as the bot. Return True if there was
    one."""
    for invitation in rest(method="GET", path="/user/repository_invitations",
                           token=settings.github_token, host=settings.github_host) or []:
        if invitation["repository"]["full_name"].lower() == repo.lower():
            rest(method="PATCH", path=f"/user/repository_invitations/{invitation['id']}",
                 token=settings.github_token, host=settings.github_host)
            return True
    return False


# Give the bot Write on one of the owner's repos, as the owner
def grant_bot_write(settings: Settings, repo: str, bot_login: str, *,
                    gh: Callable[..., subprocess.CompletedProcess[str]] = gh_owner,
                    rest: Callable[..., Any] = run_rest) -> str | None:
    """
    Invite the bot to a repo with Write, using the owner's gh login, accept the invitation as the
    bot, and check the result. Writes to GitHub.

    Parameters
    ----------
    settings : Settings
        The bot's token.
    repo : str
        owner/name.
    bot_login : str
        The bot's GitHub login.
    gh : Callable[..., subprocess.CompletedProcess[str]]
        Runs gh as the owner (gh_owner; replaced in tests).
    rest : Callable[..., Any]
        Sends REST requests as the bot (replaced in tests).

    Returns
    -------
    str | None
        Error text, or None once the bot has Write.
    """

    # Invite, as the owner (adding an existing collaborator only updates their permission)
    invited = gh(["api", "-X", "PUT", f"repos/{repo}/collaborators/{bot_login}",
                  "-f", "permission=push", "--silent"], check=False)
    if invited.returncode != 0:
        return f"The owner's gh could not invite {bot_login} to {repo}: {invited.stderr.strip()}"

    # Accept, as the bot, and check
    accept_invitation(settings=settings, repo=repo, rest=rest)
    permission = get_bot_permission(settings=settings, repo=repo, rest=rest)
    if permission != PERMISSION_WRITE:
        return f"{bot_login} still has {permission} access to {repo} after the invitation."
    return None


# ------------------------------------
# --- Getting access fixed
# ------------------------------------

# Decide who fixes missing access, and tell them
def request_access(
    connection: sqlite3.Connection,
    registry: Registry,
    settings: Settings,
    project_name: str,
    card_number: int | None,
    card_title: str,
    repo: str,
    permission: str,
    now: datetime,
    bot_login: str,
    *,
    card_item_id: str | None = None,
    start_overseer: Callable[[str], None] | None = None,
) -> str:
    """
    Get the bot Write on a repo a card needs. If the repo is the owner's and there is an overseer,
    queue her a message (once per repo a day) asking her to grant it, and wake her; otherwise
    ping the owner in needs-you (once per repo a day). Writes to the state store.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open state database.
    registry : Registry
        The registry (its overseer and time zone).
    settings : Settings
        Who owns the boards (the owner).
    project_name : str
        The card's project.
    card_number : int | None
        The card's issue number.
    card_title : str
        The card's title.
    repo : str
        The repo that needs Write.
    permission : str
        What the bot has there now.
    now : datetime
        The current time.
    bot_login : str
        The bot's login, named in the owner's ping.
    card_item_id : str | None
        The card's board item, so the ping is tied to it.
    start_overseer : Callable[[str], None] | None
        Wakes the agent that gets the notice, by name; None starts its process
        (dispatcher.start_overseer_process).

    Returns
    -------
    str
        What was done, for logs and the board command's output.
    """

    # Name the card and the day (posts imports board, which imports this module)
    from simplesoftwarefactory.posts import KIND_ACCESS
    number = f"#{card_number} " if card_number is not None else ""
    day = now.astimezone(ZoneInfo(registry.dispatcher.timezone)).date()

    # The owner's repo: the secretary (or the overseer, if there is none) asks the owner's grant
    overseer = registry.daily_agent()
    if overseer is not None and is_owners_repo(settings=settings, repo=repo):
        move = ""
        if card_number is not None:
            move = (f", and if the card is Blocked for this, move it back with "
                    f"`board_cli.py --project \"{project_name}\" move {card_number} "
                    f"--status \"To Do\"`")
        text = (f"Platform: the bot has {permission} access to {repo}, and {project_name} card "
                f"{number}(\"{card_title}\") needs Write there. It's {registry.owner}'s repo, "
                f"so grant it with `{sys.executable} {GRANT_SCRIPT} --repo {repo}`, tell "
                f"{registry.owner} you did{move}.")
        message_id = add_message(connection=connection, project=overseer.name, text=text,
                                       source_ref=f"access:{repo.lower()}:{day}")
        if message_id is None:
            return f"already asked {overseer.name} today to grant Write on {repo}"
        if start_overseer is None:
            from simplesoftwarefactory.dispatcher import start_overseer_process
            start_overseer = start_overseer_process
        start_overseer(overseer.name)
        return f"asked {overseer.name} to grant Write on {repo}"

    # Anyone else's: the owner is pinged
    start_of_day = get_start_of_day(now=now, timezone=registry.dispatcher.timezone)
    if has_alert_mentioning_since(connection=connection, project=project_name,
                                        kind=KIND_ACCESS, text=repo, since=start_of_day):
        return f"already pinged {registry.owner} today about Write on {repo}"
    add_alert(connection=connection, project=project_name, kind=KIND_ACCESS,
                    card_item_id=card_item_id,
                    text=(f"{project_name} card {number}needs the bot to have Write on {repo} "
                          f"(it has {permission}). Invite {bot_login}, or change the card."))
    return f"pinged {registry.owner}: the bot needs Write on {repo}"


# The start of the local day
def get_start_of_day(now: datetime, timezone: str) -> datetime:
    """Return midnight of now's day in the time zone."""
    local = now.astimezone(ZoneInfo(timezone))
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: GitHub and gh are stubbed."""

    # Local imports used only by the test
    import tempfile
    from simplesoftwarefactory.posts import KIND_ACCESS
    from pathlib import Path
    from datetime import datetime as Datetime, UTC
    from simplesoftwarefactory.utils.github_api import GithubSettings as Settings
    from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, Member
    from simplesoftwarefactory.registry import DispatcherSettings, Registry

    # The Repos field: commas and spaces, duplicates, the own repo dropped, bad names skipped
    text = "ada-lovelace/site, grace/tools ada-lovelace/SITE,  Grace/Chess not-a-repo a/b/c"
    assert parse_repos(text=text, own_repo="grace/chess") == ["ada-lovelace/site", "grace/tools"]
    assert find_bad_repos(text=text) == ["not-a-repo", "a/b/c"]
    assert parse_repos(text=None) == [] and parse_repos(text="") == []

    # The bot's permission, from GitHub's payload; a 404 is none
    settings = Settings(github_token="t", board_owner="ada-lovelace")
    def rest_for(payload: Any) -> Callable[..., Any]:
        def rest(method: str, path: str, token: str, body: Any = None, host: str = "") -> Any:
            if isinstance(payload, Exception):
                raise payload
            return payload
        return rest
    assert get_bot_permission(settings=settings, repo="a/b", rest=rest_for(
        {"permissions": {"push": True, "pull": True}})) == PERMISSION_WRITE
    assert get_bot_permission(settings=settings, repo="a/b", rest=rest_for(
        {"permissions": {"push": False, "pull": True}})) == PERMISSION_READ
    assert get_bot_permission(settings=settings, repo="a/b", rest=rest_for(
        GitHubApiError("GitHub returned HTTP 404 for GET /repos/a/b"))) == PERMISSION_NONE
    try:
        get_bot_permission(settings=settings, repo="a/b",
                           rest=rest_for(GitHubApiError("GitHub returned HTTP 502")))
        raise AssertionError("Expected a 502 to raise")
    except GitHubApiError:
        pass

    # Granting: the owner's gh invites, the bot accepts, and the result is checked
    calls: List[str] = []
    def gh_ok(arguments: List[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        calls.append(" ".join(arguments))
        return subprocess.CompletedProcess(args=arguments, returncode=0, stdout="", stderr="")
    def rest_grant(method: str, path: str, token: str, body: Any = None, host: str = "") -> Any:
        calls.append(f"{method} {path}")
        if path == "/user/repository_invitations":
            return [{"id": 5, "repository": {"full_name": "ada-lovelace/site"}}]
        return {"permissions": {"push": True}}
    assert grant_bot_write(settings=settings, repo="ada-lovelace/site", bot_login="bot",
                           gh=gh_ok, rest=rest_grant) is None
    assert ("api -X PUT repos/ada-lovelace/site/collaborators/bot -f permission=push --silent"
            in calls)
    assert "PATCH /user/repository_invitations/5" in calls
    def gh_fail(arguments: List[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=arguments, returncode=1, stdout="",
                                           stderr="HTTP 403")
    assert "could not invite" in (grant_bot_write(settings=settings, repo="ada-lovelace/site",
                                                  bot_login="bot", gh=gh_fail,
                                                  rest=rest_grant) or "")

    # gh as the owner never sees the bot's token
    seen: List[Any] = []
    def runner(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")
    os.environ["GH_TOKEN"] = "bot-token"
    try:
        gh_owner(["api", "user"], runner=runner)
    finally:
        del os.environ["GH_TOKEN"]
    assert "GH_TOKEN" not in seen[0]

    # Who fixes it: the overseer for the owner's repo (once a day), the owner for anyone else's
    # (once a day)
    dispatcher = DispatcherSettings(timezone="America/Hermosillo", start_hour=7, end_hour=21,
                                    run_time_limit_minutes=180, stall_hours=6,
                                    max_concurrent_runs=1)
    overseer_member = Member(name="Overseer", agent=AGENT_CLAUDE_CODE)
    registry = Registry(dispatcher=dispatcher, entries=[], overseer=overseer_member, owner="Ada")
    now = Datetime.now(UTC)
    with tempfile.TemporaryDirectory() as folder:
        connection = open_state(db_path=Path(folder) / "state.db")
        woken: List[str] = []
        def ask(repo: str, registry_now: Registry = registry) -> str:
            return request_access(connection=connection, registry=registry_now,
                                  settings=settings, project_name="Chess", card_number=16,
                                  card_title="Site PR", repo=repo, permission=PERMISSION_READ,
                                  now=now, bot_login="bot", card_item_id="I_16",
                                  start_overseer=lambda name: woken.append(name))
        assert ask("ada-lovelace/site") == "asked Overseer to grant Write on ada-lovelace/site"
        assert ask("ada-lovelace/site").startswith("already asked") and woken == ["Overseer"]
        message = list_pending_messages(connection=connection, project="Overseer")[0]
        assert "grant_access.py --repo ada-lovelace/site" in message.text
        assert 'move 16 --status "To Do"' in message.text
        assert ask("someone/else") == "pinged Ada: the bot needs Write on someone/else"
        assert ask("someone/else").startswith("already pinged")
        alerts = [row for row in list_unsent_alerts(connection=connection)
                  if row["kind"] == KIND_ACCESS]
        assert len(alerts) == 1 and "Invite bot" in alerts[0]["text"]
        assert alerts[0]["card_item_id"] == "I_16"
        no_overseer = Registry(dispatcher=dispatcher, entries=[], overseer=None, owner="Ada")
        assert ask("ada-lovelace/other", no_overseer).startswith("pinged Ada")
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
