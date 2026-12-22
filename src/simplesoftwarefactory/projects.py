# Documentation
"""
Projects

Describes one managed project, the members of its team, and where its standard files live.

Every managed project is a folder (usually its own git repo) with the same layout:
- project/charter.md   why the project exists and what it may do
- project/progress/    the agent's working note for each card in progress, one file per card
- .cache/agent/        files the platform exchanges with the agent, such as the outcome file

A project's team is one manager and one or more workers. Each member has a name (shown in
Discord and used in prompts), the agent tool it runs on, an optional scope (what it is for, so
the manager can assign cards), and optional instructions (its skills and rules, added to its
task message). The registry builds these from config.toml.

Each member also has an account (accounts.py): how its runs are paid for and where its model
comes from, a subscription, API keys, or a local model server. Left out, Claude Code runs on the
Claude subscription and Qwen Code on the local model.

A worker also has a session mode and a compaction threshold. By default ("long") it keeps one
session across cards, so it works with its history; "per_card" starts a fresh session on each
new card instead. Either way its agent compacts the session early, at compact_at (a fraction of
the context window, defaulting per agent to DEFAULT_COMPACT_AT), so a long session stays
healthy.
"""

# Annotation imports
from __future__ import annotations

# Regular imports
import re
from pathlib import Path
from dataclasses import dataclass

# Local imports
from simplesoftwarefactory.accounts import AGENT_CLAUDE_CODE, AGENT_KIRO, AGENT_QWEN_CODE, AGENTS
from simplesoftwarefactory.accounts import Account, fits
from simplesoftwarefactory.accounts import get_fallback_account
from simplesoftwarefactory.git_sync import get_github_repo


# ------------------------------------
# --- Constants
# ------------------------------------

# Agent tools a team member can run on: AGENT_CLAUDE_CODE, AGENT_QWEN_CODE and AGENT_KIRO (AGENTS), defined
# in accounts.py with the ways each can be billed

# How a worker keeps its session: one long session across cards, or a fresh one per card
SESSION_LONG     = "long"
SESSION_PER_CARD = "per_card"
SESSIONS = (SESSION_LONG, SESSION_PER_CARD)

# The fraction of its context window at which a worker's session is compacted, per agent, when
# the worker sets none. Qwen's local window is small and its long sessions overflowed (PDF
# Toolkit), so it compacts at half; Claude Code would otherwise wait until the window is nearly
# full (its window less 13,000 tokens).
DEFAULT_COMPACT_AT = {AGENT_QWEN_CODE: 0.5, AGENT_CLAUDE_CODE: 0.7, AGENT_KIRO: 0.7}

# Claude models, by full ID (pinned versions)
MODEL_HAIKU  = "claude-haiku-5-5"
MODEL_SONNET = "claude-sonnet-5-5"
MODEL_OPUS   = "claude-opus-5-5"
MODEL_FABLE  = "fable"  # The CLI alias, which is always the latest Fable

# What a Claude Code member's model may be: a CLI alias (always the latest of its family) or a
# full claude- ID
MODEL_ALIASES   = ("haiku", "sonnet", "opus", "fable")
MODEL_ID_PATTERN = re.compile(r"^claude-[a-z0-9][a-z0-9.-]*$")

# The model a Claude Code member runs on when config.toml sets none, by role: the cheapest
# that works. The owner's rule: promote a role only once it has been shown not to be good enough.
# Managers and the overseer run on Opus: the overseer has to be smart, and it is one agent.
ROLE_WORKER   = "worker"
ROLE_MANAGER  = "manager"
ROLE_OVERSEER = "overseer"
ROLE_SECRETARY = "secretary"
ROLE_ADVISOR   = "advisor"
DEFAULT_CLAUDE_MODELS = {
    ROLE_WORKER: MODEL_HAIKU, ROLE_MANAGER: MODEL_OPUS, ROLE_OVERSEER: MODEL_OPUS,
    ROLE_SECRETARY: MODEL_HAIKU, ROLE_ADVISOR: MODEL_FABLE}

# How hard a Claude Code member thinks, as --effort levels. A member sets its own with `effort`; the advisor, for the
# hardest thinking, defaults to high.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_ROLE_EFFORT = {ROLE_ADVISOR: "high"}

# Managers and the overseer compact their sessions at this fraction of the window, unless their
# team member sets compact_at. They run often and re-read their whole session each time, so a
# shorter history costs less per run. Workers keep their agent's DEFAULT_COMPACT_AT.
DEFAULT_ROLE_COMPACT_AT = {ROLE_MANAGER: 0.25, ROLE_OVERSEER: 0.25, ROLE_SECRETARY: 0.25, ROLE_ADVISOR: 0.25}

# Standard file locations, relative to a project's folder (or a worker's copy of it)
CHARTER_RELATIVE      = Path("project/charter.md")
PROGRESS_DIR_RELATIVE = Path("project/progress")  # One note per card, deleted when it is done
OUTCOME_RELATIVE      = Path(".cache/agent/outcome.json")


# ------------------------------------
# --- Data structures
# ------------------------------------

# One managed project
@dataclass(frozen=True)
class Project:
    """
    One managed project.

    --- Arguments ---
    name
        Project name.
    folder
        Absolute path to the project's folder (the owner's checkout; workers use their own copies).
    board_number
        Number of the GitHub board the project's cards are on.
    owner
        How agents name the person who owns the platform (config.toml's `owner`).
    repo
        The project's repo on the forge, as "owner/name". None reads it from the folder's origin.
    branch
        The branch cards start from and merge into. None uses the repo's default branch.
    --- Raises ---
    ValueError
        If the folder is not absolute.
    """

    name         : str
    folder       : Path
    board_number : int
    owner        : str
    repo         : str | None = None
    branch       : str | None = None

    def __post_init__(self) -> None:

        # Validate folder
        if not self.folder.is_absolute():
            raise ValueError(f"Project folder must be absolute, got {self.folder}")


# One member of a project's team: its manager or one of its workers
@dataclass(frozen=True)
class Member:
    """
    One team member.

    --- Arguments ---
    name
        Display name, unique within the team, used in Discord, prompts and the board's Worker
        field.
    agent
        The agent tool it runs on. One of AGENTS.
    scope
        What it is for, in a sentence, so the manager knows which cards to give it.
        Empty if not set.
    instructions
        Its own skills and rules, added to its task message. Empty if not set.
    session
        A worker's session mode, one of SESSIONS: "long" (one session across cards) or
        "per_card" (a fresh session for each new card). Managers ignore it.
    compact_at
        Fraction of the context window (above 0, at most 1) at which a worker's session is
        compacted. None means the agent's DEFAULT_COMPACT_AT, or for managers and the overseer
        DEFAULT_ROLE_COMPACT_AT (set by the registry).
    model
        The model the agent runs on, passed on every run, resumed ones included. For Claude
        Code, one of MODEL_ALIASES or a full claude- ID; the registry fills in the role's
        default (DEFAULT_CLAUDE_MODELS). For Qwen Code, the model on its account: left out, the
        local server's own model, or Qwen Plus's default. None means the agent's own default.
    effort
        How hard a Claude Code member thinks, one of EFFORT_LEVELS, passed as --effort on every
        run, resumed ones included. The registry fills in the role's default (DEFAULT_ROLE_EFFORT).
        None means Claude Code's own default. Only Claude Code takes it.
    is_sandboxed
        Whether its runs are contained. None means its role's usual way: workers are always contained,
        and a manager has the machine's access unless this is True, in which case it reaches the
        platform's commands through the command exchange (roles/command_exchange.py).
    account
        How its runs are paid for and where its model comes from (accounts.py). None means its
        tool's default (the registry always sets one; a member built without it, as in tests,
        gets accounts.get_fallback_account).
    --- Raises ---
    ValueError
        If the name is empty, or the agent, session mode or compact_at is invalid.
    """

    name         : str
    agent        : str
    scope        : str = ""
    instructions : str = ""
    session      : str = SESSION_LONG
    compact_at   : float | None = None
    model        : str | None = None
    effort       : str | None = None
    account      : Account | None = None
    is_sandboxed : bool | None = None

    def __post_init__(self) -> None:

        # Validate name and agent
        if self.name.strip() == "":
            raise ValueError("A team member needs a name.")
        if self.agent not in AGENTS:
            raise ValueError(f"Unknown agent {self.agent!r}. Known agents are {list(AGENTS)}.")

        # Fill in and check the account
        if self.account is None:
            object.__setattr__(self, "account", get_fallback_account(tool=self.agent))
        if self.account is not None and not fits(tool=self.agent, account=self.account):
            raise ValueError(f"{self.name}: {self.agent} can't run on account "
                             f"{self.account.name!r} ({self.account.billing}).")

        # Validate session settings
        if self.session not in SESSIONS:
            raise ValueError(f"{self.name}: unknown session {self.session!r}. "
                             f"Use one of {list(SESSIONS)}.")
        if self.model is not None and not is_known_model(agent=self.agent, model=self.model):
            raise ValueError(f"{self.name}: unknown model {self.model!r}. Use one of "
                             f"{list(MODEL_ALIASES)} or a full ID such as {MODEL_HAIKU!r}.")
        if self.compact_at is not None and not 0 < self.compact_at <= 1:
            raise ValueError(f"{self.name}: compact_at must be a fraction of the context window, "
                             f"above 0 and at most 1, got {self.compact_at}.")
        if self.effort is not None:
            if self.agent != AGENT_CLAUDE_CODE:
                raise ValueError(f"{self.name}: effort is only for Claude Code, not {self.agent}.")
            if self.effort not in EFFORT_LEVELS:
                raise ValueError(f"{self.name}: unknown effort {self.effort!r}. Use one of {list(EFFORT_LEVELS)}.")

    def get_account(self) -> Account:
        """Return the member's account (always set once the member is built)."""
        assert self.account is not None
        return self.account

    def get_runtime(self) -> str:
        """Return its tool and account, as teams are listed: "qwen_code on gpu-box"."""
        return f"{self.agent} on {self.get_account().name}"

    def get_compact_at(self) -> float:
        """Return the fraction of the context window at which this worker's session compacts."""
        return self.compact_at if self.compact_at is not None else DEFAULT_COMPACT_AT[self.agent]


# ------------------------------------
# --- Functions
# ------------------------------------

# Check a member's model name
def is_known_model(agent: str, model: str) -> bool:
    """Return True if the model is one the agent accepts: for Claude Code, an alias or a full
    claude- ID; for the others, any non-empty name (the tool or its account's server decides)."""
    if model.strip() == "":
        return False
    if agent == AGENT_CLAUDE_CODE:
        return model in MODEL_ALIASES or MODEL_ID_PATTERN.match(model) is not None
    return True


# Choose a member's model
def get_default_model(agent: str, role: str) -> str | None:
    """Return the model a member of this role runs on when none is set: the role's default for
    Claude Code (DEFAULT_CLAUDE_MODELS), and None for the others (the account's or the tool's own)."""
    return DEFAULT_CLAUDE_MODELS[role] if agent == AGENT_CLAUDE_CODE else None


# Choose a member's effort: its role's default for Claude Code (DEFAULT_ROLE_EFFORT), else none
def get_default_effort(agent: str, role: str) -> str | None:
    """Return the effort a member of this role thinks at when none is set: the role's default for Claude Code, and None
    for the others."""
    return DEFAULT_ROLE_EFFORT.get(role) if agent == AGENT_CLAUDE_CODE else None


# Locate a project's charter
def get_charter_path(folder: Path) -> Path:
    """Return the absolute path of the charter in a project folder (or a copy of it)."""
    return folder / CHARTER_RELATIVE


# Find the repo a project's code is in
def get_project_repo(project: Project) -> str | None:
    """Return the project's repo as "owner/name": the one its config names, else the one its folder's origin
    points at, or None if it has neither."""
    repo = project.repo if project.repo is not None else get_github_repo(folder=project.folder)
    return repo


# Locate the outcome file in a folder
def get_outcome_path(folder: Path) -> Path:
    """Return the absolute path of the outcome file the agent writes at the end of a run."""
    return folder / OUTCOME_RELATIVE


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Standard files live at fixed places in a folder
    folder = Path("/home/ada/Code/AnimalFacts")
    assert get_charter_path(folder=folder) == folder / "project/charter.md"
    assert get_outcome_path(folder=folder).name == "outcome.json"

    # A relative folder fails loudly
    try:
        Project(name="X", folder=Path("relative"), board_number=1, owner="Ada")
        raise AssertionError("Expected a relative folder to raise")
    except ValueError as error:
        assert "absolute" in str(error)

    # A member needs a known agent
    assert Member(name="CodeMonkey", agent=AGENT_QWEN_CODE).scope == ""
    try:
        Member(name="X", agent="codex")
        raise AssertionError("Expected an unknown agent to raise")
    except ValueError as error:
        assert "Unknown agent" in str(error)

    # Models: Claude takes an alias or a claude- ID; the role's default is cheapest that works
    assert Member(name="R", agent=AGENT_CLAUDE_CODE, model=MODEL_SONNET).model == MODEL_SONNET
    assert Member(name="R", agent=AGENT_CLAUDE_CODE, model="haiku").model == "haiku"
    for bad in ("gpt-5", "", "Claude Opus"):
        try:
            Member(name="R", agent=AGENT_CLAUDE_CODE, model=bad)
            raise AssertionError(f"Expected model {bad!r} to raise")
        except ValueError as error:
            assert "R:" in str(error)
    assert get_default_model(agent=AGENT_CLAUDE_CODE, role=ROLE_WORKER) == MODEL_HAIKU
    assert get_default_model(agent=AGENT_CLAUDE_CODE, role=ROLE_MANAGER) == MODEL_OPUS
    assert get_default_model(agent=AGENT_CLAUDE_CODE, role=ROLE_OVERSEER) == MODEL_OPUS
    assert get_default_model(agent=AGENT_CLAUDE_CODE, role=ROLE_SECRETARY) == MODEL_HAIKU
    assert get_default_model(agent=AGENT_QWEN_CODE, role=ROLE_WORKER) is None

    # The advisor runs on Fable at high effort by default; other members have no effort unless they set one
    assert get_default_model(agent=AGENT_CLAUDE_CODE, role=ROLE_ADVISOR) == "fable"
    assert get_default_effort(agent=AGENT_CLAUDE_CODE, role=ROLE_ADVISOR) == "high"
    assert get_default_effort(agent=AGENT_CLAUDE_CODE, role=ROLE_WORKER) is None
    assert Member(name="E", agent=AGENT_CLAUDE_CODE, effort="max").effort == "max"
    for bad_effort in ("extreme", "HIGH"):
        try:
            Member(name="E", agent=AGENT_CLAUDE_CODE, effort=bad_effort)
            raise AssertionError(f"Expected effort {bad_effort!r} to raise")
        except ValueError as error:
            assert "unknown effort" in str(error)
    try:
        Member(name="Q", agent=AGENT_QWEN_CODE, effort="high")
        raise AssertionError("Expected effort on Qwen Code to raise")
    except ValueError as error:
        assert "only for Claude Code" in str(error)

    # A member's account defaults to its tool's, and must fit the tool
    assert Member(name="R", agent=AGENT_CLAUDE_CODE).get_account().name == "claude-subscription"
    assert Member(name="F", agent=AGENT_QWEN_CODE).get_account().billing == "local"
    try:
        Member(name="R", agent=AGENT_CLAUDE_CODE,
               account=get_fallback_account(tool=AGENT_QWEN_CODE))
        raise AssertionError("Expected Claude Code on a local server to raise")
    except ValueError as error:
        assert "R: claude_code can't run on account" in str(error)

    # Sessions are long by default, and compact at the agent's default
    member = Member(name="Tinker", agent=AGENT_QWEN_CODE)
    assert member.session == SESSION_LONG and member.get_compact_at() == 0.5
    assert Member(name="R", agent=AGENT_CLAUDE_CODE, compact_at=0.6).get_compact_at() == 0.6
    invalid_members = (
        lambda: Member(name="Tinker", agent=AGENT_QWEN_CODE, session="short"),
        lambda: Member(name="Tinker", agent=AGENT_QWEN_CODE, compact_at=0.0),
        lambda: Member(name="Tinker", agent=AGENT_QWEN_CODE, compact_at=50.0),
    )
    for make_member in invalid_members:
        try:
            make_member()
            raise AssertionError("Expected invalid member settings to raise")
        except ValueError as error:
            assert "Tinker" in str(error)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
