# Documentation
"""
Git Sync

Every card's work lives on its own branch (board.get_card_branch), and every run is bracketed
by two syncs, so agents only have to do the work:

- Before a run, prepare_branch makes the project folder match the card's branch on GitHub
  exactly, creating the branch from its base for a new card. The base is the repo's default
  branch unless the card names another (software projects). It never throws away work GitHub
  doesn't have: first, any uncommitted changes and any commits not on GitHub are committed as
  the bot and pushed to the branch the folder is on (whichever card's it is), or, if the folder
  is on the default branch or on no branch, to a new rescue/ branch, so nothing reaches the
  default branch unreviewed. If that push fails, nothing is reset and an error is returned.
  Only then is the folder reset (gitignored files such as .venv are kept). If the default
  branch moved on, it is merged in; if that conflicts, the merge is undone and the agent is
  told to resolve it.
- After every run, whatever its outcome, sync_branch commits whatever the run left uncommitted
  (never the platform's .cache/ exchange folder) as the bot, then pushes the branch, including
  any commits the agent chose to make itself.

Cross-repo work: a card's other repos are cloned inside the worker's folder, under .repos/
(OTHER_REPOS_DIR), and prepared and synced with the same two functions. ensure_local_exclude
keeps .repos/ out of the project's own repo through .git/info/exclude (nothing committed), so
it is never committed, never counts as leftover work, and survives the reset. has_diff tells
whether a branch really changes anything, so no empty pull request is opened.

Agents run in a sandbox with no network and no GitHub credentials, so the dispatcher does both,
authenticating as the bot with its token for these commands only. A folder that is not a git
repo, or has no origin remote, is left alone. Failures are returned as error text, never
raised, so the dispatcher can alert the owner and carry on.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import List

# Regular imports
import os
import re
import subprocess
import time
from pathlib import Path
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.datatypes.pulls import Identity
from datetime import datetime, UTC


# ------------------------------------
# --- Constants
# ------------------------------------

# Where a card's other repos are cloned, inside the worker's folder (cross-repo work)
OTHER_REPOS_DIR = ".repos"

# Paths never committed: the platform's exchange folder with the agent, and other repos' clones
EXCLUDED_PATHS = (".cache", OTHER_REPOS_DIR)

# Seconds to wait for any git command (pushes can be slow)
GIT_TIMEOUT_SECONDS = 120

# Environment variable that hands the bot's token to the credential helper below
TOKEN_VARIABLE = "SIMPLESF_GIT_TOKEN"

# The host of GitHub itself, used when a login names none
HOST_GITHUB = "github.com"

# Branch assumed when the remote does not say which is its default
FALLBACK_BASE = "main"

# Where work found on the default branch (or on no branch) is saved before a reset
RESCUE_PREFIX = "rescue/"

# Environment variables that override any commit identity given on the command line
IDENTITY_VARIABLES = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                      "GIT_COMMITTER_EMAIL")


# ------------------------------------
# --- Data structures
# ------------------------------------

# How git signs in to the forge
@dataclass(frozen=True, kw_only=True)
class GitLogin:
    """
    The account git uses for one host, in place of any login stored on the machine.

    --- Attributes ---
    token
        The account's access token.
    host
        The forge's host. The token is offered to this host only.
    """

    token : str = field(repr=False)
    host  : str = HOST_GITHUB


# What preparing a branch did
@dataclass(frozen=True)
class PrepareResult:
    """
    The result of making a project folder match a card's branch.

    --- Attributes ---
    base
        The default branch the card's branch comes from, or None if the folder has no remote.
    error
        What went wrong, or None.
    conflict
        True if the default branch could not be merged in cleanly; the agent must resolve it.
    saved
        What local work GitHub didn't have was pushed before the reset, and where, or None.
    rescued
        True if that work went to a new rescue/ branch, which someone has to look at.
    """

    base     : str | None
    error    : str | None
    conflict : bool
    saved    : str | None = None
    rescued  : bool = False


# What the end-of-run sync did
@dataclass(frozen=True)
class SyncResult:
    """
    The result of committing and pushing a card's branch.

    --- Attributes ---
    commit
        Short hash of the commit made for leftover changes, or None if there were none.
    pushed
        True if the branch was pushed.
    ahead
        Commits the branch has that the default branch does not. 0 means no work to review.
    error
        What went wrong, or None.
    """

    commit : str | None
    pushed : bool
    ahead  : int
    error  : str | None


# ------------------------------------
# --- Helpers
# ------------------------------------

# Run one git command in a folder
def _git(
        folder: Path,
        arguments: List[str],
        *,
        login: GitLogin | None = None,
    ) -> subprocess.CompletedProcess[str]:
    """Run git in the folder, authenticating to GitHub with the token if one is given."""
    environment = None
    prefix: List[str] = []
    if login is not None:
        environment = {**os.environ, TOKEN_VARIABLE: login.token}
        prefix = get_credential_arguments(host=login.host)
    return subprocess.run(
        ["git", *prefix, *arguments],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_SECONDS,
        env=environment,
    )


# Say why a git command failed
def _failure_text(completed: subprocess.CompletedProcess[str]) -> str:
    """
    Return git's message for a failed command: stderr, or stdout when stderr is empty. A merge conflict is written to
    stdout (and a pull that stops on one leaves stderr empty), so reading stderr alone gave an empty reason.
    """
    return completed.stderr.strip() or completed.stdout.strip()


# Build the git settings that sign in to one host with the platform's token
def get_credential_arguments(host: str) -> List[str]:
    """
    Return git -c arguments that make requests to a host use the token in TOKEN_VARIABLE instead of any stored login.
    The token is offered to that host only, so a remote pointed elsewhere never receives it.
    """
    helper = f'!f() {{ echo username=x-access-token; echo "password=${TOKEN_VARIABLE}"; }}; f'
    arguments = [
        "-c", "credential.helper=",
        "-c", f"credential.https://{host}.helper=",
        "-c", f"credential.https://{host}.helper={helper}",
    ]
    return arguments


# Check whether a folder is a git repo with an origin remote
def _has_origin(folder: Path) -> bool:
    """Return True if the folder is a git repo with a remote named origin."""
    if not folder.is_dir():
        return False
    return _git(folder=folder, arguments=["remote", "get-url", "origin"]).returncode == 0


# Check whether a ref exists
def _has_ref(folder: Path, ref: str) -> bool:
    """Return True if the ref (such as origin/card/1-x) exists locally."""
    return _git(folder=folder, arguments=["rev-parse", "--verify", "-q", ref]).returncode == 0


# Return the identity arguments for a commit or merge
def _identity(author: Identity) -> List[str]:
    """Return git -c arguments that set the author and committer."""
    return ["-c", f"user.name={author.name}", "-c", f"user.email={author.email}"]


# Describe the local work GitHub doesn't have
def _find_unsaved_work(folder: Path) -> tuple[bool, int]:
    """Return whether the folder has uncommitted changes (outside EXCLUDED_PATHS, and not
    gitignored), and how many commits HEAD has that no origin branch has."""
    excluded = [f":(exclude){path}" for path in EXCLUDED_PATHS]
    status = _git(
        folder=folder,
        arguments=["status", "--porcelain", "--untracked-files=all",
                   "--", ".", *excluded],
    )
    dirty = status.stdout.strip() != ""
    unpushed = 0
    if _has_ref(folder=folder, ref="HEAD"):
        counted = _git(
            folder=folder,
            arguments=["rev-list", "--count", "HEAD", "--not",
                       "--remotes=origin"],
        )
        unpushed = int(counted.stdout.strip() or "0")
    return dirty, unpushed


# Push local work GitHub doesn't have, before anything resets the folder
def save_local_work(
        folder: Path,
        protected: List[str],
        author: Identity,
        login: GitLogin | None = None,
        *,
        message: str = "Work left from an earlier run, saved by the platform before a reset",
    ) -> tuple[str | None, bool, str | None]:
    """
    Commit uncommitted changes as the author and push every commit GitHub doesn't have: to the
    branch the folder is on, or to a new rescue/ branch if that is a protected branch or no
    branch. Writes to the repo and the remote.

    --- Arguments ---
    folder
        A repo with an origin remote, freshly fetched.
    protected
        Branches that never get work pushed to them here: the default branch first, then any
        base branch cards start from.
    author
        Identity for the commit of leftover changes.
    login
        The platform's sign-in for the forge; None uses the machine's own.
    message
        Commit message for leftover changes.
    --- Returns ---
        What was saved and where (None if there was nothing to save), whether it went to a
        rescue/ branch, and an error if the work could not be pushed (then it is still local,
        and must not be reset).
    """

    # Anything to save?
    dirty, unpushed = _find_unsaved_work(folder=folder)
    if not dirty and unpushed == 0:
        return None, False, None

    # Push to the branch the folder is on, unless that is the default branch or none
    current = _git(folder=folder, arguments=["symbolic-ref", "-q", "--short", "HEAD"])
    target = current.stdout.strip() if current.returncode == 0 else ""
    rescued = target == "" or target in protected
    if rescued:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = f"{RESCUE_PREFIX}{target or 'detached'}-{stamp}"
        switched = _git(folder=folder, arguments=["checkout", "-q", "-b", target])
        if switched.returncode != 0:
            return None, False, (f"local work GitHub doesn't have could not be moved to "
                                 f"{target}, so nothing was reset: {switched.stderr.strip()}")

    # Commit and push it, then make sure GitHub really has it
    sync = sync_branch(folder=folder, branch=target, base=protected[0], message=message, author=author, login=login)
    dirty_after, unpushed_after = _find_unsaved_work(folder=folder)
    if sync.error is not None or dirty_after or unpushed_after > 0:
        reason = sync.error or "it is still not on GitHub"
        return None, rescued, (f"local work on {target} could not be pushed, so nothing was "
                               f"reset: {reason}")

    # Return output
    parts = []
    if unpushed > 0:
        parts.append(f"{unpushed} unpushed commit{'s' if unpushed != 1 else ''}")
    if dirty:
        parts.append("uncommitted changes" + (f" (committed as {sync.commit})"
                                              if sync.commit else ""))
    saved = f"pushed {' and '.join(parts)} to {target} before resetting the folder"
    return saved, rescued, None


# ------------------------------------
# --- Functions
# ------------------------------------

# Read "owner/name" from a GitHub remote URL
def parse_github_repo(url: str) -> str | None:
    """Return "owner/name" from an https or ssh GitHub URL, or None for other URLs."""
    match = re.search(r"^(?:https?://|ssh://)?(?:[^@/]+@)?[^/:]+\.[^/:]+[:/]([^/]+)/([^/]+?)(\.git)?/?$", url.strip())
    if match is None:
        return None
    return f"{match.group(1)}/{match.group(2)}"


# Find the GitHub repo a folder belongs to
def get_github_repo(folder: Path) -> str | None:
    """
    Return the folder's GitHub repo as "owner/name", from its origin remote.

    --- Arguments ---
    folder
        Project folder.
    --- Returns ---
        The repo, or None if the folder has no GitHub origin.
    """

    # Read origin
    if not _has_origin(folder=folder):
        return None
    url = _git(folder=folder, arguments=["remote", "get-url", "origin"]).stdout.strip()

    # Return output
    repo = parse_github_repo(url=url)
    return repo


# Find the default branch of a folder's remote
def get_default_branch(folder: Path, login: GitLogin | None = None) -> str:
    """
    Return the remote's default branch name, such as main or master.

    --- Arguments ---
    folder
        Project folder with an origin remote.
    login
        The platform's sign-in for the forge; None uses the machine's own.
    --- Returns ---
        The default branch name.
    """

    # Ask the local copy first, then the remote
    for attempt in range(2):
        head = _git(folder=folder, arguments=["rev-parse", "--abbrev-ref", "origin/HEAD"])
        if head.returncode == 0 and head.stdout.strip().startswith("origin/"):
            return head.stdout.strip().removeprefix("origin/")
        if attempt == 0:
            _git(folder=folder, arguments=["remote", "set-head", "origin", "--auto"], login=login)

    # Fall back
    return FALLBACK_BASE


# Make a project folder match a card's branch on GitHub
def prepare_branch(
        folder: Path,
        branch: str,
        author: Identity,
        login: GitLogin | None = None,
        *,
        base: str | None = None,
    ) -> PrepareResult:
    """
    Fetch, push any local work GitHub doesn't have (save_local_work), then check out the card's
    branch exactly as GitHub has it, or create it from the default branch. Merges in the
    default branch if it moved on. Never resets work GitHub doesn't have: if it can't be
    pushed, nothing is reset and the error says so.

    --- Arguments ---
    folder
        Project folder.
    branch
        The card's branch name.
    author
        Identity for the merge commit, if one is needed.
    login
        The platform's sign-in for the forge; None uses the machine's own.
    base
        The branch to start from and merge in, or None for the repo's default branch.
    --- Returns ---
        The default branch, and any error or merge conflict.
    """

    # Leave folders without a remote alone
    if not _has_origin(folder=folder):
        return PrepareResult(base=None, error=None, conflict=False)

    # Fetch
    fetched = _git(folder=folder, arguments=["fetch", "-q", "--prune", "origin"], login=login)
    if fetched.returncode != 0:
        return PrepareResult(base=None, error=f"git fetch failed: {fetched.stderr.strip()}", conflict=False)
    if base is None:
        base = get_default_branch(folder=folder, login=login)
    elif not _has_ref(folder=folder, ref=f"origin/{base}"):
        return PrepareResult(base=None, error=f"base branch {base!r} is not on GitHub", conflict=False)

    # Push local work GitHub doesn't have, on any branch, before anything is reset
    default = get_default_branch(folder=folder, login=login)
    saved, rescued, problem = save_local_work(folder=folder, protected=[default, base], author=author, login=login)
    if problem is not None:
        return PrepareResult(base=base, error=problem, conflict=False, rescued=rescued)
    if saved is not None:
        _git(folder=folder, arguments=["fetch", "-q", "--prune", "origin"], login=login)

    # Check out the branch as GitHub has it, or start it from the default branch
    branch_exists = _has_ref(folder=folder, ref=f"origin/{branch}")
    start = f"origin/{branch}" if branch_exists else f"origin/{base}"
    # --no-track: a tracking branch writes its upstream into .git/config, which a protected sandbox path can leave
    # locked (see clear_stale_locks). Every push names its branch, so nothing needs the upstream
    for arguments in (["checkout", "-q", "-f", "--no-track", "-B", branch, start], ["clean", "-q", "-fd"]):
        finished = _git(folder=folder, arguments=arguments)
        if finished.returncode != 0:
            error = f"git {arguments[0]} failed: {finished.stderr.strip()}"
            return PrepareResult(base=base, error=error, conflict=False, saved=saved, rescued=rescued)

    # Bring in the default branch if it moved on
    conflict = False
    if branch_exists:
        merge = ["merge", "-q", "--no-edit", f"origin/{base}"]
        merged = _git(folder=folder, arguments=[*_identity(author=author), *merge])
        if merged.returncode != 0:
            _git(folder=folder, arguments=["merge", "--abort"])
            conflict = True

    # Return output
    result = PrepareResult(base=base, error=None, conflict=conflict, saved=saved, rescued=rescued)
    return result


# Commit leftovers and push the card's branch
def sync_branch(
        folder: Path,
        branch: str,
        base: str,
        message: str,
        author: Identity,
        login: GitLogin | None = None,
    ) -> SyncResult:
    """
    Commit whatever a run left uncommitted, then push the branch if it has work the default
    branch lacks. Writes to the repo and the remote.

    --- Arguments ---
    folder
        Project folder, on the card's branch.
    branch
        The card's branch name.
    base
        The default branch.
    message
        Commit message for leftover changes.
    author
        Identity for that commit.
    login
        The platform's sign-in for the forge; None uses the machine's own.
    --- Returns ---
        What was committed and pushed, or the error.
    """

    # Leave folders without a remote alone
    if not _has_origin(folder=folder):
        return SyncResult(commit=None, pushed=False, ahead=0, error=None)

    # Stage everything, then unstage excluded paths if they are not already ignored
    staged = _git(folder=folder, arguments=["add", "-A"])
    if staged.returncode != 0:
        error = f"git add failed: {staged.stderr.strip()}"
        return SyncResult(commit=None, pushed=False, ahead=0, error=error)
    for path in EXCLUDED_PATHS:
        unstage = ["rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", path]
        _git(folder=folder, arguments=unstage)

    # Commit leftovers, if any, as the author
    commit = None
    if _git(folder=folder, arguments=["diff", "--cached", "--quiet"]).returncode != 0:
        committed = _git(
            folder=folder,
            arguments=[*_identity(author=author), "commit", "-q", "-m", message],
        )
        if committed.returncode != 0:
            error = f"git commit failed: {committed.stderr.strip()}"
            return SyncResult(commit=None, pushed=False, ahead=0, error=error)
        commit = _git(folder=folder, arguments=["rev-parse", "--short", "HEAD"]).stdout.strip()

    # Stop if the branch has nothing the default branch lacks
    counted = _git(folder=folder, arguments=["rev-list", "--count", f"origin/{base}..HEAD"])
    ahead = int(counted.stdout.strip() or "0")
    if ahead == 0:
        return SyncResult(commit=commit, pushed=False, ahead=0, error=None)

    # Push; if someone else pushed to the branch meanwhile, merge their work and push again
    push = ["push", "-q", "origin", f"HEAD:refs/heads/{branch}"]
    pushed = _git(folder=folder, arguments=push, login=login)
    if pushed.returncode != 0:
        pull = [*_identity(author=author), "pull", "-q", "--no-rebase", "--no-edit", "origin",
                branch]
        pulled = _git(folder=folder, arguments=pull, login=login)
        if pulled.returncode != 0:
            _git(folder=folder, arguments=["merge", "--abort"])
            error = f"git push failed and the branch could not be updated: {_failure_text(pulled)}"
            return SyncResult(commit=commit, pushed=False, ahead=ahead, error=error)
        pushed = _git(folder=folder, arguments=push, login=login)
        if pushed.returncode != 0:
            error = f"git push failed: {_failure_text(pushed)}"
            return SyncResult(commit=commit, pushed=False, ahead=ahead, error=error)

    # Return output
    result = SyncResult(commit=commit, pushed=True, ahead=ahead, error=None)
    return result


# Make sure a second checkout of a project exists
def ensure_clone(folder: Path, source: Path, login: GitLogin | None = None) -> str | None:
    """
    Clone the project's origin into folder if it is not there yet (the manager's checkout).

    --- Arguments ---
    folder
        Where the checkout should be.
    source
        The project's own folder, whose origin is cloned.
    login
        The platform's sign-in for the forge; None uses the machine's own.
    --- Returns ---
        Error text, or None if the checkout exists or was made.
    """

    # Nothing to do if it exists
    if _has_origin(folder=folder):
        return None
    if not _has_origin(folder=source):
        return f"{source} has no origin remote to clone"

    # Clone
    url = _git(folder=source, arguments=["remote", "get-url", "origin"]).stdout.strip()
    folder.parent.mkdir(parents=True, exist_ok=True)
    cloned = _git(folder=folder.parent, arguments=["clone", "-q", url, folder.name], login=login)
    if cloned.returncode != 0:
        return f"git clone failed: {cloned.stderr.strip()}"

    # Done
    return None


# Remove the empty lock files a run left in a checkout
def clear_stale_locks(folder: Path) -> List[str]:
    """
    Remove each empty *.lock file in the .git of a checkout and of its cross-repo copies (.repos/<owner>/<name>),
    when no process is working in that checkout. A git process holds its lock with content in it, so an empty one is
    left behind by a run that ended before git wrote it (the sandbox can leave one for a protected path). A lock with
    content, or one a process may hold, is left alone.

    --- Arguments ---
    folder
        The worker's checkout.
    --- Returns ---
        One line per lock removed, with its path and how long since it was last changed, for logs.
    """

    # Look at each .git in the checkout
    lines = []
    git_dirs = [folder / ".git", *sorted((folder / ".repos").glob("*/*/.git"))]
    for git_dir in git_dirs:
        if not git_dir.is_dir():
            continue
        for lock in sorted(git_dir.glob("*.lock")):
            if not lock.is_file() or lock.stat().st_size > 0:
                continue
            if _checkout_in_use(folder=git_dir.parent):
                continue
            age_hours = (time.time() - lock.stat().st_mtime) / 3600
            lock.unlink()
            lines.append(f"removed empty lock {lock} (last changed {age_hours:.1f} h ago)")

    # Return output
    return lines


# Check whether a process is working in a checkout
def _checkout_in_use(folder: Path) -> bool:
    """
    Return True if a process has the folder as its working directory, or names it on its command line. Without /proc
    (not Linux) it cannot tell, so it answers True and nothing is removed.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return True
    target = str(folder.resolve())
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cwd = os.readlink(entry / "cwd")
            cmdline = (entry / "cmdline").read_bytes().decode(errors="replace").replace("\0", " ")
        except OSError:
            continue
        if cwd == target or cwd.startswith(target + os.sep) or target in cmdline:
            return True
    return False


# Read the commit a checkout is on
def get_head(folder: Path) -> str:
    """Return the full hash of the checkout's HEAD, or "" if the folder is not a repo with a commit."""
    if not folder.is_dir():
        return ""
    found = _git(folder=folder, arguments=["rev-parse", "HEAD"])
    return found.stdout.strip() if found.returncode == 0 else ""


# List the commits made since a commit
def list_commits_since(folder: Path, ref: str) -> List[str]:
    """
    Return the subject line of each commit on HEAD that is not on ref, oldest first. Empty if ref is "" or unknown, so
    nothing is claimed for a checkout that cannot say.
    """
    if ref == "" or not folder.is_dir():
        return []
    found = _git(folder=folder, arguments=["log", "--reverse", "--format=%s", f"{ref}..HEAD"])
    if found.returncode != 0:
        return []
    return [line for line in found.stdout.splitlines() if line.strip() != ""]


# List the files a checkout changed relative to a remote branch
def list_changed_files(folder: Path, base: str) -> List[str]:
    """Return paths changed since origin/base, committed or not, without duplicates."""
    committed = _git(folder=folder, arguments=["diff", "--name-only", f"origin/{base}...HEAD"])
    uncommitted = _git(folder=folder, arguments=["status", "--porcelain", "--untracked-files=all"])
    paths = committed.stdout.split()
    paths += [line[3:].strip() for line in uncommitted.stdout.splitlines() if len(line) > 3]
    return list(dict.fromkeys(paths))


# Move the current work to a new branch
def start_branch(folder: Path, branch: str) -> None:
    """Create a branch at the current commit and switch to it, keeping uncommitted changes."""
    _git(folder=folder, arguments=["checkout", "-q", "-B", branch])


# Check whether a file exists on a remote branch
def has_remote_file(folder: Path, base: str, path: str) -> bool:
    """Return True if the path exists on origin/base, as last fetched."""
    found = _git(folder=folder, arguments=["cat-file", "-e", f"origin/{base}:{path}"])
    return found.returncode == 0



# Clone a GitHub repo into a folder
def clone_repo(repo: str, folder: Path, login: GitLogin | None, *, url: str | None = None) -> str | None:
    """Clone "owner/name" from GitHub (or url, if given) into folder, as the token's account,
    unless it is already there. Return error text, or None."""
    if _has_origin(folder=folder):
        return None
    folder.parent.mkdir(parents=True, exist_ok=True)
    host = login.host if login is not None else HOST_GITHUB
    cloned = _git(
        folder=folder.parent,
        login=login,
        arguments=["clone", "-q", url or f"https://{host}/{repo}.git", folder.name],
    )
    return None if cloned.returncode == 0 else f"git clone failed: {cloned.stderr.strip()}"


# Turn a ref someone names into what to fetch and check out
def resolve_ref(ref: str) -> tuple[str | None, str]:
    """Return the refspec to fetch (or None) and what to check out for a branch name, a commit,
    or pr/<number> (a pull request's head, refs/pull/<number>/head on GitHub)."""
    if ref.startswith("pr/") and ref[3:].isdigit():
        return f"+refs/pull/{ref[3:]}/head:refs/remotes/origin/pr/{ref[3:]}", f"origin/pr/{ref[3:]}"
    if re.fullmatch(r"[0-9a-f]{7,40}", ref):
        return None, ref
    return None, f"origin/{ref}"


# Check out any ref in a scratch checkout, discarding what was there
def checkout_ref(folder: Path, ref: str, login: GitLogin | None = None) -> str | None:
    """Fetch, then check out the ref detached (resolve_ref), with nothing left from before.
    Only for scratch checkouts nobody works in. Return error text, or None."""
    fetch_spec, target = resolve_ref(ref=ref)
    fetch = ["fetch", "-q", "--prune", "origin"] + ([fetch_spec] if fetch_spec else [])
    fetched = _git(folder=folder, arguments=fetch, login=login)
    if fetched.returncode != 0:
        return f"git fetch failed: {fetched.stderr.strip()}"
    for arguments in (["checkout", "-q", "-f", "--detach", target], ["clean", "-q", "-fd"]):
        finished = _git(folder=folder, arguments=arguments)
        if finished.returncode != 0:
            return f"git {arguments[0]} {target} failed: {finished.stderr.strip()}"
    return None


# Keep a path out of a repo without committing anything
def ensure_local_exclude(folder: Path, path: str) -> None:
    """Add a path (such as "/.cache/") to the repo's .git/info/exclude, once. Git then ignores
    it for status, add -A and clean -fd, in this checkout only."""
    found = _git(folder=folder, arguments=["rev-parse", "--git-path", "info/exclude"])
    if found.returncode != 0:
        return
    exclude = Path(found.stdout.strip())
    exclude = exclude if exclude.is_absolute() else folder / exclude
    lines = exclude.read_text().splitlines() if exclude.exists() else []
    if path in lines:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("\n".join([*lines, path]) + "\n")


# Check whether a branch changes anything compared with its base
def has_diff(folder: Path, base: str) -> bool:
    """Return True if HEAD's content differs from where it left origin/base: False for a branch
    whose commits cancel out (a progress note added, then deleted)."""
    compared = _git(folder=folder, arguments=["diff", "--quiet", f"origin/{base}...HEAD"])
    return compared.returncode == 1


# One of a card's other repos, checked out for its run
@dataclass(frozen=True)
class OtherRepo:
    """
    A repo a card changes besides its own, checked out inside the worker's folder.

    --- Attributes ---
    repo
        owner/name.
    folder
        The checkout, under the worker's folder's .repos/.
    branch
        The card's branch there (board.get_cross_branch).
    base
        That repo's default branch, which the branch is made from and its PR goes into.
    conflict
        True if merging the default branch in conflicted; the agent must merge it first.
    """

    repo     : str
    folder   : Path
    branch   : str
    base     : str
    conflict : bool = False


# Commit everything in a folder and push it to a branch
def commit_and_push(
        folder: Path,
        message: str,
        author: Identity,
        login: GitLogin | None,
        branch: str,
    ) -> str | None:
    """
    Commit every change in the folder as the author and push it to the branch on the forge (an
    empty repo's first commit makes the branch). Without a login, git uses the machine's own. Return error text,
    or None.
    """
    _git(folder=folder, arguments=["add", "-A"])
    if _git(folder=folder, arguments=["diff", "--cached", "--quiet"]).returncode != 0:
        if not _has_ref(folder=folder, ref="HEAD"):
            _git(folder=folder, arguments=["symbolic-ref", "HEAD", f"refs/heads/{branch}"])
        committed = _git(
            folder=folder,
            arguments=[*_identity(author=author), "commit", "-q",
                       "-m", message],
        )
        if committed.returncode != 0:
            return f"git commit failed: {committed.stderr.strip()}"
    pushed = _git(folder=folder, login=login, arguments=["push", "-q", "origin", f"HEAD:refs/heads/{branch}"])
    return None if pushed.returncode == 0 else f"git push failed: {pushed.stderr.strip()}"


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Uses temporary local repos, with a bare repo as the remote."""

    # Local imports used only by the test
    import tempfile

    # Git calls here use the test's own identity, not one the environment sets (the worker
    # sandbox sets GIT_AUTHOR_* and GIT_COMMITTER_*, which would override it)
    environment_saved = {name: os.environ.pop(name) for name in IDENTITY_VARIABLES
                         if name in os.environ}
    try:
        author = Identity(name="test-bot", email="bot@example.com")
        identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
        with tempfile.TemporaryDirectory() as root_text:
            root = Path(root_text)

            # A folder that is not a repo is left alone
            plain = root / "plain"
            plain.mkdir()
            assert prepare_branch(folder=plain, branch="card/1-x", author=author).base is None
            result_plain = sync_branch(folder=plain, branch="card/1-x", base="main", message="x", author=author)
            assert result_plain == SyncResult(commit=None, pushed=False, ahead=0, error=None)

            # A remote with a first commit on main, and a clone where runs happen
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "main", "remote.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "seed"])
            seed = root / "seed"
            (seed / "calendar.md").write_text("Day 1\n")
            (seed / ".gitignore").write_text(".cache/\n")
            _git(folder=seed, arguments=["add", "-A"])
            _git(folder=seed, arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=seed, arguments=["push", "-q", "origin", "HEAD:main"])
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "work"])
            work = root / "work"
            assert get_github_repo(folder=work) is None
            assert get_default_branch(folder=work) == "main"

            # A new card's branch starts from main; its work is committed as the bot and pushed
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared == PrepareResult(base="main", error=None, conflict=False)
            (work / "calendar.md").write_text("Day 1\nDay 2\n")
            (work / ".cache").mkdir()
            (work / ".cache" / "outcome.json").write_text("{}")
            result = sync_branch(folder=work, branch="card/1-day-2", base="main", message="Day 2", author=author)
            assert result.commit is not None and result.pushed and result.ahead == 1
            tracked = _git(folder=work, arguments=["ls-files"]).stdout.split()
            assert tracked == [".gitignore", "calendar.md"]
            author_line = _git(folder=work, arguments=["log", "-1", "--format=%an <%ae>"])
            assert author_line.stdout.strip() == "test-bot <bot@example.com>"

            # Before a reset, uncommitted changes are pushed to the branch, never thrown away;
            # ignored files stay
            remote = root / "remote.git"
            (work / "calendar.md").write_text("Day 1\nDay 2\nDay 3 draft\n")
            (work / "notes.md").write_text("Half done\n")
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and not prepared.conflict and not prepared.rescued
            assert prepared.saved is not None and "uncommitted changes" in prepared.saved
            assert _git(folder=remote, arguments=["show", "card/1-day-2:notes.md"]).returncode == 0
            assert (work / "calendar.md").read_text() == "Day 1\nDay 2\nDay 3 draft\n"
            assert (work / ".cache" / "outcome.json").exists()
            assert _git(folder=work, arguments=["status", "--porcelain"]).stdout.strip() == ""

            # Commits that never reached GitHub are pushed, not reset
            (work / "calendar.md").write_text("Day 1\nDay 2\nDay 3\n")
            _git(folder=work, arguments=[*identity, "commit", "-q", "-am", "Day 3 by the agent"])
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and prepared.saved is not None
            assert "1 unpushed commit to card/1-day-2" in prepared.saved
            assert "Day 3 by the agent" in _git(
                folder=remote,
                arguments=[
                    "log", "--oneline", "card/1-day-2"],
            ).stdout

            # A folder that matches GitHub has nothing to save
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared == PrepareResult(base="main", error=None, conflict=False)

            # Work on another card's branch is pushed to that branch before switching
            _git(folder=work, arguments=["checkout", "-q", "-b", "card/5-other", "origin/main"])
            (work / "other.md").write_text("Other\n")
            _git(folder=work, arguments=["add", "other.md"])
            _git(folder=work, arguments=[*identity, "commit", "-q", "-m", "Other card"])
            (work / "other-notes.md").write_text("More\n")
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and not prepared.rescued
            assert prepared.saved is not None and "to card/5-other" in prepared.saved
            other_files = _git(
                folder=remote,
                arguments=["ls-tree", "--name-only",
                           "card/5-other"],
            ).stdout.split()
            assert "other.md" in other_files and "other-notes.md" in other_files
            current = _git(folder=work, arguments=["branch", "--show-current"]).stdout.strip()
            assert current == "card/1-day-2" and not (work / "other.md").exists()

            # Work found on the default branch goes to a rescue branch, never to main
            main_before = _git(folder=remote, arguments=["rev-parse", "main"]).stdout
            _git(folder=work, arguments=["checkout", "-q", "main"])
            (work / "stray.md").write_text("Stray\n")
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and prepared.rescued
            assert prepared.saved is not None and "to rescue/main-" in prepared.saved
            assert _git(folder=remote, arguments=["rev-parse", "main"]).stdout == main_before
            rescues = _git(folder=remote, arguments=["branch", "--list", "rescue/*"]).stdout
            assert "rescue/main-" in rescues and not (work / "stray.md").exists()

            # If the work can't be pushed, nothing is reset and the error says so
            _git(
                folder=work,
                arguments=["remote", "set-url", "--push", "origin",
                           str(root / "missing.git")],
            )
            (work / "calendar.md").write_text("Day 1\nDay 2\nDay 3\nDay 4\n")
            _git(folder=work, arguments=[*identity, "commit", "-q", "-am", "Unpushable"])
            head_before = _git(folder=work, arguments=["rev-parse", "HEAD"]).stdout
            (work / "draft.md").write_text("Draft\n")
            prepared = prepare_branch(folder=work, branch="card/2-elsewhere", author=author)
            assert prepared.error is not None and "nothing was reset" in prepared.error
            current = _git(folder=work, arguments=["branch", "--show-current"]).stdout.strip()
            assert current == "card/1-day-2" and (work / "draft.md").exists()
            assert "Unpushable" in _git(folder=work, arguments=["log", "--oneline"]).stdout
            assert head_before in _git(folder=work, arguments=["log", "--format=%H"]).stdout
            _git(folder=work, arguments=["remote", "set-url", "--push", "origin", str(remote)])
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and prepared.saved is not None
            assert _git(folder=remote, arguments=["show", "card/1-day-2:draft.md"]).returncode == 0

            # When main moves on, it is merged into the branch
            (seed / "README.md").write_text("Facts\n")
            _git(folder=seed, arguments=["add", "-A"])
            _git(folder=seed, arguments=[*identity, "commit", "-q", "-m", "readme"])
            _git(folder=seed, arguments=["push", "-q", "origin", "HEAD:main"])
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and not prepared.conflict
            assert (work / "README.md").exists()

            # The agent's own commits are pushed even when nothing is left over
            (work / "calendar.md").write_text("Day 1\nDay 2!\n")
            _git(folder=work, arguments=[*identity, "commit", "-q", "-am", "Day 2 by the agent"])
            result = sync_branch(folder=work, branch="card/1-day-2", base="main", message="unused", author=author)
            assert result.commit is None and result.pushed
            remote_log = _git(folder=root / "remote.git", arguments=["log", "--oneline", "card/1-day-2"]).stdout
            assert "Day 2 by the agent" in remote_log

            # A conflicting change on main is left for the agent to resolve
            (seed / "calendar.md").write_text("Day 1\nSomething else\n")
            _git(folder=seed, arguments=[*identity, "commit", "-q", "-am", "clash"])
            _git(folder=seed, arguments=["push", "-q", "origin", "HEAD:main"])
            prepared = prepare_branch(folder=work, branch="card/1-day-2", author=author)
            assert prepared.error is None and prepared.conflict
            assert _git(folder=work, arguments=["status", "--porcelain"]).stdout.strip() == ""

            # A card can start from another branch; a missing one is an error
            _git(folder=seed, arguments=["push", "-q", "origin", "HEAD:develop"])
            prepared = prepare_branch(folder=work, branch="card/3-feature", author=author, base="develop")
            assert prepared == PrepareResult(base="develop", error=None, conflict=False)
            missing = prepare_branch(folder=work, branch="card/4-x", author=author, base="nope")
            assert missing.error is not None and "nope" in missing.error

            # A second checkout is cloned from the project's origin; changes are listed
            second = root / "managers" / "second"
            assert ensure_clone(folder=second, source=work) is None and _has_origin(folder=second)
            prepare_branch(folder=second, branch="main", author=author)
            (second / "roadmap.md").write_text("Plan\n")
            assert list_changed_files(folder=second, base="main") == ["roadmap.md"]
            assert has_remote_file(folder=second, base="main", path="calendar.md")
            assert not has_remote_file(folder=second, base="main", path="roadmap.md")
            result = sync_branch(folder=second, branch="main", base="main", message="Roadmap", author=author)
            assert result.pushed and _git(
                folder=root / "remote.git",
                arguments=["show", "main:roadmap.md"],
            ).returncode == 0

            # A branch with no work beyond main is not pushed
            prepare_branch(folder=work, branch="card/2-empty", author=author)
            result = sync_branch(folder=work, branch="card/2-empty", base="main", message="x", author=author)
            assert not result.pushed and result.ahead == 0

            # A branch whose commits cancel out has no diff; a real change has one
            assert not has_diff(folder=work, base="main")
            (work / "project" / "progress").mkdir(parents=True, exist_ok=True)
            note = work / "project" / "progress" / "2-empty.md"
            note.write_text("Working\n")
            sync_branch(folder=work, branch="card/2-empty", base="main", message="Note", author=author)
            note.unlink()
            result = sync_branch(folder=work, branch="card/2-empty", base="main", message="Done", author=author)
            assert result.ahead == 2 and not has_diff(folder=work, base="main")
            (work / "calendar.md").write_text("Day 1\nDay 2\n")
            sync_branch(folder=work, branch="card/2-empty", base="main", message="Day 2", author=author)
            assert has_diff(folder=work, base="main")

            # Other repos' clones live in .repos/, kept out of the project's repo, and are
            # prepared and synced on their own prefixed branch
            ensure_local_exclude(folder=work, path="/.repos/")
            ensure_local_exclude(folder=work, path="/.repos/")
            exclude_text = (work / ".git" / "info" / "exclude").read_text()
            assert exclude_text.count("/.repos/") == 1
            _git(folder=root, arguments=["init", "-q", "--bare", "-b", "master", "site.git"])
            _git(folder=root, arguments=["clone", "-q", str(root / "site.git"), "site-seed"])
            (root / "site-seed" / "index.html").write_text("<h1>Site</h1>\n")
            _git(folder=root / "site-seed", arguments=["add", "-A"])
            _git(folder=root / "site-seed", arguments=[*identity, "commit", "-q", "-m", "init"])
            _git(folder=root / "site-seed", arguments=["push", "-q", "origin", "HEAD:master"])
            site = work / OTHER_REPOS_DIR / "grace" / "site"
            assert clone_repo(repo="grace/site", folder=site, login=None, url=str(root / "site.git")) is None
            assert clone_repo(repo="grace/site", folder=site, login=None, url="unused") is None
            cross = "facts/card/2-empty"
            prepared = prepare_branch(folder=site, branch=cross, author=author)
            assert prepared == PrepareResult(base="master", error=None, conflict=False)
            (site / "chess.html").write_text("<p>Chess</p>\n")
            result = sync_branch(folder=site, branch=cross, base="master", message="Chess", author=author)
            assert result.pushed and has_diff(folder=site, base="master")
            assert _git(folder=root / "site.git", arguments=["show", f"{cross}:chess.html"]).returncode == 0
            status = _git(folder=work, arguments=["status", "--porcelain"]).stdout
            assert ".repos" not in status
            result = sync_branch(folder=work, branch="card/2-empty", base="main", message="x", author=author)
            assert result.commit is None
            prepare_branch(folder=work, branch="card/2-empty", author=author)
            assert (site / "chess.html").exists()

            # Any ref is checked out in a scratch checkout: a branch, a commit, a PR's head
            scratch = root / "scratch"
            assert ensure_clone(folder=scratch, source=work) is None
            assert checkout_ref(folder=scratch, ref="main") is None
            head = _git(folder=scratch, arguments=["rev-parse", "HEAD"]).stdout.strip()
            assert checkout_ref(folder=scratch, ref=head[:12]) is None
            assert checkout_ref(folder=scratch, ref="no-such-branch") is not None
            assert resolve_ref(ref="pr/12") == (
                "+refs/pull/12/head:refs/remotes/origin/pr/12", "origin/pr/12")

            # A local exclude keeps a folder out of status and the reset, and is added once
            (work / ".cache" / "checks" / "home").mkdir(parents=True, exist_ok=True)
            (work / ".cache" / "checks" / "home" / "npm.txt").write_text("cache\n")
            ensure_local_exclude(folder=work, path="/.cache/")
            ensure_local_exclude(folder=work, path="/.cache/")
            exclude_text = (work / ".git" / "info" / "exclude").read_text()
            assert exclude_text.count("/.cache/") == 1
            prepare_branch(folder=work, branch="card/3-cache", author=author)
            assert (work / ".cache" / "checks" / "home" / "npm.txt").exists()

            # A card's branch is checked out with no upstream, so an empty read-only .git/config.lock (what a
            # sandboxed run can leave behind) does not stop the start
            _git(folder=seed, arguments=["push", "-q", "origin", "HEAD:refs/heads/card/4-locked"])
            locked = root / "locked"
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "locked"])
            (locked / ".git" / "config.lock").write_text("")
            (locked / ".git" / "config.lock").chmod(0o444)
            prepared = prepare_branch(folder=locked, branch="card/4-locked", author=author)
            assert prepared.error is None and prepared.base == "main"
            upstream = _git(folder=locked, arguments=["rev-parse", "--abbrev-ref", "card/4-locked@{u}"])
            assert upstream.returncode != 0

            # Empty locks a run left are removed, and each removal is logged; a lock with content is kept, and so is
            # one in a checkout a process is working in (here a sleep whose folder is the checkout)
            stale = root / "stale"
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "stale"])
            (stale / ".git" / "config.lock").write_text("")
            (stale / ".git" / "config.lock").chmod(0o444)
            (stale / ".git" / "index.lock").write_text("held\n")
            cross = stale / ".repos" / "ada" / "other" / ".git"
            cross.mkdir(parents=True)
            (cross / "HEAD.lock").write_text("")
            if Path("/proc").is_dir():  # Without /proc nothing is removed, by design
                lines = clear_stale_locks(folder=stale)
                assert len(lines) == 2 and ".git/config.lock" in lines[0] and "HEAD.lock" in lines[1]
                assert not (stale / ".git" / "config.lock").exists() and (stale / ".git" / "index.lock").exists()
                assert not (cross / "HEAD.lock").exists()

            busy = root / "busy"
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "busy"])
            (busy / ".git" / "config.lock").write_text("")
            sleeper = subprocess.Popen(["sleep", "30"], cwd=busy)
            try:
                assert clear_stale_locks(folder=busy) == []
            finally:
                sleeper.kill()
                sleeper.wait()
            assert (busy / ".git" / "config.lock").exists()

            # The commits made since a checkout's HEAD are listed by subject, oldest first; an unknown ref lists none
            owned = root / "owned"
            _git(folder=root, arguments=["clone", "-q", str(root / "remote.git"), "owned"])
            before = get_head(owned)
            for name, subject in [("a.txt", "First owner commit"), ("b.txt", "Second owner commit")]:
                (owned / name).write_text(name + "\n")
                _git(folder=owned, arguments=["add", "-A"])
                _git(folder=owned, arguments=[*identity, "commit", "-q", "-m", subject])
            assert list_commits_since(owned, before) == ["First owner commit", "Second owner commit"]
            assert list_commits_since(owned, "") == [] and list_commits_since(owned, "0" * 40) == []
            assert get_head(owned) != before and get_head(root) == ""

    finally:
        os.environ.update(environment_saved)

    # GitHub remotes are recognized in https and ssh form
    assert parse_github_repo(url="https://github.com/grace/Facts.git") == "grace/Facts"
    assert parse_github_repo(url="git@github.com:grace/Facts.git") == "grace/Facts"
    assert parse_github_repo(url="/tmp/remote.git") is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
