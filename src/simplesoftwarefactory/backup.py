# Documentation
"""
Backup

A regular copy of the platform's state, made on a timer, so that losing the machine's disk loses a day at most. Each
copy is one folder under the backup folder the config names: the state database, taken with SQLite's backup API so it
is consistent while the platform uses it, and the reviews folder. The newest copies are kept; older ones are removed.

Nothing runs without a `[backup]` table with a `folder` in config.toml. Where the copies go, and whether that is off
the machine, is the owner's choice: this file only writes to the folder it is given.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict

# Regular imports
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


# ------------------------------------
# --- Constants
# ------------------------------------

# How many copies are kept when the config names no number
DEFAULT_KEEP = 7

# The prefix of each copy's folder, so only copies this file made are ever removed
COPY_PREFIX = "simplesf-backup-"

# What a copy holds, inside its folder
COPY_STATE_NAME = "state.db"
COPY_REVIEWS_NAME = "reviews"


# ------------------------------------
# --- Settings
# ------------------------------------

# Where copies go, and how many are kept
@dataclass(frozen=True)
class BackupSettings:
    """
    The [backup] table of config.toml.

    --- Attributes ---
    folder
        Where each copy is written: one folder per copy. Usually somewhere other than this machine's disk.
    keep
        How many of the newest copies are kept; older ones are removed after each copy.
    """

    folder : Path
    keep   : int = DEFAULT_KEEP


# Read the [backup] table
def parse_backup(section: Dict[str, Any]) -> BackupSettings:
    """
    Return the backup settings a [backup] table describes, and refuse bad values. A table without a folder turns
    backups off, so it is refused here rather than silently ignored.

    --- Arguments ---
    section
        The [backup] table as read from config.toml.
    --- Returns ---
        The settings. A ValueError is raised for a missing or relative folder, or a keep that is not a positive whole
        number.
    """

    # The folder is required and must be absolute, so a copy never lands somewhere relative to the working directory
    folder = section.get("folder")
    if not isinstance(folder, str) or folder.strip() == "":
        raise ValueError("[backup] folder must be the folder copies are written to, as a string")
    path = Path(folder).expanduser()
    if not path.is_absolute():
        raise ValueError(f"[backup] folder must be an absolute path, got {folder!r}")

    # keep is a positive whole number of copies
    keep = section.get("keep", DEFAULT_KEEP)
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
        raise ValueError(f"[backup] keep must be a whole number of at least 1, got {keep!r}")

    # Return output
    return BackupSettings(folder=path, keep=keep)


# ------------------------------------
# --- Copies
# ------------------------------------

# Make one copy of the state database and the reviews, then remove the oldest copies
def make_backup(
        settings: BackupSettings,
        *,
        db_path: Path,
        reviews_dir: Path,
        now: datetime,
    ) -> Path:
    """
    Write one copy of the state database and the reviews folder into a new folder under the backup folder, then keep
    only the newest `keep` copies. The database is copied with SQLite's backup API, so the copy is consistent even
    while the platform writes to it. Writes to the backup folder only.

    --- Arguments ---
    settings
        Where copies go, and how many are kept.
    db_path
        The state database the platform uses.
    reviews_dir
        The reviews folder the platform uses. Missing is fine: nothing is copied for it.
    now
        The time the copy is made, which names its folder.
    --- Returns ---
        The folder the copy was written to.
    """

    # Make the copy's folder, and take the database copy with the backup API
    copy = settings.folder / f"{COPY_PREFIX}{now:%Y%m%d-%H%M%S}"
    copy.mkdir(parents=True, exist_ok=False)
    source = sqlite3.connect(db_path)
    target = sqlite3.connect(copy / COPY_STATE_NAME)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()

    # Copy the reviews, with their decks and images
    if reviews_dir.is_dir():
        shutil.copytree(reviews_dir, copy / COPY_REVIEWS_NAME)

    # Keep the newest copies, and remove the rest (only folders this file names)
    prune_backups(settings.folder, keep=settings.keep)

    # Return output
    return copy


# List this file's copies in a backup folder, oldest first
def list_backups(folder: Path) -> list[Path]:
    """Return the copies in the backup folder, oldest first. Folders not named as a copy are not listed."""
    if not folder.is_dir():
        return []
    copies = [path for path in folder.iterdir() if path.is_dir() and path.name.startswith(COPY_PREFIX)]
    return sorted(copies, key=lambda path: path.name)


# Remove all but the newest copies
def prune_backups(folder: Path, *, keep: int) -> list[Path]:
    """Remove the oldest copies so that only the newest `keep` remain. Returns the removed folders."""
    copies = list_backups(folder)
    removed = copies[:-keep] if keep < len(copies) else []
    for path in removed:
        shutil.rmtree(path)
    return removed


# Put a copy's state database and reviews back in place
def restore_backup(copy: Path, *, db_path: Path, reviews_dir: Path) -> None:
    """
    Restore a copy into a state folder: its database becomes the state database, and its reviews are copied in. The
    platform must be stopped first. Refuses to overwrite a database that is already there, so a live state is never
    replaced by accident. Writes to the state folder.
    """

    # The copy must hold a database, and the state must not already have one
    source = copy / COPY_STATE_NAME
    if not source.is_file():
        raise FileNotFoundError(f"{copy} holds no {COPY_STATE_NAME}; it is not a backup copy")
    if db_path.exists():
        raise FileExistsError(f"{db_path} already exists; move it aside before restoring")

    # Write the database and the reviews
    db_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, db_path)
    reviews = copy / COPY_REVIEWS_NAME
    if reviews.is_dir():
        shutil.copytree(reviews, reviews_dir, dirs_exist_ok=True)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Makes a copy of a real state database and reviews, and restores it to a clean folder."""

    # Import test tools
    import tempfile
    from datetime import UTC
    from simplesoftwarefactory.review_decks import Review, list_reviews, load_review, save_review
    from simplesoftwarefactory.state.store import open_state
    from simplesoftwarefactory.state.messages import add_message, list_pending_messages

    # A parsed table is checked: a folder is needed, it must be absolute, and keep must be a positive number
    settings = parse_backup({"folder": "/backups/factory", "keep": 3})
    assert settings == BackupSettings(folder=Path("/backups/factory"), keep=3)
    assert parse_backup({"folder": "/backups/factory"}).keep == DEFAULT_KEEP
    for bad in [{}, {"folder": "relative/dir"}, {"folder": "/b", "keep": 0}, {"folder": "/b", "keep": True}]:
        try:
            parse_backup(bad)
            raise AssertionError(f"Expected {bad!r} to be refused")
        except ValueError:
            pass

    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)

        # The live state: a message in the database, and one saved review with its deck
        live_db = root / "live" / "state.db"
        live_reviews = root / "live" / "reviews"
        connection = open_state(db_path=live_db)
        add_message(connection=connection, project="Garden", text="Plan the spring.")
        connection.close()
        save_review(Review(key="", token="", project="Garden", card_id="I_1", card_title="Spring plan"),
                    reviews_dir=live_reviews)

        # Copies are kept to the newest `keep`, each under its own name
        now = datetime(2026, 12, 29, 3, 0, 0, tzinfo=UTC)
        backups = root / "backups"
        settings = BackupSettings(folder=backups, keep=2)
        first = make_backup(settings, db_path=live_db, reviews_dir=live_reviews, now=now)
        assert first.name == "simplesf-backup-20261229-030000" and (first / COPY_STATE_NAME).is_file()
        second_day = datetime(2026, 12, 30, 3, 0, 0, tzinfo=UTC)
        make_backup(settings, db_path=live_db, reviews_dir=live_reviews, now=second_day)
        third = make_backup(settings, db_path=live_db, reviews_dir=live_reviews,
                            now=datetime(2026, 12, 31, 3, 0, 0, tzinfo=UTC))
        assert [path.name for path in list_backups(backups)] == [
            "simplesf-backup-20261230-030000", "simplesf-backup-20261231-030000"]
        assert not first.exists() and third.exists()

        # A folder not named as a copy is never removed
        (backups / "keep-me").mkdir()
        prune_backups(backups, keep=1)
        assert (backups / "keep-me").is_dir() and len(list_backups(backups)) == 1

        # The copy restores to a clean state folder, with the same messages in its database
        clean = root / "clean"
        restore_backup(third, db_path=clean / "state.db", reviews_dir=clean / "reviews")
        restored = open_state(db_path=clean / "state.db")
        messages = list_pending_messages(connection=restored, project="Garden")
        assert [message.text for message in messages] == ["Plan the spring."]
        restored.close()
        reviews = list_reviews(reviews_dir=clean / "reviews")
        assert [review.card_title for review in reviews] == ["Spring plan"]
        assert load_review(reviews[0].key, reviews_dir=clean / "reviews") is not None

        # It refuses a copy that is not one, and a state folder that already has a database
        try:
            restore_backup(root, db_path=root / "other.db", reviews_dir=root / "other")
            raise AssertionError("Expected a folder with no database to be refused")
        except FileNotFoundError:
            pass
        try:
            restore_backup(third, db_path=clean / "state.db", reviews_dir=clean / "reviews")
            raise AssertionError("Expected an existing database to be left alone")
        except FileExistsError:
            pass

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
