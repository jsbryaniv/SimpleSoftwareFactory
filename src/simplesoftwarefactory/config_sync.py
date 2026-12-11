# Documentation
"""
Config Sync

Keeps the config folder (settings.CONFIG_DIR) in step with its git repo, when it is in one.
Git is optional: a plain folder is read and written as it is, and nothing here does anything.

- save_config commits the config files the platform changed itself (a new project's entry,
  from scripts/new_project.py) as the bot and pushes them, so the owner's copy and its history
  see every change. Only the config folder's files are committed, never anything else in the
  repo, and never a .env: if one would be committed, nothing is.
- pull_config brings the folder up to date each cycle (on the timer, scripts/dispatch.py) when
  it is a git repo of its own, such as a private config repo cloned into config/. When the
  config folder is inside the platform's own checkout, the code's update (self_update.py)
  already brings it along.

Failures are returned as error text, never raised, so a cycle carries on.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from simplesoftwarefactory.git_sync import GitLogin
    from typing import List
    from simplesoftwarefactory.datatypes.pulls import Identity

# Regular imports
import os
import subprocess
from pathlib import Path

# Local imports
from simplesoftwarefactory.folders import CLONE_ROOT, CONFIG_DIR
from simplesoftwarefactory.git_sync import get_credential_arguments, TOKEN_VARIABLE


# ------------------------------------
# --- Constants
# ------------------------------------

# Seconds to wait for any git command
GIT_TIMEOUT_SECONDS = 120


# ------------------------------------
# --- Helpers
# ------------------------------------

# Run git in a folder, with the token if given
def _git(folder: Path, arguments: List[str], *, login: GitLogin | None = None,
         ) -> subprocess.CompletedProcess[str]:
    """Run one git command in the folder and return the finished process."""
    environment = {**os.environ, TOKEN_VARIABLE: login.token} if login is not None else None
    prefix = get_credential_arguments(host=login.host) if login is not None else []
    return subprocess.run(["git", *prefix, *arguments], cwd=folder, capture_output=True,
                          text=True, timeout=GIT_TIMEOUT_SECONDS, env=environment)


# ------------------------------------
# --- Functions
# ------------------------------------

# Find the git repo the config folder is in
def find_config_repo(config_dir: Path = CONFIG_DIR) -> Path | None:
    """Return the top folder of the git repo holding the config folder, or None if it is not
    in one."""
    if not config_dir.is_dir():
        return None
    found = _git(folder=config_dir, arguments=["rev-parse", "--show-toplevel"])
    if found.returncode != 0:
        return None
    return Path(found.stdout.strip()).resolve()


# Commit and push the platform's own config edits
def save_config(message: str, author: Identity, login: GitLogin | None,
                config_dir: Path = CONFIG_DIR) -> str | None:
    """
    Commit the config folder's changed files as the author and push them to the branch the repo
    is on. Does nothing if the folder is not in a git repo, and only commits if it has no
    remote. Return error text, or None.
    """

    # Not in git: nothing to do
    repo = find_config_repo(config_dir=config_dir)
    if repo is None:
        return None
    relative = str(config_dir.resolve().relative_to(repo)) or "."

    # Stage the config folder only, refusing to commit a secrets file
    _git(folder=repo, arguments=["add", "-A", "--", relative])
    staged = _git(folder=repo, arguments=["diff", "--cached", "--name-only", "--", relative])
    names = staged.stdout.split()
    if any(Path(name).name == ".env" for name in names):
        _git(folder=repo, arguments=["reset", "-q", "--", relative])
        return f"Refused to commit a .env in {config_dir}: add .env to that repo's .gitignore."
    if len(names) == 0:
        return None

    # Commit those paths only, and push
    committed = _git(folder=repo, arguments=[
        "-c", f"user.name={author.name}", "-c", f"user.email={author.email}",
        "commit", "-q", "-m", message, "--", relative])
    if committed.returncode != 0:
        return f"git commit failed: {committed.stderr.strip()}"
    if _git(folder=repo, arguments=["remote", "get-url", "origin"]).returncode != 0:
        return None
    branch = _git(folder=repo, arguments=["branch", "--show-current"]).stdout.strip() or "main"
    pushed = _git(folder=repo, login=login,
                  arguments=["push", "-q", "origin", f"HEAD:refs/heads/{branch}"])
    return None if pushed.returncode == 0 else f"git push failed: {pushed.stderr.strip()}"


# Bring a config repo of its own up to date
def pull_config(config_dir: Path = CONFIG_DIR, code_root: Path | None = CLONE_ROOT) -> str | None:
    """
    Fast-forward the config folder's repo from its origin, if it is a repo of its own with an
    origin (not the code's checkout, when the code runs from one). Return error text, or None.
    """
    repo = find_config_repo(config_dir=config_dir)
    if repo is None or (code_root is not None and repo == code_root.resolve()):
        return None
    if _git(folder=repo, arguments=["remote", "get-url", "origin"]).returncode != 0:
        return None
    pulled = _git(folder=repo, arguments=["pull", "-q", "--ff-only"])
    return None if pulled.returncode == 0 else f"git pull failed: {pulled.stderr.strip()}"


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test, on throwaway repos."""

    # Local imports used only by the test
    import tempfile
    from simplesoftwarefactory.datatypes.pulls import Identity

    author = Identity(name="bot", email="bot@example.com")
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text).resolve()

        # A plain folder: nothing happens
        plain = root / "plain"
        plain.mkdir()
        (plain / "projects.toml").write_text("")
        assert find_config_repo(config_dir=plain) is None
        assert save_config(message="m", author=author, login=None, config_dir=plain) is None
        assert pull_config(config_dir=plain, code_root=root) is None

        # A config folder inside a repo: only its own files are committed
        repo = root / "repo"
        config = repo / "config"
        config.mkdir(parents=True)
        _git(folder=repo, arguments=["init", "-q", "-b", "main"])
        (repo / "other.txt").write_text("not config\n")
        (config / "projects.toml").write_text("[[projects]]\n")
        assert find_config_repo(config_dir=config) == repo
        assert save_config(message="Add a project", author=author, login=None,
                           config_dir=config) is None
        log = _git(folder=repo, arguments=["log", "--name-only", "--format=%s"]).stdout
        assert "Add a project" in log and "config/projects.toml" in log
        assert "other.txt" not in log

        # A .env is never committed
        (config / ".env").write_text("GITHUB_TOKEN=secret\n")
        error = save_config(message="m", author=author, login=None, config_dir=config)
        assert error is not None and ".env" in error
        assert _git(folder=repo, arguments=["diff", "--cached", "--name-only"]).stdout == ""

        # The code's own checkout is never pulled here (self_update.py does that)
        assert pull_config(config_dir=config, code_root=repo) is None

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
