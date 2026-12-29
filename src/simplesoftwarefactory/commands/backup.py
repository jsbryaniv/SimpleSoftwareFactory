# Documentation
"""
Backup Command

Makes one copy of the state database and the reviews in the backup folder the config names, and keeps the newest
copies. The installed timer runs it every day (install_services.py). With no [backup] folder in config.toml it does
nothing at all.

Usage:
    python -m simplesoftwarefactory.commands.backup     # copy now, if a backup folder is set
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any
    from pathlib import Path
    from simplesoftwarefactory.registry import Registry

# Regular imports
from datetime import UTC, datetime
from types import SimpleNamespace

# Local imports
from simplesoftwarefactory.backup import make_backup
from simplesoftwarefactory.registry import load_registry
from simplesoftwarefactory.review_decks import REVIEWS_DIR
from simplesoftwarefactory.state.store import DEFAULT_DB_PATH


# ------------------------------------
# --- Main
# ------------------------------------

# Copy now, if the config names a backup folder
def copy_now(registry: Registry, *, db_path: Path, reviews_dir: Path, now: datetime) -> Path | None:
    """
    Make a copy if the registry has a [backup] folder, and return the copy's folder. Returns None, and copies nothing,
    when there is none.
    """

    # No folder, nothing to do
    if registry.backup is None:
        return None

    # Make the copy
    copy = make_backup(registry.backup, db_path=db_path, reviews_dir=reviews_dir, now=now)

    # Return output
    return copy


# Run one copy with the platform's config and state
def main() -> None:
    """Copy the state and reviews now, if config.toml has a [backup] folder, and say where."""

    # Copy, or say there is nothing to copy
    copy = copy_now(load_registry(), db_path=DEFAULT_DB_PATH, reviews_dir=REVIEWS_DIR, now=datetime.now(UTC))
    if copy is None:
        print("No [backup] folder in config.toml: nothing copied.")
    else:
        print(f"Copied the state and reviews to {copy}")

    # Done
    return


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. With no backup folder nothing is copied; with one, a copy is made."""

    # Import test tools
    import tempfile
    from pathlib import Path
    from simplesoftwarefactory.backup import BackupSettings
    from simplesoftwarefactory.state.store import open_state

    # Without a folder, nothing is copied and nothing fails
    with tempfile.TemporaryDirectory() as root_text:
        root = Path(root_text)
        db_path = root / "state.db"
        connection = open_state(db_path=db_path)
        connection.close()
        now = datetime(2026, 12, 29, 3, 0, 0, tzinfo=UTC)
        no_folder: Any = SimpleNamespace(backup=None)
        assert copy_now(no_folder, db_path=db_path, reviews_dir=root / "reviews", now=now) is None
        assert not (root / "copies").exists()

        # With a folder, the copy is made in it
        settings = BackupSettings(folder=root / "copies", keep=7)
        with_folder: Any = SimpleNamespace(backup=settings)
        copy = copy_now(with_folder, db_path=db_path, reviews_dir=root / "reviews", now=now)
        assert copy is not None and (copy / "state.db").is_file() and copy.parent == root / "copies"

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run main when executed directly
if __name__ == "__main__":
    main()
