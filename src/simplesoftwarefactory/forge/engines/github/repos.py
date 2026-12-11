# Documentation
"""
GitHub Repos

Getting a GitHub repo ready for the platform: making sure it exists and the platform's account can write to it,
then giving it the labels, branch setting and review workflow the platform relies on.

With two logins, the owner's own `gh` login on this machine creates the repo and invites the platform's account.
With a single login, the platform's token is the only account there is: the repo must already exist and be
writable, nothing is created or invited, and any step the token is not allowed to take is skipped and said.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import subprocess
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from simplesoftwarefactory.utils.github_api import GithubSettings

# Local imports
from simplesoftwarefactory.datatypes.errors import ToolError
from simplesoftwarefactory.forge.engines.github.access import PERMISSION_WRITE, accept_invitation, fetch_permission
from simplesoftwarefactory.forge.engines.github.access import run_owner_gh
from simplesoftwarefactory.forge.engines.github.pulls import install_review_workflow
from simplesoftwarefactory.utils.github_api import GitHubApiError, run_rest


# ------------------------------------
# --- Constants
# ------------------------------------

# Labels every project repo has: (name, color, description)
LABELS = (
    ("auto-merge", "0e8a16", "Merge the card's pull request without the owner's review"),
    ("review", "5319e7", "The owner reviews this card, even without a pull request"),
    ("owner-review", "d93f0b", "A major change: the owner reviews it before it merges"),
)


# ------------------------------------
# --- Functions
# ------------------------------------

# Make sure a repo exists and the platform's account can write to it
def ensure_repo(
        settings: GithubSettings,
        repo: str,
        account_name: str,
        *,
        description: str = "",
        is_single_login: bool = False,
        gh: Callable[..., subprocess.CompletedProcess[str]] = run_owner_gh,
        rest: Callable[..., Any] = run_rest,
    ) -> List[str]:
    """
    Create a private repo, or adopt the one that is there, and give the platform's account write access. With a
    single login nothing is created: the repo must exist and be writable already, or ToolError is raised. Writes
    to GitHub.

    --- Arguments ---
    settings
        The account's token and the host.
    repo
        The repo, as "owner/name".
    account_name
        The platform's account.
    description
        One line describing a repo that is created.
    is_single_login
        True when the token's account is the only login on this machine.
    gh
        Runs gh as the owner. Replaced in tests.
    rest
        Sends requests as the account. Replaced in tests.
    --- Returns ---
        One line per thing done.
    """

    # A single login: the repo is the owner's to make, and has to be writable as it is
    if is_single_login:
        permission = fetch_permission(settings, repo, rest=rest)
        if permission != PERMISSION_WRITE:
            raise ToolError(
                f"{account_name} has {permission} access to {repo}. Create the repo if it doesn't exist, give "
                f"{account_name} write access to it, and run this again.",
            )
        return [f"Adopted {repo}"]

    # Two logins: create or adopt as the owner, then invite the account and accept as the account
    lines = []
    if gh(["repo", "view", repo, "--json", "name"], should_check=False).returncode == 0:
        lines.append(f"Adopted {repo}")
    else:
        gh(["repo", "create", repo, "--private", "--description", description])
        lines.append(f"Created {repo} (private)")
    gh(["api", "-X", "PUT", f"repos/{repo}/collaborators/{account_name}", "-f", "permission=push", "--silent"])
    if accept_invitation(settings, repo, rest=rest):
        lines.append(f"{account_name} joined {repo}")

    # Return output
    return lines


# Give a repo what the platform relies on
def prepare_repo(
        settings: GithubSettings,
        repo: str,
        account_name: str,
        *,
        is_single_login: bool = False,
        gh: Callable[..., subprocess.CompletedProcess[str]] = run_owner_gh,
        rest: Callable[..., Any] = run_rest,
        install: Callable[..., str] = install_review_workflow,
    ) -> List[str]:
    """
    Set a repo to delete merged branches, add the platform's labels, and install the review workflow. Safe to
    run again. A step the account is not allowed to take is skipped and said, so a repo the owner only has
    ordinary access to still works. Writes to GitHub.

    --- Arguments ---
    settings
        The account's token and the host.
    repo
        The repo, as "owner/name".
    account_name
        The platform's account, whose own reviews the workflow ignores.
    is_single_login
        True when the token's account is the only login on this machine.
    gh
        Runs gh as the owner. Replaced in tests.
    rest
        Sends requests as the account. Replaced in tests.
    install
        Installs the review workflow. Replaced in tests.
    --- Returns ---
        One line per thing done or skipped.
    """

    # Merged branches delete themselves: the owner's setting, or the token's if it is allowed
    lines = []
    token, host = settings.github_token, settings.github_host
    if is_single_login:
        try:
            rest(method="PATCH", path=f"/repos/{repo}", token=token, host=host, body={"delete_branch_on_merge": True})
        except GitHubApiError:
            lines.append(f"{repo}: merged branches are not deleted automatically (the setting needs admin access)")
    else:
        gh(["api", "-X", "PATCH", f"repos/{repo}", "-F", "delete_branch_on_merge=true", "--silent"])

    # The labels; one that is already there is left alone
    n_added = 0
    for name, color, description in LABELS:
        try:
            body = {"name": name, "color": color, "description": description}
            rest(method="POST", path=f"/repos/{repo}/labels", token=token, host=host, body=body)
            n_added += 1
        except GitHubApiError:
            pass
    lines.append(f"{repo}: {n_added} label(s) added, {len(LABELS) - n_added} already there or not allowed")

    # The review workflow, which a token without the workflow permission cannot install
    try:
        lines.append(install(settings=settings, repo=repo, bot_login=account_name))
    except GitHubApiError as error:
        lines.append(f"{repo}: the review workflow was not installed: {error}")

    # Return output
    return lines


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Offline: GitHub and gh are replaced."""

    # Import test tools
    import subprocess
    import pytest
    from simplesoftwarefactory.utils.github_api import GithubSettings

    # Record what gh and the API are asked; a repo named "new" does not exist yet
    settings = GithubSettings(github_token="t", board_owner="ada-lovelace")
    calls: List[str] = []
    def gh(arguments: List[str], *, should_check: bool = True) -> subprocess.CompletedProcess[str]:
        calls.append("gh " + " ".join(arguments[:3]))
        is_missing = arguments[:2] == ["repo", "view"] and arguments[2].endswith("/new")
        return subprocess.CompletedProcess(args=arguments, returncode=1 if is_missing else 0, stdout="", stderr="")
    def make_rest(permission: Dict[str, bool], refused: Tuple[str, ...] = ()) -> Callable[..., object]:
        def rest(method: str, path: str, token: str, body: object = None, host: str = "") -> object:
            calls.append(f"{method} {path}")
            if method in refused:
                raise GitHubApiError(f"GitHub returned HTTP 403 for {method} {path}")
            if path == "/user/repository_invitations":
                return [{"id": 5, "repository": {"full_name": "ada-lovelace/new"}}]
            return {"permissions": permission}
        return rest
    can_write = make_rest({"push": True})

    # Two logins: a missing repo is created, an existing one adopted, and the account invited and joined
    assert ensure_repo(settings, "ada-lovelace/new", "bot", gh=gh, rest=can_write) == [
        "Created ada-lovelace/new (private)",
        "bot joined ada-lovelace/new",
    ]
    assert "gh repo create ada-lovelace/new" in calls and "PATCH /user/repository_invitations/5" in calls
    assert ensure_repo(settings, "ada-lovelace/old", "bot", gh=gh, rest=can_write) == ["Adopted ada-lovelace/old"]

    # A single login never runs gh: a writable repo is adopted, and anything less stops with what to do
    calls.clear()
    assert ensure_repo(settings, "work/app", "ada", is_single_login=True, gh=gh, rest=can_write) == ["Adopted work/app"]
    with pytest.raises(ToolError, match="give ada write access"):
        ensure_repo(settings, "work/app", "ada", is_single_login=True, gh=gh, rest=make_rest({"pull": True}))
    assert not any(call.startswith("gh ") for call in calls)

    # Preparing: the branch setting, the labels and the workflow
    def install(settings: GithubSettings, repo: str, bot_login: str) -> str:
        return f"{repo}: installed the workflow for {bot_login}"
    lines = prepare_repo(settings, "ada-lovelace/new", "bot", gh=gh, rest=can_write, install=install)
    assert lines == [
        "ada-lovelace/new: 3 label(s) added, 0 already there or not allowed",
        "ada-lovelace/new: installed the workflow for bot",
    ]

    # With a single login and ordinary access, what is not allowed is skipped and said
    def install_refused(settings: GithubSettings, repo: str, bot_login: str) -> str:
        raise GitHubApiError("GitHub returned HTTP 404")
    calls.clear()
    lines = prepare_repo(
        settings,
        "work/app",
        "ada",
        is_single_login=True,
        gh=gh,
        rest=make_rest({"push": True}, refused=("PATCH", "POST")),
        install=install_refused,
    )
    assert lines == [
        "work/app: merged branches are not deleted automatically (the setting needs admin access)",
        "work/app: 0 label(s) added, 3 already there or not allowed",
        "work/app: the review workflow was not installed: GitHub returned HTTP 404",
    ]
    assert not any(call.startswith("gh ") for call in calls)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
