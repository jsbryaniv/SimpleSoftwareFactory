# Documentation
"""
Folders

Where the platform keeps its own files on this machine: the config folder the owner edits, and the state folder
the platform writes (its database, logs, locks and the agents' working copies).

The code runs either from a clone of its repo or installed as a package. From a clone the config folder is `config/`
beside the code, as it always was. Installed, there is no such place, so it is the per-user config folder of the
system. SSF_CONFIG names another folder in both cases. The state folder is the per-user state folder of the system
either way.

| System  | Config (installed)                                | State                                       |
|---------|---------------------------------------------------|---------------------------------------------|
| Linux   | ~/.config/simplesoftwarefactory                   | ~/.local/state/simplesoftwarefactory        |
| macOS   | ~/Library/Application Support/.../config          | ~/Library/Application Support/...           |
| Windows | %LOCALAPPDATA%\\simplesoftwarefactory\\config       | %LOCALAPPDATA%\\simplesoftwarefactory        |

Where a system gives one folder for both, the config goes in a `config` folder inside it, so it can be a git repo of
its own without the state in it.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Mapping

# Regular imports
import os
from pathlib import Path
from platformdirs import user_config_path, user_state_path


# ------------------------------------
# --- Constants
# ------------------------------------

# The name the system's folders are made under
APP_NAME = "simplesoftwarefactory"

# The environment variable that names the config folder
CONFIG_VARIABLE = "SSF_CONFIG"

# The config folder's name beside a clone's code, and inside a folder shared with the state
CONFIG_NAME = "config"

# What marks a folder as a clone of the platform's repo
CLONE_MARKERS = (".git", "pyproject.toml")


# ------------------------------------
# --- Errors
# ------------------------------------

# Raised when the platform has not been set up
class ConfigMissingError(ValueError):
    """The config folder has no platform.toml yet. The `ssf` command prints this as one line, not as a failure."""


# ------------------------------------
# --- Functions
# ------------------------------------

# Find the clone the code runs from
def find_clone_root(module_path: Path = Path(__file__)) -> Path | None:
    """
    Return the root of the repo clone the code runs from, or None when it runs as an installed package.

    --- Arguments ---
    module_path
        A file directly inside the package: <root>/internal/src/simplesoftwarefactory/<file>.
    --- Returns ---
        The clone's root folder, or None.
    """

    # The root is four folders up, and is a clone when it has the repo's markers
    parents = module_path.resolve().parents
    clone_root = None
    if len(parents) > 3 and all((parents[3] / marker).exists() for marker in CLONE_MARKERS):
        clone_root = parents[3]

    # Return output
    return clone_root


# Find the state folder
def get_state_dir() -> Path:
    """
    Return the folder the platform writes its own files in.

    --- Returns ---
        The per-user state folder of this system.
    """

    # Ask the system's convention
    state_dir = user_state_path(APP_NAME, appauthor=False)

    # Return output
    return state_dir


# Find the config folder
def get_config_dir(
    *,
    environment: Mapping[str, str],
    clone_root: Path | None,
    state_dir: Path,
    user_dir: Path | None = None,
) -> Path:
    """
    Return the folder the platform's config is read from.

    --- Arguments ---
    environment
        The process's environment, for SSF_CONFIG.
    clone_root
        The clone the code runs from, or None when installed.
    state_dir
        The state folder, which the config must not share.
    user_dir
        The per-user config folder. None asks the system's convention.
    --- Returns ---
        The config folder, which may not exist yet.
    """

    # The folder asked for wins, then the one beside a clone's code, then the system's
    named = environment.get(CONFIG_VARIABLE)
    if named:
        config_dir = Path(named).expanduser()
    elif clone_root is not None:
        config_dir = clone_root / CONFIG_NAME
    else:
        config_dir = user_dir if user_dir is not None else user_config_path(APP_NAME, appauthor=False)
        if config_dir == state_dir:
            config_dir = config_dir / CONFIG_NAME

    # Return output
    return config_dir


# ------------------------------------
# --- Folders
# ------------------------------------

# The clone the code runs from, or None when installed as a package
CLONE_ROOT = find_clone_root()

# The state folder
STATE_DIR = get_state_dir()

# The config folder
CONFIG_DIR = get_config_dir(environment=os.environ, clone_root=CLONE_ROOT, state_dir=STATE_DIR)


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Makes no folder outside a temporary one."""

    # Import test tools
    import tempfile

    # This file runs from a clone when the tests do; a file elsewhere does not
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        package = root / "internal" / "src" / APP_NAME
        package.mkdir(parents=True)
        assert find_clone_root(package / "folders.py") is None
        for marker in CLONE_MARKERS:
            (root / marker).touch()
        assert find_clone_root(package / "folders.py") == root
        assert find_clone_root(root / "folders.py") is None

    # The named folder wins, then the clone's, then the user's
    state_dir = Path("/state") / APP_NAME
    user_dir = Path("/user") / APP_NAME
    def get(environment: Mapping[str, str], clone_root: Path | None, user_dir: Path = user_dir) -> Path:
        config_dir = get_config_dir(
            environment=environment,
            clone_root=clone_root,
            state_dir=state_dir,
            user_dir=user_dir,
        )
        return config_dir
    assert get({CONFIG_VARIABLE: "/named"}, Path("/clone")) == Path("/named")
    assert get({}, Path("/clone")) == Path("/clone") / CONFIG_NAME
    assert get({CONFIG_VARIABLE: ""}, None) == user_dir

    # A system with one folder for both keeps the config in a folder of its own
    assert get({}, None, user_dir=state_dir) == state_dir / CONFIG_NAME

    # The state folder is named for the platform
    assert get_state_dir().name == APP_NAME

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
