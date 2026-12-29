# Documentation
"""
Owner session

Hands a worker's live Claude Code session to the owner, to work in by hand in VS Code, and back. `simplesf open`
takes the worker (its dispatcher skips it while held) and opens its checkout in VS Code, where the session can be
resumed with `claude --resume`. `simplesf hand-back` releases it: the worker's next run is shown what the owner did
(a note with the commits), and the live session is the newest one in the folder if the owner's resume gave it a new
id.

Claude Code keeps each folder's sessions as transcripts under its own projects folder, named after the folder with
every character that is not a letter or digit turned into a dash. The newest transcript there is the folder's newest
session. That layout is Claude Code's own, so it is read, never written.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import sqlite3
    from typing import Callable, List
    from simplesoftwarefactory.projects import Member
    from simplesoftwarefactory.registry import ProjectEntry

# Regular imports
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

# Local imports
from simplesoftwarefactory.agents.engines.qwen_code.core import build_interactive_command, get_home_path
from simplesoftwarefactory.git_sync import get_head, list_commits_since
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE
from simplesoftwarefactory.state.owner_sessions import add_owner_note, clear_owner_hold, get_owner_hold
from simplesoftwarefactory.state.owner_sessions import is_owner_held, set_owner_hold
from simplesoftwarefactory.state.sessions import get_live_session, save_session


# ------------------------------------
# --- Constants
# ------------------------------------

# Where Claude Code keeps its own data
CLAUDE_HOME = Path.home() / ".claude"


# ------------------------------------
# --- Sessions on disk
# ------------------------------------

# Find the folder Claude Code keeps a working folder's transcripts in
def get_claude_project_dir(folder: Path, *, claude_home: Path = CLAUDE_HOME) -> Path:
    """Return the transcript folder for a working folder: its path with every non-alphanumeric character as a dash."""
    encoded = re.sub(r"[^A-Za-z0-9]", "-", str(folder.resolve()))
    return claude_home / "projects" / encoded


# Find the newest session in a working folder
def find_newest_session(folder: Path, *, claude_home: Path = CLAUDE_HOME) -> str | None:
    """Return the ID of the folder's most recently written session, or None if it has none."""
    transcripts = get_claude_project_dir(folder=folder, claude_home=claude_home)
    if not transcripts.is_dir():
        return None
    files = [path for path in transcripts.glob("*.jsonl") if path.is_file()]
    if len(files) == 0:
        return None
    return max(files, key=lambda path: path.stat().st_mtime).stem


# The line that resumes a worker's session by hand, for its tool
def get_resume_line(agent: str, folder: Path, session_ref: str) -> str:
    """
    Return the command that resumes the session in the worker's folder. Claude Code runs on the host; Qwen Code's
    sessions live in its container, so its line is the `docker run -it` that opens the same container with the session.
    The agent is its session key, "tool:name".
    """
    tool = agent.partition(":")[0]
    if tool == AGENT_QWEN_CODE:
        return shlex.join(build_interactive_command(folder, get_home_path(folder), session_ref))
    return f"cd {folder} && claude --resume {session_ref}"


# The link that opens a worker's checkout in VS Code, for the pages
def get_vscode_link(folder: Path) -> str:
    """Return the vscode:// link for a folder. On a machine with VS Code it opens the folder."""
    return "vscode://file" + quote(str(folder.resolve()))


# Open a folder in VS Code
def open_in_editor(folder: Path) -> bool:
    """Open the folder with `code` if it is on PATH. Returns False when it is not, so the caller can say so."""
    code = shutil.which("code")
    if code is None:
        return False
    subprocess.Popen([code, str(folder)])
    return True


# ------------------------------------
# --- Open and hand back
# ------------------------------------

# Take a worker's session for the owner
def open_owner_session(
        connection: sqlite3.Connection,
        *,
        project: str,
        worker: str,
        agent: str,
        folder: Path,
        is_running: bool,
        run_code: Callable[[Path], bool] = open_in_editor,
    ) -> List[str]:
    """
    Take the worker for the owner and open its checkout in VS Code. Refuses, and changes nothing, while a run of the
    worker is going (is_running), or when the owner already has it. The dispatcher starts no run of a held worker.
    Writes to the state store.

    --- Arguments ---
    connection
        Open state database.
    project
        Project name.
    worker
        The worker's name.
    agent
        The key its session is stored under (get_session_key).
    folder
        The worker's checkout.
    is_running
        True if a run of the worker is going now (its lock is held).
    run_code
        Opens a folder in VS Code; returns False if it could not. Replaced in tests.
    --- Returns ---
        Lines for the owner: what was done, and the resume line.
    """

    # Refuse while a run is going, or when the owner has it already
    if is_running:
        return [f"{worker}: a run is in progress. Wait for it to finish, then run open again. Nothing changed."]
    hold = get_owner_hold(connection=connection, project=project, worker=worker)
    if hold is not None:
        return [f"{worker}: already with the owner since {hold.since}. Nothing changed."]

    # Take it: the head and the live session are noted, so hand-back can count the owner's commits
    live = get_live_session(connection=connection, project=project, agent=agent)
    session_ref = live.session_ref if live is not None else None
    set_owner_hold(connection=connection, project=project, worker=worker, head=get_head(folder),
                   session_ref=session_ref)

    # Open it and say how to resume
    lines = [f"{project} {worker}: the owner has the session. Checkout: {folder}"]
    if not run_code(folder):
        lines.append("`code` is not on PATH, so open that folder in VS Code yourself.")
    if session_ref is not None:
        lines.append(f"Session: {session_ref}")
        lines.append(f"Resume it with: {get_resume_line(agent, folder, session_ref)}")
    else:
        lines.append("No live session: the worker's next run starts a fresh one.")
    lines.append(f"When you are done, run: simplesf hand-back {worker} --project {project}")

    # Return output
    return lines


# Hand a worker's session back to it
def hand_back_owner_session(
        connection: sqlite3.Connection,
        *,
        project: str,
        worker: str,
        agent: str,
        folder: Path,
        claude_home: Path = CLAUDE_HOME,
    ) -> List[str]:
    """
    Release the worker's hold. Leaves a note for its next run: the owner worked in this session, and these commits
    (subject lines) on the checkout are theirs. If the newest session in the folder is not the live one (a resumed
    session can come back under a new ID), the live session becomes that one. Writes to the state store.

    --- Returns ---
        Lines for the owner: what was handed back.
    """

    # Release the hold; with none, there is nothing to hand back
    hold = clear_owner_hold(connection=connection, project=project, worker=worker)
    if hold is None:
        return [f"{worker}: the owner does not have its session. Nothing to hand back."]

    # Note what the owner did for the worker's next run
    commits = list_commits_since(folder=folder, ref=hold.head)
    if len(commits) > 0:
        listing = "\n".join(f"- {subject}" for subject in commits)
        text = f"The owner worked in this session by hand, and made these commits on your branch:\n{listing}"
    else:
        text = "The owner worked in this session by hand, and made no commits."
    add_owner_note(connection=connection, project=project, worker=worker, text=text)

    # Keep the live session on the newest one in the folder, if the resume gave it a new ID
    lines = [f"{project} {worker}: handed back. {len(commits)} commit(s) noted for its next run."]
    live = get_live_session(connection=connection, project=project, agent=agent)
    # Only Claude Code keeps its transcripts where find_newest_session looks; Qwen Code's live in its own home
    tool = agent.partition(":")[0]
    newest = find_newest_session(folder=folder, claude_home=claude_home) if tool == AGENT_CLAUDE_CODE else None
    if live is not None and newest is not None and newest != live.session_ref:
        save_session(connection=connection, project=project, agent=agent, session_ref=newest,
                     card_item_id=live.card_item_id)
        lines.append(f"Live session is now {newest} (it was {live.session_ref}).")

    # Return output
    return lines


# Find the worker a command names
def find_worker(entries: List[ProjectEntry], worker: str, project_name: str | None) -> tuple[ProjectEntry, Member]:
    """
    Return the project and the worker named. The project is needed only when more than one project has a worker of
    that name. Raises ValueError when the name matches no worker, or more than one.
    """
    matches = [(entry, member) for entry in entries
               if project_name in (None, entry.project.name)
               for member in entry.workers if member.name == worker]
    if len(matches) == 0:
        raise ValueError(f"No worker named {worker!r}" + (f" in {project_name!r}" if project_name else "") + ".")
    if len(matches) > 1:
        raise ValueError(f"More than one project has a worker named {worker!r}; name the project with --project.")
    return matches[0]


# Tell whether a worker is held, for the dispatcher and the commands
def is_held(connection: sqlite3.Connection, project: str, worker: str) -> bool:
    """Return True while the owner has the worker's session."""
    return is_owner_held(connection=connection, project=project, worker=worker)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Uses a temporary state store, git repo, and Claude Code folder; no VS Code."""

    # Import test tools
    import os
    import tempfile
    from simplesoftwarefactory.state.store import open_state

    agent = "claude_code:Ada"
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)

        # Claude Code's transcript folder is the path with every non-alphanumeric character as a dash
        assert get_claude_project_dir(Path("/home/ada/work.repo"), claude_home=root).name == "-home-ada-work-repo"

        # The resume line runs Claude Code in the folder, or Qwen Code's interactive container for that folder; the
        # link opens the folder in VS Code with spaces escaped
        claude_line = get_resume_line("claude_code:Ada", Path("/srv/Garden"), "s-9")
        assert claude_line == "cd /srv/Garden && claude --resume s-9"
        qwen_line = get_resume_line("qwen_code:Rake", Path("/srv/Garden"), "q-3")
        assert qwen_line.startswith("docker run -it") and qwen_line.endswith("--resume q-3")
        assert get_vscode_link(Path("/srv/My Garden")) == "vscode://file/srv/My%20Garden"

        # A git checkout for the worker, and a fake Claude Code home with two sessions, the second newer
        checkout = root / "checkout"
        checkout.mkdir()
        identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
        for arguments in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "Start"]):
            subprocess.run(["git", *identity, *arguments], cwd=checkout, check=True, capture_output=True)
        claude_home = root / "claude"
        transcripts = get_claude_project_dir(folder=checkout, claude_home=claude_home)
        transcripts.mkdir(parents=True)
        (transcripts / "old-session.jsonl").write_text("{}\n")
        os.utime(transcripts / "old-session.jsonl", (1_000_000_000, 1_000_000_000))
        (transcripts / "new-session.jsonl").write_text("{}\n")
        assert find_newest_session(folder=checkout, claude_home=claude_home) == "new-session"
        assert find_newest_session(folder=root / "nothing", claude_home=claude_home) is None

        connection = open_state(db_path=root / "state.db")
        from simplesoftwarefactory.state.sessions import save_session as record_session
        record_session(connection, "Garden", agent, "old-session", card_item_id="I_1")

        # While a run is going, open refuses and changes nothing
        opened: List[Path] = []
        def run_code(folder: Path) -> bool:
            opened.append(folder)
            return True
        lines = open_owner_session(connection, project="Garden", worker="Ada", agent=agent, folder=checkout,
                                   is_running=True, run_code=run_code)
        assert "Nothing changed" in lines[0] and opened == [] and not is_held(connection, "Garden", "Ada")

        # Otherwise it takes the worker, opens the folder, and says how to resume the live session
        lines = open_owner_session(connection, project="Garden", worker="Ada", agent=agent, folder=checkout,
                                   is_running=False, run_code=run_code)
        assert opened == [checkout] and is_held(connection, "Garden", "Ada")
        assert "Resume it with: cd " in "\n".join(lines) and "claude --resume old-session" in "\n".join(lines)
        again = open_owner_session(connection, project="Garden", worker="Ada", agent=agent, folder=checkout,
                                   is_running=False, run_code=run_code)
        assert "already with the owner" in again[0] and len(opened) == 1

        # The owner commits, the resume gives a new session, and hand-back notes the commits and moves the live session
        for name, subject in [("notes.md", "Add the owner's notes"), ("plan.md", "Tighten the plan")]:
            (checkout / name).write_text(name + "\n")
            subprocess.run(["git", *identity, "add", "-A"], cwd=checkout, check=True, capture_output=True)
            subprocess.run(["git", *identity, "commit", "-q", "-m", subject], cwd=checkout, check=True,
                           capture_output=True)
        lines = hand_back_owner_session(connection, project="Garden", worker="Ada", agent=agent, folder=checkout,
                                        claude_home=claude_home)
        assert "2 commit(s) noted" in lines[0] and not is_held(connection, "Garden", "Ada")
        from simplesoftwarefactory.state.sessions import get_live_session as live_now
        moved = live_now(connection, "Garden", agent)
        assert moved is not None and moved.session_ref == "new-session" and moved.card_item_id == "I_1"

        # The next run's note lists the commits in order
        from simplesoftwarefactory.state.owner_sessions import list_pending_owner_notes
        notes = list_pending_owner_notes(connection, "Garden", "Ada")
        assert len(notes) == 1 and "- Add the owner's notes\n- Tighten the plan" in notes[0][1]

        # Handing back a worker the owner does not have changes nothing
        assert "does not have" in hand_back_owner_session(connection, project="Garden", worker="Ada", agent=agent,
                                                          folder=checkout, claude_home=claude_home)[0]
        connection.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
