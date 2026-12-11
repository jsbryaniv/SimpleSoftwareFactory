# Documentation
"""
Dispatch Locks and Slots

What keeps runs from colliding. Each worker holds its own lock while it works, so a project never has two runs of one
worker at once. The review passes share one lock, so the cycle's pass and a requested sync never overlap. And a fixed
number of run slots caps how many workers run at once across every project; a worker without a slot exits and keeps
its place in line for the next cycle.

Every lock is a file in LOCK_DIR, held until it is closed or its process exits.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import IO, Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from pathlib import Path

# Regular imports
from datetime import timedelta

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.utils.locks import count_free_slots, try_lock, try_lock_slot
from simplesoftwarefactory.posts import get_channel_name


# ------------------------------------
# --- Constants
# ------------------------------------

# Where lock files live, and the run slots' lock files among them
LOCK_DIR    = STATE_HOME / "simplesoftwarefactory" / "locks"
SLOT_PREFIX = "run-slot-"

# Where each worker's copy of its project's repo lives: workers/<project>/<worker>
WORKERS_DIR = STATE_HOME / "simplesoftwarefactory" / "workers"

# A worker that has not checked in line for this long lost its place (its process ended badly)
WAITING_STALE = timedelta(minutes=40)

# Routine work that has waited this long for a run slot goes ahead like a card due then, so due-soon cards never
# starve it
ROUTINE_MAX_WAIT = timedelta(hours=12)


# ------------------------------------
# --- Functions
# ------------------------------------

# Turn a name into a file name
def get_lock_name(name: str) -> str:
    """Return a name lowercased, with every run of punctuation and spaces as one dash."""
    letters = "".join(character if character.isalnum() else " " for character in name.lower())
    lock_name = "-".join(letters.split())
    return lock_name


# Try to take a worker's lock without waiting
def try_lock_worker(project_name: str, member_name: str, *, lock_dir: Path = LOCK_DIR) -> IO[str] | None:
    """
    Take the lock of one project's worker if it is free.

    --- Arguments ---
    project_name
        The project.
    member_name
        The worker.
    lock_dir
        Where the lock files live.
    --- Returns ---
        The open lock file to keep while working, or None if a run of this worker is already going.
    """

    # Take the lock without waiting
    name = get_lock_name(name=f"{project_name} worker {member_name}")
    lock_file = try_lock(path=lock_dir / f"{name}.lock")

    # Return output
    return lock_file


# Try to take a manager's lock without waiting
def try_lock_manager(project_name: str, *, lock_dir: Path = LOCK_DIR) -> IO[str] | None:
    """
    Take the lock of one project's manager if it is free.

    --- Arguments ---
    project_name
        The project.
    lock_dir
        Where the lock files live.
    --- Returns ---
        The open lock file to keep while the manager runs, or None if it is already running.
    """

    # Take the lock without waiting
    name = get_lock_name(name=f"{project_name} manager")
    lock_file = try_lock(path=lock_dir / f"{name}.lock")

    # Return output
    return lock_file


# Try to take a top-level agent's lock without waiting
def try_lock_top_agent(agent_name: str, *, lock_dir: Path = LOCK_DIR) -> IO[str] | None:
    """
    Take the lock of the overseer or the secretary if it is free.

    --- Arguments ---
    agent_name
        The agent's name.
    lock_dir
        Where the lock files live.
    --- Returns ---
        The open lock file to keep while the agent runs, or None if it is already running.
    """

    # Take the lock without waiting
    name = get_lock_name(name=f"platform {agent_name}")
    lock_file = try_lock(path=lock_dir / f"{name}.lock")

    # Return output
    return lock_file


# Take the lock that the review passes share, without waiting
def try_lock_reviews(*, lock_dir: Path = LOCK_DIR) -> IO[str] | None:
    """
    Take the reviews lock if it is free, so the cycle's review pass and a requested sync never run at once.

    --- Arguments ---
    lock_dir
        Where the lock files live.
    --- Returns ---
        The open lock file to keep while reviewing, or None if another pass has it.
    """

    # Take the lock without waiting
    lock_file = try_lock(path=lock_dir / "reviews.lock")

    # Return output
    return lock_file


# Count the run slots no worker holds right now
def count_free_run_slots(n_slots: int, *, lock_dir: Path = LOCK_DIR) -> int:
    """Return how many of the run slots are free."""
    n_free = count_free_slots(folder=lock_dir, prefix=SLOT_PREFIX, n_slots=n_slots)
    return n_free


# Take a free run slot
def try_take_run_slot(n_slots: int, *, lock_dir: Path = LOCK_DIR) -> IO[str] | None:
    """Return the open lock file of a free run slot, held until closed, or None if all are taken."""
    slot_file = try_lock_slot(folder=lock_dir, prefix=SLOT_PREFIX, n_slots=n_slots)
    return slot_file


# Locate a worker's copy of its project's repo
def get_worker_folder(project_name: str, member_name: str, *, workers_dir: Path = WORKERS_DIR) -> Path:
    """Return the folder of a worker's own checkout of its project."""
    folder = workers_dir / get_channel_name(project_name=project_name) / get_channel_name(project_name=member_name)
    return folder


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path

    # Names become plain file names
    assert get_lock_name(name="Animal Facts worker Code Monkey!") == "animal-facts-worker-code-monkey"

    # Take and release locks in a scratch folder
    with tempfile.TemporaryDirectory() as folder_text:
        lock_dir = Path(folder_text)

        # A worker's lock is held by one run at a time; another worker's is separate
        held = try_lock_worker("Animal Facts", "Sprout", lock_dir=lock_dir)
        assert held is not None and try_lock_worker("Animal Facts", "Sprout", lock_dir=lock_dir) is None
        other = try_lock_worker("Animal Facts", "Scribe", lock_dir=lock_dir)
        assert other is not None
        held.close()
        other.close()
        again = try_lock_worker("Animal Facts", "Sprout", lock_dir=lock_dir)
        assert again is not None
        again.close()

        # The reviews lock is taken by one pass at a time
        held = try_lock_reviews(lock_dir=lock_dir)
        assert held is not None and try_lock_reviews(lock_dir=lock_dir) is None
        held.close()

        # Run slots are taken until closed, and none is left once all are held
        assert count_free_run_slots(2, lock_dir=lock_dir) == 2
        slot_one = try_take_run_slot(2, lock_dir=lock_dir)
        slot_two = try_take_run_slot(2, lock_dir=lock_dir)
        assert slot_one is not None and slot_two is not None
        assert count_free_run_slots(2, lock_dir=lock_dir) == 0 and try_take_run_slot(2, lock_dir=lock_dir) is None
        slot_one.close()
        assert count_free_run_slots(2, lock_dir=lock_dir) == 1
        slot_two.close()

    # A worker's folder is its own, per project
    folder = get_worker_folder("Animal Facts", "CodeMonkey", workers_dir=Path("/w"))
    assert folder == Path("/w/animal-facts/codemonkey")
    assert get_worker_folder("Garden Planner", "CodeMonkey", workers_dir=Path("/w")) != folder

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
