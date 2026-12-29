# Documentation
"""
Registry

Reads the platform's config (folders.CONFIG_PATH): one file, `config.toml`, with the owner and this
machine's setup, and the list of projects. This is the only place that says which projects
exist, where their folders are, who is on each team, and whether it is active. A project's
cards are the board's issues in its folder's GitHub repo.

A project's own settings (its name, repo, team and daily cap) may be written in a file in its
repo, `.simplesf/project.toml`, so they travel with the repo and are the same wherever it is run. The
config then only names the folder. A key written in the config's block for the project wins over
the same key in the project's file, so one machine can run a project its own way.

config.toml:

    version = 1                          # Optional: the format's version
    state_dir = "state"                  # Only in a config that is not the default one (folders.py)

    owner = "Ada"                        # How agents name you in their messages and prompts
    overseer = { name = "Overseer" }     # Optional: above every project's manager; Opus unless set
    secretary = { name = "Secretary" }   # Optional: a copy of the overseer for day-to-day admin
    advisor = { name = "Advisor" }       # Optional: a copy of the overseer on Fable, thinking hard (high effort)
    shared_workers = [{ name = "Reviewer", scope = "Style reviews." }]   # Optional: on every team

    [github]
    board_owner = "ada-lovelace"         # The GitHub login that owns the board
    board = 1                            # The board's number

    [dispatcher]
    timezone = "America/New_York"
    start_hour = 7                       # Runs start from 7 am ...
    end_hour = 21                        # ... until 9 pm
    run_time_limit_minutes = 180         # Safety net: a run still going is stopped and resumed
    stall_hours = 6                      # An In Progress card with no run this long is reported
    max_concurrent_runs = 1              # Most workers running at once, across all projects
    max_concurrent_checks = 2            # Optional: build-and-test checks at once (checks.py)
    due_window_hours = 48                # Optional: cards due this soon go first for run slots
    self_update = false                  # Optional: update from origin's main each cycle

    [defaults]                           # Optional
    worker_agent = "claude_code"         # The tool a worker runs when it names none

    [model_server]                       # Optional: a local model server (local_model.py)
    ...

    [voice]                              # Optional: voice notes in, spoken replies out (speech.py)
    whisper_model = "small"              # Also tts_model = "<path to a Piper .onnx voice>"

    [accounts.acme-claude]               # Optional: accounts beyond the built-in ones
    ...

    [[projects]]                         # A project whose settings are in its repo's file
    folder = "~/Code/ShedBuilder"

    [[projects]]                         # A project written out here
    name = "Garden Planner"
    folder = "~/Code/GardenPlanner"      # The owner's checkout of its repo
    active = true                        # Optional: false stops this machine working it
    daily_cap = 10                       # Runs per worker per day
    manager = { name = "Gardener" }      # Optional; agent defaults to claude_code
    workers = [                          # Optional; defaults to one "Worker"
      { name = "Sprout", scope = "Builds features." },
      { file = "workers/researcher.toml" },
      { name = "Scribe", session = "per_card", compact_at = 0.4 },   # Optional session keys
      { name = "Quill", agent = "qwen_code", billing = "subscription" },   # On Qwen Plus
    ]
    account = "acme-claude"              # Optional: every member whose tool can use it bills to it

Each project has one manager (default: "Manager" on Claude Code) and one or more workers
(default: one "Worker" on [defaults] worker_agent, else Claude Code). A worker can be written
out inline, or point to a worker file (`file`, a TOML file holding the same keys) so it is
defined once and reused; keys written inline override the file's. `instructions` names a
markdown file with the member's skills and rules, resolved from the file that names it. The
first worker takes cards nobody is assigned to.

A worker keeps one long session across cards by default (`session = "long"`); `session =
"per_card"` gives it a fresh session on each new card. `compact_at` is the fraction of its
context window at which its session is compacted, defaulting per agent
(projects.DEFAULT_COMPACT_AT: 0.5 for qwen_code, 0.7 for claude_code), and to 0.25 for managers
and the overseer (projects.DEFAULT_ROLE_COMPACT_AT).

Every member may set `model`, the model it runs on. For Claude Code, an alias (`haiku`,
`sonnet`, `opus`) or a full ID such as `claude-haiku-5-5`; left out, it is the cheapest that
works for the role (projects.DEFAULT_CLAUDE_MODELS): Claude Code workers on Haiku, managers and
the overseer on Opus. For Qwen Code, a model
its account offers; left out, the local server's model or Qwen Plus's default.

Every member also runs on an account (accounts.py): how its runs are paid for. A member sets
`billing` ("subscription", "api" or "local") to use its tool's default account of that kind, or
`account` to name one; a project sets `account` for every member whose tool can use it. Left
out, Claude Code runs on its subscription and Qwen Code on the local model server.

The overseer tracks every project's status in her own Discord channel, relays the owner's
instructions to the managers and sets up new projects; shared workers are defined once and on
every project's team (assign one a card in any project by name).

Folders and file paths may start with ~ so the same files work on any machine with the same
layout; relative paths are taken from the config folder.

.simplesf/project.toml, in a project's repo:

    version = 1
    name = "Shed Builder"
    daily_cap = 10
    manager = { name = "Foreman" }
    workers = [{ name = "Joiner", instructions = "joiner.md" }]

It may hold a project's `name`, `repo`, `branch`, `daily_cap`, `manager` and `workers`. It arrives
with a clone, written by someone else, so it may not say which account pays for a member's runs
(`account`, `billing`), and the files its members name must be inside the repo; relative paths
are taken from the `.simplesf` folder.

A process may be limited to one project by naming it in the SIMPLESF_PROJECT variable (`simplesf serve`
does this when run inside a project's repo): the registry then holds that project alone, and no
overseer, secretary or advisor.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Regular imports
import os
import json
import tomllib
from pathlib import Path
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.settings import DEFAULT_ENGINES, ENGINE_TABLES, ENGINES_TABLE, JOB_BOARD
from simplesoftwarefactory.folders import CLONE_ROOT, CONFIG_DIR, CONFIG_FILE, CONFIG_PATH, STATE_KEY
from simplesoftwarefactory.folders import ConfigError, ConfigMissingError, explain_missing_config
from simplesoftwarefactory.local_model import ModelServer, parse_model_server
from simplesoftwarefactory.speech import VoiceSettings, parse_voice
from simplesoftwarefactory.backup import BackupSettings, parse_backup
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, AGENTS, Member
from simplesoftwarefactory.projects import Project
from simplesoftwarefactory.projects import SESSION_LONG, SESSION_PER_CARD
from simplesoftwarefactory.projects import MODEL_HAIKU, MODEL_OPUS, MODEL_SONNET
from simplesoftwarefactory.projects import ROLE_ADVISOR, ROLE_MANAGER, ROLE_OVERSEER, ROLE_SECRETARY, ROLE_WORKER
from simplesoftwarefactory.projects import get_default_effort
from simplesoftwarefactory.projects import get_default_model
from simplesoftwarefactory.projects import DEFAULT_ROLE_COMPACT_AT
from simplesoftwarefactory.accounts import Account, parse_accounts, resolve_account


# ------------------------------------
# --- Constants
# ------------------------------------

# The format's version: a file with a later one was written for a newer release
VERSION_KEY = "version"
VERSION     = 1

# What the config may hold: the platform's own keys, the tables of the engines (settings.py reads those), and the
# projects
CONFIG_KEYS = (VERSION_KEY, STATE_KEY, "owner", "overseer", "secretary", "advisor", "shared_workers", "dispatcher",
               "defaults", "model_server", "voice", "backup", "accounts", ENGINES_TABLE, *ENGINE_TABLES, "projects")

# What a project's block in the config may hold, and which of those its own file may (the rest belong to the machine)
PROJECT_KEYS      = ("name", "folder", "repo", "branch", "active", "daily_cap", "manager", "workers", "account")
PROJECT_FILE_KEYS = (VERSION_KEY, "name", "repo", "branch", "daily_cap", "manager", "workers")

# A project's own file, from its folder
PROJECT_FILE = Path(".simplesf") / "project.toml"

# What a member in a project's own file may not set: which account pays is the machine's owner's to say
MEMBER_KEYS_OWNER = ("account", "billing")

# The environment variable that limits a process to one project, by name
ONLY_VARIABLE = "SIMPLESF_PROJECT"

# The board engine that finds its board by a number in [github]
ENGINE_GITHUB_PROJECTS = "github_projects"

# A team's defaults: Claude manages; workers run on [defaults] worker_agent, else Claude Code
DEFAULT_MANAGER  = {"name": "Manager", "agent": AGENT_CLAUDE_CODE, "role": ROLE_MANAGER}
DEFAULT_WORKER   = {"name": "Worker", "agent": AGENT_CLAUDE_CODE, "role": ROLE_WORKER}
DEFAULT_OVERSEER = {"name": "Overseer", "agent": AGENT_CLAUDE_CODE, "role": ROLE_OVERSEER}
# The secretary: a copy of the overseer for day-to-day admin, on a cheaper model by default
DEFAULT_SECRETARY = {"name": "Secretary", "agent": AGENT_CLAUDE_CODE, "role": ROLE_SECRETARY}
# The advisor: a copy of the overseer on the most capable model, thinking hard, for the hardest decisions
DEFAULT_ADVISOR = {"name": "Advisor", "agent": AGENT_CLAUDE_CODE, "role": ROLE_ADVISOR}

# Keys a team member may set
MEMBER_KEYS = ("name", "agent", "scope", "instructions", "file", "session", "compact_at",
               "model", "effort", "billing", "account", "sandbox")


# ------------------------------------
# --- Data structures
# ------------------------------------

# The dispatcher's schedule and limits
@dataclass(frozen=True)
class DispatcherSettings:
    """
    When the dispatcher works and how long runs may take.

    --- Attributes ---
    timezone
        IANA time zone for working hours, such as "America/New_York".
    start_hour
        First hour (0-23) in which runs may start.
    end_hour
        Hour (1-24) at which runs stop starting.
    run_time_limit_minutes
        Safety net for a stuck run: it is stopped after this long, its work is kept, and the
        next run resumes it. Agents are never told to stop early.
    stall_hours
        An In Progress card with no run for this long is reported as stalled.
    max_concurrent_runs
        Most workers running at once across all projects (managers don't count).
    max_concurrent_checks
        Most build-and-test checks running at once across all projects (checks.py).
    due_window_hours
        A card due within this many hours goes ahead of routine work for run slots, and is
        reported if it isn't In Progress.
    self_update
        Whether each cycle first brings this machine's copy of the platform up to date with its
        origin's main branch (self_update.py). Off by default: turn it on only for a copy whose
        origin you control.
    """

    timezone               : str
    start_hour             : int
    end_hour               : int
    run_time_limit_minutes : int
    stall_hours            : int
    max_concurrent_runs    : int
    max_concurrent_checks  : int = 2
    due_window_hours       : int = 48
    self_update            : bool = False


# One project's registry entry
@dataclass(frozen=True)
class ProjectEntry:
    """
    One managed project as listed in the registry.

    --- Attributes ---
    project
        Name, folder and board number.
    active
        Only active projects are dispatched.
    daily_cap
        Maximum runs per worker per day (in the dispatcher's time zone).
    manager
        The project's manager.
    workers
        The project's own workers; the first takes cards nobody is assigned to.
    shared
        The platform's shared workers, on every project's team too.
    """

    project : Project
    active  : bool
    daily_cap : int
    manager : Member
    workers : List[Member]
    shared  : List[Member] = field(default_factory=list)


# The whole registry
@dataclass(frozen=True)
class Registry:
    """
    Everything in the config and the projects' own files.

    --- Attributes ---
    dispatcher
        Schedule and limits.
    entries
        Every listed project, active or not.
    overseer
        The platform's overseer, or None if there is none.
    secretary
        The optional secretary: a second top-level agent that runs exactly like the overseer, on
        its own channel, session and model. Hands anything beyond routine admin to the overseer.
    advisor
        The optional advisor: a third top-level agent, a copy of the overseer on Fable at high effort,
        for the hardest thinking. It answers what the owner sends it, and hands nothing over.
    accounts
        Every account by name: the built-in ones, the model server's and the config's
        (accounts.py).
    owner
        How agents name the owner, the person they work for.
    model_server
        The local model server this machine runs, if any (local_model.py).
    voice
        The local voice service, if config.toml has a [voice] table (speech.py).
    backup
        Where the state and reviews are copied, if config.toml has a [backup] table (backup.py).
    worker_agent
        The tool a worker runs when it names none.
    board_number
        The number of the board every project's cards are on.
    """

    dispatcher   : DispatcherSettings
    entries      : List[ProjectEntry]
    overseer     : Member | None = None
    secretary    : Member | None = None
    advisor      : Member | None = None
    accounts     : Dict[str, Account] = field(default_factory=dict)
    owner        : str = "the owner"
    model_server : ModelServer | None = None
    voice        : VoiceSettings | None = None
    backup       : BackupSettings | None = None
    worker_agent : str = AGENT_CLAUDE_CODE
    board_number : int = 0

    def list_members(self) -> List[Member]:
        """Return every team member: each project's manager and workers, the shared workers
        once, and the top agents (the overseer, and the secretary and advisor if there are any)."""
        members: List[Member] = []
        for entry in self.entries:
            members += [entry.manager, *entry.workers]
        if len(self.entries) > 0:
            members += self.entries[0].shared
        members += self.top_agents()
        return members

    def top_agents(self) -> List[Member]:
        """Return the platform's top-level agents: the overseer, then the secretary and the advisor, those set."""
        return [agent for agent in (self.overseer, self.secretary, self.advisor) if agent is not None]

    def top_agent_named(self, name: str | None) -> Member | None:
        """Return the top-level agent with this name (case-insensitive), or None."""
        for agent in self.top_agents():
            if name is not None and agent.name.lower() == name.lower():
                return agent
        return None

    def daily_agent(self) -> Member | None:
        """Return the agent that gets the daily update and the platform's notices: the
        secretary when there is one (it handles day-to-day admin), else the overseer."""
        return self.secretary if self.secretary is not None else self.overseer


# ------------------------------------
# --- Functions
# ------------------------------------

# Turn a path from a config file into an absolute path
def _resolve(path_text: str, base: Path) -> Path:
    """Return the path with ~ expanded, taken from base if it is relative."""
    path = Path(path_text).expanduser()
    return path if path.is_absolute() else base / path


# Refuse a path that leaves a project's folder
def _check_inside(path: Path, root: Path | None) -> None:
    """Raise ValueError if root is set and the path is not inside it: a project's file may only name its own."""
    if root is not None and not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"{root / PROJECT_FILE} names {path}, which is outside the project's folder.")


# Check a file's format version
def _check_version(document: Dict[str, Any], path: Path) -> None:
    """Raise ConfigError if the file was written for a later release than this one."""
    version = document.get(VERSION_KEY, VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ConfigError(f"{path}: `{VERSION_KEY}` must be a whole number, got {version!r}.")
    if version > VERSION:
        raise ConfigError(
            f"{path} is version {version}, written for a newer release than this one (which reads version "
            f"{VERSION}). Upgrade the platform.",
        )


# Read a project's own file
def read_project_file(folder: Path) -> Dict[str, Any] | None:
    """
    Read the settings a project keeps in its repo.

    --- Arguments ---
    folder
        The project's folder.
    --- Returns ---
        The file's keys without its version, or None when the project has no file.
    --- Raises ---
    ValueError
        If the file is not valid, or holds a key that belongs to the machine's config.
    """

    # No file: the project is written out in the config
    path = folder / PROJECT_FILE
    if not path.is_file():
        return None

    # Decode and check it
    try:
        document = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error
    _check_version(document=document, path=path)
    unknown = [key for key in document if key not in PROJECT_FILE_KEYS]
    if len(unknown) > 0:
        raise ValueError(
            f"{path}: unknown keys {unknown}. It may hold {list(PROJECT_FILE_KEYS)}; the rest of a project's "
            f"settings ({[key for key in PROJECT_KEYS if key not in PROJECT_FILE_KEYS]}) go in your own config.",
        )
    values = {key: value for key, value in document.items() if key != VERSION_KEY}

    # Return output
    return values


# One project's settings, and where each came from
@dataclass(frozen=True)
class ProjectSettings:
    """
    A project's settings as decoded, before they are validated.

    --- Attributes ---
    folder
        The project's folder.
    values
        The settings in effect, by key: the project's own file, overlaid by its block in the config.
    origins
        The file each key in effect was read from.
    """

    folder  : Path
    values  : Dict[str, Any]
    origins : Dict[str, Path]


# Gather one project's settings from its block and its own file
def read_project_settings(item: Dict[str, Any], *, base: Path, config_path: Path) -> ProjectSettings:
    """
    Combine a project's block in the config with the file in its repo, if it has one. The block wins.

    --- Arguments ---
    item
        The project's block in the config. Untyped because it is a config file.
    base
        The folder a relative `folder` is taken from.
    config_path
        The config file, named as the origin of the block's keys.
    --- Returns ---
        The settings in effect and where each came from.
    --- Raises ---
    ValueError
        If the block has no folder or an unknown key, or the project's file is not valid.
    """

    # Check the block
    if "folder" not in item:
        raise ValueError(f"A project in {config_path} has no `folder`: {dict(item)!r}")
    unknown = [key for key in item if key not in PROJECT_KEYS]
    if len(unknown) > 0:
        raise ValueError(f"{config_path}: unknown project keys {unknown}. Known keys: {list(PROJECT_KEYS)}")
    folder = _resolve(path_text=str(item["folder"]), base=base)

    # Start from the project's own file, then lay the block over it
    own = read_project_file(folder=folder) or {}
    values = {**own, **item}
    origins = {key: folder / PROJECT_FILE for key in own}
    origins.update({key: config_path for key in item})

    # Assemble output
    settings = ProjectSettings(folder=folder, values=values, origins=origins)

    # Return output
    return settings


# Build one team member from its config
def parse_member(
    item: Dict[str, Any],
    defaults: Dict[str, str],
    base: Path,
    *,
    accounts: Dict[str, Account] | None = None,
    project_account: str | None = None,
    root: Path | None = None,
) -> Member:
    """
    Build a team member from its inline settings, its worker file (if it names one), and the
    defaults, in that order of priority. Reads the files it names.

    --- Arguments ---
    item
        The member's inline settings. Untyped because it is a config file.
    defaults
        Name and agent to use when neither the item nor its file sets them.
    base
        Folder that relative paths in the item are taken from (the registry's).
    accounts
        Every account by name; None means only the built-in ones.
    project_account
        The account the member's project names, if any.
    root
        Set for a member written in a project's own file: the project's folder, which the files the member names
        must be inside, and which marks the member as unable to choose its account.
    --- Returns ---
        The team member.
    --- Raises ---
    ValueError
        If a key is unknown, or the member is invalid.
    """

    # Start from the worker file, if any, remembering where each path was written
    options: Dict[str, Any] = {}
    instructions_base = base
    if "file" in item:
        file_path = _resolve(path_text=str(item["file"]), base=base)
        _check_inside(path=file_path, root=root)
        options.update(tomllib.loads(file_path.read_text()))
        instructions_base = file_path.parent
    if "instructions" in item:
        instructions_base = base
    options.update({key: value for key, value in item.items() if key != "file"})

    # Check keys
    unknown = [key for key in options if key not in MEMBER_KEYS]
    if len(unknown) > 0:
        raise ValueError(f"Unknown team member keys {unknown}. Known keys: {list(MEMBER_KEYS)}")
    refused = [key for key in options if key in MEMBER_KEYS_OWNER]
    if root is not None and len(refused) > 0:
        raise ValueError(
            f"A member in {root / PROJECT_FILE} sets {refused}: which account pays for its runs is set in "
            f"your own config, in the project's block.",
        )

    # Read instructions
    instructions = ""
    if "instructions" in options:
        path = _resolve(path_text=str(options["instructions"]), base=instructions_base)
        _check_inside(path=path, root=root)
        instructions = path.read_text().strip()

    # Read session settings (bool is an int in Python, so it is refused by name)
    name = str(options.get("name", defaults["name"]))
    compact_at = options.get("compact_at")
    if compact_at is not None and (isinstance(compact_at, bool)
                                   or not isinstance(compact_at, (int, float))):
        raise ValueError(f"{name}: compact_at must be a number, such as 0.5, got {compact_at!r}")
    if compact_at is None:
        compact_at = DEFAULT_ROLE_COMPACT_AT.get(defaults["role"])

    # The model: the member's own, else its role's default (Claude Code workers on Haiku,
    # managers and the overseer on Opus; Qwen Code has none)
    agent = str(options.get("agent", defaults["agent"]))
    model = str(options["model"]).strip() if options.get("model") is not None else None
    if model is None:
        model = get_default_model(agent=agent, role=defaults["role"])

    # The effort: the member's own, else its role's default (the advisor's is high); only Claude Code takes one
    effort = str(options["effort"]).strip() if options.get("effort") is not None else None
    if effort is None:
        effort = get_default_effort(agent=agent, role=defaults["role"])

    # The account: the member's own, its billing's default, its project's, or its tool's
    if agent not in AGENTS:
        raise ValueError(f"{name}: unknown agent {agent!r}. Known agents are {list(AGENTS)}.")
    account = resolve_account(
        accounts if accounts is not None else parse_accounts(tables={}), agent,
        member_name=name,
        account_name=str(options["account"]) if "account" in options else None,
        billing=str(options["billing"]) if "billing" in options else None,
        project_account=project_account,
    )

    # The sandbox: only a manager chooses (workers are always contained, top agents never)
    is_sandboxed = options.get("sandbox")
    if is_sandboxed is not None and not isinstance(is_sandboxed, bool):
        raise ValueError(f"{name}: sandbox must be true or false, got {is_sandboxed!r}")
    if is_sandboxed is not None and defaults["role"] != ROLE_MANAGER:
        raise ValueError(f"{name}: only a manager sets sandbox; workers are always sandboxed.")

    # Assemble member
    member = Member(
        name=name,
        agent=agent,
        scope=str(options.get("scope", "")).strip(),
        instructions=instructions,
        session=str(options.get("session", SESSION_LONG)),
        compact_at=float(compact_at) if compact_at is not None else None,
        model=model,
        effort=effort,
        account=account,
        is_sandboxed=is_sandboxed,
    )

    # Return output
    return member


# Build the registry from the decoded config
def parse_registry(
    document: Dict[str, Any],
    base: Path = CONFIG_DIR,
    *,
    only: str | None = None,
    config_path: Path | None = None,
) -> Registry:
    """
    Turn the decoded config into a Registry, validating it. Reads each project's own file, if it has one.

    --- Arguments ---
    document
        Decoded TOML. Untyped because it is a config file.
    base
        Folder that relative paths (project folders, worker files, instructions) are taken from.
    only
        A project's name, to keep that project alone and no overseer or secretary. None or empty keeps everything.
    config_path
        The file the document was read from, for messages. None names the config file in the base folder.
    --- Returns ---
        The validated registry.
    --- Raises ---
    ValueError
        If a section or value is missing or invalid, or two projects (or two members of one
        team) share a name.
    """

    # Check the file's version and keys
    if config_path is None:
        config_path = base / CONFIG_FILE
    _check_version(document=document, path=config_path)
    unknown = [key for key in document if key not in CONFIG_KEYS]
    if len(unknown) > 0:
        raise ValueError(f"{config_path}: unknown keys {unknown}. It may hold {list(CONFIG_KEYS)}.")

    # Read dispatcher settings
    if "dispatcher" not in document:
        raise ValueError(f"{config_path} needs a [dispatcher] table: the working hours and the limits on runs.")
    section = document["dispatcher"]
    dispatcher = DispatcherSettings(
        timezone=str(section["timezone"]),
        start_hour=int(section["start_hour"]),
        end_hour=int(section["end_hour"]),
        run_time_limit_minutes=int(section["run_time_limit_minutes"]),
        stall_hours=int(section["stall_hours"]),
        max_concurrent_runs=int(section["max_concurrent_runs"]),
        max_concurrent_checks=int(section.get("max_concurrent_checks", 2)),
        due_window_hours=int(section.get("due_window_hours", 48)),
        self_update=bool(section.get("self_update", False)),
    )

    # Validate dispatcher settings
    if not 0 <= dispatcher.start_hour < dispatcher.end_hour <= 24:
        raise ValueError(
            f"Working hours must satisfy 0 <= start_hour < end_hour <= 24, "
            f"got {dispatcher.start_hour} to {dispatcher.end_hour}",
        )
    if dispatcher.max_concurrent_runs < 1 or dispatcher.max_concurrent_checks < 1:
        raise ValueError("max_concurrent_runs and max_concurrent_checks must be at least 1")
    if dispatcher.due_window_hours < 1:
        raise ValueError("due_window_hours must be at least 1")

    # Read the owner and the board
    owner = str(document.get("owner", "")).strip()
    if owner == "":
        raise ValueError("The config needs `owner`: how agents name you, such as \"Ada\".")
    github = document.get("github", {})
    board_engine = str(document.get(ENGINES_TABLE, {}).get(JOB_BOARD, DEFAULT_ENGINES[JOB_BOARD]))
    if board_engine == ENGINE_GITHUB_PROJECTS and "board" not in github:
        raise ValueError("The config's [github] section needs `board`: the board's number.")
    board_number = int(github.get("board", 0))

    # Read the defaults, the model server and the accounts
    defaults = document.get("defaults", {})
    unknown_defaults = [key for key in defaults if key != "worker_agent"]
    if len(unknown_defaults) > 0:
        raise ValueError(f"[defaults]: unknown keys {unknown_defaults}. Known: ['worker_agent']")
    worker_agent = str(defaults.get("worker_agent", AGENT_CLAUDE_CODE))
    if worker_agent not in AGENTS:
        raise ValueError(f"[defaults] worker_agent {worker_agent!r} is not one of {list(AGENTS)}")
    default_worker = {**DEFAULT_WORKER, "agent": worker_agent}
    model_server = None
    if "model_server" in document:
        model_server = parse_model_server(section=document["model_server"])
    # Voice notes are off without a [voice] table
    voice = parse_voice(section=document["voice"]) if "voice" in document else None
    # Copies are off without a [backup] table, and a table without a folder is refused
    backup = parse_backup(section=document["backup"]) if "backup" in document else None
    accounts = parse_accounts(tables=document.get("accounts", {}), server=model_server)

    # Read what spans every project
    overseer = None
    if "overseer" in document:
        overseer = parse_member(item=document["overseer"], defaults=DEFAULT_OVERSEER, base=base,
                                accounts=accounts)
    secretary = None
    if "secretary" in document:
        if overseer is None:
            raise ValueError("The config sets a secretary but no overseer: the secretary hands "
                             "anything beyond routine admin to the overseer.")
        secretary = parse_member(item=document["secretary"], defaults=DEFAULT_SECRETARY,
                                 base=base, accounts=accounts)
    advisor = None
    if "advisor" in document:
        if overseer is None:
            raise ValueError("The config sets an advisor but no overseer: the advisor is a copy of the overseer.")
        advisor = parse_member(item=document["advisor"], defaults=DEFAULT_ADVISOR, base=base, accounts=accounts)
    shared = [parse_member(item=worker, defaults=default_worker, base=base, accounts=accounts)
              for worker in document.get("shared_workers", [])]

    # Read projects, each from its block here and its own file
    entries: List[ProjectEntry] = []
    for item in document.get("projects", []):
        settings = read_project_settings(item=item, base=base, config_path=config_path)
        values = settings.values
        name = str(values.get("name", settings.folder.name))
        if "daily_cap" not in values:
            raise ValueError(f"{name} needs `daily_cap`: the most runs per worker per day.")
        project = Project(
            name=name,
            folder=settings.folder,
            board_number=board_number,
            owner=owner,
            repo=str(values["repo"]) if "repo" in values else None,
            branch=str(values["branch"]) if "branch" in values else None,
        )
        project_account = str(values["account"]) if "account" in values else None
        if project_account is not None and project_account not in accounts:
            raise ValueError(f"{project.name}: unknown account {project_account!r}. "
                             f"Known accounts: {sorted(accounts)}")

        # A member written in the project's own file takes its paths from there, and stays inside the folder
        def build_member(member_item: Dict[str, Any], defaults: Dict[str, str], key: str) -> Member:
            is_own = settings.origins.get(key) not in (None, config_path)
            member = parse_member(
                item=member_item,
                defaults=defaults,
                base=(settings.folder / PROJECT_FILE).parent if is_own else base,
                accounts=accounts,
                project_account=project_account,
                root=settings.folder if is_own else None,
            )
            return member
        manager = build_member(values.get("manager", {}), DEFAULT_MANAGER, "manager")
        workers = [build_member(worker, default_worker, "workers") for worker in values.get("workers", [{}])]
        names = [member.name.lower() for member in [manager, *workers, *shared]]
        if len(workers) == 0 or len(set(names)) != len(names):
            raise ValueError(f"{project.name} needs at least one worker, and every member of "
                             f"its team needs a different name, got {names}")
        entries.append(ProjectEntry(
            project=project,
            active=bool(values.get("active", True)),
            daily_cap=int(values["daily_cap"]),
            manager=manager,
            workers=workers,
            shared=shared,
        ))

    # Check names are unique (a top agent's name keys its messages, so no project may share it)
    names = [entry.project.name for entry in entries]
    names += [agent.name for agent in (overseer, secretary, advisor) if agent is not None]
    if len(set(names)) != len(names):
        raise ValueError(f"Project names (and the top agents' names) must be unique, got {names}")

    # Keep one project alone, when asked: its team, and nobody above it
    if only:
        entries = [entry for entry in entries if entry.project.name == only]
        if len(entries) == 0:
            raise ValueError(f"No project named {only!r} in {config_path} (asked for by {ONLY_VARIABLE}). "
                             f"Known projects: {names}")
        overseer = None
        secretary = None
        advisor = None

    # Assemble registry
    registry = Registry(dispatcher=dispatcher, entries=entries, overseer=overseer,
                        secretary=secretary, advisor=advisor, accounts=accounts, owner=owner,
                        model_server=model_server, voice=voice, backup=backup,
                        worker_agent=worker_agent, board_number=board_number)

    # Return output
    return registry


# Load the config file
def load_registry(config_path: Path = CONFIG_PATH, *, only: str | None = None) -> Registry:
    """
    Read and validate the config, and each project's own file.

    --- Arguments ---
    config_path
        The config file. Defaults to the one in use.
    only
        A project's name, to keep that project alone. None takes it from the SIMPLESF_PROJECT variable, which is
        usually unset; an empty name keeps every project whatever the variable says.
    --- Returns ---
        The validated registry.
    --- Raises ---
    ConfigMissingError
        If there is no config file yet.
    """

    # Fail loudly when there is no config yet
    if not config_path.exists():
        raise ConfigMissingError(explain_missing_config(config_path, clone_root=CLONE_ROOT))

    # Decode and parse it, taking relative paths from its folder
    try:
        document = tomllib.loads(config_path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{config_path} is not valid TOML: {error}") from error
    if only is None:
        only = os.environ.get(ONLY_VARIABLE, "")
    registry = parse_registry(document=document, base=config_path.parent, only=only, config_path=config_path)

    # Return output
    return registry


# Say which project a command means when it names none
def get_default_project(registry: Registry, name: str | None = None, *, folder: Path | None = None) -> str:
    """
    Return the project a command is about: the one it names, else the one whose repo it is run in, else the only
    project there is.

    --- Arguments ---
    registry
        The registry.
    name
        The project the command named, or None.
    folder
        The folder the command is run in. None is the current one.
    --- Returns ---
        The project's name.
    --- Raises ---
    ValueError
        If no project is named and there is no single one to take.
    """

    # The one named, then the one here, then the only one
    if name is None:
        entry = find_entry_at(registry, folder if folder is not None else Path.cwd())
        if entry is None and len(registry.entries) == 1:
            entry = registry.entries[0]
        if entry is None:
            known = [entry.project.name for entry in registry.entries]
            raise ValueError(f"Name the project with --project, or run this inside its repo. Projects: {known}")
        name = entry.project.name

    # Return output
    return name


# Write a project's own file
def build_project_file(
    *,
    name: str,
    daily_cap: int,
    repo: str | None = None,
    manager_name: str | None = None,
    worker_name: str | None = None,
    worker_agent: str | None = None,
) -> str:
    """
    Write the text of a project's own file (PROJECT_FILE). The team is written out only where it is not the
    default: a "Manager", and one "Worker" on the machine's default tool.

    --- Arguments ---
    name
        The project's name.
    daily_cap
        The most runs per worker per day.
    repo
        Its repo on the forge, as owner/name. None leaves it to be read from the folder's git remote.
    manager_name
        The manager's name. None takes the default.
    worker_name
        The worker's name. None takes the default.
    worker_agent
        The tool the worker runs. None takes the machine's default.
    --- Returns ---
        The file's text.
    """

    # The project, then its team where it differs from the default
    lines = [
        "# This project's settings for SimpleSoftwareFactory. Whoever runs the project supplies their own logins.",
        f"{VERSION_KEY} = {VERSION}",
        f"name = {json.dumps(name)}",
    ]
    if repo is not None:
        lines.append(f"repo = {json.dumps(repo)}")
    lines.append(f"daily_cap = {daily_cap}")
    if manager_name is not None:
        lines.append(f"manager = {{ name = {json.dumps(manager_name)} }}")
    if worker_name is not None or worker_agent is not None:
        worker = [f"name = {json.dumps(worker_name or DEFAULT_WORKER['name'])}"]
        if worker_agent is not None:
            worker.append(f"agent = {json.dumps(worker_agent)}")
        lines.append(f"workers = [{{ {', '.join(worker)} }}]")
    text = "\n".join(lines) + "\n"

    # Return output
    return text


# Add a project to the config
def register_project(folder_text: str, *, config_path: Path = CONFIG_PATH, is_active: bool = True) -> Registry:
    """
    Add a project's folder to the config's list, so this machine runs it. Writes to the config file, and leaves it
    as it was if the result does not read back.

    --- Arguments ---
    folder_text
        The project's folder as it should be written (`~` allowed). Its settings are in its own file.
    config_path
        The config file.
    is_active
        Whether this machine works the project's cards from the start.
    --- Returns ---
        The registry with the project in it.
    --- Raises ---
    ValueError
        If the folder is already a project, or the config with it added is not valid.
    """

    # A folder is listed once
    folder = _resolve(path_text=folder_text, base=config_path.parent)
    registry = load_registry(config_path=config_path, only="")
    if any(entry.project.folder.resolve() == folder.resolve() for entry in registry.entries):
        raise ValueError(f"{folder} is already a project in {config_path}.")

    # Append its block, and check the whole config still reads
    before = config_path.read_text()
    lines = ["", "[[projects]]", f"folder = {json.dumps(folder_text)}"]
    if not is_active:
        lines.append("active = false")
    config_path.write_text(before.rstrip("\n") + "\n" + "\n".join(lines) + "\n")
    try:
        registry = load_registry(config_path=config_path, only="")
    except ValueError:
        config_path.write_text(before)
        raise

    # Return output
    return registry


# Find the project a folder is in
def find_entry_at(registry: Registry, folder: Path) -> ProjectEntry | None:
    """
    Return the project whose folder is this one or holds it, or None.

    --- Arguments ---
    registry
        The registry.
    folder
        A folder, such as the one a command is run in.
    --- Returns ---
        The project there; the most deeply nested one when projects are inside each other.
    """

    # Keep the projects that hold the folder, and take the deepest
    here = folder.resolve()
    holding = [entry for entry in registry.entries if here.is_relative_to(entry.project.folder.resolve())]
    holding.sort(key=lambda entry: len(entry.project.folder.resolve().parts))
    entry = holding[-1] if len(holding) > 0 else None

    # Return output
    return entry


# Find one project's entry by name
def find_entry(registry: Registry, name: str) -> ProjectEntry:
    """
    Return the registry entry for a project.

    --- Arguments ---
    registry
        The registry.
    name
        Project name.
    --- Returns ---
        The matching entry.
    --- Raises ---
    ValueError
        If no project has this name.
    """

    # Search entries
    for entry in registry.entries:
        if entry.project.name == name:
            return entry

    # Fail loudly
    known = [entry.project.name for entry in registry.entries]
    raise ValueError(f"No project named {name!r} in the registry. Known projects: {known}")


# Find a team member by name
def find_member(entry: ProjectEntry, name: str | None) -> Member | None:
    """Return the project's manager, own worker or shared worker with this name (any case)."""
    if name is None:
        return None
    for member in [entry.manager, *entry.workers, *entry.shared]:
        if member.name.lower() == name.strip().lower():
            return member
    return None


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # A valid registry parses, expanding ~ in folders
    document = tomllib.loads("""
        owner = "Ada"

        [github]
        board_owner = "ada"
        board = 7

        [dispatcher]
        timezone = "America/Hermosillo"
        start_hour = 7
        end_hour = 21
        run_time_limit_minutes = 180
        stall_hours = 6
        max_concurrent_runs = 1

        [[projects]]
        name = "Bird Notes"
        folder = "~/Code/BirdNotes"
        active = true
        daily_cap = 10
    """)
    registry = parse_registry(document=document)
    assert registry.dispatcher.due_window_hours == 48
    document_due = {**document, "dispatcher": {**document["dispatcher"], "due_window_hours": 24}}
    assert parse_registry(document=document_due).dispatcher.due_window_hours == 24
    entry = find_entry(registry=registry, name="Bird Notes")
    assert entry.project.folder.is_absolute() and entry.daily_cap == 10

    # A platform on another board needs no GitHub board number, and may carry the engines' own tables
    document_web = {**document, "github": {"board_owner": "ada"}, "engines": {"board": "web"}, "web": {"port": 9000}}
    assert parse_registry(document=document_web).board_number == 0
    assert entry.project.board_number == 7 and registry.owner == "Ada"
    assert registry.model_server is None and registry.worker_agent == AGENT_CLAUDE_CODE

    # The default team: a Claude manager and one Claude worker
    assert (entry.manager.name, entry.manager.agent) == ("Manager", AGENT_CLAUDE_CODE)
    assert [(worker.name, worker.agent) for worker in entry.workers] == [
        ("Worker", AGENT_CLAUDE_CODE)]

    # With a local model server, workers can default to Qwen Code on it
    server = {"name": "gpu-box", "image": "llama:server", "model_dir": "~/m",
              "model_file": "m.gguf", "context": 131072}
    document_local = {**document, "model_server": server,
                      "defaults": {"worker_agent": "qwen_code"}}
    registry_local = parse_registry(document=document_local)
    worker_local = registry_local.entries[0].workers[0]
    assert (worker_local.agent, worker_local.get_account().name) == (AGENT_QWEN_CODE, "gpu-box")
    assert registry_local.model_server is not None
    assert registry_local.accounts["gpu-box"].context == 131072

    # Voice is off without a [voice] table, read from one, and a bad port is refused
    assert parse_registry(document=document).voice is None
    voiced = parse_registry(document={**document, "voice": {"whisper_model": "medium"}})
    assert voiced.voice is not None and voiced.voice.whisper_model == "medium"
    try:
        parse_registry(document={**document, "voice": {"port": 80}})
        raise AssertionError("Expected a bad [voice] port to be refused")
    except ValueError:
        pass

    # Backup copies are off without a [backup] table, read from one with a folder, and refused without one
    assert parse_registry(document=document).backup is None
    backed = parse_registry(document={**document, "backup": {"folder": "/srv/factory-backups"}})
    assert backed.backup is not None and backed.backup.keep == 7
    try:
        parse_registry(document={**document, "backup": {"keep": 3}})
        raise AssertionError("Expected a [backup] table without a folder to be refused")
    except ValueError:
        pass

    # Qwen Code with nowhere to run, and keys in the wrong file, fail loudly
    for bad_document, expected in (
            ({**document, "defaults": {"worker_agent": "qwen_code"}}, "no account to run on"),
            ({**document, "owner": ""}, "needs `owner`"),
            ({**document, "github": {"board_owner": "ada"}}, "needs `board`")):
        try:
            parse_registry(document=bad_document)
            raise AssertionError(f"Expected {expected!r}")
        except ValueError as error:
            assert expected in str(error), error
    for bad_document, expected in (
            ({**document, "platform": {}}, "unknown keys"),
            ({**document, "version": 2}, "newer release"),
            ({**document, "projects": [{"name": "Lost"}]}, "no `folder`"),
            ({**document, "projects": [{"folder": "/nonexistent/x", "cap": 1}]}, "unknown project keys"),
            ({**document, "projects": [{"folder": "/nonexistent/x"}]}, "needs `daily_cap`")):
        try:
            parse_registry(document=bad_document)
            raise AssertionError(f"Expected {expected!r}")
        except ValueError as error:
            assert expected in str(error), error

    # A project may keep its settings in its own repo: the config names the folder, and its block wins
    import tempfile
    with tempfile.TemporaryDirectory() as folder_text:
        root = Path(folder_text).resolve()
        shed = root / "shed"
        (shed / PROJECT_FILE).parent.mkdir(parents=True)
        (shed / PROJECT_FILE).write_text(
            'version = 1\nname = "Shed Builder"\ndaily_cap = 4\nmanager = { name = "Foreman" }\n'
            'workers = [{ name = "Joiner", instructions = "joiner.md" }]\n')
        (shed / PROJECT_FILE).with_name("joiner.md").write_text("Measure twice.\n")
        document_own = {**document, "projects": [*document["projects"], {"folder": "shed"}]}
        registry_own = parse_registry(document=document_own, base=root)
        entry_own = find_entry(registry=registry_own, name="Shed Builder")
        assert (entry_own.daily_cap, entry_own.active, entry_own.manager.name) == (4, True, "Foreman")
        assert entry_own.workers[0].instructions == "Measure twice." and entry_own.project.folder == shed
        document_over = {**document, "projects": [{"folder": "shed", "daily_cap": 9, "active": False}]}
        entry_over = parse_registry(document=document_over, base=root).entries[0]
        assert entry_over.project.name == "Shed Builder"
        assert (entry_over.daily_cap, entry_over.active) == (9, False)
        settings_own = read_project_settings({"folder": "shed", "daily_cap": 9}, base=root, config_path=root / "c")
        assert settings_own.origins["daily_cap"] == root / "c" and settings_own.origins["name"] == shed / PROJECT_FILE

        # A project's file is written, its folder is registered once, and a config it breaks is left as it was
        config_file = root / CONFIG_FILE
        config_file.write_text(
            'owner = "Ada"\n[engines]\nboard = "web"\n[dispatcher]\ntimezone = "UTC"\nstart_hour = 7\n'
            "end_hour = 21\nrun_time_limit_minutes = 180\nstall_hours = 6\nmax_concurrent_runs = 1\n")
        barn = root / "barn"
        (barn / PROJECT_FILE).parent.mkdir(parents=True)
        (barn / PROJECT_FILE).write_text(build_project_file(name="Barn", daily_cap=3, worker_name="Hand"))
        registered = register_project(str(barn), config_path=config_file, is_active=False)
        entry_barn = find_entry(registry=registered, name="Barn")
        assert (entry_barn.daily_cap, entry_barn.active, entry_barn.workers[0].name) == (3, False, "Hand")
        text_before = config_file.read_text()
        for folder_bad, expected in ((str(barn), "already a project"), (str(root / "empty"), "daily_cap")):
            try:
                register_project(folder_bad, config_path=config_file)
                raise AssertionError(f"Expected {expected!r}")
            except ValueError as error:
                assert expected in str(error), error
        assert config_file.read_text() == text_before

        # The project a folder is in, and one project kept alone with nobody above it
        assert find_entry_at(registry_own, shed / "beds") == entry_own and find_entry_at(registry_own, root) is None
        document_top = {**document_own, "overseer": {"name": "Overseer"}}
        registry_one = parse_registry(document=document_top, base=root, only="Shed Builder")
        assert [entry.project.name for entry in registry_one.entries] == ["Shed Builder"]
        assert registry_one.overseer is None and parse_registry(document=document_top, base=root).overseer is not None

        # A command that names no project means the one it is run in, else the only one there is
        assert get_default_project(registry_own, folder=shed) == "Shed Builder"
        assert get_default_project(registry_own, "Bird Notes", folder=shed) == "Bird Notes"
        assert get_default_project(registry_one, folder=root) == "Shed Builder"
        try:
            get_default_project(registry_own, folder=root)
            raise AssertionError("A project was guessed among several")
        except ValueError as error:
            assert "--project" in str(error)

        # A project's file may not say who pays, hold the machine's keys, or name files outside its folder
        (root / "secret.md").write_text("private\n")
        for text, expected in (
                ('daily_cap = 1\nworkers = [{ name = "A", billing = "api" }]\n', "which account pays"),
                ('daily_cap = 1\naccount = "acme"\n', "go in your own config"),
                ('daily_cap = 1\nworkers = [{ name = "A", instructions = "../../secret.md" }]\n', "outside")):
            (shed / PROJECT_FILE).write_text(text)
            try:
                parse_registry(document=document_own, base=root)
                raise AssertionError(f"Expected {expected!r}")
            except ValueError as error:
                assert expected in str(error), error

    # A named team, with a worker defined in a file whose instructions sit beside it
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        (folder / "workers").mkdir()
        (folder / "workers" / "researcher.toml").write_text(
            'name = "Researcher"\nscope = "Finds sources."\ninstructions = "researcher.md"\n')
        (folder / "workers" / "researcher.md").write_text("Check every source is current.\n")
        document_team = {**document, "projects": [{
            **document["projects"][0],
            "manager": {"name": "Birdwatcher"},
            "workers": [{"name": "Scribbler", "agent": "claude_code"},
                        {"file": "workers/researcher.toml"}],
        }]}
        entry_team = parse_registry(document=document_team, base=folder).entries[0]
        researcher = entry_team.workers[1]
        assert entry_team.manager.name == "Birdwatcher"
        assert entry_team.workers[0].agent == AGENT_CLAUDE_CODE
        assert (researcher.name, researcher.agent) == ("Researcher", AGENT_CLAUDE_CODE)
        assert researcher.scope == "Finds sources."
        assert researcher.instructions == "Check every source is current."
        assert find_member(entry=entry_team, name="scribbler") == entry_team.workers[0]
        assert find_member(entry=entry_team, name="Nobody") is None

    # The platform's overseer and shared workers
    document_platform = {**document, "overseer": {},
                         "shared_workers": [{"name": "SoupCoder", "scope": "Style reviews."}]}
    registry_platform = parse_registry(document=document_platform)
    assert registry_platform.overseer is not None
    assert (registry_platform.overseer.name, registry_platform.overseer.agent) == (
        "Overseer", AGENT_CLAUDE_CODE)
    entry_platform = registry_platform.entries[0]
    assert [member.name for member in entry_platform.shared] == ["SoupCoder"]
    assert find_member(entry=entry_platform, name="soupcoder") == entry_platform.shared[0]
    assert parse_registry(document=document).overseer is None

    # Left out, a Claude worker runs on Haiku and a manager or the overseer on Opus; a model key
    # overrides it; a Qwen worker has none; a bad model is a registry error naming the member
    document_models = {**document_local, "projects": [{
        **document["projects"][0],
        "workers": [{"name": "Claude", "agent": "claude_code"},
                    {"name": "Sonnet", "agent": "claude_code", "model": MODEL_SONNET},
                    {"name": "Local", "agent": "qwen_code"}]}]}
    entry_models = parse_registry(document=document_models).entries[0]
    assert entry_models.manager.model == MODEL_OPUS
    assert [worker.model for worker in entry_models.workers] == [MODEL_HAIKU, MODEL_SONNET, None]

    # ...and that is what their Claude Code commands run on, resumed ones included
    from simplesoftwarefactory.agents.engines.claude_code import build_command
    def command_model(model: str | None) -> str:
        command = build_command(session_ref="s-1", folder=Path("/tmp/x"), model=model)
        return command[command.index("--model") + 1]
    assert command_model(model=entry_models.workers[0].model) == "claude-haiku-5-5"
    assert command_model(model=entry_models.manager.model) == "claude-opus-5-5"
    # The overseer, left out, runs on Opus too, resumed or not
    document_overseer = {**document_local, "overseer": {"name": "Overseer"}}
    overseer_default = parse_registry(document=document_overseer).overseer
    assert overseer_default is not None and overseer_default.model == MODEL_OPUS
    assert command_model(model=overseer_default.model) == "claude-opus-5-5"
    assert command_model(model=entry_models.workers[1].model) == "claude-sonnet-5-5"
    document_manager = {**document, "projects": [{
        **document["projects"][0], "manager": {"name": "Birdwatcher", "model": "sonnet"}}]}
    assert parse_registry(document=document_manager).entries[0].manager.model == "sonnet"
    document_bad_model = {**document, "projects": [{
        **document["projects"][0], "workers": [{"name": "Claude", "agent": "claude_code",
                                                 "model": "gpt-5"}]}]}
    try:
        parse_registry(document=document_bad_model)
        raise AssertionError("Expected an unknown model to raise")
    except ValueError as error:
        assert "Claude: unknown model 'gpt-5'" in str(error)

    # An overseer's model is read, and left out it is Opus
    document_model = {**document, "overseer": {"name": "Overseer", "model": "sonnet"}}
    overseer_model = parse_registry(document=document_model).overseer
    assert overseer_model is not None and overseer_model.model == "sonnet"
    assert registry_platform.overseer.model == MODEL_OPUS

    # The secretary is optional: a copy of the overseer, on Haiku by default. It needs an overseer
    # (she takes what is beyond routine), and its name must be its own
    document_secretary = {**document_platform, "secretary": {}}
    registry_secretary = parse_registry(document=document_secretary)
    assert registry_secretary.secretary is not None
    assert registry_secretary.secretary.name == "Secretary"
    assert registry_secretary.secretary.model == MODEL_HAIKU
    assert [agent.name for agent in registry_secretary.top_agents()] == ["Overseer", "Secretary"]
    assert getattr(registry_secretary.daily_agent(), "name", None) == "Secretary"
    assert getattr(registry_secretary.top_agent_named("SECRETARY"), "name", None) == "Secretary"
    assert registry_secretary.top_agent_named("Nobody") is None
    assert any(member.name == "Secretary" for member in registry_secretary.list_members())
    assert parse_registry(document=document_platform).secretary is None
    assert getattr(parse_registry(document=document_platform).daily_agent(), "name", None) == "Overseer"
    for bad in ({**document, "secretary": {}},
                {**document_platform, "secretary": {"name": "Overseer"}}):
        try:
            parse_registry(document=bad)
            raise AssertionError("Expected a bad secretary to be refused")
        except ValueError:
            pass

    # A config file's own TOML: the advisor as the config example writes it, with its effort
    from_toml = tomllib.loads('advisor = { name = "Advisor", effort = "max" }\n')
    assert "advisor" in CONFIG_KEYS and from_toml["advisor"]["effort"] == "max"
    parsed_toml = parse_registry(document={**document_platform, **from_toml})
    assert parsed_toml.advisor is not None and parsed_toml.advisor.effort == "max"

    # The advisor is a third top agent: Fable at high effort by default, its own name, and the daily update stays with
    # the overseer. A member sets its own model and effort; a bad effort, a name taken, or no overseer is refused
    registry_advisor = parse_registry(document={**document_platform, "advisor": {}})
    advisor_member = registry_advisor.advisor
    assert advisor_member is not None and advisor_member.name == "Advisor"
    assert (advisor_member.model, advisor_member.effort) == ("fable", "high")
    assert [agent.name for agent in registry_advisor.top_agents()] == ["Overseer", "Advisor"]
    assert registry_advisor.top_agent_named("ADVISOR") is advisor_member
    assert getattr(registry_advisor.daily_agent(), "name", None) == "Overseer"
    assert parse_registry(document=document_platform).advisor is None
    tuned_config = {"name": "Deep", "model": "opus", "effort": "max"}
    tuned = parse_registry(document={**document_platform, "advisor": tuned_config})
    assert tuned.advisor is not None and (tuned.advisor.name, tuned.advisor.model, tuned.advisor.effort) == (
        "Deep", "opus", "max")
    for bad in ({**document_platform, "advisor": {"effort": "extreme"}},
                {**document_platform, "advisor": {"name": "Overseer"}},
                {**document_platform, "advisor": {"name": "Secretary"}, "secretary": {}}):
        try:
            parse_registry(document=bad)
            raise AssertionError("Expected a bad advisor to be refused")
        except ValueError:
            pass
    without_overseer = {key: value for key, value in document_platform.items() if key != "overseer"}
    try:
        parse_registry(document={**without_overseer, "advisor": {}})
        raise AssertionError("Expected an advisor without an overseer to be refused")
    except ValueError:
        pass

    # Accounts: a member's billing or account, a project's account, and the tools' defaults
    document_accounts = {**document_local, "accounts": {
        "acme-claude": {"billing": "api", "tool": "claude_code", "key": "ACME_KEY"}},
        "projects": [{**document["projects"][0], "account": "acme-claude",
                      "workers": [{"name": "Mason", "agent": "claude_code"},
                                  {"name": "Quill", "agent": "qwen_code",
                                   "billing": "subscription"},
                                  {"name": "Tinker"},
                                  {"name": "Bishop", "agent": "claude_code",
                                   "account": "claude-subscription"}]}]}
    registry_accounts = parse_registry(document=document_accounts)
    entry_accounts = registry_accounts.entries[0]
    assert entry_accounts.manager.get_account().name == "acme-claude"
    assert [worker.get_account().name for worker in entry_accounts.workers] == [
        "acme-claude", "qwen-plus", "gpu-box", "claude-subscription"]
    assert entry.manager.get_account().name == "claude-subscription"
    assert entry.workers[0].get_account().name == "claude-subscription"
    assert len(registry_accounts.list_members()) == 5
    for bad, expected in (({"agent": "claude_code", "billing": "local"}, "can't be billed"),
                          ({"account": "nowhere"}, "unknown account"),
                          ({"agent": "codex"}, "unknown agent")):
        document_bad_account = {**document, "projects": [{
            **document["projects"][0], "workers": [{"name": "Tinker", **bad}]}]}
        try:
            parse_registry(document=document_bad_account)
            raise AssertionError(f"Expected {bad} to raise")
        except ValueError as error:
            assert expected in str(error) and "Tinker" in str(error), error

    # Workers keep one long session by default; session and compact_at can be set per worker
    assert entry.workers[0].session == SESSION_LONG and entry.workers[0].compact_at is None
    document_sessions = {**document, "projects": [{
        **document["projects"][0],
        "workers": [{"name": "Tinker", "session": "per_card", "compact_at": 0.4}]}]}
    tinker = parse_registry(document=document_sessions).entries[0].workers[0]
    assert (tinker.session, tinker.compact_at) == (SESSION_PER_CARD, 0.4)
    assert entry.manager.compact_at == DEFAULT_ROLE_COMPACT_AT[ROLE_MANAGER] == 0.25
    for bad, expected in (({"session": "forever"}, "unknown session"),
                          ({"compact_at": 1.5}, "compact_at"),
                          ({"compact_at": "half"}, "must be a number")):
        document_bad_worker = {**document, "projects": [{
            **document["projects"][0], "workers": [{"name": "Tinker", **bad}]}]}
        try:
            parse_registry(document=document_bad_worker)
            raise AssertionError(f"Expected {bad} to raise")
        except ValueError as error:
            assert expected in str(error) and "Tinker" in str(error), error

    # Two team members with one name fail loudly
    document_twins = {**document, "projects": [{
        **document["projects"][0], "workers": [{"name": "Manager"}]}]}
    try:
        parse_registry(document=document_twins)
        raise AssertionError("Expected a duplicate team name to raise")
    except ValueError as error:
        assert "different name" in str(error)

    # Checks at once default to 2, and can be set
    assert registry.dispatcher.max_concurrent_checks == 2
    document_checks = {**document, "dispatcher": {**document["dispatcher"],
                                                  "max_concurrent_checks": 1}}
    assert parse_registry(document=document_checks).dispatcher.max_concurrent_checks == 1

    # Bad hours fail loudly
    document_bad = {**document, "dispatcher": {**document["dispatcher"], "start_hour": 22}}
    try:
        parse_registry(document=document_bad)
        raise AssertionError("Expected bad hours to raise")
    except ValueError as error:
        assert "Working hours" in str(error)

    # Duplicate projects fail loudly
    document_dup = {**document, "projects": document["projects"] * 2}
    try:
        parse_registry(document=document_dup)
        raise AssertionError("Expected duplicate projects to raise")
    except ValueError as error:
        assert "unique" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
