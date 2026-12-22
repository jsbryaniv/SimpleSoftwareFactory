# Documentation
"""
Folders

Where the platform keeps its own files on this machine: the config file the owner edits, and the state folder the
platform writes (its database, logs, locks and the agents' working copies).

The config is one file, `config.toml`, in the per-user config folder of the system. Secrets may sit beside it in a
`.env`. It is never beside the code. `simplesf --config` or the SIMPLESF_CONFIG variable names another file (or a folder
holding a `config.toml`), which makes a second, separate factory on the same machine.

| System  | Config                                             | State                                       |
|---------|----------------------------------------------------|---------------------------------------------|
| Linux   | ~/.config/simplesoftwarefactory/config.toml        | ~/.local/state/simplesoftwarefactory        |
| macOS   | ~/Library/Application Support/.../config/config.toml | ~/Library/Application Support/...         |
| Windows | %LOCALAPPDATA%\\simplesoftwarefactory\\config\\config.toml | %LOCALAPPDATA%\\simplesoftwarefactory |

Where a system gives one folder for both, the config goes in a `config` folder inside it, so that folder can be a git
repo of its own without the state in it.

The state folder above belongs to the default config. Any other config must say where its own state is, with a
`state_dir` key, so two factories never share a board, a history or their locks.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Mapping

# Regular imports
import os
import tomllib
from pathlib import Path
from platformdirs import user_config_path, user_state_path


# ------------------------------------
# --- Constants
# ------------------------------------

# The name the system's folders are made under
APP_NAME = "simplesoftwarefactory"

# The environment variable that names the config file
CONFIG_VARIABLE = "SIMPLESF_CONFIG"

# The config file, the secrets file beside it, and the key that names a config's own state folder
CONFIG_FILE = "config.toml"
ENV_FILE    = ".env"
STATE_KEY   = "state_dir"

# The config folder's name inside a folder the system gives for both config and state
CONFIG_NAME = "config"

# The state folder's name beside a config that is not the default one, as `simplesf setup` writes it
STATE_NAME = "state"

# What marks a folder as a clone of the platform's repo
CLONE_MARKERS = (".git", "pyproject.toml")

# The files of the layout before config.toml, and the folder they were in beside a clone's code
OLD_PLATFORM_FILE = "platform.toml"
OLD_PROJECTS_FILE = "projects.toml"
OLD_CONFIG_NAME   = "config"


# ------------------------------------
# --- Errors
# ------------------------------------

# Raised when the config cannot be used as it stands
class ConfigError(ValueError):
    """The config is missing or cannot be used. The `simplesf` command prints this as one message, not as a failure."""


# Raised when the platform has not been set up
class ConfigMissingError(ConfigError):
    """There is no config file yet."""


# ------------------------------------
# --- Functions
# ------------------------------------

# Find the clone the code runs from
def find_clone_root(module_path: Path = Path(__file__)) -> Path | None:
    """
    Return the root of the repo clone the code runs from, or None when it runs as an installed package.

    --- Arguments ---
    module_path
        A file directly inside the package: <root>/src/simplesoftwarefactory/<file>.
    --- Returns ---
        The clone's root folder, or None.
    """

    # The root is three folders up, and is a clone when it has the repo's markers
    parents = module_path.resolve().parents
    clone_root = None
    if len(parents) > 2 and all((parents[2] / marker).exists() for marker in CLONE_MARKERS):
        clone_root = parents[2]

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


# Find the default config file
def get_default_config_path(*, state_dir: Path, user_dir: Path | None = None) -> Path:
    """
    Return where the config file is when nothing names another.

    --- Arguments ---
    state_dir
        The default state folder, which the config's folder must not be.
    user_dir
        The per-user config folder. None asks the system's convention.
    --- Returns ---
        The default config file's path, which may not exist yet.
    """

    # The system's folder, or a folder of its own inside it where that is also the state's
    config_dir = user_dir if user_dir is not None else user_config_path(APP_NAME, appauthor=False)
    if config_dir == state_dir:
        config_dir = config_dir / CONFIG_NAME
    config_path = config_dir / CONFIG_FILE

    # Return output
    return config_path


# Find the config file
def get_config_path(*, environment: Mapping[str, str], default_path: Path) -> Path:
    """
    Return the file the platform's config is read from.

    --- Arguments ---
    environment
        The process's environment, for SIMPLESF_CONFIG.
    default_path
        The config file when the environment names none.
    --- Returns ---
        The config file's path, which may not exist yet.
    """

    # The one asked for wins: a .toml file, or a folder that holds a config.toml
    named = environment.get(CONFIG_VARIABLE)
    config_path = default_path
    if named:
        config_path = Path(named).expanduser().absolute()
        if config_path.suffix != ".toml":
            config_path = config_path / CONFIG_FILE

    # Return output
    return config_path


# Find the state folder of a config
def get_config_state_dir(*, config_path: Path, default_path: Path, default_state_dir: Path) -> Path:
    """
    Return the state folder that goes with a config file. Reads the file when it is not the default one.

    --- Arguments ---
    config_path
        The config file in use.
    default_path
        The default config file.
    default_state_dir
        The default config's state folder.
    --- Returns ---
        The state folder.
    --- Raises ---
    ConfigError
        If a config other than the default one does not name its own state folder.
    """

    # The default config has the system's state folder
    if config_path == default_path:
        return default_state_dir

    # Another config that is not written yet will get a folder beside it (`simplesf setup` writes the key)
    if not config_path.exists():
        return config_path.parent / STATE_NAME

    # Another config names its own, taken from its folder when relative
    try:
        named = tomllib.loads(config_path.read_text()).get(STATE_KEY)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{config_path} is not valid TOML: {error}") from error
    if not isinstance(named, str) or named.strip() == "":
        raise ConfigError(
            f"{config_path} is not the default config ({default_path}), so it must name its own state folder: add "
            f"`{STATE_KEY} = \"{STATE_NAME}\"` (a folder beside it) or another path as its first line. Two "
            f"factories must not share a board, a history or their locks.",
        )
    state_dir = Path(named).expanduser()
    if not state_dir.is_absolute():
        state_dir = config_path.parent / state_dir

    # Return output
    return state_dir


# Say why there is no config, and what to do
def explain_missing_config(config_path: Path, *, clone_root: Path | None) -> str:
    """
    Return what to tell someone whose config file is missing: how to move a config of the older layout if one is
    found, otherwise how to make one.

    --- Arguments ---
    config_path
        The config file that was looked for.
    clone_root
        The clone the code runs from, or None when installed.
    --- Returns ---
        The message.
    """

    # A config of the older layout: where the new file should be, or beside a clone's code
    old_dirs = [config_path.parent]
    if clone_root is not None:
        old_dirs.append(clone_root / OLD_CONFIG_NAME)
    old_dir = next((folder for folder in old_dirs if (folder / OLD_PLATFORM_FILE).exists()), None)

    # Say how to move it, or how to start
    if old_dir is not None:
        message = (
            f"No {config_path}, but {old_dir} holds a config of the older layout. The config is now one file. "
            f"To move it: 1) append {OLD_PROJECTS_FILE} to the end of {OLD_PLATFORM_FILE} and save the result as "
            f"{config_path}; 2) move {ENV_FILE} beside it; 3) rerun `simplesf install-services` if you use the "
            f"services."
        )
    else:
        message = (
            f"No {config_path}. Run `simplesf setup` to make it, or name another with `simplesf --config FILE` or "
            f"{CONFIG_VARIABLE}."
        )

    # Return output
    return message


# ------------------------------------
# --- Folders
# ------------------------------------

# The clone the code runs from, or None when installed as a package
CLONE_ROOT = find_clone_root()

# The default config file and its state folder
DEFAULT_STATE_DIR   = get_state_dir()
DEFAULT_CONFIG_PATH = get_default_config_path(state_dir=DEFAULT_STATE_DIR)

# The config file in use, and its folder (where the secrets file is, and where relative paths are taken from)
CONFIG_PATH = get_config_path(environment=os.environ, default_path=DEFAULT_CONFIG_PATH)
CONFIG_DIR  = CONFIG_PATH.parent

# The state folder in use
STATE_DIR = get_config_state_dir(
    config_path=CONFIG_PATH,
    default_path=DEFAULT_CONFIG_PATH,
    default_state_dir=DEFAULT_STATE_DIR,
)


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
        package = root / "src" / APP_NAME
        package.mkdir(parents=True)
        assert find_clone_root(package / "folders.py") is None
        for marker in CLONE_MARKERS:
            (root / marker).touch()
        assert find_clone_root(package / "folders.py") == root
        assert find_clone_root(root / "folders.py") is None

    # The default config is in the user's folder, or in a folder of its own where that is the state's too
    state_dir = Path("/state") / APP_NAME
    user_dir = Path("/user") / APP_NAME
    default_path = get_default_config_path(state_dir=state_dir, user_dir=user_dir)
    assert default_path == user_dir / CONFIG_FILE
    assert get_default_config_path(state_dir=state_dir, user_dir=state_dir) == state_dir / CONFIG_NAME / CONFIG_FILE

    # A named file wins, and a named folder means the config.toml in it
    assert get_config_path(environment={}, default_path=default_path) == default_path
    assert get_config_path(environment={CONFIG_VARIABLE: ""}, default_path=default_path) == default_path
    named_file = get_config_path(environment={CONFIG_VARIABLE: "/named/work.toml"}, default_path=default_path)
    named_dir = get_config_path(environment={CONFIG_VARIABLE: "/named"}, default_path=default_path)
    assert named_file == Path("/named/work.toml").absolute() and named_dir == Path("/named").absolute() / CONFIG_FILE

    # The default config has the default state; another names its own, and is refused until it does
    def get_state(config_path: Path) -> Path:
        state = get_config_state_dir(config_path=config_path, default_path=default_path, default_state_dir=state_dir)
        return state
    assert get_state(default_path) == state_dir
    with tempfile.TemporaryDirectory() as folder:
        other = Path(folder).resolve() / CONFIG_FILE
        assert get_state(other) == other.parent / STATE_NAME
        other.write_text('owner = "Ada"\n')
        try:
            get_state(other)
            raise AssertionError("a second config shared the first one's state")
        except ConfigError as error:
            assert STATE_KEY in str(error)
        other.write_text(f'{STATE_KEY} = "{STATE_NAME}"\n')
        assert get_state(other) == other.parent / STATE_NAME
        other.write_text(f'{STATE_KEY} = "/elsewhere"\n')
        assert get_state(other) == Path("/elsewhere")

        # A missing config says how to make one, or how to move one of the older layout
        assert "simplesf setup" in explain_missing_config(other.parent / "none" / CONFIG_FILE, clone_root=None)
        clone = Path(folder).resolve() / "clone"
        (clone / OLD_CONFIG_NAME).mkdir(parents=True)
        (clone / OLD_CONFIG_NAME / OLD_PLATFORM_FILE).write_text("")
        moving = explain_missing_config(Path(folder) / "none" / CONFIG_FILE, clone_root=clone)
        assert "older layout" in moving and str(clone / OLD_CONFIG_NAME) in moving

    # The state folder is named for the platform
    assert get_state_dir().name == APP_NAME

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
