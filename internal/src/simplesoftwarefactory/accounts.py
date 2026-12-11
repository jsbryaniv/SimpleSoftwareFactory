# Documentation
"""
Accounts

How a team member's agent is paid for, and where its model comes from. Three things describe a
member's agent:
- the tool (`agent`): the program that runs, such as Claude Code or Qwen Code;
- the billing: a "subscription" (a login on this machine), "api" (keys, paid per token), or
  "local" (a model server the owner runs, free per run);
- the model, where there is a choice.

An account is one named way to pay: a billing type, the tool it is for, and how to connect. The
built-in ones need no setup beyond a login on this machine:
- "claude-subscription": Claude Code on its own login (`claude`, then /login).
- "qwen-plus": Qwen Code on a Qwen Plus plan, through Qwen Code's own sign-in (run `qwen`, then
  /auth), QWEN_PLUS_CREDENTIALS. Its default model is QWEN_PLUS_MODEL, and it runs one session at
  a time (`max_runs`), since the plan is meant for one person.
A local model server this machine runs (platform.toml's [model_server], local_model.py) is an
account too, named after it. More are added in platform.toml as [accounts.NAME] tables, for
example API keys for one project, or a model server on a second machine:

    [accounts.acme-claude]            # Claude Code billed to the Acme API account
    billing = "api"
    tool = "claude_code"
    key = "ACME_ANTHROPIC_KEY"        # The name of a variable in the .env, never the key itself

    [accounts.desktop2]               # A model server on another machine
    billing = "local"
    url = "http://desktop2:8000/v1"
    context = 131072
    model = "local"                   # The name the server serves its model under
    key = "DESKTOP2_LLM_KEY"          # Optional: its key, if the server asks for one
    max_runs = 1                      # Optional: most runs on it at once

A member picks its account with `account = "NAME"`, or with `billing` alone, which picks the
tool's default account of that kind (the only one, or the one marked `default = true`). A project
may set `account` for all its members whose tool can use it. Left out, Claude Code uses the
Claude subscription and Qwen Code the default local server.

Secrets live in the config folder's .env (settings.ENV_PATH), hidden from workers; platform.toml
names them only. Usage limits are kept per account (usage_limits.py), so one account's limit
never holds up another's runs.

An account may cap how many of its runs go at once (`max_runs`), counting managers and workers in
every project. A run waits for its turn (hold_account_slot) before it starts.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Dict, Iterator, List

# Regular imports
import os
import time
from pathlib import Path
from contextlib import contextmanager
from dataclasses import dataclass
from dotenv import dotenv_values

# Local imports
from simplesoftwarefactory.state.store import STATE_HOME
from simplesoftwarefactory.utils.locks import try_lock, try_lock_slot
from simplesoftwarefactory.settings import ENV_PATH
from simplesoftwarefactory.local_model import DEFAULT_PORT, MODEL_CONTAINER, MODEL_NAME, ModelServer


# ------------------------------------
# --- Constants
# ------------------------------------

# Agent tools a team member can run on
AGENT_CLAUDE_CODE = "claude_code"
AGENT_QWEN_CODE   = "qwen_code"
AGENT_KIRO        = "kiro"
AGENTS = (AGENT_CLAUDE_CODE, AGENT_QWEN_CODE, AGENT_KIRO)

# Ways to pay
BILLING_SUBSCRIPTION = "subscription"
BILLING_API          = "api"
BILLING_LOCAL        = "local"
BILLINGS = (BILLING_SUBSCRIPTION, BILLING_API, BILLING_LOCAL)

# What each tool can be billed by: Claude Code talks only to Anthropic; Qwen Code to its own
# plan, to any OpenAI-style API, or to a local server; Kiro to its own service, by its login or an API key
TOOL_BILLINGS = {
    AGENT_CLAUDE_CODE: (BILLING_SUBSCRIPTION, BILLING_API),
    AGENT_QWEN_CODE:   (BILLING_SUBSCRIPTION, BILLING_API, BILLING_LOCAL),
    AGENT_KIRO:        (BILLING_SUBSCRIPTION, BILLING_API),
}

# The built-in accounts' names
ACCOUNT_CLAUDE_SUBSCRIPTION = "claude-subscription"
ACCOUNT_QWEN_PLUS           = "qwen-plus"
ACCOUNT_KIRO_LOGIN          = "kiro-login"

# The owner's own Qwen Plus sign-in on this machine (plain `qwen`, then /auth): copied into each
# Qwen Plus member's own Qwen Code home before a run, and back after if it was renewed
# (agents/engines/qwen_code/core.py)
QWEN_PLUS_CREDENTIALS = Path.home() / ".qwen" / "subscription_credentials.json"

# Qwen Plus's default model: the strongest on the plan (it also has qwen3.8-max and
# qwen3.8-flash, all with a 1M-token window; Qwen Code alone would pick qwen3.8-max)
QWEN_PLUS_MODEL = "qwen4-max"

# Keys an [accounts.NAME] table may set
ACCOUNT_KEYS = ("billing", "tool", "url", "host_url", "key", "context", "model", "max_runs",
                "default")

# Where a capped account's run slots are held (the same folder as the dispatcher's locks), and
# how often a run waiting for one looks again
LOCK_DIR = STATE_HOME / "simplesoftwarefactory" / "locks"
SLOT_POLL_SECONDS = 5.0


# ------------------------------------
# --- Data structures
# ------------------------------------

# One way to pay for an agent's runs
@dataclass(frozen=True)
class Account:
    """
    One account.

    Attributes
    ----------
    name : str
        Its name, used in the config, the run log and usage limits.
    billing : str
        One of BILLINGS.
    tool : str | None
        The agent tool it is for, one of AGENTS; None for a local server (any tool that speaks
        the OpenAI API).
    url : str | None
        For "api" and "local": the OpenAI-style base URL, as agents' containers reach it.
    host_url : str | None
        The same, as processes on this machine itself reach it (managers, the health check).
        Defaults to url.
    key : str | None
        The name of the .env variable holding its secret, if it has one.
    context : int | None
        The model's context window in tokens, for "api" and "local" accounts.
    model : str | None
        The model it serves (local) or a default model (api, subscription), if any.
    max_runs : int | None
        The most runs on it at once, managers and workers in every project; None for no cap.
    default : bool
        True if it is its tool's default account of its billing type.
    """

    name     : str
    billing  : str
    tool     : str | None = None
    url      : str | None = None
    host_url : str | None = None
    key      : str | None = None
    context  : int | None = None
    model    : str | None = None
    max_runs : int | None = None
    default  : bool = False

    def __post_init__(self) -> None:

        # Validate billing and tool
        if self.billing not in BILLINGS:
            raise ValueError(f"Account {self.name!r}: unknown billing {self.billing!r}. "
                             f"Use one of {list(BILLINGS)}.")
        if self.tool is not None and self.tool not in AGENTS:
            raise ValueError(f"Account {self.name!r}: unknown tool {self.tool!r}. "
                             f"Use one of {list(AGENTS)}.")
        if self.billing != BILLING_LOCAL and self.tool is None:
            raise ValueError(f"Account {self.name!r}: a {self.billing} account needs a tool.")
        if self.tool is not None and self.billing not in TOOL_BILLINGS[self.tool]:
            raise ValueError(f"Account {self.name!r}: {self.tool} can't be billed by "
                             f"{self.billing!r}; it takes {list(TOOL_BILLINGS[self.tool])}.")

        # A server to talk to needs its address and window
        if self.billing == BILLING_LOCAL or (self.billing == BILLING_API
                                             and self.tool == AGENT_QWEN_CODE):
            if self.url is None or self.context is None:
                raise ValueError(f"Account {self.name!r}: a {self.billing} account for an "
                                 f"OpenAI-style server needs a url and a context window.")
        if self.max_runs is not None and self.max_runs < 1:
            raise ValueError(f"Account {self.name!r}: max_runs must be at least 1.")
        if self.billing == BILLING_API and self.key is None:
            raise ValueError(f"Account {self.name!r}: an api account needs `key`, the name of "
                             f"the .env variable holding its key.")

    def get_host_url(self) -> str | None:
        """Return the URL processes on this machine itself reach the server at."""
        return self.host_url or self.url

    def describe(self) -> str:
        """Return how the account is named to the owner, such as "Claude (subscription)"."""
        if self.name == ACCOUNT_CLAUDE_SUBSCRIPTION:
            return "Claude (subscription)"
        if self.name == ACCOUNT_QWEN_PLUS:
            return "Qwen Plus"
        if self.billing == BILLING_LOCAL:
            return f"The local model server {self.name}"
        return f"The {self.name} account ({self.billing})"


# ------------------------------------
# --- Built-in accounts
# ------------------------------------

# Return the accounts that need no config
def get_builtin_accounts() -> Dict[str, Account]:
    """Return the built-in accounts by name: the Claude subscription, Qwen Plus and the Kiro login."""
    accounts = [
        Account(name=ACCOUNT_CLAUDE_SUBSCRIPTION, billing=BILLING_SUBSCRIPTION,
                tool=AGENT_CLAUDE_CODE, default=True),
        Account(name=ACCOUNT_QWEN_PLUS, billing=BILLING_SUBSCRIPTION, tool=AGENT_QWEN_CODE,
                model=QWEN_PLUS_MODEL, max_runs=1, default=True),
        Account(name=ACCOUNT_KIRO_LOGIN, billing=BILLING_SUBSCRIPTION, tool=AGENT_KIRO, default=True),
    ]
    return {account.name: account for account in accounts}


# The local account of a model server this machine runs
def get_server_account(server: ModelServer) -> Account:
    """Return the account for a [model_server]: local, at its addresses, with its window, and
    the default local account unless platform.toml marks another."""
    return Account(name=server.name, billing=BILLING_LOCAL, url=server.get_url(),
                   host_url=server.get_host_url(), context=server.context, model=MODEL_NAME,
                   default=True)


# The account a member built outside the registry runs on (tests): Claude Code on its
# subscription, Qwen Code on a local server at the default address with a small window
def get_fallback_account(tool: str) -> Account:
    """Return the account a member gets when none is given and no config was read."""
    if tool == AGENT_CLAUDE_CODE:
        return get_builtin_accounts()[ACCOUNT_CLAUDE_SUBSCRIPTION]
    if tool == AGENT_KIRO:
        return get_builtin_accounts()[ACCOUNT_KIRO_LOGIN]
    return Account(name="local", billing=BILLING_LOCAL,
                   url=f"http://{MODEL_CONTAINER}:{DEFAULT_PORT}/v1",
                   host_url=f"http://127.0.0.1:{DEFAULT_PORT}/v1", context=32768,
                   model=MODEL_NAME, default=True)


# The billing a tool uses when nothing is set: Claude Code its subscription, Qwen Code a local
# server
DEFAULT_BILLINGS = {
    AGENT_CLAUDE_CODE: BILLING_SUBSCRIPTION,
    AGENT_QWEN_CODE:   BILLING_LOCAL,
    AGENT_KIRO:        BILLING_SUBSCRIPTION,
}


# ------------------------------------
# --- Functions
# ------------------------------------

# Build the accounts: the built-in ones, the model server's, and platform.toml's tables
def parse_accounts(tables: Dict[str, Any], server: ModelServer | None = None) -> Dict[str, Account]:
    """
    Return every account by name: the built-in ones and the model server's, plus (or replaced
    by) platform.toml's [accounts] tables.

    Parameters
    ----------
    tables : Dict[str, Any]
        The decoded [accounts] section, one table per account. Untyped because it is a config
        file.
    server : ModelServer | None
        The local model server this machine runs, if any.

    Returns
    -------
    Dict[str, Account]
        Accounts by name.

    Raises
    ------
    ValueError
        If an account is invalid, or two defaults of one kind clash.
    """

    # Start from the built-in accounts and the model server's
    accounts = get_builtin_accounts()
    if server is not None:
        accounts[server.name] = get_server_account(server=server)

    # Add platform.toml's
    for name, table in tables.items():
        unknown = [key for key in table if key not in ACCOUNT_KEYS]
        if len(unknown) > 0:
            raise ValueError(f"Account {name!r}: unknown keys {unknown}. "
                             f"Known keys: {list(ACCOUNT_KEYS)}")
        if "billing" not in table:
            raise ValueError(f"Account {name!r} needs a billing: one of {list(BILLINGS)}.")
        context = table.get("context")
        max_runs = table.get("max_runs")
        accounts[name] = Account(
            name=name,
            billing=str(table["billing"]),
            tool=str(table["tool"]) if "tool" in table else None,
            url=str(table["url"]).rstrip("/") if "url" in table else None,
            host_url=str(table["host_url"]).rstrip("/") if "host_url" in table else None,
            key=str(table["key"]) if "key" in table else None,
            context=int(context) if context is not None else None,
            model=str(table["model"]) if "model" in table else None,
            max_runs=int(max_runs) if max_runs is not None else None,
            default=bool(table.get("default", False)),
        )

    # A platform.toml default replaces the built-in default of its kind
    for name, account in list(accounts.items()):
        if account.default and name in tables:
            for other_name, other in accounts.items():
                if other_name != name and other.default and other_name not in tables \
                        and (other.billing, other.tool) == (account.billing, account.tool):
                    accounts[other_name] = Account(**{**other.__dict__, "default": False})
    kinds = [(account.billing, account.tool) for account in accounts.values() if account.default]
    if len(set(kinds)) != len(kinds):
        raise ValueError("Only one account of each billing type and tool may be the default.")

    # Return output
    return accounts


# Check that a tool can be billed by an account
def fits(tool: str, account: Account) -> bool:
    """Return True if the tool can run on the account."""
    if account.billing not in TOOL_BILLINGS[tool]:
        return False
    return account.tool is None or account.tool == tool


# Choose a member's account
def resolve_account(
    accounts: Dict[str, Account],
    tool: str,
    *,
    member_name: str,
    account_name: str | None = None,
    billing: str | None = None,
    project_account: str | None = None,
) -> Account:
    """
    Return the account a member runs on: the one it names; else its tool's default account of
    the billing it names; else its project's account, if the tool can use it; else the tool's
    default (Claude Code on its subscription, Qwen Code on the default local server).

    Parameters
    ----------
    accounts : Dict[str, Account]
        Every account by name (parse_accounts).
    tool : str
        The member's agent tool.
    member_name : str
        The member's name, for error messages.
    account_name : str | None
        The account the member names, if any.
    billing : str | None
        The billing the member names, if any.
    project_account : str | None
        The account its project names, if any.

    Returns
    -------
    Account
        The member's account.

    Raises
    ------
    ValueError
        If a named account is unknown or doesn't fit the tool or billing, or no account fits.
    """

    # Named by the member
    if account_name is not None:
        if account_name not in accounts:
            raise ValueError(f"{member_name}: unknown account {account_name!r}. "
                             f"Known accounts: {sorted(accounts)}")
        account = accounts[account_name]
        if not fits(tool=tool, account=account):
            raise ValueError(f"{member_name}: {tool} can't run on account {account_name!r} "
                             f"({account.billing}).")
        if billing is not None and billing != account.billing:
            raise ValueError(f"{member_name}: billing {billing!r} doesn't match account "
                             f"{account_name!r}, which is {account.billing!r}.")
        return account

    # A billing type: the tool's default account of that kind
    if billing is not None:
        if billing not in TOOL_BILLINGS.get(tool, ()):
            raise ValueError(f"{member_name}: {tool} can't be billed by {billing!r}; it takes "
                             f"{list(TOOL_BILLINGS.get(tool, ()))}.")
        candidates = [account for account in accounts.values()
                      if account.billing == billing and fits(tool=tool, account=account)]
        defaults = [account for account in candidates if account.default]
        if len(defaults) == 1:
            return defaults[0]
        if len(candidates) == 1:
            return candidates[0]
        raise ValueError(f"{member_name}: no single {billing} account for {tool} "
                         f"({[account.name for account in candidates]}); name one with "
                         f"`account`.")

    # The project's account, if the tool can use it
    if project_account is not None:
        if project_account not in accounts:
            raise ValueError(f"Unknown project account {project_account!r}. "
                             f"Known accounts: {sorted(accounts)}")
        if fits(tool=tool, account=accounts[project_account]):
            return accounts[project_account]

    # The tool's default: its default account of its default billing
    billing_default = DEFAULT_BILLINGS[tool]
    candidates = [account for account in accounts.values()
                  if account.billing == billing_default and fits(tool=tool, account=account)]
    defaults = [account for account in candidates if account.default] or candidates
    if len(defaults) != 1:
        raise ValueError(f"{member_name}: {tool} has no account to run on. Give it "
                         f"`billing` or `account`, or set up a [model_server] in platform.toml.")
    return defaults[0]


# Read an account's secret from the .env
def read_secret(account: Account, env_path: Path = ENV_PATH) -> str | None:
    """Return the account's secret from the platform's .env (or the environment), or None if it
    has none or it isn't set."""
    if account.key is None:
        return None
    values = dotenv_values(env_path) if env_path.exists() else {}
    secret = values.get(account.key) or os.environ.get(account.key)
    return secret.strip() if secret else None


# List the local servers members run on
def list_local_accounts(accounts: List[Account]) -> List[Account]:
    """Return the distinct local accounts among these, in order (the health check's list)."""
    seen: Dict[str, Account] = {}
    for account in accounts:
        if account.billing == BILLING_LOCAL:
            seen.setdefault(account.name, account)
    return list(seen.values())


# Hold one of a capped account's run slots while a run goes
@contextmanager
def hold_account_slot(account: Account, *, lock_dir: Path = LOCK_DIR,
                      poll_seconds: float = SLOT_POLL_SECONDS) -> Iterator[None]:
    """
    Wait until one of the account's max_runs slots is free and hold it for the block, so no more
    than max_runs runs use the account at once, across processes. An account with no cap
    returns at once. A slot is a lock file, freed when its holder ends, even by a crash.
    """
    if account.max_runs is None:
        yield
        return
    lock_file = None
    while lock_file is None:
        lock_file = try_lock_slot(folder=lock_dir, prefix=f"account-{account.name}-", n_slots=account.max_runs)
        if lock_file is None:
            time.sleep(poll_seconds)
    try:
        yield
    finally:
        lock_file.close()


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Local imports used only by the test
    import tempfile

    # Built in: the Claude subscription, Qwen Plus and the Kiro login; a model server adds its own account
    server = ModelServer(name="gpu-box", description="d", image="i", model_dir=Path("/m"),
                         model_file="m.gguf", context=131072)
    assert sorted(parse_accounts(tables={})) == sorted([ACCOUNT_CLAUDE_SUBSCRIPTION,
                                                         ACCOUNT_QWEN_PLUS, ACCOUNT_KIRO_LOGIN])
    accounts = parse_accounts(tables={}, server=server)
    local = accounts["gpu-box"]
    assert (local.url, local.context, local.model) == (server.get_url(), 131072, MODEL_NAME)
    assert local.get_host_url() == server.get_host_url() and local.billing == BILLING_LOCAL

    # Left out, Claude Code is on the subscription and Qwen Code on the local server
    def resolve(tool: str, **options: Any) -> str:
        return resolve_account(accounts, tool, member_name="M", **options).name
    assert resolve(AGENT_CLAUDE_CODE) == ACCOUNT_CLAUDE_SUBSCRIPTION
    assert resolve(AGENT_QWEN_CODE) == "gpu-box"
    assert resolve(AGENT_QWEN_CODE, billing=BILLING_SUBSCRIPTION) == ACCOUNT_QWEN_PLUS
    assert resolve(AGENT_QWEN_CODE, billing=BILLING_LOCAL) == "gpu-box"

    # Without a local server, Qwen Code must be told what to run on
    try:
        resolve_account(parse_accounts(tables={}), AGENT_QWEN_CODE, member_name="M")
        raise AssertionError("Expected Qwen Code with no local server to raise")
    except ValueError as error:
        assert "no account to run on" in str(error)

    # Claude Code can't run locally, and an api account needs one to exist
    for options, expected in (({"billing": BILLING_LOCAL}, "can't be billed"),
                              ({"billing": BILLING_API}, "no single api account"),
                              ({"account_name": "gpu-box"}, "can't run on"),
                              ({"account_name": "nope"}, "unknown account")):
        try:
            resolve(AGENT_CLAUDE_CODE, **options)
            raise AssertionError(f"Expected {options} to raise")
        except ValueError as error:
            assert expected in str(error) and "M:" in str(error), error

    # Accounts from platform.toml: an API account, a second local server made the default
    tables = {
        "acme-claude": {"billing": "api", "tool": "claude_code", "key": "ACME_KEY"},
        "desktop2": {"billing": "local", "url": "http://desktop2:8000/v1/", "context": 131072,
                     "model": "local", "default": True},
    }
    accounts = parse_accounts(tables=tables, server=server)
    assert resolve(AGENT_CLAUDE_CODE, billing=BILLING_API) == "acme-claude"
    assert resolve(AGENT_QWEN_CODE) == "desktop2"                     # The tool's default
    assert resolve(AGENT_QWEN_CODE, billing=BILLING_LOCAL) == "desktop2"
    assert accounts["desktop2"].url == "http://desktop2:8000/v1"
    assert not accounts["gpu-box"].default

    # A project's account applies to the members whose tool fits it
    assert resolve(AGENT_CLAUDE_CODE, project_account="acme-claude") == "acme-claude"
    assert resolve(AGENT_QWEN_CODE, project_account="acme-claude") == "desktop2"
    assert resolve(AGENT_CLAUDE_CODE, project_account="acme-claude",
                   account_name=ACCOUNT_CLAUDE_SUBSCRIPTION) == ACCOUNT_CLAUDE_SUBSCRIPTION

    # Bad accounts fail loudly
    for table, expected in (({"billing": "api", "tool": "claude_code"}, "needs `key`"),
                            ({"billing": "local"}, "needs a url"),
                            ({"billing": "free", "tool": "claude_code"}, "unknown billing"),
                            ({"tool": "claude_code"}, "needs a billing"),
                            ({"billing": "local", "url": "u", "context": 1, "port": 1},
                             "unknown keys")):
        try:
            parse_accounts(tables={"bad": table})
            raise AssertionError(f"Expected {table} to raise")
        except ValueError as error:
            assert expected in str(error), error

    # Secrets come from the .env by name, never from the config files
    with tempfile.TemporaryDirectory() as folder_text:
        env_path = Path(folder_text) / ".env"
        env_path.write_text("ACME_KEY=sk-test\n")
        assert read_secret(account=accounts["acme-claude"], env_path=env_path) == "sk-test"
        assert read_secret(account=accounts[ACCOUNT_CLAUDE_SUBSCRIPTION], env_path=env_path) is None

    # The health check's list: each local server once
    members = [accounts["gpu-box"], accounts["acme-claude"], accounts["gpu-box"]]
    assert [account.name for account in list_local_accounts(accounts=members)] == ["gpu-box"]

    # Qwen Plus allows one run at a time: a second can't take its slot until the first ends
    plus = accounts[ACCOUNT_QWEN_PLUS]
    assert plus.max_runs == 1 and accounts[ACCOUNT_CLAUDE_SUBSCRIPTION].max_runs is None
    assert parse_accounts(tables={"d2": {"billing": "local", "url": "http://d2/v1",
                                         "context": 8192, "max_runs": 2}})["d2"].max_runs == 2
    with tempfile.TemporaryDirectory() as lock_text:
        lock_dir = Path(lock_text)
        slot_path = lock_dir / f"account-{ACCOUNT_QWEN_PLUS}-0.lock"
        def slot_is_free() -> bool:
            probe = try_lock(path=slot_path)
            if probe is not None:
                probe.close()
            return probe is not None
        with hold_account_slot(plus, lock_dir=lock_dir):
            assert not slot_is_free()
        assert slot_is_free()
        with hold_account_slot(accounts["gpu-box"], lock_dir=lock_dir):
            assert list(lock_dir.iterdir()) == [slot_path]   # No cap, no slot

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
