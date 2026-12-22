# Documentation
"""
File Locks

Locks that work across processes and on every operating system. A lock is a file held open: it is free again the
moment its holder closes it or its process ends, even by a crash, so a lock is never left behind.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import IO, Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple
    from pathlib import Path

# Regular imports
import os
import time


# How often a waiting lock tries again, in seconds
POLL_SECONDS = 0.2


# Lock an open file for this process alone, without waiting
def _lock_file(file: IO[str]) -> bool:
    """
    Try to lock an open file, with the locking call of the operating system it runs on.

    --- Arguments ---
    file
        The open file to lock.
    --- Returns ---
        True if this process now holds the lock, False if another process does.
    """

    # Lock the file's first byte on Windows
    if os.name == "nt":
        import msvcrt
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        except OSError:
            return False
        return True

    # Lock the whole file elsewhere
    import fcntl
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


# Take a lock if it is free
def try_lock(path: Path) -> IO[str] | None:
    """
    Take the lock at a path without waiting. The lock lasts until the returned file is closed.

    --- Arguments ---
    path
        The lock file, created along with its folder if it is not there.
    --- Returns ---
        The open lock file to keep while working, or None if another process holds the lock.
    """

    # Open the lock file
    path.parent.mkdir(parents=True, exist_ok=True)
    file = open(path, "a")

    # Take the lock, or give the file back
    if not _lock_file(file=file):
        file.close()
        return None

    # Return output
    return file


# Take a lock, waiting for it until a deadline
def wait_for_lock(path: Path, *, deadline: float | None = None, poll_seconds: float = POLL_SECONDS) -> IO[str] | None:
    """
    Take the lock at a path, waiting while another process holds it.

    --- Arguments ---
    path
        The lock file.
    deadline
        When to give up, as a `time.monotonic()` value. None waits for as long as it takes.
    poll_seconds
        How long to wait between tries.
    --- Returns ---
        The open lock file to keep while working, or None if the deadline passed first.
    """

    # Try until the lock is free or the deadline passes
    file = try_lock(path=path)
    while file is None and (deadline is None or time.monotonic() < deadline):
        time.sleep(poll_seconds)
        file = try_lock(path=path)

    # Return output
    return file


# Take the first free lock of a numbered set
def try_lock_slot(folder: Path, *, prefix: str, n_slots: int) -> IO[str] | None:
    """
    Take one of a fixed number of slots, each a lock file, without waiting. Slots cap how many
    things run at once across processes.

    --- Arguments ---
    folder
        The folder the slot files are in.
    prefix
        What the slot files' names start with; slot 0 is `<prefix>0.lock`.
    n_slots
        How many slots there are.
    --- Returns ---
        The open lock file of a free slot, held until closed, or None if every slot is taken.
    """

    # Take the first slot that is free
    file = None
    for index in range(n_slots):
        file = try_lock(path=folder / f"{prefix}{index}.lock")
        if file is not None:
            break

    # Return output
    return file


# Count the free locks of a numbered set
def count_free_slots(folder: Path, *, prefix: str, n_slots: int) -> int:
    """
    Count how many slots are free, by taking each one and letting it go.

    --- Arguments ---
    folder
        The folder the slot files are in.
    prefix
        What the slot files' names start with.
    n_slots
        How many slots there are.
    --- Returns ---
        The number of free slots at this moment.
    """

    # Try each slot in turn
    n_free = 0
    for index in range(n_slots):
        file = try_lock(path=folder / f"{prefix}{index}.lock")
        if file is not None:
            file.close()
            n_free += 1

    # Return output
    return n_free


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)

        # A held lock can't be taken again until it is closed
        held = try_lock(path=folder / "locks" / "one.lock")
        assert held is not None
        assert try_lock(path=folder / "locks" / "one.lock") is None
        held.close()
        again = try_lock(path=folder / "locks" / "one.lock")
        assert again is not None
        again.close()

        # Waiting gives up at the deadline, and succeeds once the lock is free
        held = try_lock(path=folder / "two.lock")
        assert held is not None
        assert wait_for_lock(path=folder / "two.lock", deadline=time.monotonic() + 0.05, poll_seconds=0.01) is None
        held.close()
        waited = wait_for_lock(path=folder / "two.lock", deadline=time.monotonic() + 1.0)
        assert waited is not None
        waited.close()

        # Slots: taken until closed, none left once all are held
        assert count_free_slots(folder=folder, prefix="slot-", n_slots=2) == 2
        slot_one = try_lock_slot(folder=folder, prefix="slot-", n_slots=2)
        slot_two = try_lock_slot(folder=folder, prefix="slot-", n_slots=2)
        assert slot_one is not None and slot_two is not None
        assert try_lock_slot(folder=folder, prefix="slot-", n_slots=2) is None
        assert count_free_slots(folder=folder, prefix="slot-", n_slots=2) == 0
        slot_one.close()
        assert count_free_slots(folder=folder, prefix="slot-", n_slots=2) == 1
        slot_two.close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
