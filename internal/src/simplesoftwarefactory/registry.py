# Documentation
"""
Registry

Reads the platform's two config files (settings.CONFIG_DIR): platform.toml, the owner and this
machine's setup, and projects.toml, the projects. This is the only place that says which
projects exist, where their folders are, who is on each team, and whether it is active. A
project's cards are the board's issues in its folder's GitHub repo.

platform.toml:

    owner = "Ada"                        # How agents name you in their messages and prompts
    overseer = { name = "Overseer" }     # Optional: above every project's manager; Opus unless set
    secretary = { name = "Secretary" }   # Optional: a copy of the overseer for day-to-day admin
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

    [accounts.acme-claude]               # Optional: accounts beyond the built-in ones
    ...

projects.toml:

    [[projects]]
    name = "Garden Planner"
    folder = "~/Code/GardenPlanner"      # The owner's checkout of its repo
    active = true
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
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, List

# Regular imports
import tomllib
from pathlib import Path
from dataclasses import dataclass, field

# Local imports
from simplesoftwarefactory.settings import CONFIG_DIR, DEFAULT_ENGINES, ENGINE_TABLES, ENGINES_TABLE, JOB_BOARD
from simplesoftwarefactory.settings import PLATFORM_PATH, PROJECTS_PATH
from simplesoftwarefactory.local_model import ModelServer, parse_model_server
from simplesoftwarefactory.projects import AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, AGENTS, Member
from simplesoftwarefactory.projects import Project
from simplesoftwarefactory.projects import SESSION_LONG, SESSION_PER_CARD
from simplesoftwarefactory.projects import MODEL_HAIKU, MODEL_OPUS, MODEL_SONNET
from simplesoftwarefactory.projects import ROLE_MANAGER, ROLE_OVERSEER, ROLE_SECRETARY, ROLE_WORKER
from simplesoftwarefactory.projects import get_default_model
from simplesoftwarefactory.projects import DEFAULT_ROLE_COMPACT_AT
from simplesoftwarefactory.accounts import Account, parse_accounts, resolve_account


# ------------------------------------
# --- Constants
# ------------------------------------

# What each config file may hold: the platform's own keys, and the tables of the engines (settings.py reads those)
PLATFORM_KEYS = ("owner", "overseer", "secretary", "shared_workers", "dispatcher", "defaults", "model_server",
                 "accounts", ENGINES_TABLE, *ENGINE_TABLES)

# The board engine that finds its board by a number in [github]
ENGINE_GITHUB_PROJECTS = "github_projects"
PROJECTS_KEYS = ("projects",)

# A team's defaults: Claude manages; workers run on [defaults] worker_agent, else Claude Code
DEFAULT_MANAGER  = {"name": "Manager", "agent": AGENT_CLAUDE_CODE, "role": ROLE_MANAGER}
DEFAULT_WORKER   = {"name": "Worker", "agent": AGENT_CLAUDE_CODE, "role": ROLE_WORKER}
DEFAULT_OVERSEER = {"name": "Overseer", "agent": AGENT_CLAUDE_CODE, "role": ROLE_OVERSEER}
# The secretary: a copy of the overseer for day-to-day admin, on a cheaper model by default
DEFAULT_SECRETARY = {"name": "Secretary", "agent": AGENT_CLAUDE_CODE, "role": ROLE_SECRETARY}

# Keys a team member may set
MEMBER_KEYS = ("name", "agent", "scope", "instructions", "file", "session", "compact_at",
               "model", "billing", "account", "sandbox")


# ------------------------------------
# --- Data structures
# ------------------------------------

# The dispatcher's schedule and limits
@dataclass(frozen=True)
class DispatcherSettings:
    """
    When the dispatcher works and how long runs may take.

    Attributes
    ----------
    timezone : str
        IANA time zone for working hours, such as "America/New_York".
    start_hour : int
        First hour (0-23) in which runs may start.
    end_hour : int
        Hour (1-24) at which runs stop starting.
    run_time_limit_minutes : int
        Safety net for a stuck run: it is stopped after this long, its work is kept, and the
        next run resumes it. Agents are never told to stop early.
    stall_hours : int
        An In Progress card with no run for this long is reported as stalled.
    max_concurrent_runs : int
        Most workers running at once across all projects (managers don't count).
    max_concurrent_checks : int
        Most build-and-test checks running at once across all projects (checks.py).
    due_window_hours : int
        A card due within this many hours goes ahead of routine work for run slots, and is
        reported if it isn't In Progress.
    self_update : bool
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

    Attributes
    ----------
    project : Project
        Name, folder and board number.
    active : bool
        Only active projects are dispatched.
    daily_cap : int
        Maximum runs per worker per day (in the dispatcher's time zone).
    manager : Member
        The project's manager.
    workers : List[Member]
        The project's own workers; the first takes cards nobody is assigned to.
    shared : List[Member]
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
    Everything in platform.toml and projects.toml.

    Attributes
    ----------
    dispatcher : DispatcherSettings
        Schedule and limits.
    entries : List[ProjectEntry]
        Every listed project, active or not.
    overseer : Member | None
        The platform's overseer, or None if there is none.
    secretary : Member | None
        The optional secretary: a second top-level agent that runs exactly like the overseer, on
        its own channel, session and model. Hands anything beyond routine admin to the overseer.
    accounts : Dict[str, Account]
        Every account by name: the built-in ones, the model server's and platform.toml's
        (accounts.py).
    owner : str
        How agents name the owner, the person they work for.
    model_server : ModelServer | None
        The local model server this machine runs, if any (local_model.py).
    worker_agent : str
        The tool a worker runs when it names none.
    board_number : int
        The number of the board every project's cards are on.
    """

    dispatcher   : DispatcherSettings
    entries      : List[ProjectEntry]
    overseer     : Member | None = None
    secretary    : Member | None = None
    accounts     : Dict[str, Account] = field(default_factory=dict)
    owner        : str = "the owner"
    model_server : ModelServer | None = None
    worker_agent : str = AGENT_CLAUDE_CODE
    board_number : int = 0

    def list_members(self) -> List[Member]:
        """Return every team member: each project's manager and workers, the shared workers
        once, and the top agents (the overseer, and the secretary if there is one)."""
        members: List[Member] = []
        for entry in self.entries:
            members += [entry.manager, *entry.workers]
        if len(self.entries) > 0:
            members += self.entries[0].shared
        members += self.top_agents()
        return members

    def top_agents(self) -> List[Member]:
        """Return the platform's top-level agents: the overseer, then the secretary, those set."""
        return [agent for agent in (self.overseer, self.secretary) if agent is not None]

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


# Build one team member from its config
def parse_member(
    item: Dict[str, Any],
    defaults: Dict[str, str],
    base: Path,
    *,
    accounts: Dict[str, Account] | None = None,
    project_account: str | None = None,
) -> Member:
    """
    Build a team member from its inline settings, its worker file (if it names one), and the
    defaults, in that order of priority. Reads the files it names.

    Parameters
    ----------
    item : Dict[str, Any]
        The member's inline settings. Untyped because it is a config file.
    defaults : Dict[str, str]
        Name and agent to use when neither the item nor its file sets them.
    base : Path
        Folder that relative paths in the item are taken from (the registry's).
    accounts : Dict[str, Account] | None
        Every account by name; None means only the built-in ones.
    project_account : str | None
        The account the member's project names, if any.

    Returns
    -------
    Member
        The team member.

    Raises
    ------
    ValueError
        If a key is unknown, or the member is invalid.
    """

    # Start from the worker file, if any, remembering where each path was written
    options: Dict[str, Any] = {}
    instructions_base = base
    if "file" in item:
        file_path = _resolve(path_text=str(item["file"]), base=base)
        options.update(tomllib.loads(file_path.read_text()))
        instructions_base = file_path.parent
    if "instructions" in item:
        instructions_base = base
    options.update({key: value for key, value in item.items() if key != "file"})

    # Check keys
    unknown = [key for key in options if key not in MEMBER_KEYS]
    if len(unknown) > 0:
        raise ValueError(f"Unknown team member keys {unknown}. Known keys: {list(MEMBER_KEYS)}")

    # Read instructions
    instructions = ""
    if "instructions" in options:
        path = _resolve(path_text=str(options["instructions"]), base=instructions_base)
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
        account=account,
        is_sandboxed=is_sandboxed,
    )

    # Return output
    return member


# Build the registry from the decoded config
def parse_registry(document: Dict[str, Any], base: Path = CONFIG_DIR) -> Registry:
    """
    Turn the decoded config (platform.toml's keys plus projects.toml's `projects`, as
    merge_config makes it) into a Registry, validating it.

    Parameters
    ----------
    document : Dict[str, Any]
        Decoded TOML. Untyped because it is a config file.
    base : Path
        Folder that relative paths (worker files, instructions) are taken from.

    Returns
    -------
    Registry
        The validated registry.

    Raises
    ------
    ValueError
        If a section or value is missing or invalid, or two projects (or two members of one
        team) share a name.
    """

    # Read dispatcher settings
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
        raise ValueError("platform.toml needs `owner`: how agents name you, such as \"Ada\".")
    github = document.get("github", {})
    board_engine = str(document.get(ENGINES_TABLE, {}).get(JOB_BOARD, DEFAULT_ENGINES[JOB_BOARD]))
    if board_engine == ENGINE_GITHUB_PROJECTS and "board" not in github:
        raise ValueError("platform.toml's [github] section needs `board`: the board's number.")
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
    accounts = parse_accounts(tables=document.get("accounts", {}), server=model_server)

    # Read what spans every project
    overseer = None
    if "overseer" in document:
        overseer = parse_member(item=document["overseer"], defaults=DEFAULT_OVERSEER, base=base,
                                accounts=accounts)
    secretary = None
    if "secretary" in document:
        if overseer is None:
            raise ValueError("platform.toml sets a secretary but no overseer: the secretary hands "
                             "anything beyond routine admin to the overseer.")
        secretary = parse_member(item=document["secretary"], defaults=DEFAULT_SECRETARY,
                                 base=base, accounts=accounts)
    shared = [parse_member(item=worker, defaults=default_worker, base=base, accounts=accounts)
              for worker in document.get("shared_workers", [])]

    # Read projects
    entries: List[ProjectEntry] = []
    for item in document.get("projects", []):
        project = Project(
            name=str(item["name"]),
            folder=Path(str(item["folder"])).expanduser(),
            board_number=board_number,
            owner=owner,
            repo=str(item["repo"]) if "repo" in item else None,
            branch=str(item["branch"]) if "branch" in item else None,
        )
        project_account = str(item["account"]) if "account" in item else None
        if project_account is not None and project_account not in accounts:
            raise ValueError(f"{project.name}: unknown account {project_account!r}. "
                             f"Known accounts: {sorted(accounts)}")
        manager = parse_member(item=item.get("manager", {}), defaults=DEFAULT_MANAGER, base=base,
                               accounts=accounts, project_account=project_account)
        workers = [parse_member(item=worker, defaults=default_worker, base=base,
                                accounts=accounts, project_account=project_account)
                   for worker in item.get("workers", [{}])]
        names = [member.name.lower() for member in [manager, *workers, *shared]]
        if len(workers) == 0 or len(set(names)) != len(names):
            raise ValueError(f"{project.name} needs at least one worker, and every member of "
                             f"its team needs a different name, got {names}")
        entries.append(ProjectEntry(
            project=project,
            active=bool(item["active"]),
            daily_cap=int(item["daily_cap"]),
            manager=manager,
            workers=workers,
            shared=shared,
        ))

    # Check names are unique (a top agent's name keys its messages, so no project may share it)
    names = [entry.project.name for entry in entries]
    names += [agent.name for agent in (overseer, secretary) if agent is not None]
    if len(set(names)) != len(names):
        raise ValueError(f"Project names (and the overseer's and secretary's) must be unique, "
                         f"got {names}")

    # Assemble registry
    registry = Registry(dispatcher=dispatcher, entries=entries, overseer=overseer,
                        secretary=secretary, accounts=accounts, owner=owner,
                        model_server=model_server,
                        worker_agent=worker_agent, board_number=board_number)

    # Return output
    return registry


# Combine the two config files into one document
def merge_config(platform: Dict[str, Any], projects: Dict[str, Any]) -> Dict[str, Any]:
    """
    Return platform.toml's keys plus projects.toml's `projects`, checking each file holds only
    its own keys.

    Raises
    ------
    ValueError
        If a key is in the wrong file or unknown.
    """
    for name, document, keys in (("platform.toml", platform, PLATFORM_KEYS),
                                 ("projects.toml", projects, PROJECTS_KEYS)):
        unknown = [key for key in document if key not in keys]
        if len(unknown) > 0:
            raise ValueError(f"{name}: unknown keys {unknown}. It may hold {list(keys)}.")
    return {**platform, "projects": projects.get("projects", [])}


# Load the config files
def load_registry(platform_path: Path = PLATFORM_PATH,
                  projects_path: Path = PROJECTS_PATH) -> Registry:
    """
    Read and validate platform.toml and projects.toml.

    Parameters
    ----------
    platform_path : Path
        platform.toml's location. Defaults to the config folder's.
    projects_path : Path
        projects.toml's location. Defaults to the config folder's.

    Returns
    -------
    Registry
        The validated registry.
    """

    # Decode the files (projects.toml may be missing before the first project)
    if not platform_path.exists():
        raise ValueError(f"No {platform_path.name} in {platform_path.parent}. Run "
                         f"scripts/setup.py, or set SSF_CONFIG to your config folder.")
    platform = tomllib.loads(platform_path.read_text())
    projects = tomllib.loads(projects_path.read_text()) if projects_path.exists() else {}

    # Parse, taking relative paths from the config folder
    registry = parse_registry(document=merge_config(platform=platform, projects=projects),
                              base=projects_path.parent)

    # Return output
    return registry


# Find one project's entry by name
def find_entry(registry: Registry, name: str) -> ProjectEntry:
    """
    Return the registry entry for a project.

    Parameters
    ----------
    registry : Registry
        The registry.
    name : str
        Project name.

    Returns
    -------
    ProjectEntry
        The matching entry.

    Raises
    ------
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
        name = "Animal Facts"
        folder = "~/Code/AnimalFacts"
        active = true
        daily_cap = 10
    """)
    registry = parse_registry(document=document)
    assert registry.dispatcher.due_window_hours == 48
    document_due = {**document, "dispatcher": {**document["dispatcher"], "due_window_hours": 24}}
    assert parse_registry(document=document_due).dispatcher.due_window_hours == 24
    entry = find_entry(registry=registry, name="Animal Facts")
    assert entry.project.folder.is_absolute() and entry.daily_cap == 10

    # A platform on another board needs no GitHub board number, and may carry the engines' own tables
    document_web = {**document, "github": {"board_owner": "ada"}, "engines": {"board": "web"}, "web": {"port": 9000}}
    assert parse_registry(document=document_web).board_number == 0
    merged = merge_config(platform={"owner": "Ada", "engines": {"board": "web"}, "web": {}}, projects={})
    assert merged["engines"] == {"board": "web"}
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
    for platform_bad, projects_bad in (({"projects": []}, {}), ({}, {"dispatcher": {}})):
        try:
            merge_config(platform=platform_bad, projects=projects_bad)
            raise AssertionError("Expected a key in the wrong file to raise")
        except ValueError as error:
            assert "unknown keys" in str(error)
    platform_only = {key: value for key, value in document.items() if key != "projects"}
    assert merge_config(platform=platform_only, projects={"projects": document["projects"]},
                        ) == document

    # A named team, with a worker defined in a file whose instructions sit beside it
    import tempfile
    with tempfile.TemporaryDirectory() as folder_text:
        folder = Path(folder_text)
        (folder / "workers").mkdir()
        (folder / "workers" / "researcher.toml").write_text(
            'name = "Researcher"\nscope = "Finds sources."\ninstructions = "researcher.md"\n')
        (folder / "workers" / "researcher.md").write_text("Check every source is current.\n")
        document_team = {**document, "projects": [{
            **document["projects"][0],
            "manager": {"name": "Zookeeper"},
            "workers": [{"name": "CodeMonkey", "agent": "claude_code"},
                        {"file": "workers/researcher.toml"}],
        }]}
        entry_team = parse_registry(document=document_team, base=folder).entries[0]
        researcher = entry_team.workers[1]
        assert entry_team.manager.name == "Zookeeper"
        assert entry_team.workers[0].agent == AGENT_CLAUDE_CODE
        assert (researcher.name, researcher.agent) == ("Researcher", AGENT_CLAUDE_CODE)
        assert researcher.scope == "Finds sources."
        assert researcher.instructions == "Check every source is current."
        assert find_member(entry=entry_team, name="codemonkey") == entry_team.workers[0]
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
        **document["projects"][0], "manager": {"name": "Zookeeper", "model": "sonnet"}}]}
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
